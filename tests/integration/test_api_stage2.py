"""``POST /v1/tahap2``: kontrak LC efektif → requirement per dokumen (U12, origin R37, R38)."""

from __future__ import annotations

import copy
import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from lc_service.contract import canonical_json
from lc_service.security import ROLE_TAHAP1, ROLE_TAHAP2
from tests.integration.api_support import (
    CLIENT_AZP,
    bearer,
    mt700_pdf,
    mt700_text,
    multipart_files,
    signed_contract_json,
)

URL = "/v1/tahap2"
AUTH = bearer(ROLE_TAHAP2)
SECRET_MARKER = "RAHASIA-NASABAH-XYZ"


@pytest.fixture
def client(make_app):
    with TestClient(make_app()) as c:
        yield c


@pytest.fixture
def contract(client: TestClient) -> dict:
    app_state = client.app.state  # type: ignore[attr-defined]
    return signed_contract_json(app_state.settings, app_state.kb_registry.current())


def _problem(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["code"] == code
    return body


def test_signed_contract_builds_requirements_with_audit(client: TestClient, contract: dict) -> None:
    raw = canonical_json(contract)
    resp = client.post(URL, content=raw, headers={**AUTH, "Content-Type": "application/json"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["schema_version"] == "requirements/1"
    assert body["verification"]["status"] == "parser_output"
    assert body["verification"]["submitted_by"] == CLIENT_AZP
    (cand,) = body["candidates"]
    assert [i["document_type"] for i in cand["instances"]] == ["INVOICE", "BILL_OF_LADING", "CERTIFICATE_OF_ORIGIN"]

    audit = body["audit"]
    assert audit["flow"] == "tahap2" and audit["caller_azp"] == CLIENT_AZP
    assert audit["request_id"] == resp.headers["X-Trace-ID"]
    assert audit["input_sha256"] == hashlib.sha256(raw).hexdigest()
    assert audit["contract_input_sha256"] == contract["input_sha256"]
    versions = audit["versions"]
    assert versions["rule_set"] == body["stamps"]["rule_set"]
    assert versions["kb_snapshot_sha256"] == body["stamps"]["kb_snapshot_sha256"]
    assert versions["extraction_kb"] == body["stamps"]["extraction_kb"]
    assert versions["tahap1_extraction_kb"] == body["stamps"]["tahap1_extraction_kb"]
    assert versions["parser_version"] == body["stamps"]["parser_version"]
    # FakeClassifier menjawab minimal satu klausul 46A non-dokumen (packing list).
    assert {v["model_id"] for v in versions["llm"]} == {"fake-model"}
    assert all(v["prompt_version"] for v in versions["llm"])


def test_stage1_response_can_be_posted_as_is(make_app) -> None:
    with TestClient(make_app()) as c:
        stage1 = c.post("/v1/tahap1", files=multipart_files(mt700_pdf()), headers=bearer(ROLE_TAHAP1))
        assert stage1.status_code == 200
        assert "audit" in stage1.json()
        resp = c.post(URL, json=stage1.json(), headers=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.json()["verification"]["status"] == "parser_output"


def test_tampered_contract_is_processed_as_unverified(client: TestClient, contract: dict) -> None:
    tampered = copy.deepcopy(contract)
    clause = next(c for c in tampered["candidates"][0]["clauses"] if "COMMERCIAL INVOICE" in c["body"])
    clause["body"] = clause["body"].replace("3 COPIES", "1 COPY")
    clause["lines"] = [line.replace("3 COPIES", "1 COPY") for line in clause["lines"]]
    assert "1 COPY" in clause["body"]
    resp = client.post(URL, json=tampered, headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["verification"]["status"] == "belum_terverifikasi"
    assert body["verification"]["reason"] == "tanda_tangan_tidak_cocok"
    assert "belum_terverifikasi" in body["verification"]["flags"]
    assert body["status"] == "belum_lengkap"


def test_contract_without_signature_is_unverified(client: TestClient, contract: dict) -> None:
    unsigned = {k: v for k, v in contract.items() if k != "signature"}
    body = client.post(URL, json=unsigned, headers=AUTH).json()
    assert body["verification"]["status"] == "belum_terverifikasi"
    assert body["verification"]["reason"] == "tanpa_tanda_tangan"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c.update(candidates=SECRET_MARKER),
        lambda c: c["identity"].update(number=[SECRET_MARKER]),
        # Key tak dikenal berbentuk teks bebas: lokasinya disamarkan (lihat errors.safe_loc).
        lambda c: c.update(**{f"NASABAH {SECRET_MARKER}": SECRET_MARKER}),
        lambda c: c.pop("identity"),
    ],
)
def test_schema_invalid_contract_is_422_without_echo(client: TestClient, contract: dict, mutate) -> None:
    broken = copy.deepcopy(contract)
    mutate(broken)
    resp = client.post(URL, json=broken, headers=AUTH)
    body = _problem(resp, 422, "kontrak_tidak_valid")
    assert SECRET_MARKER not in resp.text
    assert "SYNLC0001" not in resp.text
    assert body["errors"]


def test_invalid_json_is_422_without_echo(client: TestClient) -> None:
    resp = client.post(URL, content=b'{"schema_version": "' + SECRET_MARKER.encode(), headers={**AUTH, "Content-Type": "application/json"})
    _problem(resp, 422, "kontrak_tidak_valid")
    assert SECRET_MARKER not in resp.text


def test_non_object_json_is_422(client: TestClient) -> None:
    _problem(client.post(URL, json=[1, 2, 3], headers=AUTH), 422, "kontrak_tidak_valid")


def test_unknown_schema_version_is_422(client: TestClient, contract: dict) -> None:
    body = _problem(client.post(URL, json={**contract, "schema_version": "effective_lc/9"}, headers=AUTH), 422, "versi_skema_tidak_dikenal")
    assert body["supported_schema_versions"] == ["effective_lc/1"]


def test_non_json_content_type_is_415(client: TestClient, contract: dict) -> None:
    resp = client.post(URL, content=json.dumps(contract), headers={**AUTH, "Content-Type": "text/plain"})
    _problem(resp, 415, "media_type_tidak_didukung")


def test_no_rule_set_for_lc_is_422(client: TestClient) -> None:
    app_state = client.app.state  # type: ignore[attr-defined]
    contract = signed_contract_json(
        app_state.settings,
        app_state.kb_registry.current(),
        mt700_text(replace={"UCP LATEST VERSION": "ISP LATEST VERSION"}),
    )
    body = _problem(client.post(URL, json=contract, headers=AUTH), 422, "rule_set_tidak_ditemukan")
    assert "ISP" not in json.dumps(body)
