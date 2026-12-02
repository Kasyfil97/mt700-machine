"""Integrasi U11 pada sampel asli (dilewati jika ``documents/`` tidak ada).

Classifier palsu selalu menjawab ``TIDAK_TAHU`` (tanpa jaringan). Hanya ID dan jumlah yang
di-hardcode; tidak ada teks sampel yang ditulis ke file.
"""

from __future__ import annotations

import json

import pytest

from lc_service.amend import build_candidates
from lc_service.contract import ContractStamps, EffectiveLcContract, VerificationResult, from_candidate_set
from lc_service.kb import KBSnapshot, load_kb
from lc_service.llm import ClassificationSession, FakeClassifier
from lc_service.requirements import RequirementsResult, run_stage2
from lc_service.swift import validate_message_set
from tests.integration.conftest import SAMPLE_PDFS, requires_samples
from tests.unit.amend.fixtures import REPO_KB_DIR

pytestmark = requires_samples

SAMPLE_IDS = sorted(SAMPLE_PDFS) or ["--"]
VERIFIED = VerificationResult(status="parser_output", kid="integrasi")
#: Jumlah item rule set 2026.1 per dokumen (sheet "Rules").
RULE_ITEM_COUNTS = {"INVOICE": 20, "BILL_OF_LADING": 19, "CERTIFICATE_OF_ORIGIN": 8}


@pytest.fixture(scope="module")
def snapshot() -> KBSnapshot:
    return load_kb(REPO_KB_DIR)


@pytest.fixture(scope="module")
def results(sample_messages, snapshot: KBSnapshot) -> dict[str, tuple[EffectiveLcContract, RequirementsResult]]:
    knowledge = snapshot.extraction
    out = {}
    for sample_id, messages in sample_messages.items():
        contract = from_candidate_set(
            build_candidates(validate_message_set(messages), knowledge=knowledge),
            stamps=ContractStamps.from_knowledge(knowledge),
            input_sha256="0" * 64,
        )
        session = ClassificationSession(FakeClassifier(), knowledge.prompts)
        out[sample_id] = (contract, run_stage2(contract, VERIFIED, snapshot, session))
    return out


def test_sample_01_documents_contain_every_rule_item_with_source_rows(results, snapshot: KBSnapshot) -> None:
    _, result = results["01"]
    rule_set = snapshot.rule_set("2026.1")
    assert rule_set is not None
    (cand,) = result.candidates
    assert [i.document_type for i in cand.instances] == list(RULE_ITEM_COUNTS)
    for inst in cand.instances:
        rules = rule_set.document(inst.document_type)
        assert rules is not None
        assert len(inst.check_points) == RULE_ITEM_COUNTS[inst.document_type] == len(rules.items)
        assert [cp.item_id for cp in inst.check_points] == [item.id for item in rules.items]
        for cp, item in zip(inst.check_points, rules.items, strict=True):
            assert cp.source_row is not None and cp.source_row == item.source_row
            assert cp.source_row.sheet == "Rules"
            assert cp.teks_aturan == (item.rule_text.disebut if cp.kasus == "disebut" else item.rule_text.tidak_disebut)
    assert (result.stamps.rule_set.version, result.stamps.rule_set.status) == ("2026.1", "draft")


def test_sample_01_invoice_signature_uses_disebut(results) -> None:
    _, result = results["01"]
    (inst,) = result.candidates[0].instances_for("INVOICE")
    cp = inst.check_point("INV-SIGNATURE")
    assert cp is not None and (cp.kasus, cp.dasar_kasus) == ("disebut", "pola")
    assert ("manually_signed", inst.klausul_46a.id, "46A") in {
        (h.pattern_id, h.clause_id, h.tag) for h in cp.bukti_kasus.cocok
    }


def test_sample_01_issuer_is_linked_to_47a_and_needs_review(results) -> None:
    # AE7: field 59 "ADD SEE 47A" → beneficiary tertaut ke klausul 47A.
    _, result = results["01"]
    (cand,) = result.candidates
    for document_type, item_id in (("INVOICE", "INV-ISSUER"), ("CERTIFICATE_OF_ORIGIN", "COO-CONSIGNOR")):
        (inst,) = cand.instances_for(document_type)
        cp = inst.check_point(item_id)
        assert cp is not None and cp.perlu_review
        value = next(v for v in cp.nilai_lc if v.tag == "59")
        assert len(value.tautan_47a) == 1 and any(p.startswith("47A:") for p in value.provenance)
    assert result.status == "belum_lengkap"


def test_sample_07_invoice_date_disebut_from_all_documents_47a(results) -> None:
    _, result = results["07"]
    (inst,) = result.candidates[0].instances_for("INVOICE")
    cp = inst.check_point("INV-DATE")
    assert cp is not None and cp.kasus == "disebut"
    all_docs = {c.clause_id for c in inst.klausul_47a if c.all_documents}
    assert any(h.pattern_id == "dated" and h.clause_id in all_docs for h in cp.bukti_kasus.cocok)


@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_every_sample_builds_requirements(results, snapshot: KBSnapshot, sample_id: str) -> None:
    contract, result = results[sample_id]
    rule_set = snapshot.rule_set("2026.1")
    assert rule_set is not None
    json.loads(result.model_dump_json())
    assert [c.candidate_id for c in result.candidates] == [c.id for c in contract.candidates]
    for cand, contract_cand in zip(result.candidates, contract.candidates, strict=True):
        if cand.status == "dibatalkan":
            assert cand.instances == () and cand.completeness is None
            continue
        assert cand.instances
        for inst in cand.instances:
            rules = rule_set.document(inst.document_type)
            assert rules is not None
            assert [cp.item_id for cp in inst.check_points] == [item.id for item in rules.items]
        assert cand.completeness is not None
        expected = [c.id for tag in ("46A", "47A") for c in contract_cand.clauses_for(tag)]
        assert [s.clause_id for s in cand.completeness.klausul] == expected
    assert result.status in ("lengkap", "belum_lengkap")
