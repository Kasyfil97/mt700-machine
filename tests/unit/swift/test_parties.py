"""Model pihak kanonik dari format lama (50/59) dan SR2026."""

from __future__ import annotations

from lc_service.swift import (
    FLAG_FORMAT_PIHAK_GANDA,
    FLAG_PIHAK_TIDAK_LENGKAP,
    SwiftField,
    party_from_fields,
)


def f(tag: str, *lines: str) -> SwiftField:
    return SwiftField(tag=tag, name="Synthetic", lines=lines, order=0)


def test_legacy_first_line_is_name_rest_is_address() -> None:
    party = party_from_fields([f("50", "ACME IMPORT CO LTD", "1 SAMPLE ROAD", "SAMPLE CITY 12345", "XX")], "applicant")
    assert party is not None
    assert party.format == "lama"
    assert party.name == "ACME IMPORT CO LTD"
    assert party.address_lines == ("1 SAMPLE ROAD", "SAMPLE CITY 12345", "XX")
    assert (party.town, party.post_code, party.country) == (None, None, None)
    assert party.source_tags == ("50",)


def test_legacy_reference_to_47a_is_kept_as_is() -> None:
    party = party_from_fields([f("59", "PT CONTOH EKSPOR", "ADD SEE 47A")], "beneficiary")
    assert party is not None
    assert party.address_lines == ("ADD SEE 47A",)


def test_legacy_beneficiary_account_line_is_separated() -> None:
    party = party_from_fields([f("59", "/1234567890", "PT CONTOH EKSPOR", "JL CONTOH 1")], "beneficiary")
    assert party is not None
    assert party.account == "1234567890"
    assert party.name == "PT CONTOH EKSPOR"
    assert party.address_lines == ("JL CONTOH 1",)


def test_legacy_and_sr2026_give_equivalent_canonical_party() -> None:
    legacy = party_from_fields(
        [f("59", "PT CONTOH EKSPOR", "JL. CONTOH NO.1", "KAWASAN SINTETIS", "JAKARTA", "10110", "ID")], "beneficiary"
    )
    sr2026 = party_from_fields(
        [
            f("59N", "PT CONTOH EKSPOR"),
            f("59S", "JL. CONTOH NO.1", "KAWASAN SINTETIS"),
            f("59T", "JAKARTA"),
            f("59P", "10110"),
            f("59R", "ID"),
        ],
        "beneficiary",
    )
    assert legacy is not None and sr2026 is not None
    assert sr2026.format == "sr2026"
    assert sr2026.name == legacy.name
    assert (sr2026.town, sr2026.post_code, sr2026.country) == ("JAKARTA", "10110", "ID")
    assert sr2026.address_lines == ("JL. CONTOH NO.1", "KAWASAN SINTETIS")
    assert sr2026.comparable_text() == legacy.comparable_text()
    assert sr2026.source_tags == ("59N", "59S", "59T", "59P", "59R")
    assert sr2026.flags == ()


def test_sr2026_applicant_multi_line_name_and_optional_post_code() -> None:
    party = party_from_fields(
        [f("50N", "ACME IMPORT", "CO LTD"), f("50S", "1 SAMPLE ROAD"), f("50T", "SAMPLE CITY"), f("50R", "XX")],
        "applicant",
    )
    assert party is not None
    assert party.name == "ACME IMPORT CO LTD"
    assert party.post_code is None
    assert party.flags == ()


def test_sr2026_missing_mandatory_part_is_flagged() -> None:
    party = party_from_fields([f("59N", "PT CONTOH EKSPOR"), f("59R", "ID")], "beneficiary")
    assert party is not None
    assert FLAG_PIHAK_TIDAK_LENGKAP in party.flags


def test_both_formats_prefers_sr2026_with_flag() -> None:
    party = party_from_fields(
        [f("50", "OLD NAME"), f("50N", "NEW NAME"), f("50S", "A"), f("50T", "B"), f("50R", "XX")], "applicant"
    )
    assert party is not None
    assert party.format == "sr2026"
    assert party.name == "NEW NAME"
    assert FLAG_FORMAT_PIHAK_GANDA in party.flags


def test_no_party_fields_returns_none() -> None:
    assert party_from_fields([f("20", "X")], "applicant") is None
    # 59 bukan applicant
    assert party_from_fields([f("59", "X")], "applicant") is None


def test_repr_does_not_leak_party_details() -> None:
    party = party_from_fields([f("50", "SECRET NAME", "SECRET ROAD")], "applicant")
    assert "SECRET" not in repr(party)
