from __future__ import annotations

import pytest
from pydantic import ValidationError

from specialist_agents.tavus_sdr import _select_variant
from handlers.embed import SdrAgentConfig


def test_weighted_ab_selection_override() -> None:
    config = {
        "variants": {
            "A": {"weight": 1, "prompt": "a"},
            "B": {"weight": 99, "prompt": "b"},
        }
    }
    key, variant = _select_variant(config, "A")
    assert key == "A"
    assert variant["prompt"] == "a"


def test_invalid_variant_override() -> None:
    config = {"variants": {"A": {"weight": 1, "prompt": "a"}}}
    with pytest.raises(ValueError, match="unknown variant"):
        _select_variant(config, "C")


def test_config_rejects_all_zero_weights() -> None:
    with pytest.raises(ValidationError):
        SdrAgentConfig.model_validate(
            {
                "max_duration_sec": 300,
                "variants": {
                    "A": {"weight": 0, "prompt": "a"},
                    "B": {"weight": 0, "prompt": "b"},
                },
            }
        )


def test_config_requires_prompt() -> None:
    with pytest.raises(ValidationError):
        SdrAgentConfig.model_validate(
            {
                "variants": {
                    "A": {"weight": 1, "prompt": "   "},
                }
            }
        )
