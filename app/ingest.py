"""
Dataset ingestion: load (query, count) rows from CSV into the SQLite store.

Run as a CLI to (re)build the database:
    python -m app.ingest --dataset data/dataset.csv
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

from . import config
from .store import Store


def load_csv(store: Store, path: Path, batch: int = 5000) -> int:
    total = 0
    with open(path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        chunk: list[tuple[str, int]] = []
        for row in reader:
            query = (row.get("query") or "").strip().lower()
            if not query:
                continue
            try:
                count = int(row.get("count") or 0)
            except ValueError:
                count = 0
            chunk.append((query, count))
            if len(chunk) >= batch:
                store.bulk_upsert(chunk)
                total += len(chunk)
                chunk = []
        if chunk:
            store.bulk_upsert(chunk)
            total += len(chunk)
    return total


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", type=str, default=str(config.DATASET_PATH))
    ap.add_argument("--db", type=str, default=str(config.DB_PATH))
    args = ap.parse_args()

    store = Store(Path(args.db))
    n = load_csv(store, Path(args.dataset))
    print(f"Ingested {n} rows into {args.db} (distinct rows now: {store.count_rows()})")
    store.close()


if __name__ == "__main__":
    main()
