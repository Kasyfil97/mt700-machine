from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lc_service.config import Settings
from lc_service.kb import KBLoadError, KBRegistry, load_kb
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


def test_default_kb_dir_is_repo_knowledge_base(
    local_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tanpa LC_KB_DIR, aplikasi memuat ``knowledge_base`` (relatif terhadap cwd) dan start."""
    repo_root = Path(__file__).resolve().parents[2]
    monkeypatch.chdir(repo_root)
    env = {k: v for k, v in local_env.items() if k != "LC_KB_DIR"}
    settings = Settings.from_env(env)
    assert settings.kb_dir == Path("knowledge_base")
    with TestClient(create_app(settings)) as c:
        registry = c.app.state.kb_registry  # type: ignore[attr-defined]
        assert registry.root == Path("knowledge_base")
        resp = c.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["kb"]["content_sha256"] == load_kb(repo_root / "knowledge_base").content_sha256
    assert {"version": "2026.1", "status": "draft"} in body["kb"]["rule_sets"]


def test_startup_fails_with_missing_kb(make_settings: Callable[..., Settings], tmp_path: Path) -> None:
    app = create_app(make_settings(LC_KB_DIR=str(tmp_path / "missing")))
    with pytest.raises(KBLoadError, match="folder tidak ditemukan"):
        with TestClient(app):
            pass
