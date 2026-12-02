"""Integrasi U10 pada sampel asli (dilewati jika ``documents/`` tidak ada).

Classifier palsu selalu menjawab ``TIDAK_TAHU`` (tanpa jaringan), jadi hasil di sini adalah
keputusan rule ditambah fallback "perlu review". Hanya kode dokumen dan jumlah yang
di-hardcode; tidak ada teks sampel yang ditulis ke file.
"""

from __future__ import annotations

import pytest

from lc_service.amend import build_candidates
from lc_service.contract import ContractStamps, EffectiveLcContract, from_candidate_set
from lc_service.llm import ClassificationSession, FakeClassifier
from lc_service.mapping import MappingResult, map_contract
from lc_service.swift import validate_message_set
from tests.integration.conftest import SAMPLE_PDFS, requires_samples
from tests.unit.amend.fixtures import repo_knowledge

pytestmark = requires_samples

SAMPLE_IDS = sorted(SAMPLE_PDFS) or ["--"]


@pytest.fixture(scope="module")
def contracts(sample_messages) -> dict[str, EffectiveLcContract]:
    knowledge = repo_knowledge()
    return {
        sample_id: from_candidate_set(
            build_candidates(validate_message_set(messages), knowledge=knowledge),
            stamps=ContractStamps.from_knowledge(knowledge),
            input_sha256="0" * 64,
        )
        for sample_id, messages in sample_messages.items()
    }


def _map(contract: EffectiveLcContract) -> tuple[MappingResult, ...]:
    knowledge = repo_knowledge()
    session = ClassificationSession(FakeClassifier(), knowledge.prompts)
    return map_contract(contract, knowledge, session)


def test_sample_01_instances_and_unsupported(contracts) -> None:
    (result,) = _map(contracts["01"])
    assert [d.document_type for d in result.documents] == ["INVOICE", "BILL_OF_LADING", "CERTIFICATE_OF_ORIGIN"]
    assert all(d.source == "rule" for d in result.documents)
    assert sorted(code for u in result.unsupported for code in u.document_types) == [
        "FUMIGATION_CERTIFICATE",
        "ISPM15_CERTIFICATE",
        "PACKING_LIST",
        "PHYTOSANITARY_CERTIFICATE",
    ]
    assert len(result.unsupported) == 4
    # AE13: klausul "documents issued ..." berlaku untuk semua dokumen lewat rule.
    assert any(a.all_documents and a.source == "rule" and "documents_issued" in a.pattern_ids
               for a in result.additional_conditions)


def test_sample_06_charter_party_bl_is_unsupported(contracts) -> None:
    (result,) = _map(contracts["06"])
    assert result.instances_for("BILL_OF_LADING") == ()
    charter_46a = [u for u in result.unsupported if u.tag == "46A" and u.document_types == ("BL_CHARTER_PARTY",)]
    assert len(charter_46a) == 1 and charter_46a[0].source == "rule"
    assert any(u.tag == "47A" and u.document_types == ("BL_CHARTER_PARTY",) for u in result.unsupported)


def test_sample_07_two_coo_instances(contracts) -> None:
    (result,) = _map(contracts["07"])
    coo = result.instances_for("CERTIFICATE_OF_ORIGIN")
    assert len(coo) == 2
    assert len({d.clause_id for d in coo}) == 2
    assert [d.document_type for d in result.instances_for("INVOICE")] == ["INVOICE"]


@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_every_46a_and_47a_clause_has_a_status(contracts, sample_id: str) -> None:
    contract = contracts[sample_id]
    results = _map(contract)
    assert len(results) == len(contract.active_candidates)
    for candidate, result in zip(contract.active_candidates, results, strict=True):
        expected = [c.id for tag in ("46A", "47A") for c in candidate.clauses_for(tag)]
        assert [s.clause_id for s in result.statuses] == expected
        for status in result.statuses:
            allowed = (
                {"terpetakan", "tidak_didukung", "perlu_review"}
                if status.tag == "46A"
                else {"diterapkan", "tidak_berlaku", "perlu_review"}
            )
            assert status.status in allowed
            assert status.perlu_review == (status.status == "perlu_review")
        # Setiap klausul 46A berakhir sebagai instance, entri tidak didukung, atau perlu review.
        for status in (s for s in result.statuses if s.tag == "46A"):
            in_docs = any(d.clause_id == status.clause_id for d in result.documents)
            in_unsupported = any(u.clause_id == status.clause_id for u in result.unsupported)
            assert in_docs == (status.status == "terpetakan")
            if status.status == "tidak_didukung":
                assert in_unsupported
        assert {a.clause_id for a in result.additional_conditions} == {
            s.clause_id for s in result.statuses if s.tag == "47A"
        }
