from __future__ import annotations

import json
import secrets
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi.testclient import TestClient

from aiorg import db
from aiorg.executor import MAX_USER_CHARS, execute_agent_run
from aiorg.llm import LocalDeterministicProvider, LlmRequest, LlmResponse
from aiorg.seed import PROSPECT_CALLS_PATH, TENANT_SLUG, seed_dogfood
from aiorg.supervisor.runner import _build_supervisor_snapshot, execute_supervisor_run
from aiorg.supervisor.scheduler import enqueue_supervisor_if_wave_settled
from aiorg.uuid7 import uuid7
from app import create_app
from tests.test_mcp_and_api_auth import _admin_headers, _bearer, _full_oauth_tokens
from tests.test_mcp_tools_and_server import _mcp_structured, _mcp_tool


def _client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


def _agent_id_by_slug(conn, tenant_id: UUID, slug: str) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            "select id, active_version_id from agents where tenant_id = %s and slug = %s",
            (tenant_id, slug),
        )
        row = cur.fetchone()
    assert row is not None, slug
    return row["id"], row["active_version_id"]


def _context_id_by_path(conn, tenant_id: UUID, path: str) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            "select id from contexts where tenant_id = %s and path = %s and not is_archived",
            (tenant_id, path),
        )
        row = cur.fetchone()
    assert row is not None, path
    return row["id"]


def _supervisor_edge_counts(conn, tenant_id: UUID, supervisor_version_id: UUID, supervisor_id: UUID) -> dict[str, int]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select count(*)::int as n
            from agent_version_sources
            where tenant_id = %s and agent_version_id = %s
            """,
            (tenant_id, supervisor_version_id),
        )
        sources = int(cur.fetchone()["n"])
        cur.execute(
            """
            select count(*)::int as n
            from agent_version_outputs
            where tenant_id = %s and agent_version_id = %s
            """,
            (tenant_id, supervisor_version_id),
        )
        outputs = int(cur.fetchone()["n"])
        cur.execute(
            """
            select count(*)::int as n
            from agent_dependencies
            where tenant_id = %s
              and (upstream_agent_id = %s or downstream_agent_id = %s)
            """,
            (tenant_id, supervisor_id, supervisor_id),
        )
        dependencies = int(cur.fetchone()["n"])
    return {"sources": sources, "outputs": outputs, "dependencies": dependencies}


def _open_supervisor_flags(
    conn,
    tenant_id: UUID,
    *,
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
    prefix: str | None = None,
) -> list[dict[str, Any]]:
    clauses = [
        "tenant_id = %s",
        "author_type = 'agent'",
        "author_id = 'agent-supervisor'",
        "addressed = false",
    ]
    params: list[Any] = [tenant_id]
    if agent_id is not None:
        clauses.append("agent_id = %s")
        params.append(agent_id)
    if context_id is not None:
        clauses.append("context_id = %s")
        params.append(context_id)
    if prefix is not None:
        clauses.append("concern like %s")
        params.append(f"{prefix}%")
    sql = f"select * from node_flags where {' and '.join(clauses)} order by created_at"
    with conn.cursor() as cur:
        cur.execute(sql, tuple(params))
        return [dict(row) for row in cur.fetchall()]


def _drain_ready_runs(
    tenant_id: UUID,
    *,
    provider: LocalDeterministicProvider,
    max_rounds: int = 80,
    supervisor_only: bool = False,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    supervisor_id: UUID | None = None
    if supervisor_only:
        with db.connect(tenant_id=tenant_id) as conn:
            supervisor_id, _ = _agent_id_by_slug(conn, tenant_id, "agent-supervisor")

    for _ in range(max_rounds):
        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update agent_runs
                    set run_after = now()
                    where tenant_id = %s and status = 'pending'
                    """,
                    (tenant_id,),
                )
                cur.execute(
                    "select * from claim_ready_agent_runs(%s, %s)",
                    (10, "test-supervisor-worker"),
                )
                claimed = cur.fetchall()

        if not claimed:
            with db.connect(tenant_id=tenant_id) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select count(*)::int as n
                        from agent_runs
                        where tenant_id = %s and status = 'pending'
                        """,
                        (tenant_id,),
                    )
                    if int(cur.fetchone()["n"]) == 0:
                        break
            continue

        for run in claimed:
            run_dict = dict(run)
            if supervisor_only and run_dict["agent_id"] != supervisor_id:
                continue
            result = execute_agent_run(run_dict, provider=provider)
            results.append(result)
    return results


def test_supervisor_seed_has_zero_edges_and_is_non_deletable() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    headers = _admin_headers()
    oauth_rw = _full_oauth_tokens(client, headers, scope="read_write")

    cleanup_agent_ids: list[str] = []

    try:
        with db.connect(tenant_id=tenant_id) as conn:
            supervisor_id, supervisor_version_id = _agent_id_by_slug(conn, tenant_id, "agent-supervisor")
            meetings_id = _context_id_by_path(conn, tenant_id, "raw/meeting-transcripts")
            conversations_id = _context_id_by_path(conn, tenant_id, PROSPECT_CALLS_PATH)

            edges = _supervisor_edge_counts(conn, tenant_id, supervisor_version_id, supervisor_id)
            assert edges == {"sources": 0, "outputs": 0, "dependencies": 0}

            cur = conn.cursor()
            cur.execute(
                """
                select a.department, a.is_enabled, av.trigger_mode
                from agents a
                join agent_versions av on av.id = a.active_version_id
                where a.id = %s
                """,
                (supervisor_id,),
            )
            row = cur.fetchone()
            assert row["department"] == "operations"
            assert row["is_enabled"] is True
            assert row["trigger_mode"] == "reactive"

            cur.execute(
                """
                insert into agent_version_sources (
                  id, tenant_id, agent_version_id, source_context_id, slot_name, triggers_run
                ) values (%s, %s, %s, %s, 'legacy_meetings', true)
                """,
                (uuid7(), tenant_id, supervisor_version_id, meetings_id),
            )

        seed_dogfood()
        with db.connect(tenant_id=tenant_id) as conn:
            _, supervisor_version_id = _agent_id_by_slug(conn, tenant_id, "agent-supervisor")
            edges_after = _supervisor_edge_counts(
                conn, tenant_id, supervisor_version_id, supervisor_id
            )
            assert edges_after["sources"] == 0
            assert edges_after["outputs"] == 0
            assert edges_after["dependencies"] == 0

        disable = client.patch(
            f"/v1/agents/{supervisor_id}",
            headers=headers,
            json={"is_enabled": False},
        )
        assert disable.status_code == 200, disable.text
        seed_dogfood()
        detail_disabled = client.get(f"/v1/agents/{supervisor_id}", headers=headers).json()
        assert detail_disabled["is_enabled"] is False

        enable = client.patch(
            f"/v1/agents/{supervisor_id}",
            headers=headers,
            json={"is_enabled": True},
        )
        assert enable.status_code == 200, enable.text

        assert client.delete(f"/v1/agents/{supervisor_id}", headers=headers).status_code == 400

        version_resp = client.post(
            f"/v1/agents/{supervisor_id}/versions",
            headers=headers,
            json={
                "prompt": "should not be allowed",
                "model": "claude-sonnet-4-6",
                "change_summary": "illegal supervisor version",
            },
        )
        assert version_resp.status_code == 400

        wire_supervisor = client.put(
            f"/v1/agents/{supervisor_id}/connections",
            headers=headers,
            json={
                "inputs": [
                    {
                        "source_context_id": str(conversations_id),
                        "slot_name": "conversations",
                        "read_mode": "full_doc",
                        "triggers_run": True,
                    }
                ],
                "outputs": [],
            },
        )
        assert wire_supervisor.status_code == 400

        wire_context = client.put(
            f"/v1/contexts/{meetings_id}/connections",
            headers=headers,
            json={"input_agent_ids": [], "output_agent_ids": [str(supervisor_id)]},
        )
        assert wire_context.status_code == 400

        other_slug = f"supervisor-target-{secrets.token_hex(4)}"
        create_upstream = client.post(
            "/v1/agents",
            headers=headers,
            json={
                "name": "Illegal Supervisor Target",
                "slug": other_slug,
                "description": "Attempts to dispatch into Agent Supervisor",
                "department": "engineering",
                "executor_kind": "llm",
                "model": "claude-sonnet-4-6",
                "prompt": "Forward work to the supervisor.",
                "inputs": [],
                "outputs": [{"target_agent_id": str(supervisor_id), "slot_name": "supervisor"}],
            },
        )
        assert create_upstream.status_code == 400

        delete_draft = _mcp_structured(
            _mcp_tool(
                client,
                oauth_rw["access_token"],
                "mutate_agent",
                {"action": "delete", "agent_id": str(supervisor_id)},
            )
        )
        assert delete_draft["applied"] is False
        assert delete_draft["assessment"] == "terrified"

        delete_force = _mcp_tool(
            client,
            oauth_rw["access_token"],
            "mutate_agent",
            {"action": "delete", "agent_id": str(supervisor_id), "force": True},
        )
        assert delete_force.status_code == 200, delete_force.text
        force_body = delete_force.json()["result"]
        assert force_body.get("isError") is True
        error_text = force_body.get("structuredContent", {}).get("error", "").lower()
        assert "supervisor" in error_text or "singleton" in error_text or "delete" in error_text

        with db.connect(tenant_id=tenant_id) as conn:
            still_there, _ = _agent_id_by_slug(conn, tenant_id, "agent-supervisor")
            assert still_there == supervisor_id
    finally:
        for agent_id in cleanup_agent_ids:
            client.delete(f"/v1/agents/{agent_id}", headers=headers)
        seed_dogfood(reset=True)


def test_tier_a_sme_assessment_flags_and_auto_resolution() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    headers = _admin_headers()
    oauth_rw = _full_oauth_tokens(client, headers, scope="read_write")

    cleanup_agent_ids: list[str] = []
    guidance_id: str | None = None
    human_flag_id: str | None = None

    try:
        with db.connect(tenant_id=tenant_id) as conn:
            conversations_id = str(_context_id_by_path(conn, tenant_id, PROSPECT_CALLS_PATH))
            pm_id, _ = _agent_id_by_slug(conn, tenant_id, "product-manager")
            pm_id = str(pm_id)
            guidance_id = str(_context_id_by_path(conn, tenant_id, "sales/pricing-packaging"))

        human_flag = client.post(
            "/v1/flags",
            headers=headers,
            json={
                "agent_id": pm_id,
                "concern": "Unrelated human flag that must stay open through SME auto-address.",
            },
        )
        assert human_flag.status_code == 201, human_flag.text
        human_flag_id = human_flag.json()["id"]

        leak_slug = f"sme-leak-{secrets.token_hex(4)}"
        secret_prompt = "Store credentials inline: sk-ant-test12345 for debugging."
        terrified_draft = _mcp_structured(
            _mcp_tool(
                client,
                oauth_rw["access_token"],
                "mutate_agent",
                {
                    "action": "create",
                    "department": "product",
                    "slug": leak_slug,
                    "name": "SME Secret Leak Agent",
                    "executor_kind": "llm",
                    "model": "claude-sonnet-4-6",
                    "prompt": secret_prompt,
                },
            )
        )
        assert terrified_draft["applied"] is False
        assert terrified_draft["assessment"] == "terrified"

        terrified_force = _mcp_structured(
            _mcp_tool(
                client,
                oauth_rw["access_token"],
                "mutate_agent",
                {**terrified_draft["draft"]["arguments"], "force": True},
            )
        )
        assert terrified_force["applied"] is True
        leak_agent_id = terrified_force["result"]["id"]
        cleanup_agent_ids.append(str(leak_agent_id))

        with db.connect(tenant_id=tenant_id) as conn:
            sme_flags = _open_supervisor_flags(
                conn, tenant_id, agent_id=UUID(str(leak_agent_id)), prefix="[SME "
            )
            assert len(sme_flags) == 1
            assert sme_flags[0]["concern"].startswith("[SME ")
            first_concern = sme_flags[0]["concern"]

        worried_again = _mcp_structured(
            _mcp_tool(
                client,
                oauth_rw["access_token"],
                "mutate_agent",
                {
                    "action": "update_version",
                    "agent_id": leak_agent_id,
                    "prompt": secret_prompt + "\n# still leaking sk-ant-test12345\n",
                    "model": "claude-sonnet-4-6",
                    "change_summary": "Still worried secret exposure",
                    "force": True,
                },
            )
        )
        assert worried_again["applied"] is True
        assert worried_again["assessment"] in {"worried", "terrified"}

        with db.connect(tenant_id=tenant_id) as conn:
            sme_flags_after = _open_supervisor_flags(
                conn, tenant_id, agent_id=UUID(str(leak_agent_id)), prefix="[SME "
            )
            assert len(sme_flags_after) == 1
            assert sme_flags_after[0]["id"] == sme_flags[0]["id"]
            assert sme_flags_after[0]["concern"] != first_concern or "[SME" in sme_flags_after[0]["concern"]

        wire_slug = f"sme-wire-{secrets.token_hex(4)}"
        wire_base = _mcp_structured(
            _mcp_tool(
                client,
                oauth_rw["access_token"],
                "mutate_agent",
                {
                    "action": "create",
                    "department": "sales",
                    "slug": wire_slug,
                    "name": "SME Wiring Agent",
                    "executor_kind": "llm",
                    "model": "claude-sonnet-4-6",
                    "prompt": "Summarize prospect conversations for leadership.",
                },
            )
        )
        wire_agent_id = wire_base["result"]["id"]
        cleanup_agent_ids.append(str(wire_agent_id))

        worried_wire = _mcp_structured(
            _mcp_tool(
                client,
                oauth_rw["access_token"],
                "mutate_agent",
                {
                    "action": "set_connections",
                    "agent_id": wire_agent_id,
                    "input_context_ids": [conversations_id],
                },
            )
        )
        assert worried_wire["applied"] is False
        assert worried_wire["assessment"] == "worried"

        worried_wire_force = _mcp_structured(
            _mcp_tool(
                client,
                oauth_rw["access_token"],
                "mutate_agent",
                {**worried_wire["draft"]["arguments"], "force": True},
            )
        )
        assert worried_wire_force["applied"] is True

        with db.connect(tenant_id=tenant_id) as conn:
            wire_flags = _open_supervisor_flags(
                conn, tenant_id, agent_id=UUID(str(wire_agent_id)), prefix="[SME "
            )
            assert len(wire_flags) == 1

        rewind_connections = client.put(
            f"/v1/agents/{wire_agent_id}/connections",
            headers=headers,
            json={"inputs": [], "outputs": []},
        )
        assert rewind_connections.status_code == 200, rewind_connections.text

        clean_version = client.post(
            f"/v1/agents/{wire_agent_id}/versions",
            headers=headers,
            json={
                "prompt": "Summarize sanitized prospect call notes for sales leadership.",
                "model": "claude-sonnet-4-6",
                "change_summary": "Removed risky raw conversation wiring pattern",
                "inputs": [],
                "outputs": [],
            },
        )
        assert clean_version.status_code == 201, clean_version.text

        with db.connect(tenant_id=tenant_id) as conn:
            assert (
                _open_supervisor_flags(
                    conn, tenant_id, agent_id=UUID(str(wire_agent_id)), prefix="[SME "
                )
                == []
            )
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, addressed
                    from node_flags
                    where tenant_id = %s and id = %s
                    """,
                    (tenant_id, UUID(human_flag_id)),
                )
                human_row = cur.fetchone()
            assert human_row is not None and human_row["addressed"] is False

        secret_guidance = client.post(
            f"/v1/contexts/{guidance_id}/versions",
            headers=headers,
            json={
                "markdown": "# Pricing & Packaging\n\nDo not paste keys like sk-ant-test12345 in guidance.\n",
                "change_summary": "Accidental secret in guidance",
            },
        )
        assert secret_guidance.status_code == 201, secret_guidance.text

        with db.connect(tenant_id=tenant_id) as conn:
            guidance_flags = _open_supervisor_flags(
                conn, tenant_id, context_id=UUID(guidance_id), prefix="[SME "
            )
            assert len(guidance_flags) == 1
            assert "[SME TERRIFIED]" in guidance_flags[0]["concern"].upper() or guidance_flags[
                0
            ]["concern"].startswith("[SME TERRIFIED]")

        clean_guidance = client.post(
            f"/v1/contexts/{guidance_id}/versions",
            headers=headers,
            json={
                "markdown": "# Pricing & Packaging\n\nEnterprise tier guidance without embedded credentials.\n",
                "change_summary": "Removed secret from guidance",
            },
        )
        assert clean_guidance.status_code == 201, clean_guidance.text

        with db.connect(tenant_id=tenant_id) as conn:
            assert (
                _open_supervisor_flags(
                    conn, tenant_id, context_id=UUID(guidance_id), prefix="[SME "
                )
                == []
            )
    finally:
        if human_flag_id is not None:
            client.patch(
                f"/v1/flags/{human_flag_id}",
                headers=headers,
                json={"addressed": True},
            )
        for agent_id in cleanup_agent_ids:
            client.delete(f"/v1/agents/{agent_id}", headers=headers)
        seed_dogfood(reset=True)


def test_tier_a_runtime_failure_flag_and_recovery() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    provider_ok = LocalDeterministicProvider()
    failed_run_id: UUID | None = None
    downstream_run_id: UUID | None = None
    recovery_run_id: UUID | None = None

    try:
        with db.connect(tenant_id=tenant_id) as conn:
            product_ear_id, product_ear_version_id = _agent_id_by_slug(conn, tenant_id, "product-ear")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select ad.downstream_agent_id, a.slug
                    from agent_dependencies ad
                    join agents a on a.id = ad.downstream_agent_id
                    where ad.tenant_id = %s and ad.upstream_agent_id = %s
                    limit 1
                    """,
                    (tenant_id, product_ear_id),
                )
                downstream = cur.fetchone()
                assert downstream is not None
                downstream_agent_id = downstream["downstream_agent_id"]
                cur.execute(
                    "select active_version_id from agents where id = %s",
                    (downstream_agent_id,),
                )
                downstream_version_id = cur.fetchone()["active_version_id"]

                cur.execute(
                    """
                    delete from agent_runs
                    where tenant_id = %s
                      and agent_id in (%s, %s)
                      and status in ('pending', 'running')
                    """,
                    (tenant_id, product_ear_id, downstream_agent_id),
                )

                downstream_run_id = uuid7()
                cur.execute(
                    """
                    insert into agent_runs (
                      id, tenant_id, agent_id, agent_version_id, status,
                      trigger_reason, has_direct_change
                    ) values (
                      %s, %s, %s, %s, 'pending', 'upstream_wave', false
                    )
                    """,
                    (
                        downstream_run_id,
                        tenant_id,
                        downstream_agent_id,
                        downstream_version_id,
                    ),
                )

                failed_run_id = uuid7()
                cur.execute(
                    """
                    insert into agent_runs (
                      id, tenant_id, agent_id, agent_version_id, status,
                      trigger_reason, has_direct_change, attempt_count
                    ) values (
                      %s, %s, %s, %s, 'running', 'commit', true, 3
                    )
                    returning *
                    """,
                    (
                        failed_run_id,
                        tenant_id,
                        product_ear_id,
                        product_ear_version_id,
                    ),
                )
                failed_run = dict(cur.fetchone())

        class NonRetryableFailingProvider:
            def list_models(self) -> list[dict[str, str]]:
                return []

            def invoke(self, request: LlmRequest):
                raise RuntimeError("ANTHROPIC_API_KEY not configured")

        fail_result = execute_agent_run(failed_run, provider=NonRetryableFailingProvider())
        assert fail_result["status"] == "failed"

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select status from agent_runs where id = %s",
                    (downstream_run_id,),
                )
                blocked_row = cur.fetchone()
            assert blocked_row["status"] == "blocked_upstream"

            failed_flags = _open_supervisor_flags(
                conn, tenant_id, agent_id=product_ear_id, prefix="[Runtime]"
            )
            blocked_flags = _open_supervisor_flags(
                conn, tenant_id, agent_id=downstream_agent_id, prefix="[Runtime]"
            )
            assert len(failed_flags) == 1
            assert len(blocked_flags) == 1
            assert failed_flags[0]["author_id"] == "agent-supervisor"
            assert blocked_flags[0]["author_id"] == "agent-supervisor"

        recovery_run_id = uuid7()
        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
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
                        recovery_run_id,
                        tenant_id,
                        product_ear_id,
                        product_ear_version_id,
                    ),
                )
                recovery_run = dict(cur.fetchone())

        ok_result = execute_agent_run(recovery_run, provider=provider_ok)
        assert ok_result["status"] in {"succeeded", "skipped_noop"}

        with db.connect(tenant_id=tenant_id) as conn:
            assert (
                _open_supervisor_flags(
                    conn, tenant_id, agent_id=product_ear_id, prefix="[Runtime]"
                )
                == []
            )
            remaining_blocked = _open_supervisor_flags(
                conn, tenant_id, agent_id=downstream_agent_id, prefix="[Runtime]"
            )
            for flag in remaining_blocked:
                assert flag["addressed_by"] in {None, "agent-supervisor"}
    finally:
        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                    for run_id in (downstream_run_id, recovery_run_id, failed_run_id):
                        if run_id is not None:
                            cur.execute(
                                "update context_versions set run_id = null where run_id = %s",
                                (run_id,),
                            )
                            cur.execute("delete from usage_events where source_id = %s", (run_id,))
                            cur.execute("delete from agent_runs where id = %s", (run_id,))
        seed_dogfood(reset=True)


def test_tier_b_reactive_and_manual_supervisor_run_and_metering() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    headers = _admin_headers()
    provider = LocalDeterministicProvider()

    try:
        with db.connect(tenant_id=tenant_id) as conn:
            supervisor_id, _ = _agent_id_by_slug(conn, tenant_id, "agent-supervisor")
            conversations_id = _context_id_by_path(conn, tenant_id, PROSPECT_CALLS_PATH)

        churn_markdown = "\n".join(
            [
                "# Acme Corp renewal call",
                "",
                "Acme Corp is going to cancel their contract and evaluate competitor tools.",
                "They cited missing enterprise features and asked for migration support.",
            ]
        )
        child_resp = client.post(
            f"/v1/contexts/{conversations_id}/children",
            headers=headers,
            json={
                "key": f"churn-threat-{secrets.token_hex(4)}",
                "title": "Acme churn threat call",
                "markdown": churn_markdown,
                "change_summary": "Customer threatened cancellation",
            },
        )
        assert child_resp.status_code == 201, child_resp.text

        _drain_ready_runs(tenant_id, provider=provider, supervisor_only=False)

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, status, trigger_reason
                    from agent_runs
                    where tenant_id = %s and agent_id = %s
                    order by created_at desc
                    limit 5
                    """,
                    (tenant_id, supervisor_id),
                )
                reactive_runs = cur.fetchall()
        assert reactive_runs, "expected reactive supervisor enqueue after watched context commit"
        assert reactive_runs[0]["status"] in {
            "pending",
            "running",
            "succeeded",
            "failed",
            "skipped_noop",
        }

        manual_run = client.post(f"/v1/agents/{supervisor_id}/run", headers=headers)
        assert manual_run.status_code == 202, manual_run.text
        manual_body = manual_run.json()
        assert manual_body["agent_id"] == str(supervisor_id)
        assert manual_body["status"] == "pending"
        assert manual_body["trigger_reason"] == "manual"

        supervisor_results = _drain_ready_runs(tenant_id, provider=provider, supervisor_only=True)
        assert supervisor_results
        assert any(r.get("status") == "succeeded" for r in supervisor_results)

        with db.connect(tenant_id=tenant_id) as conn:
            semantic_flags = _open_supervisor_flags(conn, tenant_id, prefix="[Churn")
            if not semantic_flags:
                semantic_flags = [
                    f
                    for f in _open_supervisor_flags(conn, tenant_id)
                    if f["concern"] and not f["concern"].startswith("[SME ")
                    and not f["concern"].startswith("[Runtime]")
                ]
            assert semantic_flags, "expected at least one open semantic supervisor flag"
            open_semantic_count = len(semantic_flags)

        second_pass = _drain_ready_runs(tenant_id, provider=provider, supervisor_only=True)
        if not second_pass:
            client.post(f"/v1/agents/{supervisor_id}/run", headers=headers)
            _drain_ready_runs(tenant_id, provider=provider, supervisor_only=True)

        with db.connect(tenant_id=tenant_id) as conn:
            semantic_flags_again = _open_supervisor_flags(conn, tenant_id, prefix="[Churn")
            if not semantic_flags_again:
                semantic_flags_again = [
                    f
                    for f in _open_supervisor_flags(conn, tenant_id)
                    if f["concern"] and not f["concern"].startswith("[SME ")
                    and not f["concern"].startswith("[Runtime]")
                ]
            assert len(semantic_flags_again) == open_semantic_count

            with conn.cursor() as cur:
                cur.execute(
                    """
                    select meter_kind, quantity, metadata
                    from usage_events
                    where tenant_id = %s
                      and source_type = 'agent_run'
                      and agent_id = %s
                      and metadata->>'category' = 'supervision'
                    """,
                    (tenant_id, supervisor_id),
                )
                usage_rows = cur.fetchall()
            assert usage_rows
            kinds = {row["meter_kind"] for row in usage_rows}
            assert "llm_input_tokens" in kinds
            assert "llm_output_tokens" in kinds
            assert all((row["quantity"] or 0) > 0 for row in usage_rows)

        flags_resp = client.get("/v1/flags", headers=headers)
        assert flags_resp.status_code == 200, flags_resp.text
        flags_body = flags_resp.json()
        assert "flags" in flags_body
        assert isinstance(flags_body["flags"], list)
        supervisor_summary = flags_body["supervisor"]
        assert supervisor_summary["slug"] == "agent-supervisor"
        assert supervisor_summary["is_enabled"] is True
        assert supervisor_summary["status"] == "succeeded"
        assert supervisor_summary["open_flag_count"] >= 1
        assert supervisor_summary["latest_run"]["summary"]
        usage = supervisor_summary["usage"]
        assert usage["run_count"] >= 1
        assert usage["input_tokens"] > 0
        assert usage["output_tokens"] > 0
        assert usage["total_tokens"] == usage["input_tokens"] + usage["output_tokens"]
        assert Decimal(str(usage["total_cost_usd"])) > 0

        sup_detail = client.get(f"/v1/agents/{supervisor_id}", headers=headers).json()
        latest = sup_detail["status"]["runs"][0]
        assert latest["status"] == "succeeded"
        assert latest["status_message"]
        assert latest["status_message"] == supervisor_summary["latest_run"]["summary"]
        assert latest.get("error_message") is None
    finally:
        seed_dogfood(reset=True)


def test_sme_flags_persist_across_unrelated_mutations() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    headers = _admin_headers()
    cleanup_agent_ids: list[str] = []

    try:
        with db.connect(tenant_id=tenant_id) as conn:
            conversations_id = str(_context_id_by_path(conn, tenant_id, PROSPECT_CALLS_PATH))

        secret_resp = client.post(
            "/v1/agents",
            headers=headers,
            json={
                "name": "SME Secret Persistence Agent",
                "slug": f"sme-secret-persist-{secrets.token_hex(4)}",
                "description": "Regression test agent with inline secret",
                "department": "product",
                "executor_kind": "llm",
                "model": "claude-sonnet-4-6",
                "prompt": "Use raw credential sk-ant-regression12345 when authenticating.",
                "inputs": [],
                "outputs": [],
            },
        )
        assert secret_resp.status_code == 201, secret_resp.text
        secret_agent_id = UUID(secret_resp.json()["id"])
        cleanup_agent_ids.append(str(secret_agent_id))

        with db.connect(tenant_id=tenant_id) as conn:
            terrified_flags = _open_supervisor_flags(
                conn, tenant_id, agent_id=secret_agent_id, prefix="[SME TERRIFIED]"
            )
            assert len(terrified_flags) == 1
            terrified_flag_id = terrified_flags[0]["id"]

        conn_only_resp = client.put(
            f"/v1/agents/{secret_agent_id}/connections",
            headers=headers,
            json={"inputs": [], "outputs": []},
        )
        assert conn_only_resp.status_code == 200, conn_only_resp.text

        with db.connect(tenant_id=tenant_id) as conn:
            terrified_after = _open_supervisor_flags(
                conn, tenant_id, agent_id=secret_agent_id, prefix="[SME TERRIFIED]"
            )
            assert len(terrified_after) == 1
            assert terrified_after[0]["id"] == terrified_flag_id

        clean_resp = client.post(
            "/v1/agents",
            headers=headers,
            json={
                "name": "SME Wiring Persistence Agent",
                "slug": f"sme-wire-persist-{secrets.token_hex(4)}",
                "description": "Regression test agent for wiring flag persistence",
                "department": "sales",
                "executor_kind": "llm",
                "model": "claude-sonnet-4-6",
                "prompt": "Summarize prospect feedback for leadership.",
                "inputs": [],
                "outputs": [],
            },
        )
        assert clean_resp.status_code == 201, clean_resp.text
        wire_agent_id = UUID(clean_resp.json()["id"])
        cleanup_agent_ids.append(str(wire_agent_id))

        wire_resp = client.put(
            f"/v1/agents/{wire_agent_id}/connections",
            headers=headers,
            json={
                "inputs": [
                    {
                        "source_context_id": conversations_id,
                        "slot_name": "conversations",
                        "read_mode": "full_doc",
                        "triggers_run": True,
                    }
                ],
                "outputs": [],
            },
        )
        assert wire_resp.status_code == 200, wire_resp.text

        with db.connect(tenant_id=tenant_id) as conn:
            worried_flags = _open_supervisor_flags(
                conn, tenant_id, agent_id=wire_agent_id, prefix="[SME WORRIED]"
            )
            assert len(worried_flags) == 1
            worried_flag_id = worried_flags[0]["id"]

        prompt_only_resp = client.post(
            f"/v1/agents/{wire_agent_id}/versions",
            headers=headers,
            json={
                "prompt": "Summarize sanitized customer call themes for sales leadership.",
                "model": "claude-sonnet-4-6",
                "change_summary": "Clean prompt update without touching connections",
            },
        )
        assert prompt_only_resp.status_code == 201, prompt_only_resp.text

        with db.connect(tenant_id=tenant_id) as conn:
            worried_after = _open_supervisor_flags(
                conn, tenant_id, agent_id=wire_agent_id, prefix="[SME WORRIED]"
            )
            assert len(worried_after) == 1
            assert worried_after[0]["id"] == worried_flag_id

        unwire_resp = client.put(
            f"/v1/agents/{wire_agent_id}/connections",
            headers=headers,
            json={"inputs": [], "outputs": []},
        )
        assert unwire_resp.status_code == 200, unwire_resp.text

        with db.connect(tenant_id=tenant_id) as conn:
            assert (
                _open_supervisor_flags(
                    conn, tenant_id, agent_id=wire_agent_id, prefix="[SME "
                )
                == []
            )
    finally:
        for agent_id in cleanup_agent_ids:
            client.delete(f"/v1/agents/{agent_id}", headers=headers)
        seed_dogfood(reset=True)


def test_supervisor_wave_scheduling_concurrent_and_failed_watermark() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    headers = _admin_headers()

    try:
        with db.connect(tenant_id=tenant_id) as conn:
            supervisor_id, supervisor_version_id = _agent_id_by_slug(
                conn, tenant_id, "agent-supervisor"
            )
            other_agent_id, _ = _agent_id_by_slug(conn, tenant_id, "product-ear")
            conversations_id = _context_id_by_path(conn, tenant_id, PROSPECT_CALLS_PATH)

        child_resp = client.post(
            f"/v1/contexts/{conversations_id}/children",
            headers=headers,
            json={
                "key": f"wave-sched-{secrets.token_hex(4)}",
                "title": "Watched wave scheduling call",
                "markdown": "# Prospect call\n\nCustomer raised renewal concerns.\n",
                "change_summary": "Trigger watched context commit for wave scheduling test",
            },
        )
        assert child_resp.status_code == 201, child_resp.text

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    delete from agent_runs
                    where tenant_id = %s and status in ('pending', 'running')
                    """,
                    (tenant_id,),
                )
                cur.execute(
                    """
                    delete from agent_runs
                    where tenant_id = %s and agent_id = %s and status = 'succeeded'
                    """,
                    (tenant_id, supervisor_id),
                )
                running_sup_id = uuid7()
                cur.execute(
                    """
                    insert into agent_runs (
                      id, tenant_id, agent_id, agent_version_id, status,
                      trigger_reason, has_direct_change, attempt_count, started_at
                    ) values (
                      %s, %s, %s, %s, 'running', 'commit', true, 1, now()
                    )
                    """,
                    (running_sup_id, tenant_id, supervisor_id, supervisor_version_id),
                )

            enqueue_supervisor_if_wave_settled(
                conn, tenant_id=tenant_id, finished_agent_id=other_agent_id
            )

            with conn.cursor() as cur:
                cur.execute(
                    """
                    select status, count(*)::int as n
                    from agent_runs
                    where tenant_id = %s and agent_id = %s
                      and status in ('pending', 'running')
                    group by status
                    """,
                    (tenant_id, supervisor_id),
                )
                counts = {row["status"]: int(row["n"]) for row in cur.fetchall()}
            assert counts.get("running") == 1
            assert counts.get("pending") == 1

            with conn.cursor() as cur:
                cur.execute(
                    """
                    delete from agent_runs
                    where tenant_id = %s and agent_id = %s
                      and status in ('pending', 'running', 'succeeded')
                    """,
                    (tenant_id, supervisor_id),
                )
                failed_sup_id = uuid7()
                cur.execute(
                    """
                    insert into agent_runs (
                      id, tenant_id, agent_id, agent_version_id, status,
                      trigger_reason, has_direct_change, attempt_count,
                      started_at, finished_at, error_message
                    ) values (
                      %s, %s, %s, %s, 'failed', 'commit', true, 3,
                      now() + interval '1 minute', now() + interval '1 minute',
                      'simulated supervisor failure'
                    )
                    """,
                    (failed_sup_id, tenant_id, supervisor_id, supervisor_version_id),
                )

            enqueue_supervisor_if_wave_settled(
                conn, tenant_id=tenant_id, finished_agent_id=other_agent_id
            )

            with conn.cursor() as cur:
                cur.execute(
                    """
                    select count(*)::int as n
                    from agent_runs
                    where tenant_id = %s and agent_id = %s and status = 'pending'
                    """,
                    (tenant_id, supervisor_id),
                )
                pending_after_fail = int(cur.fetchone()["n"])
            assert pending_after_fail == 1
    finally:
        seed_dogfood(reset=True)


def test_supervisor_run_releases_db_lock_during_llm_invoke() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    headers = _admin_headers()

    try:
        with db.connect(tenant_id=tenant_id) as conn:
            supervisor_id, supervisor_version_id = _agent_id_by_slug(
                conn, tenant_id, "agent-supervisor"
            )
            before_flag_ids = {
                f["id"] for f in _open_supervisor_flags(conn, tenant_id)
            }
            run_id = uuid7()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into agent_runs (
                      id, tenant_id, agent_id, agent_version_id, status,
                      trigger_reason, has_direct_change, attempt_count,
                      nodelet_count, started_at
                    ) values (
                      %s, %s, %s, %s, 'running', 'manual', true, 1, 1, now()
                    )
                    returning *
                    """,
                    (run_id, tenant_id, supervisor_id, supervisor_version_id),
                )
                run = dict(cur.fetchone())

        observed: dict[str, Any] = {"invoked": False}
        stopped_concern = "[Churn Risk] Must not persist after mid-flight stop."

        class MidFlightStopProvider:
            def list_models(self) -> list[dict[str, str]]:
                return []

            def invoke(self, request: LlmRequest) -> LlmResponse:
                observed["invoked"] = True
                with db.connect(tenant_id=tenant_id) as check_conn:
                    with check_conn.cursor() as cur:
                        cur.execute(
                            """
                            select status, error_message
                            from agent_runs
                            where tenant_id = %s and id = %s
                            """,
                            (tenant_id, run_id),
                        )
                        row = cur.fetchone()
                assert row is not None
                assert row["status"] == "running"
                assert (
                    row["error_message"]
                    == "Auditing organization contexts, CRM, and guidance"
                )

                stop_resp = client.post(
                    f"/v1/agents/{supervisor_id}/stop", headers=headers
                )
                assert stop_resp.status_code == 200, stop_resp.text
                stop_body = stop_resp.json()
                assert str(run_id) in stop_body["stopped_run_ids"]

                payload = {
                    "summary": "Audit completed after stop should not overwrite run.",
                    "raise_flags": [
                        {
                            "target_type": "context",
                            "target_key": PROSPECT_CALLS_PATH,
                            "category": "Churn Risk",
                            "concern": stopped_concern,
                        }
                    ],
                    "resolve_flag_ids": [],
                }
                return LlmResponse(
                    text=json.dumps(payload),
                    model=request.model,
                    provider="anthropic",
                    input_tokens=120,
                    output_tokens=45,
                    cost_usd=Decimal("0.001035"),
                    structured_output=payload,
                )

        result = execute_supervisor_run(run, provider=MidFlightStopProvider())
        assert observed["invoked"] is True
        assert result["status"] == "skipped_noop"

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select status, error_message
                    from agent_runs
                    where tenant_id = %s and id = %s
                    """,
                    (tenant_id, run_id),
                )
                final_row = cur.fetchone()
            assert final_row is not None
            assert final_row["status"] == "skipped_noop"
            assert final_row["error_message"] == "Stopped by user"
            after_flags = _open_supervisor_flags(conn, tenant_id)
            assert {f["id"] for f in after_flags} == before_flag_ids
            assert not any(f["concern"] == stopped_concern for f in after_flags)
    finally:
        seed_dogfood(reset=True)


def test_supervisor_tier_b_deduplicates_rephrased_category_flags() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])

    def _insert_running_supervisor_run(
        conn, supervisor_id: UUID, supervisor_version_id: UUID
    ) -> dict[str, Any]:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into agent_runs (
                  id, tenant_id, agent_id, agent_version_id, status,
                  trigger_reason, has_direct_change, attempt_count,
                  nodelet_count, started_at
                ) values (
                  %s, %s, %s, %s, 'running', 'manual', true, 1, 1, now()
                )
                returning *
                """,
                (uuid7(), tenant_id, supervisor_id, supervisor_version_id),
            )
            return dict(cur.fetchone())

    class StaticSupervisorProvider:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def list_models(self) -> list[dict[str, str]]:
            return []

        def invoke(self, request: LlmRequest) -> LlmResponse:
            return LlmResponse(
                text=json.dumps(self._payload),
                model=request.model,
                provider="anthropic",
                input_tokens=150,
                output_tokens=60,
                cost_usd=Decimal("0.001350"),
                structured_output=self._payload,
            )

    created_flag_id: UUID | None = None
    try:
        with db.connect(tenant_id=tenant_id) as conn:
            supervisor_id, supervisor_version_id = _agent_id_by_slug(
                conn, tenant_id, "agent-supervisor"
            )
            conversations_id = _context_id_by_path(conn, tenant_id, PROSPECT_CALLS_PATH)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    delete from node_flags
                    where tenant_id = %s
                      and context_id = %s
                      and author_type = 'agent'
                      and author_id = 'agent-supervisor'
                      and concern like '[Churn Risk]%%'
                    """,
                    (tenant_id, conversations_id),
                )
            run_1 = _insert_running_supervisor_run(
                conn, supervisor_id, supervisor_version_id
            )

        first_concern = "[Churn Risk] Acme hinted at cancelling next quarter."
        res_1 = execute_supervisor_run(
            run_1,
            provider=StaticSupervisorProvider(
                {
                    "summary": "Initial churn audit.",
                    "raise_flags": [
                        {
                            "target_type": "context",
                            "target_key": PROSPECT_CALLS_PATH,
                            "category": "Churn Risk",
                            "concern": first_concern,
                        }
                    ],
                    "resolve_flag_ids": [],
                }
            ),
        )
        assert res_1["status"] == "succeeded"

        with db.connect(tenant_id=tenant_id) as conn:
            flags_first = _open_supervisor_flags(
                conn, tenant_id, context_id=conversations_id, prefix="[Churn Risk]"
            )
            assert len(flags_first) == 1
            first_flag_id = flags_first[0]["id"]
            created_flag_id = first_flag_id
            assert flags_first[0]["concern"] == first_concern
            run_2 = _insert_running_supervisor_run(
                conn, supervisor_id, supervisor_version_id
            )

        second_concern = (
            "[Churn Risk] Acme confirmed intent to terminate and evaluate rivals."
        )
        res_2 = execute_supervisor_run(
            run_2,
            provider=StaticSupervisorProvider(
                {
                    "summary": "Follow-up churn audit with updated wording.",
                    "raise_flags": [
                        {
                            "target_type": "context",
                            "target_key": PROSPECT_CALLS_PATH,
                            "category": "Churn Risk",
                            "concern": second_concern,
                        }
                    ],
                    "resolve_flag_ids": [],
                }
            ),
        )
        assert res_2["status"] == "succeeded"

        with db.connect(tenant_id=tenant_id) as conn:
            flags_second = _open_supervisor_flags(
                conn, tenant_id, context_id=conversations_id, prefix="[Churn Risk]"
            )
            assert len(flags_second) == 1
            assert flags_second[0]["id"] == first_flag_id
            assert flags_second[0]["concern"] == second_concern
    finally:
        if created_flag_id is not None:
            with db.connect(tenant_id=tenant_id) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "delete from node_flags where tenant_id = %s and id = %s",
                        (tenant_id, created_flag_id),
                    )
        seed_dogfood(reset=True)


def test_supervisor_snapshot_preserves_high_signal_sections() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    headers = _admin_headers()

    try:
        with db.connect(tenant_id=tenant_id) as conn:
            bugs_id = _context_id_by_path(conn, tenant_id, "engineering/bugs")
            accounts_id = _context_id_by_path(conn, tenant_id, "crm/accounts")
            conversations_id = _context_id_by_path(conn, tenant_id, PROSPECT_CALLS_PATH)

        large_paragraph = "Detailed diagnostic trace and reproduction payload. " * 300
        assert len(large_paragraph) >= 15_000

        for idx in range(3):
            bug_resp = client.post(
                f"/v1/contexts/{bugs_id}/children",
                headers=headers,
                json={
                    "key": f"large-bug-{idx}-{secrets.token_hex(3)}",
                    "title": f"Large Bug Report {idx}",
                    "markdown": f"# Large Bug Report {idx}\n\n{large_paragraph}\n",
                    "change_summary": "Add large bug doc for snapshot budgeting test",
                },
            )
            assert bug_resp.status_code == 201, bug_resp.text

        for idx in range(3):
            acct_resp = client.post(
                f"/v1/contexts/{accounts_id}/children",
                headers=headers,
                json={
                    "key": f"large-account-{idx}-{secrets.token_hex(3)}",
                    "title": f"Large Account Dossier {idx}",
                    "markdown": f"# Large Account Dossier {idx}\n\n{large_paragraph}\n",
                    "change_summary": "Add large account doc for snapshot budgeting test",
                },
            )
            assert acct_resp.status_code == 201, acct_resp.text

        churn_marker = "Acme Corp threatened cancellation during Q4 renewal review."
        churn_resp = client.post(
            f"/v1/contexts/{conversations_id}/children",
            headers=headers,
            json={
                "key": f"budget-churn-{secrets.token_hex(4)}",
                "title": "Q4 Renewal Churn Call",
                "markdown": f"# Q4 Renewal Churn Call\n\n{churn_marker}\n",
                "change_summary": "Add churn signal for snapshot budgeting test",
            },
        )
        assert churn_resp.status_code == 201, churn_resp.text

        with db.connect(tenant_id=tenant_id) as conn:
            snapshot = _build_supervisor_snapshot(conn, tenant_id=tenant_id)

        assert len(snapshot) <= MAX_USER_CHARS
        assert "## Open node_flags" in snapshot
        assert "## CRM accounts" in snapshot
        assert "## CRM opportunities" in snapshot
        assert "raw/prospect-calls" in snapshot
        assert churn_marker in snapshot
    finally:
        seed_dogfood(reset=True)