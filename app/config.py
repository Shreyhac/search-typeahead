"""
Central configuration for the Search Typeahead system.

Every tunable knob lives here so the design choices are easy to find and explain
in the viva. Values can be overridden with environment variables, which keeps the
app "easy to run locally" (Non-Functional requirement #1) while still configurable.
"""
from __future__ import annotations

import os
from pathlib import Path

# --- Paths -----------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"
DB_PATH = Path(os.getenv("TYPEAHEAD_DB", str(DATA_DIR / "typeahead.db")))
DATASET_PATH = Path(os.getenv("TYPEAHEAD_DATASET", str(DATA_DIR / "dataset.csv")))
WAL_PATH = Path(os.getenv("TYPEAHEAD_WAL", str(DATA_DIR / "search.wal")))


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


# --- Suggestions -----------------------------------------------------------
MAX_SUGGESTIONS = _int("TYPEAHEAD_MAX_SUGGESTIONS", 10)   # Problem statement: "10 suggestions"

# --- Distributed cache -----------------------------------------------------
# We model the cache as N *logical* nodes inside the process. Consistent hashing
# decides which node owns a given prefix key. Virtual nodes (replicas) smooth out
# the key distribution so no single node becomes a hot spot.
CACHE_NODES = [n for n in os.getenv("TYPEAHEAD_CACHE_NODES", "cache-0,cache-1,cache-2").split(",") if n]
CACHE_VNODES = _int("TYPEAHEAD_CACHE_VNODES", 150)       # 100-200 gives ~5-10% std-dev (research-backed)
CACHE_TTL_SECONDS = _float("TYPEAHEAD_CACHE_TTL", 30.0)  # every key expires -> no stale data forever
CACHE_CAPACITY_PER_NODE = _int("TYPEAHEAD_CACHE_CAPACITY", 10_000)  # LRU bound per node

# Each logical cache node is backed by a REAL Redis instance (one Docker container
# per node, see docker-compose.yml). URLs are positional: the i-th node uses the
# i-th URL. Defaults match the three containers on ports 6379/6380/6381.
CACHE_REDIS_URLS = [
    u.strip() for u in os.getenv(
        "TYPEAHEAD_REDIS_URLS",
        "redis://127.0.0.1:6379,redis://127.0.0.1:6380,redis://127.0.0.1:6381",
    ).split(",") if u.strip()
]


def redis_urls_by_node() -> dict[str, str]:
    """Map each cache-node name to its Redis URL (positional, wraps if fewer URLs)."""
    if not CACHE_REDIS_URLS:
        return {}
    return {name: CACHE_REDIS_URLS[i % len(CACHE_REDIS_URLS)] for i, name in enumerate(CACHE_NODES)}

# --- Batch writes ----------------------------------------------------------
# Search submissions are buffered and flushed in batches instead of writing to
# SQLite on every request. This trades a small window of durability for a large
# reduction in database writes.
BATCH_MAX_SIZE = _int("TYPEAHEAD_BATCH_SIZE", 200)        # flush once this many submissions buffered
BATCH_FLUSH_INTERVAL = _float("TYPEAHEAD_BATCH_INTERVAL", 2.0)  # ...or this many seconds, whichever first
BATCH_USE_WAL = os.getenv("TYPEAHEAD_BATCH_WAL", "1") != "0"   # append-only log for crash recovery

# --- Trending / recency-aware ranking --------------------------------------
# Effective score = base_weight * normalized_count + recency_weight * decayed_recent_hits
# The exponential half-life makes short-lived spikes fade instead of dominating forever.
RECENCY_HALF_LIFE_SECONDS = _float("TYPEAHEAD_HALF_LIFE", 3600.0)  # 1 hour
RECENCY_WEIGHT = _float("TYPEAHEAD_RECENCY_WEIGHT", 0.5)
BASE_WEIGHT = _float("TYPEAHEAD_BASE_WEIGHT", 1.0)
TRENDING_SIZE = _int("TYPEAHEAD_TRENDING_SIZE", 10)
