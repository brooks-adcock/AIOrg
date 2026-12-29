"""Token-bucket rate limiter for embed session creation (in-memory and Postgres-backed)."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass
from threading import Lock
from typing import Any

from aiorg import db
from aiorg.auth import app_env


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


class PostgresTokenBucketLimiter:
    """Shared token buckets via check_embed_rate_limit() for stateless API workers."""

    def __init__(self) -> None:
        self._fallback = TokenBucketLimiter()

    def allow(
        self,
        key: str,
        *,
        rate_per_minute: float = 5.0,
        burst: float | None = None,
        conn: Any = None,
    ) -> bool:
        burst_arg = burst if burst is not None else rate_per_minute
        production = app_env() in {"prod", "production"}
        try:
            if conn is not None:
                return self._allow_postgres(
                    conn,
                    key,
                    rate_per_minute=rate_per_minute,
                    burst_arg=burst_arg,
                )
            with db.connect() as owned:
                return self._allow_postgres(
                    owned,
                    key,
                    rate_per_minute=rate_per_minute,
                    burst_arg=burst_arg,
                )
        except Exception:
            if production:
                raise
            return self._fallback.allow(
                key,
                rate_per_minute=rate_per_minute,
                burst=burst,
            )

    @staticmethod
    def _allow_postgres(
        conn: Any,
        key: str,
        *,
        rate_per_minute: float,
        burst_arg: float,
    ) -> bool:
        with conn.cursor() as cur:
            cur.execute(
                "select check_embed_rate_limit(%s::text, %s::double precision, %s::double precision) as allowed",
                (key, rate_per_minute, burst_arg),
            )
            row = cur.fetchone()
        return bool(row and row["allowed"])


embed_session_limiter = PostgresTokenBucketLimiter()