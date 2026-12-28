"""Stripe prepaid AIOrg Token packs, billing overview, webhooks, and auto-reload."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import psycopg.errors

from aiorg import db
from aiorg.auth import AuthContext
from aiorg.metering import AIORG_TOKENS_PER_USD
from aiorg.uuid7 import uuid7

logger = logging.getLogger(__name__)

CUSTOM_MIN_USD = Decimal("25")
CUSTOM_MAX_USD = Decimal("100000")

_CATALOG_PACK_IDS = frozenset(
    {"starter_100", "growth_500", "scale_2000", "enterprise_10000"},
)

TOKEN_PACKS: list[dict[str, Any]] = [
    {
        "pack_id": "starter_100",
        "name": "Starter Pack",
        "paid_usd": Decimal("100"),
        "bonus_pct": Decimal("0"),
        "tokens_granted": Decimal("1000000"),
        "usd_equivalent_value": Decimal("100"),
    },
    {
        "pack_id": "growth_500",
        "name": "Growth Pack",
        "paid_usd": Decimal("500"),
        "bonus_pct": Decimal("5"),
        "tokens_granted": Decimal("5250000"),
        "usd_equivalent_value": Decimal("525"),
    },
    {
        "pack_id": "scale_2000",
        "name": "Scale Pack",
        "paid_usd": Decimal("2000"),
        "bonus_pct": Decimal("10"),
        "tokens_granted": Decimal("22000000"),
        "usd_equivalent_value": Decimal("2200"),
    },
    {
        "pack_id": "enterprise_10000",
        "name": "Enterprise Pack",
        "paid_usd": Decimal("10000"),
        "bonus_pct": Decimal("15"),
        "tokens_granted": Decimal("115000000"),
        "usd_equivalent_value": Decimal("11500"),
    },
]

_PACK_BY_ID: dict[str, dict[str, Any]] = {p["pack_id"]: p for p in TOKEN_PACKS}

_CUSTOMER_BILLING_OMIT = frozenset(
    {"margin_pct", "default_margin_pct", "effective_margin_pct"},
)


def bonus_pct_for_amount(paid_usd: Decimal) -> Decimal:
    paid = Decimal(str(paid_usd))
    if paid < Decimal("500"):
        return Decimal("0")
    if paid < Decimal("2000"):
        return Decimal("5")
    if paid < Decimal("10000"):
        return Decimal("10")
    return Decimal("15")


def calculate_pack_tokens(
    pack_id: str,
    custom_amount_usd: Decimal | float | int | None = None,
) -> dict[str, Any]:
    if pack_id == "custom":
        if custom_amount_usd is None:
            raise ValueError("custom_amount_usd is required for custom packs")
        paid = Decimal(str(custom_amount_usd))
        if paid < CUSTOM_MIN_USD or paid > CUSTOM_MAX_USD:
            raise ValueError(
                f"custom_amount_usd must be between {CUSTOM_MIN_USD} and {CUSTOM_MAX_USD}",
            )
        bonus_pct = bonus_pct_for_amount(paid)
        usd_equiv = (paid * (Decimal("1") + bonus_pct / Decimal("100"))).quantize(
            Decimal("0.01"),
        )
        tokens = (usd_equiv * AIORG_TOKENS_PER_USD).quantize(Decimal("0.01"))
        return {
            "pack_id": "custom",
            "name": "Custom Pack",
            "paid_usd": paid,
            "bonus_pct": bonus_pct,
            "tokens_granted": tokens,
            "usd_equivalent_value": usd_equiv,
        }

    catalog = _PACK_BY_ID.get(pack_id)
    if catalog is None:
        raise ValueError(f"unknown pack_id: {pack_id}")

    return {
        "pack_id": catalog["pack_id"],
        "name": catalog["name"],
        "paid_usd": catalog["paid_usd"],
        "bonus_pct": catalog["bonus_pct"],
        "tokens_granted": catalog["tokens_granted"],
        "usd_equivalent_value": catalog["usd_equivalent_value"],
    }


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
    expected = hmac.new(
        secret.encode(),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in signatures)


def _encode_stripe_form(
    data: dict[str, Any],
    prefix: str = "",
) -> list[tuple[str, str]]:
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


def _stripe_form_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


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
    body: list[tuple[str, str]] = _encode_stripe_form(data or {})

    def _call(http: httpx.Client) -> dict[str, Any]:
        verb = method.upper()
        if verb == "GET":
            response = http.request(verb, url, headers=headers)
        else:
            from urllib.parse import urlencode

            encoded = urlencode(body).encode("utf-8")
            post_headers = {
                **headers,
                "Content-Type": "application/x-www-form-urlencoded",
            }
            response = http.request(verb, url, headers=post_headers, content=encoded)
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


def _float(value: Any) -> float | None:
    if value is None:
        return None
    return float(Decimal(str(value)))


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    return int(value)


def _iso(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _serialize_pack(pack: dict[str, Any]) -> dict[str, Any]:
    return {
        "pack_id": pack["pack_id"],
        "name": pack["name"],
        "paid_usd": _float(pack["paid_usd"]),
        "bonus_pct": _float(pack["bonus_pct"]),
        "tokens_granted": _float(pack["tokens_granted"]),
        "usd_equivalent_value": _float(pack["usd_equivalent_value"]),
    }


def _serialize_customer_billing(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in row.items():
        if key in _CUSTOMER_BILLING_OMIT:
            continue
        if key in {
            "token_balance",
            "auto_reload_threshold_tokens",
        }:
            out[key] = _float(value)
        elif key in {"flagged_for_deletion_at", "purge_scheduled_at", "purged_at"}:
            out[key] = _iso(value)
        elif key == "tenant_id":
            out[key] = str(value)
        elif key == "monthly_token_budget":
            out[key] = _int_or_none(value)
        else:
            out[key] = value

    out["payment_method"] = None
    if row.get("stripe_default_payment_method_id"):
        out["payment_method"] = {
            "brand": row.get("payment_method_brand"),
            "last4": row.get("payment_method_last4"),
            "exp_month": row.get("payment_method_exp_month"),
            "exp_year": row.get("payment_method_exp_year"),
        }
    out["auto_reload"] = {
        "enabled": bool(out.get("auto_reload_enabled")),
        "threshold_tokens": out.get("auto_reload_threshold_tokens"),
        "pack_id": out.get("auto_reload_pack_id"),
    }
    return out


def _serialize_ledger_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "entry_type": row["entry_type"],
        "amount_tokens": _float(row["amount_tokens"]),
        "balance_after_tokens": _float(row["balance_after_tokens"]),
        "paid_amount_usd": _float(row.get("paid_amount_usd")),
        "bonus_pct": _float(row.get("bonus_pct")),
        "pack_id": row.get("pack_id"),
        "description": row.get("description") or "",
        "invoice_pdf_url": row.get("invoice_pdf_url"),
        "hosted_invoice_url": row.get("hosted_invoice_url"),
        "created_at": _iso(row.get("created_at")),
    }


def _fetch_billing_state(conn, tenant_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("select * from get_tenant_billing_state(%s)", (tenant_id,))
        row = cur.fetchone()
    if row is None:
        raise LookupError("tenant billing state not found")
    return row


def _billing_return_url(path: str) -> str:
    base = (
        os.environ.get("PUBLIC_UI_BASE_URL")
        or os.environ.get("APP_PUBLIC_URL")
        or "http://localhost:3000"
    ).rstrip("/")
    return f"{base}{path}"


def get_billing_overview(
    conn,
    *,
    auth: AuthContext,
    days: int = 30,
) -> dict[str, Any]:
    period_days = max(int(days), 1)
    state = _fetch_billing_state(conn, auth.tenant_id)

    with conn.cursor() as cur:
        cur.execute(
            """
            select coalesce(sum(aiorg_tokens), 0) as total_tokens
            from usage_events
            where tenant_id = %s
              and created_at >= now() - make_interval(days => %s)
            """,
            (auth.tenant_id, period_days),
        )
        total_row = cur.fetchone() or {}

        cur.execute(
            """
            select
              source_type,
              coalesce(sum(aiorg_tokens), 0) as aiorg_tokens,
              count(*)::bigint as event_count
            from usage_events
            where tenant_id = %s
              and created_at >= now() - make_interval(days => %s)
            group by source_type
            order by sum(aiorg_tokens) desc
            """,
            (auth.tenant_id, period_days),
        )
        by_source_rows = cur.fetchall() or []

        cur.execute(
            """
            select
              coalesce(a.department, 'platform') as department,
              coalesce(sum(ue.aiorg_tokens), 0) as aiorg_tokens,
              count(*)::bigint as event_count
            from usage_events ue
            left join agents a
              on a.tenant_id = ue.tenant_id and a.id = ue.agent_id
            where ue.tenant_id = %s
              and ue.created_at >= now() - make_interval(days => %s)
            group by coalesce(a.department, 'platform')
            order by sum(ue.aiorg_tokens) desc
            """,
            (auth.tenant_id, period_days),
        )
        by_department_rows = cur.fetchall() or []

        cur.execute(
            """
            select
              ue.agent_id,
              a.slug as agent_slug,
              a.name as agent_name,
              a.department,
              coalesce(sum(ue.aiorg_tokens), 0) as aiorg_tokens,
              count(*)::bigint as event_count
            from usage_events ue
            join agents a
              on a.tenant_id = ue.tenant_id and a.id = ue.agent_id
            where ue.tenant_id = %s
              and ue.created_at >= now() - make_interval(days => %s)
            group by ue.agent_id, a.slug, a.name, a.department
            order by sum(ue.aiorg_tokens) desc
            """,
            (auth.tenant_id, period_days),
        )
        by_node_rows = cur.fetchall() or []

        cur.execute(
            """
            select
              date_trunc('day', created_at)::date as day,
              coalesce(sum(aiorg_tokens), 0) as aiorg_tokens
            from usage_events
            where tenant_id = %s
              and created_at >= now() - make_interval(days => %s)
            group by date_trunc('day', created_at)::date
            order by day asc
            """,
            (auth.tenant_id, period_days),
        )
        daily_burn_rows = cur.fetchall() or []

        cur.execute(
            """
            select *
            from billing_ledger_entries
            where tenant_id = %s
            order by created_at desc
            limit 100
            """,
            (auth.tenant_id,),
        )
        ledger_rows = cur.fetchall() or []

    def _usage_group(rows: list[dict[str, Any]], extra_keys: tuple[str, ...] = ()) -> list[dict[str, Any]]:
        out_list: list[dict[str, Any]] = []
        for row in rows:
            item: dict[str, Any] = {
                "aiorg_tokens": _float(row.get("aiorg_tokens")),
                "event_count": int(row.get("event_count") or 0),
            }
            for key in extra_keys:
                val = row.get(key)
                if isinstance(val, UUID):
                    item[key] = str(val)
                elif key == "day":
                    item[key] = _iso(val)
                else:
                    item[key] = val
            if not extra_keys and row.get("source_type") is not None:
                item["source_type"] = row["source_type"]
            out_list.append(item)
        return out_list

    usage_summary = {
        "period_days": period_days,
        "total_tokens": _float(total_row.get("total_tokens")),
        "by_source": _usage_group(by_source_rows),
        "by_department": _usage_group(by_department_rows, ("department",)),
        "by_node": _usage_group(
            by_node_rows,
            ("agent_id", "agent_slug", "agent_name", "department"),
        ),
        "daily_burn": _usage_group(daily_burn_rows, ("day",)),
    }

    packs_payload = {
        "catalog": [_serialize_pack(p) for p in TOKEN_PACKS],
        "custom_limits": {"min_usd": float(CUSTOM_MIN_USD), "max_usd": float(CUSTOM_MAX_USD)},
    }

    return {
        "billing": _serialize_customer_billing(state),
        "packs": packs_payload,
        "usage_summary": usage_summary,
        "ledger": [_serialize_ledger_row(r) for r in ledger_rows],
        "is_admin": bool(auth.is_admin),
        "stripe_publishable_key": os.environ.get("STRIPE_PUBLISHABLE_KEY") or "",
    }


def update_billing_settings(
    conn,
    *,
    auth: AuthContext,
    auto_reload_enabled: bool | None = None,
    auto_reload_threshold_tokens: Decimal | float | None = None,
    auto_reload_pack_id: str | None = None,
    billing_email: str | None = None,
    monthly_token_budget: int | None = None,
    clear_monthly_token_budget: bool = False,
) -> dict[str, Any]:
    if not auth.is_admin:
        raise PermissionError("Tenant admin access required")

    if auto_reload_pack_id is not None and auto_reload_pack_id not in _CATALOG_PACK_IDS:
        raise ValueError(f"invalid auto_reload_pack_id: {auto_reload_pack_id}")

    if auto_reload_threshold_tokens is not None:
        threshold = Decimal(str(auto_reload_threshold_tokens))
        if threshold < 0:
            raise ValueError("auto_reload_threshold_tokens must be >= 0")

    if monthly_token_budget is not None and monthly_token_budget <= 0:
        raise ValueError("monthly_token_budget must be > 0 when set")

    with conn.cursor() as cur:
        cur.execute(
            """
            select * from update_tenant_billing_settings(
              %s, %s, %s, %s, %s, %s, %s
            )
            """,
            (
                auth.tenant_id,
                auto_reload_enabled,
                auto_reload_threshold_tokens,
                auto_reload_pack_id,
                billing_email,
                monthly_token_budget,
                clear_monthly_token_budget,
            ),
        )
        row = cur.fetchone()

    if row is None:
        raise LookupError("tenant billing state not found")
    return {"billing": _serialize_customer_billing(row)}


def ensure_stripe_customer(
    conn,
    *,
    tenant_id: UUID,
    state: dict[str, Any] | None = None,
    stripe_client: httpx.Client | None = None,
) -> str:
    billing = state if state is not None else _fetch_billing_state(conn, tenant_id)
    existing = billing.get("stripe_customer_id")
    if existing:
        return str(existing)

    email = billing.get("billing_email") or f"billing+{billing.get('slug')}@placeholder.local"
    customer = stripe_request(
        "POST",
        "customers",
        data={
            "name": billing.get("name") or billing.get("slug"),
            "email": email,
            "metadata": {
                "tenant_id": str(tenant_id),
                "tenant_slug": str(billing.get("slug") or ""),
            },
        },
        client=stripe_client,
    )
    customer_id = str(customer["id"])
    with conn.cursor() as cur:
        cur.execute(
            "select update_tenant_stripe_metadata(%s, %s, %s, %s, %s, %s, %s)",
            (tenant_id, customer_id, None, None, None, None, None),
        )
    return customer_id


def create_checkout_session(
    conn,
    *,
    auth: AuthContext,
    pack_id: str,
    custom_amount_usd: Decimal | float | None = None,
    success_url: str | None = None,
    cancel_url: str | None = None,
    stripe_client: httpx.Client | None = None,
) -> dict[str, Any]:
    if not auth.is_admin:
        raise PermissionError("Tenant admin access required")

    pack = calculate_pack_tokens(pack_id, custom_amount_usd=custom_amount_usd)
    paid_usd = pack["paid_usd"]
    state = _fetch_billing_state(conn, auth.tenant_id)
    customer_id = ensure_stripe_customer(
        conn,
        tenant_id=auth.tenant_id,
        state=state,
        stripe_client=stripe_client,
    )

    unit_amount_cents = int((paid_usd * Decimal("100")).quantize(Decimal("1")))
    product_name = f"{pack['name']} — {pack['tokens_granted']} AIOrg Tokens"

    session = stripe_request(
        "POST",
        "checkout/sessions",
        data={
            "mode": "payment",
            "customer": customer_id,
            "success_url": success_url or _billing_return_url("/billing?checkout=success"),
            "cancel_url": cancel_url or _billing_return_url("/billing?checkout=cancel"),
            "payment_intent_data": {"setup_future_usage": "off_session"},
            "invoice_creation": {"enabled": True},
            "line_items": [
                {
                    "price_data": {
                        "currency": "usd",
                        "unit_amount": unit_amount_cents,
                        "product_data": {
                            "name": product_name,
                            "tax_code": "txcd_10103001",
                        },
                    },
                    "quantity": 1,
                },
            ],
            "metadata": {
                "tenant_id": str(auth.tenant_id),
                "pack_id": pack["pack_id"],
                "tokens_granted": str(pack["tokens_granted"]),
                "paid_usd": str(pack["paid_usd"]),
                "bonus_pct": str(pack["bonus_pct"]),
                "actor_id": auth.actor_id,
            },
        },
        client=stripe_client,
    )

    return {
        "session_id": session.get("id"),
        "url": session.get("url"),
        "pack": _serialize_pack(pack),
    }


def create_setup_session(
    conn,
    *,
    auth: AuthContext,
    success_url: str | None = None,
    cancel_url: str | None = None,
    stripe_client: httpx.Client | None = None,
) -> dict[str, Any]:
    if not auth.is_admin:
        raise PermissionError("Tenant admin access required")

    state = _fetch_billing_state(conn, auth.tenant_id)
    customer_id = ensure_stripe_customer(
        conn,
        tenant_id=auth.tenant_id,
        state=state,
        stripe_client=stripe_client,
    )

    session = stripe_request(
        "POST",
        "checkout/sessions",
        data={
            "mode": "setup",
            "customer": customer_id,
            "success_url": success_url or _billing_return_url("/billing?setup=success"),
            "cancel_url": cancel_url or _billing_return_url("/billing?setup=cancel"),
            "metadata": {"tenant_id": str(auth.tenant_id)},
        },
        client=stripe_client,
    )

    return {"session_id": session.get("id"), "url": session.get("url")}


def create_portal_session(
    conn,
    *,
    auth: AuthContext,
    return_url: str | None = None,
    stripe_client: httpx.Client | None = None,
) -> dict[str, Any]:
    if not auth.is_admin:
        raise PermissionError("Tenant admin access required")

    state = _fetch_billing_state(conn, auth.tenant_id)
    customer_id = ensure_stripe_customer(
        conn,
        tenant_id=auth.tenant_id,
        state=state,
        stripe_client=stripe_client,
    )

    portal = stripe_request(
        "POST",
        "billing_portal/sessions",
        data={
            "customer": customer_id,
            "return_url": return_url or _billing_return_url("/billing"),
        },
        client=stripe_client,
    )
    return {"url": portal.get("url")}


def _find_existing_ledger(
    conn,
    *,
    stripe_event_id: str | None,
    stripe_invoice_id: str | None,
    stripe_checkout_session_id: str | None,
) -> dict[str, Any] | None:
    clauses: list[str] = []
    params: list[Any] = []
    if stripe_event_id:
        clauses.append("stripe_event_id = %s")
        params.append(stripe_event_id)
    if stripe_invoice_id:
        clauses.append("stripe_invoice_id = %s")
        params.append(stripe_invoice_id)
    if stripe_checkout_session_id:
        clauses.append("stripe_checkout_session_id = %s")
        params.append(stripe_checkout_session_id)
    if not clauses:
        return None

    query = f"""
        select *
        from billing_ledger_entries
        where {' or '.join(clauses)}
        order by created_at desc
        limit 1
    """
    with conn.cursor() as cur:
        cur.execute(query, tuple(params))
        return cur.fetchone()


def _update_ledger_invoice_urls(
    conn,
    ledger_id: UUID,
    *,
    invoice_pdf_url: str | None,
    hosted_invoice_url: str | None,
) -> None:
    if not invoice_pdf_url and not hosted_invoice_url:
        return
    with conn.cursor() as cur:
        cur.execute(
            """
            update billing_ledger_entries
            set
              invoice_pdf_url = coalesce(%s, invoice_pdf_url),
              hosted_invoice_url = coalesce(%s, hosted_invoice_url)
            where id = %s
            """,
            (invoice_pdf_url, hosted_invoice_url, ledger_id),
        )


def credit_tokens_idempotent(
    conn,
    *,
    tenant_id: UUID,
    entry_type: str,
    tokens_granted: Decimal,
    paid_amount_usd: Decimal,
    bonus_pct: Decimal,
    pack_id: str | None,
    description: str,
    actor_id: str | None = None,
    stripe_event_id: str | None = None,
    stripe_checkout_session_id: str | None = None,
    stripe_invoice_id: str | None = None,
    stripe_payment_intent_id: str | None = None,
    invoice_pdf_url: str | None = None,
    hosted_invoice_url: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    existing = _find_existing_ledger(
        conn,
        stripe_event_id=stripe_event_id,
        stripe_invoice_id=stripe_invoice_id,
        stripe_checkout_session_id=stripe_checkout_session_id,
    )
    if existing is not None:
        _update_ledger_invoice_urls(
            conn,
            existing["id"],
            invoice_pdf_url=invoice_pdf_url,
            hosted_invoice_url=hosted_invoice_url,
        )
        return {
            "credited": False,
            "deduped": True,
            "ledger_id": str(existing["id"]),
            "balance_after_tokens": float(existing["balance_after_tokens"]),
        }

    ledger_id = uuid7()
    meta = metadata or {}

    try:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    "select * from apply_tenant_token_delta(%s, %s)",
                    (tenant_id, tokens_granted),
                )
                delta_row = cur.fetchone()
            if delta_row is None:
                raise RuntimeError("apply_tenant_token_delta returned no row")

            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into billing_ledger_entries (
                      id, tenant_id, entry_type, amount_tokens, balance_after_tokens,
                      paid_amount_usd, bonus_pct, pack_id,
                      stripe_event_id, stripe_checkout_session_id, stripe_invoice_id,
                      stripe_payment_intent_id, invoice_pdf_url, hosted_invoice_url,
                      description, actor_id, metadata
                    ) values (
                      %s, %s, %s, %s, %s,
                      %s, %s, %s,
                      %s, %s, %s,
                      %s, %s, %s,
                      %s, %s, %s
                    )
                    """,
                    (
                        ledger_id,
                        tenant_id,
                        entry_type,
                        tokens_granted,
                        delta_row["balance_after_tokens"],
                        paid_amount_usd,
                        bonus_pct,
                        pack_id,
                        stripe_event_id,
                        stripe_checkout_session_id,
                        stripe_invoice_id,
                        stripe_payment_intent_id,
                        invoice_pdf_url,
                        hosted_invoice_url,
                        description,
                        actor_id,
                        db.jsonb(meta),
                    ),
                )
    except psycopg.errors.UniqueViolation:
        existing = _find_existing_ledger(
            conn,
            stripe_event_id=stripe_event_id,
            stripe_invoice_id=stripe_invoice_id,
            stripe_checkout_session_id=stripe_checkout_session_id,
        )
        if existing is None:
            raise
        _update_ledger_invoice_urls(
            conn,
            existing["id"],
            invoice_pdf_url=invoice_pdf_url,
            hosted_invoice_url=hosted_invoice_url,
        )
        return {
            "credited": False,
            "deduped": True,
            "ledger_id": str(existing["id"]),
            "balance_after_tokens": float(existing["balance_after_tokens"]),
        }

    return {
        "credited": True,
        "deduped": False,
        "ledger_id": str(ledger_id),
        "balance_after_tokens": float(delta_row["balance_after_tokens"]),
    }


def trigger_auto_reload(
    conn,
    *,
    tenant_id: UUID,
    actor_id: str = "system:auto_reload",
    force: bool = False,
    stripe_client: httpx.Client | None = None,
) -> dict[str, Any]:
    state = _fetch_billing_state(conn, tenant_id)
    customer_id = state.get("stripe_customer_id")
    payment_method_id = state.get("stripe_default_payment_method_id")
    if not customer_id or not payment_method_id:
        raise ValueError("no saved payment method for auto-reload")

    balance = Decimal(str(state.get("token_balance") or 0))
    threshold = Decimal(str(state.get("auto_reload_threshold_tokens") or 0))

    if not force:
        if not state.get("auto_reload_enabled"):
            return {
                "triggered": False,
                "reason": "auto_reload_disabled",
            }
        if balance >= threshold:
            return {
                "triggered": False,
                "reason": "balance_above_threshold",
            }

    pack_id = str(state.get("auto_reload_pack_id") or "growth_500")
    pack = calculate_pack_tokens(pack_id)
    paid_usd = pack["paid_usd"]
    unit_amount_cents = int((paid_usd * Decimal("100")).quantize(Decimal("1")))

    stripe_request(
        "POST",
        "invoiceitems",
        data={
            "customer": customer_id,
            "currency": "usd",
            "amount": unit_amount_cents,
            "description": f"AIOrg Token auto-reload — {pack['name']}",
        },
        client=stripe_client,
    )

    invoice = stripe_request(
        "POST",
        "invoices",
        data={
            "customer": customer_id,
            "collection_method": "charge_automatically",
            "auto_advance": True,
            "default_payment_method": payment_method_id,
            "metadata": {
                "tenant_id": str(tenant_id),
                "pack_id": pack["pack_id"],
                "tokens_granted": str(pack["tokens_granted"]),
                "paid_usd": str(paid_usd),
                "bonus_pct": str(pack["bonus_pct"]),
                "auto_reload": "true",
            },
        },
        client=stripe_client,
    )

    invoice_id = str(invoice["id"])
    paid_invoice = stripe_request(
        "POST",
        f"invoices/{invoice_id}/pay",
        client=stripe_client,
    )

    credited_result: dict[str, Any] | None = None
    if paid_invoice.get("status") == "paid":
        credited_result = credit_tokens_idempotent(
            conn,
            tenant_id=tenant_id,
            entry_type="auto_reload",
            tokens_granted=pack["tokens_granted"],
            paid_amount_usd=paid_usd,
            bonus_pct=pack["bonus_pct"],
            pack_id=pack["pack_id"],
            description=f"Auto-reload {pack['name']}",
            actor_id=actor_id,
            stripe_invoice_id=invoice_id,
            invoice_pdf_url=paid_invoice.get("invoice_pdf"),
            hosted_invoice_url=paid_invoice.get("hosted_invoice_url"),
            metadata={"auto_reload": True},
        )

    return {
        "triggered": True,
        "invoice_id": invoice_id,
        "status": paid_invoice.get("status"),
        "tokens_granted": float(pack["tokens_granted"]),
        "paid_usd": float(paid_usd),
        "credited": bool(credited_result and credited_result.get("credited")),
    }


def trigger_auto_reload_if_needed(
    conn,
    *,
    tenant_id: UUID,
    prev_balance: Decimal,
    new_balance: Decimal,
    state: dict[str, Any],
) -> None:
    if not state.get("auto_reload_enabled"):
        return
    if not state.get("stripe_default_payment_method_id"):
        return
    if not state.get("stripe_customer_id"):
        return

    threshold = Decimal(str(state.get("auto_reload_threshold_tokens") or 0))
    if not (prev_balance >= threshold and new_balance < threshold):
        return

    try:
        with conn.transaction():
            trigger_auto_reload(conn, tenant_id=tenant_id, force=False)
    except Exception:
        logger.warning(
            "auto-reload failed for tenant %s after balance crossed threshold",
            tenant_id,
            exc_info=True,
        )


def _card_from_payment_method(pm: dict[str, Any]) -> dict[str, Any]:
    card = pm.get("card") if isinstance(pm.get("card"), dict) else {}
    return {
        "pm_id": str(pm.get("id") or ""),
        "brand": card.get("brand"),
        "last4": card.get("last4"),
        "exp_month": card.get("exp_month"),
        "exp_year": card.get("exp_year"),
    }


def _persist_payment_method(
    conn,
    *,
    tenant_id: UUID,
    payment_method_id: str,
    stripe_client: httpx.Client | None = None,
) -> None:
    pm = stripe_request(
        "GET",
        f"payment_methods/{payment_method_id}",
        client=stripe_client,
    )
    card = _card_from_payment_method(pm)
    with conn.cursor() as cur:
        cur.execute(
            "select update_tenant_stripe_metadata(%s, %s, %s, %s, %s, %s, %s)",
            (
                tenant_id,
                None,
                payment_method_id,
                card.get("brand"),
                card.get("last4"),
                card.get("exp_month"),
                card.get("exp_year"),
            ),
        )


def _resolve_tenant_id_from_stripe_object(
    conn,
    obj: dict[str, Any],
) -> UUID | None:
    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    tenant_raw = meta.get("tenant_id")
    if tenant_raw:
        try:
            return UUID(str(tenant_raw))
        except ValueError:
            pass

    customer = obj.get("customer")
    if not customer:
        return None

    customer_id = customer if isinstance(customer, str) else str(customer.get("id", ""))
    if not customer_id:
        return None

    with conn.cursor() as cur:
        cur.execute(
            "select resolve_tenant_by_stripe_customer(%s) as tenant_id",
            (customer_id,),
        )
        row = cur.fetchone()
    tid = (row or {}).get("tenant_id")
    return UUID(str(tid)) if tid else None


def _decimal_meta(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    if value is None or value == "":
        return default
    return Decimal(str(value))


def _handle_checkout_session_completed(
    conn,
    *,
    tenant_id: UUID,
    event_id: str,
    session: dict[str, Any],
    stripe_client: httpx.Client | None,
) -> dict[str, Any]:
    mode = session.get("mode")
    if mode == "setup":
        setup_intent_id = session.get("setup_intent")
        payment_method_id: str | None = None
        if isinstance(session.get("payment_method"), str):
            payment_method_id = session["payment_method"]
        elif setup_intent_id and (os.environ.get("STRIPE_SECRET_KEY") or stripe_client):
            setup_intent = stripe_request(
                "GET",
                f"setup_intents/{setup_intent_id}",
                client=stripe_client,
            )
            pm = setup_intent.get("payment_method")
            if isinstance(pm, str):
                payment_method_id = pm

        if payment_method_id:
            _persist_payment_method(
                conn,
                tenant_id=tenant_id,
                payment_method_id=payment_method_id,
                stripe_client=stripe_client,
            )
        return {"handled": True, "mode": "setup"}

    if mode != "payment":
        return {"handled": False, "mode": mode}

    meta = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    pack_id = str(meta.get("pack_id") or "custom")
    paid_usd = _decimal_meta(meta.get("paid_usd"))
    bonus_pct = _decimal_meta(meta.get("bonus_pct"))
    tokens_granted = _decimal_meta(meta.get("tokens_granted"))

    if tokens_granted <= 0 or paid_usd <= 0:
        try:
            computed = calculate_pack_tokens(
                pack_id,
                custom_amount_usd=paid_usd if pack_id == "custom" and paid_usd > 0 else None,
            )
            paid_usd = computed["paid_usd"]
            bonus_pct = computed["bonus_pct"]
            tokens_granted = computed["tokens_granted"]
        except ValueError:
            amount_total = session.get("amount_total")
            if amount_total is not None:
                paid_usd = (Decimal(str(amount_total)) / Decimal("100")).quantize(
                    Decimal("0.01"),
                )
                if pack_id == "custom":
                    computed = calculate_pack_tokens("custom", custom_amount_usd=paid_usd)
                else:
                    computed = calculate_pack_tokens(pack_id)
                bonus_pct = computed["bonus_pct"]
                tokens_granted = computed["tokens_granted"]

    actor_id = meta.get("actor_id")
    credit = credit_tokens_idempotent(
        conn,
        tenant_id=tenant_id,
        entry_type="checkout_purchase",
        tokens_granted=tokens_granted,
        paid_amount_usd=paid_usd,
        bonus_pct=bonus_pct,
        pack_id=pack_id if pack_id != "custom" else "custom",
        description=f"Checkout purchase ({pack_id})",
        actor_id=str(actor_id) if actor_id else None,
        stripe_event_id=event_id,
        stripe_checkout_session_id=str(session.get("id") or ""),
        stripe_invoice_id=_optional_str(session.get("invoice")),
        stripe_payment_intent_id=_optional_str(session.get("payment_intent")),
    )

    if isinstance(session.get("payment_method"), str):
        _persist_payment_method(
            conn,
            tenant_id=tenant_id,
            payment_method_id=session["payment_method"],
            stripe_client=stripe_client,
        )

    return {"handled": True, "mode": "payment", "credit": credit}


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _handle_invoice_paid(
    conn,
    *,
    tenant_id: UUID,
    event_id: str,
    invoice: dict[str, Any],
) -> dict[str, Any]:
    meta = invoice.get("metadata") if isinstance(invoice.get("metadata"), dict) else {}
    pack_id = str(meta.get("pack_id") or "custom")
    paid_usd = _decimal_meta(meta.get("paid_usd"))
    bonus_pct = _decimal_meta(meta.get("bonus_pct"))
    tokens_granted = _decimal_meta(meta.get("tokens_granted"))

    if tokens_granted <= 0:
        amount_paid = invoice.get("amount_paid")
        if amount_paid is not None:
            paid_usd = (Decimal(str(amount_paid)) / Decimal("100")).quantize(Decimal("0.01"))
        if pack_id == "custom" and paid_usd > 0:
            computed = calculate_pack_tokens("custom", custom_amount_usd=paid_usd)
        else:
            computed = calculate_pack_tokens(pack_id)
        paid_usd = computed["paid_usd"]
        bonus_pct = computed["bonus_pct"]
        tokens_granted = computed["tokens_granted"]

    entry_type = "auto_reload" if meta.get("auto_reload") == "true" else "checkout_purchase"
    credit = credit_tokens_idempotent(
        conn,
        tenant_id=tenant_id,
        entry_type=entry_type,
        tokens_granted=tokens_granted,
        paid_amount_usd=paid_usd,
        bonus_pct=bonus_pct,
        pack_id=pack_id if pack_id != "custom" else "custom",
        description="Stripe invoice paid",
        actor_id="system:stripe_webhook",
        stripe_event_id=event_id,
        stripe_invoice_id=str(invoice.get("id") or ""),
        invoice_pdf_url=invoice.get("invoice_pdf"),
        hosted_invoice_url=invoice.get("hosted_invoice_url"),
        metadata={"stripe_event_type": "invoice.paid"},
    )
    return {"handled": True, "credit": credit}


def _handle_setup_intent_succeeded(
    conn,
    *,
    tenant_id: UUID,
    setup_intent: dict[str, Any],
    stripe_client: httpx.Client | None,
) -> dict[str, Any]:
    payment_method_id: str | None = None
    pm = setup_intent.get("payment_method")
    if isinstance(pm, str):
        payment_method_id = pm
    elif isinstance(pm, dict) and pm.get("id"):
        card = _card_from_payment_method(pm)
        with conn.cursor() as cur:
            cur.execute(
                "select update_tenant_stripe_metadata(%s, %s, %s, %s, %s, %s, %s)",
                (
                    tenant_id,
                    None,
                    str(pm["id"]),
                    card.get("brand"),
                    card.get("last4"),
                    card.get("exp_month"),
                    card.get("exp_year"),
                ),
            )
        return {"handled": True}

    if payment_method_id:
        _persist_payment_method(
            conn,
            tenant_id=tenant_id,
            payment_method_id=payment_method_id,
            stripe_client=stripe_client,
        )
    return {"handled": True}


def process_stripe_webhook(
    payload: bytes,
    sig_header: str | None,
    *,
    stripe_client: httpx.Client | None = None,
) -> dict[str, Any]:
    if not verify_stripe_signature(payload, sig_header):
        raise PermissionError("invalid Stripe signature")

    event = json.loads(payload.decode("utf-8"))
    event_id = str(event.get("id") or "")
    event_type = str(event.get("type") or "")
    obj = event.get("data", {}).get("object")
    if not isinstance(obj, dict):
        obj = {}

    with db.connect(admin=True) as admin_conn:
        tenant_id = _resolve_tenant_id_from_stripe_object(admin_conn, obj)

    if tenant_id is None:
        logger.warning(
            "stripe webhook %s (%s) could not resolve tenant",
            event_id,
            event_type,
        )
        return {
            "received": True,
            "event_id": event_id,
            "event_type": event_type,
            "tenant_id": None,
            "handled": False,
        }

    result: dict[str, Any] = {
        "received": True,
        "event_id": event_id,
        "event_type": event_type,
        "tenant_id": str(tenant_id),
    }

    with db.connect(tenant_id=tenant_id) as conn:
        if event_type == "checkout.session.completed":
            result.update(
                _handle_checkout_session_completed(
                    conn,
                    tenant_id=tenant_id,
                    event_id=event_id,
                    session=obj,
                    stripe_client=stripe_client,
                ),
            )
        elif event_type == "invoice.paid":
            result.update(_handle_invoice_paid(conn, tenant_id=tenant_id, event_id=event_id, invoice=obj))
        elif event_type == "invoice.payment_failed":
            logger.warning(
                "stripe invoice.payment_failed for tenant %s invoice %s",
                tenant_id,
                obj.get("id"),
            )
            result.update(
                {
                    "handled": True,
                    "event_type": "invoice.payment_failed",
                    "tenant_id": str(tenant_id),
                },
            )
        elif event_type == "setup_intent.succeeded":
            result.update(
                _handle_setup_intent_succeeded(
                    conn,
                    tenant_id=tenant_id,
                    setup_intent=obj,
                    stripe_client=stripe_client,
                ),
            )
        else:
            result["handled"] = False

    return result