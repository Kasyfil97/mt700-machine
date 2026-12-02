"""Test builder requirement per instance dokumen (U11, origin R17, R24–R31).

Kontrak sintetis: MT700/MT707 di ``tests/fixtures/synthetic`` lewat U7/U8, atau kandidat yang
dibangun langsung. Classifier palsu selalu ``TIDAK_TAHU`` kecuali diskrip lain.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from lc_service.contract import (
    ContractFlag,
    load_contract,
    verify_contract,
)
from lc_service.kb import RuleSetSelectionError
from lc_service.llm import FakeClassifier
from lc_service.mapping import map_contract
from lc_service.requirements import (
    SCHEMA_VERSION,
    DocumentCounts,
    arun_stage2,
    build_requirements,
    detect_counts,
    run_stage2,
    select_rule_set,
)
from tests.unit.contract.helpers import CURRENT_KEY, correct, index_of, signed_json, unsigned_contract
from tests.unit.mapping.helpers import cond, doc, link, session
from tests.unit.requirements.helpers import (
    UNVERIFIED,
    VERIFIED,
    amount_field,
    build,
    contract_of,
    full_candidate,
    snapshot,
    text_field,
)

INVOICE = "INVOICE"
BL = "BILL_OF_LADING"
COO = "CERTIFICATE_OF_ORIGIN"


def _rule_items(document_type: str) -> list[str]:
    rules = snapshot().rule_set("2026.1").document(document_type)  # type: ignore[union-attr]
    assert rules is not None
    return [i.id for i in rules.items]


def _rule_item(item_id: str):
    for doc_rules in snapshot().rule_set("2026.1").documents:  # type: ignore[union-attr]
        for item in doc_rules.items:
            if item.id == item_id:
                return item
    raise KeyError(item_id)


# --------------------------------------------------------------------------- kasus "disebut khusus"


def test_manually_signed_invoice_selects_disebut_rule_text() -> None:
    contract = contract_of(full_candidate(doc(1, "MANUALLY SIGNED COMMERCIAL INVOICE IN 3 COPIES")))
    (cand,) = build(contract).candidates
    cp = cand.instance("INVOICE:v0:46A:1").check_point("INV-SIGNATURE")  # type: ignore[union-attr]
    assert cp is not None
    assert (cp.kasus, cp.dasar_kasus) == ("disebut", "pola")
    assert cp.teks_aturan == _rule_item("INV-SIGNATURE").rule_text.disebut
    assert any(h.pattern_id == "manually_signed" and h.tag == "46A" for h in cp.bukti_kasus.cocok)
    assert cp.bukti_kasus.dipindai == ("46A", "47A")


def test_unsigned_invoice_selects_tidak_disebut() -> None:
    contract = contract_of(full_candidate(doc(1, "COMMERCIAL INVOICE IN 3 COPIES")))
    (cand,) = build(contract).candidates
    cp = cand.instances[0].check_point("INV-SIGNATURE")
    assert cp is not None and (cp.kasus, cp.dasar_kasus) == ("tidak_disebut", "pola")
    assert cp.teks_aturan == _rule_item("INV-SIGNATURE").rule_text.tidak_disebut
    assert cp.bukti_kasus.cocok == ()


def test_dated_in_all_documents_47a_selects_disebut_for_invoice_date() -> None:
    contract = contract_of(
        full_candidate(
            doc(1, "COMMERCIAL INVOICE IN 3 COPIES"),
            cond(1, "ALL DOCUMENTS MUST BE ISSUED IN ENGLISH, DATED AND TITLED AS REQUIRED"),
        )
    )
    (cand,) = build(contract).candidates
    inst = cand.instance("INVOICE:v0:46A:1")
    assert inst is not None
    assert [(c.clause_id, c.all_documents) for c in inst.klausul_47a] == [("v0:47A:1", True)]
    cp = inst.check_point("INV-DATE")
    assert cp is not None and cp.kasus == "disebut"
    assert [(h.pattern_id, h.clause_id, h.tag) for h in cp.bukti_kasus.cocok] == [("dated", "v0:47A:1", "47A")]
    assert cp.teks_aturan == _rule_item("INV-DATE").rule_text.disebut
    assert not cp.perlu_review  # klausul 47A terpetakan lewat rule, bukan fallback


def test_dated_in_47a_for_other_document_does_not_affect_invoice() -> None:
    contract = contract_of(
        full_candidate(
            doc(1, "COMMERCIAL INVOICE IN 3 COPIES"),
            doc(2, "FULL SET OF CLEAN ON BOARD BILLS OF LADING"),
            cond(1, "B/L MUST BE DATED WITHIN THE SHIPMENT PERIOD"),
        )
    )
    (cand,) = build(contract).candidates
    assert cand.instance("INVOICE:v0:46A:1").klausul_47a == ()  # type: ignore[union-attr]
    assert cand.instance("INVOICE:v0:46A:1").check_point("INV-DATE").kasus == "tidak_disebut"  # type: ignore[union-attr]
    assert [c.clause_id for c in cand.instance("BILL_OF_LADING:v0:46A:2").klausul_47a] == ["v0:47A:1"]  # type: ignore[union-attr]


def test_pattern_match_only_in_unclassified_47a_marks_check_point_for_review() -> None:
    # Klausul 47A tak terklasifikasi (TIDAK_TAHU) ditautkan ke semua dokumen dengan perlu_review.
    contract = contract_of(
        full_candidate(doc(1, "COMMERCIAL INVOICE IN 3 COPIES"), cond(1, "BENEFICIARY TO SEND DATED NOTICE BY FAX"))
    )
    (cand,) = build(contract).candidates
    (assignment,) = cand.instances[0].klausul_47a
    assert assignment.all_documents and assignment.perlu_review
    cp = cand.instances[0].check_point("INV-DATE")
    assert cp is not None and cp.kasus == "disebut"
    assert cp.perlu_review and "kasus_dari_47a_perlu_review" in cp.alasan_review


def test_items_sourced_from_45a_also_scan_45a_clauses() -> None:
    # Deviasi dari R26: trade term/harga satuan umumnya ada di 45A.
    contract = unsigned_contract()  # 45A sintetis memuat "CIF SAMPLE PORT"
    (cand,) = build(contract).candidates
    inst = cand.instance("INVOICE:v0:46A:1")
    assert inst is not None
    trade = inst.check_point("INV-TRADE-TERM")
    assert trade is not None and trade.kasus == "disebut"
    assert trade.bukti_kasus.dipindai == ("46A", "47A", "45A")
    assert [(h.pattern_id, h.tag) for h in trade.bukti_kasus.cocok] == [("trade_term", "45A")]
    assert inst.check_point("INV-SIGNATURE").bukti_kasus.dipindai == ("46A", "47A")  # type: ignore[union-attr]


def test_items_without_patterns_use_tag_values_or_default() -> None:
    with_ports = contract_of(full_candidate(doc(1, "FULL SET OF CLEAN ON BOARD BILLS OF LADING")))
    no_ports = contract_of(
        full_candidate(doc(1, "FULL SET OF CLEAN ON BOARD BILLS OF LADING"), fields=(amount_field(),))
    )
    (cand,) = build(with_ports).candidates
    pol = cand.instances[0].check_point("BL-PORT-OF-LOADING")
    assert pol is not None
    assert (pol.kasus, pol.dasar_kasus, pol.bukti_kasus.tag_bernilai) == ("disebut", "nilai_tag", ("44E",))
    clean = cand.instances[0].check_point("BL-CLEAN")
    assert clean is not None and (clean.kasus, clean.dasar_kasus) == ("tidak_disebut", "default")

    (cand,) = build(no_ports).candidates
    pol = cand.instances[0].check_point("BL-PORT-OF-LOADING")
    assert pol is not None and (pol.kasus, pol.dasar_kasus) == ("tidak_disebut", "nilai_tag")


# --------------------------------------------------------------------------- tag wajib dan nilai


def test_mandatory_item_with_absent_tags_is_tag_tidak_ada() -> None:
    contract = contract_of(
        full_candidate(doc(1, "FULL SET OF CLEAN ON BOARD BILLS OF LADING"), fields=(amount_field(),))
    )
    result = build(contract)
    (cand,) = result.candidates
    inst = cand.instances[0]
    missing = [cp.item_id for cp in inst.check_points if cp.status == "tag_tidak_ada"]
    # Tanpa 44C, 44A/44E, 44F/44B, 43P/43T, dan 45A.
    assert missing == [
        "BL-SHIPMENT-DATE",
        "BL-PORT-OF-LOADING",
        "BL-PORT-OF-DISCHARGE",
        "BL-TRANSHIPMENT-PARTIAL-SHIPMENT",
        "BL-GOODS-DESCRIPTION",
    ]
    cp = inst.check_point("BL-SHIPMENT-DATE")
    assert cp is not None and "tag_tidak_ada" in cp.flags and not cp.perlu_review
    assert [(v.tag, v.ada) for v in cp.nilai_lc] == [("44C", False)]
    # Item tanpa tag sumber tidak pernah tag_tidak_ada.
    assert inst.check_point("BL-CORRECTIONS").status == "tanpa_tag"  # type: ignore[union-attr]
    assert cand.completeness is not None and cand.completeness.tag_tidak_ada == 5
    assert "BILL_OF_LADING:v0:46A:1#BL-SHIPMENT-DATE" in cand.completeness.tag_tidak_ada_poin


def test_check_point_carries_rule_metadata_and_values() -> None:
    contract = contract_of(full_candidate(doc(1, "COMMERCIAL INVOICE IN 3 COPIES")))
    (cand,) = build(contract).candidates
    inst = cand.instances[0]
    assert [cp.item_id for cp in inst.check_points] == _rule_items(INVOICE)
    for cp in inst.check_points:
        item = _rule_item(cp.item_id)
        assert (cp.item, cp.source_tags, cp.mandatory, cp.condition, cp.check_type) == (
            item.item, item.source_tags, item.mandatory, item.condition, item.check_type
        )
        assert (cp.reject_condition, cp.citation, cp.source_row, cp.disusun_manual) == (
            item.reject_condition, item.citation, item.source_row, item.disusun_manual
        )
        assert [v.tag for v in cp.nilai_lc] == list(item.source_tags)
        assert cp.kasus_berpengaruh == (item.rule_text.disebut != item.rule_text.tidak_disebut)
    currency = inst.check_point("INV-CURRENCY")
    assert currency is not None
    (value,) = currency.nilai_lc
    assert (value.jenis, value.ada, value.nilai, value.provenance) == (
        "field", True, {"currency": "USD", "value": "1000"}, ("v0",)
    )
    issuer = inst.check_point("INV-ISSUER")
    assert issuer is not None and issuer.nilai_lc[0].jenis == "pihak"
    assert issuer.nilai_lc[0].nilai["name"] == "PT SINTETIS"  # type: ignore[index]
    title = inst.check_point("INV-TITLE")
    assert title is not None
    assert [(v.tag, v.jenis, v.klausul_ids) for v in title.nilai_lc] == [("46A", "klausul", ("v0:46A:1",)), ("47A", "klausul", ())]


def test_value_linked_to_47a_propagates_perlu_review() -> None:
    # AE7: "ADD SEE 47A" di field 59 → beneficiary tertaut klausul 47A dan perlu review.
    (cand,) = build(unsigned_contract()).candidates
    inst = cand.instance("INVOICE:v0:46A:1")
    assert inst is not None
    issuer = inst.check_point("INV-ISSUER")
    assert issuer is not None and issuer.perlu_review
    (value,) = issuer.nilai_lc
    assert value.jenis == "pihak" and value.perlu_review
    assert value.tautan_47a == ("v0:47A:1",)
    assert "47A:v0:47A:1" in value.provenance
    assert {"tertaut_47a", "perlu_review"} <= set(issuer.flags)
    assert issuer.alasan_review == ("tertaut_47a:59", "nilai_perlu_review:59")
    made_out = inst.check_point("INV-MADE-OUT")
    assert made_out is not None and not made_out.perlu_review


def test_manual_correction_provenance_reaches_check_point() -> None:
    data = signed_json()
    i = index_of(data, 0, "fields", "tag", "32B")
    corrected = correct(data, f"/candidates/0/fields/{i}/value/value", "26118")
    contract = load_contract(corrected)
    verification = verify_contract(contract, (CURRENT_KEY,))
    assert verification.status == "koreksi_manual"
    result = build(contract, verification)
    cp = result.candidates[0].instance("INVOICE:v0:46A:1").check_point("INV-CURRENCY")  # type: ignore[union-attr]
    assert cp is not None
    (value,) = cp.nilai_lc
    assert value.koreksi_manual and value.provenance == ("v0", "koreksi_manual")
    assert value.nilai == {"currency": "USD", "value": "26118"}
    assert "koreksi_manual" in cp.flags
    assert result.verification.status == "koreksi_manual"
    assert result.verification.corrected_paths == (f"/candidates/0/fields/{i}/value/value",)


# --------------------------------------------------------------------------- instance dan kandidat


def test_three_candidates_without_46a_changes_share_instance_keys() -> None:
    # AE9: dua amandemen pending tanpa perubahan 46A → tiga kandidat.
    result = build(unsigned_contract("change_44c", "change_31d"))
    assert [c.candidate_id for c in result.candidates] == ["k0", "k1", "k2"]
    keys = [[i.key for i in c.instances] for c in result.candidates]
    assert keys[0] == ["INVOICE:v0:46A:1", "BILL_OF_LADING:v0:46A:2", "CERTIFICATE_OF_ORIGIN:v0:46A:3"]
    assert keys[0] == keys[1] == keys[2]
    provenance = [
        c.instance("BILL_OF_LADING:v0:46A:2").check_point("BL-SHIPMENT-DATE").nilai_lc[0].provenance  # type: ignore[union-attr]
        for c in result.candidates
    ]
    assert provenance == [("v0",), ("am1",), ("am1",)]


def test_delete_add_invoice_creates_new_instance_with_menggantikan() -> None:
    result = build(unsigned_contract("replace_invoice_46b"))
    k0, k1 = result.candidates
    assert [i.key for i in k0.instances_for(INVOICE)] == ["INVOICE:v0:46A:1"]
    (new,) = k1.instances_for(INVOICE)
    assert new.key == "INVOICE:am1:46A:1"
    assert new.menggantikan == ("v0:46A:1",)
    assert new.menggantikan_kunci == ("INVOICE:v0:46A:1",)
    assert new.klausul_46a.provenance == ("am1",)
    # Instance lain tidak tersentuh: kuncinya sama di kedua kandidat.
    assert {i.key for i in k0.instances if i.document_type != INVOICE} == {
        i.key for i in k1.instances if i.document_type != INVOICE
    }
    # Klausul pengganti meminta tanda tangan manual dan nomor kontrak.
    signature = new.check_point("INV-SIGNATURE")
    assert signature is not None and "manually_signed" in {h.pattern_id for h in signature.bukti_kasus.cocok}
    assert new.check_point("INV-CONTRACT-NUMBER").kasus == "disebut"  # type: ignore[union-attr]
    assert k0.instances[0].check_point("INV-CONTRACT-NUMBER").kasus == "tidak_disebut"  # type: ignore[union-attr]


def test_cancelled_candidate_is_marker_only() -> None:
    result = build(unsigned_contract("cancel"))
    k0, k1 = result.candidates
    assert k0.status == "aktif" and k0.instances
    assert k1.status == "dibatalkan" and k1.cancelled_by == 1
    assert (k1.instances, k1.unsupported, k1.additional_conditions, k1.completeness) == ((), (), (), None)
    assert k1.catatan
    assert result.completeness.kandidat_aktif == 1


def test_instance_metadata_and_candidate_lists() -> None:
    result = build(unsigned_contract())
    (cand,) = result.candidates
    inst = cand.instance("INVOICE:v0:46A:1")
    assert inst is not None
    assert inst.document_name == "Commercial Invoice"
    assert inst.klausul_46a.id == "v0:46A:1" and "COMMERCIAL INVOICE" in inst.klausul_46a.teks
    assert (inst.keputusan.source, inst.keputusan.reason) == ("rule", "judul_sinonim")
    assert inst.jumlah_dokumen == DocumentCounts(copies=3)
    assert [c.id for c in inst.klausul_45a] == ["v0:45A:1", "v0:45A:2"]
    assert "v0:47A:2" in [c.clause_id for c in inst.klausul_47a]  # "DOCUMENTS ISSUED ..." semua dokumen
    # Dokumen tidak didukung tercantum beserta teks klausulnya (R28).
    (unsupported,) = cand.unsupported
    assert unsupported.document_types == ("PACKING_LIST",) and "PACKING LIST" in unsupported.teks
    # Ringkasan penerapan 47A memuat setiap klausul 47A beserta teksnya.
    assert [a.clause_id for a in cand.additional_conditions] == [f"v0:47A:{n}" for n in range(1, 5)]
    assert all(a.teks for a in cand.additional_conditions)


def test_output_is_versioned_json_with_stamps() -> None:
    contract = unsigned_contract()
    result = build(contract)
    data = json.loads(result.model_dump_json())
    assert data["schema_version"] == SCHEMA_VERSION == "requirements/1"
    stamps = data["stamps"]
    assert stamps["rule_set"]["version"] == "2026.1" and stamps["rule_set"]["status"] == "draft"
    assert stamps["extraction_kb"]["version"] == snapshot().extraction.version
    assert stamps["kb_snapshot_sha256"] == snapshot().content_sha256
    assert stamps["parser_version"] == contract.stamps.parser_version
    assert stamps["tahap1_extraction_kb"] == contract.stamps.extraction_kb.model_dump(mode="json")
    assert data["lc"]["number"] == "SYNLC0001"
    assert data["verification"]["status"] == "parser_output"


def test_async_and_sync_paths_give_identical_results() -> None:
    contract = unsigned_contract("change_44c")
    sync_result = build(contract)
    async_result = asyncio.run(arun_stage2(contract, VERIFIED, snapshot(), session(FakeClassifier())))
    assert async_result == sync_result


def test_missing_mapping_for_active_candidate_is_an_error() -> None:
    contract = unsigned_contract("change_44c")
    mapping = map_contract(contract, snapshot().extraction)
    with pytest.raises(ValueError):
        build_requirements(contract, VERIFIED, snapshot(), mapping[:1])


# --------------------------------------------------------------------------- kelengkapan


def test_single_perlu_review_value_makes_output_belum_lengkap() -> None:
    clean = contract_of(full_candidate(doc(1, "COMMERCIAL INVOICE IN 3 COPIES")))
    assert build(clean).status == "lengkap"

    flagged_fields = (text_field("20", "SYNLC0001"), amount_field(flags=("perlu_review",)))
    flagged = contract_of(full_candidate(doc(1, "COMMERCIAL INVOICE IN 3 COPIES"), fields=flagged_fields))
    result = build(flagged)
    assert result.status == "belum_lengkap"
    assert result.completeness.alasan == ("perlu_review",)
    cp = result.candidates[0].instances[0].check_point("INV-CURRENCY")
    assert cp is not None and cp.perlu_review and cp.alasan_review == ("nilai_perlu_review:32B",)
    # Item lain yang bersumber 32B juga ikut.
    assert result.completeness.total_perlu_review == sum(
        1 for cp in result.candidates[0].instances[0].check_points if cp.perlu_review
    )


def test_unverified_contract_is_belum_lengkap() -> None:
    contract = contract_of(full_candidate(doc(1, "COMMERCIAL INVOICE IN 3 COPIES")))
    result = build(contract, UNVERIFIED)
    assert result.status == "belum_lengkap"
    assert result.completeness.alasan == ("belum_terverifikasi",)
    assert result.verification.flags == ("belum_terverifikasi",)
    assert result.candidates[0].completeness.status == "lengkap"  # type: ignore[union-attr]


def test_candidate_flag_requiring_review_is_counted() -> None:
    flag = ContractFlag(code="amandemen_tidak_berurutan", perlu_review=True, amendment=2)
    contract = contract_of(full_candidate(doc(1, "COMMERCIAL INVOICE IN 3 COPIES")), flags=(flag,))
    result = build(contract)
    assert result.status == "belum_lengkap"
    (cand,) = result.candidates
    assert cand.flags == (flag,)
    assert cand.completeness is not None and cand.completeness.perlu_review_rincian.flag_kandidat == 1


# --------------------------------------------------------------------------- pemilihan rule set


def test_no_rule_set_for_applicable_rules_raises() -> None:
    contract = contract_of(full_candidate(doc(1, "COMMERCIAL INVOICE")), applicable_rules="ISP LATEST VERSION")
    with pytest.raises(RuleSetSelectionError) as excinfo:
        run_stage2(contract, VERIFIED, snapshot(), session(FakeClassifier()))
    assert excinfo.value.status == 422
    with pytest.raises(RuleSetSelectionError):
        build_requirements(contract, VERIFIED, snapshot(), map_contract(contract, snapshot().extraction))


def test_missing_31c_raises_rule_set_selection_error() -> None:
    contract = contract_of(full_candidate(doc(1, "COMMERCIAL INVOICE")), date_of_issue=None)
    with pytest.raises(RuleSetSelectionError):
        select_rule_set(contract, snapshot())


def test_issue_date_before_rule_set_creation_still_selects_draft_2026_1() -> None:
    contract = contract_of(full_candidate(doc(1, "COMMERCIAL INVOICE")), date_of_issue="2020-01-15")
    assert select_rule_set(contract, snapshot()).version == "2026.1"
    result = build(contract)
    assert (result.stamps.rule_set.version, result.stamps.rule_set.status) == ("2026.1", "draft")
    assert result.stamps.rule_set.approver is None


def test_link_to_absent_tag_marks_review() -> None:
    # Klausul 47A tertaut ke 39A padahal 39A tidak ada di LC: nilai kosong tetapi perlu review.
    contract = contract_of(
        full_candidate(
            doc(1, "COMMERCIAL INVOICE IN 3 COPIES"),
            cond(1, "5PCT MORE OR LESS IN QUANTITY AND AMOUNT ALLOWED"),
            links=(link("v0:47A:1", "39A", "toleransi_more_or_less"),),
        )
    )
    cp = build(contract).candidates[0].instances[0].check_point("INV-QUANTITY-TOLERANCE")
    assert cp is not None
    value_39a = next(v for v in cp.nilai_lc if v.tag == "39A")
    assert not value_39a.ada and value_39a.tautan_47a == ("v0:47A:1",) and value_39a.perlu_review
    assert cp.perlu_review and "tertaut_47a:39A" in cp.alasan_review


# --------------------------------------------------------------------------- jumlah dokumen


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SIGNED COMMERCIAL INVOICE IN 3 COPIES", DocumentCounts(copies=3)),
        ("INVOICE IN 1 ORIGINAL AND 2 COPIES", DocumentCounts(originals=1, copies=2)),
        ("INVOICE IN THREE (3) ORIGINALS", DocumentCounts(originals=3)),
        ("FULL SET OF CLEAN ON BOARD BILLS OF LADING", DocumentCounts(full_set=True)),
        ("3/3 SET OF OCEAN BILLS OF LADING PLUS 3 NON-NEGOTIABLE COPIES", DocumentCounts(copies=3, full_set=True)),
        ("COMMERCIAL INVOICE IN TRIPLICATE", DocumentCounts(rangkap=3)),
        ("CERTIFICATE OF ORIGIN", None),
    ],
)
def test_detect_counts(text: str, expected: DocumentCounts | None) -> None:
    assert detect_counts(text) == expected
