"""
Primary data store (durable source of truth) backed by SQLite.

Why SQLite: zero-setup, single file, real SQL -> the system is trivial to run
locally and we can count real DB reads/writes for the performance report. In a
production design this row would be a sharded SQL store or a KV store like
DynamoDB/Cassandra; the access pattern (point upserts + prefix range scan) is the
same.

Schema
------
queries(query TEXT PRIMARY KEY, count INTEGER, last_searched REAL)
  - PRIMARY KEY on `query` gives O(log n) point upserts.
  - The same index supports the prefix range scan used as a fallback when the
    in-memory trie is cold (WHERE query >= prefix AND query < prefix+￿).

The trie is the hot read path; SQLite is the durability layer and the fallback.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Iterable


class Store:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        # WAL journal mode = concurrent reads while writing; good for a read-heavy app.
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()
        self.reads = 0
        self.writes = 0

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS queries (
                    query         TEXT PRIMARY KEY,
                    count         INTEGER NOT NULL DEFAULT 0,
                    last_searched REAL    NOT NULL DEFAULT 0
                )
                """
            )

    # --- ingestion ---------------------------------------------------------
    def bulk_upsert(self, rows: Iterable[tuple[str, int]]) -> int:
        """Load the dataset. Adds counts if a query already exists."""
        n = 0
        with self._lock, self._conn:
            for query, count in rows:
                self._conn.execute(
                    """
                    INSERT INTO queries(query, count, last_searched)
                    VALUES(?, ?, 0)
                    ON CONFLICT(query) DO UPDATE SET count = count + excluded.count
                    """,
                    (query, count),
                )
                n += 1
        self.writes += n
        return n

    # --- batch flush (search submissions) ----------------------------------
    def apply_increments(self, increments: dict[str, int], now: float) -> list[tuple[str, int]]:
        """Apply aggregated search counts in ONE transaction.

        Returns the list of (query, new_count) so callers can refresh the trie.
        This is the batch-write path: many search submissions collapse into a
        single transaction instead of one write per request.
        """
        results: list[tuple[str, int]] = []
        with self._lock, self._conn:
            for query, delta in increments.items():
                cur = self._conn.execute(
                    """
                    INSERT INTO queries(query, count, last_searched)
                    VALUES(?, ?, ?)
                    ON CONFLICT(query) DO UPDATE SET
                        count = count + excluded.count,
                        last_searched = excluded.last_searched
                    RETURNING count
                    """,
                    (query, delta, now),
                )
                new_count = cur.fetchone()[0]
                results.append((query, new_count))
        self.writes += len(increments)
        return results

    # --- reads -------------------------------------------------------------
    def prefix_suggestions(self, prefix: str, limit: int) -> list[tuple[str, int]]:
        """Fallback prefix scan straight from SQLite (used to warm the trie / on miss)."""
        upper = prefix + "￿"
        with self._lock:
            cur = self._conn.execute(
                """
                SELECT query, count FROM queries
                WHERE query >= ? AND query < ?
                ORDER BY count DESC, query ASC
                LIMIT ?
                """,
                (prefix, upper, limit),
            )
            rows = [(r["query"], r["count"]) for r in cur.fetchall()]
        self.reads += 1
        return rows

    def all_rows(self) -> list[tuple[str, int, float]]:
        with self._lock:
            cur = self._conn.execute("SELECT query, count, last_searched FROM queries")
            rows = [(r["query"], r["count"], r["last_searched"]) for r in cur.fetchall()]
        self.reads += 1
        return rows

    def count_rows(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) AS n FROM queries")
            return cur.fetchone()["n"]

    def stats(self) -> dict:
        return {"db_reads": self.reads, "db_writes": self.writes, "rows": self.count_rows()}

    def close(self) -> None:
        self._conn.close()
