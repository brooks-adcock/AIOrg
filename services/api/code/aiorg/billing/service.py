"""Customer billing overview, settings updates, and Stripe Hosted Checkout/Portal sessions."""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx

from aiorg.auth import AuthContext
from aiorg.billing.packs import (
    CATALOG_PACK_IDS,
    calculate_pack_tokens,
    packs_payload,
    serialize_pack,
)

_CUSTOMER_BILLING_OMIT = frozenset(
    {"margin_pct", "default_margin_pct", "effective_margin_pct"},
)


def _stripe_call(
    method: str,
    path: str,
    *,
    data: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    import aiorg.billing as billing_pkg

    return billing_pkg.stripe_request(method, path, data=data, client=client)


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


def serialize_customer_billing(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in row.items():
        if key in _CUSTOMER_BILLING_OMIT:
            continue
        if key in {"token_balance", "auto_reload_threshold_tokens"}:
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
    return out


def serialize_ledger_row(row: dict[str, Any]) -> dict[str, Any]:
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


def fetch_billing_state(conn, tenant_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("select * from get_tenant_billing_state(%s::uuid)", (tenant_id,))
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


def get_billing_overview(conn, *, auth: AuthContext, days: int = 30) -> dict[str, Any]:
    period_days = max(int(days), 1)
    state = fetch_billing_state(conn, auth.tenant_id)

    with conn.cursor() as cur:
        cur.execute(
            """
            select coalesce(sum(aiorg_tokens), 0) as total_tokens
            from usage_events
            where tenant_id = %s
              and created_at >= now() - make_interval(days => %s::int)
            """,
            (auth.tenant_id, period_days),
        )
        total_row = cur.fetchone() or {}

        cur.execute(
            """
            select source_type,
                   coalesce(sum(aiorg_tokens), 0) as aiorg_tokens,
                   count(*)::bigint as event_count
            from usage_events
            where tenant_id = %s
              and created_at >= now() - make_interval(days => %s::int)
            group by source_type
            order by sum(aiorg_tokens) desc
            """,
            (auth.tenant_id, period_days),
        )
        by_source_rows = cur.fetchall() or []

        cur.execute(
            """
            select coalesce(a.department, 'platform') as department,
                   coalesce(sum(ue.aiorg_tokens), 0) as aiorg_tokens,
                   count(*)::bigint as event_count
            from usage_events ue
            left join agents a
              on a.tenant_id = ue.tenant_id and a.id = ue.agent_id
            where ue.tenant_id = %s
              and ue.created_at >= now() - make_interval(days => %s::int)
            group by coalesce(a.department, 'platform')
            order by sum(ue.aiorg_tokens) desc
            """,
            (auth.tenant_id, period_days),
        )
        by_department_rows = cur.fetchall() or []

        cur.execute(
            """
            select ue.agent_id, a.slug as agent_slug, a.name as agent_name, a.department,
                   coalesce(sum(ue.aiorg_tokens), 0) as aiorg_tokens,
                   count(*)::bigint as event_count
            from usage_events ue
            join agents a
              on a.tenant_id = ue.tenant_id and a.id = ue.agent_id
            where ue.tenant_id = %s
              and ue.created_at >= now() - make_interval(days => %s::int)
            group by ue.agent_id, a.slug, a.name, a.department
            order by sum(ue.aiorg_tokens) desc
            """,
            (auth.tenant_id, period_days),
        )
        by_node_rows = cur.fetchall() or []

        cur.execute(
            """
            select date_trunc('day', created_at)::date as day,
                   coalesce(sum(aiorg_tokens), 0) as aiorg_tokens
            from usage_events
            where tenant_id = %s
              and created_at >= now() - make_interval(days => %s::int)
            group by date_trunc('day', created_at)::date
            order by day asc
            """,
            (auth.tenant_id, period_days),
        )
        daily_burn_rows = cur.fetchall() or []

        cur.execute(
            """
            select * from billing_ledger_entries
            where tenant_id = %s
            order by created_at desc
            limit 100
            """,
            (auth.tenant_id,),
        )
        ledger_rows = cur.fetchall() or []

    usage_summary = {
        "period_days": period_days,
        "total_tokens": _float(total_row.get("total_tokens")),
        "by_source": [
            {
                "source_type": r["source_type"],
                "aiorg_tokens": _float(r.get("aiorg_tokens")),
                "event_count": int(r.get("event_count") or 0),
            }
            for r in by_source_rows
        ],
        "by_department": [
            {
                "department": r["department"],
                "aiorg_tokens": _float(r.get("aiorg_tokens")),
                "event_count": int(r.get("event_count") or 0),
            }
            for r in by_department_rows
        ],
        "by_node": [
            {
                "agent_id": str(r["agent_id"]),
                "agent_slug": r["agent_slug"],
                "agent_name": r["agent_name"],
                "department": r["department"],
                "aiorg_tokens": _float(r.get("aiorg_tokens")),
                "event_count": int(r.get("event_count") or 0),
            }
            for r in by_node_rows
        ],
        "daily_burn": [
            {"day": _iso(r["day"]), "aiorg_tokens": _float(r.get("aiorg_tokens"))}
            for r in daily_burn_rows
        ],
    }

    return {
        "billing": serialize_customer_billing(state),
        "packs": packs_payload(),
        "usage_summary": usage_summary,
        "ledger": [serialize_ledger_row(r) for r in ledger_rows],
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
    clear_billing_email: bool = False,
    monthly_token_budget: int | None = None,
    clear_monthly_token_budget: bool = False,
) -> dict[str, Any]:
    if not auth.is_admin:
        raise PermissionError("Tenant admin access required")

    if auto_reload_pack_id is not None and auto_reload_pack_id not in CATALOG_PACK_IDS:
        raise ValueError(f"invalid auto_reload_pack_id: {auto_reload_pack_id}")

    if auto_reload_threshold_tokens is not None:
        if Decimal(str(auto_reload_threshold_tokens)) < 0:
            raise ValueError("auto_reload_threshold_tokens must be >= 0")

    if monthly_token_budget is not None and monthly_token_budget <= 0:
        raise ValueError("monthly_token_budget must be > 0 when set")

    with conn.cursor() as cur:
        cur.execute(
            "select update_tenant_billing_settings(%s::uuid, %s::boolean, %s::numeric, %s::text, %s::text, %s::bigint, %s::boolean, %s::boolean)",
            (
                auth.tenant_id,
                auto_reload_enabled,
                auto_reload_threshold_tokens,
                auto_reload_pack_id,
                billing_email,
                monthly_token_budget,
                clear_monthly_token_budget,
                clear_billing_email,
            ),
        )

    return {"billing": serialize_customer_billing(fetch_billing_state(conn, auth.tenant_id))}


def ensure_stripe_customer(
    conn,
    *,
    tenant_id: UUID,
    state: dict[str, Any] | None = None,
    stripe_client: httpx.Client | None = None,
) -> str:
    billing = state if state is not None else fetch_billing_state(conn, tenant_id)
    existing = billing.get("stripe_customer_id")
    if existing:
        return str(existing)

    email = billing.get("billing_email") or f"billing+{billing.get('slug')}@placeholder.local"
    customer = _stripe_call(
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
            "select update_tenant_stripe_metadata(%s::uuid, %s::text, %s::text, %s::text, %s::text, %s::int, %s::int)",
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
    state = fetch_billing_state(conn, auth.tenant_id)
    customer_id = ensure_stripe_customer(
        conn, tenant_id=auth.tenant_id, state=state, stripe_client=stripe_client,
    )

    unit_amount_cents = int((paid_usd * Decimal("100")).quantize(Decimal("1")))
    product_name = f"{pack['name']} — {pack['tokens_granted']} AIOrg Tokens"

    session = _stripe_call(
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
        "pack": serialize_pack(pack),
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

    state = fetch_billing_state(conn, auth.tenant_id)
    customer_id = ensure_stripe_customer(
        conn, tenant_id=auth.tenant_id, state=state, stripe_client=stripe_client,
    )

    session = _stripe_call(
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

    state = fetch_billing_state(conn, auth.tenant_id)
    customer_id = ensure_stripe_customer(
        conn, tenant_id=auth.tenant_id, state=state, stripe_client=stripe_client,
    )

    portal = _stripe_call(
        "POST",
        "billing_portal/sessions",
        data={
            "customer": customer_id,
            "return_url": return_url or _billing_return_url("/billing"),
        },
        client=stripe_client,
    )
    return {"url": portal.get("url")}
