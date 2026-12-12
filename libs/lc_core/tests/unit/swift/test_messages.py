"""Validasi himpunan pesan (R43, R44), header MT707, dan penggabungan MT700/MT701 (R5)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from lc_core.errors import ServiceError
from lc_core.pdf.layout import SwiftMessage
from lc_core.swift import (
    MessageSetError,
    build_base_lc,
    merge_continuation_fields,
    parse_message,
    validate_message_set,
)
from tests.tag_catalog import CATALOG
from tests.unit.swift.synthetic import LC_NUMBER, block, message, mt700, mt701, mt707, mt708


def _code(exc: pytest.ExceptionInfo[MessageSetError]) -> str:
    return exc.value.code


# --- parse_message -------------------------------------------------------------------


def test_parse_message_uses_layout_type_and_sequence() -> None:
    parsed = parse_message(
        SwiftMessage(type="MT701", sequence="2/2", lines=("27: Sequence of Total", "2/2", "20: Documentary Credit Number", "X")),
        CATALOG,
    )
    assert parsed.type == "MT701"
    assert parsed.sequence is not None and (parsed.sequence.number, parsed.sequence.total) == (2, 2)
    assert parsed.value("20") == "X"
    assert parsed.unknown_tags == ()


def test_message_set_error_is_a_422_service_error() -> None:
    assert issubclass(MessageSetError, ServiceError)
    assert MessageSetError.status == 422


# --- identitas dan validasi ----------------------------------------------------------


def test_single_mt700_is_valid_bundle_with_identity() -> None:
    bundle = validate_message_set([mt700()])
    assert bundle.identity.number == LC_NUMBER
    assert bundle.identity.date_of_issue == dt.date(2026, 9, 10)
    assert bundle.identity.applicable_rules == "UCP LATEST VERSION"
    assert bundle.mt701 == ()
    assert bundle.amendments == ()


def test_no_mt700_is_rejected() -> None:
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([mt707()])
    assert _code(exc) == "mt700_tidak_ada"
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([])
    assert _code(exc) == "mt700_tidak_ada"


def test_more_than_one_mt700_is_rejected() -> None:
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([mt700(), mt700()])
    assert _code(exc) == "mt700_lebih_dari_satu"


def test_mt700_without_field_20_is_rejected() -> None:
    bad = message("MT700", [block("27", "Sequence of Total", "1/1"), block("31C", "Date of Issue", "260910")])
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([bad])
    assert _code(exc) == "mt700_tidak_valid"


def test_unsupported_message_type_is_rejected() -> None:
    other = message("MT710", [block("20", "Sender's Reference", "X")])
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([mt700(), other])
    assert _code(exc) == "jenis_pesan_tidak_didukung"
    assert exc.value.extra == {"indeks_pesan": 1}


def test_mt707_with_matching_field_23_is_accepted_even_if_20_differs_and_21_is_nonref() -> None:
    amendment = mt707(1, sender_ref="SOMEOTHERREF", receiver_ref="NONREF")
    bundle = validate_message_set([mt700(), amendment])
    header = bundle.amendments[0].header
    assert header.issuing_bank_reference == LC_NUMBER
    assert header.sender_reference == "SOMEOTHERREF"
    assert header.receiver_reference == "NONREF"
    assert header.number == 1
    assert header.date_of_amendment == dt.date(2026, 10, 1)
    assert header.purpose == "ISSU"


def test_mt707_with_field_23_different_from_mt700_20_is_rejected() -> None:
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([mt700(), mt707(1, issuing_ref="OTHERLC999")])
    assert _code(exc) == "nomor_lc_tidak_cocok"
    assert exc.value.extra == {"indeks_pesan": 1}
    # nilai input tidak boleh ikut di pesan error
    assert "OTHERLC999" not in (exc.value.detail or "")
    assert LC_NUMBER not in (exc.value.detail or "")


def test_reference_comparison_ignores_case_and_surrounding_whitespace() -> None:
    bundle = validate_message_set([mt700(), mt707(1, issuing_ref=f"  {LC_NUMBER.lower()} ")])
    assert len(bundle.amendments) == 1


def test_mt707_with_different_31c_is_rejected() -> None:
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([mt700(), mt707(1, issue="260911")])
    assert _code(exc) == "tanggal_terbit_tidak_cocok"


def test_mt707_without_31c_and_without_40e_is_accepted() -> None:
    bundle = validate_message_set([mt700(), mt707(1, issue=None)])
    assert bundle.amendments[0].header.date_of_issue is None


def test_mt707_without_field_23_or_valid_26e_is_rejected() -> None:
    no_23 = message("MT707", [block("20", "Sender's Reference", "X"), block("26E", "Number of Amendment", "1")])
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([mt700(), no_23])
    assert _code(exc) == "mt707_tidak_valid"
    bad_26e = message(
        "MT707", [block("23", "Issuing Bank's Reference", LC_NUMBER), block("26E", "Number of Amendment", "ONE")]
    )
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([mt700(), bad_26e])
    assert _code(exc) == "mt707_tidak_valid"


def test_many_mt707_and_mt708_are_grouped_by_amendment_number() -> None:
    bundle = validate_message_set(
        [mt707(2, total=2), mt700(), mt707(1), mt708(2, seq=2, total=2)]
    )
    assert [a.header.number for a in bundle.amendments] == [2, 1]  # urutan input dipertahankan
    assert len(bundle.amendments[0].mt708) == 1
    assert bundle.amendments[1].mt708 == ()


def test_mt708_without_matching_mt707_is_rejected() -> None:
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([mt700(), mt707(1), mt708(3)])
    assert _code(exc) == "mt708_tanpa_mt707"


def test_mt708_with_other_lc_reference_is_rejected() -> None:
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([mt700(), mt707(1), mt708(1, issuing_ref="OTHERLC999")])
    assert _code(exc) == "nomor_lc_tidak_cocok"


def test_mt701_with_other_lc_number_is_rejected() -> None:
    with pytest.raises(MessageSetError) as exc:
        validate_message_set([mt700(total=2), mt701(2, 2, number="OTHERLC999")])
    assert _code(exc) == "mt701_tidak_cocok"


@pytest.mark.parametrize(
    "messages",
    [
        pytest.param(lambda: [mt700(total=2)], id="mt701-hilang"),
        pytest.param(lambda: [mt700(), mt701(2, 2)], id="total-mt700-tidak-sesuai"),
        pytest.param(lambda: [mt700(total=3), mt701(2, 3), mt701(2, 3)], id="nomor-ganda"),
        pytest.param(lambda: [mt700(total=3), mt701(3, 3)], id="nomor-loncat"),
    ],
)
def test_inconsistent_field_27_sequence_is_rejected(messages) -> None:
    with pytest.raises(MessageSetError) as exc:
        validate_message_set(messages())
    assert _code(exc) == "urutan_mt701_tidak_lengkap"


# --- penggabungan MT700/MT701 --------------------------------------------------------


def test_continuation_fields_merge_in_field_27_order() -> None:
    head = mt700(
        block("46A", "Documents Required", "+1. FIRST DOCUMENT"),
        block("47A", "Additional Conditions", "+1. CONDITION ONE", "+2. CONDITION TWO START"),
        total=3,
    )
    second = mt701(2, 3, block("47A", "Additional Conditions", "+CONDITION TWO CONTINUED", "+3. CONDITION THREE"))
    third = mt701(3, 3, block("47A", "Additional Conditions", "+4. CONDITION FOUR"), block("45A", "Description of Goods and/or Services", "GOODS"))
    # urutan input sengaja diacak: penggabungan mengikuti field 27
    bundle = validate_message_set([third, head, second])
    assert [m.sequence.number for m in bundle.mt701] == [2, 3]
    base = build_base_lc(bundle)
    merged = base.narrative["47A"]
    assert merged.lines == (
        "+1. CONDITION ONE",
        "+2. CONDITION TWO START",
        "+CONDITION TWO CONTINUED",
        "+3. CONDITION THREE",
        "+4. CONDITION FOUR",
    )
    assert merged.line_origins == (1, 1, 2, 2, 3)
    assert merged.origins == (1, 2, 3)
    assert base.narrative["46A"].origins == (1,)
    assert base.narrative["45A"].lines == ("GOODS",)
    assert base.narrative["45A"].origins == (3,)


def test_fields_only_in_mt701_are_merged() -> None:
    bundle = validate_message_set(
        [mt700(total=2), mt701(2, 2, block("46A", "Documents Required", "COMMERCIAL INVOICE"))]
    )
    merged = merge_continuation_fields((bundle.mt700, *bundle.mt701))
    assert set(merged) == {"46A"}
    assert merged["46A"].line_origins == (2,)


def test_base_lc_normalizes_mt700_fields_and_parties() -> None:
    base = build_base_lc(
        validate_message_set([mt700(block("48", "Period for Presentation in Days", "21/TRANSPORT DOCUMENT DATE"))])
    )
    amount = base.get("32B")
    assert amount is not None and amount.value is not None
    assert amount.value.value == Decimal("1000.00")  # type: ignore[union-attr]
    assert base.get("31C").value == dt.date(2026, 9, 10)  # type: ignore[union-attr]
    assert base.get("48").value.days == 21  # type: ignore[union-attr]
    assert base.applicant is not None and base.applicant.name == "ACME IMPORT CO LTD"
    assert base.beneficiary is not None and base.beneficiary.address_lines == ("ADD SEE 47A",)
    assert base.unknown_tags == ()
    assert all(f.tag not in {"45A", "46A", "47A"} for f in base.fields)


def test_base_lc_reports_unknown_tags() -> None:
    base = build_base_lc(validate_message_set([mt700(block("99Z", "Mystery Field", "X"))]))
    assert base.unknown_tags == (("MT700", "99Z"),)
