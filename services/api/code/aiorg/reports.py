"""Deterministic CRM report rollups."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from aiorg import blobs, crm
from aiorg.auth import AuthContext
from aiorg.jsonutil import jsonable


def require_report_permission(conn, *, auth: AuthContext, report_slug: str) -> None:
    if report_slug in {"pipeline-forecast", "pricing-insights"}:
        crm.require_crm_permission(conn, auth=auth, collection="opportunities", required="view")
        return
    if report_slug in {"upcoming-renewals", "account-health"}:
        crm.require_crm_permission(conn, auth=auth, collection="accounts", required="view")
        return
    if report_slug == "revenue-impact":
        crm.require_crm_permission(conn, auth=auth, collection="accounts", required="view")
        crm.require_crm_permission(conn, auth=auth, collection="opportunities", required="view")
        return
    raise ValueError(f"unknown report slug: {report_slug}")


def _weighted_pipeline_cents(amount_cents: int, probability_pct: int) -> int:
    return (int(amount_cents) * int(probability_pct)) // 100


def _owner_label(owner: str | None) -> str:
    if owner is None:
        return "Unassigned"
    trimmed = owner.strip()
    return trimmed if trimmed else "Unassigned"


def _close_date_from_blob_sha(tenant_id: UUID, blob_sha256: str) -> date | None:
    try:
        raw = blobs.get_blob_bytes(tenant_id=tenant_id, sha256=blob_sha256).decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        commercial = data.get("commercial") or {}
        if not isinstance(commercial, dict):
            return None
        close_raw = commercial.get("close_date")
        if close_raw is None:
            return None
        if isinstance(close_raw, date):
            return close_raw
        if isinstance(close_raw, str) and close_raw.strip():
            return date.fromisoformat(close_raw.strip())
    except Exception:
        return None
    return None


def _period_label(close_date: date | None) -> str:
    if close_date is None:
        return "Unscheduled"
    return close_date.strftime("%Y-%m")


def _sort_period_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    scheduled = [r for r in rows if r["period"] != "Unscheduled"]
    unscheduled = [r for r in rows if r["period"] == "Unscheduled"]
    scheduled.sort(key=lambda r: r["period"])
    return scheduled + unscheduled


def pipeline_forecast(conn, *, tenant_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select
              o.context_id as opportunity_context_id,
              o.name,
              o.stage,
              o.amount_cents,
              o.probability_pct,
              o.close_date,
              o.owner,
              o.blockers,
              o.next_step,
              a.name as account_name
            from crm_opportunities o
            join crm_accounts a
              on a.tenant_id = o.tenant_id
             and a.context_id = o.account_context_id
            where o.tenant_id = %s
              and not o.is_closed
            """,
            (tenant_id,),
        )
        deals = [dict(row) for row in cur.fetchall()]

    open_pipeline_cents = 0
    weighted_pipeline_cents = 0
    blocked_deal_count = 0

    stage_agg: dict[str, dict[str, int]] = {}
    period_agg: dict[str, dict[str, int]] = {}
    owner_agg: dict[str, dict[str, int]] = {}

    opp_ids_with_close: list[UUID] = []

    for deal in deals:
        amount = int(deal["amount_cents"] or 0)
        prob = int(deal["probability_pct"] or 0)
        weighted = _weighted_pipeline_cents(amount, prob)
        open_pipeline_cents += amount
        weighted_pipeline_cents += weighted

        blockers = (deal.get("blockers") or "").strip()
        if blockers:
            blocked_deal_count += 1

        stage = deal["stage"] or ""
        stage_bucket = stage_agg.setdefault(
            stage, {"deal_count": 0, "open_pipeline_cents": 0, "weighted_pipeline_cents": 0}
        )
        stage_bucket["deal_count"] += 1
        stage_bucket["open_pipeline_cents"] += amount
        stage_bucket["weighted_pipeline_cents"] += weighted

        period = _period_label(deal.get("close_date"))
        period_bucket = period_agg.setdefault(
            period, {"deal_count": 0, "open_pipeline_cents": 0, "weighted_pipeline_cents": 0}
        )
        period_bucket["deal_count"] += 1
        period_bucket["open_pipeline_cents"] += amount
        period_bucket["weighted_pipeline_cents"] += weighted

        owner = _owner_label(deal.get("owner"))
        owner_bucket = owner_agg.setdefault(
            owner, {"deal_count": 0, "open_pipeline_cents": 0, "weighted_pipeline_cents": 0}
        )
        owner_bucket["deal_count"] += 1
        owner_bucket["open_pipeline_cents"] += amount
        owner_bucket["weighted_pipeline_cents"] += weighted

        if deal.get("close_date") is not None:
            opp_ids_with_close.append(deal["opportunity_context_id"])

    by_stage = [
        {"stage": stage, **metrics}
        for stage, metrics in sorted(
            stage_agg.items(),
            key=lambda item: (-item[1]["weighted_pipeline_cents"], item[0]),
        )
    ]

    by_period = _sort_period_rows(
        [{"period": period, **metrics} for period, metrics in period_agg.items()]
    )

    by_owner = [
        {"owner": owner, **metrics}
        for owner, metrics in sorted(
            owner_agg.items(),
            key=lambda item: (-item[1]["weighted_pipeline_cents"], item[0]),
        )
    ]

    risk_callouts: list[dict[str, Any]] = []
    for deal in sorted(deals, key=lambda d: (-int(d["amount_cents"] or 0), d["name"] or "")):
        blockers = (deal.get("blockers") or "").strip()
        if not blockers:
            continue
        close_date = deal.get("close_date")
        risk_callouts.append(
            {
                "opportunity_context_id": str(deal["opportunity_context_id"]),
                "name": deal["name"],
                "account_name": deal["account_name"],
                "stage": deal["stage"],
                "amount_cents": int(deal["amount_cents"] or 0),
                "close_date": close_date.isoformat() if close_date else None,
                "blockers": blockers,
                "next_step": deal.get("next_step") or "",
            }
        )

    slipped_deals: list[dict[str, Any]] = []
    if opp_ids_with_close:
        with conn.cursor() as cur:
            cur.execute(
                """
                select context_id, version_num, blob_sha256
                from (
                  select
                    cv.context_id,
                    cv.version_num,
                    cv.blob_sha256,
                    row_number() over (
                      partition by cv.context_id
                      order by cv.version_num desc
                    ) as rn
                  from context_versions cv
                  where cv.tenant_id = %s
                    and cv.context_id = any(%s::uuid[])
                ) ranked
                where ranked.rn <= 2
                order by context_id, version_num desc
                """,
                (tenant_id, opp_ids_with_close),
            )
            version_rows = cur.fetchall()

        versions_by_opp: dict[UUID, list[dict[str, Any]]] = {}
        for row in version_rows:
            cid = row["context_id"]
            versions_by_opp.setdefault(cid, []).append(dict(row))

        deal_by_id = {d["opportunity_context_id"]: d for d in deals}
        for opp_id, versions in versions_by_opp.items():
            if len(versions) < 2:
                continue
            current_close = deal_by_id[opp_id].get("close_date")
            if current_close is None:
                continue
            previous_sha = versions[1]["blob_sha256"]
            previous_close = _close_date_from_blob_sha(tenant_id, previous_sha)
            if previous_close is None or current_close <= previous_close:
                continue
            slip_days = (current_close - previous_close).days
            deal = deal_by_id[opp_id]
            owner_raw = deal.get("owner")
            slipped_deals.append(
                {
                    "opportunity_context_id": str(opp_id),
                    "name": deal["name"],
                    "account_name": deal["account_name"],
                    "owner": owner_raw if owner_raw and owner_raw.strip() else None,
                    "previous_close_date": previous_close.isoformat(),
                    "current_close_date": current_close.isoformat(),
                    "slip_days": slip_days,
                    "amount_cents": int(deal["amount_cents"] or 0),
                }
            )

    slipped_deals.sort(
        key=lambda item: (-item["slip_days"], -item["amount_cents"], item["name"])
    )

    return {
        "totals": {
            "open_pipeline_cents": open_pipeline_cents,
            "weighted_pipeline_cents": weighted_pipeline_cents,
            "open_deal_count": len(deals),
            "slipped_deal_count": len(slipped_deals),
            "blocked_deal_count": blocked_deal_count,
        },
        "by_stage": by_stage,
        "by_period": by_period,
        "by_owner": by_owner,
        "slipped_deals": slipped_deals,
        "risk_callouts": risk_callouts,
    }


def _renewal_bucket(days_until_renewal: int | None) -> str:
    if days_until_renewal is None:
        return "unscheduled"
    if days_until_renewal < 0:
        return "overdue"
    if days_until_renewal <= 30:
        return "0_30"
    if days_until_renewal <= 60:
        return "31_60"
    if days_until_renewal <= 90:
        return "61_90"
    return "90_plus"


def upcoming_renewals(conn, *, tenant_id: UUID) -> dict[str, Any]:
    today = date.today()

    with conn.cursor() as cur:
        cur.execute(
            """
            select
              a.context_id as account_context_id,
              a.name,
              a.owner,
              a.renewal_date,
              a.arr_cents,
              a.health_score,
              a.relationship_status
            from crm_accounts a
            where a.tenant_id = %s
              and a.lifecycle_stage = 'customer'
            order by a.renewal_date asc nulls last, a.arr_cents desc
            """,
            (tenant_id,),
        )
        customers = [dict(row) for row in cur.fetchall()]

        cur.execute(
            """
            select
              o.account_context_id,
              coalesce(sum(o.amount_cents), 0)::bigint as expansion_pipeline_cents,
              count(*)::int as expansion_opportunity_count
            from crm_opportunities o
            where o.tenant_id = %s
              and not o.is_closed
            group by o.account_context_id
            """,
            (tenant_id,),
        )
        expansion_by_account = {
            row["account_context_id"]: {
                "expansion_pipeline_cents": int(row["expansion_pipeline_cents"] or 0),
                "expansion_opportunity_count": int(row["expansion_opportunity_count"] or 0),
            }
            for row in cur.fetchall()
        }

        cur.execute(
            """
            select
              cel.entity_context_id as account_context_id,
              c.id as context_id,
              c.title,
              c.path
            from context_entity_links cel
            join contexts c
              on c.tenant_id = cel.tenant_id
             and c.id = cel.source_context_id
            where cel.tenant_id = %s
              and cel.entity_kind = 'account'
              and cel.link_kind not in ('pricing_signal', 'issue_account')
              and not c.is_archived
              and c.parent_context_id is null
            order by c.title, c.path
            """,
            (tenant_id,),
        )
        link_rows = cur.fetchall()

    gaps_by_account: dict[UUID, list[dict[str, Any]]] = {}
    for row in link_rows:
        account_id = row["account_context_id"]
        gaps_by_account.setdefault(account_id, []).append(
            {
                "context_id": str(row["context_id"]),
                "title": row["title"],
                "path": row["path"],
            }
        )

    buckets = {
        "overdue": 0,
        "0_30": 0,
        "31_60": 0,
        "61_90": 0,
        "90_plus": 0,
        "unscheduled": 0,
    }
    total_arr_cents = 0
    renewing_90d_count = 0
    renewing_90d_arr_cents = 0
    expansion_pipeline_cents_total = 0

    accounts_out: list[dict[str, Any]] = []
    for customer in customers:
        account_id = customer["account_context_id"]
        renewal_date = customer.get("renewal_date")
        days_until = (renewal_date - today).days if renewal_date else None
        bucket = _renewal_bucket(days_until)
        buckets[bucket] += 1

        arr_cents = int(customer["arr_cents"] or 0)
        total_arr_cents += arr_cents
        if bucket in {"overdue", "0_30", "31_60", "61_90"}:
            renewing_90d_count += 1
            renewing_90d_arr_cents += arr_cents

        expansion = expansion_by_account.get(
            account_id,
            {"expansion_pipeline_cents": 0, "expansion_opportunity_count": 0},
        )
        expansion_pipeline_cents_total += expansion["expansion_pipeline_cents"]

        owner = customer.get("owner")
        accounts_out.append(
            {
                "account_context_id": str(account_id),
                "name": customer["name"],
                "owner": owner if owner and str(owner).strip() else None,
                "renewal_date": renewal_date.isoformat() if renewal_date else None,
                "days_until_renewal": days_until,
                "bucket": bucket,
                "arr_cents": arr_cents,
                "health_score": customer.get("health_score"),
                "relationship_status": customer.get("relationship_status") or "",
                "expansion_pipeline_cents": expansion["expansion_pipeline_cents"],
                "expansion_opportunity_count": expansion["expansion_opportunity_count"],
                "linked_gaps_and_pains": gaps_by_account.get(account_id, []),
            }
        )

    return {
        "totals": {
            "customer_count": len(customers),
            "total_arr_cents": total_arr_cents,
            "renewing_90d_count": renewing_90d_count,
            "renewing_90d_arr_cents": renewing_90d_arr_cents,
            "expansion_pipeline_cents": expansion_pipeline_cents_total,
        },
        "buckets": buckets,
        "accounts": accounts_out,
    }


def revenue_impact_summary(conn, *, tenant_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            with sources as (
              select distinct cel.source_context_id
              from context_entity_links cel
              where cel.tenant_id = %s
                and cel.link_kind not in ('pricing_signal', 'issue_account')
            ),
            direct_account_links as (
              select distinct s.source_context_id, cel.entity_context_id as account_context_id
              from sources s
              join context_entity_links cel
                on cel.tenant_id = %s
               and cel.source_context_id = s.source_context_id
               and cel.entity_kind = 'account'
               and cel.link_kind not in ('pricing_signal', 'issue_account')
            ),
            direct_opportunity_links as (
              select distinct s.source_context_id, cel.entity_context_id as opportunity_context_id
              from sources s
              join context_entity_links cel
                on cel.tenant_id = %s
               and cel.source_context_id = s.source_context_id
               and cel.entity_kind = 'opportunity'
               and cel.link_kind not in ('pricing_signal', 'issue_account')
            ),
            distinct_accounts as (
              select dal.source_context_id, a.context_id,
                     case
                       when a.lifecycle_stage = 'customer' or a.arr_cents > 0 then a.arr_cents
                       else 0
                     end as arr_cents
              from direct_account_links dal
              join crm_accounts a
                on a.tenant_id = %s
               and a.context_id = dal.account_context_id
            ),
            linked_open_opps as (
              select distinct dal.source_context_id, o.context_id as opportunity_context_id,
                     o.amount_cents, o.probability_pct
              from direct_account_links dal
              join crm_opportunities o
                on o.tenant_id = %s
               and o.account_context_id = dal.account_context_id
               and not o.is_closed
              union
              select distinct dol.source_context_id, o.context_id as opportunity_context_id,
                     o.amount_cents, o.probability_pct
              from direct_opportunity_links dol
              join crm_opportunities o
                on o.tenant_id = %s
               and o.context_id = dol.opportunity_context_id
               and not o.is_closed
            ),
            arr_totals as (
              select source_context_id,
                     coalesce(sum(arr_cents), 0)::bigint as arr_at_risk_cents,
                     count(distinct context_id)::int as account_count,
                     array_agg(distinct context_id) as account_ids
              from distinct_accounts
              group by source_context_id
            ),
            pipeline_totals as (
              select source_context_id,
                     coalesce(sum(amount_cents), 0)::bigint as open_pipeline_cents,
                     coalesce(sum((amount_cents * probability_pct) / 100), 0)::bigint
                       as weighted_pipeline_cents,
                     count(distinct opportunity_context_id)::int as opportunity_count,
                     array_agg(distinct opportunity_context_id) as opportunity_ids
              from linked_open_opps
              group by source_context_id
            )
            select
              s.source_context_id,
              c.title as source_title,
              c.path as source_path,
              coalesce(arr.arr_at_risk_cents, 0) as arr_at_risk_cents,
              coalesce(p.open_pipeline_cents, 0) as open_pipeline_cents,
              coalesce(p.weighted_pipeline_cents, 0) as weighted_pipeline_cents,
              coalesce(arr.account_count, 0) as account_count,
              coalesce(p.opportunity_count, 0) as opportunity_count,
              coalesce(arr.account_ids, '{}') as account_ids,
              coalesce(p.opportunity_ids, '{}') as opportunity_ids
            from sources s
            join contexts c
              on c.tenant_id = %s and c.id = s.source_context_id
            left join arr_totals arr on arr.source_context_id = s.source_context_id
            left join pipeline_totals p on p.source_context_id = s.source_context_id
            order by (
              coalesce(arr.arr_at_risk_cents, 0) + coalesce(p.weighted_pipeline_cents, 0)
            ) desc, s.source_context_id
            """,
            (
                tenant_id,
                tenant_id,
                tenant_id,
                tenant_id,
                tenant_id,
                tenant_id,
                tenant_id,
            ),
        )
        rows = cur.fetchall()

    items: list[dict[str, Any]] = []
    for row in rows:
        item = jsonable(dict(row))
        item["source_context_id"] = str(row["source_context_id"])
        item["account_ids"] = [str(x) for x in (row["account_ids"] or [])]
        item["opportunity_ids"] = [str(x) for x in (row["opportunity_ids"] or [])]
        items.append(item)

    max_arr = max((int(i["arr_at_risk_cents"]) for i in items), default=0)
    max_open = max((int(i["open_pipeline_cents"]) for i in items), default=0)
    max_weighted = max((int(i["weighted_pipeline_cents"]) for i in items), default=0)

    return {
        "totals": {
            "source_count": len(items),
            "max_arr_at_risk_cents": max_arr,
            "max_open_pipeline_cents": max_open,
            "max_weighted_pipeline_cents": max_weighted,
        },
        "items": items,
    }


def _health_band(health_score: int | None) -> str:
    if health_score is None:
        return "unscored"
    if health_score >= 75:
        return "healthy"
    if health_score >= 50:
        return "watch"
    return "at_risk"


def account_health(conn, *, tenant_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select
              a.context_id as account_context_id,
              a.name,
              a.lifecycle_stage,
              a.owner,
              a.arr_cents,
              a.health_score,
              a.relationship_status,
              a.next_step,
              a.summary,
              coalesce(issue_counts.open_issue_count, 0)::int as open_issue_count
            from crm_accounts a
            left join lateral (
              select count(distinct cel.source_context_id)::int as open_issue_count
              from context_entity_links cel
              join contexts c
                on c.tenant_id = cel.tenant_id
               and c.id = cel.source_context_id
              where cel.tenant_id = a.tenant_id
                and cel.entity_kind = 'account'
                and cel.entity_context_id = a.context_id
                and cel.link_kind = 'issue_account'
                and not c.is_archived
            ) issue_counts on true
            where a.tenant_id = %s
            order by a.health_score asc nulls last, a.arr_cents desc
            """,
            (tenant_id,),
        )
        rows = [dict(row) for row in cur.fetchall()]

        cur.execute(
            """
            select count(distinct cel.source_context_id)::int as open_issue_count
            from context_entity_links cel
            join contexts c
              on c.tenant_id = cel.tenant_id
             and c.id = cel.source_context_id
            where cel.tenant_id = %s
              and cel.entity_kind = 'account'
              and cel.link_kind = 'issue_account'
              and not c.is_archived
            """,
            (tenant_id,),
        )
        tenant_issue_row = cur.fetchone()

    healthy_count = watch_count = at_risk_count = unscored_count = 0
    accounts_out: list[dict[str, Any]] = []
    for row in rows:
        health_score = row.get("health_score")
        band = _health_band(health_score)
        if band == "healthy":
            healthy_count += 1
        elif band == "watch":
            watch_count += 1
        elif band == "at_risk":
            at_risk_count += 1
        else:
            unscored_count += 1

        owner = row.get("owner")
        accounts_out.append(
            {
                "account_context_id": str(row["account_context_id"]),
                "name": row["name"],
                "lifecycle_stage": row["lifecycle_stage"],
                "owner": owner if owner and str(owner).strip() else None,
                "arr_cents": int(row["arr_cents"] or 0),
                "health_score": health_score,
                "health_band": band,
                "relationship_status": row.get("relationship_status") or "",
                "open_issue_count": int(row.get("open_issue_count") or 0),
                "next_step": row.get("next_step") or "",
                "summary": row.get("summary") or "",
            }
        )

    return {
        "totals": {
            "account_count": len(rows),
            "healthy_count": healthy_count,
            "watch_count": watch_count,
            "at_risk_count": at_risk_count,
            "unscored_count": unscored_count,
            "open_issue_count": int((tenant_issue_row or {}).get("open_issue_count") or 0),
        },
        "accounts": accounts_out,
    }


def pricing_insights(conn, *, tenant_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select
              is_closed,
              is_won,
              amount_cents,
              stage
            from crm_opportunities
            where tenant_id = %s
            """,
            (tenant_id,),
        )
        opps = cur.fetchall()

        cur.execute(
            """
            select
              cel.id as link_id,
              cel.source_context_id,
              src.title as source_title,
              cel.entity_context_id,
              cel.entity_kind,
              cel.confidence,
              cel.note,
              cel.created_at,
              coalesce(a.name, o.name, '') as entity_name
            from context_entity_links cel
            join contexts src
              on src.tenant_id = cel.tenant_id
             and src.id = cel.source_context_id
            left join crm_accounts a
              on cel.entity_kind = 'account'
             and a.tenant_id = cel.tenant_id
             and a.context_id = cel.entity_context_id
            left join crm_opportunities o
              on cel.entity_kind = 'opportunity'
             and o.tenant_id = cel.tenant_id
             and o.context_id = cel.entity_context_id
            where cel.tenant_id = %s
              and cel.link_kind = 'pricing_signal'
            order by cel.confidence desc nulls last, cel.created_at desc
            """,
            (tenant_id,),
        )
        signal_rows = cur.fetchall()

        cur.execute(
            """
            select id, title, path
            from contexts
            where tenant_id = %s
              and path = 'sales/pricing-packaging'
            limit 1
            """,
            (tenant_id,),
        )
        guidance_row = cur.fetchone()

    closed_deal_count = won_deal_count = lost_deal_count = 0
    won_amounts: list[int] = []
    lost_amounts: list[int] = []
    open_amounts: list[int] = []
    stage_agg: dict[str, dict[str, int]] = {}

    for row in opps:
        amount = int(row["amount_cents"] or 0)
        stage = row["stage"] or ""
        bucket = stage_agg.setdefault(
            stage, {"deal_count": 0, "total_amount_cents": 0, "avg_amount_cents": 0}
        )
        bucket["deal_count"] += 1
        bucket["total_amount_cents"] += amount

        if row["is_closed"]:
            closed_deal_count += 1
            if row["is_won"]:
                won_deal_count += 1
                won_amounts.append(amount)
            else:
                lost_deal_count += 1
                lost_amounts.append(amount)
        else:
            open_amounts.append(amount)

    by_stage: list[dict[str, Any]] = []
    for stage, metrics in sorted(
        stage_agg.items(),
        key=lambda item: (-item[1]["total_amount_cents"], item[0]),
    ):
        deal_count = metrics["deal_count"]
        total_amount = metrics["total_amount_cents"]
        by_stage.append(
            {
                "stage": stage,
                "deal_count": deal_count,
                "total_amount_cents": total_amount,
                "avg_amount_cents": total_amount // deal_count if deal_count else 0,
            }
        )

    win_rate_pct = (
        round(won_deal_count / closed_deal_count * 100, 1) if closed_deal_count else None
    )

    signals: list[dict[str, Any]] = []
    for row in signal_rows:
        item = jsonable(dict(row))
        item["link_id"] = str(row["link_id"])
        item["source_context_id"] = str(row["source_context_id"])
        item["entity_context_id"] = str(row["entity_context_id"])
        signals.append(item)

    guidance_context = None
    if guidance_row:
        guidance_context = {
            "context_id": str(guidance_row["id"]),
            "title": guidance_row["title"],
            "path": guidance_row["path"],
        }

    return {
        "totals": {
            "closed_deal_count": closed_deal_count,
            "won_deal_count": won_deal_count,
            "lost_deal_count": lost_deal_count,
            "win_rate_pct": win_rate_pct,
            "avg_won_deal_cents": sum(won_amounts) // len(won_amounts) if won_amounts else 0,
            "avg_lost_deal_cents": sum(lost_amounts) // len(lost_amounts) if lost_amounts else 0,
            "avg_open_deal_cents": sum(open_amounts) // len(open_amounts) if open_amounts else 0,
            "signal_count": len(signals),
        },
        "by_stage": by_stage,
        "signals": signals,
        "guidance_context": guidance_context,
    }