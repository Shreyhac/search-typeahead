"""Shared test fixtures. Sets env to temp paths BEFORE app.config is imported."""
import os
import tempfile
from pathlib import Path

import pytest

# Point the app at throwaway temp files and a fast batch cadence for tests.
_TMP = Path(tempfile.mkdtemp(prefix="typeahead-test-"))
os.environ["TYPEAHEAD_DB"] = str(_TMP / "test.db")
os.environ["TYPEAHEAD_DATASET"] = str(_TMP / "dataset.csv")
os.environ["TYPEAHEAD_WAL"] = str(_TMP / "test.wal")
os.environ["TYPEAHEAD_BATCH_INTERVAL"] = "0.2"
os.environ["TYPEAHEAD_BATCH_SIZE"] = "50"
os.environ["TYPEAHEAD_CACHE_TTL"] = "5"
os.environ["TYPEAHEAD_BATCH_WAL"] = "0"  # WAL recovery is tested explicitly elsewhere

# Point the cache layer at fakeredis so the suite needs no running Redis/Docker.
# Each logical node gets its own independent fake server (separate keyspaces),
# exactly mirroring three real Redis instances.
import fakeredis  # noqa: E402
import app.cache as _cache  # noqa: E402

_cache.make_client = lambda name, url: fakeredis.FakeStrictRedis()

SMALL_DATASET = [
    ("iphone", 100000), ("iphone 15", 85000), ("iphone charger", 60000),
    ("iphone case", 40000), ("ipad", 70000), ("ipad pro", 30000),
    ("java tutorial", 40000), ("javascript", 90000), ("javascript array", 25000),
    ("python", 95000), ("python tutorial", 70000), ("python list", 30000),
    ("machine learning", 60000), ("macbook", 55000), ("macbook air", 35000),
]


@pytest.fixture(scope="session", autouse=True)
def _write_small_dataset():
    import csv
    path = Path(os.environ["TYPEAHEAD_DATASET"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["query", "count"])
        w.writerows(SMALL_DATASET)
    yield


@pytest.fixture
def tmp_store():
    from app.store import Store
    p = _TMP / f"store-{os.urandom(4).hex()}.db"
    s = Store(p)
    yield s
    s.close()
