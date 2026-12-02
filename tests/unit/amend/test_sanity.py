"""Sanity check kandidat (U7, R16)."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from decimal import Decimal

from lc_service.amend import (
    WARN_FIELD_WAJIB_TIDAK_ADA,
    WARN_KEDALUWARSA_SEBELUM_PENGAPALAN,
    WARN_KEDALUWARSA_SEBELUM_TERBIT,
    WARN_NILAI_LC_TIDAK_POSITIF,
    WARN_NILAI_TIDAK_TERNORMALISASI,
    WARN_PENGAPALAN_SEBELUM_TERBIT,
    WARN_TOLERANSI_TIDAK_WAJAR,
    Candidate,
    EffectiveField,
    Provenance,
    build_candidates,
    check_sanity,
)
from lc_service.swift import Amount, Expiry, Tolerance
from tests.unit.amend.fixtures import amendment, bundle


def field(tag: str, value, kind: str = "teks") -> EffectiveField:
    return EffectiveField(tag=tag, name=tag, kind=kind, raw="x", value=value, provenance=(Provenance.v0(),))


def candidate(*fields: EffectiveField) -> Candidate:
    return Candidate(
        id="k0",
        label="v0",
        pending_applied=0,
        status="aktif",
        applied=(),
        pending=(),
        skipped=(),
        cancelled_by=None,
        fields=fields,
        applicant=None,
        beneficiary=None,
        clauses=(),
    )


GOOD = (
    field("31C", dt.date(2026, 9, 10), "tanggal"),
    field("31D", Expiry(dt.date(2026, 11, 5), "INDONESIA"), "kedaluwarsa"),
    field("32B", Amount("USD", Decimal("100.00")), "jumlah"),
    field("44C", dt.date(2026, 10, 20), "tanggal"),
)


def codes(c: Candidate) -> list[str]:
    return [w.code for w in check_sanity(c)]


def test_consistent_lc_has_no_warnings() -> None:
    assert codes(candidate(*GOOD)) == []


def test_synthetic_base_lc_has_no_warnings(knowledge) -> None:
    (c,) = build_candidates(bundle(), knowledge=knowledge).candidates
    assert c.warnings == ()


def test_amended_shipment_after_expiry_warns(knowledge) -> None:
    k0, k1 = build_candidates(bundle(amendment("change_44c")), knowledge=knowledge).candidates
    assert k0.warnings == ()
    (warning,) = k1.warnings
    assert warning.code == WARN_KEDALUWARSA_SEBELUM_PENGAPALAN
    assert warning.tags == ("31D", "44C")


def test_dates_before_issue_warn() -> None:
    c = candidate(
        field("31C", dt.date(2026, 9, 10), "tanggal"),
        field("31D", Expiry(dt.date(2026, 9, 1), "X"), "kedaluwarsa"),
        field("32B", Amount("USD", Decimal("1.00")), "jumlah"),
        field("44C", dt.date(2026, 8, 1), "tanggal"),
    )
    assert set(codes(c)) == {WARN_KEDALUWARSA_SEBELUM_TERBIT, WARN_PENGAPALAN_SEBELUM_TERBIT}


def test_non_positive_amount_warns() -> None:
    fields = tuple(replace(f, value=Amount("USD", Decimal("0.00"))) if f.tag == "32B" else f for f in GOOD)
    assert codes(candidate(*fields)) == [WARN_NILAI_LC_TIDAK_POSITIF]


def test_missing_and_unnormalized_fields_warn() -> None:
    c = candidate(field("31C", None, "tanggal"))
    assert codes(c) == [WARN_FIELD_WAJIB_TIDAK_ADA, WARN_FIELD_WAJIB_TIDAK_ADA, WARN_NILAI_TIDAK_TERNORMALISASI]


def test_unreasonable_tolerance_warns() -> None:
    c = candidate(*GOOD, field("39A", Tolerance(plus=10, minus=100), "toleransi"))
    assert codes(c) == [WARN_TOLERANSI_TIDAK_WAJAR]


def test_warning_text_does_not_contain_lc_values() -> None:
    c = candidate(
        field("31C", dt.date(2026, 9, 10), "tanggal"),
        field("31D", Expiry(dt.date(2026, 9, 1), "SECRETPLACE"), "kedaluwarsa"),
    )
    for w in check_sanity(c):
        assert "SECRETPLACE" not in w.detail and "2026" not in w.detail
