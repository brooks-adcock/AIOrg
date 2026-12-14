from __future__ import annotations

from uuid import UUID

from fastapi.testclient import TestClient

from aiorg import db
from aiorg.seed import ENABLEMENT_PATH, SDR_AGENT_SLUG, TENANT_SLUG, seed_dogfood
from app import create_app


def test_dogfood_seed_idempotent() -> None:
    first = seed_dogfood()
    second = seed_dogfood()
    assert first["tenant_id"] == second["tenant_id"]
    assert first["agent_id"] == second["agent_id"]
    assert first["embed_public_key"] == second["embed_public_key"]


def test_enablement_edge_triggers_run_false() -> None:
    seed = seed_dogfood()
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select avs.triggers_run, avs.slot_name, c.path
                from agents a
                join agent_versions av on av.id = a.active_version_id
                join agent_version_sources avs on avs.agent_version_id = av.id
                join contexts c on c.id = avs.source_context_id
                where a.tenant_id = %s and a.slug = %s
                """,
                (seed["tenant_id"], SDR_AGENT_SLUG),
            )
            row = cur.fetchone()
    assert row["slot_name"] == "enablement_context"
    assert row["triggers_run"] is False
    assert row["path"] == ENABLEMENT_PATH
    assert seed["tenant_slug"] == TENANT_SLUG


def test_dogfood_crm_seed_idempotent_counts() -> None:
    seed_info = seed_dogfood()
    tenant_id = UUID(seed_info["tenant_id"])

    def _counts() -> tuple[int, int, int, int]:
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select count(*) as n from crm_accounts where tenant_id = %s",
                    (tenant_id,),
                )
                accounts = int(cur.fetchone()["n"])
                cur.execute(
                    "select count(*) as n from crm_opportunities where tenant_id = %s",
                    (tenant_id,),
                )
                opportunities = int(cur.fetchone()["n"])
                cur.execute(
                    "select count(*) as n from crm_contacts where tenant_id = %s",
                    (tenant_id,),
                )
                contacts = int(cur.fetchone()["n"])
                cur.execute(
                    """
                    select count(*) as n
                    from context_versions cv
                    join contexts c on c.id = cv.context_id
                    where cv.tenant_id = %s
                      and c.path like %s
                    """,
                    (tenant_id, "crm/accounts/%"),
                )
                account_versions = int(cur.fetchone()["n"])
        return accounts, opportunities, contacts, account_versions

    first = _counts()
    seed_dogfood()
    second = _counts()
    assert first == second
    assert first[0] == 3
    assert first[1] == 5
    assert first[2] == 3


def test_dogfood_revenue_impact_totals() -> None:
    seed = seed_dogfood()
    client = TestClient(create_app())
    headers = {"X-Tenant-Slug": TENANT_SLUG}
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = %s",
                (seed["tenant_id"], "research/product-gaps"),
            )
            gaps_id = str(cur.fetchone()["id"])

    resp = client.get("/v1/crm/revenue-impact", headers=headers)
    assert resp.status_code == 200
    rows = resp.json()["items"]
    gaps_row = next(r for r in rows if r["source_context_id"] == gaps_id)
    assert gaps_row["arr_at_risk_cents"] == 18_000_000
    assert gaps_row["open_pipeline_cents"] == 28_800_000
    assert gaps_row["weighted_pipeline_cents"] == 15_370_000
    assert gaps_row["account_count"] == 3
    assert gaps_row["opportunity_count"] == 3


def test_migration_008_rls_and_fk_constraints() -> None:
    import psycopg
    import pytest

    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            # Verify reclassified LLM agents and allow_internet_access
            cur.execute(
                """
                select a.slug, av.executor_kind, av.allow_internet_access, av.template_ref, av.handler_ref
                from agents a
                join agent_versions av on av.id = a.active_version_id
                where a.tenant_id = %s
                """,
                (tenant_id,),
            )
            by_slug = {row["slug"]: row for row in cur.fetchall()}
            for slug in (
                "competitive-researcher",
                "support-agent",
                "engineering-planning",
                "engineering-manager",
            ):
                assert by_slug[slug]["executor_kind"] == "llm"
                assert by_slug[slug]["handler_ref"] is None
            assert by_slug["competitive-researcher"]["allow_internet_access"] is True
            assert by_slug["competitive-researcher"]["template_ref"] == "competitive-researcher-default"
            assert by_slug["in-app-ai-support"]["executor_kind"] == "specialist"
            assert by_slug["in-app-ai-support"]["handler_ref"] == "specialist.tavus_sdr"
            assert by_slug["agent-supervisor"]["executor_kind"] == "specialist"
            assert by_slug["agent-supervisor"]["handler_ref"] == "specialist.agent_supervisor"

            # Verify node_flags check (num_nonnulls(agent_id, context_id) = 1)
            cur.execute("savepoint sp_flag_nulls")
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(
                    """
                    insert into node_flags (id, tenant_id, agent_id, context_id, concern, author_type, author_id)
                    values (gen_random_uuid(), %s, null, null, 'invalid', 'human', 'tester')
                    """,
                    (tenant_id,),
                )
            cur.execute("rollback to savepoint sp_flag_nulls")

            # Verify rbac_node_permissions check (num_nonnulls(agent_id, context_id) = 1)
            cur.execute(
                "select id from rbac_groups where tenant_id = %s and slug = 'sales'",
                (tenant_id,),
            )
            sales_group_id = cur.fetchone()["id"]
            cur.execute("savepoint sp_rbac_nulls")
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(
                    """
                    insert into rbac_node_permissions (id, tenant_id, group_id, agent_id, context_id, permission_level)
                    values (gen_random_uuid(), %s, %s, null, null, 'view')
                    """,
                    (tenant_id, sales_group_id),
                )
            cur.execute("rollback to savepoint sp_rbac_nulls")

    # Verify RLS under app_user hides rows from another tenant
    other_tenant = UUID("01900000-0000-7000-8000-000000000999")
    with db.connect(tenant_id=other_tenant) as conn:
        with conn.cursor() as cur:
            for table in (
                "node_flags",
                "rbac_groups",
                "rbac_group_members",
                "rbac_swimlane_permissions",
                "rbac_node_permissions",
                "secret_vault_entries",
            ):
                cur.execute(f"select count(*)::int as n from {table}")
                assert cur.fetchone()["n"] == 0, table