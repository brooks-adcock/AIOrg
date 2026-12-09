"""Postgres connection helpers with tenant RLS context."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def database_url(*, admin: bool = False) -> str:
    if admin:
        return os.environ.get(
            "ADMIN_DATABASE_URL",
            os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@db:5432/aiorg"),
        )
    return os.environ.get("DATABASE_URL", "postgresql://app_user:app_user@db:5432/aiorg")


@contextmanager
def connect(
    *,
    tenant_id: UUID | str | None = None,
    admin: bool = False,
) -> Iterator[psycopg.Connection]:
    conn = psycopg.connect(database_url(admin=admin), row_factory=dict_row, autocommit=False)
    try:
        if tenant_id is not None:
            with conn.cursor() as cur:
                cur.execute(
                    "select set_config('app.current_tenant_id', %s, true)",
                    (str(tenant_id),),
                )
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def jsonb(value: Any) -> Jsonb:
    return Jsonb(value)
