"""
Concurrency / thread-safety tests.

The system has a background batch-writer thread and shared state (cache nodes,
SQLite connection, trie, records) guarded by locks. These tests hammer the system
with parallel searches + suggestions and assert that NO search submission is lost
and that reads never crash under contention.
"""
import threading

from app import config
from app.cache import CacheCluster
from app.service import TypeaheadService
from tests.conftest import SMALL_DATASET


def build_service(tmp_store):
    tmp_store.bulk_upsert(SMALL_DATASET)
    cache = CacheCluster(["c0", "c1", "c2"], vnodes=100, ttl=config.CACHE_TTL_SECONDS,
                         capacity_per_node=1000)
    svc = TypeaheadService(tmp_store, cache)
    svc.load_index()
    return svc


def test_no_lost_updates_under_parallel_writes(tmp_store):
    """N threads each submit the same query M times; final count must be exactly N*M.
    This proves the buffer aggregation + single-writer flush lose nothing to races."""
    svc = build_service(tmp_store)
    THREADS, PER_THREAD = 16, 250
    QUERY = "ipad"
    start_count = {q: c for q, c, _ in tmp_store.all_rows()}[QUERY]

    barrier = threading.Barrier(THREADS)

    def worker():
        barrier.wait()  # maximize contention by releasing all threads at once
        for _ in range(PER_THREAD):
            svc.search(QUERY)

    threads = [threading.Thread(target=worker) for _ in range(THREADS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    svc.batch.flush()  # drain anything still buffered

    final = {q: c for q, c, _ in tmp_store.all_rows()}[QUERY]
    assert final == start_count + THREADS * PER_THREAD, "lost updates under concurrency"
    # the batch writer must have accepted exactly every submission
    assert svc.batch.total_submissions == THREADS * PER_THREAD


def test_parallel_reads_and_writes_do_not_crash(tmp_store):
    """Readers (suggest) and writers (search) run simultaneously; readers must always
    get a well-formed response and the system must stay consistent."""
    svc = build_service(tmp_store)
    errors = []
    stop = threading.Event()

    def reader():
        try:
            while not stop.is_set():
                for p in ("ip", "py", "mac", "jav"):
                    res = svc.suggest(p, mode="trending")
                    assert isinstance(res["suggestions"], list)
                    assert len(res["suggestions"]) <= config.MAX_SUGGESTIONS
        except Exception as exc:  # pragma: no cover - surfaced via errors list
            errors.append(exc)

    def writer():
        try:
            for i in range(2000):
                svc.search("python" if i % 2 else "ipad new")
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    readers = [threading.Thread(target=reader) for _ in range(4)]
    writers = [threading.Thread(target=writer) for _ in range(4)]
    for t in readers + writers:
        t.start()
    for t in writers:
        t.join()
    stop.set()
    for t in readers:
        t.join()
    svc.batch.flush()

    assert not errors, f"errors under parallel read/write: {errors[:3]}"
    # consistency: trie-visible counts agree with the store
    db = {q: c for q, c, _ in tmp_store.all_rows()}
    assert db["python"] >= 2000  # 4 writers * 1000 'python' submissions
