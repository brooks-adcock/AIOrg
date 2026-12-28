"""Connection secret vault adapters and domain CRUD."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from typing import Any, Protocol
from uuid import UUID

from psycopg.errors import UniqueViolation

from aiorg.auth import app_env
from aiorg import db as dbmod
from aiorg.security_audit import emit_security_audit
from aiorg.uuid7 import uuid7

SUPPORTED_CONNECTOR_TYPES = frozenset(
    {
        "salesforce",
        "zendesk",
        "gong",
        "jira",
        "notion",
        "github",
        "cursor",
        "zoom",
        "tavus",
    }
)


class SecretInUseError(Exception):
    """Raised when deleting a connection still referenced by agent_versions."""


class SecretNotFoundError(Exception):
    """Raised when a connector_connections row is missing for the tenant."""


class DuplicateSecretNameError(Exception):
    """Raised on unique (tenant_id, name) violation."""


def compute_masked_hint(secret_value: str) -> str:
    val = secret_value.strip()
    if not val:
        raise ValueError("secret_value must not be empty")
    if len(val) >= 4:
        return f"••••{val[-4:]}"
    return f"••••{val}"


class SecretVault(Protocol):
    def store_secret(
        self,
        conn,
        *,
        tenant_id: UUID,
        name: str,
        connector_type: str,
        secret_value: str,
    ) -> tuple[str, str]: ...

    def rotate_secret(
        self,
        conn,
        *,
        tenant_id: UUID,
        secret_ref: str,
        secret_value: str,
    ) -> str: ...

    def delete_secret(self, conn, *, tenant_id: UUID, secret_ref: str) -> None: ...


def _local_vault_key() -> bytes:
    raw = os.environ.get("LOCAL_VAULT_KEY", "aiorg-local-dev-vault-key")
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _local_encrypt(secret_value: str) -> str:
    key = _local_vault_key()
    nonce = os.urandom(16)
    plaintext = secret_value.encode("utf-8")
    ciphertext = bytearray()
    counter = 0
    offset = 0
    while offset < len(plaintext):
        stream = hmac.new(
            key,
            nonce + counter.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()
        block_len = min(len(stream), len(plaintext) - offset)
        for i in range(block_len):
            ciphertext.append(plaintext[offset + i] ^ stream[i])
        offset += block_len
        counter += 1
    tag = hmac.new(key, b"v1" + nonce + bytes(ciphertext), hashlib.sha256).digest()
    envelope = b"v1" + nonce + bytes(ciphertext) + tag[:16]
    return base64.b64encode(envelope).decode("ascii")


class LocalPostgresSecretVault:
    def __init__(self) -> None:
        if app_env() in {"prod", "production"}:
            raise RuntimeError("SECRET_BACKEND=local_vault is forbidden when APP_ENV=prod")

    def store_secret(
        self,
        conn,
        *,
        tenant_id: UUID,
        name: str,
        connector_type: str,
        secret_value: str,
    ) -> tuple[str, str]:
        del name, connector_type
        vault_id = uuid7()
        secret_ref = f"vault:{vault_id}"
        ciphertext_b64 = _local_encrypt(secret_value)
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into secret_vault_entries (id, tenant_id, secret_ref, ciphertext_b64)
                values (%s, %s, %s, %s)
                """,
                (vault_id, tenant_id, secret_ref, ciphertext_b64),
            )
        return secret_ref, compute_masked_hint(secret_value)

    def rotate_secret(
        self,
        conn,
        *,
        tenant_id: UUID,
        secret_ref: str,
        secret_value: str,
    ) -> str:
        ciphertext_b64 = _local_encrypt(secret_value)
        masked_hint = compute_masked_hint(secret_value)
        with conn.cursor() as cur:
            cur.execute(
                """
                update secret_vault_entries
                set ciphertext_b64 = %s, updated_at = now()
                where tenant_id = %s and secret_ref = %s
                """,
                (ciphertext_b64, tenant_id, secret_ref),
            )
            if cur.rowcount == 0:
                cur.execute(
                    """
                    insert into secret_vault_entries (id, tenant_id, secret_ref, ciphertext_b64)
                    values (%s, %s, %s, %s)
                    """,
                    (uuid7(), tenant_id, secret_ref, ciphertext_b64),
                )
        return masked_hint

    def delete_secret(self, conn, *, tenant_id: UUID, secret_ref: str) -> None:
        with conn.cursor() as cur:
            cur.execute(
                """
                delete from secret_vault_entries
                where tenant_id = %s and secret_ref = %s
                """,
                (tenant_id, secret_ref),
            )


class AwsSecretsManagerVault:
    def __init__(
        self,
        client: Any = None,
        region_name: str | None = None,
        prefix: str | None = None,
    ) -> None:
        if client is None:
            import boto3

            client = boto3.client(
                "secretsmanager",
                region_name=region_name or os.environ.get("AWS_REGION", "us-east-1"),
            )
        self._client = client
        self._prefix = prefix or os.environ.get("AWS_SECRETS_PREFIX", "aiorg/prod")

    def store_secret(
        self,
        conn,
        *,
        tenant_id: UUID,
        name: str,
        connector_type: str,
        secret_value: str,
    ) -> tuple[str, str]:
        del conn
        secret_name = f"{self._prefix}/{tenant_id}/{connector_type}/{name}-{uuid7()}"
        resp = self._client.create_secret(Name=secret_name, SecretString=secret_value)
        return resp["ARN"], compute_masked_hint(secret_value)

    def rotate_secret(
        self,
        conn,
        *,
        tenant_id: UUID,
        secret_ref: str,
        secret_value: str,
    ) -> str:
        del conn, tenant_id
        self._client.put_secret_value(SecretId=secret_ref, SecretString=secret_value)
        return compute_masked_hint(secret_value)

    def delete_secret(self, conn, *, tenant_id: UUID, secret_ref: str) -> None:
        del conn, tenant_id
        self._client.delete_secret(SecretId=secret_ref, ForceDeleteWithoutRecovery=True)


def secret_backend() -> str:
    return os.environ.get("SECRET_BACKEND", "local_vault").strip().lower()


def assert_secret_config() -> None:
    backend = secret_backend()
    if app_env() in {"prod", "production"} and backend == "local_vault":
        raise RuntimeError("SECRET_BACKEND=local_vault is forbidden when APP_ENV=prod")
    if backend not in {"local_vault", "aws_secrets_manager"}:
        raise RuntimeError(f"unknown SECRET_BACKEND: {backend}")


def get_secret_vault() -> SecretVault:
    backend = secret_backend()
    if app_env() in {"prod", "production"} and backend == "local_vault":
        raise RuntimeError("SECRET_BACKEND=local_vault is forbidden when APP_ENV=prod")
    if backend == "local_vault":
        return LocalPostgresSecretVault()
    if backend == "aws_secrets_manager":
        return AwsSecretsManagerVault()
    raise RuntimeError(f"unknown SECRET_BACKEND: {backend}")


def _validate_connector_type(connector_type: str) -> None:
    if connector_type not in SUPPORTED_CONNECTOR_TYPES:
        raise ValueError(f"unsupported connector_type: {connector_type}")


def _agents_by_connection(conn, *, tenant_id: UUID) -> dict[UUID, list[dict[str, str]]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.id as agent_id, a.slug, a.name, av.connection_id
            from agents a
            join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and av.connection_id is not null
            order by a.name
            """,
            (tenant_id,),
        )
        rows = cur.fetchall()
    out: dict[UUID, list[dict[str, str]]] = {}
    for row in rows:
        connection_id = row["connection_id"]
        out.setdefault(connection_id, []).append(
            {
                "agent_id": str(row["agent_id"]),
                "slug": row["slug"],
                "name": row["name"],
            }
        )
    return out


def _iso_timestamp(value: Any) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _full_secret_row(
    row: dict[str, Any],
    used_by: list[dict[str, str]],
) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "connector_type": row["connector_type"],
        "masked_hint": row["masked_hint"],
        "metadata": row["metadata"] if row["metadata"] is not None else {},
        "used_by": used_by,
        "created_at": _iso_timestamp(row["created_at"]),
        "updated_at": _iso_timestamp(row["updated_at"]),
    }


def _fetch_connection(
    conn,
    *,
    tenant_id: UUID,
    connection_id: UUID,
) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, name, connector_type, secret_ref, masked_hint, metadata,
                   created_at, updated_at
            from connector_connections
            where tenant_id = %s and id = %s
            """,
            (tenant_id, connection_id),
        )
        return cur.fetchone()


def _vault_managed_secret_ref(secret_ref: str) -> bool:
    backend = secret_backend()
    if backend == "local_vault":
        return secret_ref.startswith("vault:")
    if backend == "aws_secrets_manager":
        return secret_ref.startswith("arn:")
    return False


def list_secrets(
    conn,
    *,
    tenant_id: UUID,
    can_manage_secrets: bool,
    connector_type: str | None = None,
) -> list[dict[str, Any]]:
    params: list[Any] = [tenant_id]
    connector_filter = ""
    if connector_type is not None:
        _validate_connector_type(connector_type)
        connector_filter = " and connector_type = %s"
        params.append(connector_type)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            select id, name, connector_type, masked_hint, metadata, created_at, updated_at
            from connector_connections
            where tenant_id = %s{connector_filter}
            order by name
            """,
            tuple(params),
        )
        rows = cur.fetchall()

    if not can_manage_secrets:
        return [
            {
                "id": str(row["id"]),
                "name": row["name"],
                "connector_type": row["connector_type"],
            }
            for row in rows
        ]

    used_by_map = _agents_by_connection(conn, tenant_id=tenant_id)
    return [
        _full_secret_row(row, used_by_map.get(row["id"], []))
        for row in rows
    ]


def create_secret(
    conn,
    *,
    tenant_id: UUID,
    name: str,
    connector_type: str,
    secret_value: str,
    metadata: dict[str, Any] | None = None,
    vault: SecretVault | None = None,
    actor_id: str | None = None,
) -> dict[str, Any]:
    _validate_connector_type(connector_type)
    compute_masked_hint(secret_value)
    store = vault or get_secret_vault()
    secret_ref, masked_hint = store.store_secret(
        conn,
        tenant_id=tenant_id,
        name=name,
        connector_type=connector_type,
        secret_value=secret_value,
    )
    connection_id = uuid7()
    meta = metadata if metadata is not None else {}
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into connector_connections (
                  id, tenant_id, connector_type, name, secret_ref, masked_hint, metadata
                ) values (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    connection_id,
                    tenant_id,
                    connector_type,
                    name,
                    secret_ref,
                    masked_hint,
                    dbmod.jsonb(meta),
                ),
            )
    except UniqueViolation as exc:
        raise DuplicateSecretNameError(f"secret name already exists: {name}") from exc

    row = _fetch_connection(conn, tenant_id=tenant_id, connection_id=connection_id)
    if not row:
        raise RuntimeError("connector connection insert failed")
    emit_security_audit(
        "secrets.created",
        tenant_id=tenant_id,
        actor_id=actor_id,
        outcome="success",
        detail={
            "connection_id": str(connection_id),
            "name": name,
            "connector_type": connector_type,
            "rotated": False,
        },
    )
    return _full_secret_row(row, [])


def update_secret(
    conn,
    *,
    tenant_id: UUID,
    connection_id: UUID,
    name: str | None = None,
    secret_value: str | None = None,
    metadata: dict[str, Any] | None = None,
    vault: SecretVault | None = None,
    actor_id: str | None = None,
) -> dict[str, Any]:
    row = _fetch_connection(conn, tenant_id=tenant_id, connection_id=connection_id)
    if not row:
        raise SecretNotFoundError(f"secret not found: {connection_id}")

    store = vault or get_secret_vault()
    new_masked_hint = row["masked_hint"]
    if secret_value is not None:
        new_masked_hint = store.rotate_secret(
            conn,
            tenant_id=tenant_id,
            secret_ref=row["secret_ref"],
            secret_value=secret_value,
        )

    sets: list[str] = []
    params: list[Any] = []
    if name is not None:
        sets.append("name = %s")
        params.append(name)
    if secret_value is not None:
        sets.append("masked_hint = %s")
        params.append(new_masked_hint)
    if metadata is not None:
        sets.append("metadata = %s")
        params.append(dbmod.jsonb(metadata))
    if sets:
        sets.append("updated_at = now()")
        params.extend([tenant_id, connection_id])
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    update connector_connections
                    set {", ".join(sets)}
                    where tenant_id = %s and id = %s
                    """,
                    tuple(params),
                )
        except UniqueViolation as exc:
            raise DuplicateSecretNameError(f"secret name already exists: {name}") from exc

    updated = _fetch_connection(conn, tenant_id=tenant_id, connection_id=connection_id)
    if not updated:
        raise SecretNotFoundError(f"secret not found: {connection_id}")
    emit_security_audit(
        "secrets.updated",
        tenant_id=tenant_id,
        actor_id=actor_id,
        outcome="success",
        detail={
            "connection_id": str(connection_id),
            "name": updated["name"],
            "connector_type": updated["connector_type"],
            "rotated": secret_value is not None,
        },
    )
    used_by_map = _agents_by_connection(conn, tenant_id=tenant_id)
    return _full_secret_row(updated, used_by_map.get(connection_id, []))


def delete_secret(
    conn,
    *,
    tenant_id: UUID,
    connection_id: UUID,
    vault: SecretVault | None = None,
    actor_id: str | None = None,
) -> dict[str, Any]:
    row = _fetch_connection(conn, tenant_id=tenant_id, connection_id=connection_id)
    if not row:
        raise SecretNotFoundError(f"secret not found: {connection_id}")
    secret_name = row["name"]
    connector_type = row["connector_type"]

    with conn.cursor() as cur:
        cur.execute(
            """
            select 1
            from agent_versions
            where tenant_id = %s and connection_id = %s
            limit 1
            """,
            (tenant_id, connection_id),
        )
        if cur.fetchone():
            raise SecretInUseError(
                f"secret is bound to one or more agent versions: {connection_id}"
            )

    secret_ref = row["secret_ref"]
    with conn.cursor() as cur:
        cur.execute(
            """
            delete from connector_connections
            where tenant_id = %s and id = %s
            """,
            (tenant_id, connection_id),
        )

    if _vault_managed_secret_ref(secret_ref):
        store = vault or get_secret_vault()
        store.delete_secret(conn, tenant_id=tenant_id, secret_ref=secret_ref)

    emit_security_audit(
        "secrets.deleted",
        tenant_id=tenant_id,
        actor_id=actor_id,
        outcome="success",
        detail={
            "connection_id": str(connection_id),
            "name": secret_name,
            "connector_type": connector_type,
            "rotated": False,
        },
    )
    return {"ok": True, "deleted_id": str(connection_id)}