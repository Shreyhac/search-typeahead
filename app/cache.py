"""
Distributed cache layer backed by REAL Redis instances.

The cache is sharded across N independent Redis servers (run as three Docker
containers on three ports — see `docker-compose.yml`). Each Redis is one
*logical cache node*. A `CacheCluster` owns the consistent-hash ring and routes
every prefix key to the Redis node that owns it — exactly how a real Redis
client shards keys across a fleet. Only the storage *behind* each logical node
changed (in-process dict -> Redis); the routing logic is unchanged.

Caching strategy: CACHE-ASIDE (lazy loading).
  read:  look in the owning Redis -> on miss, compute from the trie, then SET it.
  write: on a count change we DEL the affected prefixes, so the next read
         recomputes fresh data.

How the assignment's cache requirements map onto Redis:
  - expiry      : a native Redis TTL (PX) on every key — stale data never lives forever.
  - invalidation: an explicit DEL when a query's count changes.
  - LRU bound   : Redis `maxmemory` + `allkeys-lru` policy (set per container) — memory
                  can't grow unbounded.
  - distributed : one Redis per logical node, chosen by consistent hashing.

Tests do not need a running Redis: `cache.make_client` is a seam that the test
suite points at `fakeredis`, so `make test` runs fully in-process.
"""
from __future__ import annotations

import json
import threading
from typing import Any, Callable, Optional

from .consistent_hash import ConsistentHashRing

# Test seam. When set, called as make_client(name, url) -> a redis-like client.
# The test suite points this at fakeredis so the suite needs no running Redis.
make_client: Optional[Callable[[str, str], Any]] = None


def _build_client(name: str, url: str) -> Any:
    if make_client is not None:
        return make_client(name, url)
    import redis  # imported lazily so tests (fakeredis) never need the real lib reachable
    return redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)


class RedisCacheNode:
    """One logical cache node = one Redis server.

    Stores JSON-encoded suggestion lists with a per-key TTL. Keeps its own
    hit/miss counters in-process (Redis doesn't attribute hits to our keys), so
    the performance report can show a per-node hit rate.
    """

    def __init__(self, name: str, client: Any, capacity: int = 10_000):
        self.name = name
        self.client = client
        self.capacity = capacity
        self.hits = 0
        self.misses = 0
        self._lock = threading.Lock()

    def get(self, key: str) -> tuple[bool, Any]:
        raw = self.client.get(key)
        if raw is None:
            with self._lock:
                self.misses += 1
            return False, None
        with self._lock:
            self.hits += 1
        return True, json.loads(raw)

    def set(self, key: str, value: Any, ttl: float) -> None:
        # px = TTL in milliseconds; Redis expires the key natively (no sweeper needed).
        self.client.set(key, json.dumps(value), px=max(1, int(ttl * 1000)))

    def delete(self, key: str) -> bool:
        return bool(self.client.delete(key))

    def clear(self) -> None:
        self.client.flushdb()

    def size(self) -> int:
        try:
            return int(self.client.dbsize())
        except Exception:
            return 0

    def ping(self) -> None:
        self.client.ping()

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {
            "node": self.name,
            "size": self.size(),
            "capacity": self.capacity,
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / total, 4) if total else 0.0,
            "backend": "redis",
        }


class CacheCluster:
    """Routes prefix keys to Redis-backed logical cache nodes via consistent hashing."""

    def __init__(
        self,
        node_names: list[str],
        vnodes: int,
        ttl: float,
        capacity_per_node: int,
        urls: Optional[dict[str, str]] = None,
    ):
        self.ttl = ttl
        self.capacity_per_node = capacity_per_node
        self.ring = ConsistentHashRing(node_names, replicas=vnodes)
        urls = urls or {}
        self.nodes: dict[str, RedisCacheNode] = {
            name: RedisCacheNode(name, _build_client(name, urls.get(name, "")), capacity_per_node)
            for name in node_names
        }

    def connect_check(self) -> None:
        """Ping every node; raise a friendly error if any Redis is unreachable."""
        down = []
        for name, node in self.nodes.items():
            try:
                node.ping()
            except Exception:
                down.append(name)
        if down:
            raise RuntimeError(
                "Cannot reach Redis cache node(s): " + ", ".join(down) + ".\n"
                "Start the distributed cache first:  make redis-up   (docker compose up -d)\n"
                "or run three local redis-servers on ports 6379, 6380, 6381."
            )

    def _node_for(self, route_key: str) -> RedisCacheNode:
        return self.nodes[self.ring.get_node(route_key)]

    def owner_name(self, route_key: str) -> Optional[str]:
        return self.ring.get_node(route_key)

    def get(self, key: str, route_key: Optional[str] = None) -> tuple[bool, Any]:
        # `route_key` (the prefix) picks the node; `key` is the slot within it. This
        # keeps every variant of a prefix (basic vs trending) on the SAME Redis node,
        # so /cache/debug?prefix=<p> always describes one consistent owner.
        return self._node_for(route_key if route_key is not None else key).get(key)

    def set(self, key: str, value: Any, ttl: Optional[float] = None, route_key: Optional[str] = None) -> None:
        self._node_for(route_key if route_key is not None else key).set(
            key, value, self.ttl if ttl is None else ttl
        )

    def delete(self, key: str, route_key: Optional[str] = None) -> bool:
        return self._node_for(route_key if route_key is not None else key).delete(key)

    # --- operational helpers (scaling demo) --------------------------------
    def add_node(self, name: str, capacity: int, url: str = "") -> None:
        """Add a cache node at runtime. A Redis URL is required to actually serve
        from it (the offline `scripts/consistent_hash_demo.py` proves the remap math
        without needing a real server)."""
        if name in self.nodes:
            return
        if not url:
            raise ValueError(f"adding node '{name}' needs a Redis url (e.g. redis://127.0.0.1:6382)")
        self.nodes[name] = RedisCacheNode(name, _build_client(name, url), capacity)
        self.ring.add_node(name)

    def remove_node(self, name: str) -> None:
        if name in self.nodes:
            self.ring.remove_node(name)
            del self.nodes[name]

    def stats(self) -> dict:
        per_node = [n.stats() for n in self.nodes.values()]
        hits = sum(s["hits"] for s in per_node)
        misses = sum(s["misses"] for s in per_node)
        total = hits + misses
        return {
            "backend": "redis",
            "nodes": per_node,
            "total_hits": hits,
            "total_misses": misses,
            "overall_hit_rate": round(hits / total, 4) if total else 0.0,
            "ttl_seconds": self.ttl,
        }
