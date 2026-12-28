"""Ception Labs backoffice REST API (/v1/backoffice/*)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from aiorg import backoffice, db
from aiorg.backoffice_auth import BackofficeStaffContext, require_backoffice_staff

router = APIRouter(prefix="/v1/backoffice", tags=["backoffice"])


class RatePatchBody(BaseModel):
    raw_unit_cost_usd: float
    reason: str = Field(min_length=1)


class RateSyncBody(BaseModel):
    reason: str | None = None


class GlobalMarginPatchBody(BaseModel):
    default_margin_pct: float
    reason: str = Field(min_length=1)


class TenantMarginPutBody(BaseModel):
    margin_pct: float | None = None
    reason: str = Field(min_length=1)


class AdjustTokensBody(BaseModel):
    delta_tokens: float
    reason: str = Field(min_length=1)
    description: str | None = None


class FlagDeletionBody(BaseModel):
    reason: str = Field(min_length=1)
    purge_days: int = Field(default=30, ge=0, le=365)


class ReasonBody(BaseModel):
    reason: str = Field(min_length=1)


def _http_from_backoffice_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    raise exc


@router.get("/me")
def backoffice_me_route(
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, str]:
    return {
        "email": staff.email,
        "display_name": staff.display_name,
        "role": staff.role,
    }


@router.get("/overview")
def backoffice_overview_route(
    days: int = Query(default=30, ge=1, le=365),
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.get_platform_overview(conn, days=days)
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.get("/aws-billing")
def backoffice_aws_billing_route(
    days: int = Query(default=30, ge=1, le=365),
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        return backoffice.get_aws_billing_insight(days=days)
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.get("/rates")
def backoffice_list_rates_route(
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return {"rates": backoffice.list_provider_rates(conn)}
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.patch("/rates/{meter_key}")
def backoffice_patch_rate_route(
    meter_key: str,
    body: RatePatchBody,
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.update_provider_rate(
                conn,
                staff=staff,
                meter_key=meter_key,
                raw_unit_cost_usd=body.raw_unit_cost_usd,
                reason=body.reason,
            )
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.post("/rates/sync")
def backoffice_sync_rates_route(
    body: RateSyncBody = RateSyncBody(),
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.sync_provider_rates(conn, staff=staff, reason=body.reason)
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.get("/margins")
def backoffice_margins_route(
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.get_margin_settings(conn)
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.patch("/margins/global")
def backoffice_patch_global_margin_route(
    body: GlobalMarginPatchBody,
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.update_global_margin(
                conn,
                staff=staff,
                default_margin_pct=body.default_margin_pct,
                reason=body.reason,
            )
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.put("/tenants/{tenant_id}/margin")
def backoffice_put_tenant_margin_route(
    tenant_id: UUID,
    body: TenantMarginPutBody,
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.update_tenant_margin(
                conn,
                staff=staff,
                tenant_id=tenant_id,
                margin_pct=body.margin_pct,
                reason=body.reason,
            )
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.get("/tenants")
def backoffice_list_tenants_route(
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return {"tenants": backoffice.list_tenants(conn)}
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.get("/tenants/{tenant_id}")
def backoffice_tenant_detail_route(
    tenant_id: UUID,
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.get_tenant_detail(conn, tenant_id=tenant_id)
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.post("/tenants/{tenant_id}/adjust-tokens")
def backoffice_adjust_tokens_route(
    tenant_id: UUID,
    body: AdjustTokensBody,
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.adjust_tenant_tokens(
                conn,
                staff=staff,
                tenant_id=tenant_id,
                delta_tokens=body.delta_tokens,
                reason=body.reason,
                description=body.description,
            )
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.post("/tenants/{tenant_id}/flag-deletion")
def backoffice_flag_deletion_route(
    tenant_id: UUID,
    body: FlagDeletionBody,
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.flag_tenant_for_deletion(
                conn,
                staff=staff,
                tenant_id=tenant_id,
                reason=body.reason,
                purge_days=body.purge_days,
            )
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.post("/tenants/{tenant_id}/restore")
def backoffice_restore_tenant_route(
    tenant_id: UUID,
    body: ReasonBody,
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.restore_tenant(
                conn,
                staff=staff,
                tenant_id=tenant_id,
                reason=body.reason,
            )
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.post("/tenants/{tenant_id}/purge")
def backoffice_purge_tenant_route(
    tenant_id: UUID,
    body: ReasonBody,
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return backoffice.purge_tenant(
                conn,
                staff=staff,
                tenant_id=tenant_id,
                reason=body.reason,
            )
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc


@router.get("/audit-log")
def backoffice_audit_log_route(
    limit: int = Query(default=100, ge=1, le=500),
    target_tenant_id: UUID | None = Query(default=None),
    staff: BackofficeStaffContext = Depends(require_backoffice_staff),
) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return {
                "entries": backoffice.list_audit_log(
                    conn,
                    limit=limit,
                    target_tenant_id=target_tenant_id,
                )
            }
    except Exception as exc:
        raise _http_from_backoffice_error(exc) from exc