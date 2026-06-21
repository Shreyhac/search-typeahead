"""Lightweight latency metrics for the performance report (p50 / p95 / p99)."""
from __future__ import annotations

import threading
from collections import deque


class LatencyMeter:
    def __init__(self, maxlen: int = 5000):
        self._samples: deque[float] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def record(self, ms: float) -> None:
        with self._lock:
            self._samples.append(ms)

    def percentiles(self) -> dict:
        with self._lock:
            data = sorted(self._samples)
        if not data:
            return {"count": 0, "p50_ms": 0, "p95_ms": 0, "p99_ms": 0, "avg_ms": 0, "max_ms": 0}

        def pct(p: float) -> float:
            idx = min(len(data) - 1, int(round((p / 100) * (len(data) - 1))))
            return round(data[idx], 3)

        return {
            "count": len(data),
            "p50_ms": pct(50),
            "p95_ms": pct(95),
            "p99_ms": pct(99),
            "avg_ms": round(sum(data) / len(data), 3),
            "max_ms": round(data[-1], 3),
        }
