"""Content-addressed zstd blob store backed by S3/MinIO."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from uuid import UUID

import boto3
import zstandard as zstd
from botocore.client import BaseClient

from aiorg import db
from aiorg.uuid7 import uuid7  # noqa: F401 — kept for callers that import alongside


@dataclass(frozen=True)
class StoredBlob:
    sha256: str
    content_type: str
    raw_byte_size: int
    stored_byte_size: int
    storage_uri: str


def _s3_client() -> BaseClient:
    kwargs: dict = {
        "service_name": "s3",
        "region_name": os.environ.get("S3_REGION", "us-east-1"),
    }
    endpoint = os.environ.get("S3_ENDPOINT_URL")
    if endpoint:
        kwargs["endpoint_url"] = endpoint
        kwargs["aws_access_key_id"] = os.environ.get("AWS_ACCESS_KEY_ID", "minioadmin")
        kwargs["aws_secret_access_key"] = os.environ.get(
            "AWS_SECRET_ACCESS_KEY", "minioadmin"
        )
    return boto3.client(**kwargs)


def _bucket() -> str:
    return os.environ.get("S3_BUCKET", "aiorg-blobs")


def put_blob(
    conn,
    *,
    tenant_id: UUID,
    payload: bytes,
    content_type: str = "text/markdown",
) -> StoredBlob:
    sha = hashlib.sha256(payload).hexdigest()
    compressed = zstd.ZstdCompressor(level=3).compress(payload)
    key = f"{tenant_id}/blobs/{sha}.zst"
    uri = f"s3://{_bucket()}/{key}"

    with conn.cursor() as cur:
        cur.execute(
            "select 1 from blobs where tenant_id = %s and sha256 = %s",
            (tenant_id, sha),
        )
        exists = cur.fetchone() is not None

    if not exists:
        _s3_client().put_object(
            Bucket=_bucket(),
            Key=key,
            Body=compressed,
            ContentType="application/zstd",
            Metadata={"content-type": content_type, "sha256": sha},
        )
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into blobs (
                  tenant_id, sha256, content_type, storage_mode, compression,
                  raw_byte_size, stored_byte_size, storage_uri
                ) values (%s, %s, %s, 'snapshot', 'zstd', %s, %s, %s)
                on conflict (tenant_id, sha256) do nothing
                """,
                (tenant_id, sha, content_type, len(payload), len(compressed), uri),
            )

    return StoredBlob(
        sha256=sha,
        content_type=content_type,
        raw_byte_size=len(payload),
        stored_byte_size=len(compressed),
        storage_uri=uri,
    )


def get_blob_bytes(*, tenant_id: UUID, sha256: str) -> bytes:
    key = f"{tenant_id}/blobs/{sha256}.zst"
    obj = _s3_client().get_object(Bucket=_bucket(), Key=key)
    compressed = obj["Body"].read()
    return zstd.ZstdDecompressor().decompress(compressed)


def read_context_markdown(conn, *, tenant_id: UUID, context_id: UUID) -> str | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select cv.blob_sha256
            from contexts c
            join context_versions cv on cv.id = c.current_version_id
            where c.tenant_id = %s and c.id = %s
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        return None
    return get_blob_bytes(tenant_id=tenant_id, sha256=row["blob_sha256"]).decode("utf-8")
