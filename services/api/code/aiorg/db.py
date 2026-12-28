"""Postgres connection helpers with tenant RLS context and post-commit hooks."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

_after_commit_hooks: dict[int, list[Callable[[], None]]] = {}


def database_url(*, admin: bool = False) -> str:
    if admin:
        return os.environ.get(
            "ADMIN_DATABASE_URL",
            os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@db:5432/aiorg"),
        )
    return os.environ.get("DATABASE_URL", "postgresql://app_user:app_user@db:5432/aiorg")


def after_commit(conn: psycopg.Connection, callback: Callable[[], None]) -> None:
    """Run callback immediately after db.connect() commits and closes conn."""
    hooks = _after_commit_hooks.get(id(conn))
    if hooks is not None:
        hooks.append(callback)
    else:
        callback()


@contextmanager
def connect(
    *,
    tenant_id: UUID | str | None = None,
    admin: bool = False,
) -> Iterator[psycopg.Connection]:
    conn = psycopg.connect(database_url(admin=admin), row_factory=dict_row, autocommit=False)
    hooks: list[Callable[[], None]] = []
    _after_commit_hooks[id(conn)] = hooks
    committed = False
    try:
        if tenant_id is not None:
            with conn.cursor() as cur:
                cur.execute(
                    "select set_config('app.current_tenant_id', %s, true)",
                    (str(tenant_id),),
                )
        yield conn
        conn.commit()
        committed = True
    except Exception:
        conn.rollback()
        raise
    finally:
        _after_commit_hooks.pop(id(conn), None)
        conn.close()

    if committed and hooks:
        for callback in hooks:
            callback()


def jsonb(value: Any) -> Jsonb:
    return Jsonb(value)
