"""Test ringkasan kelengkapan (U11, origin R29, R30)."""

from __future__ import annotations

from lc_service.contract import VerificationResult
from lc_service.llm import FakeClassifier
from lc_service.mapping import ClauseStatus, MappingResult
from lc_service.requirements import (
    STATUS_BELUM_LENGKAP,
    STATUS_LENGKAP,
    CandidateCompleteness,
    ReviewBreakdown,
    summarize_candidate,
    summarize_overall,
)
from tests.unit.contract.helpers import unsigned_contract
from tests.unit.mapping.helpers import cond, doc, reply
from tests.unit.requirements.helpers import UNVERIFIED, VERIFIED, build, contract_of, full_candidate

CLAUSES = (
    doc(1, "COMMERCIAL INVOICE IN 3 COPIES"),
    doc(2, "PACKING LIST IN 2 COPIES"),
    doc(3, "SYNTHETIC STATEMENT FROM THE BENEFICIARY"),  # tidak terklasifikasi → perlu review
    cond(1, "ALL DOCUMENTS MUST BE ISSUED IN ENGLISH"),
    cond(2, "SHORT FORM B/L IS NOT ACCEPTABLE"),
    cond(3, "BENEFICIARY MUST FAX THE SHIPPING ADVICE"),  # tidak terklasifikasi → semua dokumen
)


def _completeness(fake: FakeClassifier | None = None) -> CandidateCompleteness:
    (cand,) = build(contract_of(full_candidate(*CLAUSES)), fake=fake).candidates
    assert cand.completeness is not None
    return cand.completeness


def test_clause_statuses_are_counted_per_tag() -> None:
    summary = _completeness()
    assert summary.status_46a == {"terpetakan": 1, "tidak_didukung": 1, "perlu_review": 1}
    assert summary.status_47a == {"diterapkan": 2, "tidak_berlaku": 0, "perlu_review": 1}
    assert [s.clause_id for s in summary.klausul] == [c.id for c in CLAUSES]
    assert summary.perlu_review_rincian.klausul == 2
    assert summary.status == STATUS_BELUM_LENGKAP


def test_clean_candidate_is_lengkap_even_with_tag_tidak_ada() -> None:
    contract = contract_of(full_candidate(doc(1, "COMMERCIAL INVOICE IN 3 COPIES"), cond(1, CLAUSES[3].body)))
    result = build(contract)
    (cand,) = result.candidates
    assert cand.completeness is not None
    assert cand.completeness.tag_tidak_ada > 0  # tanpa 45A
    assert cand.completeness.perlu_review == 0
    assert cand.completeness.status == STATUS_LENGKAP
    assert result.status == STATUS_LENGKAP
    assert result.completeness.alasan == ()
    assert result.completeness.total_tag_tidak_ada == cand.completeness.tag_tidak_ada


def test_llm_unsupported_decision_counts_as_review() -> None:
    fake = FakeClassifier([("SYNTHETIC STATEMENT", reply("TIDAK_DIDUKUNG"))])
    (cand,) = build(contract_of(full_candidate(*CLAUSES)), fake=fake).candidates
    assert cand.completeness is not None
    # Keputusan LLM yang mengurangi requirement masuk daftar tidak didukung, tetapi statusnya
    # tetap perlu review (U10).
    assert cand.completeness.status_46a == {"terpetakan": 1, "tidak_didukung": 1, "perlu_review": 1}
    assert [(u.clause_id, u.source, u.perlu_review) for u in cand.unsupported] == [
        ("v0:46A:2", "rule", False),
        ("v0:46A:3", "llm", True),
    ]
    assert cand.completeness.status == STATUS_BELUM_LENGKAP


def test_perlu_review_total_sums_breakdown() -> None:
    result = build(unsigned_contract())
    (cand,) = result.candidates
    assert cand.completeness is not None
    rincian = cand.completeness.perlu_review_rincian
    assert rincian.poin_cek == sum(1 for i in cand.instances for cp in i.check_points if cp.perlu_review)
    assert cand.completeness.perlu_review == rincian.total > 0
    assert result.completeness.total_perlu_review == cand.completeness.perlu_review
    assert result.completeness.kandidat_belum_lengkap == ("k0",)


def _summary(perlu_review: int = 0, tag_tidak_ada: int = 0) -> CandidateCompleteness:
    return CandidateCompleteness(
        status_46a={"terpetakan": 1, "tidak_didukung": 0, "perlu_review": 0},
        status_47a={"diterapkan": 0, "tidak_berlaku": 0, "perlu_review": 0},
        klausul=(ClauseStatus(clause_id="v0:46A:1", tag="46A", status="terpetakan", source="rule", reason="x"),),
        tag_tidak_ada=tag_tidak_ada,
        perlu_review=perlu_review,
        perlu_review_rincian=ReviewBreakdown(poin_cek=perlu_review),
        status=STATUS_BELUM_LENGKAP if perlu_review else STATUS_LENGKAP,
    )


def test_overall_status_rules() -> None:
    clean = summarize_overall([("k0", _summary(tag_tidak_ada=2))], VERIFIED)
    assert (clean.status, clean.alasan, clean.total_tag_tidak_ada) == (STATUS_LENGKAP, (), 2)

    review = summarize_overall([("k0", _summary()), ("k1", _summary(perlu_review=1))], VERIFIED)
    assert (review.status, review.alasan, review.kandidat_belum_lengkap) == (STATUS_BELUM_LENGKAP, ("perlu_review",), ("k1",))

    unverified = summarize_overall([("k0", _summary())], UNVERIFIED)
    assert (unverified.status, unverified.alasan, unverified.verifikasi) == (
        STATUS_BELUM_LENGKAP, ("belum_terverifikasi",), "belum_terverifikasi"
    )

    corrected = summarize_overall([("k0", _summary())], VerificationResult(status="koreksi_manual", kid="x"))
    assert corrected.status == STATUS_LENGKAP

    # Kandidat dibatalkan (None) tidak dihitung; tanpa kandidat aktif tidak ada requirement final.
    cancelled_only = summarize_overall([("k0", None)], VERIFIED)
    assert (cancelled_only.status, cancelled_only.alasan, cancelled_only.kandidat_aktif) == (
        STATUS_BELUM_LENGKAP, ("tidak_ada_kandidat_aktif",), 0
    )


def test_summarize_candidate_without_instances() -> None:
    mapping = MappingResult(
        candidate_id="k0",
        statuses=(ClauseStatus(clause_id="v0:47A:1", tag="47A", status="tidak_berlaku", source="rule", reason="x"),),
    )
    summary = summarize_candidate(mapping, ())
    assert summary.status_46a == {"terpetakan": 0, "tidak_didukung": 0, "perlu_review": 0}
    assert summary.status_47a == {"diterapkan": 0, "tidak_berlaku": 1, "perlu_review": 0}
    assert (summary.perlu_review, summary.tag_tidak_ada, summary.status) == (0, 0, STATUS_LENGKAP)
