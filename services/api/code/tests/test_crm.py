from __future__ import annotations

from contextlib import contextmanager
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from aiorg import commit, crm, db
from aiorg.crm import CommercialFieldLockedError
from aiorg.uuid7 import uuid7
from app import create_app


@contextmanager
def _isolated_tenant():
    tenant_id = uuid7()
    slug = f"crm-test-{str(tenant_id)[:10]}"
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "insert into tenants (id, slug, name) values (%s, %s, %s)",
                (tenant_id, slug, "CRM Test Tenant"),
            )
    try:
        yield tenant_id, slug
    finally:
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute("delete from tenants where id = %s", (tenant_id,))


def _source_context(conn, tenant_id: UUID) -> UUID:
    collections = crm.ensure_crm_collections(conn, tenant_id)
    gap_id, _ = commit.create_collection_child_document(
        conn,
        tenant_id=tenant_id,
        parent_collection_id=collections["accounts"],
        path=f"crm/test-gap-{uuid7()}",
        title="Product Gap",
        markdown="# gap\n",
        actor_type="human",
        actor_id="test",
        index_for_retrieval=False,
    )
    return gap_id


def test_account_and_opportunity_commit_acid() -> None:
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            account_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {"name": "Acme Corp", "arr_cents": 100_00},
                    "operational": {"relationship_status": "engaged", "next_step": "QBR"},
                    "narrative": "Key account",
                },
                actor_id="test",
            )
            opp_id = crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Expansion",
                        "amount_cents": 50_000_00,
                        "probability_pct": 40,
                    },
                    "operational": {"qualification_summary": "Strong fit"},
                },
                actor_id="test",
            )
            with conn.cursor() as cur:
                cur.execute(
                    "select count(*) as n from context_versions where context_id = %s",
                    (account_id,),
                )
                assert cur.fetchone()["n"] == 1
                cur.execute(
                    "select count(*) as n from crm_accounts where context_id = %s",
                    (account_id,),
                )
                assert cur.fetchone()["n"] == 1
                cur.execute(
                    "select count(*) as n from crm_opportunities where context_id = %s",
                    (opp_id,),
                )
                assert cur.fetchone()["n"] == 1
                cur.execute(
                    """
                    select cv.blob_sha256
                    from contexts c
                    join context_versions cv on cv.id = c.current_version_id
                    where c.id = %s
                    """,
                    (account_id,),
                )
                sha = cur.fetchone()["blob_sha256"]
                assert sha is not None

        conn = psycopg.connect(db.database_url(), row_factory=dict_row, autocommit=False)
        orphan_id = uuid7()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "select set_config('app.current_tenant_id', %s, true)",
                    (str(tenant_id),),
                )
            collections = crm.ensure_crm_collections(conn, tenant_id)
            context_id, _version_id = commit.create_collection_child_document(
                conn,
                tenant_id=tenant_id,
                parent_collection_id=collections["accounts"],
                path=f"{crm.ACCOUNTS_PATH}/rollback-{orphan_id}",
                title="Rollback Test",
                markdown='{"schema_ref":"specialist.crm_account","commercial":{},"operational":{},"narrative":""}',
                actor_type="human",
                actor_id="test",
                schema_ref=crm.ACCOUNT_SCHEMA_REF,
                content_type="application/json",
                index_for_retrieval=False,
            )
            assert context_id
            raise RuntimeError("simulate failure before projection")
        except RuntimeError:
            conn.rollback()
        finally:
            conn.close()

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select count(*) as n from contexts where path like %s",
                    (f"%rollback-{orphan_id}%",),
                )
                assert cur.fetchone()["n"] == 0


def test_salesforce_field_ownership_no_clobber() -> None:
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            sync_one = crm.sync_salesforce_batch(
                conn,
                tenant_id=tenant_id,
                accounts=[
                    {
                        "external_id": "001SF",
                        "name": "Synced Co",
                        "arr_cents": 200_00,
                    }
                ],
            )
            account_id = UUID(sync_one["account_ids"][0])

            crm.patch_account(
                conn,
                tenant_id=tenant_id,
                context_id=account_id,
                operational={
                    "relationship_status": "champion",
                    "health_score": 88,
                    "next_step": "exec intro",
                },
                narrative="Operator notes",
                actor_id="agent",
            )

            crm.sync_salesforce_batch(
                conn,
                tenant_id=tenant_id,
                accounts=[
                    {
                        "external_id": "001SF",
                        "name": "Synced Co Renamed",
                        "arr_cents": 999_00,
                    }
                ],
            )

            with conn.cursor() as cur:
                cur.execute(
                    "select name, arr_cents, relationship_status, health_score, next_step, commercial_source "
                    "from crm_accounts where context_id = %s",
                    (account_id,),
                )
                row = cur.fetchone()
            assert row["name"] == "Synced Co Renamed"
            assert row["arr_cents"] == 999_00
            assert row["relationship_status"] == "champion"
            assert row["health_score"] == 88
            assert row["next_step"] == "exec intro"
            assert row["commercial_source"] == "salesforce"

            payload = crm._load_context_payload(
                conn,
                tenant_id=tenant_id,
                context_id=account_id,
                schema_ref=crm.ACCOUNT_SCHEMA_REF,
                projection_loader=crm._account_from_projection,
            )
            assert payload["narrative"] == "Operator notes"

            with pytest.raises(CommercialFieldLockedError):
                crm.patch_account(
                    conn,
                    tenant_id=tenant_id,
                    context_id=account_id,
                    commercial={"arr_cents": 1},
                    actor_id="human",
                )


def test_standalone_mode_allows_commercial_edits() -> None:
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            account_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={"commercial": {"name": "Standalone", "arr_cents": 10_00}},
            )
            crm.patch_account(
                conn,
                tenant_id=tenant_id,
                context_id=account_id,
                commercial={"arr_cents": 55_00, "lifecycle_stage": "customer"},
            )
            with conn.cursor() as cur:
                cur.execute(
                    "select arr_cents, lifecycle_stage, commercial_source from crm_accounts where context_id = %s",
                    (account_id,),
                )
                row = cur.fetchone()
            assert row["arr_cents"] == 55_00
            assert row["lifecycle_stage"] == "customer"
            assert row["commercial_source"] == "aiorg"


def test_salesforce_sync_dedupes_via_external_object_links() -> None:
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            first = crm.sync_salesforce_batch(
                conn,
                tenant_id=tenant_id,
                accounts=[{"external_id": "A1", "name": "Dedupe Account"}],
                opportunities=[
                    {
                        "external_id": "O1",
                        "account_external_id": "A1",
                        "name": "Dedupe Opp",
                        "amount_cents": 1_000_00,
                    }
                ],
            )
            second = crm.sync_salesforce_batch(
                conn,
                tenant_id=tenant_id,
                accounts=[{"external_id": "A1", "name": "Dedupe Account Updated"}],
                opportunities=[
                    {
                        "external_id": "O1",
                        "account_external_id": "A1",
                        "name": "Dedupe Opp Updated",
                        "amount_cents": 2_000_00,
                    }
                ],
            )
            assert first["account_ids"] == second["account_ids"]
            assert first["opportunity_ids"] == second["opportunity_ids"]

            with conn.cursor() as cur:
                cur.execute(
                    "select count(*) as n from crm_accounts where tenant_id = %s",
                    (tenant_id,),
                )
                assert cur.fetchone()["n"] == 1
                cur.execute(
                    "select count(*) as n from crm_opportunities where tenant_id = %s",
                    (tenant_id,),
                )
                assert cur.fetchone()["n"] == 1
                cur.execute(
                    "select count(*) as n from external_object_links where tenant_id = %s",
                    (tenant_id,),
                )
                assert cur.fetchone()["n"] == 2


def test_deterministic_revenue_impact_deduplicates() -> None:
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            account_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "name": "Customer",
                        "lifecycle_stage": "customer",
                        "arr_cents": 1_000_000_00,
                    }
                },
            )
            opp_id = crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Open Deal",
                        "amount_cents": 500_000_00,
                        "probability_pct": 50,
                    }
                },
            )
            closed_id = crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Closed",
                        "amount_cents": 9_999_999_00,
                        "is_closed": True,
                    }
                },
            )
            assert closed_id

            gap_a = _source_context(conn, tenant_id)
            gap_b = _source_context(conn, tenant_id)

            for gap in (gap_a, gap_b):
                crm.link_context_entity(
                    conn,
                    tenant_id=tenant_id,
                    source_context_id=gap,
                    entity_context_id=account_id,
                    entity_kind="account",
                    link_kind="revenue_impact",
                    created_by="test",
                )
                crm.link_context_entity(
                    conn,
                    tenant_id=tenant_id,
                    source_context_id=gap,
                    entity_context_id=opp_id,
                    entity_kind="opportunity",
                    link_kind="revenue_impact",
                    created_by="test",
                )
                crm.link_context_entity(
                    conn,
                    tenant_id=tenant_id,
                    source_context_id=gap,
                    entity_context_id=account_id,
                    entity_kind="account",
                    link_kind="duplicate",
                    created_by="test",
                )

            rows = crm.compute_revenue_impact(conn, tenant_id=tenant_id)
            by_source = {str(r["source_context_id"]): r for r in rows}
            for gap in (gap_a, gap_b):
                item = by_source[str(gap)]
                assert item["arr_at_risk_cents"] == 1_000_000_00
                assert item["open_pipeline_cents"] == 500_000_00
                assert item["weighted_pipeline_cents"] == 250_000_00
                assert item["account_count"] == 1
                assert item["opportunity_count"] == 1


def test_revenue_impact_opportunity_link_only_counts_that_opp() -> None:
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            account_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "name": "Big Customer",
                        "lifecycle_stage": "customer",
                        "arr_cents": 1_000_000_00,
                    }
                },
            )
            opp_linked = crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Linked Deal",
                        "amount_cents": 100_000_00,
                        "probability_pct": 50,
                    }
                },
            )
            crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Sibling Deal",
                        "amount_cents": 900_000_00,
                        "probability_pct": 80,
                    }
                },
            )
            gap = _source_context(conn, tenant_id)
            crm.link_context_entity(
                conn,
                tenant_id=tenant_id,
                source_context_id=gap,
                entity_context_id=opp_linked,
                entity_kind="opportunity",
                link_kind="revenue_impact",
                created_by="test",
            )

            rows = crm.compute_revenue_impact(conn, tenant_id=tenant_id)
            item = next(r for r in rows if str(r["source_context_id"]) == str(gap))
            assert item["arr_at_risk_cents"] == 0
            assert item["open_pipeline_cents"] == 100_000_00
            assert item["weighted_pipeline_cents"] == 50_000_00
            assert item["account_count"] == 0
            assert item["opportunity_count"] == 1


def test_crm_rls_isolation() -> None:
    with _isolated_tenant() as (tenant_a, _slug_a):
        other = uuid7()
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "insert into tenants (id, slug, name) values (%s, %s, %s)",
                    (other, f"crm-other-{str(other)[:8]}", "Other"),
                )
        try:
            with db.connect(tenant_id=tenant_a) as conn:
                account_id = crm.create_account(
                    conn,
                    tenant_id=tenant_a,
                    data={"commercial": {"name": "Tenant A Account"}},
                )
                crm.create_opportunity(
                    conn,
                    tenant_id=tenant_a,
                    data={
                        "commercial": {
                            "account_context_id": account_id,
                            "name": "Opp",
                        }
                    },
                )
                crm.create_contact(
                    conn,
                    tenant_id=tenant_a,
                    data={
                        "commercial": {
                            "account_context_id": account_id,
                            "full_name": "Pat",
                        }
                    },
                )
                gap = _source_context(conn, tenant_a)
                crm.link_context_entity(
                    conn,
                    tenant_id=tenant_a,
                    source_context_id=gap,
                    entity_context_id=account_id,
                    entity_kind="account",
                    link_kind="impact",
                    created_by="test",
                )

            with db.connect(tenant_id=other) as conn:
                with conn.cursor() as cur:
                    for table in (
                        "crm_accounts",
                        "crm_opportunities",
                        "crm_contacts",
                        "context_entity_links",
                    ):
                        cur.execute(f"select count(*) as n from {table}")
                        assert cur.fetchone()["n"] == 0
        finally:
            with db.connect(admin=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("delete from tenants where id = %s", (other,))


def test_crm_api_endpoints() -> None:
    with _isolated_tenant() as (tenant_id, slug):
        client = TestClient(create_app())
        headers = {"X-Tenant-Slug": slug}

        create_resp = client.post(
            "/v1/crm/accounts",
            headers=headers,
            json={
                "commercial": {"name": "API Co", "arr_cents": 12_00},
                "operational": {"relationship_status": "new"},
            },
        )
        assert create_resp.status_code == 201
        account_id = create_resp.json()["account"]["context_id"]

        list_resp = client.get("/v1/crm/accounts", headers=headers)
        assert list_resp.status_code == 200
        assert list_resp.json()["totals"]["account_count"] == 1

        get_resp = client.get(f"/v1/crm/accounts/{account_id}", headers=headers)
        assert get_resp.status_code == 200

        patch_resp = client.patch(
            f"/v1/crm/accounts/{account_id}",
            headers=headers,
            json={"commercial": {"arr_cents": 20_00}},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["account"]["arr_cents"] == 20_00

        opp_resp = client.post(
            "/v1/crm/opportunities",
            headers=headers,
            json={
                "commercial": {
                    "account_context_id": account_id,
                    "name": "API Opp",
                    "amount_cents": 100_00,
                }
            },
        )
        assert opp_resp.status_code == 201
        opp_id = opp_resp.json()["context_id"]

        opp_list = client.get(
            f"/v1/crm/opportunities?account_context_id={account_id}",
            headers=headers,
        )
        assert opp_list.status_code == 200
        assert len(opp_list.json()) == 1

        contact_resp = client.post(
            "/v1/crm/contacts",
            headers=headers,
            json={
                "commercial": {
                    "account_context_id": account_id,
                    "full_name": "Alex",
                    "email": "alex@example.com",
                }
            },
        )
        assert contact_resp.status_code == 201

        gap_id = None
        with db.connect(tenant_id=tenant_id) as conn:
            gap_id = _source_context(conn, tenant_id)

        link_resp = client.post(
            "/v1/crm/links",
            headers=headers,
                json={
                    "source_context_id": str(gap_id),
                    "entity_context_id": account_id,
                "entity_kind": "account",
                "link_kind": "revenue",
            },
        )
        assert link_resp.status_code == 201

        revenue_resp = client.get("/v1/crm/revenue-impact", headers=headers)
        assert revenue_resp.status_code == 200
        assert len(revenue_resp.json()["items"]) >= 1

        flat_resp = client.post(
            "/v1/crm/accounts",
            headers=headers,
            json={"name": "Flat UI Co", "arr_cents": 99_00, "relationship_status": "engaged"},
        )
        assert flat_resp.status_code == 201
        flat_account = flat_resp.json()["account"]
        assert flat_account["name"] == "Flat UI Co"
        assert flat_account["path"].startswith("crm/accounts/")
        assert flat_account["open_pipeline_cents"] == 0

        missing_name = client.post("/v1/crm/accounts", headers=headers, json={"arr_cents": 1})
        assert missing_name.status_code == 422

        get_after_flat = client.get(f"/v1/crm/accounts/{flat_account['context_id']}", headers=headers)
        assert get_after_flat.status_code == 200
        assert get_after_flat.json()["account"]["path"].startswith("crm/accounts/")

        sync_resp = client.post(
            "/v1/crm/salesforce/sync",
            headers=headers,
            json={
                "accounts": [
                    {"external_id": "SF-API", "name": "SF Managed", "arr_cents": 50_00}
                ]
            },
        )
        assert sync_resp.status_code == 200
        sf_account_id = sync_resp.json()["account_ids"][0]

        locked_resp = client.patch(
            f"/v1/crm/accounts/{sf_account_id}",
            headers=headers,
            json={"commercial": {"arr_cents": 1}},
        )
        assert locked_resp.status_code == 409

        ok_resp = client.patch(
            f"/v1/crm/accounts/{sf_account_id}",
            headers=headers,
            json={"operational": {"next_step": "still works"}},
        )
        assert ok_resp.status_code == 200

        missing = client.get(f"/v1/crm/accounts/{uuid7()}", headers=headers)
        assert missing.status_code == 404

        patch_opp = client.patch(
            f"/v1/crm/opportunities/{opp_id}",
            headers=headers,
            json={
                "operational": {"next_step": "follow up"},
                "change_summary": "Opp next step",
            },
        )
        assert patch_opp.status_code == 200

        patch_with_summary = client.patch(
            f"/v1/crm/accounts/{account_id}",
            headers=headers,
            json={
                "operational": {"summary": "Updated narrative summary"},
                "change_summary": "Manual edit from drawer",
            },
        )
        assert patch_with_summary.status_code == 200
        detail = client.get(f"/v1/crm/accounts/{account_id}", headers=headers).json()
        summaries = [v["change_summary"] for v in detail["versions"]]
        assert "Manual edit from drawer" in summaries


def test_salesforce_sync_rejects_without_connector_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SALESFORCE_SYNC_SECRET", "test-sync-secret-value")
    with _isolated_tenant() as (_tenant_id, slug):
        client = TestClient(create_app())
        headers = {"X-Tenant-Slug": slug}
        body = {"accounts": [{"external_id": "SEC-1", "name": "Secret Gate"}]}

        missing = client.post("/v1/crm/salesforce/sync", headers=headers, json=body)
        assert missing.status_code == 403

        wrong = client.post(
            "/v1/crm/salesforce/sync",
            headers={**headers, "X-Connector-Sync-Secret": "wrong"},
            json=body,
        )
        assert wrong.status_code == 403

        ok = client.post(
            "/v1/crm/salesforce/sync",
            headers={**headers, "X-Connector-Sync-Secret": "test-sync-secret-value"},
            json=body,
        )
        assert ok.status_code == 200