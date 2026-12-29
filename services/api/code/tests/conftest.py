from __future__ import annotations

import hashlib
import io
import os
import sys
from pathlib import Path
from typing import Any

# Ensure /app/code (or local checkout) is importable when pytest is invoked
# without the API start.sh PYTHONPATH export.
_CODE_ROOT = Path(__file__).resolve().parents[1]
if str(_CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(_CODE_ROOT))

import pytest
import zstandard as zstd

from aiorg import blobs
from aiorg.seed import seed_dogfood

_MEMORY_BLOBS: dict[tuple[str, str], bytes] = {}
_EMPTY_ZSTD = zstd.ZstdCompressor(level=3).compress(b"")


class _InMemoryS3Client:
    def put_object(
        self, *, Bucket: str, Key: str, Body: bytes, **_kwargs: Any
    ) -> dict[str, Any]:
        _MEMORY_BLOBS[(Bucket, Key)] = bytes(Body)
        return {}

    def get_object(self, *, Bucket: str, Key: str, **_kwargs: Any) -> dict[str, Any]:
        data = _MEMORY_BLOBS.get((Bucket, Key), _EMPTY_ZSTD)
        return {"Body": io.BytesIO(data)}

    def head_bucket(self, *, Bucket: str, **_kwargs: Any) -> dict[str, Any]:
        return {"Bucket": Bucket}


@pytest.fixture(scope="session", autouse=True)
def _ensure_dogfood() -> None:
    os.environ.setdefault("APP_ENV", "local")
    os.environ.setdefault("AUTH_MODE", "dev_bypass")
    os.environ.setdefault("ALLOW_UNSIGNED_WEBHOOKS", "1")
    if not os.environ.get("S3_ENDPOINT_URL"):
        blobs._s3_client = lambda: _InMemoryS3Client()  # type: ignore[assignment]
        orig_put_blob = blobs.put_blob

        def _put_blob_with_memory_cache(
            conn: Any,
            *,
            tenant_id: Any,
            payload: bytes,
            content_type: str = "text/markdown",
        ) -> blobs.StoredBlob:
            sha = hashlib.sha256(payload).hexdigest()
            key = f"{tenant_id}/blobs/{sha}.zst"
            _MEMORY_BLOBS[(blobs._bucket(), key)] = zstd.ZstdCompressor(
                level=3
            ).compress(payload)
            return orig_put_blob(
                conn,
                tenant_id=tenant_id,
                payload=payload,
                content_type=content_type,
            )

        blobs.put_blob = _put_blob_with_memory_cache  # type: ignore[assignment]
    try:
        seed_dogfood()
    except Exception:
        if os.environ.get("DATABASE_URL") or os.environ.get("ADMIN_DATABASE_URL"):
            raise
