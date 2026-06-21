"""Cache tests. The cluster is Redis-backed; conftest points `cache.make_client`
at fakeredis, so each logical node is an independent in-memory Redis (no Docker
needed for the suite)."""
import time

from app.cache import CacheCluster


def make_cluster(ttl=5.0, cap=1000):
    return CacheCluster(["c0", "c1", "c2"], vnodes=100, ttl=ttl, capacity_per_node=cap)


def test_set_get_hit_and_miss():
    c = make_cluster()
    hit, val = c.get("basic:iph", route_key="iph")
    assert hit is False and val is None
    c.set("basic:iph", [{"query": "iphone"}], route_key="iph")
    hit, val = c.get("basic:iph", route_key="iph")
    assert hit is True and val[0]["query"] == "iphone"


def test_ttl_expiry():
    c = make_cluster(ttl=0.1)
    c.set("basic:a", [1], route_key="a")
    assert c.get("basic:a", route_key="a")[0] is True
    time.sleep(0.15)
    assert c.get("basic:a", route_key="a")[0] is False  # native Redis TTL expired it


def test_route_key_keeps_variants_on_same_node():
    c = make_cluster()
    owner = c.owner_name("iph")
    c.set("basic:iph", [1], route_key="iph")
    c.set("trending:iph", [2], route_key="iph")
    # both keys must live on the SAME owning Redis node for that prefix
    assert c.nodes[owner].size() >= 2
    assert c.owner_name("iph") == owner


def test_invalidation_deletes_from_owning_node():
    c = make_cluster()
    c.set("basic:a", [1], route_key="a")
    assert c.get("basic:a", route_key="a")[0] is True
    assert c.delete("basic:a", route_key="a") is True  # explicit invalidation
    assert c.get("basic:a", route_key="a")[0] is False


def test_stats_hit_rate():
    c = make_cluster()
    c.set("basic:a", [1], route_key="a")
    c.get("basic:a", route_key="a")   # hit
    c.get("basic:b", route_key="b")   # miss
    s = c.stats()
    assert s["backend"] == "redis"
    assert s["total_hits"] == 1 and s["total_misses"] == 1
    assert s["overall_hit_rate"] == 0.5
