from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lc_service.config import Settings
from lc_service.main import create_app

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


@pytest.fixture
def app(make_settings: Callable[..., Settings]) -> FastAPI:
    return create_app(make_settings())


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c
