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
    assert first[1] == 3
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