"""
Performance benchmark against a running server.

Measures:
  - /suggest latency (p50/p95/p99) under a realistic prefix mix (with repeats so
    the cache is exercised),
  - cache hit rate, DB read/write counts (from /stats),
  - batch write-reduction (submissions vs actual DB row writes).

Usage:
    ./.venv/bin/python scripts/bench.py --base http://127.0.0.1:8077 --requests 3000
"""
from __future__ import annotations

import argparse
import random
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

PREFIXES = [
    "ip", "iph", "ipho", "java", "javas", "py", "pyth", "mac", "macb", "doc",
    "dock", "red", "redi", "kaf", "post", "react", "aws", "azu", "sys", "lin",
    "mach", "deep", "gam", "mech", "clo", "kub", "ter", "mon", "ela", "spr",
]


def measure_latency(base: str, n: int, concurrency: int) -> list[float]:
    # 80% of requests reuse a small hot set (cache hits), 20% are spread out.
    hot = PREFIXES[:8]
    work = []
    for _ in range(n):
        work.append(random.choice(hot) if random.random() < 0.8 else random.choice(PREFIXES))

    latencies: list[float] = []
    client = httpx.Client(base_url=base, timeout=10.0)

    def one(prefix: str) -> float:
        t = time.perf_counter()
        r = client.get("/suggest", params={"q": prefix})
        r.raise_for_status()
        return (time.perf_counter() - t) * 1000.0

    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        latencies = list(ex.map(one, work))
    client.close()
    return latencies


def pct(data: list[float], p: float) -> float:
    data = sorted(data)
    idx = min(len(data) - 1, int(round((p / 100) * (len(data) - 1))))
    return data[idx]


def bench_batch_writes(base: str, total: int) -> None:
    client = httpx.Client(base_url=base, timeout=10.0)
    queries = ["iphone", "ipad", "macbook", "python", "react"]
    for _ in range(total):
        client.post("/search", json={"query": random.choice(queries)})
    client.post("/admin/flush")
    time.sleep(0.3)
    batch = client.get("/stats").json()["batch"]
    client.close()
    print("\n--- Batch write reduction ---")
    print(f"  submissions accepted : {batch['submissions']}")
    print(f"  DB row writes        : {batch['rows_written']}")
    print(f"  reduction ratio      : {batch['write_reduction_ratio']}x "
          f"(searches per actual DB write)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8077")
    ap.add_argument("--requests", type=int, default=3000)
    ap.add_argument("--concurrency", type=int, default=16)
    args = ap.parse_args()

    client = httpx.Client(base_url=args.base, timeout=10.0)
    before = client.get("/stats").json()
    client.close()

    lat = measure_latency(args.base, args.requests, args.concurrency)

    client = httpx.Client(base_url=args.base, timeout=10.0)
    after = client.get("/stats").json()
    client.close()

    print(f"=== /suggest latency over {len(lat)} requests "
          f"(concurrency {args.concurrency}) ===")
    print(f"  p50 : {pct(lat,50):.3f} ms")
    print(f"  p95 : {pct(lat,95):.3f} ms")
    print(f"  p99 : {pct(lat,99):.3f} ms")
    print(f"  avg : {statistics.mean(lat):.3f} ms")
    print(f"  max : {max(lat):.3f} ms")

    c = after["cache"]
    s_before, s_after = before["store"], after["store"]
    print("\n--- Cache effectiveness (delta over this run) ---")
    dh = c["total_hits"]
    print(f"  overall hit rate (cumulative) : {c['overall_hit_rate']*100:.1f}%")
    print(f"  DB reads during run           : {s_after['db_reads'] - s_before['db_reads']}")
    print(f"  (a DB/trie compute happens only on cache miss)")
    for node in c["nodes"]:
        print(f"    {node['node']}: size={node['size']} hits={node['hits']} "
              f"misses={node['misses']} hit_rate={node['hit_rate']}")

    bench_batch_writes(args.base, 1000)


if __name__ == "__main__":
    main()
