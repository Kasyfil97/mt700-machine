"""Mesin amandemen dan kandidat LC efektif (U7: AE8–AE12, R11–R14, R46)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from lc_service.amend import (
    ERROR_PENDING_MELEBIHI_BATAS,
    ERROR_STATUS_TANPA_PDF,
    ERROR_STATUS_TIDAK_VALID,
    FLAG_DITERIMA_TIDAK_BERURUTAN,
    FLAG_FIELD_DITAMBAH_AMANDEMEN,
    FLAG_KLAUSUL_MUNGKIN_BERTENTANGAN,
    FLAG_MATA_UANG_BERBEDA,
    FLAG_NARASI_TANPA_KODE,
    FLAG_NOMOR_AMANDEMEN_GANDA,
    FLAG_NOMOR_AMANDEMEN_LONCAT,
    FLAG_OPERASI_GANTI_GENERIK,
    FLAG_OPERASI_SETELAH_PEMBATALAN,
    FLAG_PERUBAHAN_NARASI_72Z,
    FLAG_PERUBAHAN_PIHAK_SEBAGIAN,
    FLAG_TARGET_HAPUS_TIDAK_DITEMUKAN,
    STATUS_AKTIF,
    STATUS_DIBATALKAN,
    AmendmentError,
    Candidate,
    CandidateSet,
    Provenance,
    build_candidates,
    leading_document_type,
)
from lc_service.clauses import PERLU_REVIEW
from lc_service.errors import ServiceError
from lc_service.kb import ExtractionKnowledge
from lc_service.swift import Amount, Expiry
from tests.unit.amend.fixtures import amendment, bundle


def build(
    knowledge: ExtractionKnowledge, *names: str, statuses=None, max_pending: int = 5, numbers=None
) -> CandidateSet:
    numbers = numbers or list(range(1, len(names) + 1))
    return build_candidates(
        bundle(*(amendment(name, n) for name, n in zip(names, numbers, strict=True))),
        statuses,
        knowledge=knowledge,
        max_pending=max_pending,
    )


def only(result: CandidateSet) -> Candidate:
    assert len(result.candidates) == 1
    return result.candidates[0]


def provenance(values) -> list[str]:
    return [str(p) for p in values]


def codes(candidate: Candidate) -> list[str]:
    return [f.code for f in candidate.flags]


# --- tanpa amandemen ------------------------------------------------------------------


def test_without_amendments_there_is_one_active_v0_candidate(knowledge) -> None:
    c = only(build(knowledge))
    assert (c.id, c.label, c.status, c.applied, c.pending, c.skipped) == ("k0", "v0", STATUS_AKTIF, (), (), ())
    assert all(provenance(f.provenance)[0] == "v0" for f in c.fields)
    assert c.field("27") is None  # urutan pesan bukan isi LC
    assert c.field("59") is None and c.beneficiary is not None  # pihak hanya di model kanonik
    assert [cl.id for cl in c.clauses_for("46A")] == ["v0:46A:1", "v0:46A:2", "v0:46A:3", "v0:46A:4"]


# --- AE8: kenaikan nilai ------------------------------------------------------------


def test_ae8_accepted_increase_adds_to_amount_with_v0_and_am1_provenance(knowledge) -> None:
    c = only(build(knowledge, "increase_32b", statuses={1: "accepted"}))
    f = c.field("32B")
    assert f is not None
    assert f.value == Amount("USD", Decimal("27117.00"))
    assert f.raw == "USD27117,00"
    assert provenance(f.provenance) == ["v0", "am1"]
    assert (c.label, c.applied) == ("v0+am1", (1,))


def test_decrease_to_zero_is_applied_and_warned(knowledge) -> None:
    c = only(build(knowledge, "decrease_33b_to_zero", statuses={1: "accepted"}))
    assert c.field("32B").value == Amount("USD", Decimal("0.00"))
    assert "nilai_lc_tidak_positif" in [w.code for w in c.warnings]


def test_increase_in_other_currency_is_flagged_not_applied(knowledge) -> None:
    c = only(build(knowledge, "increase_32b_other_currency", statuses={1: "accepted"}))
    assert c.field("32B").value == Amount("USD", Decimal("26117.00"))
    assert provenance(c.field("32B").provenance) == ["v0"]
    assert FLAG_MATA_UANG_BERBEDA in codes(c)


# --- AE9: kandidat kumulatif -----------------------------------------------------------


def test_ae9_two_pending_without_status_give_three_cumulative_candidates(knowledge) -> None:
    result = build(knowledge, "change_44c", "change_31d")
    assert [r.status for r in result.amendments] == ["pending", "pending"]
    assert all(r.status_defaulted for r in result.amendments)
    k0, k1, k2 = result.candidates
    assert [c.label for c in result.candidates] == ["v0", "v0+am1", "v0+am1+am2"]
    assert [c.pending for c in result.candidates] == [(1, 2), (2,), ()]
    assert [c.pending_applied for c in result.candidates] == [0, 1, 2]

    assert k0.field("44C").value == dt.date(2026, 10, 20)
    assert k1.field("44C").value == dt.date(2026, 11, 15)
    assert provenance(k1.field("44C").provenance) == ["am1"]
    assert k1.field("31D").value == Expiry(dt.date(2026, 11, 5), "INDONESIA")
    assert k2.field("31D").value == Expiry(dt.date(2026, 12, 31), "SINGAPORE")
    assert provenance(k2.field("31D").provenance) == ["am2"]


def test_accepted_amendments_apply_to_every_candidate(knowledge) -> None:
    result = build(knowledge, "increase_32b", "change_44c", statuses={1: "accepted"})
    assert [c.label for c in result.candidates] == ["v0+am1", "v0+am1+am2"]
    assert all(c.field("32B").value.value == Decimal("27117.00") for c in result.candidates)


def test_rejected_amendment_is_skipped(knowledge) -> None:
    c = only(build(knowledge, "change_44c", statuses={1: "rejected"}))
    assert (c.label, c.skipped, c.applied) == ("v0", (1,), ())
    assert c.field("44C").value == dt.date(2026, 10, 20)


# --- AE10: status tidak berurutan ------------------------------------------------------


def test_ae10_later_accepted_while_earlier_pending_is_flagged(knowledge) -> None:
    result = build(knowledge, "change_44c", "change_31d", statuses={2: "accepted"})
    k0, k1 = result.candidates
    assert (k0.label, k1.label) == ("v0+am2", "v0+am1+am2")
    for c in result.candidates:
        (flag,) = c.flags_with(FLAG_DITERIMA_TIDAK_BERURUTAN)
        assert flag.amendment == 2 and flag.perlu_review
        assert c.needs_review


def test_later_accepted_after_rejected_is_flagged(knowledge) -> None:
    c = only(build(knowledge, "change_44c", "change_31d", statuses={1: "rejected", 2: "accepted"}))
    assert c.flags_with(FLAG_DITERIMA_TIDAK_BERURUTAN)


def test_in_order_acceptance_is_not_flagged(knowledge) -> None:
    result = build(knowledge, "change_44c", "change_31d", statuses={1: "accepted"})
    assert not any(c.flags_with(FLAG_DITERIMA_TIDAK_BERURUTAN) for c in result.candidates)


# --- AE11: beneficiary SR2026 pada LC format lama ------------------------------------


def test_ae11_sr2026_beneficiary_replaces_legacy_party(knowledge) -> None:
    c = only(build(knowledge, "beneficiary_sr2026", statuses={1: "accepted"}))
    party = c.beneficiary
    assert party is not None
    assert party.party.format == "sr2026"
    assert party.party.name == "PT CONTOH EKSPOR BARU"
    assert party.party.address_lines == ("JALAN BARU NO. 2",)
    assert (party.party.town, party.party.country) == ("KOTA BARU", "ID")
    assert provenance(party.provenance)[0] == "am1"
    assert "v0" not in provenance(party.provenance)
    # tidak ada field 59 terpisah; applicant tidak berubah
    assert all(not f.tag.startswith("59") for f in c.fields)
    assert provenance(c.applicant.provenance) == ["v0"]


def test_partial_party_change_merges_components_and_flags(knowledge) -> None:
    c = only(build(knowledge, "applicant_address_only", statuses={1: "accepted"}))
    party = c.applicant
    assert party.party.name == "ACME IMPORT CO LTD"
    assert party.party.address_lines == ("2 OTHER ROAD",)
    assert provenance(party.provenance) == ["v0", "am1"]
    assert PERLU_REVIEW in party.flags
    assert FLAG_PERUBAHAN_PIHAK_SEBAGIAN in codes(c)


# --- AE12 dan /DELETE/ ------------------------------------------------------------


def test_ae12_delete_without_target_leaves_47a_unchanged_and_flags(knowledge) -> None:
    v0 = only(build(knowledge))
    c = only(build(knowledge, "delete_missing_47b", statuses={1: "accepted"}))
    assert c.clauses_for("47A") == v0.clauses_for("47A")
    (flag,) = c.flags_with(FLAG_TARGET_HAPUS_TIDAK_DITEMUKAN)
    assert (flag.amendment, flag.tag, flag.perlu_review) == (1, "47A", True)


def test_delete_matches_despite_different_wrapping_case_and_marker(knowledge) -> None:
    c = only(build(knowledge, "delete_wrapped_47b", statuses={1: "accepted"}))
    deleted = c.clause("v0:47A:2")
    assert deleted is not None
    assert (deleted.state, deleted.removed_by, deleted.removal) == ("dihapus", 1, "delete")
    assert "v0:47A:2" not in [cl.id for cl in c.clauses_for("47A")]
    assert "v0:47A:2" in [cl.id for cl in c.clauses_for("47A", include_removed=True)]
    assert not c.flags_with(FLAG_TARGET_HAPUS_TIDAK_DITEMUKAN)


def test_delete_and_add_invoice_links_new_clause_to_old(knowledge) -> None:
    c = only(build(knowledge, "replace_invoice_46b", statuses={1: "accepted"}))
    old = c.clause("v0:46A:1")
    new = c.clause("am1:46A:1")
    assert old is not None and new is not None
    assert old.state == "dihapus"
    assert (new.state, new.menggantikan, provenance(new.provenance)) == ("aktif", ("v0:46A:1",), ["am1"])
    assert new.clause.source == "am1"
    assert [cl.id for cl in c.clauses_for("46A")] == ["v0:46A:2", "v0:46A:3", "v0:46A:4", "am1:46A:1"]
    assert not c.flags_with(FLAG_KLAUSUL_MUNGKIN_BERTENTANGAN)


def test_added_invoice_beside_existing_invoice_is_flagged_as_possible_conflict(knowledge) -> None:
    c = only(build(knowledge, "add_invoice_46b", statuses={1: "accepted"}))
    new = c.clause("am1:46A:1")
    assert new.menggantikan == ()
    assert PERLU_REVIEW in new.flags
    (flag,) = c.flags_with(FLAG_KLAUSUL_MUNGKIN_BERTENTANGAN)
    assert flag.clause_id == "am1:46A:1"


def test_repall_marks_all_old_clauses_and_adds_new_ones(knowledge) -> None:
    c = only(build(knowledge, "repall_45b", statuses={1: "accepted"}))
    removed = [cl for cl in c.clauses_for("45A", include_removed=True) if not cl.active]
    assert [(cl.id, cl.removal) for cl in removed] == [("v0:45A:1", "repall"), ("v0:45A:2", "repall")]
    assert [cl.id for cl in c.clauses_for("45A")] == ["am1:45A:1", "am1:45A:2"]


def test_mt708_continuation_adds_clauses_with_amendment_ids(knowledge) -> None:
    c = only(build(knowledge, "mt708_continuation_47b", statuses={1: "accepted"}))
    added = [cl for cl in c.clauses_for("47A") if cl.clause.source == "am1"]
    assert [cl.id for cl in added] == ["am1:47A:1", "am1:47A:2"]
    assert added[0].body.endswith("BY THE BENEFICIARY")
    assert added[0].clause.origins == (1, 2)


def test_narrative_without_code_is_flagged_and_not_applied(knowledge) -> None:
    v0 = only(build(knowledge))
    c = only(build(knowledge, "narrative_without_code_47b", statuses={1: "accepted"}))
    assert c.clauses == v0.clauses
    assert FLAG_NARASI_TANPA_KODE in codes(c)


# --- penggantian field ---------------------------------------------------------------


def test_31e_keeps_place_of_expiry(knowledge) -> None:
    c = only(build(knowledge, "new_expiry_31e", statuses={1: "accepted"}))
    f = c.field("31D")
    assert f.value == Expiry(dt.date(2026, 12, 15), "INDONESIA")
    assert f.raw == "261215INDONESIA"
    assert provenance(f.provenance) == ["v0", "am1"]


def test_option_letter_replacement_removes_previous_option(knowledge) -> None:
    c = only(build(knowledge, "change_41a", statuses={1: "accepted"}))
    assert c.field("41D") is None
    f = c.field("41A")
    assert f is not None and provenance(f.provenance) == ["am1"]
    assert [f.tag for f in c.fields].index("41A") == [f.tag for f in only(build(knowledge)).fields].index("41D")


def test_72z_and_unknown_tag_are_flagged(knowledge) -> None:
    result = build(knowledge, "narrative_72z_unknown_tag")
    k0, k1 = result.candidates
    assert FLAG_PERUBAHAN_NARASI_72Z not in codes(k0)
    assert FLAG_PERUBAHAN_NARASI_72Z in codes(k1)
    assert FLAG_OPERASI_GANTI_GENERIK in codes(k1)
    assert FLAG_FIELD_DITAMBAH_AMANDEMEN in codes(k1)
    added = k1.field("99Z")
    assert added is not None and PERLU_REVIEW in added.flags
    assert k1.field("72Z") is None


# --- CANCEL ----------------------------------------------------------------------------


def test_pending_cancel_gives_cancelled_candidate_and_flags_ops_after_cancel(knowledge) -> None:
    k0, k1 = build(knowledge, "cancel").candidates
    assert (k0.status, k1.status) == (STATUS_AKTIF, STATUS_DIBATALKAN)
    assert k1.cancelled_by == 1
    (flag,) = k1.flags_with(FLAG_OPERASI_SETELAH_PEMBATALAN)
    assert (flag.amendment, flag.tag) == (1, "44C")
    assert k1.field("44C").value == dt.date(2026, 10, 20)  # 44C setelah CANCEL tidak diterapkan


def test_accepted_cancel_cancels_every_candidate_and_later_amendments_are_flagged(knowledge) -> None:
    result = build(knowledge, "cancel", "increase_32b", statuses={1: "accepted"})
    assert [c.status for c in result.candidates] == [STATUS_DIBATALKAN, STATUS_DIBATALKAN]
    assert result.active_candidates == ()
    last = result.candidates[-1]
    assert any(f.amendment == 2 for f in last.flags_with(FLAG_OPERASI_SETELAH_PEMBATALAN))
    assert last.field("32B").value.value == Decimal("26117.00")


# --- penomoran dan status -------------------------------------------------------------


def test_skipped_amendment_number_is_flagged(knowledge) -> None:
    result = build(knowledge, "change_44c", "change_31d", numbers=[1, 3], statuses={1: "accepted", 3: "accepted"})
    c = only(result)
    (flag,) = c.flags_with(FLAG_NOMOR_AMANDEMEN_LONCAT)
    assert flag.amendment == 2
    assert c.applied == (1, 3)


def test_duplicate_amendment_number_is_flagged_and_both_are_applied_in_input_order(knowledge) -> None:
    result = build(knowledge, "change_44c", "change_31d", numbers=[1, 1], statuses={1: "accepted"})
    c = only(result)
    (flag,) = c.flags_with(FLAG_NOMOR_AMANDEMEN_GANDA)
    assert flag.amendment == 1
    assert c.applied == (1, 1)
    assert [r.position for r in result.amendments] == [0, 1]


def test_amendments_are_applied_in_26e_order_not_input_order(knowledge) -> None:
    messages = bundle(amendment("change_31d", 2), amendment("change_44c", 1))
    result = build_candidates(messages, knowledge=knowledge)
    assert [r.number for r in result.amendments] == [1, 2]
    assert result.candidates[1].label == "v0+am1"
    assert result.candidates[1].field("44C").value == dt.date(2026, 11, 15)


def test_status_for_amendment_without_pdf_is_rejected(knowledge) -> None:
    with pytest.raises(AmendmentError) as excinfo:
        build(knowledge, "change_44c", statuses={2: "accepted"})
    assert isinstance(excinfo.value, ServiceError)
    assert (excinfo.value.status, excinfo.value.code) == (422, ERROR_STATUS_TANPA_PDF)


def test_invalid_status_value_is_rejected(knowledge) -> None:
    with pytest.raises(AmendmentError) as excinfo:
        build(knowledge, "change_44c", statuses={1: "approved"})
    assert excinfo.value.code == ERROR_STATUS_TIDAK_VALID


def test_pending_over_limit_is_rejected(knowledge) -> None:
    with pytest.raises(AmendmentError) as excinfo:
        build(knowledge, "change_44c", "change_31d", max_pending=1)
    assert (excinfo.value.status, excinfo.value.code) == (422, ERROR_PENDING_MELEBIHI_BATAS)


def test_accepted_amendments_do_not_count_toward_pending_limit(knowledge) -> None:
    result = build(knowledge, "change_44c", "change_31d", statuses={1: "accepted"}, max_pending=1)
    assert len(result.candidates) == 2


# --- provenance dan tautan dokumen ---------------------------------------------------


def test_provenance_text_round_trip() -> None:
    for text in ("v0", "am12", "47A:v0:47A:4", "koreksi_manual"):
        assert str(Provenance.parse(text)) == text
    with pytest.raises(ValueError):
        Provenance.parse("am0")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("+SIGNED COMMERCIAL INVOICE IN 3 COPIES", "INVOICE"),
        ("1. FULL SET OF CLEAN ON BOARD OCEAN BILLS OF LADING", "BILL_OF_LADING"),
        ("CERTIFICATE OF ORIGIN ISSUED BY CHAMBER", "CERTIFICATE_OF_ORIGIN"),
        ("PACKING LIST SHOWING INVOICE NUMBER", "PACKING_LIST"),
        ("+SYNTHETIC GOODS 100 MT", None),
    ],
)
def test_leading_document_type(knowledge, text: str, expected: str | None) -> None:
    assert leading_document_type(text, knowledge) == expected
