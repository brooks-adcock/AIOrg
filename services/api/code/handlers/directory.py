"""Tenant self-serve onboarding, team directory, invitations, and Enterprise SSO routes."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from aiorg import db, directory, tenants
from aiorg.auth import (
    AuthContext,
    OnboardingPrincipal,
    get_auth_context,
    get_onboarding_principal,
)

router = APIRouter(tags=["directory"])


class OnboardingTenantBody(BaseModel):
    name: str = Field(min_length=1)
    slug: str = Field(min_length=2)
    blueprint_slug: str = "b2b_saas_default"


class CreateInvitationBody(BaseModel):
    email: str = Field(min_length=3)
    group_ids: list[str] | None = None


def _run(handler):
    try:
        return handler()
    except HTTPException:
        raise
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/v1/onboarding/tenant", status_code=201)
def onboard_tenant_route(
    body: OnboardingTenantBody,
    principal: OnboardingPrincipal = Depends(get_onboarding_principal),
) -> dict[str, Any]:
    return _run(
        lambda: tenants.onboard_self_serve_tenant(
            principal=principal,
            name=body.name,
            slug=body.slug,
            blueprint_slug=body.blueprint_slug,
        )
    )


@router.get("/v1/rbac/users")
def list_tenant_users_route(auth: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return {"users": directory.list_tenant_users(conn, tenant_id=auth.tenant_id)}

    return _run(_call)


@router.delete("/v1/rbac/users/{user_id}")
def remove_tenant_user_route(
    user_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return directory.remove_tenant_user(conn, auth=auth, user_id=user_id)

    return _run(_call)


@router.get("/v1/rbac/invitations")
def list_tenant_invitations_route(
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return {
                "invitations": directory.list_tenant_invitations(conn, tenant_id=auth.tenant_id)
            }

    return _run(_call)


@router.post("/v1/rbac/invitations", status_code=201)
def create_tenant_invitation_route(
    body: CreateInvitationBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return directory.create_tenant_invitation(
                conn,
                auth=auth,
                email=body.email,
                group_ids=body.group_ids,
            )

    return _run(_call)


@router.delete("/v1/rbac/invitations/{invitation_id}")
def revoke_tenant_invitation_route(
    invitation_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return directory.revoke_tenant_invitation(
                conn,
                auth=auth,
                invitation_id=invitation_id,
            )

    return _run(_call)


@router.get("/v1/rbac/sso-connections")
def list_sso_connections_route(
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return {
                "connections": directory.list_sso_connections(conn, tenant_id=auth.tenant_id)
            }

    return _run(_call)


@router.post("/v1/rbac/sso-connections", status_code=201)
def create_sso_connection_route(
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return directory.create_sso_connection(conn, auth=auth, body=body)

    return _run(_call)


@router.patch("/v1/rbac/sso-connections/{connection_id}")
def update_sso_connection_route(
    connection_id: UUID,
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return directory.update_sso_connection(
                conn,
                auth=auth,
                connection_id=connection_id,
                body=body,
            )

    return _run(_call)


@router.delete("/v1/rbac/sso-connections/{connection_id}")
def delete_sso_connection_route(
    connection_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return directory.delete_sso_connection(
                conn,
                auth=auth,
                connection_id=connection_id,
            )

    return _run(_call)
