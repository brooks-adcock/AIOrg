"""Shared RS256 Auth0 JWT verification and request identity helpers."""

from __future__ import annotations

import functools
from typing import Any, Callable

import jwt
from fastapi import Request
from jwt import PyJWKClient


def normalize_domain(raw: str) -> str:
    return (
        raw.strip()
        .removeprefix("https://")
        .removeprefix("http://")
        .rstrip("/")
    )


def normalize_issuer(*, explicit_issuer: str, domain: str) -> str:
    issuer = explicit_issuer.strip()
    if issuer:
        return issuer if issuer.endswith("/") else f"{issuer}/"
    clean_domain = normalize_domain(domain)
    return f"https://{clean_domain}/" if clean_domain else ""


def client_ip(request: Request | None) -> str | None:
    if request is None:
        return None
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    if request.client is not None:
        return request.client.host
    return None


def extract_bearer(authorization: str | None) -> str | None:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization[7:].strip()
    return token or None


@functools.lru_cache(maxsize=8)
def get_jwks_client(issuer: str) -> PyJWKClient:
    return PyJWKClient(f"{issuer}.well-known/jwks.json")


def clear_jwks_cache() -> None:
    get_jwks_client.cache_clear()


def decode_rs256_jwt(
    token: str,
    *,
    issuer: str,
    audience: str,
    jwks_client: PyJWKClient | Callable[[], PyJWKClient],
    required_claims: list[str] | None = None,
) -> dict[str, Any]:
    client = jwks_client() if callable(jwks_client) else jwks_client
    signing_key = client.get_signing_key_from_jwt(token)
    options = {"require": required_claims} if required_claims else None
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        audience=audience,
        issuer=issuer,
        options=options,
    )


__all__ = [
    "clear_jwks_cache",
    "client_ip",
    "decode_rs256_jwt",
    "extract_bearer",
    "get_jwks_client",
    "normalize_domain",
    "normalize_issuer",
]
