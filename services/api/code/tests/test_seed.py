from __future__ import annotations

from aiorg import db
from aiorg.seed import ENABLEMENT_PATH, SDR_AGENT_SLUG, TENANT_SLUG, seed_dogfood


def test_dogfood_seed_idempotent() -> None:
    first = seed_dogfood()
    second = seed_dogfood()
    assert first["tenant_id"] == second["tenant_id"]
    assert first["agent_id"] == second["agent_id"]
    assert first["embed_public_key"] == second["embed_public_key"]


def test_enablement_edge_triggers_run_false() -> None:
    seed = seed_dogfood()
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select avs.triggers_run, avs.slot_name, c.path
                from agents a
                join agent_versions av on av.id = a.active_version_id
                join agent_version_sources avs on avs.agent_version_id = av.id
                join contexts c on c.id = avs.source_context_id
                where a.tenant_id = %s and a.slug = %s
                """,
                (seed["tenant_id"], SDR_AGENT_SLUG),
            )
            row = cur.fetchone()
    assert row["slot_name"] == "enablement_context"
    assert row["triggers_run"] is False
    assert row["path"] == ENABLEMENT_PATH
    assert seed["tenant_slug"] == TENANT_SLUG
