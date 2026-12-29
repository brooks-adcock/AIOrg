"""Unified usage metering with AIOrg Token cost+ burn and allowance gates."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID

from aiorg import db
from aiorg.uuid7 import uuid7

log = logging.getLogger(__name__)

AIORG_TOKENS_PER_USD = Decimal("10000")
DEFAULT_MARGIN_PCT = Decimal("30.00")
_RATE_CACHE_TTL_SECONDS = 30.0

_DEFAULT_PROVIDER_BASE_COST_ROWS: tuple[dict[str, Any], ...] = (
    {
        "meter_key": "anthropic:claude-sonnet-4-6:input",
        "provider": "anthropic",
        "meter_kind": "llm_input_tokens",
        "unit": "token",
        "display_unit": "1M tokens",
        "display_multiplier": Decimal("1000000"),
        "raw_unit_cost_usd": Decimal("0.0000030000"),
        "source": "catalog",
    },
    {
        "meter_key": "anthropic:claude-sonnet-4-6:output",
        "provider": "anthropic",
        "meter_kind": "llm_output_tokens",
        "unit": "token",
        "display_unit": "1M tokens",
        "display_multiplier": Decimal("1000000"),
        "raw_unit_cost_usd": Decimal("0.0000150000"),
        "source": "catalog",
    },
    {
        "meter_key": "anthropic:claude-opus-4-6:input",
        "provider": "anthropic",
        "meter_kind": "llm_input_tokens",
        "unit": "token",
        "display_unit": "1M tokens",
        "display_multiplier": Decimal("1000000"),
        "raw_unit_cost_usd": Decimal("0.0000150000"),
        "source": "catalog",
    },
    {
        "meter_key": "anthropic:claude-opus-4-6:output",
        "provider": "anthropic",
        "meter_kind": "llm_output_tokens",
        "unit": "token",
        "display_unit": "1M tokens",
        "display_multiplier": Decimal("1000000"),
        "raw_unit_cost_usd": Decimal("0.0000750000"),
        "source": "catalog",
    },
    {
        "meter_key": "google:gemini-2.5-pro:input",
        "provider": "google",
        "meter_kind": "llm_input_tokens",
        "unit": "token",
        "display_unit": "1M tokens",
        "display_multiplier": Decimal("1000000"),
        "raw_unit_cost_usd": Decimal("0.0000012500"),
        "source": "catalog",
    },
    {
        "meter_key": "google:gemini-2.5-pro:output",
        "provider": "google",
        "meter_kind": "llm_output_tokens",
        "unit": "token",
        "display_unit": "1M tokens",
        "display_multiplier": Decimal("1000000"),
        "raw_unit_cost_usd": Decimal("0.0000100000"),
        "source": "catalog",
    },
    {
        "meter_key": "google:gemini-2.5-flash:input",
        "provider": "google",
        "meter_kind": "llm_input_tokens",
        "unit": "token",
        "display_unit": "1M tokens",
        "display_multiplier": Decimal("1000000"),
        "raw_unit_cost_usd": Decimal("0.0000003000"),
        "source": "catalog",
    },
    {
        "meter_key": "google:gemini-2.5-flash:output",
        "provider": "google",
        "meter_kind": "llm_output_tokens",
        "unit": "token",
        "display_unit": "1M tokens",
        "display_multiplier": Decimal("1000000"),
        "raw_unit_cost_usd": Decimal("0.0000025000"),
        "source": "catalog",
    },
    {
        "meter_key": "tavus:video_seconds",
        "provider": "tavus",
        "meter_kind": "video_seconds",
        "unit": "second",
        "display_unit": "minute",
        "display_multiplier": Decimal("60"),
        "raw_unit_cost_usd": Decimal("0.0055000000"),
        "source": "catalog",
    },
    {
        "meter_key": "aws:lambda_gb_seconds",
        "provider": "aws",
        "meter_kind": "lambda_gb_seconds",
        "unit": "gb_second",
        "display_unit": "1,000 GB-sec",
        "display_multiplier": Decimal("1000"),
        "raw_unit_cost_usd": Decimal("0.0000166667"),
        "source": "catalog",
    },
    {
        "meter_key": "aws:document_commit",
        "provider": "aws",
        "meter_kind": "document_commit",
        "unit": "commit",
        "display_unit": "1,000 commits",
        "display_multiplier": Decimal("1000"),
        "raw_unit_cost_usd": Decimal("0.0000100000"),
        "source": "catalog",
    },
    {
        "meter_key": "aws:document_kilobytes",
        "provider": "aws",
        "meter_kind": "document_kilobytes",
        "unit": "kilobyte",
        "display_unit": "1 MB",
        "display_multiplier": Decimal("1024"),
        "raw_unit_cost_usd": Decimal("0.0000002500"),
        "source": "catalog",
    },
    {
        "meter_key": "aws:embedding_tokens",
        "provider": "aws",
        "meter_kind": "embedding_tokens",
        "unit": "token",
        "display_unit": "1M tokens",
        "display_multiplier": Decimal("1000000"),
        "raw_unit_cost_usd": Decimal("0.0000001000"),
        "source": "catalog",
    },
    {
        "meter_key": "aws:aurora_data_api_request",
        "provider": "aws",
        "meter_kind": "aurora_data_api_request",
        "unit": "request",
        "display_unit": "1M requests",
        "display_multiplier": Decimal("1000000"),
        "raw_unit_cost_usd": Decimal("0.0000003500"),
        "source": "catalog",
    },
)

DEFAULT_PROVIDER_BASE_COSTS: dict[str, dict[str, Any]] = {
    row["meter_key"]: dict(row) for row in _DEFAULT_PROVIDER_BASE_COST_ROWS
}

_rate_cache: dict[str, tuple[Decimal | None, float]] = {}

_FIXED_METER_KEYS: dict[str, str] = {
    "video_seconds": "tavus:video_seconds",
    "lambda_gb_seconds": "aws:lambda_gb_seconds",
    "document_commit": "aws:document_commit",
    "document_kilobytes": "aws:document_kilobytes",
    "embedding_tokens": "aws:embedding_tokens",
    "aurora_data_api_request": "aws:aurora_data_api_request",
}


class AllowanceExceededError(PermissionError):
    """Raised when a tenant has no remaining AIOrg Token allowance."""


def invalidate_rate_cache() -> None:
    """Clear the single in-memory provider base cost TTL cache."""
    _rate_cache.clear()


def _catalog_raw_unit_cost(meter_key: str) -> Decimal | None:
    row = DEFAULT_PROVIDER_BASE_COSTS.get(meter_key)
    if row is None:
        return None
    return Decimal(str(row["raw_unit_cost_usd"]))


def _query_provider_base_cost(conn, meter_key: str) -> Decimal | None:
    with conn.cursor() as cur:
        cur.execute(
            "select raw_unit_cost_usd from provider_base_costs where meter_key = %s",
            (meter_key,),
        )
        row = cur.fetchone()
    if row is not None:
        return Decimal(str(row["raw_unit_cost_usd"]))
    return _catalog_raw_unit_cost(meter_key)


def get_provider_base_cost(conn, meter_key: str) -> Decimal | None:
    """Resolve raw vendor unit cost for a meter key (DB TTL cache + catalog fallback)."""
    now = time.monotonic()
    cached = _rate_cache.get(meter_key)
    if cached is not None and cached[1] > now:
        return cached[0]

    resolved: Decimal | None
    if conn is not None:
        resolved = _query_provider_base_cost(conn, meter_key)
    else:
        try:
            with db.connect() as read_conn:
                resolved = _query_provider_base_cost(read_conn, meter_key)
        except Exception:
            resolved = _catalog_raw_unit_cost(meter_key)

    _rate_cache[meter_key] = (resolved, now + _RATE_CACHE_TTL_SECONDS)
    return resolved


def _catalog_provider_for_model(provider: str, model: str) -> str:
    if provider == "bedrock" and model.startswith("claude"):
        return "anthropic"
    if provider == "local_deterministic":
        if model.startswith("claude"):
            return "anthropic"
        if model.startswith("gemini"):
            return "google"
    return provider


def resolve_meter_key(
    provider: str,
    meter_kind: str,
    metadata: dict[str, Any] | None = None,
) -> str | None:
    meta = metadata or {}
    if meter_kind in ("llm_input_tokens", "llm_output_tokens"):
        model = meta.get("model")
        if model:
            canonical = _catalog_provider_for_model(provider, str(model))
            direction = "input" if meter_kind == "llm_input_tokens" else "output"
            return f"{canonical}:{model}:{direction}"
    return _FIXED_METER_KEYS.get(meter_kind)


def _resolve_raw_unit_cost(conn, event: UsageEvent) -> tuple[Decimal, str | None]:
    meter_key = event.meter_key or resolve_meter_key(
        event.provider,
        event.meter_kind,
        event.metadata,
    )
    if event.raw_unit_cost_usd is not None:
        return Decimal(str(event.raw_unit_cost_usd)), meter_key
    if meter_key:
        catalog_or_db = get_provider_base_cost(conn, meter_key)
        if catalog_or_db is not None:
            return catalog_or_db, meter_key
    if event.unit_cost_usd is not None:
        explicit = Decimal(str(event.unit_cost_usd))
        if explicit > 0:
            return explicit, meter_key
    return Decimal("0"), meter_key


def _margin_divisor(effective_margin_pct: Decimal) -> Decimal:
    divisor = Decimal("1") - (effective_margin_pct / Decimal("100"))
    if divisor <= 0:
        return Decimal("1")
    return divisor


def _run_post_commit_auto_reload(tenant_id: UUID) -> None:
    try:
        from aiorg import billing

        billing.run_post_commit_auto_reload(tenant_id=tenant_id)
    except Exception:
        log.warning(
            "post-commit auto-reload failed for tenant %s",
            tenant_id,
            exc_info=True,
        )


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
    unit_cost_usd: Decimal | float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    meter_key: str | None = None
    raw_unit_cost_usd: Decimal | float | None = None


class UsageMeter:
    """Tenant usage gate + holistic AIOrg Token ledger."""

    def check_allowance(
        self,
        conn,
        *,
        tenant_id: UUID,
        agent_id: UUID | None = None,
    ) -> bool:
        del agent_id
        with conn.cursor() as cur:
            cur.execute("select * from get_tenant_billing_state(%s::uuid)", (tenant_id,))
            row = cur.fetchone()
        if row is None or row["status"] != "active":
            return False
        if Decimal(str(row["token_balance"])) <= 0:
            return False
        monthly_budget = row["monthly_token_budget"]
        if monthly_budget is not None:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select coalesce(sum(aiorg_tokens), 0) as used
                    from usage_events
                    where tenant_id = %s
                      and created_at >= date_trunc('month', now())
                    """,
                    (tenant_id,),
                )
                used_row = cur.fetchone()
            used = Decimal(str((used_row or {}).get("used", 0)))
            if used >= Decimal(str(monthly_budget)):
                return False
        return True

    def require_allowance(
        self,
        conn,
        *,
        tenant_id: UUID,
        agent_id: UUID | None = None,
    ) -> None:
        if not self.check_allowance(conn, tenant_id=tenant_id, agent_id=agent_id):
            raise AllowanceExceededError(
                "Usage allowance exceeded: insufficient AIOrg Token balance or inactive tenant.",
            )

    def record_compute(
        self,
        conn,
        *,
        tenant_id: UUID,
        duration_seconds: float,
        source_id: UUID | None = None,
        memory_gb: Decimal = Decimal("1.0"),
        agent_id: UUID | None = None,
        agent_version_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> UUID:
        gb_seconds = max(
            Decimal("0.01"),
            (Decimal(str(max(duration_seconds, 0.0))) * memory_gb).quantize(Decimal("0.001")),
        )
        return self.record(
            conn,
            UsageEvent(
                tenant_id=tenant_id,
                provider="aws",
                meter_kind="lambda_gb_seconds",
                meter_key="aws:lambda_gb_seconds",
                quantity=gb_seconds,
                unit="gb_second",
                source_type="compute",
                source_id=source_id,
                agent_id=agent_id,
                agent_version_id=agent_version_id,
                metadata=dict(metadata or {}),
            ),
        )

    def record(self, conn, event: UsageEvent) -> UUID:
        event_id = uuid7()
        quantity = Decimal(str(event.quantity))
        raw_unit_cost, _meter_key = _resolve_raw_unit_cost(conn, event)

        with conn.cursor() as cur:
            cur.execute(
                "select get_tenant_effective_margin(%s) as effective_margin_pct",
                (event.tenant_id,),
            )
            margin_row = cur.fetchone()
        effective_margin_pct = (
            Decimal(str(margin_row["effective_margin_pct"]))
            if margin_row and margin_row.get("effective_margin_pct") is not None
            else DEFAULT_MARGIN_PCT
        )
        margin_divisor = _margin_divisor(effective_margin_pct)

        raw_cost_usd = (quantity * raw_unit_cost).quantize(Decimal("0.000001"))
        cost_usd = (raw_cost_usd / margin_divisor).quantize(Decimal("0.000001"))
        billed_unit_cost_usd = (raw_unit_cost / margin_divisor).quantize(Decimal("0.000001"))
        aiorg_tokens = (cost_usd * AIORG_TOKENS_PER_USD).quantize(Decimal("0.01"))

        with conn.cursor() as cur:
            cur.execute(
                """
                insert into usage_events (
                  id, tenant_id, agent_id, agent_version_id, source_type, source_id,
                  provider, meter_kind, quantity, unit, unit_cost_usd, cost_usd,
                  raw_cost_usd, aiorg_tokens, margin_pct, metadata
                ) values (
                  %s, %s, %s, %s, %s, %s,
                  %s, %s, %s, %s, %s, %s,
                  %s, %s, %s, %s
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
                    billed_unit_cost_usd,
                    cost_usd,
                    raw_cost_usd,
                    aiorg_tokens,
                    effective_margin_pct,
                    db.jsonb(event.metadata),
                ),
            )

        if aiorg_tokens > 0:
            with conn.cursor() as cur:
                cur.execute(
                    "select * from apply_tenant_token_delta(%s::uuid, %s::numeric)",
                    (event.tenant_id, -aiorg_tokens),
                )
                delta_row = cur.fetchone()
            ledger_id = uuid7()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into billing_ledger_entries (
                      id, tenant_id, entry_type, amount_tokens, balance_after_tokens,
                      usage_event_id, description, metadata
                    ) values (
                      %s, %s, 'usage_debit', %s, %s,
                      %s, %s, %s
                    )
                    """,
                    (
                        ledger_id,
                        event.tenant_id,
                        -aiorg_tokens,
                        delta_row["balance_after_tokens"],
                        event_id,
                        f"{event.source_type}:{event.meter_kind}",
                        db.jsonb(event.metadata),
                    ),
                )
            if delta_row is not None and _should_trigger_auto_reload(delta_row):
                tenant_id = event.tenant_id
                db.after_commit(conn, lambda tid=tenant_id: _run_post_commit_auto_reload(tid))

        return event_id


def _should_trigger_auto_reload(delta_row: dict[str, Any]) -> bool:
    if not delta_row.get("auto_reload_enabled"):
        return False
    if not delta_row.get("stripe_customer_id") or not delta_row.get("stripe_default_payment_method_id"):
        return False
    prev_balance = Decimal(str(delta_row.get("previous_balance_tokens") or 0))
    new_balance = Decimal(str(delta_row.get("balance_after_tokens") or 0))
    threshold = Decimal(str(delta_row.get("auto_reload_threshold_tokens") or 0))
    return prev_balance >= threshold and new_balance < threshold


usage_meter = UsageMeter()
