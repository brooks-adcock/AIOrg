from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from aiorg import db

router = APIRouter(tags=["health"])


@router.get("/healthz")
@router.get("/v1/health")
def health():
    try:
        with db.connect() as conn:
            with conn.cursor() as cur:
                cur.execute("select 1 as ok")
                ok_db = cur.fetchone()["ok"] == 1
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(
            status_code=503,
            content={"ok": False, "database": False, "error": str(exc)},
        )
    if not ok_db:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "database": False},
        )
    return {"ok": True, "database": True}
