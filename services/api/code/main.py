"""API entrypoint (uvicorn)."""

from __future__ import annotations

import logging
import os
import time

import uvicorn

from aiorg.seed import seed_dogfood

log = logging.getLogger("aiorg.api")


def _wait_for_db(timeout_sec: float = 60.0) -> None:
    from aiorg import db

    deadline = time.time() + timeout_sec
    last_err: Exception | None = None
    while time.time() < deadline:
        try:
            with db.connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("select 1")
            return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(1)
    raise RuntimeError(f"database not ready: {last_err}")


def _wait_for_s3(timeout_sec: float = 60.0) -> None:
    import boto3

    deadline = time.time() + timeout_sec
    last_err: Exception | None = None
    bucket = os.environ.get("S3_BUCKET", "aiorg-blobs")
    while time.time() < deadline:
        try:
            kwargs = {"service_name": "s3", "region_name": os.environ.get("S3_REGION", "us-east-1")}
            endpoint = os.environ.get("S3_ENDPOINT_URL")
            if endpoint:
                kwargs["endpoint_url"] = endpoint
                kwargs["aws_access_key_id"] = os.environ.get("AWS_ACCESS_KEY_ID", "minioadmin")
                kwargs["aws_secret_access_key"] = os.environ.get(
                    "AWS_SECRET_ACCESS_KEY", "minioadmin"
                )
            boto3.client(**kwargs).head_bucket(Bucket=bucket)
            return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(1)
    raise RuntimeError(f"object store not ready: {last_err}")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from aiorg.auth import assert_auth_config

    assert_auth_config()
    port = int(os.environ.get("API_PORT", "8888"))
    _wait_for_db()
    _wait_for_s3()
    if os.environ.get("SEED_DOGFOOD", "1") == "1":
        result = seed_dogfood()
        log.info("dogfood seed ready: embed_key=%s", result["embed_public_key"])

    log.info("API listening on :%s", port)
    uvicorn.run(
        "app:app",
        host="0.0.0.0",
        port=port,
        log_level="info",
        factory=False,
    )


if __name__ == "__main__":
    main()
