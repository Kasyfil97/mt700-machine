"""MT707 (+MT708) → operasi amandemen (U7)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from lc_service.amend import (
    FLAG_NARASI_TANPA_KODE,
    FLAG_OPERASI_GANTI_GENERIK,
    FLAG_PERUBAHAN_NARASI_72Z,
    AdjustAmount,
    CancelCredit,
    ChangeParty,
    ClauseOperation,
    ParsedAmendment,
    ReplaceExpiryDate,
    ReplaceField,
    ReviewOnly,
    match_keys,
    parse_operations,
)
from lc_service.swift import FLAG_TAG_TIDAK_DIKENAL, Amount
from tests.unit.amend.fixtures import amendment, bundle


def parsed(name: str, number: int = 1) -> ParsedAmendment:
    return parse_operations(bundle(amendment(name, number)).amendments[0])


def test_32b_is_increase_and_33b_is_decrease() -> None:
    (inc,) = parsed("increase_32b").operations
    assert isinstance(inc, AdjustAmount)
    assert (inc.direction, inc.target, inc.amount) == ("tambah", "32B", Amount("USD", Decimal("1000.00")))
    (dec,) = parsed("decrease_33b_to_zero").operations
    assert isinstance(dec, AdjustAmount)
    assert (dec.direction, dec.source_tag, dec.target) == ("kurang", "33B", "32B")


def test_31e_replaces_only_the_expiry_date() -> None:
    (op,) = parsed("new_expiry_31e").operations
    assert isinstance(op, ReplaceExpiryDate)
    assert (op.target, op.date) == ("31D", dt.date(2026, 12, 15))


def test_listed_tag_is_plain_replace() -> None:
    (op,) = parsed("change_44c", 3).operations
    assert isinstance(op, ReplaceField)
    assert (op.amendment, op.target, op.generic, op.flags) == (3, "44C", False, ())
    assert op.field.value == dt.date(2026, 11, 15)


def test_unlisted_tag_is_generic_replace_with_flag_and_72z_is_review_only() -> None:
    result = parsed("narrative_72z_unknown_tag")
    narrative, generic = result.operations
    assert isinstance(narrative, ReviewOnly)
    assert (narrative.source_tag, narrative.reason) == ("72Z", FLAG_PERUBAHAN_NARASI_72Z)
    assert isinstance(generic, ReplaceField)
    assert generic.generic and generic.target == "99Z"
    assert FLAG_OPERASI_GANTI_GENERIK in generic.flags
    assert [(f.code, f.tag) for f in result.flags] == [(FLAG_TAG_TIDAK_DIKENAL, "99Z")]


def test_clause_codes_become_ordered_operations_targeting_the_lc_field() -> None:
    delete, add = parsed("replace_invoice_46b").operations
    assert isinstance(delete, ClauseOperation) and isinstance(add, ClauseOperation)
    assert (delete.code, delete.target, delete.seq) == ("DELETE", "46A", 0)
    assert (add.code, add.target, add.seq) == ("ADD", "46A", 1)
    assert delete.lines == ("+SIGNED COMMERCIAL INVOICE IN 3 COPIES INDICATING", "THIS L/C NO.")
    assert add.lines[-1] == "AND CONTRACT NO."


def test_repall_targets_45a() -> None:
    (op,) = parsed("repall_45b").operations
    assert isinstance(op, ClauseOperation)
    assert (op.code, op.target, len(op.lines)) == ("REPALL", "45A", 2)


def test_narrative_without_code_is_flagged_not_applied() -> None:
    (op,) = parsed("narrative_without_code_47b").operations
    assert isinstance(op, ReviewOnly)
    assert (op.reason, op.target) == (FLAG_NARASI_TANPA_KODE, "47A")


def test_mt708_continuation_is_merged_by_sequence() -> None:
    first, second = parsed("mt708_continuation_47b").operations
    assert isinstance(first, ClauseOperation) and isinstance(second, ClauseOperation)
    # baris pertama MT708 tanpa kode melanjutkan /ADD/ terakhir MT707
    assert first.lines == ("+ALL DOCUMENTS MUST BE ISSUED IN ENGLISH", "AND SIGNED", "BY THE BENEFICIARY")
    assert first.line_origins == (1, 1, 2)
    assert second.code == "ADD" and second.line_origins == (2,)


def test_cancel_request() -> None:
    result = parsed("cancel")
    assert result.cancellation
    assert isinstance(result.operations[0], CancelCredit)
    assert isinstance(result.operations[1], ReplaceField)


def test_sr2026_beneficiary_is_full_party_change() -> None:
    (op,) = parsed("beneficiary_sr2026").operations
    assert isinstance(op, ChangeParty)
    assert (op.role, op.partial, op.party.format) == ("beneficiary", False, "sr2026")
    assert op.source_tags == ("59N", "59S", "59T", "59R")
    assert op.party.name == "PT CONTOH EKSPOR BARU"


def test_component_only_party_change_is_partial() -> None:
    (op,) = parsed("applicant_address_only").operations
    assert isinstance(op, ChangeParty)
    assert (op.role, op.partial, op.source_tags) == ("applicant", True, ("50S",))


def test_header_fields_are_not_operations() -> None:
    (op,) = parsed("increase_32b").operations
    assert op.source_tag == "32B"


def test_match_keys_ignore_wrapping_case_markers_and_trailing_punctuation() -> None:
    a = "+DOCUMENTS ISSUED EARLIER THAN L/C ISSUING DATE ARE NOT ACCEPTABLE"
    b = "2. documents issued earlier than\nL/C issuing date are not\nacceptable."
    c = "+ DOCUMENTS ISSUED EARLIER THAN\n+L/C ISSUING DATE ARE NOT ACCEPTABLE;"
    assert match_keys(a) & match_keys(b)
    assert match_keys(a) & match_keys(c)
    assert not match_keys(a) & match_keys("DOCUMENTS ISSUED LATER THAN L/C ISSUING DATE ARE NOT ACCEPTABLE")


def test_match_keys_keep_quantity_fractions() -> None:
    # "1/3" bukan penanda butir, jadi tidak dibuang
    assert "1/3 ORIGINAL B/L SENT" in match_keys("1/3 ORIGINAL B/L SENT")
    assert "1/3 ORIGINAL B/L SENT" in match_keys("4. 1/3 ORIGINAL B/L SENT")
