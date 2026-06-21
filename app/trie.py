"""
In-memory Trie (prefix tree) used as the fast suggestion index.

WHY a trie?
-----------
Typeahead is read-heavy and latency-sensitive. A trie turns "find queries that
start with this prefix" into an O(len(prefix)) walk down the tree, instead of
scanning the whole dataset.

TOP-K AT EACH NODE
------------------
Naively, after reaching the prefix node we'd still have to visit every descendant
to find the most popular ones. Instead each node keeps a small "candidate pool":
the top-C descendant queries by all-time count. Serving a prefix is then just
"read this node's pool and return the best k" -- no subtree traversal.

  - Basic ranking  : the pool is already sorted by count -> return top k.
  - Trending ranking: re-rank the (<= C) pooled candidates with a recency-aware
    scorer at query time. C is small (default 50) so re-ranking is trivial.

Counts in this system only ever increase (searches add), which makes pool
maintenance simple and always correct: every count change re-evaluates the query
against the pool on each node along its path.
"""
from __future__ import annotations

from typing import Callable, Optional


class TrieNode:
    __slots__ = ("children", "is_end", "pool")

    def __init__(self) -> None:
        self.children: dict[str, "TrieNode"] = {}
        self.is_end: bool = False
        # candidate pool: query -> count (top-C descendant queries by count)
        self.pool: dict[str, int] = {}


class Trie:
    def __init__(self, candidate_pool: int = 50):
        self.root = TrieNode()
        self.C = candidate_pool
        self.num_queries = 0

    def upsert(self, query: str, count: int) -> None:
        """Insert `query` or update its count, refreshing pools along its path."""
        node = self.root
        path = [node]
        for ch in query:
            nxt = node.children.get(ch)
            if nxt is None:
                nxt = TrieNode()
                node.children[ch] = nxt
            node = nxt
            path.append(node)
        if not node.is_end:
            node.is_end = True
            self.num_queries += 1
        for n in path:
            self._pool_update(n, query, count)

    def _pool_update(self, node: TrieNode, query: str, count: int) -> None:
        pool = node.pool
        if query in pool:
            pool[query] = count
            return
        if len(pool) < self.C:
            pool[query] = count
            return
        # pool full: replace the smallest-count entry if this one beats it
        min_q = min(pool, key=pool.get)
        if count > pool[min_q]:
            del pool[min_q]
            pool[query] = count

    def _node_for(self, prefix: str) -> Optional[TrieNode]:
        node = self.root
        for ch in prefix:
            node = node.children.get(ch)
            if node is None:
                return None
        return node

    def suggest(
        self,
        prefix: str,
        k: int,
        scorer: Optional[Callable[[str], float]] = None,
    ) -> list[dict]:
        """Return up to k suggestions for `prefix`.

        scorer=None  -> rank by all-time count (basic version).
        scorer=fn    -> rank pooled candidates by fn(query) desc (trending version).
        """
        if prefix == "":
            return []  # empty prefix has no meaningful prefix-match; UI shows trending
        node = self._node_for(prefix)
        if node is None or not node.pool:
            return []
        items = node.pool
        if scorer is None:
            ranked = sorted(items.items(), key=lambda kv: (-kv[1], kv[0]))
            return [{"query": q, "count": c} for q, c in ranked[:k]]
        ranked = sorted(items.keys(), key=lambda q: (-scorer(q), q))
        return [{"query": q, "count": items[q], "score": round(scorer(q), 4)} for q in ranked[:k]]
