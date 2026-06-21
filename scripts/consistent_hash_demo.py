"""
Consistent-hashing behaviour demo (no server needed).

Shows:
  1. How 100k prefix keys distribute across cache nodes (load balance).
  2. That adding a node remaps only ~1/(N+1) of the keys (minimal disruption),
     unlike `hash % N` which would remap almost everything.

Usage:
    ./.venv/bin/python scripts/consistent_hash_demo.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.consistent_hash import ConsistentHashRing  # noqa: E402


def naive_mod_remap(keys, nodes_before, nodes_after) -> float:
    def owner(k, nodes):
        return nodes[hash(k) % len(nodes)]
    moved = sum(1 for k in keys if owner(k, nodes_before) != owner(k, nodes_after))
    return moved / len(keys)


def main() -> None:
    nodes = ["cache-0", "cache-1", "cache-2"]
    ring = ConsistentHashRing(nodes, replicas=150)
    keys = [f"prefix-{i}" for i in range(100_000)]

    print("=== 1. Key distribution across 3 nodes (150 vnodes each) ===")
    dist = ring.distribution(keys)
    mean = sum(dist.values()) / len(dist)
    for node, c in sorted(dist.items()):
        print(f"  {node}: {c:>6} keys  ({(c-mean)/mean*100:+.1f}% vs mean)")

    print("\n=== 2. Add 'cache-3' -> how many keys move? ===")
    before = {k: ring.get_node(k) for k in keys}
    ring.add_node("cache-3")
    after = {k: ring.get_node(k) for k in keys}
    moved = sum(1 for k in keys if before[k] != after[k])
    print(f"  consistent hashing : {moved/len(keys)*100:5.2f}% of keys remapped "
          f"(ideal ~= 1/4 = 25%)")

    mod_moved = naive_mod_remap(keys, ["cache-0", "cache-1", "cache-2"],
                                ["cache-0", "cache-1", "cache-2", "cache-3"])
    print(f"  naive hash % N     : {mod_moved*100:5.2f}% of keys remapped "
          f"(why modulo hashing is bad)")

    # verify every key that moved went TO the new node (no churn between old nodes)
    bad = sum(1 for k in keys if before[k] != after[k] and after[k] != "cache-3")
    print(f"  keys that churned between existing nodes: {bad} (should be 0)")


if __name__ == "__main__":
    main()
