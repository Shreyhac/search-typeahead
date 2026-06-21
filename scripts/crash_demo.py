"""
Live crash / durability demo for the batch-write failure trade-off (rubric §8).

It launches a REAL server, submits searches that sit un-flushed in the buffer, then
hard-kills the process (kill -9) BEFORE a flush — simulating a crash. It then
restarts and checks whether the counts survived.

Two scenarios, side by side:
  - WAL OFF: the un-flushed buffer is in memory only -> a crash LOSES those searches.
  - WAL ON : each submission is appended+fsynced to a write-ahead log first -> on
             restart the server replays the WAL and RECOVERS the searches.

This is the concrete evidence behind "what happens if the application crashes before
a batch is flushed."

Usage:
    ./.venv/bin/python scripts/crash_demo.py
"""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent.parent
PY = str(REPO / ".venv" / "bin" / "python")
UVICORN = str(REPO / ".venv" / "bin" / "uvicorn")
QUERY = "crash test query"
N = 25


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_ready(base: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/stats", timeout=1.0).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError("server did not become ready")


def start_server(env: dict, port: int) -> subprocess.Popen:
    return subprocess.Popen(
        [UVICORN, "app.main:app", "--host", "127.0.0.1", "--port", str(port),
         "--log-level", "error"],
        cwd=str(REPO), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def run_scenario(label: str, use_wal: bool) -> tuple[int, int]:
    """Return (count_before_crash, count_after_restart) for the QUERY."""
    tmp = Path(tempfile.mkdtemp(prefix=f"crash-{'wal' if use_wal else 'nowal'}-"))
    port = free_port()
    base = f"http://127.0.0.1:{port}"

    env = dict(os.environ)
    env.update({
        "TYPEAHEAD_DB": str(tmp / "t.db"),
        "TYPEAHEAD_WAL": str(tmp / "t.wal"),
        "TYPEAHEAD_DATASET": str(tmp / "none.csv"),   # no auto-ingest
        "TYPEAHEAD_BATCH_INTERVAL": "9999",            # never auto-flush during the window
        "TYPEAHEAD_BATCH_SIZE": "100000",              # never size-flush
        "TYPEAHEAD_BATCH_WAL": "1" if use_wal else "0",
    })

    print(f"\n=== Scenario: {label} (WAL {'ON' if use_wal else 'OFF'}) ===")
    proc = start_server(env, port)
    try:
        wait_ready(base)
        # seed the query so it exists with a known starting count, via a flush
        httpx.post(f"{base}/search", json={"query": QUERY})
        httpx.post(f"{base}/admin/flush")              # persist count = 1
        # now submit N more that will sit UN-FLUSHED in the buffer
        for _ in range(N):
            httpx.post(f"{base}/search", json={"query": QUERY})
        before = httpx.get(f"{base}/stats").json()["batch"]["submissions"]
        print(f"  submitted {N} more searches (buffered, NOT flushed). "
              f"batch.submissions={before}")
    finally:
        # hard crash: SIGKILL, no graceful shutdown, no flush
        proc.send_signal(signal.SIGKILL)
        proc.wait()
    print("  >>> process KILLED (kill -9) before flush <<<")

    # restart against the same DB + WAL
    proc2 = start_server(env, port)
    try:
        wait_ready(base)
        after = httpx.get(f"{base}/suggest", params={"q": QUERY[:5]}).json()
        # read the persisted count straight from suggestions
        count = next((s["count"] for s in after["suggestions"] if s["query"] == QUERY), 0)
        print(f"  after restart: persisted count for '{QUERY}' = {count}")
    finally:
        proc2.send_signal(signal.SIGTERM)
        proc2.wait()

    expected_if_recovered = 1 + N
    if count >= expected_if_recovered:
        print(f"  RESULT: RECOVERED — all {N} un-flushed searches survived the crash.")
    else:
        lost = expected_if_recovered - count
        print(f"  RESULT: LOST {lost} searches (count {count}, expected {expected_if_recovered}). "
              f"This is the durability trade-off.")
    return expected_if_recovered, count


def main() -> None:
    print("Batch-write crash/durability demo — submitting then kill -9 before flush.")
    exp_off, got_off = run_scenario("no durability log", use_wal=False)
    exp_on, got_on = run_scenario("write-ahead log", use_wal=True)

    print("\n================ SUMMARY ================")
    print(f"  WAL OFF: expected {exp_off}, got {got_off}  -> "
          f"{'LOST ' + str(exp_off - got_off) if got_off < exp_off else 'no loss'}")
    print(f"  WAL ON : expected {exp_on}, got {got_on}  -> "
          f"{'recovered (no loss)' if got_on >= exp_on else 'LOST ' + str(exp_on - got_on)}")
    print("  Trade-off: WAL ON trades one fsync per search for crash durability;")
    print("             WAL OFF is faster but loses the un-flushed window on crash.")
    # exit non-zero if the demo did not behave as designed
    ok = got_off < exp_off and got_on >= exp_on
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
