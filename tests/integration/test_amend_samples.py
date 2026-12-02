"""Integrasi U7 pada sampel asli (dilewati jika ``documents/`` tidak ada).

Sampel tidak memuat MT707, jadi setiap sampel harus menghasilkan tepat satu kandidat aktif
v0. Nilai pihak yang merujuk ke 47A ("ADD SEE 47A", "REFER TO F47A") harus tertaut ke klausul
47A. Hanya nomor sampel yang di-hardcode, bukan teksnya.
"""

from __future__ import annotations

import pytest

from lc_service.amend import (
    FLAG_RUJUKAN_47A_TANPA_KLAUSUL,
    STATUS_AKTIF,
    CandidateSet,
    build_candidates,
    references_47a,
)
from lc_service.swift import validate_message_set
from tests.integration.conftest import SAMPLE_PDFS, requires_samples
from tests.unit.amend.fixtures import repo_knowledge

pytestmark = requires_samples

SAMPLE_IDS = sorted(SAMPLE_PDFS) or ["--"]

#: Sampel yang field 50/59-nya merujuk ke 47A (dibaca dari PDF sampel).
REFERENCING_PARTIES = {"01": {"59"}, "03": {"50", "59"}, "04": {"50", "59"}, "08": {"59"}}


@pytest.fixture(scope="module")
def candidate_sets(sample_messages) -> dict[str, CandidateSet]:
    knowledge = repo_knowledge()
    return {
        sid: build_candidates(validate_message_set(messages), knowledge=knowledge)
        for sid, messages in sample_messages.items()
    }


@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_sample_without_amendments_yields_single_active_v0(candidate_sets, sample_id: str) -> None:
    result = candidate_sets[sample_id]
    assert result.amendments == ()
    (candidate,) = result.candidates
    assert (candidate.id, candidate.label, candidate.status) == ("k0", "v0", STATUS_AKTIF)
    assert all(str(f.provenance[0]) == "v0" for f in candidate.fields)
    assert all(c.active and c.clause.source == "v0" for c in candidate.clauses)
    assert candidate.clauses_for("46A") and candidate.clauses_for("47A")
    for link in candidate.links:
        assert candidate.clause(link.clause_id) is not None


@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_parties_referring_to_47a_are_linked(candidate_sets, sample_id: str) -> None:
    knowledge = repo_knowledge()
    (candidate,) = candidate_sets[sample_id].candidates
    parties = {"50": candidate.applicant, "59": candidate.beneficiary}
    referencing = {
        tag for tag, p in parties.items() if p is not None and references_47a(p.party.comparable_text(), knowledge)
    }
    assert referencing == REFERENCING_PARTIES.get(sample_id, set())
    for tag in referencing:
        links = [link for link in candidate.links_for(tag) if link.referenced_from_tag]
        assert links, f"sampel {sample_id}: tag {tag} tanpa tautan 47A"
        party = parties[tag]
        assert party is not None and party.needs_review
        assert {str(link.provenance) for link in links} <= {str(p) for p in party.provenance}
    assert not candidate.flags_with(FLAG_RUJUKAN_47A_TANPA_KLAUSUL)


def test_notwithstanding_field_48_sample_is_linked(candidate_sets) -> None:
    (candidate,) = candidate_sets["05"].candidates
    assert any("notwithstanding_field" in link.pattern_ids for link in candidate.links_for("48"))
