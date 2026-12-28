"""Billing REST API and Stripe webhooks."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

from aiorg import billing, db
from aiorg.auth import AuthContext, get_auth_context

router = APIRouter(tags=["billing"])


class BillingSettingsPatchBody(BaseModel):
    auto_reload_enabled: bool | None = None
    auto_reload_threshold_tokens: float | None = None
    auto_reload_pack_id: str | None = None
    billing_email: str | None = None
    monthly_token_budget: int | None = None
    clear_monthly_token_budget: bool = False


class CheckoutSessionBody(BaseModel):
    pack_id: str = Field(min_length=1)
    custom_amount_usd: float | None = None
    success_url: str | None = None
    cancel_url: str | None = None


class SetupSessionBody(BaseModel):
    success_url: str | None = None
    cancel_url: str | None = None


class PortalSessionBody(BaseModel):
    return_url: str | None = None


def _http_from_billing_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, RuntimeError):
        return HTTPException(status_code=502, detail=str(exc))
    raise exc


def _require_admin(auth: AuthContext) -> None:
    if not auth.is_admin:
        raise HTTPException(status_code=403, detail="admin required")


@router.get("/v1/billing/overview")
def billing_overview_route(
    days: int = Query(default=30, ge=1, le=365),
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return billing.get_billing_overview(conn, auth=auth, days=days)
    except Exception as exc:
        raise _http_from_billing_error(exc) from exc


@router.patch("/v1/billing/settings")
def billing_settings_patch_route(
    body: BillingSettingsPatchBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    _require_admin(auth)
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return billing.update_billing_settings(
                conn,
                auth=auth,
                auto_reload_enabled=body.auto_reload_enabled,
                auto_reload_threshold_tokens=body.auto_reload_threshold_tokens,
                auto_reload_pack_id=body.auto_reload_pack_id,
                billing_email=body.billing_email,
                monthly_token_budget=body.monthly_token_budget,
                clear_monthly_token_budget=body.clear_monthly_token_budget,
            )
    except Exception as exc:
        raise _http_from_billing_error(exc) from exc


@router.post("/v1/billing/checkout-session")
def billing_checkout_session_route(
    body: CheckoutSessionBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    _require_admin(auth)
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return billing.create_checkout_session(
                conn,
                auth=auth,
                pack_id=body.pack_id,
                custom_amount_usd=body.custom_amount_usd,
                success_url=body.success_url,
                cancel_url=body.cancel_url,
            )
    except Exception as exc:
        raise _http_from_billing_error(exc) from exc


@router.post("/v1/billing/setup-session")
def billing_setup_session_route(
    body: SetupSessionBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    _require_admin(auth)
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return billing.create_setup_session(
                conn,
                auth=auth,
                success_url=body.success_url,
                cancel_url=body.cancel_url,
            )
    except Exception as exc:
        raise _http_from_billing_error(exc) from exc


@router.post("/v1/billing/portal-session")
def billing_portal_session_route(
    body: PortalSessionBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    _require_admin(auth)
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return billing.create_portal_session(
                conn,
                auth=auth,
                return_url=body.return_url,
            )
    except Exception as exc:
        raise _http_from_billing_error(exc) from exc


@router.post("/v1/billing/auto-reload/trigger")
def billing_auto_reload_trigger_route(
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    _require_admin(auth)
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return billing.trigger_auto_reload(
                conn,
                tenant_id=auth.tenant_id,
                actor_id=auth.actor_id,
                force=True,
            )
    except Exception as exc:
        raise _http_from_billing_error(exc) from exc


@router.post("/v1/webhooks/stripe")
async def stripe_webhook_route(
    request: Request,
    stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"),
) -> dict[str, Any]:
    body = await request.body()
    try:
        return billing.process_stripe_webhook(body, stripe_signature)
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc