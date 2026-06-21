# Architecture & Design Rationale

This document explains **every major design choice** and the **trade-offs** behind
it, mapped to the assignment requirements. It doubles as viva preparation.

---

## 1. Components and why each exists

| Component | File | Responsibility | Why this choice |
|-----------|------|----------------|-----------------|
| Primary store | `store.py` | Durable source of truth: `query → count` | SQLite = zero-setup, single file, real SQL so we can count DB reads/writes. Access pattern (point upsert + prefix range scan) maps to any production KV/SQL store. |
| In-memory index | `trie.py` | Fast prefix → top-k lookup | Typeahead is read-heavy and latency-critical. A trie makes prefix lookup `O(len(prefix))`; caching top-k at each node avoids subtree traversal. |
| Recency model | `ranking.py` | Time-decayed recent-hit score | Enables "trending" ranking without letting short spikes dominate forever. |
| Distributed cache | `cache.py` | 3 **Redis** instances (one Docker container each), native TTL + `allkeys-lru`, with per-node hit/miss stats | Serves repeated prefixes from Redis (~0.2 ms); bounds memory; satisfies the distributed-cache + consistent-hashing requirement. |
| Hash ring | `consistent_hash.py` | Map prefix → owning **Redis** node | Adding/removing a node remaps only ~K/N keys instead of all keys. |
| Batch writer | `batch_writer.py` | Buffer + aggregate + flush search counts | Avoids a synchronous DB write per search; collapses repeats. |
| Orchestration | `service.py` | Wires the read/write paths together | Single place that expresses cache-aside reads and batched writes. |

---

## 2. The read path — cache-aside (lazy loading)

```
GET /suggest?q=iph
  prefix = normalize("iph")                # lowercase + trim
  node   = ring.get_node("iph")            # consistent hashing picks the owner
  hit, value = node.get("basic:iph")
  if hit:  return value                    # ~microseconds
  result = trie.suggest("iph", k=10)       # miss: compute from in-memory index
  node.set("basic:iph", result, ttl=30s)   # populate cache
  return result
```

Each `node` above is a **real Redis instance** (see `docker-compose.yml`): `node.get`
is a Redis `GET`, `node.set(..., ttl)` is `SET … PX` with native Redis expiry, and the
consistent-hash ring picks which of the three Redis servers owns the prefix.

**Why cache-aside** (vs read-through / write-through)? It is the simplest, most
battle-tested pattern (Amazon/Facebook/Netflix default): the app stays in control,
it degrades gracefully if the cache fails (just recompute), and it pairs naturally
with TTL + explicit invalidation. We never serve unbounded-stale data because
**every cache key has a TTL** and writes invalidate affected prefixes.

**Why route by the prefix, not the full cache key?** The cache key is
`"{mode}:{prefix}"` but routing uses just the **prefix**. This keeps the basic and
trending variants of the same prefix on the **same node**, so `/cache/debug?prefix=p`
describes a single, consistent owner — matching the assignment's "which cache node
owns a prefix key".

---

## 3. The trie and top-k per node

A naive prefix search would, after walking to the prefix node, still have to visit
every descendant to find the most popular completions. Instead **each trie node
stores a small "candidate pool"** — the top-C descendant queries by all-time count
(C = 50). Serving a prefix is then "read this node's pool, return the best k".

- **Basic ranking:** the pool is sorted by count → return top 10. This is **exact**
  because the pool always holds the C highest counts (C ≥ 10).
- **Trending ranking:** re-score the ≤ C pooled candidates with the recency-aware
  scorer at query time. C is small, so re-ranking is trivial.

**Why this is correct & cheap to maintain:** counts only ever **increase** (searches
add). Every count change re-evaluates the query against the pool on each node along
its path, so the pool stays current. Cost per update is `O(len(query) × C)`.

**Trade-off:** the trending re-rank only considers a prefix's top-C-by-count pool, so
a brand-new query with near-zero historical count under a very broad prefix might not
be in that pool. The global `/trending` endpoint covers spikes regardless of prefix.
This is a deliberate latency/complexity trade (documented, not accidental).

---

## 4. Consistent hashing (requirement 6)

**Problem with `hash(key) % N`:** changing N from 3 → 4 remaps ~75% of keys (measured
in `scripts/consistent_hash_demo.py`), wiping most of the cache on every scaling event.

**Ring solution:** nodes and keys are placed on a circular space `0 … 2³²-1` (MD5 of
the id, first 32 bits). A key is owned by the first node found **clockwise**. Adding a
node only steals keys from the segment between it and its predecessor → only ~1/(N+1)
of keys move (measured ~23% when going 3→4, 0 churn between existing nodes).

**Virtual nodes:** each physical node is placed at `replicas = 150` ring positions.
Without this, three nodes would chop the ring into three uneven arcs (hot spots).
With ~150 replicas the load imbalance drops to roughly ±10%. More replicas → more
even, at the cost of memory and `add/remove` time.

**Complexity:** `get_node` is `O(log V)` (binary search over the sorted ring),
`add/remove_node` is `O(R log V)`, where `V = nodes × replicas`.

---

## 5. Trending searches — the five required explanations (section 7)

The enhanced ranking is served by the **same** `GET /suggest` API with `mode=trending`.

**(1) How recent searches are tracked.**
Each query has a `recent_hits` counter that is **exponentially time-decayed**. On each
search we first decay the old value to "now", then add the new hits:
`recent_hits = recent_hits × 0.5^(elapsed / H) + new_hits`, with half-life `H` (default
1 hour). We store `recent_hits` and the `last_update` timestamp per query.

**(2) How recent activity affects ranking.**
The ranking score combines history and recency:
`score = BASE_WEIGHT × log10(1 + count) + RECENCY_WEIGHT × decayed_recent_hits`.
`log10(count)` compresses the huge count range (1 … 10⁶) so the recency term is on a
comparable scale and actually moves results. A query searched a lot in the last few
minutes can leapfrog a slightly-more-popular-but-stale query.

**(3) How we avoid permanently over-ranking a short-lived spike.**
Because the recency term **halves every H seconds**, a query that spikes and goes quiet
sees its recency contribution fade to ≈ 0 after a few half-lives, leaving only the
historical `log10(count)` term. So a brief viral query rises, then settles back — it
can never be permanently over-ranked. (Demonstrated: `docker 12 performance` jumps to
rank 0 in trending mode right after a spike, while basic mode leaves it at rank 9.)

**(4) How the cache is updated/invalidated when rankings change.**
Two mechanisms: (a) **TTL** — every cached suggestion expires (default 30 s), so
trending results are recomputed at least that often; (b) **explicit invalidation** —
when a batch flush changes a query's count, we delete the cache entries for **all
prefixes of that query** (both modes). Next read recomputes fresh. Bounded by query
length, and combined with TTL it keeps the cache from serving stale rankings.

**(5) Trade-offs between freshness, latency, and complexity.**
- Lower TTL / aggressive invalidation → fresher rankings, lower cache hit rate.
- Caching trending results at all → faster reads, but a short staleness window.
- Decaying per-query on read (our choice) is simple and accurate but means the
  trending re-rank is computed at query time (cheap: ≤ C candidates).
- We accept a small freshness lag (TTL + batch interval) in exchange for ~99% cache
  hit rate and microsecond reads.

---

## 6. Batch writes (section 8)

**Goal:** never write to SQLite synchronously per search.

```
POST /search "iphone"  -> buffer["iphone"] += 1   (in memory; optional WAL append)
                          return {"message":"Searched"}   immediately
background loop:        on (buffer size ≥ 200) OR (every 2 s):
                          increments = drain(buffer)        # repeats already aggregated
                          store.apply_increments(increments) # ONE transaction
                          refresh trie + recency, invalidate prefixes, truncate WAL
```

**Write reduction:** if "iphone" is searched 50 times in a window, that is **one** row
update (`+50`), not 50 writes. Measured ~**100×+** fewer DB writes under load.

**Failure trade-off (the part the rubric asks for):** if the process crashes after a
submission is buffered but **before** the next flush, those counts are lost. We provide
a dial:
- **WAL off** (`TYPEAHEAD_BATCH_WAL=0`): fastest (pure in-memory buffer), but a crash
  loses the un-flushed window.
- **WAL on** (default): every submission is appended to a write-ahead log file and
  fsync-flushed **before** being counted; on restart we replay the WAL into the store,
  then truncate it. Near-zero loss, at the cost of one sequential append per search.

This is the classic **durability vs throughput** dial. For a search-count system,
losing a couple of seconds of count increments is usually acceptable (counts are
statistical, not transactional), so the default batch interval is small and the WAL is
available when stronger durability is wanted.

---

## 7. Handling edge cases (requirement 4.1)

| Input | Behaviour |
|-------|-----------|
| Empty `q=""` | returns `[]` (UI shows trending instead) |
| Missing `q` | treated as empty → `[]` |
| Mixed case `"IPhone"` | normalized to lowercase → matches `iphone` |
| Leading/trailing spaces | trimmed |
| No matches `"zzzzz"` | returns `[]` (not an error) |
| More than 10 matches | capped at 10, sorted by rank |

---

## 8. What we would change to scale beyond a laptop

- The cache is already real **Redis** (3 nodes, one Docker container each). To scale
  further, point the same consistent-hashing client at a managed **Redis Cluster** or
  more shards across hosts — only the node URLs change, not the routing code.
- Replace SQLite with a sharded SQL store or a KV store (DynamoDB/Cassandra).
- Replace the in-memory batch buffer + WAL with **Kafka**: producers append search
  events to a partitioned log; a consumer group aggregates and flushes to the store.
  Kafka's durable, replayable log is exactly the WAL idea at cluster scale (offsets =
  our flush position). The trie would be sharded by prefix range (like the distributed
  trie + coordinator pattern) and rebuilt/updated from the log.
