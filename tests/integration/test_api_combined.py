"""``POST /v1/gabungan`` dan reload KB admin (U12, origin R36, R41, R42, R45, R47)."""

from __future__ import annotations

import json
import logging
import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lc_service import pipeline
from lc_service.contract import load_contract
from lc_service.kb import KBRegistry
from lc_service.llm import FakeClassifier
from lc_service.security import ROLE_ADMIN, ROLE_GABUNGAN
from tests.integration.api_support import (
    CLAUSE_SNIPPETS,
    CLIENT_AZP,
    bearer,
    local_env,
    mt700_pdf,
    mt707_pdf,
    multipart_files,
    repo_kb_dir,
)
from tests.integration.conftest import SAMPLE_PDFS, requires_samples

URL = "/v1/gabungan"
AUTH = bearer(ROLE_GABUNGAN)
SHA256 = re.compile(r"^[0-9a-f]{64}$")


@pytest.fixture
def client(make_app):
    with TestClient(make_app()) as c:
        yield c


def _post(client: TestClient, *pdfs: bytes, statuses: dict | None = None, headers=None):
    data = {"status_amandemen": json.dumps(statuses)} if statuses is not None else {}
    return client.post(URL, files=multipart_files(*pdfs), data=data, headers=headers or AUTH)


def test_combined_returns_contract_requirements_and_audit(client: TestClient) -> None:
    resp = _post(client, mt700_pdf(), mt707_pdf(number=1), statuses={"1": "pending"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"tahap1", "tahap2", "stage2_error", "audit"}
    assert body["stage2_error"] is None

    contract = load_contract(body["tahap1"])
    result = body["tahap2"]
    assert [c["candidate_id"] for c in result["candidates"]] == [c.id for c in contract.candidates] == ["k0", "k1"]
    assert result["verification"]["status"] == "parser_output"
    assert result["verification"]["submitted_by"] == CLIENT_AZP

    audit = body["audit"]
    assert audit["flow"] == "gabungan"
    assert audit["caller_azp"] == CLIENT_AZP
    assert audit["request_id"] == resp.headers["X-Trace-ID"]
    assert audit["input_sha256"] == audit["contract_input_sha256"] == contract.input_sha256
    versions = audit["versions"]
    # Satu snapshot KB untuk kedua tahap (R45).
    assert versions["kb_snapshot_sha256"] == result["stamps"]["kb_snapshot_sha256"]
    assert versions["extraction_kb"] == result["stamps"]["extraction_kb"] == result["stamps"]["tahap1_extraction_kb"]
    assert versions["rule_set"]["version"] == "2026.1"
    assert {v["model_id"] for v in versions["llm"]} == {"fake-model"}


def test_stage1_error_is_still_rejected(client: TestClient) -> None:
    resp = _post(client, mt700_pdf(), mt700_pdf())
    assert resp.status_code == 422
    assert resp.json()["code"] == "mt700_lebih_dari_satu"


def test_rule_set_selection_error_keeps_stage1_result(client: TestClient) -> None:
    resp = _post(client, mt700_pdf(replace={"UCP LATEST VERSION": "ISP LATEST VERSION"}))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["tahap2"] is None
    error = body["stage2_error"]
    assert error["status"] == 422 and error["code"] == "rule_set_tidak_ditemukan"
    assert error["type"] == "urn:lc-service:problem:rule_set_tidak_ditemukan"
    assert error["trace_id"] == resp.headers["X-Trace-ID"]
    assert "ISP" not in json.dumps(error)
    assert load_contract(body["tahap1"]).identity.applicable_rules == "ISP LATEST VERSION"
    assert body["audit"]["versions"]["rule_set"] is None


def test_unexpected_stage2_failure_keeps_stage1_result(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from lc_service.api import combined

    async def boom(*args, **kwargs):
        raise RuntimeError("SIGNED COMMERCIAL INVOICE bocor")

    monkeypatch.setattr(combined, "execute_stage2", boom)
    caplog.set_level(logging.DEBUG)
    resp = _post(client, mt700_pdf())
    assert resp.status_code == 200
    body = resp.json()
    assert body["tahap2"] is None
    assert body["stage2_error"]["code"] == "kesalahan_internal" and body["stage2_error"]["status"] == 500
    assert "bocor" not in resp.text
    assert all("bocor" not in r.getMessage() for r in caplog.records)


def test_admin_reload_during_request_does_not_change_recorded_versions(
    make_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb_dir = tmp_path / "kb"
    shutil.copytree(repo_kb_dir(), kb_dir)
    registry = KBRegistry(kb_dir)
    old = registry.current()
    original = pipeline.run_stage1

    async def run_stage1_with_reload(*args, **kwargs):
        # Admin mengubah KB dan me-reload saat request ini sedang berjalan.
        manifest = kb_dir / "extraction" / "manifest.yaml"
        manifest.write_text(manifest.read_text(encoding="utf-8") + "\n# perubahan admin\n", encoding="utf-8")
        with TestClient(app) as admin_client:
            reload = admin_client.post("/v1/admin/kb/reload", headers=bearer(ROLE_ADMIN))
        assert reload.status_code == 200, reload.text
        assert reload.json()["kb"]["content_sha256"] != old.content_sha256
        return await original(*args, **kwargs)

    app = make_app(registry=registry)
    monkeypatch.setattr(pipeline, "run_stage1", run_stage1_with_reload)
    with TestClient(app) as c:
        resp = _post(c, mt700_pdf())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    new = registry.current()
    assert new.content_sha256 != old.content_sha256
    assert body["audit"]["versions"]["kb_snapshot_sha256"] == old.content_sha256
    assert body["tahap2"]["stamps"]["kb_snapshot_sha256"] == old.content_sha256
    assert body["tahap2"]["stamps"]["extraction_kb"]["content_sha256"] == old.extraction.content_sha256
    assert body["tahap1"]["stamps"]["extraction_kb"]["content_sha256"] == old.extraction.content_sha256


def test_admin_reload_failure_keeps_old_snapshot(make_app, tmp_path: Path) -> None:
    kb_dir = tmp_path / "kb"
    shutil.copytree(repo_kb_dir(), kb_dir)
    registry = KBRegistry(kb_dir)
    old = registry.current()
    (kb_dir / "extraction" / "manifest.yaml").write_text("version: [rusak\n", encoding="utf-8")
    with TestClient(make_app(registry=registry)) as c:
        resp = c.post("/v1/admin/kb/reload", headers=bearer(ROLE_ADMIN))
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "kb_reload_gagal" and body["issues"]
    assert body["kb_aktif"]["content_sha256"] == old.content_sha256
    assert registry.current() is old


def test_logs_never_contain_clause_text(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    resp = _post(client, mt700_pdf(), mt707_pdf(number=1), statuses={"1": "accepted"})
    assert resp.status_code == 200
    # Teks klausul memang ada di respons, jadi pemeriksaan log di bawah bermakna.
    assert all(snippet in resp.text for snippet in CLAUSE_SNIPPETS)
    messages = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("audit ") for m in messages)
    for message in messages:
        for snippet in CLAUSE_SNIPPETS:
            assert snippet not in message


@requires_samples
def test_sample_01_end_to_end_local(make_app) -> None:
    data = SAMPLE_PDFS["01"].read_bytes()
    with TestClient(make_app(local_env(), classifier=FakeClassifier())) as c:
        resp = c.post(URL, files=multipart_files(data))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["stage2_error"] is None
    (cand,) = body["tahap2"]["candidates"]
    assert [i["document_type"] for i in cand["instances"]] == ["INVOICE", "BILL_OF_LADING", "CERTIFICATE_OF_ORIGIN"]

    audit = body["audit"]
    assert audit["caller_azp"] == "local-dev" and audit["auth_disabled"] is True
    assert audit["request_id"] == resp.headers["X-Trace-ID"]
    assert SHA256.match(audit["input_sha256"]) and audit["input_sha256"] == body["tahap1"]["input_sha256"]
    versions = audit["versions"]
    assert versions["service_version"] and versions["parser_version"]
    assert SHA256.match(versions["kb_snapshot_sha256"])
    assert versions["extraction_kb"]["version"] == "2026.12.1"
    assert (versions["rule_set"]["version"], versions["rule_set"]["status"]) == ("2026.1", "draft")
    assert SHA256.match(versions["rule_set"]["content_sha256"])
    for llm in versions["llm"]:
        assert llm["model_id"] == "fake-model" and llm["prompt_id"] and llm["prompt_version"]
