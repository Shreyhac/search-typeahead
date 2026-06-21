"""
Consistent hashing ring.

WHY consistent hashing (and not `hash(key) % N`)?
-------------------------------------------------
With plain modulo hashing, changing the number of cache nodes from N to N+1
re-maps almost every key to a different node -> a near-total cache wipe on every
scaling event. Consistent hashing places both nodes and keys on a circular ring
(0 .. 2^32-1). A key is owned by the first node found walking clockwise from the
key's position. When a node is added or removed, only the keys between that node
and its predecessor move; on average only K/N keys are remapped instead of all K.

VIRTUAL NODES
-------------
If each physical node had a single position, the ring would be lumpy and some
nodes would own far more of the ring than others (hot spots). We instead place
each physical node at many positions ("virtual nodes" / replicas). 100-200
replicas per node brings the load imbalance down to ~5-10% standard deviation.

COMPLEXITY
----------
- lookup (get_node): O(log V)  -- binary search over a sorted ring of V points
- add/remove node:   O(R log V) -- R = replicas added/removed, then keep sorted
where V = num_physical_nodes * replicas.
"""
from __future__ import annotations

import bisect
import hashlib
from typing import Optional


def _hash(value: str) -> int:
    """Map a string to a 32-bit position on the ring using MD5.

    MD5 is used purely as a fast, uniformly-distributed hash (not for security).
    We take the first 8 hex digits -> a 32-bit unsigned integer.
    """
    digest = hashlib.md5(value.encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


class ConsistentHashRing:
    def __init__(self, nodes: Optional[list[str]] = None, replicas: int = 150):
        self.replicas = replicas
        self._ring: dict[int, str] = {}        # ring position -> physical node name
        self._sorted_keys: list[int] = []      # sorted ring positions for binary search
        self._nodes: set[str] = set()
        for node in nodes or []:
            self.add_node(node)

    def _vnode_key(self, node: str, i: int) -> str:
        return f"{node}#{i}"

    def add_node(self, node: str) -> None:
        """Place `replicas` virtual nodes for `node` on the ring."""
        if node in self._nodes:
            return
        self._nodes.add(node)
        for i in range(self.replicas):
            pos = _hash(self._vnode_key(node, i))
            # On the rare collision, nudge until free so we never lose a replica.
            while pos in self._ring:
                pos = (pos + 1) & 0xFFFFFFFF
            self._ring[pos] = node
            bisect.insort(self._sorted_keys, pos)

    def remove_node(self, node: str) -> None:
        """Remove all virtual nodes of `node`. Its keys fall to the next node clockwise."""
        if node not in self._nodes:
            return
        self._nodes.discard(node)
        positions = [pos for pos, n in self._ring.items() if n == node]
        for pos in positions:
            del self._ring[pos]
            idx = bisect.bisect_left(self._sorted_keys, pos)
            if idx < len(self._sorted_keys) and self._sorted_keys[idx] == pos:
                self._sorted_keys.pop(idx)

    def get_node(self, key: str) -> Optional[str]:
        """Return the physical node that owns `key` (first node clockwise)."""
        if not self._sorted_keys:
            return None
        pos = _hash(key)
        idx = bisect.bisect_right(self._sorted_keys, pos)
        if idx == len(self._sorted_keys):  # wrapped past the end -> back to ring start
            idx = 0
        return self._ring[self._sorted_keys[idx]]

    @property
    def nodes(self) -> list[str]:
        return sorted(self._nodes)

    def distribution(self, keys: list[str]) -> dict[str, int]:
        """Helper for the perf report / consistent-hashing logs: how many keys land per node."""
        counts = {n: 0 for n in self._nodes}
        for k in keys:
            owner = self.get_node(k)
            if owner is not None:
                counts[owner] += 1
        return counts
