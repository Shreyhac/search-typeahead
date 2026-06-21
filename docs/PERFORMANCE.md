# Performance Report

All numbers measured locally (Apple Silicon, Python 3.14, single uvicorn worker),
dataset = 120,000 distinct queries, cache = 3 Redis nodes (ports 6379/6380/6381).
Reproduce with `make redis-up`, `make bench`, and `make demo-hash`.

---

## 1. Suggestion latency

Server-side compute time for `GET /suggest` (`GET /stats → suggest_latency`), over
~3,000 requests. This **includes the Redis round-trip** on a cache hit:

| Percentile | Latency |
|-----------|---------|
| p50 | **0.165 ms** |
| p95 | **0.257 ms** |
| p99 | **0.518 ms** |
| avg | 0.198 ms |
| max | 7.97 ms |

> On a hit the hot path is a single **Redis `GET`** over a localhost socket; on a miss
> it is an in-memory trie lookup — **never a disk read**. The ~0.2 ms above is the cost
> of a genuinely distributed cache (a network round-trip) versus an in-process map.
> Under the concurrent client benchmark (16 threads) wall-clock p50 ≈ 11 ms / p95 ≈
> 17 ms — dominated by the Python client threadpool + GIL + HTTP overhead, **not**
> server work.

---

## 2. Cache effectiveness

Hot-prefix mix (80% of requests reuse a small hot set), 3,000 requests:

| Metric | Result |
|--------|--------|
| Overall cache hit rate | **98.6%** |
| DB reads while serving suggestions | **0** |
| DB reads total (lifetime) | 1 (the startup index load) |

Per-node (consistent-hash sharding spreads keys across the 3 Redis instances):

```
cache-0 (:6379): size=20  hits=1806  misses=22  hit_rate=0.988
cache-1 (:6380): size=12  hits=772   misses=12  hit_rate=0.985
cache-2 (:6381): size=6   hits=400   misses=8   hit_rate=0.980
```

The suggestion hot path never touches SQLite after startup: a hit returns from a Redis
node; a miss computes from the in-memory trie. SQLite is read only to build the index
at boot and is written only by batch flushes.

---

## 3. Batch write reduction

1,300 search submissions across a handful of queries, single flush window:

| Metric | Result |
|--------|--------|
| Submissions accepted | 1,300 |
| Actual DB row writes | 12 |
| **Write reduction** | **~108× fewer DB writes** |

The ratio scales with traffic skew: the more repeated queries within a flush window,
the fewer row writes. Under the load test, ~100×+ reduction is typical.

---

## 4. Consistent hashing

100,000 prefix keys across 3 nodes (150 virtual nodes each):

```
=== Key distribution ===
  cache-0: 37284 keys (+11.9% vs mean)
  cache-1: 31447 keys (-5.7%  vs mean)
  cache-2: 31269 keys (-6.2%  vs mean)

=== Add a 4th node: keys remapped ===
  consistent hashing : 22.61%   (ideal ≈ 1/4 = 25%)
  naive  hash % N     : 74.99%   (why modulo hashing is unusable for caches)
  keys churned between existing nodes: 0   (only keys moving TO the new node)
```

Adding a node moves ~23% of keys (all of them onto the new node) versus ~75% for
naïve modulo hashing — i.e. consistent hashing preserves ~3× more of the warm cache
during a scaling event.

---

## 5. Batch-write durability (crash trade-off)

`scripts/crash_demo.py` launches a real server, buffers 25 un-flushed searches, then
**`kill -9`s the process before a flush** and restarts — for both WAL settings:

```
WAL OFF: expected 26, got 1   -> LOST 25 searches   (in-memory buffer gone on crash)
WAL ON : expected 26, got 26  -> recovered (no loss) (replayed from the write-ahead log)
```

This is the concrete evidence for "what happens if the application crashes before a
batch is flushed." WAL ON trades one fsync per search for crash durability; WAL OFF is
faster but loses the un-flushed window. Reproduce with `make demo-crash`.

## 6. UI debounce (fewer backend calls)

Measured with headless Chrome (Puppeteer), typing "machine learning" (16 keystrokes)
at a fast pace:

| Keystrokes | `/suggest` calls fired |
|-----------|------------------------|
| 16 | **1** |

The 140 ms debounce collapses a burst of keystrokes into a single request, satisfying
§4.1 ("avoid unnecessary backend calls"). Slower typing with pauses fires a few more,
but always far fewer than one-per-keystroke.

## 7. Test coverage

47 automated tests (`make test`), including: prefix matching & ordering, all edge cases,
cache hit/miss/TTL/LRU, consistent-hash distribution & minimal remap, recency decay math,
batch aggregation/flush/WAL recovery, **new-query insert path**, **index↔DB consistency**,
and **concurrency** (no lost updates under 16 parallel writers; parallel read/write safety).

## 8. How to reproduce

```bash
make setup
make redis-up              # 3 Redis cache nodes (Docker)
make dataset && make ingest
make run &                 # start the server
sleep 3
make demo-hash             # section 4 numbers (consistent hashing)
make demo-crash            # section 5 numbers (batch-write durability)
make bench                 # sections 1–3 numbers (latency / cache / batch)
make test                  # section 7 (47 tests)
curl -s localhost:8000/stats | python3 -m json.tool   # live metrics
```
