"""Penandatanganan HMAC dan verifikasi koreksi manual (U8: R37, R38)."""

from __future__ import annotations

import hmac
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lc_service.config import Settings
from lc_service.contract import (
    ERROR_VERSI_SKEMA_TIDAK_DIKENAL,
    FLAG_BELUM_TERVERIFIKASI,
    KOREKSI_MANUAL,
    REASON_KID_TIDAK_DIKENAL,
    REASON_KOREKSI_TANPA_PROVENANCE,
    REASON_KOREKSI_TIDAK_COCOK,
    REASON_PATH_KOREKSI_TIDAK_ADA,
    REASON_TANDA_TANGAN_TIDAK_COCOK,
    REASON_TANPA_TANDA_TANGAN,
    STATUS_BELUM_TERVERIFIKASI,
    STATUS_KOREKSI_MANUAL,
    STATUS_PARSER_OUTPUT,
    EffectiveLcContract,
    SigningKeyMissingError,
    canonical_json,
    compute_mac,
    contract_bytes,
    load_contract,
    sign_contract,
    sign_with_settings,
    signing_payload,
    verify_contract,
    verify_with_settings,
)
from lc_service.contract import signing as signing_module
from lc_service.errors import install_error_handlers
from tests.unit.contract.helpers import (
    CURRENT_KEY,
    OTHER_KEY,
    PREVIOUS_KEY,
    correct,
    index_of,
    signed_json,
    unsigned_contract,
)

KEYS = (CURRENT_KEY, PREVIOUS_KEY)


def verify(data: dict, keys=KEYS):
    return verify_contract(load_contract(json.dumps(data)), keys)


def field_path(data: dict, tag: str, key: str = "value", candidate: int = 0) -> str:
    return f"/candidates/{candidate}/fields/{index_of(data, candidate, 'fields', 'tag', tag)}/{key}"


# --- tanda tangan ----------------------------------------------------------------------


def test_signature_block_and_mac_over_canonical_payload() -> None:
    contract = sign_contract(unsigned_contract("increase_32b"), CURRENT_KEY)
    assert contract.signature is not None
    assert (contract.signature.kid, contract.signature.alg) == (CURRENT_KEY.kid, "HMAC-SHA256")
    payload = signing_payload(contract)
    assert "signature" not in payload and "koreksi_manual" not in payload
    expected = hmac.new(
        CURRENT_KEY.secret.get_secret_value().encode(), canonical_json(payload), "sha256"
    ).hexdigest()
    assert contract.signature.mac == expected == compute_mac(payload, CURRENT_KEY)


def test_unmodified_stage1_output_verifies_as_parser_output() -> None:
    data = signed_json("increase_32b", "change_31d", statuses={1: "accepted"})
    result = verify(data)
    assert result.status == STATUS_PARSER_OUTPUT and result.verified and not result.corrected
    assert result.kid == CURRENT_KEY.kid and result.corrected_paths == () and result.flags == ()


def test_verification_survives_non_canonical_transport_formatting() -> None:
    data = signed_json("increase_32b")
    pretty = json.dumps(data, indent=2, sort_keys=False)
    shuffled = json.dumps(dict(reversed(list(data.items()))))
    for text in (pretty, shuffled):
        assert verify_contract(load_contract(text), KEYS).status == STATUS_PARSER_OUTPUT
    assert verify_contract(load_contract(contract_bytes(load_contract(pretty))), KEYS).status == STATUS_PARSER_OUTPUT


def test_signing_with_previous_key_passes_during_rotation() -> None:
    data = signed_json(key=PREVIOUS_KEY)
    result = verify(data)
    assert result.status == STATUS_PARSER_OUTPUT and result.kid == PREVIOUS_KEY.kid
    # Setelah masa rotasi (kunci lama dibuang): belum terverifikasi.
    assert verify(data, keys=(CURRENT_KEY,)).reason == REASON_KID_TIDAK_DIKENAL


def test_unknown_kid_is_treated_as_invalid_signature() -> None:
    result = verify(signed_json(key=OTHER_KEY))
    assert result.status == STATUS_BELUM_TERVERIFIKASI
    assert result.reason == REASON_KID_TIDAK_DIKENAL and result.kid is None
    assert result.flags == (FLAG_BELUM_TERVERIFIKASI,)


def test_known_kid_with_wrong_secret_is_unverified() -> None:
    data = signed_json(key=OTHER_KEY)
    data["signature"]["kid"] = CURRENT_KEY.kid
    assert verify(data).reason == REASON_TANDA_TANGAN_TIDAK_COCOK


def test_missing_signature_is_unverified() -> None:
    data = signed_json()
    data["signature"] = None
    assert verify(data).reason == REASON_TANPA_TANDA_TANGAN


def test_verification_uses_compare_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    real = hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(signing_module.hmac, "compare_digest", spy)
    assert verify(signed_json()).verified
    assert calls


def test_sign_refuses_contract_with_corrections() -> None:
    data = signed_json()
    data = correct(data, field_path(data, "40A"), "IRREVOCABLE TRANSFERABLE")
    with pytest.raises(ValueError):
        sign_contract(load_contract(data), CURRENT_KEY)


def test_settings_helpers(make_settings) -> None:
    settings: Settings = make_settings()
    signed = sign_with_settings(unsigned_contract(), settings)
    assert signed.signature is not None and signed.signature.kid == "test-1"
    assert verify_with_settings(signed, settings).status == STATUS_PARSER_OUTPUT
    with pytest.raises(SigningKeyMissingError):
        sign_with_settings(unsigned_contract(), Settings(environment="local"))


# --- perubahan dan koreksi manual ------------------------------------------------------


def test_value_changed_without_koreksi_manual_is_unverified() -> None:
    data = signed_json("increase_32b", statuses={1: "accepted"})
    i = index_of(data, 0, "fields", "tag", "32B")
    data["candidates"][0]["fields"][i]["value"]["value"] = "99999.00"
    result = verify(data)
    assert result.status == STATUS_BELUM_TERVERIFIKASI and result.reason == REASON_TANDA_TANGAN_TIDAK_COCOK


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["identity"].update(applicable_rules="URDG"),
        lambda d: d["stamps"].update(parser_version="9.9.9"),
        lambda d: d.update(input_sha256="cd" * 32),
        lambda d: d["candidates"][0]["clauses"][0].update(state="dihapus"),
        lambda d: d["candidates"][0]["flags"].append({"code": "palsu"}),
        lambda d: d["candidates"][0]["fields"][0]["provenance"].append("am1"),
        lambda d: d["amendments"][0].update(status="accepted"),
    ],
)
def test_any_unmarked_edit_is_unverified(mutate) -> None:
    data = signed_json("increase_32b")
    mutate(data)
    assert verify(data).status == STATUS_BELUM_TERVERIFIKASI


def test_complete_koreksi_manual_is_accepted_as_correction() -> None:
    data = signed_json("increase_32b", statuses={1: "accepted"})
    path = field_path(data, "32B")
    corrected = correct(data, path, {"currency": "USD", "value": "30000.00"})
    contract = load_contract(json.dumps(corrected))
    result = verify_contract(contract, KEYS)
    assert result.status == STATUS_KOREKSI_MANUAL and result.corrected
    assert result.corrected_paths == (path,) and result.kid == CURRENT_KEY.kid and result.flags == ()
    field = contract.candidates[0].field("32B")
    assert field is not None and field.manually_corrected
    assert [p.kind for p in field.provenance_chain][-1] == KOREKSI_MANUAL
    (entry,) = contract.koreksi_manual
    assert entry.editor and entry.timestamp.tzinfo is not None
    assert entry.original["value"] != "30000.00"
    assert result.with_caller("azp-tahap2").submitted_by == "azp-tahap2"


def test_multiple_corrections_on_parties_and_clauses() -> None:
    data = signed_json("delete_address_47b")
    paths = [
        "/candidates/1/beneficiary/party/name",
        "/candidates/1/beneficiary/party/address_lines",
        "/candidates/0/clauses/0/body",
        "/candidates/0/clauses/0/lines",
        field_path(data, "31D", "raw", candidate=1),
    ]
    values = ["PT KOREKSI", ["JALAN BARU 1"], "BODY BARU", ["+BODY BARU"], "261231INDONESIA"]
    for path, value in zip(paths, values, strict=True):
        data = correct(data, path, value)
    result = verify(data)
    assert result.status == STATUS_KOREKSI_MANUAL and result.corrected_paths == tuple(paths)


def test_one_corrected_and_one_silent_edit_is_unverified() -> None:
    data = signed_json("increase_32b", statuses={1: "accepted"})
    data = correct(data, field_path(data, "32B"), {"currency": "USD", "value": "30000.00"})
    data["candidates"][0]["fields"][index_of(data, 0, "fields", "tag", "44C")]["value"] = "2026-12-31"
    result = verify(data)
    assert result.status == STATUS_BELUM_TERVERIFIKASI and result.reason == REASON_KOREKSI_TIDAK_COCOK
    assert result.corrected_paths == ()


def test_corrected_value_without_provenance_marker_is_unverified() -> None:
    data = signed_json()
    data = correct(data, field_path(data, "40A"), "X", mark_provenance=False)
    assert verify(data).reason == REASON_KOREKSI_TANPA_PROVENANCE


def test_provenance_marker_without_koreksi_entry_is_unverified() -> None:
    data = signed_json()
    data = correct(data, field_path(data, "40A"), "X")
    other = index_of(data, 0, "fields", "tag", "43P")
    data["candidates"][0]["fields"][other]["provenance"].append(KOREKSI_MANUAL)
    assert verify(data).reason == REASON_KOREKSI_TIDAK_COCOK


def test_wrong_recorded_original_is_unverified() -> None:
    data = signed_json()
    data = correct(data, field_path(data, "40A"), "X")
    data["koreksi_manual"][0]["original"] = "BUKAN NILAI ASLI"
    assert verify(data).reason == REASON_KOREKSI_TIDAK_COCOK


def test_koreksi_path_that_does_not_exist_is_unverified() -> None:
    data = signed_json()
    data = correct(data, field_path(data, "40A"), "X")
    data["koreksi_manual"].append(
        {"path": "/candidates/0/fields/250/value", "editor": "x", "timestamp": "2026-12-02T09:00:00Z", "original": 1}
    )
    assert verify(data).reason == REASON_PATH_KOREKSI_TIDAK_ADA


def test_valid_signature_with_spurious_koreksi_entries_is_parser_output() -> None:
    data = signed_json()
    data = correct(data, field_path(data, "40A"), "IRREVOCABLE", mark_provenance=False)
    # Nilai tidak berubah dan tidak ditandai: tanda tangan tetap cocok.
    result = verify(data)
    assert result.status == STATUS_PARSER_OUTPUT and result.corrected_paths == ()


def test_corrected_contract_without_signature_is_unverified() -> None:
    data = signed_json()
    data = correct(data, field_path(data, "40A"), "X")
    data["signature"] = None
    assert verify(data).reason == REASON_TANPA_TANDA_TANGAN


# --- 422 lewat handler problem+json ----------------------------------------------------


def test_unknown_schema_version_maps_to_problem_json_422() -> None:
    app = FastAPI()
    install_error_handlers(app)

    @app.post("/stage2")
    def stage2(contract: EffectiveLcContract) -> dict:
        return {"ok": contract.schema_version}

    data = signed_json()
    with TestClient(app) as client:
        assert client.post("/stage2", json=data).status_code == 200
        response = client.post("/stage2", json=data | {"schema_version": "effective_lc/2"})
    assert response.status_code == 422
    assert response.json()["code"] == ERROR_VERSI_SKEMA_TIDAK_DIKENAL
