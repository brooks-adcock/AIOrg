from __future__ import annotations

import asyncio
from uuid import UUID

from aiorg import commit, db
from aiorg.seed import PROSPECT_CALLS_PATH, seed_dogfood
from aiorg.uuid7 import uuid7
from specialist_agents.tavus_sdr import TavusSdrHandler


def test_empty_transcript_defers_without_lockout() -> None:
    async def _run() -> None:
        seed = seed_dogfood()
        tenant_id = UUID(seed["tenant_id"])
        agent_id = UUID(seed["agent_id"])
        version_id = UUID(seed["agent_version_id"])
        conversation_id = f"test-empty-{uuid7()}"
        session_id = uuid7()

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into agent_sessions (
                      id, tenant_id, agent_id, agent_version_id, variant_key,
                      external_session_id, pinned_source_version_ids, status, metadata
                    ) values (%s, %s, %s, %s, 'A', %s, '[]'::jsonb, 'active', %s)
                    """,
                    (
                        session_id,
                        tenant_id,
                        agent_id,
                        version_id,
                        conversation_id,
                        db.jsonb({"max_duration_sec": 300}),
                    ),
                )

        handler = TavusSdrHandler()
        first = await handler.complete_session(
            tenant_id=tenant_id,
            session_id=session_id,
            transcript_payload={"properties": {"transcript": []}},
            poll_if_needed=False,
        )
        assert first["status"] == "pending_transcript"

        second = await handler.complete_session(
            tenant_id=tenant_id,
            session_id=session_id,
            transcript_payload={
                "properties": {
                    "transcript": [
                        {
                            "role": "user",
                            "content": "hello",
                            "seconds_from_start": 0,
                            "duration": 1,
                        },
                        {
                            "role": "assistant",
                            "content": "hi",
                            "seconds_from_start": 1,
                            "duration": 2,
                        },
                    ]
                }
            },
            poll_if_needed=False,
        )
        assert second["status"] == "completed"
        assert second["deduped"] is False

        third = await handler.complete_session(
            tenant_id=tenant_id,
            session_id=session_id,
            transcript_payload={
                "properties": {"transcript": [{"role": "user", "content": "again"}]}
            },
            poll_if_needed=False,
        )
        assert third["deduped"] is True

    asyncio.run(_run())


def test_metadata_patch_reaches_mark_wave() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = %s",
                (tenant_id, PROSPECT_CALLS_PATH),
            )
            collection_id = cur.fetchone()["id"]
        context_id, _ = commit.create_collection_child_document(
            conn,
            tenant_id=tenant_id,
            parent_collection_id=collection_id,
            path=f"raw/prospect-calls/meta-{uuid7()}",
            title="meta patch test",
            markdown="# hi\n",
            actor_type="human",
            actor_id="test",
            metadata={"call_type": "prospect", "source": "test"},
        )
        with conn.cursor() as cur:
            cur.execute(
                "select metadata from contexts where id = %s",
                (context_id,),
            )
            row = cur.fetchone()
    assert row["metadata"]["call_type"] == "prospect"


def test_rls_blocks_cross_tenant_reads() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    other_tenant = uuid7()
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into tenants (id, slug, name)
                values (%s, %s, %s)
                on conflict (slug) do update set name = excluded.name
                returning id
                """,
                (other_tenant, f"other-{str(other_tenant)[:8]}", "Other"),
            )
            other_id = cur.fetchone()["id"]

    with db.connect(tenant_id=other_id) as conn:
        with conn.cursor() as cur:
            cur.execute("select count(*) as n from agents where tenant_id = %s", (tenant_id,))
            count = cur.fetchone()["n"]
    assert count == 0

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute("select count(*) as n from agents where tenant_id = %s", (tenant_id,))
            count = cur.fetchone()["n"]
    assert count >= 1
