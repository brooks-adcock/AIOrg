"""Connection Secrets REST API."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from aiorg import db
from aiorg.auth import AuthContext, get_auth_context
from aiorg.secrets import (
    DuplicateSecretNameError,
    SecretInUseError,
    SecretNotFoundError,
    create_secret,
    delete_secret,
    list_secrets,
    update_secret,
)

router = APIRouter(tags=["secrets"])


class SecretCreateBody(BaseModel):
    name: str = Field(min_length=1)
    connector_type: str = Field(min_length=1)
    secret_value: str = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SecretPatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1)
    secret_value: str | None = Field(default=None, min_length=1)
    metadata: dict[str, Any] | None = None


def _can_manage_secrets(auth: AuthContext) -> bool:
    return bool(
        getattr(auth, "can_manage_secrets", False) or getattr(auth, "is_admin", False)
    )


def _require_manage_secrets(auth: AuthContext) -> None:
    if not _can_manage_secrets(auth):
        raise HTTPException(status_code=403, detail="can_manage_secrets required")


@router.get("/v1/secrets")
def list_secrets_route(
    auth: AuthContext = Depends(get_auth_context),
    connector_type: str | None = Query(default=None),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            secrets = list_secrets(
                conn,
                tenant_id=auth.tenant_id,
                can_manage_secrets=_can_manage_secrets(auth),
                connector_type=connector_type,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"secrets": secrets}


@router.post("/v1/secrets", status_code=201)
def create_secret_route(
    body: SecretCreateBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    _require_manage_secrets(auth)
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return create_secret(
                conn,
                tenant_id=auth.tenant_id,
                name=body.name.strip(),
                connector_type=body.connector_type.strip(),
                secret_value=body.secret_value,
                metadata=body.metadata,
                actor_id=auth.actor_id,
            )
    except DuplicateSecretNameError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/v1/secrets/{connection_id}")
def patch_secret_route(
    connection_id: UUID,
    body: SecretPatchBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    _require_manage_secrets(auth)
    if body.name is None and body.secret_value is None and body.metadata is None:
        raise HTTPException(status_code=400, detail="no fields to update")
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return update_secret(
                conn,
                tenant_id=auth.tenant_id,
                connection_id=connection_id,
                name=body.name.strip() if body.name is not None else None,
                secret_value=body.secret_value,
                metadata=body.metadata,
                actor_id=auth.actor_id,
            )
    except SecretNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DuplicateSecretNameError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/v1/secrets/{connection_id}")
def delete_secret_route(
    connection_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    _require_manage_secrets(auth)
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return delete_secret(
                conn,
                tenant_id=auth.tenant_id,
                connection_id=connection_id,
                actor_id=auth.actor_id,
            )
    except SecretNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SecretInUseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc