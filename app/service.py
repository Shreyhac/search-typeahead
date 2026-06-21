"""
TypeaheadService: the orchestration layer that wires everything together.

Read path  (GET /suggest):
    normalize prefix -> cache-aside lookup on the consistent-hash cluster
      hit  -> return cached suggestions
      miss -> compute from the in-memory trie (basic or recency-aware), store in
              the owning cache node with a TTL, return.

Write path (POST /search):
    normalize -> hand to the BatchWriter buffer (no synchronous DB write).
    A background flush aggregates submissions, applies them to SQLite in one
    transaction, refreshes the trie + recency records, and invalidates the cache
    entries for the affected prefixes so suggestions become fresh.
"""
from __future__ import annotations

import threading
import time

from . import config, ranking
from .batch_writer import BatchWriter
from .cache import CacheCluster
from .ranking import QueryRecord
from .store import Store
from .trie import Trie


def normalize(text: str) -> str:
    """Case/whitespace-insensitive matching (handles mixed-case + stray spaces)."""
    return (text or "").strip().lower()


class TypeaheadService:
    def __init__(self, store: Store, cache: CacheCluster, candidate_pool: int = 50):
        self.store = store
        self.cache = cache
        self.trie = Trie(candidate_pool=candidate_pool)
        self.records: dict[str, QueryRecord] = {}
        self._records_lock = threading.Lock()
        self._active: set[str] = set()  # queries with recent activity (for trending)

        self.batch = BatchWriter(
            on_flush=self._apply_flush,
            max_size=config.BATCH_MAX_SIZE,
            flush_interval=config.BATCH_FLUSH_INTERVAL,
            wal_path=config.WAL_PATH,
            use_wal=config.BATCH_USE_WAL,
        )

    # --- lifecycle ---------------------------------------------------------
    def load_index(self) -> None:
        """Build the in-memory trie + records from the durable store at startup."""
        for query, count, _last in self.store.all_rows():
            self.trie.upsert(query, count)
            self.records[query] = QueryRecord(query=query, count=count)

    def start(self) -> None:
        # Replay any submissions left in the WAL by a previous crash, then start.
        pending = self.batch.recover()
        if pending:
            self._apply_flush(pending, time.monotonic())
            self.batch._truncate_wal()
            print(f"[recovery] replayed {sum(pending.values())} submissions from WAL")
        self.batch.start()

    def shutdown(self) -> None:
        self.batch.stop()

    # --- read path ---------------------------------------------------------
    def suggest(self, prefix: str, mode: str = "basic") -> dict:
        p = normalize(prefix)
        if p == "":
            return {"prefix": p, "mode": mode, "suggestions": [], "source": "empty"}

        cache_key = f"{mode}:{p}"
        hit, value = self.cache.get(cache_key, route_key=p)
        if hit:
            return {"prefix": p, "mode": mode, "suggestions": value, "source": "cache"}

        # cache miss -> compute from the trie
        if mode == "trending":
            now = time.monotonic()
            scorer = self._make_scorer(now)
            suggestions = self.trie.suggest(p, config.MAX_SUGGESTIONS, scorer=scorer)
        else:
            suggestions = self.trie.suggest(p, config.MAX_SUGGESTIONS)

        self.cache.set(cache_key, suggestions, route_key=p)
        return {"prefix": p, "mode": mode, "suggestions": suggestions, "source": "store"}

    def _make_scorer(self, now: float):
        def scorer(query: str) -> float:
            rec = self.records.get(query)
            if rec is None:
                return 0.0
            return ranking.score(rec, now)
        return scorer

    # --- write path --------------------------------------------------------
    def search(self, query: str) -> dict:
        q = normalize(query)
        if q:
            self.batch.submit(q)  # buffered; flushed in batches
        return {"message": "Searched"}

    def _apply_flush(self, increments: dict[str, int], now: float) -> None:
        """Called by the BatchWriter: persist a batch, refresh index + recency, invalidate cache."""
        results = self.store.apply_increments(increments, now)
        with self._records_lock:
            for query, new_count in results:
                self.trie.upsert(query, new_count)
                rec = self.records.get(query)
                if rec is None:
                    rec = QueryRecord(query=query)
                    self.records[query] = rec
                rec.count = new_count
                ranking.apply_hits(rec, increments[query], now)
                self._active.add(query)
        self._invalidate(increments.keys())

    def _invalidate(self, queries) -> None:
        """Delete cached suggestions for every prefix of each changed query (both modes).

        Bounded by query length. Combined with the TTL, this keeps suggestions
        fresh shortly after a search without a global cache flush.
        """
        for q in queries:
            for i in range(1, len(q) + 1):
                prefix = q[:i]
                self.cache.delete(f"basic:{prefix}", route_key=prefix)
                self.cache.delete(f"trending:{prefix}", route_key=prefix)

    # --- trending ----------------------------------------------------------
    def trending(self, k: int = None) -> list[dict]:
        """Top queries by *current* recency score (decayed recent hits)."""
        k = k or config.TRENDING_SIZE
        now = time.monotonic()
        scored = []
        with self._records_lock:
            stale = []
            for q in self._active:
                rec = self.records.get(q)
                if rec is None:
                    continue
                recent = ranking.decayed_recent(rec, now)
                if recent < 1e-3:
                    stale.append(q)  # cooled off -> drop from the active set
                    continue
                scored.append((recent, rec.count, q))
            for q in stale:
                self._active.discard(q)
        scored.sort(key=lambda t: (-t[0], -t[1], t[2]))
        return [
            {"query": q, "count": c, "recent_score": round(r, 4)}
            for r, c, q in scored[:k]
        ]

    # --- debug / stats -----------------------------------------------------
    def cache_debug(self, prefix: str, mode: str = "basic") -> dict:
        p = normalize(prefix)
        owner = self.cache.owner_name(p)
        cache_key = f"{mode}:{p}"
        hit, value = self.cache.get(cache_key, route_key=p)
        return {
            "prefix": p,
            "mode": mode,
            "owner_node": owner,
            "result": "hit" if hit else "miss",
            "cached_suggestions": value if hit else None,
            "ring_vnodes_per_node": self.cache.ring.replicas,
        }

    def stats(self) -> dict:
        return {
            "cache": self.cache.stats(),
            "store": self.store.stats(),
            "batch": self.batch.stats(),
            "index": {"trie_queries": self.trie.num_queries, "records": len(self.records)},
        }
