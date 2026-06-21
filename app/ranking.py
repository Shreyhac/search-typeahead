"""
Recency-aware ranking (Trending Searches, section 7 / +20% marks).

The basic version ranks suggestions by all-time `count`. The enhanced version
must let *recently* searched queries rank higher, WITHOUT letting a short-lived
spike dominate forever.

Model
-----
For every query we keep two signals:
  - count            : monotonic all-time popularity (historical signal)
  - recent_hits      : a time-DECAYED counter of recent searches (recency signal)

`recent_hits` uses exponential decay with a configurable half-life H. Each time a
query is searched we first decay the old value to "now", then add the new hits:

    elapsed       = now - last_update
    recent_hits   = recent_hits * 0.5 ** (elapsed / H) + new_hits
    last_update   = now

Because the recent term halves every H seconds, a query that spikes and then goes
quiet sees its recency contribution fade to ~0 after a few half-lives, so it can
never be permanently over-ranked (requirement 7.3). The historical `count` term
remains, so genuinely popular queries stay near the top.

Final ranking score
-------------------
    base   = log10(1 + count)        # compresses a huge count range (1 .. 1e6)
    recent = decayed recent_hits     # fades over time
    score  = BASE_WEIGHT * base + RECENCY_WEIGHT * recent

Using log10 on count keeps the two terms on comparable scales so the recency
weight actually has bite, and a freshly trending query can jump ahead of a
slightly-more-popular-but-stale one, then settle back as it cools.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from . import config


@dataclass
class QueryRecord:
    query: str
    count: int = 0
    recent_hits: float = 0.0
    last_update: float = 0.0  # monotonic seconds


def decayed_recent(record: QueryRecord, now: float, half_life: float = None) -> float:
    """Decay a record's recent_hits to `now` without mutating it (read-only score)."""
    H = config.RECENCY_HALF_LIFE_SECONDS if half_life is None else half_life
    if record.recent_hits <= 0.0:
        return 0.0
    elapsed = max(0.0, now - record.last_update)
    return record.recent_hits * (0.5 ** (elapsed / H))


def apply_hits(record: QueryRecord, hits: int, now: float, half_life: float = None) -> None:
    """Decay to `now`, then add `hits` new searches. Mutates the record."""
    record.recent_hits = decayed_recent(record, now, half_life) + hits
    record.last_update = now


def score(record: QueryRecord, now: float) -> float:
    """Combined historical + recency score used by the enhanced ranking."""
    base = math.log10(1 + max(0, record.count))
    recent = decayed_recent(record, now)
    return config.BASE_WEIGHT * base + config.RECENCY_WEIGHT * recent
