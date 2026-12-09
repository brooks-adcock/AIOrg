"""Unified usage metering. Enforcement is stubbed; recording is real."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID

from aiorg import db
from aiorg.uuid7 import uuid7


@dataclass
class UsageEvent:
    tenant_id: UUID
    provider: str
    meter_kind: str
    quantity: Decimal | int | float
    unit: str
    source_type: str
    source_id: UUID | None = None
    agent_id: UUID | None = None
    agent_version_id: UUID | None = None
    unit_cost_usd: Decimal | float = 0
    metadata: dict[str, Any] = field(default_factory=dict)


class UsageMeter:
    """Tenant usage gate + ledger.

    `check_allowance` always returns True until billing caps are wired.
    """

    def check_allowance(self, conn, *, tenant_id: UUID, agent_id: UUID | None = None) -> bool:
        return True

    def record(self, conn, event: UsageEvent) -> UUID:
        event_id = uuid7()
        quantity = Decimal(str(event.quantity))
        unit_cost = Decimal(str(event.unit_cost_usd))
        cost = (quantity * unit_cost).quantize(Decimal("0.000001"))
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into usage_events (
                  id, tenant_id, agent_id, agent_version_id, source_type, source_id,
                  provider, meter_kind, quantity, unit, unit_cost_usd, cost_usd, metadata
                ) values (
                  %s, %s, %s, %s, %s, %s,
                  %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    event_id,
                    event.tenant_id,
                    event.agent_id,
                    event.agent_version_id,
                    event.source_type,
                    event.source_id,
                    event.provider,
                    event.meter_kind,
                    quantity,
                    event.unit,
                    unit_cost,
                    cost,
                    db.jsonb(event.metadata),
                ),
            )
        return event_id


usage_meter = UsageMeter()
