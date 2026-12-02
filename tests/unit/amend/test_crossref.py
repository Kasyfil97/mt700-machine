"""Tautan klausul 47A ke tag (U7: AE7, R15)."""

from __future__ import annotations

from dataclasses import replace

from lc_service.amend import (
    FLAG_47A_TERTAUT_KE_NILAI_DIAMANDEMEN,
    FLAG_RUJUKAN_47A_TANPA_KLAUSUL,
    FLAG_TERTAUT_47A,
    Candidate,
    EffectiveClause,
    EffectiveParty,
    Provenance,
    apply_crossref,
    build_candidates,
    canonical_tag,
    references_47a,
)
from lc_service.clauses import PERLU_REVIEW, segment_field
from lc_service.swift import Party
from tests.unit.amend.fixtures import amendment, bundle


def candidate(knowledge, *names: str) -> Candidate:
    statuses = {n: "accepted" for n in range(1, len(names) + 1)}
    result = build_candidates(
        bundle(*(amendment(name, n) for n, name in enumerate(names, start=1))), statuses, knowledge=knowledge
    )
    (c,) = result.candidates
    return c


def bare_candidate(*, beneficiary: Party | None = None, clauses_47a: tuple[str, ...] = ()) -> Candidate:
    segmented = segment_field(clauses_47a, tag="47A") if clauses_47a else None
    clauses = tuple(EffectiveClause(c, (Provenance.v0(),)) for c in (segmented.clauses if segmented else ()))
    return Candidate(
        id="k0",
        label="v0",
        pending_applied=0,
        status="aktif",
        applied=(),
        pending=(),
        skipped=(),
        cancelled_by=None,
        fields=(),
        applicant=None,
        beneficiary=EffectiveParty(beneficiary, (Provenance.v0(),)) if beneficiary else None,
        clauses=clauses,
    )


def test_ae7_add_see_47a_links_beneficiary_to_address_clause(knowledge) -> None:
    c = candidate(knowledge)
    (link,) = c.links_for("59")
    assert link.clause_id == "v0:47A:1"
    assert link.pattern_ids == ("alamat_beneficiary",)
    assert link.referenced_from_tag and link.target_present
    assert str(link.provenance) == "47A:v0:47A:1"
    party = c.beneficiary
    assert [str(p) for p in party.provenance] == ["v0", "47A:v0:47A:1"]
    assert FLAG_TERTAUT_47A in party.flags and PERLU_REVIEW in party.flags
    assert c.needs_review
    assert not c.flags_with(FLAG_RUJUKAN_47A_TANPA_KLAUSUL)


def test_notwithstanding_field_48_links_to_48(knowledge) -> None:
    c = candidate(knowledge)
    (link,) = c.links_for("48")
    assert (link.clause_id, link.pattern_ids) == ("v0:47A:3", ("notwithstanding_field",))
    assert not link.referenced_from_tag
    f = c.field("48")
    assert [str(p) for p in f.provenance] == ["v0", "47A:v0:47A:3"]
    assert PERLU_REVIEW in f.flags


def test_unlinked_values_are_not_marked(knowledge) -> None:
    c = candidate(knowledge)
    assert [str(p) for p in c.field("44C").provenance] == ["v0"]
    assert [str(p) for p in c.applicant.provenance] == ["v0"]
    assert not c.applicant.needs_review


def test_amended_value_still_overridden_by_unchanged_47a_clause_is_flagged(knowledge) -> None:
    c = candidate(knowledge, "change_48")
    (flag,) = c.flags_with(FLAG_47A_TERTAUT_KE_NILAI_DIAMANDEMEN)
    assert (flag.tag, flag.clause_id, flag.amendment) == ("48", "v0:47A:3", 1)
    assert [str(p) for p in c.field("48").provenance] == ["am1", "47A:v0:47A:3"]


def test_ae11_new_beneficiary_with_old_47a_address_is_flagged(knowledge) -> None:
    c = candidate(knowledge, "beneficiary_sr2026")
    (link,) = c.links_for("59")
    assert not link.referenced_from_tag  # 59N/59S baru tidak lagi berbunyi "SEE 47A"
    assert c.flags_with(FLAG_47A_TERTAUT_KE_NILAI_DIAMANDEMEN)


def test_deleted_47a_clause_is_not_linked_and_reference_without_clause_is_flagged(knowledge) -> None:
    c = candidate(knowledge, "delete_address_47b")
    assert c.clause("v0:47A:1").state == "dihapus"
    assert c.links_for("59") == ()
    (flag,) = c.flags_with(FLAG_RUJUKAN_47A_TANPA_KLAUSUL)
    assert flag.tag == "59"
    assert PERLU_REVIEW in c.beneficiary.flags
    assert [str(p) for p in c.beneficiary.provenance] == ["v0"]


def test_tolerance_phrase_links_to_39a_even_when_39a_is_absent(knowledge) -> None:
    c = apply_crossref(bare_candidate(clauses_47a=("+5PCT MORE OR LESS IN QUANTITY AND AMOUNT ALLOWED",)), knowledge)
    (link,) = c.links_for("39A")
    assert link.pattern_ids == ("toleransi_more_or_less",)
    assert not link.target_present


def test_refer_to_f47a_wrapped_across_lines_is_recognized(knowledge) -> None:
    party = Party(role="beneficiary", format="lama", name="PT CONTOH", address_lines=("REFER TO", "F47A"))
    c = apply_crossref(
        bare_candidate(beneficiary=party, clauses_47a=("+BENEFICIARY ADDRESS: JALAN CONTOH 1",)), knowledge
    )
    (link,) = c.links_for("59")
    assert link.referenced_from_tag


def test_amendment_clause_linking_amended_value_is_not_a_conflict(knowledge) -> None:
    base = bare_candidate(
        beneficiary=Party(role="beneficiary", format="lama", name="PT CONTOH", address_lines=("ADD SEE 47A",)),
        clauses_47a=("+BENEFICIARY'S ADDRESS: JALAN CONTOH 1",),
    )
    clause = base.clauses[0]
    amended = replace(
        base,
        beneficiary=replace(base.beneficiary, provenance=(Provenance.of_amendment(1),)),
        clauses=(replace(clause, provenance=(Provenance.of_amendment(1),)),),
    )
    c = apply_crossref(amended, knowledge)
    assert c.links_for("59")
    assert not c.flags_with(FLAG_47A_TERTAUT_KE_NILAI_DIAMANDEMEN)


def test_helpers(knowledge) -> None:
    assert canonical_tag("59n") == "59" and canonical_tag("50S") == "50" and canonical_tag("48") == "48"
    assert references_47a("PT CONTOH\nADD SEE 47A", knowledge) == ("see_47a",)
    assert references_47a("PT CONTOH", knowledge) == ()
