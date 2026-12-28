"""Canvas nodes: agents, flags, RBAC, templates, and models."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from aiorg import db
from aiorg.metering import AllowanceExceededError
from aiorg.supervisor.telemetry import get_supervisor_status_summary
from aiorg.auth import (
    AuthContext,
    OnboardingPrincipal,
    get_auth_context,
    get_onboarding_principal,
)
from aiorg.nodes import (
    NodeConflictError,
    NodeNotFoundError,
    NodePermissionError,
    NodeValidationError,
    coedit_agent_draft,
    create_agent,
    create_agent_version,
    create_context,
    create_context_version,
    create_flag,
    create_rbac_group,
    delete_agent,
    delete_context,
    delete_rbac_group,
    get_agent_connections,
    get_agent_detail,
    get_agent_version_detail,
    get_context_connections,
    get_context_detail,
    get_context_version_detail,
    get_node_access_payload,
    get_rbac_me,
    list_agent_versions,
    list_collection_children,
    list_context_versions,
    list_flags,
    list_models,
    list_rbac_groups,
    list_sso_connections,
    list_templates,
    list_tenant_invitations,
    list_tenant_users,
    create_sso_connection,
    create_tenant_invitation,
    delete_sso_connection,
    onboard_self_serve_tenant,
    remove_tenant_user,
    revoke_tenant_invitation,
    update_sso_connection,
    patch_agent,
    patch_context,
    patch_flag,
    patch_rbac_group,
    put_agent_connections,
    put_context_connections,
    put_node_access_overrides,
    require_permission,
    resolve_node_permission,
    revert_agent_version,
    revert_context_version,
    stop_agent_run,
    trigger_agent_run,
    upsert_collection_child,
)

router = APIRouter(tags=["nodes"])


class FlagCreateBody(BaseModel):
    agent_id: UUID | None = None
    context_id: UUID | None = None
    concern: str = Field(min_length=1)
    suggested_template_ref: str | None = None
    author_type: str | None = None
    author_id: str | None = None


class FlagPatchBody(BaseModel):
    addressed: bool


class AccessOverride(BaseModel):
    group_id: UUID
    permission_level: str | None = None


class AccessPutBody(BaseModel):
    overrides: list[AccessOverride] = Field(default_factory=list)


class AgentConnectionsPutBody(BaseModel):
    inputs: list[dict[str, Any]] = Field(default_factory=list)
    outputs: list[dict[str, Any]] = Field(default_factory=list)


class ContextConnectionsPutBody(BaseModel):
    input_agent_ids: list[Any] = Field(default_factory=list)
    output_agent_ids: list[Any] = Field(default_factory=list)
    inputs: list[Any] = Field(default_factory=list)
    outputs: list[Any] = Field(default_factory=list)


class OnboardingTenantBody(BaseModel):
    name: str = Field(min_length=1)
    slug: str = Field(min_length=2)
    blueprint_slug: str = "b2b_saas_default"


class CreateInvitationBody(BaseModel):
    email: str = Field(min_length=3)
    group_ids: list[str] | None = None


def _handle_node_error(exc: Exception) -> HTTPException:
    if isinstance(exc, NodeNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, AllowanceExceededError):
        return HTTPException(status_code=402, detail=str(exc))
    if isinstance(exc, NodePermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, NodeConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, (NodeValidationError, ValueError)):
        return HTTPException(status_code=400, detail=str(exc))
    raise exc


def _run(handler):
    try:
        return handler()
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _handle_node_error(exc) from exc


def _agent_department(conn, *, tenant_id: UUID, agent_id: UUID) -> str:
    with conn.cursor() as cur:
        cur.execute(
            "select department from agents where tenant_id = %s and id = %s",
            (tenant_id, agent_id),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(f"agent not found: {agent_id}")
    return row["department"]


def _context_department(conn, *, tenant_id: UUID, context_id: UUID) -> str:
    with conn.cursor() as cur:
        cur.execute(
            """
            select department from contexts
            where tenant_id = %s and id = %s and not is_archived
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(f"context not found: {context_id}")
    return row["department"]


@router.get("/v1/templates")
def list_templates_route(
    auth: AuthContext = Depends(get_auth_context),
    target_type: str | None = Query(default=None),
    executor_kind: str | None = Query(default=None),
    context_node_kind: str | None = Query(default=None),
    target_connector_type: str | None = Query(default=None),
    direction: str | None = Query(default=None),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            templates = list_templates(
                conn,
                target_type=target_type,
                executor_kind=executor_kind,
                context_node_kind=context_node_kind,
                target_connector_type=target_connector_type,
                direction=direction,
            )
        return {"templates": templates}

    return _run(_call)


@router.get("/v1/models")
def list_models_route(auth: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    return {"models": list_models()}


@router.get("/v1/flags")
def list_flags_route(
    auth: AuthContext = Depends(get_auth_context),
    addressed: bool | None = Query(default=None),
    agent_id: UUID | None = Query(default=None),
    context_id: UUID | None = Query(default=None),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            flags = list_flags(
                conn,
                tenant_id=auth.tenant_id,
                addressed=addressed,
                agent_id=agent_id,
                context_id=context_id,
            )
            supervisor_summary = get_supervisor_status_summary(
                conn, auth=auth
            )
        return {"flags": flags, "supervisor": supervisor_summary}

    return _run(_call)


@router.post("/v1/flags", status_code=201)
def create_flag_route(
    body: FlagCreateBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return create_flag(conn, auth=auth, body=body.model_dump())

    return _run(_call)


@router.patch("/v1/flags/{flag_id}")
def patch_flag_route(
    flag_id: UUID,
    body: FlagPatchBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return patch_flag(conn, auth=auth, flag_id=flag_id, addressed=body.addressed)

    return _run(_call)


@router.get("/v1/rbac/me")
def rbac_me_route(auth: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return get_rbac_me(conn, auth=auth)

    return _run(_call)


@router.get("/v1/rbac/groups")
def list_rbac_groups_route(auth: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            groups = list_rbac_groups(conn, tenant_id=auth.tenant_id)
        return {"groups": groups}

    return _run(_call)


@router.post("/v1/rbac/groups", status_code=201)
def create_rbac_group_route(
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return create_rbac_group(conn, auth=auth, body=body)

    return _run(_call)


@router.patch("/v1/rbac/groups/{group_id}")
def patch_rbac_group_route(
    group_id: UUID,
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return patch_rbac_group(conn, auth=auth, group_id=group_id, body=body)

    return _run(_call)


@router.delete("/v1/rbac/groups/{group_id}")
def delete_rbac_group_route(
    group_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return delete_rbac_group(conn, auth=auth, group_id=group_id)

    return _run(_call)


@router.post("/v1/onboarding/tenant", status_code=201)
def onboard_tenant_route(
    body: OnboardingTenantBody,
    principal: OnboardingPrincipal = Depends(get_onboarding_principal),
) -> dict[str, Any]:
    def _call():
        return onboard_self_serve_tenant(
            principal=principal,
            name=body.name,
            slug=body.slug,
            blueprint_slug=body.blueprint_slug,
        )

    return _run(_call)


@router.get("/v1/rbac/users")
def list_tenant_users_route(auth: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            users = list_tenant_users(conn, tenant_id=auth.tenant_id)
        return {"users": users}

    return _run(_call)


@router.delete("/v1/rbac/users/{user_id}")
def remove_tenant_user_route(
    user_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return remove_tenant_user(conn, auth=auth, user_id=user_id)

    return _run(_call)


@router.get("/v1/rbac/invitations")
def list_tenant_invitations_route(
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            invitations = list_tenant_invitations(conn, tenant_id=auth.tenant_id)
        return {"invitations": invitations}

    return _run(_call)


@router.post("/v1/rbac/invitations", status_code=201)
def create_tenant_invitation_route(
    body: CreateInvitationBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return create_tenant_invitation(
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
            return revoke_tenant_invitation(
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
            connections = list_sso_connections(conn, tenant_id=auth.tenant_id)
        return {"connections": connections}

    return _run(_call)


@router.post("/v1/rbac/sso-connections", status_code=201)
def create_sso_connection_route(
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return create_sso_connection(conn, auth=auth, body=body)

    return _run(_call)


@router.patch("/v1/rbac/sso-connections/{connection_id}")
def update_sso_connection_route(
    connection_id: UUID,
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return update_sso_connection(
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
            return delete_sso_connection(conn, auth=auth, connection_id=connection_id)

    return _run(_call)


@router.post("/v1/agents", status_code=201)
def create_agent_route(
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return create_agent(conn, auth=auth, body=body)

    return _run(_call)


@router.get("/v1/agents/{agent_id}")
def get_agent_route(
    agent_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return get_agent_detail(conn, auth=auth, agent_id=agent_id)

    return _run(_call)


@router.patch("/v1/agents/{agent_id}")
def patch_agent_route(
    agent_id: UUID,
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return patch_agent(conn, auth=auth, agent_id=agent_id, body=body)

    return _run(_call)


@router.delete("/v1/agents/{agent_id}")
def delete_agent_route(
    agent_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return delete_agent(conn, auth=auth, agent_id=agent_id)

    return _run(_call)


@router.post("/v1/agents/{agent_id}/coedit")
def coedit_agent_route(
    agent_id: UUID,
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return coedit_agent_draft(conn, auth=auth, agent_id=agent_id, body=body)

    return _run(_call)


@router.post("/v1/agents/{agent_id}/run", status_code=202)
def trigger_agent_run_route(
    agent_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return trigger_agent_run(conn, auth=auth, agent_id=agent_id)

    return _run(_call)


@router.post("/v1/agents/{agent_id}/stop")
def stop_agent_run_route(
    agent_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return stop_agent_run(conn, auth=auth, agent_id=agent_id)

    return _run(_call)


@router.get("/v1/agents/{agent_id}/versions")
def list_agent_versions_route(
    agent_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            versions = list_agent_versions(conn, auth=auth, agent_id=agent_id)
        return {"versions": versions}

    return _run(_call)


@router.post("/v1/agents/{agent_id}/versions", status_code=201)
def create_agent_version_route(
    agent_id: UUID,
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return create_agent_version(conn, auth=auth, agent_id=agent_id, body=body)

    return _run(_call)


@router.get("/v1/agents/{agent_id}/versions/{version_id}")
def get_agent_version_route(
    agent_id: UUID,
    version_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return get_agent_version_detail(
                conn,
                auth=auth,
                agent_id=agent_id,
                version_id=version_id,
            )

    return _run(_call)


@router.post("/v1/agents/{agent_id}/versions/{version_id}/revert", status_code=201)
def revert_agent_version_route(
    agent_id: UUID,
    version_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return revert_agent_version(
                conn,
                auth=auth,
                agent_id=agent_id,
                version_id=version_id,
            )

    return _run(_call)


@router.get("/v1/agents/{agent_id}/connections")
def get_agent_connections_route(
    agent_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return get_agent_connections(conn, auth=auth, agent_id=agent_id)

    return _run(_call)


@router.put("/v1/agents/{agent_id}/connections")
def put_agent_connections_route(
    agent_id: UUID,
    body: AgentConnectionsPutBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return put_agent_connections(
                conn,
                auth=auth,
                agent_id=agent_id,
                inputs=body.inputs,
                outputs=body.outputs,
            )

    return _run(_call)


@router.get("/v1/agents/{agent_id}/access")
def get_agent_access_route(
    agent_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            department = _agent_department(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
            effective = resolve_node_permission(
                conn,
                auth=auth,
                department=department,
                agent_id=agent_id,
            )
            require_permission(effective, "view")
            return get_node_access_payload(
                conn,
                auth=auth,
                department=department,
                agent_id=agent_id,
            )

    return _run(_call)


@router.put("/v1/agents/{agent_id}/access")
def put_agent_access_route(
    agent_id: UUID,
    body: AccessPutBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        overrides = [item.model_dump() for item in body.overrides]
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return put_node_access_overrides(
                conn,
                auth=auth,
                overrides=overrides,
                agent_id=agent_id,
            )

    return _run(_call)


@router.post("/v1/contexts", status_code=201)
def create_context_route(
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return create_context(conn, auth=auth, body=body)

    return _run(_call)


@router.get("/v1/contexts/{context_id}")
def get_context_route(
    context_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return get_context_detail(conn, auth=auth, context_id=context_id)

    return _run(_call)


@router.patch("/v1/contexts/{context_id}")
def patch_context_route(
    context_id: UUID,
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return patch_context(conn, auth=auth, context_id=context_id, body=body)

    return _run(_call)


@router.delete("/v1/contexts/{context_id}")
def delete_context_route(
    context_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return delete_context(conn, auth=auth, context_id=context_id)

    return _run(_call)


@router.get("/v1/contexts/{context_id}/versions")
def list_context_versions_route(
    context_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            versions = list_context_versions(conn, auth=auth, context_id=context_id)
        return {"versions": versions}

    return _run(_call)


@router.post("/v1/contexts/{context_id}/versions", status_code=201)
def create_context_version_route(
    context_id: UUID,
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return create_context_version(
                conn,
                auth=auth,
                context_id=context_id,
                body=body,
            )

    return _run(_call)


@router.get("/v1/contexts/{context_id}/versions/{version_id}")
def get_context_version_route(
    context_id: UUID,
    version_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return get_context_version_detail(
                conn,
                auth=auth,
                context_id=context_id,
                version_id=version_id,
            )

    return _run(_call)


@router.post("/v1/contexts/{context_id}/versions/{version_id}/revert", status_code=201)
def revert_context_version_route(
    context_id: UUID,
    version_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return revert_context_version(
                conn,
                auth=auth,
                context_id=context_id,
                version_id=version_id,
            )

    return _run(_call)


@router.get("/v1/contexts/{context_id}/connections")
def get_context_connections_route(
    context_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return get_context_connections(conn, auth=auth, context_id=context_id)

    return _run(_call)


@router.put("/v1/contexts/{context_id}/connections")
def put_context_connections_route(
    context_id: UUID,
    body: ContextConnectionsPutBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        input_agent_ids = body.input_agent_ids or body.inputs
        output_agent_ids = body.output_agent_ids or body.outputs
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return put_context_connections(
                conn,
                auth=auth,
                context_id=context_id,
                input_agent_ids=input_agent_ids,
                output_agent_ids=output_agent_ids,
            )

    return _run(_call)


@router.get("/v1/contexts/{context_id}/access")
def get_context_access_route(
    context_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            department = _context_department(
                conn,
                tenant_id=auth.tenant_id,
                context_id=context_id,
            )
            effective = resolve_node_permission(
                conn,
                auth=auth,
                department=department,
                context_id=context_id,
            )
            require_permission(effective, "view")
            return get_node_access_payload(
                conn,
                auth=auth,
                department=department,
                context_id=context_id,
            )

    return _run(_call)


@router.put("/v1/contexts/{context_id}/access")
def put_context_access_route(
    context_id: UUID,
    body: AccessPutBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        overrides = [item.model_dump() for item in body.overrides]
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return put_node_access_overrides(
                conn,
                auth=auth,
                overrides=overrides,
                context_id=context_id,
            )

    return _run(_call)


@router.get("/v1/contexts/{context_id}/children")
def list_context_children_route(
    context_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            children = list_collection_children(
                conn,
                auth=auth,
                collection_id=context_id,
            )
        return {"children": children}

    return _run(_call)


@router.post("/v1/contexts/{context_id}/children", status_code=201)
def upsert_context_child_route(
    context_id: UUID,
    body: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    def _call():
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return upsert_collection_child(
                conn,
                auth=auth,
                collection_id=context_id,
                body=body,
            )

    return _run(_call)