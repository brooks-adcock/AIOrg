"""CRM REST API."""

from __future__ import annotations

import hmac
import os
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Header, Query
from pydantic import BaseModel, ConfigDict, Field

from aiorg import crm, db
from aiorg.auth import AuthContext, app_env, get_auth_context
from aiorg.crm import CommercialFieldLockedError
from aiorg.jsonutil import jsonable

router = APIRouter(tags=["crm"])


class AccountCreateBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    commercial: dict[str, Any] = Field(default_factory=dict)
    operational: dict[str, Any] = Field(default_factory=dict)
    narrative: str = ""
    change_summary: str | None = None


class AccountPatchBody(BaseModel):
    commercial: dict[str, Any] | None = None
    operational: dict[str, Any] | None = None
    narrative: str | None = None
    change_summary: str | None = None


class OpportunityCreateBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    commercial: dict[str, Any] = Field(default_factory=dict)
    operational: dict[str, Any] = Field(default_factory=dict)
    narrative: str = ""
    change_summary: str | None = None


class OpportunityPatchBody(BaseModel):
    commercial: dict[str, Any] | None = None
    operational: dict[str, Any] | None = None
    narrative: str | None = None
    change_summary: str | None = None


class ContactCreateBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    commercial: dict[str, Any] = Field(default_factory=dict)
    operational: dict[str, Any] = Field(default_factory=dict)
    narrative: str = ""
    change_summary: str | None = None


class LinkCreateBody(BaseModel):
    source_context_id: UUID
    entity_context_id: UUID
    entity_kind: str
    link_kind: str
    confidence: float | None = None
    source_version_id: UUID | None = None
    note: str = ""


class SalesforceSyncBody(BaseModel):
    accounts: list[dict[str, Any]] | None = None
    opportunities: list[dict[str, Any]] | None = None
    connection_id: UUID | None = None


def _link_permission_collection(entity_kind: str) -> str:
    if entity_kind == "account":
        return "accounts"
    if entity_kind == "opportunity":
        return "opportunities"
    raise HTTPException(status_code=422, detail=f"unsupported entity_kind: {entity_kind}")


def _assert_salesforce_sync_authorized(
    auth: AuthContext,
    x_connector_sync_secret: str | None,
) -> None:
    configured = os.environ.get("SALESFORCE_SYNC_SECRET", "").strip()
    if configured:
        if not x_connector_sync_secret or not hmac.compare_digest(
            x_connector_sync_secret, configured
        ):
            raise HTTPException(status_code=403, detail="connector sync not authorized")
        return
    env = app_env()
    if env in {"prod", "production"} or auth.mode != "dev_bypass":
        raise HTTPException(status_code=403, detail="connector sync not authorized")


@router.get("/v1/crm/accounts")
def list_accounts_route(auth: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="accounts", required="view")
            return crm.list_accounts(conn, tenant_id=auth.tenant_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/v1/crm/accounts", status_code=201)
def create_account_route(
    body: AccountCreateBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="accounts", required="edit")
            kwargs: dict[str, Any] = {"actor_id": auth.actor_id}
            if body.change_summary:
                kwargs["change_summary"] = body.change_summary
            context_id = crm.create_account(
                conn,
                tenant_id=auth.tenant_id,
                data=body.model_dump(),
                **kwargs,
            )
            detail = crm.get_account_detail(conn, tenant_id=auth.tenant_id, context_id=context_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not detail:
        raise HTTPException(status_code=500, detail="account create failed")
    return detail


@router.get("/v1/crm/accounts/{context_id}")
def get_account_route(
    context_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="accounts", required="view")
            detail = crm.get_account_detail(conn, tenant_id=auth.tenant_id, context_id=context_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not detail:
        raise HTTPException(status_code=404, detail="account not found")
    return detail


@router.patch("/v1/crm/accounts/{context_id}")
def patch_account_route(
    context_id: UUID,
    body: AccountPatchBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="accounts", required="edit")
            patch_kwargs: dict[str, Any] = {
                "commercial": body.commercial,
                "operational": body.operational,
                "narrative": body.narrative,
                "actor_id": auth.actor_id,
            }
            if body.change_summary is not None:
                patch_kwargs["change_summary"] = body.change_summary
            crm.patch_account(
                conn,
                tenant_id=auth.tenant_id,
                context_id=context_id,
                **patch_kwargs,
            )
            detail = crm.get_account_detail(conn, tenant_id=auth.tenant_id, context_id=context_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except CommercialFieldLockedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not detail:
        raise HTTPException(status_code=404, detail="account not found")
    return detail


@router.get("/v1/crm/opportunities")
def list_opportunities_route(
    auth: AuthContext = Depends(get_auth_context),
    account_context_id: UUID | None = Query(default=None),
) -> list[dict[str, Any]]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="opportunities", required="view")
            return crm.list_opportunities(
                conn, tenant_id=auth.tenant_id, account_context_id=account_context_id
            )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/v1/crm/opportunities/{context_id}")
def get_opportunity_route(
    context_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="opportunities", required="view")
            detail = crm.get_opportunity_detail(
                conn, tenant_id=auth.tenant_id, context_id=context_id
            )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not detail:
        raise HTTPException(status_code=404, detail="opportunity not found")
    return detail


@router.post("/v1/crm/opportunities", status_code=201)
def create_opportunity_route(
    body: OpportunityCreateBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="opportunities", required="edit")
            kwargs: dict[str, Any] = {"actor_id": auth.actor_id}
            if body.change_summary:
                kwargs["change_summary"] = body.change_summary
            context_id = crm.create_opportunity(
                conn,
                tenant_id=auth.tenant_id,
                data=body.model_dump(),
                **kwargs,
            )
            with conn.cursor() as cur:
                cur.execute(
                    "select * from crm_opportunities where tenant_id = %s and context_id = %s",
                    (auth.tenant_id, context_id),
                )
                row = cur.fetchone()
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return jsonable(dict(row))


@router.patch("/v1/crm/opportunities/{context_id}")
def patch_opportunity_route(
    context_id: UUID,
    body: OpportunityPatchBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="opportunities", required="edit")
            patch_kwargs: dict[str, Any] = {
                "commercial": body.commercial,
                "operational": body.operational,
                "narrative": body.narrative,
                "actor_id": auth.actor_id,
            }
            if body.change_summary is not None:
                patch_kwargs["change_summary"] = body.change_summary
            crm.patch_opportunity(
                conn,
                tenant_id=auth.tenant_id,
                context_id=context_id,
                **patch_kwargs,
            )
            with conn.cursor() as cur:
                cur.execute(
                    "select * from crm_opportunities where tenant_id = %s and context_id = %s",
                    (auth.tenant_id, context_id),
                )
                row = cur.fetchone()
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except CommercialFieldLockedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not row:
        raise HTTPException(status_code=404, detail="opportunity not found")
    return jsonable(dict(row))


@router.get("/v1/crm/contacts")
def list_contacts_route(
    auth: AuthContext = Depends(get_auth_context),
    account_context_id: UUID | None = Query(default=None),
) -> list[dict[str, Any]]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="contacts", required="view")
            return crm.list_contacts(
                conn, tenant_id=auth.tenant_id, account_context_id=account_context_id
            )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/v1/crm/contacts", status_code=201)
def create_contact_route(
    body: ContactCreateBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="contacts", required="edit")
            kwargs: dict[str, Any] = {"actor_id": auth.actor_id}
            if body.change_summary:
                kwargs["change_summary"] = body.change_summary
            context_id = crm.create_contact(
                conn,
                tenant_id=auth.tenant_id,
                data=body.model_dump(),
                **kwargs,
            )
            with conn.cursor() as cur:
                cur.execute(
                    "select * from crm_contacts where tenant_id = %s and context_id = %s",
                    (auth.tenant_id, context_id),
                )
                row = cur.fetchone()
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return jsonable(dict(row))


@router.post("/v1/crm/links", status_code=201)
def create_link_route(
    body: LinkCreateBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(
                conn,
                auth=auth,
                collection=_link_permission_collection(body.entity_kind),
                required="edit",
            )
            return crm.link_context_entity(
                conn,
                tenant_id=auth.tenant_id,
                source_context_id=body.source_context_id,
                entity_context_id=body.entity_context_id,
                entity_kind=body.entity_kind,
                link_kind=body.link_kind,
                created_by=auth.actor_id,
                confidence=body.confidence,
                source_version_id=body.source_version_id,
                note=body.note,
            )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/v1/crm/revenue-impact")
def revenue_impact_route(
    auth: AuthContext = Depends(get_auth_context),
    source_context_id: UUID | None = Query(default=None),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            crm.require_crm_permission(conn, auth=auth, collection="accounts", required="view")
            crm.require_crm_permission(conn, auth=auth, collection="opportunities", required="view")
            results = crm.compute_revenue_impact(
                conn, tenant_id=auth.tenant_id, source_context_id=source_context_id
            )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"items": results}


@router.post("/v1/crm/salesforce/sync")
def salesforce_sync_route(
    body: SalesforceSyncBody,
    auth: AuthContext = Depends(get_auth_context),
    x_connector_sync_secret: str | None = Header(default=None, alias="X-Connector-Sync-Secret"),
) -> dict[str, Any]:
    _assert_salesforce_sync_authorized(auth, x_connector_sync_secret)
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return crm.sync_salesforce_batch(
                conn,
                tenant_id=auth.tenant_id,
                accounts=body.accounts,
                opportunities=body.opportunities,
                connection_id=body.connection_id,
                actor_id=auth.actor_id,
            )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc