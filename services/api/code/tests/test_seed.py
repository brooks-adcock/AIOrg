from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from uuid import UUID

from fastapi.testclient import TestClient

from aiorg import db
from aiorg.seed import (
    ENABLEMENT_PATH,
    SDR_AGENT_SLUG,
    TENANT_SLUG,
    reestablish_dogfood_tenant,
    seed_dogfood,
)
from app import create_app

_DOGFOOD_REESTABLISH_TOKEN_BALANCE = Decimal("5000000.00")
_STALE_DOGFOOD_AUTH0_ORG = "org_old_dev"
_STALE_DOGFOOD_USER = "auth0|old_user"
_REESTABLISH_AUTH0_ORG = "org_prod_new"
_REESTABLISH_ADMIN_EMAIL = "brooks@ceptionlabs.ai"
_REESTABLISH_ADMIN_USER = "auth0|new_admin"


def _prepare_stale_dogfood_tenant() -> tuple[UUID, UUID]:
    seed_info = seed_dogfood()
    tenant_id = UUID(seed_info["tenant_id"])

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update tenants
                set auth0_org_id = %s, token_balance = %s
                where slug = %s
                """,
                (_STALE_DOGFOOD_AUTH0_ORG, Decimal("1.00"), TENANT_SLUG),
            )
            cur.execute(
                """
                select id from rbac_groups
                where tenant_id = %s and slug = 'admins'
                """,
                (tenant_id,),
            )
            admins_group_row = cur.fetchone()
            assert admins_group_row is not None
            admins_group_id = admins_group_row["id"]

            cur.execute("delete from rbac_group_members where tenant_id = %s", (tenant_id,))
            cur.execute("delete from tenant_users where tenant_id = %s", (tenant_id,))
            cur.execute("delete from tenant_invitations where tenant_id = %s", (tenant_id,))
            cur.execute("delete from crm_opportunities where tenant_id = %s", (tenant_id,))
            cur.execute("delete from crm_contacts where tenant_id = %s", (tenant_id,))
            cur.execute("delete from crm_accounts where tenant_id = %s", (tenant_id,))

            cur.execute(
                """
                insert into tenant_users (
                  tenant_id, user_id, email, display_name, status
                ) values (%s, %s, %s, %s, 'active')
                """,
                (tenant_id, _STALE_DOGFOOD_USER, "old@example.test", "Old User"),
            )
            cur.execute(
                """
                insert into rbac_group_members (tenant_id, group_id, user_id)
                values (%s, %s, %s)
                """,
                (tenant_id, admins_group_id, _STALE_DOGFOOD_USER),
            )
        conn.commit()

    return tenant_id, admins_group_id


def _dogfood_crm_counts(tenant_id: UUID) -> tuple[int, int, int]:
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select count(*)::int as n from crm_accounts where tenant_id = %s",
                (tenant_id,),
            )
            accounts = int(cur.fetchone()["n"])
            cur.execute(
                "select count(*)::int as n from crm_opportunities where tenant_id = %s",
                (tenant_id,),
            )
            opportunities = int(cur.fetchone()["n"])
            cur.execute(
                "select count(*)::int as n from crm_contacts where tenant_id = %s",
                (tenant_id,),
            )
            contacts = int(cur.fetchone()["n"])
    return accounts, opportunities, contacts


def test_dogfood_seed_idempotent() -> None:
    first = seed_dogfood()
    second = seed_dogfood()
    assert first["tenant_id"] == second["tenant_id"]
    assert first["agent_id"] == second["agent_id"]
    assert first["embed_public_key"] == second["embed_public_key"]


def test_reestablish_dogfood_tenant_wipe_swaps_admin_and_resets_graph() -> None:
    tenant_id, _ = _prepare_stale_dogfood_tenant()

    try:
        summary = reestablish_dogfood_tenant(
            auth0_org_id=_REESTABLISH_AUTH0_ORG,
            admin_email=_REESTABLISH_ADMIN_EMAIL,
            admin_user_id=_REESTABLISH_ADMIN_USER,
            wipe=True,
        )
        assert summary.get("tenant_id") == str(tenant_id)

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select auth0_org_id, token_balance from tenants where id = %s",
                    (tenant_id,),
                )
                tenant_row = cur.fetchone()
                assert tenant_row["auth0_org_id"] == _REESTABLISH_AUTH0_ORG
                assert Decimal(str(tenant_row["token_balance"])) == _DOGFOOD_REESTABLISH_TOKEN_BALANCE

                cur.execute(
                    """
                    select count(*)::int as n from tenant_users
                    where tenant_id = %s and user_id = %s
                    """,
                    (tenant_id, _STALE_DOGFOOD_USER),
                )
                assert cur.fetchone()["n"] == 0
                cur.execute(
                    """
                    select count(*)::int as n from rbac_group_members
                    where tenant_id = %s and user_id = %s
                    """,
                    (tenant_id, _STALE_DOGFOOD_USER),
                )
                assert cur.fetchone()["n"] == 0

                cur.execute(
                    """
                    select email, status from tenant_users
                    where tenant_id = %s and user_id = %s
                    """,
                    (tenant_id, _REESTABLISH_ADMIN_USER),
                )
                admin_row = cur.fetchone()
                assert admin_row is not None
                assert admin_row["email"] == _REESTABLISH_ADMIN_EMAIL
                assert admin_row["status"] == "active"

                cur.execute(
                    """
                    select 1
                    from rbac_group_members m
                    join rbac_groups g on g.id = m.group_id
                    where m.tenant_id = %s
                      and m.user_id = %s
                      and g.slug = 'admins'
                    """,
                    (tenant_id, _REESTABLISH_ADMIN_USER),
                )
                assert cur.fetchone() is not None

        assert _dogfood_crm_counts(tenant_id) == (3, 5, 3)
    finally:
        seed_dogfood(reset=True)


def test_reestablish_dogfood_tenant_creates_pending_invitation_without_admin_user_id() -> None:
    tenant_id, _ = _prepare_stale_dogfood_tenant()

    try:
        reestablish_dogfood_tenant(
            auth0_org_id=_REESTABLISH_AUTH0_ORG,
            admin_email=_REESTABLISH_ADMIN_EMAIL,
            admin_user_id=None,
            wipe=True,
        )

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select count(*)::int as n from tenant_users
                    where tenant_id = %s and lower(email) = lower(%s)
                    """,
                    (tenant_id, _REESTABLISH_ADMIN_EMAIL),
                )
                assert cur.fetchone()["n"] == 0

                cur.execute(
                    """
                    select id from rbac_groups
                    where tenant_id = %s and slug = 'admins'
                    """,
                    (tenant_id,),
                )
                admins_group_row = cur.fetchone()
                assert admins_group_row is not None
                admins_group_id = admins_group_row["id"]

                cur.execute(
                    """
                    select email, status, group_ids
                    from tenant_invitations
                    where tenant_id = %s
                      and lower(email) = lower(%s)
                      and status = 'pending'
                    """,
                    (tenant_id, _REESTABLISH_ADMIN_EMAIL),
                )
                invite_row = cur.fetchone()
                assert invite_row is not None
                group_ids = invite_row.get("group_ids") or []
                assert str(admins_group_id) in {str(gid) for gid in group_ids}
    finally:
        seed_dogfood(reset=True)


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
    seed_info = seed_dogfood(force=True)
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
    seed = seed_dogfood(force=True)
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


def _dependency_graph_has_cycle(edges: list[tuple[UUID, UUID]]) -> bool:
    adj: dict[UUID, list[UUID]] = defaultdict(list)
    nodes: set[UUID] = set()
    for upstream, downstream in edges:
        adj[upstream].append(downstream)
        nodes.add(upstream)
        nodes.add(downstream)

    visited: set[UUID] = set()
    stack: set[UUID] = set()

    def dfs(node: UUID) -> bool:
        visited.add(node)
        stack.add(node)
        for neighbor in adj[node]:
            if neighbor not in visited:
                if dfs(neighbor):
                    return True
            elif neighbor in stack:
                return True
        stack.remove(node)
        return False

    return any(node not in visited and dfs(node) for node in nodes)


def test_starter_llm_agents_seeded_reactive_with_acyclic_dependencies() -> None:
    seed = seed_dogfood(force=True)
    tenant_id = UUID(seed["tenant_id"])

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select a.slug, a.is_enabled, av.trigger_mode, av.debounce_seconds
                from agents a
                join agent_versions av on av.id = a.active_version_id
                where a.tenant_id = %s and av.executor_kind = 'llm'
                order by a.slug
                """,
                (tenant_id,),
            )
            llm_rows = cur.fetchall()
            assert llm_rows
            for row in llm_rows:
                assert row["is_enabled"] is True, row["slug"]
                assert row["trigger_mode"] == "reactive", row["slug"]
                assert row["debounce_seconds"] == 2, row["slug"]

            cur.execute(
                """
                select a.slug, avs.triggers_run
                from agents a
                join agent_versions av on av.id = a.active_version_id
                join agent_version_sources avs on avs.agent_version_id = av.id
                where a.tenant_id = %s and av.executor_kind = 'llm'
                """,
                (tenant_id,),
            )
            for row in cur.fetchall():
                assert row["triggers_run"] is True, row["slug"]

            cur.execute(
                """
                select a.slug, avs.triggers_run
                from agents a
                join agent_versions av on av.id = a.active_version_id
                join agent_version_sources avs on avs.agent_version_id = av.id
                where a.tenant_id = %s and a.slug in ('inbound-sdr', 'in-app-ai-support')
                """,
                (tenant_id,),
            )
            specialist_sources = cur.fetchall()
            assert specialist_sources
            for row in specialist_sources:
                assert row["triggers_run"] is False, row["slug"]

            cur.execute(
                """
                select upstream_agent_id, downstream_agent_id
                from agent_dependencies
                where tenant_id = %s
                """,
                (tenant_id,),
            )
            dep_rows = cur.fetchall()

    assert len(dep_rows) > 15
    edges = [(row["upstream_agent_id"], row["downstream_agent_id"]) for row in dep_rows]
    assert not _dependency_graph_has_cycle(edges)


def test_seed_dogfood_reset_endpoint_clears_transient_runs_and_children() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = {"X-Tenant-Slug": TENANT_SLUG, "X-Dev-User-Id": "dev-admin"}

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = %s",
                (tenant_id, "raw/prospect-calls"),
            )
            conversations_id = str(cur.fetchone()["id"])

    child_resp = client.post(
        f"/v1/contexts/{conversations_id}/children",
        headers=headers,
        json={
            "key": "reset-test-call",
            "title": "Reset Test Call Transcript",
            "properties": {"speaker": "AE", "duration_sec": 90},
            "markdown": "# Reset Test Call\n\nTransient child for seed reset.",
            "change_summary": "Added transcript for reset test",
        },
    )
    assert child_resp.status_code == 201, child_resp.text

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select count(*)::int as n
                from contexts child
                join contexts parent on parent.id = child.parent_context_id
                where child.tenant_id = %s and parent.path = %s
                """,
                (tenant_id, "raw/prospect-calls"),
            )
            assert int(cur.fetchone()["n"]) >= 1
            cur.execute(
                """
                select count(*)::int as n
                from agent_runs
                where tenant_id = %s and status = 'pending'
                """,
                (tenant_id,),
            )
            assert int(cur.fetchone()["n"]) >= 1

    seed_dogfood(reset=True)

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select count(*)::int as n from agent_runs where tenant_id = %s",
                (tenant_id,),
            )
            assert int(cur.fetchone()["n"]) == 0
            cur.execute(
                """
                select count(*)::int as n
                from contexts child
                join contexts parent on parent.id = child.parent_context_id
                where child.tenant_id = %s and parent.path = %s
                """,
                (tenant_id, "raw/prospect-calls"),
            )
            assert int(cur.fetchone()["n"]) == 0
            cur.execute(
                "select count(*)::int as n from crm_accounts where tenant_id = %s",
                (tenant_id,),
            )
            assert int(cur.fetchone()["n"]) == 3


def test_seed_dogfood_refresh_preserves_disabled_agents_and_cleared_crm() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update agents
                set is_enabled = false
                where tenant_id = %s and slug = 'product-researcher'
                """,
                (tenant_id,),
            )
            cur.execute(
                "delete from crm_opportunities where tenant_id = %s",
                (tenant_id,),
            )
            cur.execute(
                "delete from crm_contacts where tenant_id = %s",
                (tenant_id,),
            )
            cur.execute(
                "delete from crm_accounts where tenant_id = %s",
                (tenant_id,),
            )
            cur.execute(
                "delete from external_object_links where tenant_id = %s",
                (tenant_id,),
            )
            cur.execute(
                """
                select id from contexts
                where tenant_id = %s and path = 'research/product-gaps'
                """,
                (tenant_id,),
            )
            gaps_ctx_id = cur.fetchone()["id"]
            cur.execute(
                """
                update contexts
                set current_version_id = null
                where tenant_id = %s and id = %s
                """,
                (tenant_id, gaps_ctx_id),
            )
            cur.execute(
                """
                delete from version_sources
                where tenant_id = %s
                  and (
                    context_version_id in (select id from context_versions where tenant_id = %s and context_id = %s)
                    or source_version_id in (select id from context_versions where tenant_id = %s and context_id = %s)
                  )
                """,
                (tenant_id, tenant_id, gaps_ctx_id, tenant_id, gaps_ctx_id),
            )
            cur.execute(
                """
                update context_versions
                set parent_version_id = null, reverted_to_version_id = null
                where tenant_id = %s and context_id = %s
                """,
                (tenant_id, gaps_ctx_id),
            )
            cur.execute(
                """
                delete from context_versions
                where tenant_id = %s and context_id = %s
                """,
                (tenant_id, gaps_ctx_id),
            )
            cur.execute("delete from agent_runs where tenant_id = %s", (tenant_id,))

    # Idempotent refresh (e.g. UI reload calling POST /v1/seed/dogfood)
    seed_dogfood()

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select is_enabled from agents where tenant_id = %s and slug = 'product-researcher'",
                (tenant_id,),
            )
            assert cur.fetchone()["is_enabled"] is False
            cur.execute(
                "select count(*)::int as n from crm_accounts where tenant_id = %s",
                (tenant_id,),
            )
            assert int(cur.fetchone()["n"]) == 0
            cur.execute(
                "select current_version_id from contexts where tenant_id = %s and path = 'research/product-gaps'",
                (tenant_id,),
            )
            assert cur.fetchone()["current_version_id"] is None
            cur.execute(
                "select count(*)::int as n from agent_runs where tenant_id = %s",
                (tenant_id,),
            )
            assert int(cur.fetchone()["n"]) == 0

    # Restore default seeded state for subsequent tests
    seed_dogfood(reset=True)


def test_b2b_saas_demo_blueprint_materializes_sample_data() -> None:
    from uuid import uuid4

    from aiorg.blueprints import list_blueprints, materialize_starter_graph
    from aiorg.uuid7 import uuid7
    from tests.test_auth0_db_rpcs_and_rls import _purge_tenant

    blueprints = {bp["slug"]: bp for bp in list_blueprints()}
    assert "b2b_saas_demo" in blueprints
    assert blueprints["b2b_saas_demo"]["name"] == "B2B SaaS Demo"

    tenant_id = uuid7()
    slug = f"demo-bp-{uuid4().hex[:8]}"
    admin_user_id = f"admin-{uuid4().hex[:6]}"
    try:
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into tenants (id, slug, name, monthly_token_budget, max_concurrent_runs)
                    values (%s, %s, %s, %s, %s)
                    """,
                    (tenant_id, slug, f"Demo {slug}", None, 5),
                )
                cur.execute(
                    "select set_config('app.current_tenant_id', %s, true)",
                    (str(tenant_id),),
                )
            summary = materialize_starter_graph(
                conn,
                tenant_id=tenant_id,
                tenant_slug=slug,
                blueprint_slug="b2b_saas_demo",
                initial_admin_user_id=admin_user_id,
            )

        assert summary["blueprint_slug"] == "b2b_saas_demo"
        assert summary["tenant_id"] == str(tenant_id)
        assert summary["tenant_slug"] == slug
        assert summary["embed_public_key"] == f"pk_{slug}_inbound_sdr"
        assert summary["admins_group_id"]

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select count(*)::int as n from crm_accounts where tenant_id = %s",
                    (tenant_id,),
                )
                assert cur.fetchone()["n"] == 3
                cur.execute(
                    "select count(*)::int as n from crm_opportunities where tenant_id = %s",
                    (tenant_id,),
                )
                assert cur.fetchone()["n"] == 5
                cur.execute(
                    "select count(*)::int as n from crm_contacts where tenant_id = %s",
                    (tenant_id,),
                )
                assert cur.fetchone()["n"] == 3
                cur.execute(
                    """
                    select count(*)::int as n
                    from contexts child
                    join contexts parent on parent.id = child.parent_context_id
                    where child.tenant_id = %s and parent.path = 'raw/prospect-calls'
                    """,
                    (tenant_id,),
                )
                assert cur.fetchone()["n"] >= 2
                cur.execute(
                    "select count(*)::int as n from node_flags where tenant_id = %s",
                    (tenant_id,),
                )
                assert cur.fetchone()["n"] == 2
                cur.execute(
                    "select public_key from agent_surfaces where tenant_id = %s",
                    (tenant_id,),
                )
                keys = {row["public_key"] for row in cur.fetchall()}
                assert f"pk_{slug}_inbound_sdr" in keys
                assert f"pk_{slug}_in_app_support" in keys
                cur.execute(
                    """
                    select 1
                    from rbac_group_members m
                    join rbac_groups g on g.id = m.group_id
                    where m.tenant_id = %s and m.user_id = %s and g.slug = 'admins'
                    """,
                    (tenant_id, admin_user_id),
                )
                assert cur.fetchone() is not None
                cur.execute(
                    "select count(*)::int as n from agent_runs where tenant_id = %s",
                    (tenant_id,),
                )
                assert cur.fetchone()["n"] == 0
    finally:
        with db.connect(admin=True) as conn:
            _purge_tenant(conn, tenant_id)