"""``POST /v1/tahap1`` dengan PDF sintetis kecil (U12, origin R1–R7, R43, R44, R46)."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from lc_service.contract import load_contract, verify_with_settings
from lc_service.pipeline import compute_input_sha256
from lc_service.security import ROLE_TAHAP1
from tests.integration.api_support import (
    CLIENT_AZP,
    auth_env,
    bearer,
    mt700_pdf,
    mt707_pdf,
    multipart_files,
)
from tests.unit.pdf.pdf_factory import image_only_pdf

URL = "/v1/tahap1"
AUTH = bearer(ROLE_TAHAP1)


@pytest.fixture
def client(make_app):
    with TestClient(make_app()) as c:
        yield c


def _post(client: TestClient, *pdfs: bytes, statuses: dict | str | None = None):
    data = {}
    if statuses is not None:
        data["status_amandemen"] = statuses if isinstance(statuses, str) else json.dumps(statuses)
    return client.post(URL, files=multipart_files(*pdfs), data=data, headers=AUTH)


def _problem(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["code"] == code
    return body


def test_mt700_and_mt707_produce_signed_contract_with_audit(client: TestClient, make_app) -> None:
    pdfs = (mt700_pdf(), mt707_pdf("increase_32b", number=1), mt707_pdf("change_44c", number=2))
    resp = _post(client, *pdfs, statuses={"1": "accepted", "2": "pending"})
    assert resp.status_code == 200, resp.text
    body = resp.json()

    audit = body.pop("audit")
    contract = load_contract(body)
    assert contract.identity.number == "SYNLC0001"
    assert [c.id for c in contract.candidates] == ["k0", "k1"]
    assert [(a.number, a.status) for a in contract.amendments] == [(1, "accepted"), (2, "pending")]
    settings = client.app.state.settings  # type: ignore[attr-defined]
    assert verify_with_settings(contract, settings).status == "parser_output"
    assert contract.input_sha256 == compute_input_sha256(pdfs, {1: "accepted", 2: "pending"})

    assert audit["flow"] == "tahap1"
    assert audit["caller_azp"] == CLIENT_AZP and audit["auth_disabled"] is False
    assert audit["request_id"] == resp.headers["X-Trace-ID"]
    assert audit["input_sha256"] == contract.input_sha256
    versions = audit["versions"]
    snapshot = client.app.state.kb_registry.current()  # type: ignore[attr-defined]
    assert versions["kb_snapshot_sha256"] == snapshot.content_sha256
    assert versions["extraction_kb"] == versions["tahap1_extraction_kb"]
    assert versions["extraction_kb"]["content_sha256"] == contract.stamps.extraction_kb.content_sha256
    assert versions["parser_version"] == contract.stamps.parser_version
    assert versions["rule_set"] is None and versions["llm"] == []


def test_input_hash_ignores_upload_order_but_tracks_statuses(client: TestClient) -> None:
    a, b = mt700_pdf(), mt707_pdf(number=1)
    first = _post(client, a, b, statuses={"1": "accepted"}).json()
    swapped = _post(client, b, a, statuses={"1": "accepted"}).json()
    pending = _post(client, a, b).json()
    assert first["input_sha256"] == swapped["input_sha256"]
    assert first["input_sha256"] != pending["input_sha256"]


def test_two_mt700_are_rejected(client: TestClient) -> None:
    _problem(_post(client, mt700_pdf(), mt700_pdf()), 422, "mt700_lebih_dari_satu")


def test_missing_mt700_is_rejected(client: TestClient) -> None:
    _problem(_post(client, mt707_pdf(number=1)), 422, "mt700_tidak_ada")


def test_mt707_for_another_lc_is_rejected(client: TestClient) -> None:
    other = mt707_pdf(replace={"23: Issuing Bank's Reference\nSYNLC0001": "23: Issuing Bank's Reference\nSYNLC9999"})
    body = _problem(_post(client, mt700_pdf(), other), 422, "nomor_lc_tidak_cocok")
    assert "SYNLC9999" not in json.dumps(body)


def test_status_for_amendment_without_pdf_is_rejected(client: TestClient) -> None:
    body = _problem(
        _post(client, mt700_pdf(), mt707_pdf(number=1), statuses={"1": "accepted", "2": "accepted"}),
        422,
        "status_amandemen_tanpa_pdf",
    )
    assert body["nomor_amandemen"] == 2


@pytest.mark.parametrize(
    "raw",
    ['{"1": "accepted"', '["accepted"]', '{"satu": "accepted"}', '{"1": "accepted", "01": "pending"}', '{"1": 1}'],
)
def test_malformed_status_field_is_rejected_without_echo(client: TestClient, raw: str) -> None:
    body = _problem(_post(client, mt700_pdf(), mt707_pdf(number=1), statuses=raw), 422, "status_amandemen_tidak_valid")
    assert raw not in json.dumps(body)


def test_unknown_status_value_is_rejected(client: TestClient) -> None:
    _problem(
        _post(client, mt700_pdf(), mt707_pdf(number=1), statuses={"1": "approved"}), 422, "status_amandemen_tidak_valid"
    )


def test_pending_over_limit_is_rejected(make_app) -> None:
    with TestClient(make_app(auth_env(LC_MAX_PENDING_AMENDMENTS="0"))) as c:
        resp = _post(c, mt700_pdf(), mt707_pdf(number=1))
    _problem(resp, 422, "amandemen_pending_melebihi_batas")


def test_non_pdf_file_is_rejected_with_file_index(client: TestClient) -> None:
    body = _problem(_post(client, mt700_pdf(), b"bukan pdf sama sekali"), 422, "bukan_pdf")
    assert body["indeks_file"] == 1


def test_scanned_pdf_is_rejected(client: TestClient) -> None:
    body = _problem(_post(client, image_only_pdf()), 422, "pdf_tanpa_text_layer")
    assert body["indeks_file"] == 0


def test_pdf_without_swift_message_is_rejected(client: TestClient) -> None:
    from tests.unit.pdf.pdf_factory import text_pdf

    _problem(_post(client, text_pdf([["Surat biasa tanpa pesan SWIFT"]])), 422, "pesan_swift_tidak_ditemukan")


def test_request_without_files_is_rejected(client: TestClient) -> None:
    resp = client.post(URL, files={"status_amandemen": (None, "{}")}, headers=AUTH)
    _problem(resp, 422, "file_tidak_ada")


def test_unknown_multipart_field_is_rejected(client: TestClient) -> None:
    resp = client.post(URL, files=multipart_files(mt700_pdf()), data={"lain": "x"}, headers=AUTH)
    _problem(resp, 422, "field_tidak_dikenal")


def test_non_multipart_body_is_415(client: TestClient) -> None:
    resp = client.post(URL, json={"files": []}, headers=AUTH)
    _problem(resp, 415, "media_type_tidak_didukung")
