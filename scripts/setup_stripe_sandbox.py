#!/usr/bin/env python3
"""Verify Stripe test-mode API connectivity and ensure the AIOrg Token pack product exists.

Requires STRIPE_SECRET_KEY in the environment (test or restricted test key only).
Resolve secrets from the local dev environment before running:

    eval "$(devops/resolve_secrets.sh local)" && ./scripts/setup_stripe_sandbox.py

Stdout is a single JSON object; the secret key is never printed.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

STRIPE_API_BASE = "https://api.stripe.com/v1"
METADATA_KEY = "aiorg_product"
METADATA_VALUE = "token_pack"
PRODUCT_NAME = "AIOrg Token pack"
PRODUCT_DESCRIPTION = (
    "Prepaid AIOrg Token packs for usage billing (10,000 AIOrg Tokens = $1.00 USD)."
)
IDEMPOTENCY_KEY = "aiorg-setup-token-pack-v1"
ENV_VAR = "STRIPE_SECRET_KEY"


def _fail(message: str, *, code: int = 1) -> int:
    print(message, file=sys.stderr)
    return code


def _validate_stripe_secret_key(key: str) -> str | None:
    stripped = key.strip()
    if not stripped:
        return "STRIPE_SECRET_KEY is empty."
    if stripped.startswith(("sk_live_", "rk_live_")):
        return (
            "Refusing to run with a live Stripe key (sk_live_ or rk_live_). "
            "Use a sandbox key (sk_test_ or rk_test_)."
        )
    if not stripped.startswith(("sk_test_", "rk_test_")):
        return (
            "STRIPE_SECRET_KEY must be a Stripe test secret (sk_test_...) "
            "or restricted test key (rk_test_...)."
        )
    return None


def _stripe_request(
    method: str,
    path: str,
    *,
    secret_key: str,
    form: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    url = f"{STRIPE_API_BASE}{path}"
    if query:
        url = f"{url}?{urllib.parse.urlencode(query)}"

    data: bytes | None = None
    headers = {
        "Authorization": f"Bearer {secret_key}",
        "Accept": "application/json",
    }
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw else {}
            if not isinstance(parsed, dict):
                raise RuntimeError(f"Unexpected Stripe response type for {path}")
            return parsed
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail: Any = json.loads(raw)
        except json.JSONDecodeError:
            detail = raw
        message = f"Stripe API {method} {path} failed ({exc.code})"
        if isinstance(detail, dict) and detail.get("error"):
            err = detail["error"]
            if isinstance(err, dict):
                err_type = err.get("type") or "api_error"
                err_msg = err.get("message") or "unknown error"
                message = f"{message}: [{err_type}] {err_msg}"
            else:
                message = f"{message}: {err}"
        elif detail:
            message = f"{message}: {detail}"
        raise RuntimeError(message) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Stripe API request failed: {exc.reason}") from exc


def _account_summary(account: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": account.get("id"),
        "display_name": account.get("settings", {}).get("dashboard", {}).get("display_name")
        or account.get("business_profile", {}).get("name"),
        "country": account.get("country"),
        "default_currency": account.get("default_currency"),
        "charges_enabled": account.get("charges_enabled"),
        "payouts_enabled": account.get("payouts_enabled"),
    }


def _product_summary(product: dict[str, Any], *, created: bool) -> dict[str, Any]:
    metadata = product.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    return {
        "id": product.get("id"),
        "name": product.get("name"),
        "active": product.get("active"),
        "metadata": {METADATA_KEY: metadata.get(METADATA_KEY)},
        "created": created,
    }


def _iter_products(secret_key: str) -> list[dict[str, Any]]:
    products: list[dict[str, Any]] = []
    starting_after: str | None = None
    while True:
        query: dict[str, str] = {"limit": "100", "active": "true"}
        if starting_after:
            query["starting_after"] = starting_after
        page = _stripe_request("GET", "/products", secret_key=secret_key, query=query)
        data = page.get("data") or []
        if not isinstance(data, list):
            break
        for item in data:
            if isinstance(item, dict):
                products.append(item)
        if not page.get("has_more"):
            break
        if not data:
            break
        last_id = data[-1].get("id") if isinstance(data[-1], dict) else None
        if not last_id:
            break
        starting_after = str(last_id)
    return products


def _find_token_pack_product(secret_key: str) -> dict[str, Any] | None:
    for product in _iter_products(secret_key):
        metadata = product.get("metadata") or {}
        if isinstance(metadata, dict) and metadata.get(METADATA_KEY) == METADATA_VALUE:
            return product
    return None


def _ensure_token_pack_product(secret_key: str) -> tuple[dict[str, Any], bool]:
    existing = _find_token_pack_product(secret_key)
    if existing is not None:
        return existing, False

    created = _stripe_request(
        "POST",
        "/products",
        secret_key=secret_key,
        form={
            "name": PRODUCT_NAME,
            "description": PRODUCT_DESCRIPTION,
            f"metadata[{METADATA_KEY}]": METADATA_VALUE,
        },
        idempotency_key=IDEMPOTENCY_KEY,
    )
    return created, True


def main() -> int:
    raw_key = os.environ.get(ENV_VAR)
    if raw_key is None:
        return _fail(
            f"{ENV_VAR} is not set. "
            'Run: eval "$(devops/resolve_secrets.sh local)" && ./scripts/setup_stripe_sandbox.py'
        )

    key_error = _validate_stripe_secret_key(raw_key)
    if key_error:
        return _fail(key_error)

    secret_key = raw_key.strip()
    try:
        account = _stripe_request("GET", "/account", secret_key=secret_key)
        product, created = _ensure_token_pack_product(secret_key)
    except RuntimeError as exc:
        return _fail(str(exc))

    summary = {
        "ok": True,
        "mode": "test",
        "account": _account_summary(account),
        "product": _product_summary(product, created=created),
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())