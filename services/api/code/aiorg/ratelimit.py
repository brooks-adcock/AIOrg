"""Simple in-memory token-bucket rate limiter for embed session creation."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass
from threading import Lock


@dataclass
class Bucket:
    tokens: float
    updated_at: float


class TokenBucketLimiter:
    def __init__(self) -> None:
        self._buckets: dict[str, Bucket] = defaultdict(lambda: Bucket(tokens=0.0, updated_at=0.0))
        self._lock = Lock()

    def allow(self, key: str, *, rate_per_minute: float = 5.0, burst: float | None = None) -> bool:
        capacity = burst if burst is not None else max(rate_per_minute, 1.0)
        refill_per_sec = rate_per_minute / 60.0
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets[key]
            if bucket.updated_at == 0.0:
                bucket.tokens = capacity
                bucket.updated_at = now
            else:
                elapsed = now - bucket.updated_at
                bucket.tokens = min(capacity, bucket.tokens + elapsed * refill_per_sec)
                bucket.updated_at = now
            if bucket.tokens < 1.0:
                return False
            bucket.tokens -= 1.0
            return True


embed_session_limiter = TokenBucketLimiter()
