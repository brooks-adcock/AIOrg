"""Idempotent token crediting, off-session auto-reload invoicing, and Stripe webhooks."""

from __future__ import annotations

import json
import logging
import os
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import psycopg.errors

from aiorg import db
from aiorg.billing.packs import calculate_pack_tokens
from aiorg.billing.service import fetch_billing_state
from aiorg.billing.stripe_client import verify_stripe_signature
from aiorg.uuid7 import uuid7

logger = logging.getLogger(__name__)


def _stripe_call(
    method: str,
    path: str,
    *,
    data: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    import aiorg.billing as billing_pkg

    return billing_pkg.stripe_request(method, path, data=data, client=client)


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _decimal_meta(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    if value is None or value == "":
        return default
    return Decimal(str(value))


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
        select * from billing_ledger_entries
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
            set invoice_pdf_url = coalesce(%s, invoice_pdf_url),
                hosted_invoice_url = coalesce(%s, hosted_invoice_url)
            where id = %s
            """,
            (invoice_pdf_url, hosted_invoice_url, ledger_id),
        )


def _deduped_result(
    conn,
    existing: dict[str, Any],
    *,
    invoice_pdf_url: str | None,
    hosted_invoice_url: str | None,
) -> dict[str, Any]:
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
    event_id = _optional_str(stripe_event_id)
    session_id = _optional_str(stripe_checkout_session_id)
    invoice_id = _optional_str(stripe_invoice_id)
    pi_id = _optional_str(stripe_payment_intent_id)

    existing = _find_existing_ledger(
        conn,
        stripe_event_id=event_id,
        stripe_invoice_id=invoice_id,
        stripe_checkout_session_id=session_id,
    )
    if existing is not None:
        return _deduped_result(
            conn,
            existing,
            invoice_pdf_url=invoice_pdf_url,
            hosted_invoice_url=hosted_invoice_url,
        )

    ledger_id = uuid7()
    try:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    "select * from apply_tenant_token_delta(%s::uuid, %s::numeric)",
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
                        event_id,
                        session_id,
                        invoice_id,
                        pi_id,
                        invoice_pdf_url,
                        hosted_invoice_url,
                        description,
                        actor_id,
                        db.jsonb(metadata or {}),
                    ),
                )
    except psycopg.errors.UniqueViolation:
        existing = _find_existing_ledger(
            conn,
            stripe_event_id=event_id,
            stripe_invoice_id=invoice_id,
            stripe_checkout_session_id=session_id,
        )
        if existing is None:
            raise
        return _deduped_result(
            conn,
            existing,
            invoice_pdf_url=invoice_pdf_url,
            hosted_invoice_url=hosted_invoice_url,
        )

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
    state = fetch_billing_state(conn, tenant_id)
    customer_id = state.get("stripe_customer_id")
    payment_method_id = state.get("stripe_default_payment_method_id")
    if not customer_id or not payment_method_id:
        raise ValueError("no saved payment method for auto-reload")

    balance = Decimal(str(state.get("token_balance") or 0))
    threshold = Decimal(str(state.get("auto_reload_threshold_tokens") or 0))

    if not force:
        if not state.get("auto_reload_enabled"):
            return {"triggered": False, "reason": "auto_reload_disabled"}
        if balance >= threshold:
            return {"triggered": False, "reason": "balance_above_threshold"}

    pack_id = str(state.get("auto_reload_pack_id") or "growth_500")
    pack = calculate_pack_tokens(pack_id)
    paid_usd = pack["paid_usd"]
    unit_amount_cents = int((paid_usd * Decimal("100")).quantize(Decimal("1")))

    _stripe_call(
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

    invoice = _stripe_call(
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
    paid_invoice = _stripe_call("POST", f"invoices/{invoice_id}/pay", client=stripe_client)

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


def run_post_commit_auto_reload(*, tenant_id: UUID) -> None:
    """Execute off-session auto-reload outside any caller usage transaction."""
    try:
        with db.connect(tenant_id=tenant_id) as conn:
            trigger_auto_reload(conn, tenant_id=tenant_id, force=False)
    except Exception:
        logger.warning(
            "auto-reload failed for tenant %s after balance crossed threshold",
            tenant_id,
            exc_info=True,
        )


def _save_payment_method_metadata(
    conn,
    *,
    tenant_id: UUID,
    payment_method_id: str,
    pm: dict[str, Any],
) -> None:
    card = pm.get("card") if isinstance(pm.get("card"), dict) else {}
    with conn.cursor() as cur:
        cur.execute(
            "select update_tenant_stripe_metadata(%s::uuid, %s::text, %s::text, %s::text, %s::text, %s::int, %s::int)",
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


def _persist_payment_method(
    conn,
    *,
    tenant_id: UUID,
    payment_method_id: str,
    stripe_client: httpx.Client | None = None,
) -> None:
    pm = _stripe_call("GET", f"payment_methods/{payment_method_id}", client=stripe_client)
    _save_payment_method_metadata(
        conn, tenant_id=tenant_id, payment_method_id=payment_method_id, pm=pm,
    )


def _resolve_tenant_id_from_stripe_object(conn, obj: dict[str, Any]) -> UUID | None:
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


def _resolve_pack_amounts(
    meta: dict[str, Any],
    fallback_cents: Any,
) -> tuple[str, Decimal, Decimal, Decimal]:
    pack_id = str(meta.get("pack_id") or "custom")
    paid_usd = _decimal_meta(meta.get("paid_usd"))
    bonus_pct = _decimal_meta(meta.get("bonus_pct"))
    tokens_granted = _decimal_meta(meta.get("tokens_granted"))

    if tokens_granted > 0 and paid_usd > 0:
        return pack_id, paid_usd, bonus_pct, tokens_granted

    if fallback_cents is not None and paid_usd <= 0:
        paid_usd = (Decimal(str(fallback_cents)) / Decimal("100")).quantize(Decimal("0.01"))
    computed = calculate_pack_tokens(
        pack_id,
        custom_amount_usd=paid_usd if pack_id == "custom" and paid_usd > 0 else None,
    )
    return (
        pack_id,
        computed["paid_usd"],
        computed["bonus_pct"],
        computed["tokens_granted"],
    )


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
        payment_method_id: str | None = None
        if isinstance(session.get("payment_method"), str):
            payment_method_id = session["payment_method"]
        elif session.get("setup_intent") and (os.environ.get("STRIPE_SECRET_KEY") or stripe_client):
            setup_intent = _stripe_call(
                "GET",
                f"setup_intents/{session['setup_intent']}",
                client=stripe_client,
            )
            if isinstance(setup_intent.get("payment_method"), str):
                payment_method_id = setup_intent["payment_method"]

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
    pack_id, paid_usd, bonus_pct, tokens_granted = _resolve_pack_amounts(
        meta, session.get("amount_total"),
    )
    actor_id = _optional_str(meta.get("actor_id"))
    credit = credit_tokens_idempotent(
        conn,
        tenant_id=tenant_id,
        entry_type="checkout_purchase",
        tokens_granted=tokens_granted,
        paid_amount_usd=paid_usd,
        bonus_pct=bonus_pct,
        pack_id=pack_id,
        description=f"Checkout purchase ({pack_id})",
        actor_id=actor_id,
        stripe_event_id=event_id,
        stripe_checkout_session_id=_optional_str(session.get("id")),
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


def _handle_invoice_paid(
    conn,
    *,
    tenant_id: UUID,
    event_id: str,
    invoice: dict[str, Any],
) -> dict[str, Any]:
    meta = invoice.get("metadata") if isinstance(invoice.get("metadata"), dict) else {}
    pack_id, paid_usd, bonus_pct, tokens_granted = _resolve_pack_amounts(
        meta, invoice.get("amount_paid"),
    )
    entry_type = "auto_reload" if meta.get("auto_reload") == "true" else "checkout_purchase"
    credit = credit_tokens_idempotent(
        conn,
        tenant_id=tenant_id,
        entry_type=entry_type,
        tokens_granted=tokens_granted,
        paid_amount_usd=paid_usd,
        bonus_pct=bonus_pct,
        pack_id=pack_id,
        description="Stripe invoice paid",
        actor_id="system:stripe_webhook",
        stripe_event_id=event_id,
        stripe_invoice_id=_optional_str(invoice.get("id")),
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
    pm = setup_intent.get("payment_method")
    if isinstance(pm, dict) and pm.get("id"):
        _save_payment_method_metadata(
            conn, tenant_id=tenant_id, payment_method_id=str(pm["id"]), pm=pm,
        )
        return {"handled": True}
    if isinstance(pm, str) and pm:
        _persist_payment_method(
            conn, tenant_id=tenant_id, payment_method_id=pm, stripe_client=stripe_client,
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
    event_id = _optional_str(event.get("id")) or ""
    event_type = str(event.get("type") or "")
    obj = event.get("data", {}).get("object")
    if not isinstance(obj, dict):
        obj = {}

    with db.connect() as lookup_conn:
        tenant_id = _resolve_tenant_id_from_stripe_object(lookup_conn, obj)

    if tenant_id is None:
        logger.warning("stripe webhook %s (%s) could not resolve tenant", event_id, event_type)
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
            result.update(
                _handle_invoice_paid(conn, tenant_id=tenant_id, event_id=event_id, invoice=obj),
            )
        elif event_type == "invoice.payment_failed":
            logger.warning(
                "stripe invoice.payment_failed for tenant %s invoice %s",
                tenant_id,
                obj.get("id"),
            )
            result["handled"] = True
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
