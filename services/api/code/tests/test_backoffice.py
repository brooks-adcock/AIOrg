from __future__ import annotations

import secrets
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from aiorg import db
from aiorg.metering import UsageEvent, invalidate_rate_cache, usage_meter
from aiorg.seed import TENANT_SLUG, seed_dogfood
from aiorg.uuid7 import uuid7
from app import create_app
from tests.test_mcp_and_api_auth import (
    _admin_headers,
    _bearer,
    _full_oauth_tokens,
    _user_headers,
)

AIORG_TOKENS_PER_USD = Decimal("10000")
DEFAULT_MARGIN_PCT = Decimal("30.00")
STAFF_EMAIL = "brooks@ceptionlabs.ai"
TEST_METER_KEY = "anthropic:claude-sonnet-4-6:input"
SEEDED_RATE_USD = Decimal("0.0000030000")

OVERVIEW_FIELDS = {
    "prepaid_cash_collected_usd",
    "unearned_token_liability_tokens",
    "unearned_token_liability_usd",
    "earned_revenue_usd",
    "total_tokens_burned",
    "metered_cogs_usd",
    "gross_profit_usd",
    "gross_margin_pct",
    "cogs_by_source",
    "cogs_by_provider",
    "daily_series",
    "tenants",
    "aws_billing",
    "net_margin_usd",
}

AWS_BILLING_FIELDS = {
    "source",
    "project_tag",
    "budget_name",
    "monthly_budget_usd",
    "mtd_spend_usd",
    "services",
}


def _client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


def _staff_headers(*, origin: str | None = None, bearer_dev: bool = False) -> dict[str, str]:
    if bearer_dev:
        headers = {"Authorization": f"Bearer bo_dev_{STAFF_EMAIL}"}
    else:
        headers = {"X-Backoffice-Staff": STAFF_EMAIL}
    if origin:
        headers["Origin"] = origin
    return headers


def _dogfood_tenant_id(conn) -> UUID:
    with conn.cursor() as cur:
        cur.execute("select id from tenants where slug = %s", (TENANT_SLUG,))
        row = cur.fetchone()
    assert row is not None
    return row["id"]


def _quantize_cost_usd(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def _quantize_aiorg_tokens(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _expected_cost_plus(
    quantity: Decimal,
    raw_unit_cost_usd: Decimal,
    margin_pct: Decimal,
) -> tuple[Decimal, Decimal, Decimal]:
    raw_cost_usd = _quantize_cost_usd(quantity * raw_unit_cost_usd)
    divisor = Decimal("1") - margin_pct / Decimal("100")
    cost_usd = _quantize_cost_usd(raw_cost_usd / divisor)
    aiorg_tokens = _quantize_aiorg_tokens(cost_usd * AIORG_TOKENS_PER_USD)
    return raw_cost_usd, cost_usd, aiorg_tokens


def _snapshot_provider_rates(conn) -> dict[str, Decimal]:
    with conn.cursor() as cur:
        cur.execute(
            "select meter_key, raw_unit_cost_usd from provider_base_costs order by meter_key"
        )
        return {row["meter_key"]: Decimal(str(row["raw_unit_cost_usd"])) for row in cur.fetchall()}


def _restore_provider_rates(conn, snapshot: dict[str, Decimal]) -> None:
    with conn.cursor() as cur:
        for meter_key, raw_unit_cost_usd in snapshot.items():
            cur.execute(
                """
                update provider_base_costs
                set raw_unit_cost_usd = %s
                where meter_key = %s
                """,
                (raw_unit_cost_usd, meter_key),
            )
    invalidate_rate_cache()


def _restore_dogfood_backoffice_state(provider_snapshot: dict[str, Decimal] | None = None) -> None:
    seed_dogfood(reset=True)
    with db.connect(admin=True) as conn:
        tenant_id = _dogfood_tenant_id(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                update tenants
                set token_balance = 5000000.00,
                    margin_pct = null,
                    status = 'active',
                    flagged_for_deletion_at = null,
                    purge_scheduled_at = null,
                    purged_at = null
                where id = %s
                """,
                (tenant_id,),
            )
            cur.execute(
                "update platform_billing_settings set default_margin_pct = 30.00"
            )
            cur.execute(
                """
                delete from billing_ledger_entries
                where tenant_id = %s and entry_type <> 'seed_grant'
                """,
                (tenant_id,),
            )
            cur.execute("delete from usage_events where tenant_id = %s", (tenant_id,))
        if provider_snapshot is not None:
            _restore_provider_rates(conn, provider_snapshot)
    invalidate_rate_cache()


def _create_throwaway_purge_tenant(conn) -> UUID:
    tenant_id = uuid7()
    context_id = uuid7()
    agent_id = uuid7()
    slug = f"pytest-purge-{secrets.token_hex(6)}"
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into tenants (id, slug, name, token_balance, status)
            values (%s, %s, %s, %s, 'active')
            """,
            (tenant_id, slug, "Pytest Purge Tenant", Decimal("1000")),
        )
        cur.execute(
            """
            insert into contexts (
              id, tenant_id, node_kind, path, title, index_for_retrieval, department
            ) values (%s, %s, 'document', %s, %s, false, 'operations')
            """,
            (context_id, tenant_id, f"pytest/{slug}", "Purge fixture doc"),
        )
        cur.execute(
            """
            insert into agents (
              id, tenant_id, slug, name, department, is_enabled
            ) values (%s, %s, %s, %s, 'operations', false)
            """,
            (agent_id, tenant_id, f"agent-{slug}", "Purge fixture agent"),
        )
    usage_meter.record(
        conn,
        UsageEvent(
            tenant_id=tenant_id,
            provider="anthropic",
            meter_kind="llm_input_tokens",
            quantity=Decimal("10"),
            unit="token",
            source_type="agent_run",
            source_id=uuid7(),
            metadata={"model": "claude-sonnet-4-6"},
        ),
    )
    return tenant_id


def _tenant_row_counts(conn, tenant_id: UUID) -> dict[str, int]:
    counts: dict[str, int] = {}
    tables = ("contexts", "agents", "usage_events", "billing_ledger_entries")
    with conn.cursor() as cur:
        for table in tables:
            cur.execute(
                f"select count(*)::int as n from {table} where tenant_id = %s",
                (tenant_id,),
            )
            counts[table] = int(cur.fetchone()["n"])
    return counts


def _audit_actions(client: TestClient, staff: dict[str, str]) -> list[str]:
    resp = client.get("/v1/backoffice/audit-log?limit=200", headers=staff)
    assert resp.status_code == 200, resp.text
    return [entry["action"] for entry in resp.json()["entries"]]


def test_backoffice_auth_rejects_customer_tokens_and_allows_staff() -> None:
    client = _client()
    seed_dogfood()
    staff = _staff_headers()
    provider_snapshot = None
    try:
        with db.connect(admin=True) as conn:
            provider_snapshot = _snapshot_provider_rates(conn)

        unauth = client.get("/v1/backoffice/me")
        assert unauth.status_code == 401

        reject_cases: list[tuple[dict[str, str], str]] = [
            (_admin_headers(), "dev admin session"),
            (_user_headers("dev-admin", "admin"), "dev admin group"),
            (_bearer("some_customer_jwt"), "opaque customer jwt"),
            ({"X-Backoffice-Staff": "random@evil.com"}, "non-allowlisted staff email"),
            ({**staff, "Origin": "http://localhost:3000"}, "disallowed customer origin"),
        ]

        admin = _admin_headers()
        pat_resp = client.post(
            "/v1/access/api-keys",
            headers=admin,
            json={"name": f"pytest-bo-block-{secrets.token_hex(4)}", "scope": "read_write"},
        )
        assert pat_resp.status_code == 201, pat_resp.text
        reject_cases.append((_bearer(pat_resp.json()["token"]), "aiorg_pat"))

        oauth = _full_oauth_tokens(client, admin, scope="read_write")
        reject_cases.append((_bearer(oauth["access_token"]), "aiorg_mcp oauth token"))

        for headers, label in reject_cases:
            resp = client.get("/v1/backoffice/me", headers=headers)
            assert resp.status_code == 403, f"{label}: {resp.status_code} {resp.text}"

        for hdr_builder in (
            lambda: _staff_headers(),
            lambda: _staff_headers(origin="http://localhost:3002"),
            lambda: _staff_headers(bearer_dev=True),
            lambda: _staff_headers(bearer_dev=True, origin="http://localhost:3002"),
        ):
            ok = client.get("/v1/backoffice/me", headers=hdr_builder())
            assert ok.status_code == 200, ok.text
            body = ok.json()
            assert body["email"] == STAFF_EMAIL
            assert "display_name" in body and body["display_name"]
            assert "role" in body and body["role"]
    finally:
        _restore_dogfood_backoffice_state(provider_snapshot)


def test_backoffice_mandatory_reason_validation_and_audit_log() -> None:
    client = _client()
    staff = _staff_headers()
    seed = seed_dogfood(reset=True)
    tenant_id = seed["tenant_id"]
    provider_snapshot = None
    try:
        with db.connect(admin=True) as conn:
            provider_snapshot = _snapshot_provider_rates(conn)

        blank_reason_mutations: list[tuple[str, str, dict[str, Any]]] = [
            ("PATCH", f"/v1/backoffice/rates/{TEST_METER_KEY}", {"raw_unit_cost_usd": 0.000003, "reason": ""}),
            ("PATCH", f"/v1/backoffice/rates/{TEST_METER_KEY}", {"raw_unit_cost_usd": 0.000003, "reason": "   "}),
            ("PATCH", "/v1/backoffice/margins/global", {"default_margin_pct": 30.0, "reason": ""}),
            ("PUT", f"/v1/backoffice/tenants/{tenant_id}/margin", {"margin_pct": 40.0, "reason": ""}),
            ("POST", f"/v1/backoffice/tenants/{tenant_id}/adjust-tokens", {"delta_tokens": 1.0, "reason": ""}),
            ("POST", f"/v1/backoffice/tenants/{tenant_id}/flag-deletion", {"reason": "", "purge_days": 30}),
            ("POST", f"/v1/backoffice/tenants/{tenant_id}/restore", {"reason": ""}),
        ]

        for method, path, json_body in blank_reason_mutations:
            resp = client.request(method, path, headers=staff, json=json_body)
            assert resp.status_code in (400, 422), f"{method} {path}: {resp.status_code} {resp.text}"

        missing_reason_mutations: list[tuple[str, str, dict[str, Any]]] = [
            ("PATCH", f"/v1/backoffice/rates/{TEST_METER_KEY}", {"raw_unit_cost_usd": 0.000003}),
            ("PATCH", "/v1/backoffice/margins/global", {"default_margin_pct": 30.0}),
            ("POST", f"/v1/backoffice/tenants/{tenant_id}/adjust-tokens", {"delta_tokens": 1.0}),
        ]
        for method, path, json_body in missing_reason_mutations:
            resp = client.request(method, path, headers=staff, json=json_body)
            assert resp.status_code == 422, f"{method} {path}: {resp.status_code} {resp.text}"

        ok_reason = "pytest-backoffice-audit-reason"
        margin_patch = client.patch(
            "/v1/backoffice/margins/global",
            headers=staff,
            json={"default_margin_pct": 31.0, "reason": ok_reason},
        )
        assert margin_patch.status_code == 200, margin_patch.text

        audit = client.get("/v1/backoffice/audit-log?limit=50", headers=staff)
        assert audit.status_code == 200, audit.text
        entries = audit.json()["entries"]
        assert entries, "expected audit log entries"
        latest = entries[0]
        for key in ("actor_id", "action", "reason", "before_state", "after_state"):
            assert key in latest, f"missing audit field {key}"
        assert latest["reason"] == ok_reason
        assert latest["actor_id"]

        client.patch(
            "/v1/backoffice/margins/global",
            headers=staff,
            json={"default_margin_pct": 30.0, "reason": "restore default margin after audit test"},
        )
    finally:
        _restore_dogfood_backoffice_state(provider_snapshot)


def test_backoffice_provider_base_costs_sync_and_edit_with_audit_log() -> None:
    client = _client()
    staff = _staff_headers()
    provider_snapshot = None
    try:
        seed_dogfood(reset=True)
        with db.connect(admin=True) as conn:
            provider_snapshot = _snapshot_provider_rates(conn)

        rates_resp = client.get("/v1/backoffice/rates", headers=staff)
        assert rates_resp.status_code == 200, rates_resp.text
        rates = rates_resp.json()["rates"]
        assert len(rates) == 14
        meter_keys = {row["meter_key"] for row in rates}
        assert TEST_METER_KEY in meter_keys

        sync_resp = client.post(
            "/v1/backoffice/rates/sync",
            headers=staff,
            json={"reason": "pytest rates catalog sync"},
        )
        assert sync_resp.status_code == 200, sync_resp.text

        edited_cost = float(SEEDED_RATE_USD * 2)
        patch_resp = client.patch(
            f"/v1/backoffice/rates/{TEST_METER_KEY}",
            headers=staff,
            json={"raw_unit_cost_usd": edited_cost, "reason": "pytest provider rate override"},
        )
        assert patch_resp.status_code == 200, patch_resp.text
        patched_body = patch_resp.json()
        assert float(patched_body["raw_unit_cost_usd"]) == pytest.approx(edited_cost)

        with db.connect(admin=True) as conn:
            tenant_id = _dogfood_tenant_id(conn)
            qty = Decimal("1000")
            event_id = usage_meter.record(
                conn,
                UsageEvent(
                    tenant_id=tenant_id,
                    provider="anthropic",
                    meter_kind="llm_input_tokens",
                    quantity=qty,
                    unit="token",
                    source_type="agent_run",
                    source_id=uuid7(),
                    metadata={"model": "claude-sonnet-4-6"},
                ),
            )
            with conn.cursor() as cur:
                cur.execute(
                    "select raw_cost_usd from usage_events where id = %s",
                    (event_id,),
                )
                row = cur.fetchone()
        expected_raw = _quantize_cost_usd(qty * Decimal(str(edited_cost)))
        assert Decimal(str(row["raw_cost_usd"])) == expected_raw

        actions = _audit_actions(client, staff)
        assert any("rate" in action or "provider" in action or "sync" in action for action in actions)
    finally:
        _restore_dogfood_backoffice_state(provider_snapshot)


def test_backoffice_global_and_tenant_margin_overrides_affect_token_burn() -> None:
    client = _client()
    staff = _staff_headers()
    provider_snapshot = None
    try:
        seed = seed_dogfood(reset=True)
        tenant_id = UUID(seed["tenant_id"])
        with db.connect(admin=True) as conn:
            provider_snapshot = _snapshot_provider_rates(conn)

        invalidate_rate_cache()
        llm_qty = Decimal("2500")
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select raw_unit_cost_usd from provider_base_costs where meter_key = %s",
                    (TEST_METER_KEY,),
                )
                llm_rate = Decimal(str(cur.fetchone()["raw_unit_cost_usd"]))

        def _record_and_fetch() -> dict[str, Any]:
            with db.connect(admin=True) as conn:
                event_id = usage_meter.record(
                    conn,
                    UsageEvent(
                        tenant_id=tenant_id,
                        provider="anthropic",
                        meter_kind="llm_input_tokens",
                        quantity=llm_qty,
                        unit="token",
                        source_type="agent_run",
                        source_id=uuid7(),
                        metadata={"model": "claude-sonnet-4-6"},
                    ),
                )
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select raw_cost_usd, cost_usd, aiorg_tokens, margin_pct
                        from usage_events where id = %s
                        """,
                        (event_id,),
                    )
                    return dict(cur.fetchone())

        global_margin = Decimal("45.00")
        global_resp = client.patch(
            "/v1/backoffice/margins/global",
            headers=staff,
            json={"default_margin_pct": float(global_margin), "reason": "pytest global margin"},
        )
        assert global_resp.status_code == 200, global_resp.text

        global_row = _record_and_fetch()
        exp_raw, exp_cost, exp_tokens = _expected_cost_plus(llm_qty, llm_rate, global_margin)
        assert Decimal(str(global_row["raw_cost_usd"])) == exp_raw
        assert Decimal(str(global_row["cost_usd"])) == exp_cost
        assert Decimal(str(global_row["aiorg_tokens"])) == exp_tokens
        assert Decimal(str(global_row["margin_pct"])) == global_margin

        tenant_margin = Decimal("55.00")
        tenant_resp = client.put(
            f"/v1/backoffice/tenants/{tenant_id}/margin",
            headers=staff,
            json={"margin_pct": float(tenant_margin), "reason": "pytest tenant margin"},
        )
        assert tenant_resp.status_code == 200, tenant_resp.text

        tenant_row = _record_and_fetch()
        t_raw, t_cost, t_tokens = _expected_cost_plus(llm_qty, llm_rate, tenant_margin)
        assert Decimal(str(tenant_row["raw_cost_usd"])) == t_raw == exp_raw
        assert Decimal(str(tenant_row["cost_usd"])) == t_cost
        assert Decimal(str(tenant_row["aiorg_tokens"])) == t_tokens
        assert t_tokens > exp_tokens
        assert Decimal(str(tenant_row["margin_pct"])) == tenant_margin

        clear_resp = client.put(
            f"/v1/backoffice/tenants/{tenant_id}/margin",
            headers=staff,
            json={"margin_pct": None, "reason": "clear tenant margin override"},
        )
        assert clear_resp.status_code == 200, clear_resp.text

        margins = client.get("/v1/backoffice/margins", headers=staff)
        assert margins.status_code == 200, margins.text
        body = margins.json()
        assert "default_margin_pct" in body
        assert float(body["default_margin_pct"]) == pytest.approx(float(global_margin))
        tenant_overrides = body.get("tenant_overrides") or body.get("overrides") or []
        dogfood_override = next(
            (row for row in tenant_overrides if str(row.get("tenant_id")) == str(tenant_id)),
            None,
        )
        if dogfood_override is not None:
            assert dogfood_override.get("margin_pct") in (None, "null")

        inherited_row = _record_and_fetch()
        i_raw, i_cost, i_tokens = _expected_cost_plus(llm_qty, llm_rate, global_margin)
        assert Decimal(str(inherited_row["raw_cost_usd"])) == i_raw
        assert Decimal(str(inherited_row["aiorg_tokens"])) == i_tokens
    finally:
        _restore_dogfood_backoffice_state(provider_snapshot)


def test_backoffice_pnl_overview_and_aws_billing_insight() -> None:
    client = _client()
    staff = _staff_headers()
    provider_snapshot = None
    try:
        seed = seed_dogfood(reset=True)
        tenant_id = UUID(seed["tenant_id"])
        with db.connect(admin=True) as conn:
            provider_snapshot = _snapshot_provider_rates(conn)
            usage_meter.record(
                conn,
                UsageEvent(
                    tenant_id=tenant_id,
                    provider="tavus",
                    meter_kind="video_seconds",
                    quantity=Decimal("60"),
                    unit="second",
                    source_type="agent_session",
                    source_id=uuid7(),
                    metadata={"variant_key": "A"},
                ),
            )

        overview = client.get("/v1/backoffice/overview?days=30", headers=staff)
        assert overview.status_code == 200, overview.text
        overview_body = overview.json()
        assert OVERVIEW_FIELDS <= set(overview_body.keys())
        assert isinstance(overview_body["cogs_by_source"], list)
        assert isinstance(overview_body["cogs_by_provider"], list)
        assert isinstance(overview_body["daily_series"], list)
        assert isinstance(overview_body["tenants"], list)
        assert isinstance(overview_body["aws_billing"], dict)
        assert overview_body["total_tokens_burned"] >= 0

        aws = client.get("/v1/backoffice/aws-billing?days=30", headers=staff)
        assert aws.status_code == 200, aws.text
        aws_body = aws.json()
        assert AWS_BILLING_FIELDS <= set(aws_body.keys())
        assert aws_body["project_tag"] == "Project=aiorg"
        assert aws_body["budget_name"] == "aiorg-prod-monthly"
        assert float(aws_body["monthly_budget_usd"]) == pytest.approx(50.0)
        assert isinstance(aws_body["services"], list)
    finally:
        _restore_dogfood_backoffice_state(provider_snapshot)


def test_backoffice_tenant_flag_restore_purge_and_token_adjustments() -> None:
    client = _client()
    staff = _staff_headers()
    admin = _admin_headers()
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    provider_snapshot = None
    temp_tenant_id: UUID | None = None
    run_ids: list[UUID] = []
    restored_run_id: UUID | None = None
    try:
        with db.connect(admin=True) as conn:
            provider_snapshot = _snapshot_provider_rates(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, active_version_id
                    from agents
                    where tenant_id = %s and slug = 'product-researcher'
                    """,
                    (tenant_id,),
                )
                agent_row = cur.fetchone()
                assert agent_row is not None
                agent_id = agent_row["id"]
                version_id = agent_row["active_version_id"]

                for status in ("pending", "running"):
                    run_id = uuid7()
                    run_ids.append(run_id)
                    cur.execute(
                        """
                        insert into agent_runs (
                          id, tenant_id, agent_id, agent_version_id, status,
                          trigger_reason, has_direct_change, attempt_count
                        ) values (
                          %s, %s, %s, %s, %s, 'manual', true, 0
                        )
                        """,
                        (run_id, tenant_id, agent_id, version_id, status),
                    )

        detail_before = client.get(f"/v1/backoffice/tenants/{tenant_id}", headers=staff)
        assert detail_before.status_code == 200, detail_before.text
        balance_before = Decimal(str(detail_before.json()["token_balance"]))

        adjust_up = client.post(
            f"/v1/backoffice/tenants/{tenant_id}/adjust-tokens",
            headers=staff,
            json={
                "delta_tokens": 2500.0,
                "reason": "pytest manual grant",
                "description": "compensation credits",
            },
        )
        assert adjust_up.status_code == 200, adjust_up.text
        adjust_up_body = adjust_up.json()
        assert Decimal(str(adjust_up_body["balance_after_tokens"])) == balance_before + Decimal("2500")

        adjust_down = client.post(
            f"/v1/backoffice/tenants/{tenant_id}/adjust-tokens",
            headers=staff,
            json={"delta_tokens": -500.0, "reason": "pytest manual debit"},
        )
        assert adjust_down.status_code == 200, adjust_down.text
        assert Decimal(str(adjust_down.json()["balance_after_tokens"])) == balance_before + Decimal("2000")

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select count(*)::int as n
                    from billing_ledger_entries
                    where tenant_id = %s and entry_type = 'manual_adjustment'
                    """,
                    (tenant_id,),
                )
                manual_count = int(cur.fetchone()["n"])
        assert manual_count >= 2

        flag_resp = client.post(
            f"/v1/backoffice/tenants/{tenant_id}/flag-deletion",
            headers=staff,
            json={"reason": "pytest flag dogfood", "purge_days": 30},
        )
        assert flag_resp.status_code == 200, flag_resp.text
        flag_body = flag_resp.json()
        assert flag_body.get("status") == "flagged_for_deletion" or flag_body.get("tenant", {}).get("status") == "flagged_for_deletion"

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                for run_id in run_ids:
                    cur.execute("select status from agent_runs where id = %s", (run_id,))
                    assert cur.fetchone()["status"] == "cancelled"

        blocked_run = client.post(f"/v1/agents/{agent_id}/run", headers=admin)
        assert blocked_run.status_code == 402, blocked_run.text

        restore_resp = client.post(
            f"/v1/backoffice/tenants/{tenant_id}/restore",
            headers=staff,
            json={"reason": "pytest restore dogfood"},
        )
        assert restore_resp.status_code == 200, restore_resp.text

        restored_run = client.post(f"/v1/agents/{agent_id}/run", headers=admin)
        assert restored_run.status_code != 402, restored_run.text
        if restored_run.status_code in (200, 201, 202):
            run_body = restored_run.json()
            restored_run_id = UUID(run_body.get("run_id") or run_body["id"])

        tenants_list = client.get("/v1/backoffice/tenants", headers=staff)
        assert tenants_list.status_code == 200, tenants_list.text
        dogfood_row = next(
            (row for row in tenants_list.json()["tenants"] if str(row.get("tenant_id", row.get("id"))) == str(tenant_id)),
            None,
        )
        assert dogfood_row is not None
        assert "total_earned_revenue_usd" in dogfood_row
        assert "total_metered_cogs_usd" in dogfood_row
        assert float(dogfood_row["total_earned_revenue_usd"]) >= 0
        assert float(dogfood_row["total_metered_cogs_usd"]) >= 0

        with db.connect(admin=True) as conn:
            temp_tenant_id = _create_throwaway_purge_tenant(conn)
            before_counts = _tenant_row_counts(conn, temp_tenant_id)
            assert before_counts["contexts"] >= 1
            assert before_counts["usage_events"] >= 1

        purge1 = client.post(
            f"/v1/backoffice/tenants/{temp_tenant_id}/purge",
            headers=staff,
            json={"reason": "pytest purge throwaway tenant"},
        )
        assert purge1.status_code == 200, purge1.text

        with db.connect(admin=True) as conn:
            after_counts = _tenant_row_counts(conn, temp_tenant_id)
            assert after_counts["contexts"] == 0
            assert after_counts["agents"] == 0
            assert after_counts["usage_events"] == 0
            with conn.cursor() as cur:
                cur.execute("select status from tenants where id = %s", (temp_tenant_id,))
                assert cur.fetchone()["status"] == "purged"

        purge2 = client.post(
            f"/v1/backoffice/tenants/{temp_tenant_id}/purge",
            headers=staff,
            json={"reason": "pytest idempotent second purge"},
        )
        assert purge2.status_code == 200, purge2.text

        audit = client.get("/v1/backoffice/audit-log?limit=100", headers=staff)
        assert audit.status_code == 200, audit.text
        audit_entries = audit.json()["entries"]
        assert any(e.get("target_tenant_id") == str(tenant_id) for e in audit_entries)
        if temp_tenant_id is not None:
            assert any(e.get("target_tenant_id") == str(temp_tenant_id) for e in audit_entries)
    finally:
        cleanup_runs = list(run_ids)
        if restored_run_id is not None:
            cleanup_runs.append(restored_run_id)
        for run_id in cleanup_runs:
            with db.connect(admin=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("delete from usage_events where source_id = %s", (run_id,))
                    cur.execute(
                        "update context_versions set run_id = null where run_id = %s",
                        (run_id,),
                    )
                    cur.execute("delete from agent_runs where id = %s", (run_id,))
        if temp_tenant_id is not None:
            with db.connect(admin=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("delete from tenants where id = %s", (temp_tenant_id,))
        _restore_dogfood_backoffice_state(provider_snapshot)


def test_backoffice_ea_tenant_creation_signup_settings_and_purge_auth0_org(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiorg import auth0_mgmt

    from tests.test_auth0_db_rpcs_and_rls import (
        _restore_platform_signup_settings,
        _snapshot_platform_signup_settings,
    )
    from tests.test_onboarding_and_rbac_directory import (
        _assert_clean_starter_org_graph,
        _assert_seed_grant_economics,
        _create_ea_tenant,
        _delete_test_tenant,
        _onb_slug,
        _staff_bo,
    )

    client = _client()
    staff = _staff_bo()
    provider_snapshot: dict[str, Decimal] | None = None
    original_signup_snapshot: dict[str, Any] | None = None
    created_tenant_ids: list[UUID] = []
    deleted_auth0_orgs: list[str] = []

    def _spy_delete_organization(auth0_org_id: str, **kwargs: Any) -> None:
        deleted_auth0_orgs.append(auth0_org_id)

    monkeypatch.setattr(auth0_mgmt, "delete_organization", _spy_delete_organization)

    try:
        with db.connect(admin=True) as conn:
            provider_snapshot = _snapshot_provider_rates(conn)
            original_signup_snapshot = _snapshot_platform_signup_settings(conn)
            signup_snapshot = original_signup_snapshot

        empty_reason_patch = client.patch(
            "/v1/backoffice/signup-settings",
            headers=staff,
            json={"allow_self_signup": True, "reason": ""},
        )
        assert empty_reason_patch.status_code == 422, empty_reason_patch.text

        settings = client.get("/v1/backoffice/signup-settings", headers=staff)
        assert settings.status_code == 200, settings.text
        settings_body = settings.json()
        for field in (
            "default_starter_tokens",
            "allow_self_signup",
            "available_blueprints",
            "updated_by",
            "updated_at",
        ):
            assert field in settings_body
        assert isinstance(settings_body["available_blueprints"], list)
        assert any(
            bp.get("slug") == "b2b_saas_default" for bp in settings_body["available_blueprints"]
        )

        patch_tokens = Decimal("1234567.89")
        patched = client.patch(
            "/v1/backoffice/signup-settings",
            headers=staff,
            json={
                "default_starter_tokens": float(patch_tokens),
                "allow_self_signup": signup_snapshot["allow_self_signup"],
                "reason": "pytest signup-settings update",
            },
        )
        assert patched.status_code == 200, patched.text
        assert Decimal(str(patched.json()["default_starter_tokens"])) == patch_tokens
        assert "signup_settings.update" in _audit_actions(client, staff)

        empty_reason_create = client.post(
            "/v1/backoffice/tenants",
            headers=staff,
            json={"name": "No Reason", "slug": _onb_slug(), "reason": "   "},
        )
        assert empty_reason_create.status_code == 422, empty_reason_create.text

        slug = _onb_slug()
        admin_email = f"admin-{slug}@example.test"
        tenant_id, _, create_body = _create_ea_tenant(
            client,
            staff,
            slug=slug,
            initial_tokens=float(patch_tokens),
            admin_email=admin_email,
            blueprint_slug="b2b_saas_default",
        )
        created_tenant_ids.append(tenant_id)
        assert create_body.get("slug") == slug
        assert create_body.get("auth0_org_id")

        with db.connect(admin=True) as conn:
            _assert_clean_starter_org_graph(conn, tenant_id, slug)
            _assert_seed_grant_economics(
                conn, tenant_id, expected_tokens=patch_tokens
            )
            with conn.cursor() as cur:
                cur.execute(
                    "select auth0_org_id from tenants where id = %s",
                    (tenant_id,),
                )
                auth0_org_id = cur.fetchone()["auth0_org_id"]
                assert auth0_org_id
                cur.execute(
                    """
                    select email, status, group_ids
                    from tenant_invitations
                    where tenant_id = %s
                    """,
                    (tenant_id,),
                )
                invite_row = cur.fetchone()
                cur.execute(
                    """
                    select id from rbac_groups
                    where tenant_id = %s and slug = 'admins'
                    """,
                    (tenant_id,),
                )
                admins_group_id = cur.fetchone()["id"]
        assert invite_row is not None
        assert (invite_row.get("email") or "").lower() == admin_email.lower()
        assert invite_row.get("status") == "pending"
        group_ids = invite_row.get("group_ids") or []
        assert str(admins_group_id) in {str(gid) for gid in group_ids}
        assert "tenant.create" in _audit_actions(client, staff)

        slug_default = _onb_slug()
        tenant_default_id, _, _ = _create_ea_tenant(
            client,
            staff,
            slug=slug_default,
        )
        created_tenant_ids.append(tenant_default_id)
        with db.connect(admin=True) as conn:
            _assert_seed_grant_economics(
                conn, tenant_default_id, expected_tokens=patch_tokens
            )

        deleted_auth0_orgs.clear()
        purge = client.post(
            f"/v1/backoffice/tenants/{tenant_id}/purge",
            headers=staff,
            json={"reason": f"pytest purge {slug}"},
        )
        assert purge.status_code == 200, purge.text
        assert deleted_auth0_orgs == [auth0_org_id]

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                for table in (
                    "tenant_users",
                    "tenant_invitations",
                    "tenant_sso_connections",
                ):
                    cur.execute(
                        f"select count(*)::int as n from {table} where tenant_id = %s",
                        (tenant_id,),
                    )
                    assert cur.fetchone()["n"] == 0
                cur.execute(
                    "select auth0_org_id, status from tenants where id = %s",
                    (tenant_id,),
                )
                purged = cur.fetchone()
        assert purged is not None
        assert purged["auth0_org_id"] is None
        assert purged["status"] == "purged"
        created_tenant_ids.remove(tenant_id)
    finally:
        for tid in created_tenant_ids:
            _delete_test_tenant(tid)
        if provider_snapshot is not None or original_signup_snapshot is not None:
            with db.connect(admin=True) as conn:
                if provider_snapshot is not None:
                    _restore_provider_rates(conn, provider_snapshot)
                if original_signup_snapshot is not None:
                    _restore_platform_signup_settings(conn, original_signup_snapshot)
        _restore_dogfood_backoffice_state(provider_snapshot)