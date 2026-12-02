from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lc_service.config import Settings
from lc_service.kb import KBLoadError, KBRegistry
from lc_service.main import create_app
from tests.conftest import BROKEN_KB_DIR, VALID_KB_DIR


def test_health_reports_kb_versions(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["kb"]["extraction_version"] == "2026.12.1"
    assert {"version": "2026.1", "status": "draft"} in body["kb"]["rule_sets"]
    assert len(body["kb"]["content_sha256"]) == 64
    assert resp.headers["X-Trace-ID"]


def test_lifespan_loads_registry(client: TestClient) -> None:
    registry = client.app.state.kb_registry  # type: ignore[attr-defined]
    assert isinstance(registry, KBRegistry)
    assert registry.root == VALID_KB_DIR


def test_injected_registry_is_used(make_settings: Callable[..., Settings]) -> None:
    registry = KBRegistry(VALID_KB_DIR)
    app = create_app(make_settings(LC_KB_DIR="does-not-exist"), kb_registry=registry)
    with TestClient(app) as c:
        assert c.app.state.kb_registry is registry  # type: ignore[attr-defined]
        assert c.get("/health").status_code == 200


def test_startup_fails_with_invalid_kb(make_settings: Callable[..., Settings], tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    shutil.copytree(VALID_KB_DIR, kb)
    shutil.copytree(BROKEN_KB_DIR / "duplicate_key", kb, dirs_exist_ok=True)
    app = create_app(make_settings(LC_KB_DIR=str(kb)))
    with pytest.raises(KBLoadError):
        with TestClient(app):
            pass


def test_startup_fails_with_missing_kb(make_settings: Callable[..., Settings], tmp_path: Path) -> None:
    app = create_app(make_settings(LC_KB_DIR=str(tmp_path / "missing")))
    with pytest.raises(KBLoadError, match="folder tidak ditemukan"):
        with TestClient(app):
            pass
