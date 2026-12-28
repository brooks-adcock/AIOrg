"""Direct Stripe REST transport and Stripe-Signature HMAC-SHA256 verification."""

from __future__ import annotations

import hashlib
import hmac
import os
from typing import Any
from urllib.parse import urlencode

import httpx


def verify_stripe_signature(payload: bytes, sig_header: str | None) -> bool:
    secret = (os.environ.get("STRIPE_WEBHOOK_SECRET") or "").strip()
    allow_unsigned = os.environ.get("ALLOW_UNSIGNED_WEBHOOKS", "0") == "1"
    if not secret:
        return allow_unsigned
    if not sig_header:
        return False

    timestamp: str | None = None
    signatures: list[str] = []
    for part in sig_header.split(","):
        part = part.strip()
        if part.startswith("t="):
            timestamp = part[2:]
        elif part.startswith("v1="):
            signatures.append(part[3:])

    if not timestamp or not signatures:
        return False

    signed_payload = f"{timestamp}.".encode() + payload
    expected = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in signatures)


def _stripe_form_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _encode_stripe_form(data: dict[str, Any], prefix: str = "") -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for key, value in data.items():
        if value is None:
            continue
        full_key = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            pairs.extend(_encode_stripe_form(value, full_key))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                item_key = f"{full_key}[{index}]"
                if isinstance(item, dict):
                    pairs.extend(_encode_stripe_form(item, item_key))
                else:
                    pairs.append((item_key, _stripe_form_value(item)))
        else:
            pairs.append((full_key, _stripe_form_value(value)))
    return pairs


def stripe_request(
    method: str,
    path: str,
    *,
    data: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    secret_key = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    if not secret_key:
        raise RuntimeError("STRIPE_SECRET_KEY is not configured")

    url = f"https://api.stripe.com/v1/{path.lstrip('/')}"
    headers = {"Authorization": f"Bearer {secret_key}"}
    body = _encode_stripe_form(data or {})

    def _call(http: httpx.Client) -> dict[str, Any]:
        verb = method.upper()
        if verb == "GET":
            response = http.request(verb, url, headers=headers)
        else:
            encoded = urlencode(body).encode("utf-8")
            response = http.request(
                verb,
                url,
                headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
                content=encoded,
            )
        try:
            payload = response.json()
        except Exception:
            payload = {}
        if response.status_code >= 400:
            message = payload.get("error", {}).get("message") or response.text
            raise RuntimeError(f"Stripe API error ({response.status_code}): {message}")
        if not isinstance(payload, dict):
            raise RuntimeError("Stripe API returned unexpected response")
        return payload

    if client is not None:
        return _call(client)
    with httpx.Client(timeout=60.0) as http:
        return _call(http)
