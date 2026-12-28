from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from fastapi.testclient import TestClient

from aiorg import commit, db
from aiorg.executor import execute_agent_run
from aiorg.llm import LocalDeterministicProvider
from aiorg.metering import UsageEvent, usage_meter
from aiorg.seed import TENANT_SLUG, seed_dogfood
from aiorg.uuid7 import uuid7
from app import create_app
from specialist_agents.tavus_sdr import _extract_duration_sec
from tests.test_mcp_and_api_auth import _admin_headers

AIORG_TOKENS_PER_USD = Decimal("10000")
DOGFOOD_TOKEN_BALANCE = Decimal("5000000.00")
DEFAULT_MARGIN_PCT = Decimal("30.00")


def _headers(user_id: str = "dev-admin", tenant_slug: str = TENANT_SLUG) -> dict[str, str]:
    return {"X-Tenant-Slug": tenant_slug, "X-Dev-User-Id": user_id}


def _client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


def _restore_dogfood_billing_state() -> None:
    seed_dogfood(reset=True)
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update tenants
                set token_balance = 5000000.00,
                    monthly_token_budget = null,
                    margin_pct = null,
                    status = 'active'
                where slug = %s
                """,
                (TENANT_SLUG,),
            )
            cur.execute(
                "update platform_billing_settings set default_margin_pct = 30.00"
            )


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


def _dogfood_tenant_id(conn) -> UUID:
    with conn.cursor() as cur:
        cur.execute("select id from tenants where slug = %s", (TENANT_SLUG,))
        row = cur.fetchone()
    assert row is not None
    return row["id"]


def _tenant_billing_row(conn, tenant_id: UUID) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            """
            select token_balance, monthly_token_budget, margin_pct, status
            from tenants
            where id = %s
            """,
            (tenant_id,),
        )
        return dict(cur.fetchone())


def test_record_inserts_usage_event() -> None:
    with db.connect(admin=True) as conn:
        tenant_id = _dogfood_tenant_id(conn)
        event_id = usage_meter.record(
            conn,
            UsageEvent(
                tenant_id=tenant_id,
                provider="tavus",
                meter_kind="video_seconds",
                quantity=42,
                unit="second",
                source_type="agent_session",
                source_id=uuid7(),
                metadata={"variant_key": "A"},
            ),
        )
        with conn.cursor() as cur:
            cur.execute("select quantity, metadata from usage_events where id = %s", (event_id,))
            row = cur.fetchone()
    assert float(row["quantity"]) == 42
    assert row["metadata"]["variant_key"] == "A"


def test_duration_fallback_capped_by_max() -> None:
    created = datetime.now(timezone.utc) - timedelta(hours=3)
    duration = _extract_duration_sec(
        {},
        {"created_at": created},
        transcript_rows=[],
        max_duration_sec=300,
    )
    assert duration == 300


def test_duration_from_transcript_turns() -> None:
    duration = _extract_duration_sec(
        {},
        {},
        transcript_rows=[
            {"seconds_from_start": 10, "duration": 5},
            {"seconds_from_start": 40, "duration": 12},
        ],
        max_duration_sec=300,
    )
    assert duration == 52


def test_seed_dogfood_grants_initial_aiorg_tokens() -> None:
    try:
        seed_dogfood(reset=True)
        with db.connect(admin=True) as conn:
            tenant_id = _dogfood_tenant_id(conn)
            billing = _tenant_billing_row(conn, tenant_id)
            assert Decimal(str(billing["token_balance"])) == DOGFOOD_TOKEN_BALANCE
            assert billing["monthly_token_budget"] is None
            assert billing["margin_pct"] is None
            assert billing["status"] == "active"

            with conn.cursor() as cur:
                cur.execute(
                    """
                    select entry_type, amount_tokens
                    from billing_ledger_entries
                    where tenant_id = %s
                    order by created_at
                    """,
                    (tenant_id,),
                )
                ledger_rows = cur.fetchall()
        assert len(ledger_rows) == 1
        assert ledger_rows[0]["entry_type"] == "seed_grant"
        assert Decimal(str(ledger_rows[0]["amount_tokens"])) == DOGFOOD_TOKEN_BALANCE
    finally:
        _restore_dogfood_billing_state()


def test_holistic_usage_meter_converts_llm_tavus_documents_and_compute_to_aiorg_tokens() -> None:
    seed_dogfood(reset=True)
    try:
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "update platform_billing_settings set default_margin_pct = 30.00"
                )
            tenant_id = _dogfood_tenant_id(conn)
            start_balance = Decimal(str(_tenant_billing_row(conn, tenant_id)["token_balance"]))

            scenarios: list[tuple[UsageEvent, Decimal, Decimal]] = [
                (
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
                    Decimal("0.0055000000"),
                    DEFAULT_MARGIN_PCT,
                ),
                (
                    UsageEvent(
                        tenant_id=tenant_id,
                        provider="anthropic",
                        meter_kind="llm_input_tokens",
                        quantity=Decimal("1000"),
                        unit="token",
                        source_type="agent_run",
                        source_id=uuid7(),
                        metadata={"model": "claude-sonnet-4-6"},
                    ),
                    Decimal("0.0000030000"),
                    DEFAULT_MARGIN_PCT,
                ),
                (
                    UsageEvent(
                        tenant_id=tenant_id,
                        provider="aws",
                        meter_kind="document_commit",
                        quantity=Decimal("1"),
                        unit="commit",
                        source_type="document_commit",
                        source_id=uuid7(),
                    ),
                    Decimal("0.0000100000"),
                    DEFAULT_MARGIN_PCT,
                ),
                (
                    UsageEvent(
                        tenant_id=tenant_id,
                        provider="aws",
                        meter_kind="document_kilobytes",
                        quantity=Decimal("4"),
                        unit="kilobyte",
                        source_type="document_commit",
                        source_id=uuid7(),
                    ),
                    Decimal("0.0000002500"),
                    DEFAULT_MARGIN_PCT,
                ),
                (
                    UsageEvent(
                        tenant_id=tenant_id,
                        provider="aws",
                        meter_kind="lambda_gb_seconds",
                        quantity=Decimal("10"),
                        unit="gb_second",
                        source_type="compute",
                        source_id=uuid7(),
                    ),
                    Decimal("0.0000166667"),
                    DEFAULT_MARGIN_PCT,
                ),
            ]

            total_tokens = Decimal("0")
            for event, raw_rate, margin in scenarios:
                expected_raw, expected_cost, expected_tokens = _expected_cost_plus(
                    Decimal(str(event.quantity)), raw_rate, margin
                )
                total_tokens += expected_tokens
                event_id = usage_meter.record(conn, event)
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select raw_cost_usd, cost_usd, aiorg_tokens, margin_pct
                        from usage_events
                        where id = %s
                        """,
                        (event_id,),
                    )
                    row = cur.fetchone()
                    cur.execute(
                        """
                        select amount_tokens, entry_type, usage_event_id
                        from billing_ledger_entries
                        where usage_event_id = %s
                        """,
                        (event_id,),
                    )
                    ledger = cur.fetchone()
                assert Decimal(str(row["raw_cost_usd"])) == expected_raw
                assert Decimal(str(row["cost_usd"])) == expected_cost
                assert Decimal(str(row["aiorg_tokens"])) == expected_tokens
                assert Decimal(str(row["margin_pct"])) == margin
                assert ledger is not None
                assert ledger["entry_type"] == "usage_debit"
                assert Decimal(str(ledger["amount_tokens"])) == -expected_tokens

            balance_after_default = Decimal(
                str(_tenant_billing_row(conn, tenant_id)["token_balance"])
            )
            assert balance_after_default == _quantize_aiorg_tokens(start_balance - total_tokens)

            override_margin = Decimal("50.00")
            with conn.cursor() as cur:
                cur.execute(
                    "update tenants set margin_pct = %s where id = %s",
                    (override_margin, tenant_id),
                )
            llm_qty = Decimal("2000")
            llm_rate = Decimal("0.0000030000")
            default_raw, default_cost, default_tokens = _expected_cost_plus(
                llm_qty, llm_rate, DEFAULT_MARGIN_PCT
            )
            override_raw, override_cost, override_tokens = _expected_cost_plus(
                llm_qty, llm_rate, override_margin
            )
            assert default_raw == override_raw
            assert override_cost > default_cost
            assert override_tokens > default_tokens

            override_event_id = usage_meter.record(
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
                    from usage_events
                    where id = %s
                    """,
                    (override_event_id,),
                )
                override_row = cur.fetchone()
            assert Decimal(str(override_row["raw_cost_usd"])) == override_raw
            assert Decimal(str(override_row["cost_usd"])) == override_cost
            assert Decimal(str(override_row["aiorg_tokens"])) == override_tokens
            assert Decimal(str(override_row["margin_pct"])) == override_margin

            platform_margin = Decimal("45.00")
            with conn.cursor() as cur:
                cur.execute(
                    "update tenants set margin_pct = null where id = %s",
                    (tenant_id,),
                )
                cur.execute(
                    "update platform_billing_settings set default_margin_pct = %s",
                    (platform_margin,),
                )
            platform_raw, platform_cost, platform_tokens = _expected_cost_plus(
                llm_qty, llm_rate, platform_margin
            )
            platform_event_id = usage_meter.record(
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
                    from usage_events
                    where id = %s
                    """,
                    (platform_event_id,),
                )
                platform_row = cur.fetchone()
            assert Decimal(str(platform_row["raw_cost_usd"])) == platform_raw
            assert Decimal(str(platform_row["cost_usd"])) == platform_cost
            assert Decimal(str(platform_row["aiorg_tokens"])) == platform_tokens
            assert Decimal(str(platform_row["margin_pct"])) == platform_margin
    finally:
        _restore_dogfood_billing_state()


def test_document_commit_and_agent_execution_record_holistic_token_burn() -> None:
    seed_dogfood(reset=True)
    provider = LocalDeterministicProvider()
    run_id: UUID | None = None
    try:
        with db.connect(admin=True) as conn:
            tenant_id = _dogfood_tenant_id(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id
                    from contexts
                    where tenant_id = %s
                      and node_kind = 'document'
                      and not is_archived
                    order by path
                    limit 1
                    """,
                    (tenant_id,),
                )
                doc = cur.fetchone()
                assert doc is not None
                document_id = doc["id"]

            source_id = uuid7()
            commit.commit_document(
                conn,
                tenant_id=tenant_id,
                context_id=document_id,
                markdown="# metering holistic burn\n\nextra body text for kilobytes.\n",
                actor_type="human",
                actor_id="usage-meter-test",
                change_summary="usage meter holistic burn",
            )
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select meter_kind, source_type
                    from usage_events
                    where tenant_id = %s and source_type = 'document_commit'
                    order by created_at desc
                    limit 10
                    """,
                    (tenant_id,),
                )
                doc_events = cur.fetchall()
            doc_kinds = {row["meter_kind"] for row in doc_events}
            assert "document_commit" in doc_kinds
            assert "document_kilobytes" in doc_kinds

            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, active_version_id
                    from agents
                    where tenant_id = %s and slug = 'product-ear'
                    """,
                    (tenant_id,),
                )
                agent = cur.fetchone()
                assert agent is not None
                run_id = uuid7()
                cur.execute(
                    """
                    insert into agent_runs (
                      id, tenant_id, agent_id, agent_version_id, status,
                      trigger_reason, has_direct_change, attempt_count
                    ) values (
                      %s, %s, %s, %s, 'running', 'manual', true, 1
                    )
                    returning *
                    """,
                    (run_id, tenant_id, agent["id"], agent["active_version_id"]),
                )
                run = dict(cur.fetchone())

        result = execute_agent_run(run, provider=provider)
        assert result["status"] in {"succeeded", "skipped_noop", "failed"}
        if result["status"] == "skipped_noop":
            return

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select meter_kind, source_type
                    from usage_events
                    where tenant_id = %s and source_id = %s
                    """,
                    (tenant_id, run_id),
                )
                run_events = cur.fetchall()
        run_kinds = {(row["meter_kind"], row["source_type"]) for row in run_events}
        assert ("llm_input_tokens", "agent_run") in run_kinds
        assert ("llm_output_tokens", "agent_run") in run_kinds
        assert ("lambda_gb_seconds", "compute") in run_kinds
    finally:
        if run_id is not None:
            with db.connect(admin=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("delete from usage_events where source_id = %s", (run_id,))
                    cur.execute(
                        "update context_versions set run_id = null where run_id = %s",
                        (run_id,),
                    )
                    cur.execute("delete from agent_runs where id = %s", (run_id,))
        _restore_dogfood_billing_state()


def test_allowance_gate_blocks_runs_chat_and_embed_when_depleted_or_flagged() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    headers = _admin_headers()
    chat_headers = _headers()
    depleted_run_id: UUID | None = None
    try:
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id
                    from agents
                    where tenant_id = %s and slug = 'product-researcher'
                    """,
                    (tenant_id,),
                )
                agent_row = cur.fetchone()
                assert agent_row is not None
                agent_id = agent_row["id"]

        thread_resp = client.post(
            "/v1/chat/threads",
            headers=chat_headers,
            json={"title": "Allowance gate"},
        )
        assert thread_resp.status_code == 201, thread_resp.text
        thread_id = thread_resp.json()["id"]

        unknown_thread_id = uuid7()
        assert (
            client.post(
                f"/v1/chat/threads/{unknown_thread_id}/messages",
                headers=chat_headers,
                json={"message": "hi", "stream": False, "deterministic": True},
            ).status_code
            == 404
        )

        enable_sdr = client.patch(
            f"/v1/agents/{seed['agent_id']}",
            headers=headers,
            json={"is_enabled": True},
        )
        assert enable_sdr.status_code == 200, enable_sdr.text

        def _set_dogfood_gate(*, token_balance: Decimal | None, status: str) -> None:
            with db.connect(admin=True) as conn:
                with conn.cursor() as cur:
                    if token_balance is not None:
                        cur.execute(
                            """
                            update tenants
                            set token_balance = %s, status = %s
                            where id = %s
                            """,
                            (token_balance, status, tenant_id),
                        )
                    else:
                        cur.execute(
                            "update tenants set status = %s where id = %s",
                            (status, tenant_id),
                        )

        def _chat_message_count() -> int:
            with db.connect(admin=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select count(*)::int as n
                        from chat_messages
                        where thread_id = %s
                        """,
                        (thread_id,),
                    )
                    return int(cur.fetchone()["n"])

        _set_dogfood_gate(token_balance=Decimal("0"), status="active")
        with db.connect(admin=True) as conn:
            assert usage_meter.check_allowance(conn, tenant_id=tenant_id) is False

        before_messages = _chat_message_count()
        run_resp = client.post(f"/v1/agents/{agent_id}/run", headers=headers)
        assert run_resp.status_code == 402, run_resp.text

        json_msg = client.post(
            f"/v1/chat/threads/{thread_id}/messages",
            headers=chat_headers,
            json={"message": "blocked json", "stream": False, "deterministic": True},
        )
        assert json_msg.status_code == 402, json_msg.text
        assert _chat_message_count() == before_messages

        with client.stream(
            "POST",
            f"/v1/chat/threads/{thread_id}/messages",
            headers=chat_headers,
            json={"message": "blocked sse", "stream": True, "deterministic": True},
        ) as sse_resp:
            assert sse_resp.status_code == 402
        assert _chat_message_count() == before_messages

        embed_resp = client.post(
            "/v1/embed/sessions",
            json={"embed_key": seed["embed_public_key"], "variant": "A"},
            headers={"Origin": "http://localhost:3001"},
        )
        assert embed_resp.status_code == 402, embed_resp.text

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, active_version_id
                    from agents
                    where tenant_id = %s and slug = 'product-ear'
                    """,
                    (tenant_id,),
                )
                worker_agent = cur.fetchone()
                assert worker_agent is not None
                depleted_run_id = uuid7()
                cur.execute(
                    """
                    insert into agent_runs (
                      id, tenant_id, agent_id, agent_version_id, status,
                      trigger_reason, has_direct_change, attempt_count
                    ) values (
                      %s, %s, %s, %s, 'running', 'manual', true, 1
                    )
                    returning *
                    """,
                    (
                        depleted_run_id,
                        tenant_id,
                        worker_agent["id"],
                        worker_agent["active_version_id"],
                    ),
                )
                depleted_run = dict(cur.fetchone())

        worker_result = execute_agent_run(
            depleted_run,
            provider=LocalDeterministicProvider(),
        )
        assert worker_result["status"] == "failed"
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select status from agent_runs where id = %s",
                    (depleted_run_id,),
                )
                final_status = cur.fetchone()["status"]
        assert final_status == "failed"

        _set_dogfood_gate(token_balance=Decimal("1000"), status="flagged_for_deletion")
        with db.connect(admin=True) as conn:
            assert usage_meter.check_allowance(conn, tenant_id=tenant_id) is False
        flagged_run = client.post(f"/v1/agents/{agent_id}/run", headers=headers)
        assert flagged_run.status_code == 402, flagged_run.text
    finally:
        if depleted_run_id is not None:
            with db.connect(admin=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("delete from usage_events where source_id = %s", (depleted_run_id,))
                    cur.execute(
                        "update context_versions set run_id = null where run_id = %s",
                        (depleted_run_id,),
                    )
                    cur.execute("delete from agent_runs where id = %s", (depleted_run_id,))
        _restore_dogfood_billing_state()