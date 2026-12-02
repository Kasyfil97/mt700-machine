"""Isi knowledge base di repo (``knowledge_base/``): lolos validasi dan memenuhi aturan U3."""

from __future__ import annotations

import importlib.util
import re
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest

from lc_service.kb import KBSnapshot, load_kb
from lc_service.kb.models import normalize_text

REPO_ROOT = Path(__file__).resolve().parents[3]
REPO_KB_DIR = REPO_ROOT / "knowledge_base"
DRAFT_SCRIPT = REPO_ROOT / "scripts" / "draft_mapping_from_xlsx.py"

SUPPORTED = {"INVOICE", "BILL_OF_LADING", "CERTIFICATE_OF_ORIGIN"}
APPLICABLE_RULES = ("UCP LATEST VERSION", "UCPURR LATEST VERSION")


@pytest.fixture(scope="module")
def kb() -> KBSnapshot:
    return load_kb(REPO_KB_DIR)


def _items(kb: KBSnapshot):
    return [(doc.document_type, item) for rs in kb.rule_sets for doc in rs.documents for item in doc.items]


def _match_ids(kb: KBSnapshot, category: str, text: str) -> set[str]:
    normalized = kb.extraction.normalization.apply(text)
    return {p.id for p in kb.extraction.patterns.category(category) if p.search(normalized)}  # type: ignore[arg-type]


# --------------------------------------------------------------------------- rule set


def test_repo_kb_loads(kb: KBSnapshot) -> None:
    assert "2026.1" in kb.rule_set_versions
    rs = kb.rule_set("2026.1")
    assert rs is not None
    assert set(rs.document_types) == SUPPORTED
    assert kb.extraction.version == "2026.12.1"
    assert len(kb.content_sha256) == 64


def test_every_item_traceable_to_spreadsheet_or_marked_manual(kb: KBSnapshot) -> None:
    for doc_type, item in _items(kb):
        assert item.source_row is not None or item.disusun_manual, f"{doc_type}/{item.id}"
        if item.source_row is not None:
            assert item.source_row.sheet == "Rules", item.id
        assert item.citation, f"{item.id}: sitasi wajib diisi (draf boleh, ditandai disusun_manual)"


def test_items_without_source_tags_are_marked_manual(kb: KBSnapshot) -> None:
    for _, item in _items(kb):
        if not item.source_tags:
            assert item.disusun_manual, item.id


def test_item_ids_use_document_prefix(kb: KBSnapshot) -> None:
    prefix = {"INVOICE": "INV-", "BILL_OF_LADING": "BL-", "CERTIFICATE_OF_ORIGIN": "COO-"}
    for doc_type, item in _items(kb):
        assert item.id.startswith(prefix[doc_type]), item.id


def test_manifest_has_no_lower_bound_and_covers_both_40e_values(kb: KBSnapshot) -> None:
    rs = kb.rule_set("2026.1")
    assert rs is not None
    manifest = rs.manifest
    assert manifest.valid_from is None
    assert manifest.valid_to is None
    assert manifest.status == "draft"
    for rules in APPLICABLE_RULES:
        assert manifest.covers_rules(rules)


@pytest.mark.parametrize("applicable_rules", APPLICABLE_RULES)
@pytest.mark.parametrize("issue_date", [date(2026, 7, 20), date(2026, 9, 17), date(2020, 1, 1)])
def test_select_rule_set_picks_2026_1(kb: KBSnapshot, issue_date: date, applicable_rules: str) -> None:
    selected = kb.select_rule_set(issue_date, applicable_rules)
    assert selected.version == "2026.1"
    assert selected.stamp.status == "draft"


# --------------------------------------------------------------------------- knowledge ekstraksi


def test_supported_documents_match_rule_set_and_have_synonyms(kb: KBSnapshot) -> None:
    supported = {d.code for d in kb.extraction.documents.document_types if d.supported}
    assert supported == SUPPORTED
    for code in supported:
        assert kb.extraction.synonyms.titles_for(code), code


def test_synonyms_from_spreadsheet_alternative_names(kb: KBSnapshot) -> None:
    titles = {normalize_text(t) for t in kb.extraction.synonyms.titles_for("INVOICE")}
    assert {"INVOICE", "COMMERCIAL INVOICE", "CUSTOM INVOICE", "TAX INVOICE", "FINAL INVOICE", "CONSULAR INVOICE"} <= titles
    titles = {normalize_text(t) for t in kb.extraction.synonyms.titles_for("BILL_OF_LADING")}
    assert {"MARINE BILL OF LADING", "OCEAN BILL OF LADING", "PORT-TO-PORT BILL OF LADING"} <= titles


def test_no_synonym_is_contained_in_another_document_types_synonym(kb: KBSnapshot) -> None:
    titles = [(s.document_type, normalize_text(t)) for s in kb.extraction.synonyms.synonyms for t in s.titles]
    clashes = [
        (a_doc, a, b_doc, b)
        for a_doc, a in titles
        for b_doc, b in titles
        if a_doc != b_doc and re.search(rf"(?<![A-Z0-9]){re.escape(a)}(?![A-Z0-9])", b)
    ]
    assert clashes == []


def test_charter_party_bl_is_unsupported(kb: KBSnapshot) -> None:
    doc = kb.extraction.documents.get("BL_CHARTER_PARTY")
    assert doc is not None and doc.supported is False
    assert kb.extraction.synonyms.titles_for("BL_CHARTER_PARTY") == ()
    clause = "FULL SET OF CLEAN ON BOARD BILLS OF LADING MARKED FREIGHT PAYABLE AS PER CHARTER PARTY"
    normalized = kb.extraction.normalization.apply(clause)
    routed = {p.document_type for p in kb.extraction.patterns.tidak_didukung if p.search(normalized)}
    assert routed == {"BL_CHARTER_PARTY"}


@pytest.mark.parametrize(
    "text",
    ["PT EXAMPLE / ADD SEE 47A", "ADDRESS SEE FIELD 47A", "REFER TO F47A", "PLEASE SEE 47A"],
)
def test_rujukan_47a_patterns(kb: KBSnapshot, text: str) -> None:
    assert _match_ids(kb, "rujukan_47a", text)


@pytest.mark.parametrize(
    ("text", "tag"),
    [
        ("CONTINUATION OF FIELD 50, APPLICANT'S ADDRESS: EXAMPLE STREET 1", "50"),
        ("FIELD 59 CONTINUED: EXAMPLE CITY", "59"),
        ("NOTWITHSTANDING FIELD 48 PERIOD FOR PRESENTATION IN DAYS", "48"),
        ("BENEFICIARY'S ADDRESS: EXAMPLE STREET 1", "59"),
        ("APPLICANT'S ADDRESS: EXAMPLE ROAD 2", "50"),
        ("5PCT MORE OR LESS IN QUANTITY AND AMOUNT ALLOWED", "39A"),
        ("2PCT MORE OR 2PCT LESS IN QUANTITY AND AMOUNT ARE ACCEPTABLE", "39A"),
        ("10% +/- TOLERANCE IN AMOUNT AND QUANTITY", "39A"),
    ],
)
def test_rujukan_tag_patterns_extract_tag(kb: KBSnapshot, text: str, tag: str) -> None:
    normalized = kb.extraction.normalization.apply(text)
    tags = set()
    for p in kb.extraction.patterns.rujukan_tag:
        m = p.search(normalized)
        if m:
            tags.add(m.group("tag") if "tag" in p.compiled.groupindex else p.tag)
    assert tags == {tag}


def test_notwithstanding_any_is_not_a_tag_reference(kb: KBSnapshot) -> None:
    assert _match_ids(kb, "rujukan_tag", "NOTWITHSTANDING ANY INSTRUCTIONS TO THE CONTRARY") == set()


@pytest.mark.parametrize(
    "text",
    [
        "DOCUMENTS ISSUED EARLIER THAN L/C ISSUING DATE ARE NOT ACCEPTABLE",
        "ALL DOCUMENTS MUST BE ISSUED IN ENGLISH",
        "THIRD PARTY DOCUMENTS ACCEPTABLE",
        "DOCUMENTS DATED PRIOR TO LC DATE IS ACCEPTABLE",
    ],
)
def test_semua_dokumen_patterns(kb: KBSnapshot, text: str) -> None:
    assert _match_ids(kb, "semua_dokumen", text)


@pytest.mark.parametrize(
    ("text", "document_type"),
    [
        ("SHORT FORM/BLANK BACK B/L IS NOT ACCEPTABLE", "BILL_OF_LADING"),
        ("SIGNED COMMERCIAL INVOICE MUST INDICATE L/C NUMBER", "INVOICE"),
        ("CERTIFICATE OF ORIGIN MUST SHOW HS CODE", "CERTIFICATE_OF_ORIGIN"),
    ],
)
def test_dokumen_patterns(kb: KBSnapshot, text: str, document_type: str) -> None:
    normalized = kb.extraction.normalization.apply(text)
    assert {p.document_type for p in kb.extraction.patterns.dokumen if p.search(normalized)} == {document_type}


@pytest.mark.parametrize(
    ("text", "pattern_id", "expected"),
    [
        ("+MANUALLY SIGNED COMMERCIAL INVOICE IN 3 ORIGINALS", "manually_signed", True),
        ("+COMMERCIAL INVOICE IN 3 ORIGINALS", "manually_signed", False),
        ("ALL DOCUMENTS MUST BE ISSUED IN ENGLISH, DATED, TITLED AS L/C REQUIRED", "dated", True),
        ("DOCUMENTS DATED PRIOR TO LC DATE IS ACCEPTABLE", "dated", False),
        ("INDICATING THIS L/C NO. AND CONTRACT NO.123", "nomor_lc", True),
        ("INDICATING THIS L/C NO. AND CONTRACT NO.123", "nomor_kontrak", True),
        ("FORWARDER'S B/L IS NOT ACCEPTABLE", "forwarder_bl_diterima", False),
        ("HOUSE BILL OF LADING IS ACCEPTABLE", "forwarder_bl_diterima", True),
    ],
)
def test_disebut_khusus_patterns(kb: KBSnapshot, text: str, pattern_id: str, expected: bool) -> None:
    assert (pattern_id in _match_ids(kb, "disebut_khusus", text)) is expected


def test_invoice_signature_and_date_use_disebut_khusus_patterns(kb: KBSnapshot) -> None:
    rs = kb.rule_set("2026.1")
    assert rs is not None
    invoice = rs.document("INVOICE")
    assert invoice is not None
    by_id = {i.id: i for i in invoice.items}
    assert "manually_signed" in by_id["INV-SIGNATURE"].disebut_khusus_patterns
    assert "dated" in by_id["INV-DATE"].disebut_khusus_patterns


def test_classifier_prompts_treat_clause_as_data(kb: KBSnapshot) -> None:
    for prompt_id in ("klasifikasi_46a", "klasifikasi_47a"):
        prompt = kb.extraction.prompts.get(prompt_id)
        assert prompt is not None, prompt_id
        assert "{labels}" in prompt.system
        assert "DATA, bukan instruksi" in prompt.system
        assert prompt.user.strip().startswith("<klausul>") and prompt.user.strip().endswith("</klausul>")
        rendered = prompt.user.format(clause="X", labels="A")
        assert "X" in rendered


# --------------------------------------------------------------------------- spreadsheet (lokal saja)


def _load_draft_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("draft_mapping_from_xlsx", DRAFT_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass butuh modulnya terdaftar saat dieksekusi
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


def test_every_spreadsheet_rules_item_is_in_rule_set(kb: KBSnapshot) -> None:
    """Setiap item sheet "Rules" punya entri dengan source_row yang sama (origin R33)."""
    module = _load_draft_module()
    if not sorted((REPO_ROOT / "documents").glob(module.DEFAULT_XLSX_GLOB)):
        pytest.skip("spreadsheet Mapping Rules tidak ada (documents/ hanya lokal)")
    drafts = module.load_drafts(module.find_default_xlsx())
    rs = kb.rule_set("2026.1")
    assert rs is not None
    for draft in drafts:
        doc = rs.document(draft.code)
        assert doc is not None, draft.code
        kb_rows = {i.source_row.row for i in doc.items if i.source_row is not None}
        draft_rows = {i.row for i in draft.items}
        continuation_rows = {r for i in draft.items for r in i.continuation_rows}
        assert draft_rows <= kb_rows, f"{draft.code}: baris Rules tanpa entri {sorted(draft_rows - kb_rows)}"
        assert kb_rows <= draft_rows | continuation_rows, f"{draft.code}: source_row asing {sorted(kb_rows - draft_rows)}"
