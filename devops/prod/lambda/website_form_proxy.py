"""CloudFront /api/form_request proxy Lambda (stdlib + optional boto3)."""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from typing import Any

ROLE_LABEL: dict[str, str] = {
    "sales": "Sales / RevOps",
    "product": "Product",
    "cx": "CX / Support",
    "exec": "Executive",
    "other": "Other",
}

FORMS: dict[str, dict[str, str]] = {
    "early_access": {"label": "Early access request", "verb": "wants early access"},
    "inquiry": {"label": "Website inquiry", "verb": "sent an inquiry"},
}
DEFAULT_FORM = {"label": "Website form request", "verb": "submitted a form"}

_resolved_api_key: str | None = None


def _str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _json_response(status: int, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(payload),
    }


def _cors_headers() -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
    }


def _extra_fields(raw: Any) -> dict[str, str]:
    if not raw or not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for key, val in raw.items():
        normalized = _str(val)
        if normalized:
            out[str(key)] = normalized
    return out


def _needs_secret_resolution(raw_key: str) -> bool:
    stripped = raw_key.strip()
    return not stripped or stripped.startswith("dl://")


def _fetch_secret_string(secret_id: str) -> str:
    import boto3

    client = boto3.client(
        "secretsmanager",
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
    )
    resp = client.get_secret_value(SecretId=secret_id)
    if "SecretString" in resp:
        return resp["SecretString"]
    if "SecretBinary" in resp:
        return base64.b64decode(resp["SecretBinary"]).decode("utf-8")
    raise RuntimeError(f"secret has no string payload: {secret_id}")


def _resolve_api_key() -> str:
    global _resolved_api_key
    raw = os.environ.get("FORM_REQUEST_API_KEY", "")
    if not _needs_secret_resolution(raw):
        return raw.strip()

    if _resolved_api_key:
        return _resolved_api_key

    secret_arn = os.environ.get("FORM_REQUEST_SECRET_ARN", "").strip()
    prefix = os.environ.get("AWS_SECRETS_PREFIX", "").strip().rstrip("/")
    if not secret_arn and not prefix:
        return ""

    secret_id = secret_arn or f"{prefix}/platform"
    try:
        secret_raw = _fetch_secret_string(secret_id)
        parsed = json.loads(secret_raw)
        if isinstance(parsed, dict):
            key = parsed.get("FORM_REQUEST_API_KEY") or parsed.get("form_request_api_key")
            resolved = _str(key)
        else:
            resolved = secret_raw.strip()
    except Exception:
        resolved = ""

    if resolved:
        _resolved_api_key = resolved
    return resolved


def _request_body(event: dict[str, Any]) -> bytes:
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body)
    if isinstance(body, bytes):
        return body
    return body.encode("utf-8")


def _origin_verified(event: dict[str, Any]) -> bool:
    expected = os.environ.get("FORM_REQUEST_ORIGIN_VERIFY", "").strip()
    if not expected:
        return True
    headers = event.get("headers") or {}
    normalized = {str(k).lower(): str(v) for k, v in headers.items()}
    return normalized.get("x-aiorg-origin-verify") == expected


def _http_method(event: dict[str, Any]) -> str:
    try:
        return str(event["requestContext"]["http"]["method"]).upper()
    except (KeyError, TypeError):
        return str(event.get("httpMethod", "POST")).upper()


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    method = _http_method(event)

    if method == "OPTIONS":
        return {
            "statusCode": 204,
            "headers": _cors_headers(),
            "body": "",
        }

    if method != "POST":
        return _json_response(405, {"detail": "method not allowed"})

    if not _origin_verified(event):
        return _json_response(403, {"detail": "forbidden"})

    api_key = _resolve_api_key()
    context_id = os.environ.get("FORM_REQUEST_CONTEXT_ID", "").strip()
    api_url = (os.environ.get("FORM_REQUEST_API_URL") or "http://api:8888").rstrip("/")

    if not api_key or not context_id:
        return _json_response(
            503,
            {
                "detail": (
                    "Form intake is not configured on this deployment yet. "
                    "Email us and we will set you up."
                ),
            },
        )

    try:
        raw_bytes = _request_body(event)
    except Exception:
        return _json_response(400, {"detail": "invalid request"})

    if len(raw_bytes) > 64 * 1024:
        return _json_response(400, {"detail": "invalid request"})

    try:
        body = json.loads(raw_bytes.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _json_response(400, {"detail": "invalid request"})

    form_key = _str(body.get("form")) or "inquiry"
    form = FORMS.get(form_key, DEFAULT_FORM)
    name = _str(body.get("name"))
    email = _str(body.get("email"))
    company = _str(body.get("company"))
    role_key = _str(body.get("role"))
    team_size = _str(body.get("teamSize"))
    note = _str(body.get("note"))
    fields = _extra_fields(body.get("fields"))

    if not name or not email:
        return _json_response(400, {"detail": "name and email are required"})

    role_label = ROLE_LABEL.get(role_key, role_key) if role_key else ""
    company_part = f" ({company})" if company else ""
    role_line = f" Coming in through **{role_label}**." if role_label else ""
    size_line = f" Team size: {team_size}." if team_size else ""
    fields_block = (
        "\n\n" + "\n".join(f"- **{k}:** {v}" for k, v in fields.items())
        if fields
        else ""
    )
    note_line = f"\n\n> {note}" if note else ""
    markdown = (
        f"# {form['label']} — {name}{company_part}\n\n"
        f"{name} at {email} {form['verb']} via the website {form_key} form."
        f"{role_line}{size_line}{fields_block}{note_line}\n"
    )

    payload = {
        "title": f"{form['label']} — {name}",
        "description": (
            f"{form['label']} from {company or email}"
            + (f" ({role_label})" if role_label else "")
        ),
        "markdown": markdown,
        "properties": {
            "source": "website_form",
            "form": form_key,
            "role": role_key or None,
            "name": name,
            "email": email,
            "company": company or None,
            "team_size": team_size or None,
            **fields,
        },
        "change_summary": f"Website {form_key} form request",
    }

    url = f"{api_url}/v1/contexts/{context_id}/children"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if 200 <= resp.status < 300:
                return _json_response(201, {"status": "ok"})
    except urllib.error.HTTPError:
        pass
    except urllib.error.URLError:
        pass
    except Exception:
        pass

    return _json_response(
        502,
        {"detail": "Could not submit right now. Please try again shortly."},
    )