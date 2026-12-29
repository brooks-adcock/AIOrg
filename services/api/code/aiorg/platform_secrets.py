"""Load platform API keys from AWS Secrets Manager into process env."""

from __future__ import annotations

import json
import os
from typing import Any

PLATFORM_SECRET_KEYS: tuple[str, ...] = (
    "AUTH0_MGMT_CLIENT_ID",
    "AUTH0_MGMT_CLIENT_SECRET",
    "STRIPE_SECRET_KEY",
    "STRIPE_PUBLISHABLE_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "TAVUS_API_KEY",
    "TAVUS_WEBHOOK_SECRET",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "FORM_REQUEST_API_KEY",
    "CHAT_EVENTS_SIGNING_SECRET",
)

_loaded: bool = False
_cached: dict[str, str] = {}


def _should_load() -> bool:
    backend = os.environ.get("SECRET_BACKEND", "").strip().lower()
    if backend == "aws_secrets_manager":
        return True
    return bool(os.environ.get("AWS_PLATFORM_SECRET_ARN", "").strip())


def _needs_resolution(key: str) -> bool:
    raw = os.environ.get(key, "")
    if not raw.strip():
        return True
    return raw.strip().startswith("dl://")


def _secrets_prefix() -> str:
    return os.environ.get("AWS_SECRETS_PREFIX", "aiorg/prod").rstrip("/")


def _fetch_secret_string(client: Any, secret_id: str) -> str:
    resp = client.get_secret_value(SecretId=secret_id)
    if "SecretString" in resp:
        return resp["SecretString"]
    if "SecretBinary" in resp:
        return resp["SecretBinary"].decode("utf-8")
    raise RuntimeError(f"secret has no string payload: {secret_id}")


def load_platform_secrets_from_aws(
    *,
    client: Any = None,
    force: bool = False,
) -> dict[str, str]:
    global _loaded, _cached
    if not _should_load():
        return {}

    if _loaded and not force:
        return dict(_cached)

    if client is None:
        import boto3

        client = boto3.client(
            "secretsmanager",
            region_name=os.environ.get("AWS_REGION", "us-east-1"),
        )

    prefix = _secrets_prefix()
    combined_arn = os.environ.get("AWS_PLATFORM_SECRET_ARN", "").strip()
    combined_id = combined_arn or f"{prefix}/platform"
    loaded: dict[str, str] = {}

    combined_ok = False
    try:
        combined_raw = _fetch_secret_string(client, combined_id)
        parsed = json.loads(combined_raw)
        if isinstance(parsed, dict):
            combined_ok = True
            for key, value in parsed.items():
                if key in PLATFORM_SECRET_KEYS and value is not None and _needs_resolution(key):
                    loaded[key] = str(value)
                    os.environ[key] = loaded[key]
    except Exception:
        pass

    if not combined_ok:
        for key in PLATFORM_SECRET_KEYS:
            if not _needs_resolution(key):
                continue
            secret_id = f"{prefix}/{key}"
            try:
                value = _fetch_secret_string(client, secret_id).strip()
            except Exception:
                continue
            if value:
                loaded[key] = value
                os.environ[key] = value

    _cached = dict(loaded)
    _loaded = True
    return dict(loaded)