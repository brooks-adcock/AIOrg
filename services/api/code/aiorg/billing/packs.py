"""Prepaid AIOrg Token pack catalog and volume-bonus calculation."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from aiorg.metering import AIORG_TOKENS_PER_USD

CUSTOM_MIN_USD = Decimal("25")
CUSTOM_MAX_USD = Decimal("100000")

CATALOG_PACK_IDS = frozenset(
    {"starter_100", "growth_500", "scale_2000", "enterprise_10000"},
)

TOKEN_PACKS: list[dict[str, Any]] = [
    {
        "pack_id": "starter_100",
        "name": "Starter Pack",
        "paid_usd": Decimal("100"),
        "bonus_pct": Decimal("0"),
        "tokens_granted": Decimal("1000000"),
        "usd_equivalent_value": Decimal("100"),
    },
    {
        "pack_id": "growth_500",
        "name": "Growth Pack",
        "paid_usd": Decimal("500"),
        "bonus_pct": Decimal("5"),
        "tokens_granted": Decimal("5250000"),
        "usd_equivalent_value": Decimal("525"),
    },
    {
        "pack_id": "scale_2000",
        "name": "Scale Pack",
        "paid_usd": Decimal("2000"),
        "bonus_pct": Decimal("10"),
        "tokens_granted": Decimal("22000000"),
        "usd_equivalent_value": Decimal("2200"),
    },
    {
        "pack_id": "enterprise_10000",
        "name": "Enterprise Pack",
        "paid_usd": Decimal("10000"),
        "bonus_pct": Decimal("15"),
        "tokens_granted": Decimal("115000000"),
        "usd_equivalent_value": Decimal("11500"),
    },
]

_PACK_BY_ID: dict[str, dict[str, Any]] = {p["pack_id"]: p for p in TOKEN_PACKS}


def bonus_pct_for_amount(paid_usd: Decimal) -> Decimal:
    paid = Decimal(str(paid_usd))
    if paid < Decimal("500"):
        return Decimal("0")
    if paid < Decimal("2000"):
        return Decimal("5")
    if paid < Decimal("10000"):
        return Decimal("10")
    return Decimal("15")


def calculate_pack_tokens(
    pack_id: str,
    custom_amount_usd: Decimal | float | int | None = None,
) -> dict[str, Any]:
    if pack_id == "custom":
        if custom_amount_usd is None:
            raise ValueError("custom_amount_usd is required for custom packs")
        paid = Decimal(str(custom_amount_usd))
        if paid < CUSTOM_MIN_USD or paid > CUSTOM_MAX_USD:
            raise ValueError(
                f"custom_amount_usd must be between {CUSTOM_MIN_USD} and {CUSTOM_MAX_USD}",
            )
        bonus_pct = bonus_pct_for_amount(paid)
        usd_equiv = (paid * (Decimal("1") + bonus_pct / Decimal("100"))).quantize(
            Decimal("0.01"),
        )
        tokens = (usd_equiv * AIORG_TOKENS_PER_USD).quantize(Decimal("0.01"))
        return {
            "pack_id": "custom",
            "name": "Custom Pack",
            "paid_usd": paid,
            "bonus_pct": bonus_pct,
            "tokens_granted": tokens,
            "usd_equivalent_value": usd_equiv,
        }

    catalog = _PACK_BY_ID.get(pack_id)
    if catalog is None:
        raise ValueError(f"unknown pack_id: {pack_id}")

    return dict(catalog)


def serialize_pack(pack: dict[str, Any]) -> dict[str, Any]:
    return {
        "pack_id": pack["pack_id"],
        "name": pack["name"],
        "paid_usd": float(Decimal(str(pack["paid_usd"]))),
        "bonus_pct": float(Decimal(str(pack["bonus_pct"]))),
        "tokens_granted": float(Decimal(str(pack["tokens_granted"]))),
        "usd_equivalent_value": float(Decimal(str(pack["usd_equivalent_value"]))),
    }


def packs_payload() -> dict[str, Any]:
    return {
        "catalog": [serialize_pack(p) for p in TOKEN_PACKS],
        "custom_limits": {
            "min_usd": float(CUSTOM_MIN_USD),
            "max_usd": float(CUSTOM_MAX_USD),
        },
    }
