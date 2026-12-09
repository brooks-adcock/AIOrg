from __future__ import annotations

import os
import sys
from pathlib import Path

# Ensure /app/code (or local checkout) is importable when pytest is invoked
# without the API start.sh PYTHONPATH export.
_CODE_ROOT = Path(__file__).resolve().parents[1]
if str(_CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(_CODE_ROOT))

import pytest

from aiorg.seed import seed_dogfood


@pytest.fixture(scope="session", autouse=True)
def _ensure_dogfood() -> None:
    os.environ.setdefault("APP_ENV", "local")
    os.environ.setdefault("AUTH_MODE", "dev_bypass")
    os.environ.setdefault("ALLOW_UNSIGNED_WEBHOOKS", "1")
    seed_dogfood()
