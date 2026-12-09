from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from aiorg import db
from aiorg.metering import UsageEvent, usage_meter
from aiorg.seed import TENANT_SLUG
from aiorg.uuid7 import uuid7
from specialist_agents.tavus_sdr import _extract_duration_sec


def test_record_inserts_usage_event() -> None:
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute("select id from tenants where slug = %s", (TENANT_SLUG,))
            tenant_id = cur.fetchone()["id"]
        event_id = usage_meter.record(
            conn,
            UsageEvent(
                tenant_id=tenant_id,
                provider="tavus",
                meter_kind="video_seconds",
                quantity=42,
                unit="second",
                source_type="agent_session",
                source_id=uuid7(),
                metadata={"variant_key": "A"},
            ),
        )
        with conn.cursor() as cur:
            cur.execute("select quantity, metadata from usage_events where id = %s", (event_id,))
            row = cur.fetchone()
    assert float(row["quantity"]) == 42
    assert row["metadata"]["variant_key"] == "A"


def test_duration_fallback_capped_by_max() -> None:
    created = datetime.now(timezone.utc) - timedelta(hours=3)
    duration = _extract_duration_sec(
        {},
        {"created_at": created},
        transcript_rows=[],
        max_duration_sec=300,
    )
    assert duration == 300


def test_duration_from_transcript_turns() -> None:
    duration = _extract_duration_sec(
        {},
        {},
        transcript_rows=[
            {"seconds_from_start": 10, "duration": 5},
            {"seconds_from_start": 40, "duration": 12},
        ],
        max_duration_sec=300,
    )
    assert duration == 52
