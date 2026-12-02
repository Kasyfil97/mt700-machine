"""Kontrak LC efektif: skema, adapter, accessor, batas ukuran (U8: R10, R37, R41)."""

from __future__ import annotations

import copy
import datetime as dt
import json
from decimal import Decimal

import pytest
from pydantic import ValidationError

from lc_service.amend import FLAG_NOMOR_AMANDEMEN_LONCAT, STATUS_DIBATALKAN, Provenance, build_candidates
from lc_service.contract import (
    ERROR_KONTRAK_TIDAK_VALID,
    ERROR_VERSI_SKEMA_TIDAK_DIKENAL,
    SCHEMA_VERSION,
    AmountField,
    AmountValue,
    ContractError,
    DateField,
    EffectiveLcContract,
    UnknownSchemaVersionError,
    canonical_json,
    contract_bytes,
    format_decimal,
    from_candidate_set,
    load_contract,
    parse_koreksi_path,
)
from lc_service.contract.effective_lc import MAX_CANDIDATES, MAX_CLAUSE_LINES, MAX_TEXT
from lc_service.swift import Amount, Expiry, PresentationPeriod
from tests.unit.amend.fixtures import amendment, bundle, repo_knowledge
from tests.unit.contract.helpers import INPUT_SHA256, candidate_set, signed_json, stamps, unsigned_contract


def test_contract_carries_identity_stamps_and_input_hash() -> None:
    contract = unsigned_contract()
    knowledge = repo_knowledge()
    assert contract.schema_version == SCHEMA_VERSION
    assert contract.identity.number == "SYNLC0001"
    assert contract.identity.date_of_issue == dt.date(2026, 9, 10)
    assert contract.identity.applicable_rules == "UCP LATEST VERSION"
    assert contract.input_sha256 == INPUT_SHA256
    assert contract.stamps.extraction_kb.version == knowledge.version
    assert contract.stamps.extraction_kb.content_sha256 == knowledge.content_sha256
    assert contract.stamps.parser_version
    assert contract.signature is None and contract.koreksi_manual == ()


def test_round_trip_through_json_preserves_values_exactly() -> None:
    contract = unsigned_contract("increase_32b", "change_31d", "delete_address_47b", statuses={1: "accepted"})
    data = contract_bytes(contract)
    again = load_contract(data)
    assert again == contract
    assert contract_bytes(again) == data  # titik tetap: serialisasi ulang tidak berubah
    assert load_contract(json.loads(data)) == contract


def test_reverse_adapter_reproduces_domain_candidates() -> None:
    statuses = {1: "accepted"}
    cs = candidate_set("increase_32b", "change_31d", statuses=statuses)
    contract = load_contract(contract_bytes(unsigned_contract("increase_32b", "change_31d", statuses=statuses)))
    rebuilt = contract.to_candidate_set()
    assert rebuilt.identity == cs.identity
    for original, back in zip(cs.candidates, rebuilt.candidates, strict=True):
        assert back.fields == original.fields
        assert back.clauses == original.clauses
        assert back.applicant == original.applicant and back.beneficiary == original.beneficiary
        assert back.links == original.links and back.warnings == original.warnings
        assert set(back.flags) == set(original.flags)
        assert back.needs_review == original.needs_review
    assert [a.number for a in rebuilt.amendments] == [1, 2]
    assert all(a.operations == () for a in rebuilt.amendments)


def test_typed_accessors_parse_values_back() -> None:
    contract = load_contract(contract_bytes(unsigned_contract("increase_32b", statuses={1: "accepted"})))
    (k0,) = contract.candidates
    amount = k0.value("32B")
    assert isinstance(amount, Amount) and amount.currency == "USD" and isinstance(amount.value, Decimal)
    assert amount.value > Decimal("26117.00")
    field_32b = k0.field("32B")
    assert isinstance(field_32b, AmountField)
    assert [str(p) for p in field_32b.provenance_chain] == ["v0", "am1"]
    expiry = k0.value("31D")
    assert isinstance(expiry, Expiry) and expiry.date == dt.date(2026, 11, 5)
    assert isinstance(k0.value("44C"), dt.date)
    period = k0.value("48")
    assert isinstance(period, PresentationPeriod) and period.days == 21
    assert k0.value("99") is None and k0.field("99") is None
    assert k0.clauses_for("46A") and all(c.active and c.tag == "46A" for c in k0.clauses_for("46A"))
    first = k0.clauses_for("47A")[0]
    assert k0.clause(first.id) == first and first.text.startswith("+")
    assert k0.party("beneficiary") is k0.beneficiary
    assert k0.beneficiary is not None and k0.beneficiary.party.role == "beneficiary"
    assert k0.links_for("59")
    domain = contract.domain_candidate("k0")
    assert domain is not None and domain.field("32B").value == amount


def test_json_shape_of_values() -> None:
    data = json.loads(contract_bytes(unsigned_contract("increase_32b", statuses={1: "accepted"})))
    assert set(data) == {
        "schema_version", "identity", "input_sha256", "stamps", "amendments", "flags",
        "candidates", "koreksi_manual", "signature",
    }  # fmt: skip
    fields = {f["tag"]: f for f in data["candidates"][0]["fields"]}
    assert fields["31C"]["value"] == "2026-09-10"
    assert fields["31D"]["value"] == {"date": "2026-11-05", "place": "INDONESIA"}
    assert fields["32B"]["kind"] == "jumlah" and isinstance(fields["32B"]["value"]["value"], str)
    assert fields["48"]["value"]["days"] == 21
    clause = data["candidates"][0]["clauses"][0]
    assert {"id", "lines", "body", "origins", "state", "removed_by", "menggantikan", "provenance"} <= set(clause)


def test_amendment_summary_has_operations_without_values() -> None:
    contract = unsigned_contract("increase_32b", "delete_address_47b", "cancel", statuses={1: "accepted"})
    by_number = {a.number: a for a in contract.amendments}
    assert by_number[1].status == "accepted" and not by_number[1].status_defaulted
    assert by_number[2].status == "pending" and by_number[2].status_defaulted
    (op,) = by_number[1].operations
    assert (op.kind, op.target, op.direction) == ("ubah_jumlah", "32B", "tambah")
    assert [(o.kind, o.code, o.target) for o in by_number[2].operations] == [("klausul", "DELETE", "47A")]
    assert by_number[3].cancellation and by_number[3].operations[0].kind == "pembatalan"
    cancelled = contract.candidates[-1]
    assert cancelled.status == STATUS_DIBATALKAN and cancelled.cancelled_by == 3
    assert contract.active_candidates == contract.candidates[:-1]


def test_request_level_flags_are_stored_once() -> None:
    # Nomor 26E loncat (1, 3): flag tingkat request ada di setiap kandidat domain.
    cs = build_candidates(bundle(amendment("increase_32b", 1), amendment("change_31d", 3)), knowledge=repo_knowledge())
    contract = from_candidate_set(cs, stamps=stamps(), input_sha256=INPUT_SHA256)
    assert [f.code for f in contract.flags].count(FLAG_NOMOR_AMANDEMEN_LONCAT) == 1
    assert len(contract.candidates) == 3
    for c in contract.candidates:
        assert not c.flags_with(FLAG_NOMOR_AMANDEMEN_LONCAT)
        merged = contract.flags_for(c.id)
        domain = next(d for d in cs.candidates if d.id == c.id)
        assert [f.to_domain() for f in merged] == list(domain.flags)
    with pytest.raises(KeyError):
        contract.flags_for("k9")


# --- format kanonik --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (Decimal("26117.00"), "26117.00"),
        (Decimal("0.10"), "0.10"),
        (Decimal("1E+2"), "100"),
        (Decimal("70767.62"), "70767.62"),
        (Decimal("-5.5"), "-5.5"),
    ],
)
def test_decimal_canonical_formatting_is_stable(value: Decimal, text: str) -> None:
    assert format_decimal(value) == text
    dumped = AmountValue(currency="USD", value=value).model_dump(mode="json")
    assert dumped == {"currency": "USD", "value": text}
    again = AmountValue.model_validate(dumped)
    assert again.model_dump(mode="json") == dumped
    assert again.value == value


@pytest.mark.parametrize("bad", [26117.0, 26117, "1E+2", "NaN", "12,50", " 1.00", Decimal("Infinity")])
def test_decimal_rejects_non_canonical_input(bad: object) -> None:
    with pytest.raises(ValidationError):
        AmountValue.model_validate({"currency": "USD", "value": bad})


def test_date_canonical_formatting_is_stable() -> None:
    base = {"tag": "31C", "name": "Date of Issue", "kind": "tanggal", "raw": "260910", "provenance": ["v0"]}
    f = DateField.model_validate({**base, "value": "2026-09-10"})
    assert f.value == dt.date(2026, 9, 10)
    assert f.model_dump(mode="json")["value"] == "2026-09-10"
    for bad in ("2026-9-10", "2026-09-10T00:00:00", "260910", "2026-02-30", 20260910):
        with pytest.raises(ValidationError):
            DateField.model_validate({**base, "value": bad})


def test_canonical_json_sorts_keys_without_whitespace() -> None:
    expected = '{"a":{"c":[1,2],"d":"é"},"b":1}'.encode()
    assert canonical_json({"b": 1, "a": {"d": "é", "c": [1, 2]}}) == expected
    with pytest.raises(ValueError):
        canonical_json({"x": float("nan")})


# --- validasi --------------------------------------------------------------------------


def test_unknown_schema_version_is_rejected_with_422() -> None:
    data = signed_json()
    data["schema_version"] = "effective_lc/99"
    with pytest.raises(UnknownSchemaVersionError) as info:
        load_contract(data)
    assert info.value.status == 422 and info.value.code == ERROR_VERSI_SKEMA_TIDAK_DIKENAL
    with pytest.raises(UnknownSchemaVersionError):
        load_contract(json.dumps(data))
    with pytest.raises(UnknownSchemaVersionError):
        EffectiveLcContract.model_validate_json(json.dumps(data))


def test_missing_schema_version_fails_schema() -> None:
    data = signed_json()
    del data["schema_version"]
    with pytest.raises(ContractError) as info:
        load_contract(data)
    assert info.value.code == ERROR_KONTRAK_TIDAK_VALID
    assert not isinstance(info.value, UnknownSchemaVersionError)


def test_extra_keys_are_forbidden() -> None:
    data = signed_json()
    data["candidates"][0]["fields"][0]["catatan"] = "x"
    with pytest.raises(ContractError):
        load_contract(data)


def test_schema_error_does_not_echo_input() -> None:
    data = signed_json()
    data["candidates"][0]["fields"][0]["provenance"] = ["RAHASIA-NASABAH"]
    with pytest.raises(ContractError) as info:
        load_contract(data)
    assert "RAHASIA-NASABAH" not in json.dumps(info.value.extra)


def test_oversize_text_is_rejected() -> None:
    data = signed_json()
    data["candidates"][0]["fields"][0]["raw"] = "X" * (MAX_TEXT + 1)
    with pytest.raises(ContractError):
        load_contract(data)


def test_oversize_lists_are_rejected() -> None:
    data = signed_json()
    data["candidates"] = [copy.deepcopy(data["candidates"][0]) | {"id": f"k{i}"} for i in range(MAX_CANDIDATES + 1)]
    with pytest.raises(ContractError):
        load_contract(data)
    data = signed_json()
    data["candidates"][0]["clauses"][0]["lines"] = ["X"] * (MAX_CLAUSE_LINES + 1)
    with pytest.raises(ContractError):
        load_contract(data)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["candidates"][0]["fields"][0].update(provenance=["am01"]),
        lambda d: d["candidates"][0]["fields"][0].update(provenance=[]),
        lambda d: d["candidates"][0]["fields"][0].update(kind="jumlah"),
        lambda d: d["candidates"][0].update(id="kandidat"),
        lambda d: d["candidates"].append(copy.deepcopy(d["candidates"][0])),
        lambda d: d.update(input_sha256="xyz"),
        lambda d: d.update(signature={"kid": "a", "alg": "HMAC-SHA1", "mac": "0" * 64}),
        lambda d: d["candidates"][0]["applicant"]["party"].update(role="beneficiary"),
        lambda d: d["candidates"][0]["fields"][0].update(flags=[True]),
        lambda d: d.update(candidates=[]),
    ],
)
def test_invalid_contracts_fail_schema(mutate) -> None:
    data = signed_json()
    mutate(data)
    with pytest.raises(ContractError):
        load_contract(data)


def test_provenance_chain_accepts_all_kinds() -> None:
    data = signed_json()
    data["candidates"][0]["fields"][0]["provenance"] = ["v0", "am2", "47A:v0:47A:1", "koreksi_manual"]
    contract = load_contract(data)
    chain = contract.candidates[0].fields[0].provenance_chain
    assert [p.kind for p in chain] == ["v0", "amandemen", "klausul_47a", "koreksi_manual"]
    assert chain[2] == Provenance.of_clause_47a("v0:47A:1")
    assert contract.candidates[0].fields[0].manually_corrected


@pytest.mark.parametrize(
    "path",
    [
        "/candidates/0/fields/3/value",
        "/candidates/0/fields/3/value/value",
        "/candidates/1/clauses/0/lines/2",
        "/candidates/0/clauses/12/state",
        "/candidates/0/beneficiary/party/address_lines",
    ],
)
def test_valid_koreksi_paths(path: str) -> None:
    owner, value = parse_koreksi_path(path)
    assert value[: len(owner)] == owner and len(value) > len(owner)


@pytest.mark.parametrize(
    "path",
    [
        "/candidates/0/fields/3/provenance",
        "/candidates/0/fields/3",
        "/candidates/0/clauses/0/id",
        "/identity/number",
        "/candidates/0/links/0/tag",
        "/candidates/00/fields/1/value",
        "candidates/0/fields/1/value",
        "/candidates/0/applicant/provenance",
    ],
)
def test_invalid_koreksi_paths(path: str) -> None:
    with pytest.raises(ValueError):
        parse_koreksi_path(path)


def test_koreksi_entries_require_editor_timestamp_and_unique_paths() -> None:
    data = signed_json()
    entry = {
        "path": "/candidates/0/fields/0/value",
        "editor": "x",
        "timestamp": "2026-12-02T09:00:00Z",
        "original": "A",
    }
    for broken in (
        {k: v for k, v in entry.items() if k != "editor"},
        {k: v for k, v in entry.items() if k != "original"},
        entry | {"editor": ""},
        entry | {"timestamp": "2026-12-02T09:00:00"},  # tanpa zona waktu
        entry | {"path": "/candidates/0/fields/0/provenance"},
    ):
        with pytest.raises(ContractError):
            load_contract(data | {"koreksi_manual": [broken]})
    with pytest.raises(ContractError):
        load_contract(data | {"koreksi_manual": [entry, entry]})
    whole = entry | {"path": "/candidates/0/beneficiary/party"}
    nested = entry | {"path": "/candidates/0/beneficiary/party/name"}
    with pytest.raises(ContractError):
        load_contract(data | {"koreksi_manual": [whole, nested]})
    assert load_contract(data | {"koreksi_manual": [entry]}).corrected_paths == (entry["path"],)
