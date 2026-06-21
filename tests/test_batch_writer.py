import time
from pathlib import Path

from app.batch_writer import BatchWriter


def test_aggregates_and_flushes_on_size():
    flushed = {}

    def on_flush(increments, now):
        flushed.update(increments)

    bw = BatchWriter(on_flush, max_size=3, flush_interval=100, use_wal=False)
    bw.start()
    bw.submit("iphone")
    bw.submit("iphone")
    bw.submit("ipad")  # buffer now has 2 distinct keys -> size threshold (distinct) reached
    # size threshold counts distinct buffered keys; submit one more distinct to trip it
    bw.submit("mac")
    time.sleep(0.2)
    bw.stop()
    assert flushed.get("iphone") == 2
    assert flushed.get("ipad") == 1


def test_flush_on_interval():
    seen = {}
    bw = BatchWriter(lambda inc, now: seen.update(inc), max_size=10_000, flush_interval=0.15, use_wal=False)
    bw.start()
    bw.submit("python")
    time.sleep(0.3)
    bw.stop()
    assert seen.get("python") == 1


def test_write_reduction_ratio():
    bw = BatchWriter(lambda inc, now: None, max_size=10_000, flush_interval=100, use_wal=False)
    for _ in range(50):
        bw.submit("iphone")
    for _ in range(30):
        bw.submit("ipad")
    bw.flush()
    stats = bw.stats()
    assert stats["submissions"] == 80
    assert stats["rows_written"] == 2          # 80 searches -> 2 row writes
    assert stats["write_reduction_ratio"] == 40.0


def test_wal_recovery(tmp_path: Path):
    wal = tmp_path / "recover.wal"
    bw = BatchWriter(lambda inc, now: None, max_size=10_000, flush_interval=100,
                     wal_path=wal, use_wal=True)
    bw.submit("crash1")
    bw.submit("crash1")
    bw.submit("crash2")
    # simulate crash: never flushed. New writer recovers from the same WAL.
    bw2 = BatchWriter(lambda inc, now: None, max_size=10, flush_interval=100,
                      wal_path=wal, use_wal=True)
    recovered = bw2.recover()
    assert recovered == {"crash1": 2, "crash2": 1}
