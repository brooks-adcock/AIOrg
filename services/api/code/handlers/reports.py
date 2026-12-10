"""Reports REST API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from aiorg import db, reports
from aiorg.auth import AuthContext, get_auth_context

router = APIRouter(tags=["reports"])


@router.get("/v1/reports/pipeline-forecast")
def pipeline_forecast_route(
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        return reports.pipeline_forecast(conn, tenant_id=auth.tenant_id)


@router.get("/v1/reports/upcoming-renewals")
def upcoming_renewals_route(
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        return reports.upcoming_renewals(conn, tenant_id=auth.tenant_id)


@router.get("/v1/reports/revenue-impact")
def revenue_impact_route(
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        return reports.revenue_impact_summary(conn, tenant_id=auth.tenant_id)


@router.get("/v1/reports/account-health")
def account_health_route(
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        return reports.account_health(conn, tenant_id=auth.tenant_id)


@router.get("/v1/reports/pricing-insights")
def pricing_insights_route(
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        return reports.pricing_insights(conn, tenant_id=auth.tenant_id)