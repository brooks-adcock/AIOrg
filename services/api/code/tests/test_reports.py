from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta
from uuid import UUID

from fastapi.testclient import TestClient

from aiorg import commit, crm, db, reports
from aiorg.uuid7 import uuid7
from app import create_app


@contextmanager
def _isolated_tenant():
    tenant_id = uuid7()
    slug = f"reports-test-{str(tenant_id)[:10]}"
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "insert into tenants (id, slug, name) values (%s, %s, %s)",
                (tenant_id, slug, "Reports Test Tenant"),
            )
    try:
        yield tenant_id, slug
    finally:
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute("delete from tenants where id = %s", (tenant_id,))


def _root_context(
    conn,
    tenant_id: UUID,
    *,
    path: str,
    title: str,
) -> UUID:
    context_id = uuid7()
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into contexts (
              id, tenant_id, parent_context_id, node_kind, path, title
            ) values (%s, %s, null, 'document', %s, %s)
            """,
            (context_id, tenant_id, path, title),
        )
    return context_id


def _collection_gap(conn, tenant_id: UUID) -> UUID:
    collections = crm.ensure_crm_collections(conn, tenant_id)
    gap_id, _ = commit.create_collection_child_document(
        conn,
        tenant_id=tenant_id,
        parent_collection_id=collections["accounts"],
        path=f"crm/test-gap-{uuid7()}",
        title="Collection Gap",
        markdown="# gap\n",
        actor_type="human",
        actor_id="test",
        index_for_retrieval=False,
    )
    return gap_id


def test_pipeline_forecast_math_and_slipped_and_risk() -> None:
    today = date.today()
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            account_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={"commercial": {"name": "Pipeline Co"}},
                actor_id="test",
            )
            opp_open = crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Big Deal",
                        "stage": "negotiation",
                        "amount_cents": 100_000_00,
                        "probability_pct": 50,
                        "close_date": (today + timedelta(days=7)).isoformat(),
                        "owner": "  alice  ",
                    },
                    "operational": {"blockers": "Legal review"},
                },
                actor_id="test",
            )
            crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Small Deal",
                        "stage": "discovery",
                        "amount_cents": 20_000_00,
                        "probability_pct": 25,
                        "close_date": None,
                        "owner": "",
                    }
                },
                actor_id="test",
            )
            first_close = today + timedelta(days=30)
            slip_opp = crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Slip Deal",
                        "amount_cents": 40_000_00,
                        "probability_pct": 40,
                        "close_date": first_close.isoformat(),
                    }
                },
                actor_id="test",
            )
            later_close = first_close + timedelta(days=14)
            crm.patch_opportunity(
                conn,
                tenant_id=tenant_id,
                context_id=slip_opp,
                commercial={"close_date": later_close.isoformat()},
                actor_id="test",
            )

            report = reports.pipeline_forecast(conn, tenant_id=tenant_id)

        totals = report["totals"]
        assert totals["open_deal_count"] == 3
        assert totals["open_pipeline_cents"] == 160_000_00
        assert totals["weighted_pipeline_cents"] == (100_000_00 * 50 // 100) + (
            20_000_00 * 25 // 100
        ) + (40_000_00 * 40 // 100)
        assert totals["blocked_deal_count"] == 1
        assert totals["slipped_deal_count"] == 1

        by_owner = {row["owner"]: row for row in report["by_owner"]}
        assert by_owner["alice"]["deal_count"] == 1
        assert by_owner["Unassigned"]["deal_count"] == 2

        periods = [row["period"] for row in report["by_period"]]
        assert periods[-1] == "Unscheduled"

        assert len(report["risk_callouts"]) == 1
        assert report["risk_callouts"][0]["opportunity_context_id"] == str(opp_open)

        slipped = report["slipped_deals"]
        assert len(slipped) == 1
        assert slipped[0]["opportunity_context_id"] == str(slip_opp)
        assert slipped[0]["slip_days"] == 14
        assert slipped[0]["previous_close_date"] == first_close.isoformat()
        assert slipped[0]["current_close_date"] == later_close.isoformat()


def test_upcoming_renewals_buckets_and_links() -> None:
    today = date.today()
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            overdue_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "name": "Overdue Co",
                        "lifecycle_stage": "customer",
                        "arr_cents": 50_000_00,
                        "renewal_date": (today - timedelta(days=3)).isoformat(),
                    }
                },
            )
            soon_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "name": "Soon Co",
                        "lifecycle_stage": "customer",
                        "arr_cents": 80_000_00,
                        "renewal_date": (today + timedelta(days=20)).isoformat(),
                    }
                },
            )
            crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "name": "Far Co",
                        "lifecycle_stage": "customer",
                        "arr_cents": 10_000_00,
                        "renewal_date": (today + timedelta(days=120)).isoformat(),
                    }
                },
            )
            crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "name": "Prospect Only",
                        "lifecycle_stage": "prospect",
                        "renewal_date": (today + timedelta(days=10)).isoformat(),
                    }
                },
            )
            crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": soon_id,
                        "name": "Expansion",
                        "amount_cents": 25_000_00,
                    }
                },
            )

            root_gap = _root_context(
                conn,
                tenant_id,
                path=f"gaps/root-{uuid7()}",
                title="Root Pain",
            )
            nested_gap = _collection_gap(conn, tenant_id)
            crm.link_context_entity(
                conn,
                tenant_id=tenant_id,
                source_context_id=root_gap,
                entity_context_id=soon_id,
                entity_kind="account",
                link_kind="gap",
                created_by="test",
            )
            crm.link_context_entity(
                conn,
                tenant_id=tenant_id,
                source_context_id=nested_gap,
                entity_context_id=soon_id,
                entity_kind="account",
                link_kind="gap",
                created_by="test",
            )
            crm.link_context_entity(
                conn,
                tenant_id=tenant_id,
                source_context_id=root_gap,
                entity_context_id=overdue_id,
                entity_kind="account",
                link_kind="pricing_signal",
                created_by="test",
            )

            report = reports.upcoming_renewals(conn, tenant_id=tenant_id)

        assert report["totals"]["customer_count"] == 3
        assert report["totals"]["total_arr_cents"] == 140_000_00
        assert report["totals"]["renewing_90d_count"] == 2
        assert report["totals"]["renewing_90d_arr_cents"] == 130_000_00
        assert report["totals"]["expansion_pipeline_cents"] == 25_000_00
        assert report["buckets"]["overdue"] == 1
        assert report["buckets"]["0_30"] == 1
        assert report["buckets"]["90_plus"] == 1

        soon = next(a for a in report["accounts"] if a["name"] == "Soon Co")
        assert soon["expansion_opportunity_count"] == 1
        assert soon["expansion_pipeline_cents"] == 25_000_00
        assert len(soon["linked_gaps_and_pains"]) == 1
        assert soon["linked_gaps_and_pains"][0]["context_id"] == str(root_gap)


def test_revenue_impact_summary_excludes_pricing_and_issue_links() -> None:
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            account_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "name": "Impact Co",
                        "lifecycle_stage": "customer",
                        "arr_cents": 200_000_00,
                    }
                },
            )
            opp_id = crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Open Opp",
                        "amount_cents": 60_000_00,
                        "probability_pct": 50,
                    }
                },
            )
            gap = _root_context(
                conn,
                tenant_id,
                path=f"gaps/impact-{uuid7()}",
                title="Revenue Gap",
            )
            pricing = _root_context(
                conn,
                tenant_id,
                path=f"pricing/{uuid7()}",
                title="Pricing Note",
            )
            issue = _root_context(
                conn,
                tenant_id,
                path=f"issues/{uuid7()}",
                title="Issue Note",
            )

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
                source_context_id=pricing,
                entity_context_id=account_id,
                entity_kind="account",
                link_kind="pricing_signal",
                created_by="test",
            )
            crm.link_context_entity(
                conn,
                tenant_id=tenant_id,
                source_context_id=issue,
                entity_context_id=account_id,
                entity_kind="account",
                link_kind="issue_account",
                created_by="test",
            )

            summary = reports.revenue_impact_summary(conn, tenant_id=tenant_id)
            crm_rows = crm.compute_revenue_impact(conn, tenant_id=tenant_id)

        assert summary["totals"]["source_count"] == 1
        item = summary["items"][0]
        assert item["source_context_id"] == str(gap)
        assert item["arr_at_risk_cents"] == 200_000_00
        assert item["open_pipeline_cents"] == 60_000_00
        assert item["weighted_pipeline_cents"] == 30_000_00
        assert len(crm_rows) == 3


def test_account_health_bands_and_issue_counts() -> None:
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            healthy_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {"name": "Healthy"},
                    "operational": {"health_score": 80},
                },
            )
            watch_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {"name": "Watch"},
                    "operational": {"health_score": 60},
                },
            )
            risk_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {"name": "Risk"},
                    "operational": {"health_score": 30},
                },
            )
            crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={"commercial": {"name": "Unscored"}},
            )
            issue_a = _root_context(conn, tenant_id, path=f"issues/a-{uuid7()}", title="Issue A")
            issue_b = _root_context(conn, tenant_id, path=f"issues/b-{uuid7()}", title="Issue B")
            for issue_id, account_id in (
                (issue_a, healthy_id),
                (issue_b, healthy_id),
                (issue_a, watch_id),
            ):
                crm.link_context_entity(
                    conn,
                    tenant_id=tenant_id,
                    source_context_id=issue_id,
                    entity_context_id=account_id,
                    entity_kind="account",
                    link_kind="issue_account",
                    created_by="test",
                )

            report = reports.account_health(conn, tenant_id=tenant_id)

        totals = report["totals"]
        assert totals["account_count"] == 4
        assert totals["healthy_count"] == 1
        assert totals["watch_count"] == 1
        assert totals["at_risk_count"] == 1
        assert totals["unscored_count"] == 1
        assert totals["open_issue_count"] == 2

        by_id = {a["account_context_id"]: a for a in report["accounts"]}
        assert by_id[str(healthy_id)]["health_band"] == "healthy"
        assert by_id[str(healthy_id)]["open_issue_count"] == 2
        assert by_id[str(watch_id)]["open_issue_count"] == 1
        assert by_id[str(risk_id)]["health_band"] == "at_risk"


def test_pricing_insights_win_rate_and_signals() -> None:
    with _isolated_tenant() as (tenant_id, _slug):
        with db.connect(tenant_id=tenant_id) as conn:
            account_id = crm.create_account(
                conn,
                tenant_id=tenant_id,
                data={"commercial": {"name": "Pricing Co"}},
            )
            crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Won",
                        "stage": "closed_won",
                        "amount_cents": 100_00,
                        "is_closed": True,
                        "is_won": True,
                    }
                },
            )
            crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Lost",
                        "stage": "closed_lost",
                        "amount_cents": 50_00,
                        "is_closed": True,
                        "is_won": False,
                    }
                },
            )
            crm.create_opportunity(
                conn,
                tenant_id=tenant_id,
                data={
                    "commercial": {
                        "account_context_id": account_id,
                        "name": "Open",
                        "stage": "proposal",
                        "amount_cents": 75_00,
                    }
                },
            )
            signal_src = _root_context(
                conn,
                tenant_id,
                path=f"signals/{uuid7()}",
                title="Discount Pressure",
            )
            crm.link_context_entity(
                conn,
                tenant_id=tenant_id,
                source_context_id=signal_src,
                entity_context_id=account_id,
                entity_kind="account",
                link_kind="pricing_signal",
                confidence=0.9,
                note="asked for 20% off",
                created_by="test",
            )
            guidance_id = _root_context(
                conn,
                tenant_id,
                path="sales/pricing-packaging",
                title="Pricing & Packaging",
            )

            report = reports.pricing_insights(conn, tenant_id=tenant_id)

        totals = report["totals"]
        assert totals["closed_deal_count"] == 2
        assert totals["won_deal_count"] == 1
        assert totals["lost_deal_count"] == 1
        assert totals["win_rate_pct"] == 50.0
        assert totals["avg_won_deal_cents"] == 100_00
        assert totals["avg_lost_deal_cents"] == 50_00
        assert totals["avg_open_deal_cents"] == 75_00
        assert totals["signal_count"] == 1
        assert report["signals"][0]["entity_name"] == "Pricing Co"
        assert report["guidance_context"] == {
            "context_id": str(guidance_id),
            "title": "Pricing & Packaging",
            "path": "sales/pricing-packaging",
        }


def test_reports_api_empty_tenant_and_rls() -> None:
    with _isolated_tenant() as (tenant_id, slug):
        other = uuid7()
        other_slug = f"reports-other-{str(other)[:8]}"
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "insert into tenants (id, slug, name) values (%s, %s, %s)",
                    (other, other_slug, "Other Reports"),
                )
        try:
            client = TestClient(create_app())
            empty_headers = {"X-Tenant-Slug": slug}
            for path in (
                "/v1/reports/pipeline-forecast",
                "/v1/reports/upcoming-renewals",
                "/v1/reports/revenue-impact",
                "/v1/reports/account-health",
                "/v1/reports/pricing-insights",
            ):
                resp = client.get(path, headers=empty_headers)
                assert resp.status_code == 200, path

            pipeline = client.get("/v1/reports/pipeline-forecast", headers=empty_headers).json()
            assert pipeline["totals"]["open_deal_count"] == 0
            assert pipeline["slipped_deals"] == []
            renewals = client.get("/v1/reports/upcoming-renewals", headers=empty_headers).json()
            assert renewals["totals"]["customer_count"] == 0
            revenue = client.get("/v1/reports/revenue-impact", headers=empty_headers).json()
            assert revenue["totals"]["source_count"] == 0
            health = client.get("/v1/reports/account-health", headers=empty_headers).json()
            assert health["totals"]["account_count"] == 0
            pricing = client.get("/v1/reports/pricing-insights", headers=empty_headers).json()
            assert pricing["totals"]["closed_deal_count"] == 0

            with db.connect(tenant_id=tenant_id) as conn:
                account_id = crm.create_account(
                    conn,
                    tenant_id=tenant_id,
                    data={"commercial": {"name": "Secret Account", "arr_cents": 1_00}},
                )

            other_headers = {"X-Tenant-Slug": other_slug}
            other_health = client.get("/v1/reports/account-health", headers=other_headers).json()
            assert other_health["totals"]["account_count"] == 0
            assert all(
                a["account_context_id"] != str(account_id) for a in other_health["accounts"]
            )
        finally:
            with db.connect(admin=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("delete from tenants where id = %s", (other,))