from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from lc_core.config import Settings

FIXTURES_DIR = Path(__file__).parent / "fixtures"
SYNTHETIC_KB_DIR = FIXTURES_DIR / "synthetic" / "kb"
VALID_KB_DIR = SYNTHETIC_KB_DIR / "valid"
BROKEN_KB_DIR = SYNTHETIC_KB_DIR / "broken"

TEST_HMAC_KEY = "k" * 40


@pytest.fixture
def local_env() -> dict[str, str]:
    """Environment minimal untuk lingkungan lokal tanpa autentikasi."""
    return {
        "LC_ENVIRONMENT": "local",
        "LC_AUTH_DISABLED": "true",
        "LC_KB_DIR": str(VALID_KB_DIR),
        "LC_HMAC_KEY_ID": "test-1",
        "LC_HMAC_KEY": TEST_HMAC_KEY,
    }


@pytest.fixture
def make_settings(local_env: dict[str, str]) -> Callable[..., Settings]:
    def factory(**overrides: str) -> Settings:
        return Settings.from_env({**local_env, **overrides})

    return factory
