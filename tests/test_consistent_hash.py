from app.consistent_hash import ConsistentHashRing


def test_deterministic_routing():
    ring = ConsistentHashRing(["a", "b", "c"], replicas=100)
    assert ring.get_node("iphone") == ring.get_node("iphone")


def test_empty_ring_returns_none():
    assert ConsistentHashRing([], replicas=10).get_node("x") is None


def test_distribution_is_reasonably_balanced():
    ring = ConsistentHashRing(["a", "b", "c", "d"], replicas=200)
    keys = [f"prefix-{i}" for i in range(8000)]
    dist = ring.distribution(keys)
    mean = sum(dist.values()) / len(dist)
    # with 200 vnodes/node, no node should be wildly off the mean
    for count in dist.values():
        assert abs(count - mean) / mean < 0.35


def test_minimal_remap_on_node_removal():
    nodes = ["a", "b", "c", "d", "e"]
    ring = ConsistentHashRing(nodes, replicas=200)
    keys = [f"k-{i}" for i in range(10000)]
    before = {k: ring.get_node(k) for k in keys}
    ring.remove_node("c")
    after = {k: ring.get_node(k) for k in keys}
    moved = sum(1 for k in keys if before[k] != after[k])
    # only keys owned by 'c' (~1/5) should move; allow generous slack
    assert moved / len(keys) < 0.30
    # none of the keys that didn't belong to 'c' should have moved
    for k in keys:
        if before[k] != "c":
            assert after[k] == before[k]


def test_more_vnodes_improves_balance():
    keys = [f"key-{i}" for i in range(5000)]

    def imbalance(replicas):
        ring = ConsistentHashRing(["a", "b", "c"], replicas=replicas)
        d = ring.distribution(keys)
        mean = sum(d.values()) / len(d)
        return max(abs(v - mean) for v in d.values()) / mean

    assert imbalance(200) <= imbalance(5) + 0.05
