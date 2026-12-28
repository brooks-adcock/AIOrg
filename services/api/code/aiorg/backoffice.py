"""Ception Labs backoffice control-plane domain operations."""

from __future__ import annotations

import calendar
import json
import logging
import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import psycopg.errors

from aiorg import auth0_mgmt, blobs, db, metering, secrets
from aiorg.backoffice_auth import BackofficeStaffContext
from aiorg.blueprints import list_blueprints, load_blueprint, materialize_starter_graph
from aiorg.security_audit import emit_security_audit
from aiorg.uuid7 import uuid7

logger = logging.getLogger(__name__)
_security_audit_log = logging.getLogger("aiorg.security_audit")

_AWS_ACCOUNT_ID = os.environ.get("AWS_ACCOUNT_ID", "371544405947")
_AWS_BUDGET_NAME = "aiorg-prod-monthly"
_AWS_MONTHLY_BUDGET_USD = 50.0
_AWS_PROJECT_TAG_KEY = "Project"
_AWS_PROJECT_TAG_VALUE = "aiorg"
_TENANT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


def _require_reason(reason: str | None) -> str:
    normalized = (reason or "").strip()
    if not normalized:
        raise ValueError("A non-empty reason is required for all backoffice mutations")
    return normalized


def _normalize_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _normalize_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_value(v) for v in value]
    return value


def _row_to_dict(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return _normalize_value(dict(row))


def _jsonb_result(value: Any) -> Any:
    if value is None:
        return None
    return _normalize_value(value)


def _call_jsonb(conn, sql: str, params: tuple[Any, ...] = ()) -> Any:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    if not row:
        return None
    first_key = next(iter(row))
    return _jsonb_result(row[first_key])


def _metered_aws_cogs_usd(overview: dict[str, Any]) -> float:
    total = 0.0
    for item in overview.get("cogs_by_provider") or []:
        if (item.get("provider") or "").lower() == "aws":
            total += float(item.get("raw_cost_usd") or 0)
    return round(total, 6)


def _aws_cost_explorer_enabled() -> bool:
    if os.environ.get("AWS_COST_EXPLORER_ENABLED", "").strip() == "1":
        return True
    endpoint = (os.environ.get("S3_ENDPOINT_URL") or "").strip().lower()
    if endpoint and any(
        token in endpoint for token in ("minio", "localhost", "127.0.0.1")
    ):
        return False
    access_key = os.environ.get("AWS_ACCESS_KEY_ID", "minioadmin").strip()
    secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY", "minioadmin").strip()
    if access_key in {"", "minioadmin"} or secret_key in {"", "minioadmin"}:
        return False
    return True


def _month_forecast_from_mtd(mtd_spend_usd: float, *, today: date | None = None) -> float:
    ref = today or date.today()
    day_of_month = ref.day
    days_in_month = calendar.monthrange(ref.year, ref.month)[1]
    if day_of_month <= 0:
        return 0.0
    return round((mtd_spend_usd / day_of_month) * days_in_month, 6)


def _parse_s3_uri(uri: str) -> tuple[str, str] | None:
    parsed = urlparse(uri)
    if parsed.scheme != "s3" or not parsed.netloc or not parsed.path.lstrip("/"):
        return None
    bucket = parsed.netloc
    key = parsed.path.lstrip("/")
    return bucket, key


def record_audit_event(
    conn,
    *,
    staff: BackofficeStaffContext,
    action: str,
    reason: str,
    target_tenant_id: UUID | None = None,
    resource_id: str | None = None,
    before_state: dict[str, Any] | None = None,
    after_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    audited_reason = _require_reason(reason)
    audit_row = _call_jsonb(
        conn,
        """
        select backoffice_insert_audit_log(
          %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s
        ) as audit_entry
        """,
        (
            None,
            staff.email,
            action,
            target_tenant_id,
            resource_id,
            audited_reason,
            db.jsonb(_normalize_value(before_state or {})),
            db.jsonb(_normalize_value(after_state or {})),
            staff.ip_address,
            staff.request_id,
        ),
    )
    payload = {
        "log_group": "aiorg-prod-security-audit",
        "actor_id": staff.email,
        "action": action,
        "target_tenant_id": str(target_tenant_id) if target_tenant_id else None,
        "resource_id": resource_id,
        "reason": audited_reason,
        "request_id": staff.request_id,
        "ip_address": staff.ip_address,
    }
    _security_audit_log.info(json.dumps(payload, sort_keys=True))
    emit_security_audit(
        f"backoffice.{action}",
        tenant_id=target_tenant_id,
        actor_id=staff.email,
        ip_address=staff.ip_address,
        outcome="success",
        detail={
            "resource_id": resource_id,
            "reason": audited_reason,
            "request_id": staff.request_id,
        },
    )
    return audit_row or {}


def get_aws_billing_insight(*, days: int = 30) -> dict[str, Any]:
    period_days = max(int(days), 1)
    base: dict[str, Any] = {
        "source": "local_estimate",
        "project_tag": f"{_AWS_PROJECT_TAG_KEY}={_AWS_PROJECT_TAG_VALUE}",
        "budget_name": _AWS_BUDGET_NAME,
        "monthly_budget_usd": _AWS_MONTHLY_BUDGET_USD,
        "mtd_spend_usd": 0.0,
        "forecasted_month_end_usd": 0.0,
        "budget_utilization_pct": 0.0,
        "period_days": period_days,
        "services": [],
        "note": "Local/dev estimate; AWS Cost Explorer not configured",
    }

    if not _aws_cost_explorer_enabled():
        return base

    try:
        import boto3
    except ImportError:
        base["note"] = "boto3 unavailable for AWS Cost Explorer"
        return base

    region = os.environ.get("AWS_REGION", os.environ.get("S3_REGION", "us-east-1"))
    mtd_spend = 0.0
    services: list[dict[str, Any]] = []
    forecasted = 0.0
    note: str | None = None

    try:
        ce = boto3.client("ce", region_name=region)
        today = date.today()
        start = today.replace(day=1).isoformat()
        end = today.isoformat()
        tag_filter = {
            "Tags": {
                "Key": _AWS_PROJECT_TAG_KEY,
                "Values": [_AWS_PROJECT_TAG_VALUE],
            }
        }
        resp = ce.get_cost_and_usage(
            TimePeriod={"Start": start, "End": end},
            Granularity="MONTHLY",
            Metrics=["UnblendedCost"],
            Filter=tag_filter,
            GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
        )
        for result in resp.get("ResultsByTime") or []:
            for group in result.get("Groups") or []:
                amount = float(group["Metrics"]["UnblendedCost"]["Amount"])
                service_name = group["Keys"][0] if group.get("Keys") else "Unknown"
                mtd_spend += amount
                if amount > 0:
                    services.append({"service": service_name, "cost_usd": round(amount, 6)})
        services.sort(key=lambda item: item["cost_usd"], reverse=True)
        mtd_spend = round(mtd_spend, 6)
        forecasted = _month_forecast_from_mtd(mtd_spend)
    except Exception as exc:  # noqa: BLE001 — graceful AWS API fallback
        note = f"Cost Explorer unavailable: {exc}"
        mtd_spend = 0.0
        services = []

    try:
        budgets = boto3.client("budgets", region_name=region)
        budget_resp = budgets.describe_budget(
            AccountId=_AWS_ACCOUNT_ID,
            BudgetName=_AWS_BUDGET_NAME,
        )
        budget = budget_resp.get("Budget") or {}
        limit_amount = budget.get("BudgetLimit", {}).get("Amount")
        if limit_amount is not None:
            base["monthly_budget_usd"] = float(limit_amount)
        calculated = (budget_resp.get("CalculatedSpend") or {}).get("ActualSpend", {})
        if calculated.get("Amount") is not None:
            mtd_spend = round(float(calculated["Amount"]), 6)
        forecast_block = budget_resp.get("CalculatedSpend", {}).get("ForecastedSpend")
        if isinstance(forecast_block, dict) and forecast_block.get("Amount") is not None:
            forecasted = round(float(forecast_block["Amount"]), 6)
        elif mtd_spend > 0:
            forecasted = _month_forecast_from_mtd(mtd_spend)
    except Exception as exc:  # noqa: BLE001
        if note is None:
            note = f"Budgets API unavailable: {exc}"
        if forecasted <= 0 and mtd_spend > 0:
            forecasted = _month_forecast_from_mtd(mtd_spend)

    monthly_budget = float(base["monthly_budget_usd"])
    utilization = (
        round((mtd_spend / monthly_budget) * 100.0, 4) if monthly_budget > 0 else 0.0
    )

    return {
        "source": "aws_cost_explorer",
        "project_tag": f"{_AWS_PROJECT_TAG_KEY}={_AWS_PROJECT_TAG_VALUE}",
        "budget_name": _AWS_BUDGET_NAME,
        "monthly_budget_usd": monthly_budget,
        "mtd_spend_usd": mtd_spend,
        "forecasted_month_end_usd": forecasted,
        "budget_utilization_pct": utilization,
        "period_days": period_days,
        "services": services,
        "note": note,
    }


def get_platform_overview(conn, *, days: int = 30) -> dict[str, Any]:
    overview = _call_jsonb(
        conn,
        "select backoffice_platform_overview(%s) as overview",
        (days,),
    )
    if not isinstance(overview, dict):
        overview = {}

    aws_billing = get_aws_billing_insight(days=days)
    metered_aws_cogs = _metered_aws_cogs_usd(overview)
    unallocated_aws_overhead_usd = max(
        0.0,
        round(float(aws_billing["mtd_spend_usd"]) - metered_aws_cogs, 6),
    )
    gross_profit_usd = float(overview.get("gross_profit_usd") or 0)
    earned_revenue_usd = float(overview.get("earned_revenue_usd") or 0)
    net_margin_usd = round(gross_profit_usd - unallocated_aws_overhead_usd, 6)
    net_margin_pct = (
        round((net_margin_usd / earned_revenue_usd) * 100.0, 4)
        if earned_revenue_usd > 0
        else None
    )

    return {
        **overview,
        "aws_billing": aws_billing,
        "metered_aws_cogs_usd": metered_aws_cogs,
        "unallocated_aws_overhead_usd": unallocated_aws_overhead_usd,
        "net_margin_usd": net_margin_usd,
        "net_margin_pct": net_margin_pct,
    }


def list_provider_rates(conn) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from provider_base_costs
            order by provider, meter_key
            """
        )
        rows = cur.fetchall()
    return [_row_to_dict(row) for row in rows]  # type: ignore[misc]


def update_provider_rate(
    conn,
    *,
    staff: BackofficeStaffContext,
    meter_key: str,
    raw_unit_cost_usd: Decimal | float,
    reason: str,
) -> dict[str, Any]:
    audited_reason = _require_reason(reason)
    cost = Decimal(str(raw_unit_cost_usd))
    if cost < 0:
        raise ValueError("raw_unit_cost_usd must be >= 0")

    with conn.cursor() as cur:
        cur.execute(
            "select * from provider_base_costs where meter_key = %s",
            (meter_key,),
        )
        before_row = cur.fetchone()
    if not before_row:
        raise LookupError(f"provider rate not found: {meter_key}")
    before_state = _row_to_dict(before_row)

    after_row = _call_jsonb(
        conn,
        "select backoffice_update_provider_base_cost(%s, %s, %s) as rate_row",
        (meter_key, cost, "manual"),
    )
    if not after_row:
        raise LookupError(f"provider rate not found: {meter_key}")

    metering.invalidate_rate_cache()
    after_state = _jsonb_result(after_row)
    record_audit_event(
        conn,
        staff=staff,
        action="rate.update",
        reason=audited_reason,
        resource_id=meter_key,
        before_state=before_state,
        after_state=after_state if isinstance(after_state, dict) else {"rate": after_state},
    )
    return after_state if isinstance(after_state, dict) else {}


def sync_provider_rates(
    conn,
    *,
    staff: BackofficeStaffContext,
    reason: str | None = None,
) -> dict[str, Any]:
    audited_reason = (reason or "").strip() or "Scheduled/manual provider base-cost catalog sync"
    count = 0
    for row in metering.DEFAULT_PROVIDER_BASE_COSTS.values():
        _call_jsonb(
            conn,
            """
            select backoffice_upsert_provider_base_cost(
              %s, %s, %s, %s, %s, %s, %s, %s
            ) as rate_row
            """,
            (
                row["meter_key"],
                row["provider"],
                row["meter_kind"],
                row["unit"],
                row["display_unit"],
                row["display_multiplier"],
                row["raw_unit_cost_usd"],
                "sync",
            ),
        )
        count += 1

    metering.invalidate_rate_cache()
    record_audit_event(
        conn,
        staff=staff,
        action="rate.sync",
        reason=audited_reason,
        after_state={"synced_count": count},
    )
    return {"synced_count": count, "rates": list_provider_rates(conn)}


def get_margin_settings(conn) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select default_margin_pct, updated_at, updated_by
            from platform_billing_settings
            where id = true
            """
        )
        global_row = cur.fetchone()

    overrides = _call_jsonb(
        conn,
        "select backoffice_list_tenant_margin_overrides() as overrides",
    )
    global_settings = _row_to_dict(global_row) if global_row else {}
    return {
        "default_margin_pct": global_settings.get("default_margin_pct"),
        "updated_at": global_settings.get("updated_at"),
        "updated_by": global_settings.get("updated_by"),
        "tenant_margin_overrides": overrides if isinstance(overrides, list) else [],
    }


def update_global_margin(
    conn,
    *,
    staff: BackofficeStaffContext,
    default_margin_pct: Decimal | float,
    reason: str,
) -> dict[str, Any]:
    audited_reason = _require_reason(reason)
    margin = Decimal(str(default_margin_pct))
    if margin < 0 or margin >= 100:
        raise ValueError("default_margin_pct must be >= 0 and < 100")

    before_state = get_margin_settings(conn)
    after_row = _call_jsonb(
        conn,
        "select backoffice_update_default_margin(%s, %s) as settings_row",
        (margin, staff.email),
    )
    after_state = _jsonb_result(after_row)
    record_audit_event(
        conn,
        staff=staff,
        action="margin.update_global",
        reason=audited_reason,
        before_state={"default_margin_pct": before_state.get("default_margin_pct")},
        after_state=after_state if isinstance(after_state, dict) else {},
    )
    return get_margin_settings(conn)


def update_tenant_margin(
    conn,
    *,
    staff: BackofficeStaffContext,
    tenant_id: UUID,
    margin_pct: Decimal | float | None,
    reason: str,
) -> dict[str, Any]:
    audited_reason = _require_reason(reason)
    margin_param: Decimal | None = None
    if margin_pct is not None:
        margin_param = Decimal(str(margin_pct))
        if margin_param < 0 or margin_param >= 100:
            raise ValueError("margin_pct must be >= 0 and < 100 when set")

    before_detail = get_tenant_detail(conn, tenant_id=tenant_id)
    before_state = {
        "margin_pct": before_detail.get("margin_pct"),
        "effective_margin_pct": before_detail.get("effective_margin_pct"),
    }

    after_row = _call_jsonb(
        conn,
        "select backoffice_update_tenant_margin(%s, %s::numeric) as margin_row",
        (tenant_id, margin_param),
    )
    if not after_row:
        raise LookupError(f"tenant not found: {tenant_id}")

    after_state = _jsonb_result(after_row)
    record_audit_event(
        conn,
        staff=staff,
        action="margin.update_tenant",
        reason=audited_reason,
        target_tenant_id=tenant_id,
        before_state=before_state,
        after_state=after_state if isinstance(after_state, dict) else {},
    )
    return after_state if isinstance(after_state, dict) else {}


def list_tenants(conn) -> list[dict[str, Any]]:
    payload = _call_jsonb(conn, "select backoffice_list_tenants() as tenants")
    if isinstance(payload, list):
        return payload
    return []


def get_tenant_detail(conn, *, tenant_id: UUID) -> dict[str, Any]:
    detail = _call_jsonb(
        conn,
        "select backoffice_get_tenant_detail(%s) as tenant_detail",
        (tenant_id,),
    )
    if not detail:
        raise LookupError(f"tenant not found: {tenant_id}")
    return detail if isinstance(detail, dict) else {}


def adjust_tenant_tokens(
    conn,
    *,
    staff: BackofficeStaffContext,
    tenant_id: UUID,
    delta_tokens: Decimal | float,
    reason: str,
    description: str | None = None,
) -> dict[str, Any]:
    audited_reason = _require_reason(reason)
    delta = Decimal(str(delta_tokens))
    if delta == 0:
        raise ValueError("delta_tokens must be non-zero")

    before_detail = get_tenant_detail(conn, tenant_id=tenant_id)
    before_state = {"token_balance": before_detail.get("token_balance")}

    result = _call_jsonb(
        conn,
        """
        select backoffice_adjust_tenant_tokens(%s, %s, %s, %s, %s, %s::jsonb) as adjustment
        """,
        (
            tenant_id,
            None,
            delta,
            description or "",
            staff.email,
            db.jsonb({"reason": audited_reason}),
        ),
    )
    if not isinstance(result, dict):
        raise LookupError(f"tenant not found: {tenant_id}")

    record_audit_event(
        conn,
        staff=staff,
        action="tenant.adjust_tokens",
        reason=audited_reason,
        target_tenant_id=tenant_id,
        before_state=before_state,
        after_state=result,
    )
    return result


def flag_tenant_for_deletion(
    conn,
    *,
    staff: BackofficeStaffContext,
    tenant_id: UUID,
    reason: str,
    purge_days: int = 30,
) -> dict[str, Any]:
    audited_reason = _require_reason(reason)
    if purge_days < 0:
        raise ValueError("purge_days must be >= 0")

    before_detail = get_tenant_detail(conn, tenant_id=tenant_id)
    before_state = {
        "status": before_detail.get("status"),
        "flagged_for_deletion_at": before_detail.get("flagged_for_deletion_at"),
        "purge_scheduled_at": before_detail.get("purge_scheduled_at"),
    }

    result = _call_jsonb(
        conn,
        "select backoffice_flag_tenant_for_deletion(%s, %s) as flag_result",
        (tenant_id, purge_days),
    )
    if not isinstance(result, dict):
        raise LookupError(f"tenant not found: {tenant_id}")

    record_audit_event(
        conn,
        staff=staff,
        action="tenant.flag_deletion",
        reason=audited_reason,
        target_tenant_id=tenant_id,
        before_state=before_state,
        after_state=result,
    )
    return result


def restore_tenant(
    conn,
    *,
    staff: BackofficeStaffContext,
    tenant_id: UUID,
    reason: str,
) -> dict[str, Any]:
    audited_reason = _require_reason(reason)

    before_detail = get_tenant_detail(conn, tenant_id=tenant_id)
    status = before_detail.get("status")
    if status == "purged":
        raise ValueError("tenant is already purged and cannot be restored")
    if status != "flagged_for_deletion":
        raise ValueError("tenant is not flagged for deletion")

    before_state = {
        "status": before_detail.get("status"),
        "flagged_for_deletion_at": before_detail.get("flagged_for_deletion_at"),
        "purge_scheduled_at": before_detail.get("purge_scheduled_at"),
    }

    result = _call_jsonb(
        conn,
        "select backoffice_restore_tenant(%s) as restore_result",
        (tenant_id,),
    )
    if not result:
        raise ValueError("tenant could not be restored (not flagged for deletion)")

    record_audit_event(
        conn,
        staff=staff,
        action="tenant.restore",
        reason=audited_reason,
        target_tenant_id=tenant_id,
        before_state=before_state,
        after_state=result if isinstance(result, dict) else {},
    )
    return result if isinstance(result, dict) else {}


def _signup_settings_from_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "default_starter_tokens": float(row["default_starter_tokens"]),
        "allow_self_signup": bool(row["allow_self_signup"]),
        "available_blueprints": list_blueprints(),
        "updated_by": row["updated_by"],
        "updated_at": _normalize_value(row["updated_at"]),
    }


def get_signup_settings(conn) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select default_starter_tokens, allow_self_signup, updated_by, updated_at
            from backoffice_get_signup_settings()
            """
        )
        row = cur.fetchone()
    if not row:
        raise LookupError("signup settings not found")
    return _signup_settings_from_row(dict(row))


def update_signup_settings(
    conn,
    *,
    staff: BackofficeStaffContext,
    default_starter_tokens: float | Decimal | None = None,
    allow_self_signup: bool | None = None,
    reason: str,
) -> dict[str, Any]:
    audited_reason = _require_reason(reason)
    if default_starter_tokens is None and allow_self_signup is None:
        raise ValueError("at least one setting must be provided")
    if default_starter_tokens is not None and Decimal(str(default_starter_tokens)) < 0:
        raise ValueError("default_starter_tokens must be >= 0")

    before = get_signup_settings(conn)
    tokens_param: Decimal | None = None
    if default_starter_tokens is not None:
        tokens_param = Decimal(str(default_starter_tokens))

    with conn.cursor() as cur:
        cur.execute(
            """
            select default_starter_tokens, allow_self_signup, updated_by, updated_at
            from backoffice_update_signup_settings(%s, %s, %s)
            """,
            (tokens_param, allow_self_signup, staff.email),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError("signup settings could not be updated")

    if allow_self_signup is not None and bool(allow_self_signup) != bool(
        before["allow_self_signup"]
    ):
        auth0_mgmt.sync_self_signup_policy(allow_self_signup=bool(allow_self_signup))

    after = _signup_settings_from_row(dict(row))
    record_audit_event(
        conn,
        staff=staff,
        action="signup_settings.update",
        reason=audited_reason,
        before_state={
            "default_starter_tokens": before["default_starter_tokens"],
            "allow_self_signup": before["allow_self_signup"],
        },
        after_state={
            "default_starter_tokens": after["default_starter_tokens"],
            "allow_self_signup": after["allow_self_signup"],
        },
    )
    return after


def create_tenant(
    conn,
    *,
    staff: BackofficeStaffContext,
    name: str,
    slug: str,
    initial_tokens: float | Decimal | None = None,
    admin_email: str | None = None,
    blueprint_slug: str = "b2b_saas_default",
    reason: str,
) -> dict[str, Any]:
    audited_reason = _require_reason(reason)

    clean_name = name.strip()
    if not clean_name:
        raise ValueError("name must be non-empty")

    clean_slug = slug.strip().lower()
    if not _TENANT_SLUG_RE.match(clean_slug):
        raise ValueError(
            "slug must match ^[a-z0-9][a-z0-9-]{1,62}$ (lowercase letters, digits, hyphens)"
        )

    try:
        load_blueprint(blueprint_slug)
    except Exception as exc:
        raise ValueError(f"invalid blueprint_slug: {blueprint_slug}") from exc

    clean_admin_email = (admin_email or "").strip()
    if clean_admin_email and "@" not in clean_admin_email:
        raise ValueError("admin_email must contain @")

    if initial_tokens is not None:
        grant_amount = Decimal(str(initial_tokens))
    else:
        grant_amount = Decimal(str(get_signup_settings(conn)["default_starter_tokens"]))
    if grant_amount < 0:
        raise ValueError("initial_tokens must be >= 0")

    org = auth0_mgmt.ensure_organization(slug=clean_slug, display_name=clean_name)
    auth0_org_id = str(org["id"])
    tenant_id = uuid7()

    with conn.cursor() as cur:
        try:
            cur.execute(
                """
                select id, slug, name, status, auth0_org_id, token_balance, created_at
                from backoffice_create_tenant(%s, %s, %s, %s)
                """,
                (tenant_id, clean_slug, clean_name, auth0_org_id),
            )
            create_row = cur.fetchone()
        except psycopg.errors.UniqueViolation as exc:
            raise ValueError(f"tenant slug already exists: {clean_slug}") from exc
    if not create_row:
        raise ValueError(f"tenant could not be created: {clean_slug}")

    conn.commit()

    initial_invitation: dict[str, Any] | None = None
    final_balance = float(create_row["token_balance"])

    with db.connect(tenant_id=tenant_id) as tenant_conn:
        seed_result = materialize_starter_graph(
            tenant_conn,
            tenant_id=tenant_id,
            tenant_slug=clean_slug,
            blueprint_slug=blueprint_slug,
            initial_admin_user_id="dev-admin",
        )
        ledger_entry_id = uuid7()
        with tenant_conn.cursor() as cur:
            cur.execute(
                """
                select token_balance, ledger_entry_id
                from grant_tenant_starter_tokens(%s, %s, %s, %s, %s)
                """,
                (
                    tenant_id,
                    grant_amount,
                    ledger_entry_id,
                    staff.email,
                    f"Initial EA starter token grant ({int(grant_amount):,} AIOrg Tokens)",
                ),
            )
            grant_row = cur.fetchone()
        if grant_row:
            final_balance = float(grant_row["token_balance"])

        if clean_admin_email:
            admins_group_id = UUID(str(seed_result["admins_group_id"]))
            inv = auth0_mgmt.create_organization_invitation(
                auth0_org_id=auth0_org_id,
                inviter_name=staff.display_name or staff.email,
                invitee_email=clean_admin_email,
            )
            invitation_id = uuid7()
            with tenant_conn.cursor() as cur:
                cur.execute(
                    """
                    insert into tenant_invitations (
                      id, tenant_id, email, group_ids, auth0_invitation_id,
                      invite_url, invited_by, status
                    ) values (%s, %s, %s, %s, %s, %s, %s, 'pending')
                    """,
                    (
                        invitation_id,
                        tenant_id,
                        clean_admin_email,
                        [admins_group_id],
                        str(inv.get("id") or ""),
                        inv.get("invitation_url"),
                        staff.email,
                    ),
                )
            initial_invitation = {
                "invitation_id": str(invitation_id),
                "email": clean_admin_email,
                "invite_url": inv.get("invitation_url"),
            }

    result_summary = {
        "tenant_id": str(tenant_id),
        "slug": clean_slug,
        "name": clean_name,
        "auth0_org_id": auth0_org_id,
        "token_balance": final_balance,
        "blueprint_slug": blueprint_slug,
        "initial_invitation": initial_invitation,
    }
    record_audit_event(
        conn,
        staff=staff,
        action="tenant.create",
        reason=audited_reason,
        target_tenant_id=tenant_id,
        before_state={},
        after_state=result_summary,
    )
    return {
        "tenant_id": str(tenant_id),
        "id": str(tenant_id),
        "slug": clean_slug,
        "name": clean_name,
        "status": "active",
        "auth0_org_id": auth0_org_id,
        "token_balance": final_balance,
        "blueprint_slug": blueprint_slug,
        "initial_invitation": initial_invitation,
    }


def purge_tenant(
    conn,
    *,
    staff: BackofficeStaffContext,
    tenant_id: UUID,
    reason: str,
) -> dict[str, Any]:
    audited_reason = _require_reason(reason)
    before_detail = get_tenant_detail(conn, tenant_id=tenant_id)
    auth0_org_id = before_detail.get("auth0_org_id")
    before_state = _normalize_value(before_detail)

    artifacts = _call_jsonb(
        conn,
        "select backoffice_list_tenant_purge_artifacts(%s) as artifacts",
        (tenant_id,),
    )
    artifacts = artifacts if isinstance(artifacts, dict) else {}
    secret_refs = artifacts.get("secret_refs") or []
    storage_uris = artifacts.get("storage_uris") or []

    vault = secrets.get_secret_vault()
    deleted_secrets_count = 0
    if secret_refs:
        with db.connect(tenant_id=tenant_id) as tenant_conn:
            for ref in secret_refs:
                if not ref:
                    continue
                try:
                    with tenant_conn.transaction():
                        vault.delete_secret(tenant_conn, tenant_id=tenant_id, secret_ref=str(ref))
                    deleted_secrets_count += 1
                except Exception:
                    logger.warning(
                        "purge_tenant failed to delete secret %s for tenant %s",
                        ref,
                        tenant_id,
                        exc_info=True,
                    )

    s3 = blobs._s3_client()
    deleted_blobs_count = 0
    for uri in storage_uris:
        if not uri:
            continue
        parsed = _parse_s3_uri(str(uri))
        if parsed is None:
            continue
        bucket, key = parsed
        try:
            s3.delete_object(Bucket=bucket, Key=key)
            deleted_blobs_count += 1
        except Exception:
            logger.warning(
                "purge_tenant failed to delete S3 object s3://%s/%s for tenant %s",
                bucket,
                key,
                tenant_id,
                exc_info=True,
            )

    purge_result = _call_jsonb(
        conn,
        "select backoffice_mark_tenant_purged(%s) as purge_result",
        (tenant_id,),
    )
    if not purge_result:
        raise LookupError(f"tenant not found: {tenant_id}")

    auth0_org_deleted = False
    if auth0_org_id:
        try:
            auth0_mgmt.delete_organization(str(auth0_org_id))
            auth0_org_deleted = True
        except Exception:
            logger.warning(
                "purge_tenant failed to delete Auth0 organization %s for tenant %s",
                auth0_org_id,
                tenant_id,
                exc_info=True,
            )

    after_state = {
        **(purge_result if isinstance(purge_result, dict) else {}),
        "deleted_secrets_count": deleted_secrets_count,
        "deleted_blobs_count": deleted_blobs_count,
        "auth0_org_deleted": auth0_org_deleted,
    }
    record_audit_event(
        conn,
        staff=staff,
        action="tenant.purge",
        reason=audited_reason,
        target_tenant_id=tenant_id,
        before_state=before_state if isinstance(before_state, dict) else {},
        after_state=after_state,
    )
    return after_state


def list_audit_log(
    conn,
    *,
    limit: int = 100,
    target_tenant_id: UUID | None = None,
) -> list[dict[str, Any]]:
    payload = _call_jsonb(
        conn,
        "select backoffice_list_audit_log(%s, %s) as audit_log",
        (limit, target_tenant_id),
    )
    if isinstance(payload, list):
        return payload
    return []