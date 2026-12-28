from __future__ import annotations

import hashlib
import hmac
import json
import time
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from aiorg import billing, commit, db
from aiorg.billing import calculate_pack_tokens
from aiorg.metering import UsageEvent, usage_meter
from aiorg.seed import TENANT_SLUG, seed_dogfood
from aiorg.uuid7 import uuid7
from app import create_app
from tests.test_mcp_and_api_auth import _admin_headers, _user_headers

DOGFOOD_TOKEN_BALANCE = Decimal("5000000.00")
WEBHOOK_SECRET = "whsec_pytest_billing_secret"


def _client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


def _dogfood_tenant_id(conn) -> UUID:
    with conn.cursor() as cur:
        cur.execute("select id from tenants where slug = %s", (TENANT_SLUG,))
        row = cur.fetchone()
    assert row is not None
    return row["id"]


def _restore_dogfood_billing_state() -> None:
    seed_dogfood(reset=True)
    with db.connect(admin=True) as conn:
        tenant_id = _dogfood_tenant_id(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                update tenants
                set token_balance = 5000000.00,
                    monthly_token_budget = null,
                    margin_pct = null,
                    status = 'active',
                    stripe_customer_id = null,
                    stripe_default_payment_method_id = null,
                    payment_method_brand = null,
                    payment_method_last4 = null,
                    payment_method_exp_month = null,
                    payment_method_exp_year = null,
                    auto_reload_enabled = false,
                    auto_reload_threshold_tokens = 500000.00,
                    auto_reload_pack_id = 'growth_500',
                    billing_email = null,
                    flagged_for_deletion_at = null,
                    purge_scheduled_at = null,
                    purged_at = null
                where id = %s
                """,
                (tenant_id,),
            )
            cur.execute("delete from usage_events where tenant_id = %s", (tenant_id,))
            cur.execute(
                """
                delete from billing_ledger_entries
                where tenant_id = %s and entry_type <> 'seed_grant'
                """,
                (tenant_id,),
            )
            cur.execute(
                "update platform_billing_settings set default_margin_pct = 30.00"
            )


def _stripe_signature(payload: bytes, *, secret: str = WEBHOOK_SECRET, timestamp: int | None = None) -> str:
    ts = str(timestamp if timestamp is not None else int(time.time()))
    digest = hmac.new(secret.encode(), f"{ts}.{payload.decode()}".encode(), hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def _mock_stripe_happy(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    if method == "POST" and path == "/v1/customers":
        return {"id": "cus_pytest_new"}
    if method == "POST" and "checkout/sessions" in path:
        return {"id": "cs_pytest", "url": "https://checkout.stripe.com/pytest"}
    if method == "POST" and "billing_portal/sessions" in path:
        return {"url": "https://billing.stripe.com/pytest"}
    if method == "POST" and "setup_intents" in path:
        return {"id": "seti_pytest", "client_secret": "seti_secret_pytest"}
    if method == "GET" and "payment_methods/" in path:
        return {
            "id": "pm_pytest_visa",
            "card": {"brand": "visa", "last4": "4242", "exp_month": 3, "exp_year": 2032},
        }
    if method == "POST" and path.endswith("/pay"):
        return {"id": "inv_pytest_paid", "status": "paid"}
    if method == "POST" and path.endswith("/invoiceitems"):
        return {"id": "ii_pytest"}
    if method == "POST" and path.endswith("/invoices"):
        return {"id": "inv_pytest", "status": "draft", "customer": "cus_pytest"}
    if method == "POST" and path.endswith("/finalize"):
        return {"id": "inv_pytest", "status": "open", "payment_intent": "pi_pytest"}
    return {"id": "stripe_obj_pytest"}


def _assert_no_pci_or_cogs_keys(value: Any, *, path: str = "$") -> None:
    banned = {"card_number", "pan", "cvc", "cvv", "raw_cost_usd", "margin_pct"}
    if isinstance(value, dict):
        for key, nested in value.items():
            assert key not in banned, f"unexpected key {key} at {path}"
            _assert_no_pci_or_cogs_keys(nested, path=f"{path}.{key}")
    elif isinstance(value, list):
        for idx, nested in enumerate(value):
            _assert_no_pci_or_cogs_keys(nested, path=f"{path}[{idx}]")


def test_token_pack_tiers_and_custom_amount_bonuses() -> None:
  try:
    expected_tiers = [
      ("starter_100", Decimal("100"), Decimal("0"), Decimal("1000000"), Decimal("100")),
      ("growth_500", Decimal("500"), Decimal("5"), Decimal("5250000"), Decimal("525")),
      ("scale_2000", Decimal("2000"), Decimal("10"), Decimal("22000000"), Decimal("2200")),
      ("enterprise_10000", Decimal("10000"), Decimal("15"), Decimal("115000000"), Decimal("11500")),
    ]
    for pack_id, paid, bonus, tokens, usd_equiv in expected_tiers:
      pack = calculate_pack_tokens(pack_id)
      assert pack["paid_usd"] == paid
      assert pack["bonus_pct"] == bonus
      assert pack["tokens_granted"] == tokens
      assert pack["usd_equivalent_value"] == usd_equiv

    custom_cases = [
      (Decimal("100"), Decimal("0"), Decimal("1000000")),
      (Decimal("499.99"), Decimal("0"), Decimal("4999900")),
      (Decimal("500"), Decimal("5"), Decimal("5250000")),
      (Decimal("1999.99"), Decimal("5"), Decimal("20999900.00")),
      (Decimal("2000"), Decimal("10"), Decimal("22000000")),
      (Decimal("10000"), Decimal("15"), Decimal("115000000")),
      (Decimal("25000"), Decimal("15"), Decimal("287500000")),
    ]
    for paid_usd, bonus_pct, tokens_granted in custom_cases:
      pack = calculate_pack_tokens("custom", custom_amount_usd=paid_usd)
      assert pack["bonus_pct"] == bonus_pct
      assert pack["tokens_granted"] == tokens_granted
      assert pack["paid_usd"] == paid_usd

    with pytest.raises(ValueError, match="unknown pack_id"):
      calculate_pack_tokens("not_a_pack")
    with pytest.raises(ValueError, match="custom_amount_usd must be between"):
      calculate_pack_tokens("custom", custom_amount_usd=Decimal("24.99"))
    with pytest.raises(ValueError, match="custom_amount_usd must be between"):
      calculate_pack_tokens("custom", custom_amount_usd=Decimal("100001"))
  finally:
    _restore_dogfood_billing_state()


def test_billing_overview_rollups_and_zero_pci_no_cogs_exposure() -> None:
  client = _client()
  admin = _admin_headers()
  try:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    agent_run_id = uuid7()
    session_id = uuid7()
    with db.connect(admin=True) as conn:
      usage_meter.record(
        conn,
        UsageEvent(
          tenant_id=tenant_id,
          provider="anthropic",
          meter_kind="llm_input_tokens",
          quantity=Decimal("1500"),
          unit="token",
          source_type="agent_run",
          source_id=agent_run_id,
          metadata={"model": "claude-sonnet-4-6"},
        ),
      )
      usage_meter.record(
        conn,
        UsageEvent(
          tenant_id=tenant_id,
          provider="tavus",
          meter_kind="video_seconds",
          quantity=Decimal("120"),
          unit="second",
          source_type="agent_session",
          source_id=session_id,
          metadata={"variant_key": "A"},
        ),
      )

    overview = client.get("/v1/billing/overview", headers=admin)
    assert overview.status_code == 200, overview.text
    body = overview.json()
    _assert_no_pci_or_cogs_keys(body)

    assert body["is_admin"] is True
    assert body["billing"]["token_balance"] < float(DOGFOOD_TOKEN_BALANCE)
    assert body["billing"]["token_balance"] > 0
    assert body["packs"]["custom_limits"]["min_usd"] == 25.0
    assert body["packs"]["custom_limits"]["max_usd"] == 100000.0
    assert len(body["packs"]["catalog"]) == 4

    summary = body["usage_summary"]
    assert summary["total_tokens"] > 0
    assert summary["by_source"]
    source_types = {row["source_type"] for row in summary["by_source"]}
    assert "agent_run" in source_types
    assert "agent_session" in source_types
    assert summary["by_department"]
    assert summary["daily_burn"]
    assert isinstance(summary["by_node"], list)

    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    spec_text = json.dumps(openapi.json()).lower()
    billing_paths = {
      path: ops
      for path, ops in openapi.json()["paths"].items()
      if path.startswith("/v1/billing")
    }
    assert billing_paths
    billing_spec_text = json.dumps(billing_paths).lower()
    for forbidden in ("card_number", "pan", "cvc", "cvv"):
      assert forbidden not in billing_spec_text
      assert forbidden not in spec_text
  finally:
    _restore_dogfood_billing_state()


def test_billing_rbac_view_all_admin_manage() -> None:
  client = _client()
  admin = _admin_headers()
  viewer = _user_headers("billing-viewer", "sales")
  try:
    seed_dogfood(reset=True)

    read = client.get("/v1/billing/overview", headers=viewer)
    assert read.status_code == 200, read.text
    assert read.json()["is_admin"] is False

    mutating: list[tuple[str, str, dict[str, Any] | None]] = [
      ("PATCH", "/v1/billing/settings", {"auto_reload_enabled": True}),
      ("POST", "/v1/billing/checkout-session", {"pack_id": "starter_100"}),
      ("POST", "/v1/billing/setup-session", {}),
      ("POST", "/v1/billing/portal-session", {}),
      ("POST", "/v1/billing/auto-reload/trigger", {}),
    ]
    for method, path, payload in mutating:
      if method == "PATCH":
        resp = client.patch(path, headers=viewer, json=payload)
      else:
        resp = client.post(path, headers=viewer, json=payload or {})
      assert resp.status_code == 403, f"{method} {path} expected 403, got {resp.status_code}: {resp.text}"

    monkeypatch = pytest.MonkeyPatch()
    try:
      monkeypatch.setattr(billing, "stripe_request", _mock_stripe_happy)
      ok_settings = client.patch(
        "/v1/billing/settings",
        headers=admin,
        json={
          "auto_reload_enabled": True,
          "auto_reload_pack_id": "starter_100",
          "billing_email": "billing@example.com",
          "monthly_token_budget": 250000,
        },
      )
      assert ok_settings.status_code == 200, ok_settings.text
      settings_body = ok_settings.json()["billing"]
      assert settings_body["auto_reload_enabled"] is True
      assert settings_body["auto_reload_pack_id"] == "starter_100"
      assert settings_body["billing_email"] == "billing@example.com"
      assert settings_body["monthly_token_budget"] == 250000

      clear_budget = client.patch(
        "/v1/billing/settings",
        headers=admin,
        json={"clear_monthly_token_budget": True, "clear_billing_email": True},
      )
      assert clear_budget.status_code == 200, clear_budget.text
      assert clear_budget.json()["billing"]["monthly_token_budget"] is None
      assert clear_budget.json()["billing"]["billing_email"] is None
    finally:
      monkeypatch.undo()
  finally:
    _restore_dogfood_billing_state()


def test_stripe_checkout_setup_portal_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
  client = _client()
  admin = _admin_headers()
  try:
    seed_dogfood(reset=True)
    monkeypatch.setattr(billing, "stripe_request", _mock_stripe_happy)

    checkout = client.post(
      "/v1/billing/checkout-session",
      headers=admin,
      json={"pack_id": "growth_500"},
    )
    assert checkout.status_code == 200, checkout.text
    checkout_body = checkout.json()
    assert checkout_body["session_id"] == "cs_pytest"
    assert checkout_body["url"].startswith("https://checkout.stripe.com/")
    assert checkout_body["pack"]["pack_id"] == "growth_500"
    assert checkout_body["pack"]["tokens_granted"] == 5250000.0

    custom = client.post(
      "/v1/billing/checkout-session",
      headers=admin,
      json={"pack_id": "custom", "custom_amount_usd": 750},
    )
    assert custom.status_code == 200, custom.text
    assert custom.json()["pack"]["tokens_granted"] == 7875000.0

    setup = client.post("/v1/billing/setup-session", headers=admin)
    assert setup.status_code == 200, setup.text
    assert setup.json()["session_id"] == "cs_pytest"
    assert setup.json()["url"].startswith("https://checkout.stripe.com/")

    portal = client.post("/v1/billing/portal-session", headers=admin)
    assert portal.status_code == 200, portal.text
    assert portal.json()["url"].startswith("https://billing.stripe.com/")
  finally:
    _restore_dogfood_billing_state()


def test_stripe_webhook_signature_and_multi_key_idempotency(monkeypatch: pytest.MonkeyPatch) -> None:
  client = _client()
  try:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    customer_id = "cus_webhook_pytest"
    with db.connect(admin=True) as conn:
      with conn.cursor() as cur:
        cur.execute(
          "update tenants set stripe_customer_id = %s, token_balance = 5000000.00 where id = %s",
          (customer_id, tenant_id),
        )

    monkeypatch.setattr(billing, "stripe_request", _mock_stripe_happy)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_pytest")

    payload = {
      "id": "evt_checkout_1",
      "type": "checkout.session.completed",
      "data": {
        "object": {
          "id": "cs_webhook_1",
          "mode": "payment",
          "customer": customer_id,
          "payment_status": "paid",
          "amount_total": 10000,
          "metadata": {"tenant_id": str(tenant_id), "pack_id": "starter_100"},
        }
      },
    }
    body = json.dumps(payload).encode()
    missing_sig = client.post(
      "/v1/webhooks/stripe",
      content=body,
      headers={"Content-Type": "application/json"},
    )
    assert missing_sig.status_code == 400
    assert "signature" in missing_sig.json()["detail"].lower()

    bad_sig = client.post(
      "/v1/webhooks/stripe",
      content=body,
      headers={"Content-Type": "application/json", "Stripe-Signature": "t=1,v1=deadbeef"},
    )
    assert bad_sig.status_code == 400

    first = client.post(
      "/v1/webhooks/stripe",
      content=body,
      headers={
        "Content-Type": "application/json",
        "Stripe-Signature": _stripe_signature(body),
      },
    )
    assert first.status_code == 200, first.text
    first_credit = first.json()["credit"]
    assert first_credit["credited"] is True
    assert first_credit["deduped"] is False
    assert first_credit["balance_after_tokens"] == 6000000.0

    duplicate_event = dict(payload)
    duplicate_event["id"] = "evt_checkout_1"
    dup_body = json.dumps(duplicate_event).encode()
    second = client.post(
      "/v1/webhooks/stripe",
      content=dup_body,
      headers={
        "Content-Type": "application/json",
        "Stripe-Signature": _stripe_signature(dup_body),
      },
    )
    assert second.status_code == 200, second.text
    assert second.json()["credit"]["deduped"] is True
    assert second.json()["credit"]["credited"] is False

    duplicate_session = dict(payload)
    duplicate_session["id"] = "evt_checkout_2"
    dup_session_body = json.dumps(duplicate_session).encode()
    third = client.post(
      "/v1/webhooks/stripe",
      content=dup_session_body,
      headers={
        "Content-Type": "application/json",
        "Stripe-Signature": _stripe_signature(dup_session_body),
      },
    )
    assert third.status_code == 200, third.text
    assert third.json()["credit"]["deduped"] is True

    setup_payload = {
      "id": "evt_setup_1",
      "type": "setup_intent.succeeded",
      "data": {
        "object": {
          "id": "seti_webhook_1",
          "customer": customer_id,
          "payment_method": "pm_pytest_visa",
          "metadata": {"tenant_id": str(tenant_id)},
        }
      },
    }
    setup_body = json.dumps(setup_payload).encode()
    setup_resp = client.post(
      "/v1/webhooks/stripe",
      content=setup_body,
      headers={
        "Content-Type": "application/json",
        "Stripe-Signature": _stripe_signature(setup_body),
      },
    )
    assert setup_resp.status_code == 200, setup_resp.text
    assert setup_resp.json()["handled"] is True

    with db.connect(admin=True) as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          select stripe_default_payment_method_id, payment_method_brand, payment_method_last4
          from tenants where id = %s
          """,
          (tenant_id,),
        )
        pm_row = cur.fetchone()
    assert pm_row["stripe_default_payment_method_id"] == "pm_pytest_visa"
    assert pm_row["payment_method_brand"] == "visa"
    assert pm_row["payment_method_last4"] == "4242"

    sync_invoice_id = "in_sync_credit_pytest"
    with db.connect(admin=True) as conn:
      sync = billing.credit_tokens_idempotent(
        conn,
        tenant_id=tenant_id,
        entry_type="auto_reload",
        tokens_granted=Decimal("1000000"),
        paid_amount_usd=Decimal("100"),
        bonus_pct=Decimal("0"),
        pack_id="starter_100",
        description="sync credit before webhook",
        stripe_invoice_id=sync_invoice_id,
      )
      assert sync["credited"] is True
      with conn.cursor() as cur:
        cur.execute("select token_balance from tenants where id = %s", (tenant_id,))
        balance_after_sync = Decimal(str(cur.fetchone()["token_balance"]))

    invoice_payload = {
      "id": "evt_invoice_after_sync",
      "type": "invoice.paid",
      "data": {
        "object": {
          "id": sync_invoice_id,
          "customer": customer_id,
          "status": "paid",
          "amount_paid": 10000,
          "metadata": {"tenant_id": str(tenant_id), "pack_id": "starter_100"},
        }
      },
    }
    invoice_body = json.dumps(invoice_payload).encode()
    invoice_resp = client.post(
      "/v1/webhooks/stripe",
      content=invoice_body,
      headers={
        "Content-Type": "application/json",
        "Stripe-Signature": _stripe_signature(invoice_body),
      },
    )
    assert invoice_resp.status_code == 200, invoice_resp.text
    assert invoice_resp.json()["credit"]["deduped"] is True
    assert invoice_resp.json()["credit"]["credited"] is False

    with db.connect(admin=True) as conn:
      with conn.cursor() as cur:
        cur.execute("select token_balance from tenants where id = %s", (tenant_id,))
        balance_after_webhook = Decimal(str(cur.fetchone()["token_balance"]))
    assert balance_after_webhook == balance_after_sync

    invoice_only = {
      "id": "evt_invoice_unique",
      "type": "invoice.paid",
      "data": {
        "object": {
          "id": "in_invoice_unique",
          "customer": customer_id,
          "status": "paid",
          "amount_paid": 50000,
          "metadata": {"tenant_id": str(tenant_id), "pack_id": "growth_500"},
        }
      },
    }
    inv1_body = json.dumps(invoice_only).encode()
    inv1 = client.post(
      "/v1/webhooks/stripe",
      content=inv1_body,
      headers={
        "Content-Type": "application/json",
        "Stripe-Signature": _stripe_signature(inv1_body),
      },
    )
    assert inv1.status_code == 200, inv1.text
    assert inv1.json()["credit"]["credited"] is True

    invoice_only["id"] = "evt_invoice_dup"
    inv2_body = json.dumps(invoice_only).encode()
    inv2 = client.post(
      "/v1/webhooks/stripe",
      content=inv2_body,
      headers={
        "Content-Type": "application/json",
        "Stripe-Signature": _stripe_signature(inv2_body),
      },
    )
    assert inv2.status_code == 200, inv2.text
    assert inv2.json()["credit"]["deduped"] is True

    with db.connect(admin=True) as conn:
      with conn.cursor() as cur:
        cur.execute("select token_balance from tenants where id = %s", (tenant_id,))
        final_balance = Decimal(str(cur.fetchone()["token_balance"]))
    assert final_balance == balance_after_sync + Decimal("5250000")
  finally:
    _restore_dogfood_billing_state()


def test_auto_reload_threshold_crossing_and_fault_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
  seed = seed_dogfood(reset=True)
  tenant_id = UUID(seed["tenant_id"])
  run_id: UUID | None = None
  try:
    stripe_calls: list[tuple[str, str]] = []

    def mock_stripe_reload(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
      stripe_calls.append((method, path))
      return _mock_stripe_happy(method, path, **kwargs)

    monkeypatch.setattr(billing, "stripe_request", mock_stripe_reload)

    with db.connect(admin=True) as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          update tenants
          set stripe_customer_id = %s,
              stripe_default_payment_method_id = %s,
              auto_reload_enabled = true,
              auto_reload_threshold_tokens = 5000000,
              auto_reload_pack_id = %s,
              token_balance = 5000000.00
          where id = %s
          """,
          ("cus_auto_reload", "pm_pytest_visa", "starter_100", tenant_id),
        )
      usage_meter.record(
        conn,
        UsageEvent(
          tenant_id=tenant_id,
          provider="aws",
          meter_kind="document_commit",
          quantity=Decimal("1"),
          unit="commit",
          source_type="document_commit",
          source_id=uuid7(),
        ),
      )
      assert not stripe_calls, "auto-reload must not call Stripe before the usage transaction commits"

    with db.connect(admin=True) as conn:
      with conn.cursor() as cur:
        cur.execute("select token_balance from tenants where id = %s", (tenant_id,))
        balance_after = Decimal(str(cur.fetchone()["token_balance"]))
        cur.execute(
          """
          select entry_type, amount_tokens, stripe_invoice_id
          from billing_ledger_entries
          where tenant_id = %s
          order by created_at
          """,
          (tenant_id,),
        )
        ledger_rows = cur.fetchall()

    assert balance_after == Decimal("5999999.86")
    assert stripe_calls
    entry_types = [row["entry_type"] for row in ledger_rows]
    assert "usage_debit" in entry_types
    assert "auto_reload" in entry_types
    auto_row = next(row for row in ledger_rows if row["entry_type"] == "auto_reload")
    assert Decimal(str(auto_row["amount_tokens"])) == Decimal("1000000")

    # Rolled-back usage transaction must NOT invoke Stripe auto-reload.
    stripe_calls.clear()
    with pytest.raises(RuntimeError, match="forced rollback"):
      with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
          cur.execute(
            """
            update tenants
            set auto_reload_enabled = true,
                auto_reload_threshold_tokens = 5000000,
                token_balance = 5000000.00
            where id = %s
            """,
            (tenant_id,),
          )
        usage_meter.record(
          conn,
          UsageEvent(
            tenant_id=tenant_id,
            provider="aws",
            meter_kind="document_commit",
            quantity=Decimal("1"),
            unit="commit",
            source_type="document_commit",
            source_id=uuid7(),
          ),
        )
        raise RuntimeError("forced rollback")
    assert not stripe_calls

    def stripe_always_fail(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
      raise RuntimeError("card declined")

    monkeypatch.setattr(billing, "stripe_request", stripe_always_fail)

    with db.connect(admin=True) as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          update tenants
          set auto_reload_enabled = true,
              auto_reload_threshold_tokens = 5000000,
              token_balance = 5000000.00
          where id = %s
          """,
          (tenant_id,),
        )
      before_usage = conn.cursor()
      before_usage.execute("select count(*)::int as n from usage_events where tenant_id = %s", (tenant_id,))
      usage_before = int(before_usage.fetchone()["n"])

      event_id = usage_meter.record(
        conn,
        UsageEvent(
          tenant_id=tenant_id,
          provider="aws",
          meter_kind="document_commit",
          quantity=Decimal("1"),
          unit="commit",
          source_type="document_commit",
          source_id=uuid7(),
        ),
      )
      assert event_id is not None

      with conn.cursor() as cur:
        cur.execute("select id from usage_events where id = %s", (event_id,))
        assert cur.fetchone() is not None
        cur.execute("select count(*)::int as n from usage_events where tenant_id = %s", (tenant_id,))
        assert int(cur.fetchone()["n"]) == usage_before + 1

    with db.connect(admin=True) as conn:
      with conn.cursor() as cur:
        cur.execute(
          """
          select id
          from contexts
          where tenant_id = %s and node_kind = 'document' and not is_archived
          order by path
          limit 1
          """,
          (tenant_id,),
        )
        doc = cur.fetchone()
        assert doc is not None
        document_id = doc["id"]

      commit.commit_document(
        conn,
        tenant_id=tenant_id,
        context_id=document_id,
        markdown="# auto-reload fault isolation\n\nbody text for metering.\n",
        actor_type="human",
        actor_id="billing-test",
        change_summary="auto-reload fault isolation",
      )

      with conn.cursor() as cur:
        cur.execute(
          """
          select count(*)::int as n
          from usage_events
          where tenant_id = %s and source_type = 'document_commit'
          """,
          (tenant_id,),
        )
        assert int(cur.fetchone()["n"]) >= 2
        cur.execute(
          """
          select id
          from context_versions
          where tenant_id = %s and context_id = %s
          order by created_at desc
          limit 1
          """,
          (tenant_id, document_id),
        )
        assert cur.fetchone() is not None
  finally:
    if run_id is not None:
      with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
          cur.execute("delete from usage_events where source_id = %s", (run_id,))
    _restore_dogfood_billing_state()