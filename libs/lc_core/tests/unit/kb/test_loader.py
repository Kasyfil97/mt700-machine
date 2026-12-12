from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from lc_core.kb import KBLoadError, load_extraction, load_kb, load_rule_set
from lc_core.kb.loader import load_yaml_file, parse_yaml_bytes
from tests.conftest import VALID_KB_DIR
from tests.unit.kb.conftest import BROKEN_VARIANTS


def _issues(exc: pytest.ExceptionInfo[KBLoadError]) -> str:
    return "\n".join(exc.value.issues)


# --------------------------------------------------------------------------- KB valid


def test_valid_kb_loads_with_versions_and_hashes() -> None:
    snap = load_kb(VALID_KB_DIR)
    assert snap.rule_set_versions == ("1.10", "2025.9", "2026.1")
    assert snap.extraction.version == "2026.12.1"
    hashes = [snap.content_sha256, snap.extraction.content_sha256, *(rs.content_sha256 for rs in snap.rule_sets)]
    assert all(len(h) == 64 and int(h, 16) >= 0 for h in hashes)
    assert len(set(hashes)) == len(hashes)


def test_rule_set_contents_are_typed() -> None:
    rs = load_kb(VALID_KB_DIR).rule_set("2026.1")
    assert rs is not None
    assert rs.status == "draft"
    assert rs.manifest.valid_from is None and rs.manifest.valid_to is None
    assert rs.document_types == ("BILL_OF_LADING", "INVOICE")
    invoice = rs.document("INVOICE")
    assert invoice is not None
    title = invoice.items[0]
    assert title.source_tags == ("46A", "47A")
    assert title.rule_text.disebut and title.rule_text.tidak_disebut
    assert title.source_row is not None and title.source_row.row == 2
    assert title.disusun_manual is False
    manual = [i for i in invoice.items if i.id == "INV-DATE"][0]
    assert manual.source_row is None and manual.disusun_manual is True
    assert rs.stamp.version == "2026.1" and rs.stamp.status == "draft"


def test_approved_manifest_dates_parsed() -> None:
    rs = load_kb(VALID_KB_DIR).rule_set("2025.9")
    assert rs is not None
    assert rs.manifest.valid_from == date(2025, 1, 1)
    assert rs.manifest.valid_to == date(2025, 12, 31)
    assert rs.manifest.approver == "Trade Ops Sintetis"


def test_extraction_contents() -> None:
    ex = load_kb(VALID_KB_DIR).extraction
    cp = ex.documents.get("BL_CHARTER_PARTY")
    assert cp is not None and cp.supported is False
    assert "COMMERCIAL INVOICE" in ex.synonyms.titles_for("INVOICE")
    tag_pattern = ex.patterns.get("notwithstanding_field")
    assert tag_pattern is not None
    match = tag_pattern.search("notwithstanding field 48 the period is 21 days")
    assert match is not None and match.group("tag") == "48"
    assert ex.patterns.get("manually_signed").search("+manually signed invoice")  # type: ignore[union-attr]
    assert [p.id for p in ex.patterns.category("tidak_didukung")] == ["charter_party"]
    assert ex.normalization.apply("  full set  b / l ") == "FULL SET B/L"
    prompt = ex.prompts.get("klasifikasi_46a")
    assert prompt is not None and prompt.version == "1"
    assert ex.stamp.version == "2026.12.1"


def test_hash_is_deterministic_and_content_sensitive(make_kb: Callable[..., Path]) -> None:
    a, b = make_kb(), make_kb()
    snap_a, snap_b = load_kb(a), load_kb(b)
    assert snap_a.content_sha256 == snap_b.content_sha256
    path = b / "rulesets" / "2026.1" / "invoice.yaml"
    path.write_bytes(path.read_bytes() + b"\n# komentar\n")
    snap_c = load_kb(b)
    assert snap_c.content_sha256 != snap_a.content_sha256
    assert snap_c.rule_set("2026.1").content_sha256 != snap_a.rule_set("2026.1").content_sha256  # type: ignore[union-attr]
    assert snap_c.rule_set("2025.9").content_sha256 == snap_a.rule_set("2025.9").content_sha256  # type: ignore[union-attr]
    assert snap_c.extraction.content_sha256 == snap_a.extraction.content_sha256


def test_snapshot_is_immutable() -> None:
    snap = load_kb(VALID_KB_DIR)
    with pytest.raises(ValidationError):
        snap.content_sha256 = "0" * 64  # type: ignore[misc]
    rs = snap.rule_sets[0]
    with pytest.raises(ValidationError):
        rs.manifest.status = "approved"  # type: ignore[misc]
    assert isinstance(rs.documents, tuple)
    assert isinstance(rs.documents[0].items[0].source_tags, tuple)


# --------------------------------------------------------------------------- YAML


def test_unquoted_version_1_10_stays_string() -> None:
    rs = load_rule_set(VALID_KB_DIR / "rulesets" / "1.10")
    assert rs.version == "1.10"
    assert isinstance(rs.version, str)


def test_float_scalars_keep_original_text() -> None:
    assert parse_yaml_bytes(b"a: 1.10\nb: 1e3\nc: 2.50\n", Path("x.yaml")) == {"a": "1.10", "b": "1e3", "c": "2.50"}


def test_yaml_1_2_booleans() -> None:
    # YAML 1.2: yes/no/on/off adalah string, bukan boolean.
    assert parse_yaml_bytes(b"a: yes\nb: off\nc: true\n", Path("x.yaml")) == {"a": "yes", "b": "off", "c": True}


def test_lists_become_tuples() -> None:
    assert parse_yaml_bytes(b"a: [1, [2, 3]]\n", Path("x.yaml")) == {"a": (1, (2, 3))}


def test_duplicate_key_rejected_with_location(make_kb: Callable[..., Path]) -> None:
    root = make_kb("duplicate_key")
    with pytest.raises(KBLoadError) as info:
        load_kb(root)
    text = _issues(info)
    manifest = root / "rulesets" / "2026.1" / "manifest.yaml"
    assert f"{manifest}:4:1" in text
    assert "key ganda" in text and '"status"' in text


def test_duplicate_key_in_nested_mapping(tmp_path: Path) -> None:
    path = tmp_path / "x.yaml"
    path.write_text("items:\n  - id: A\n    item: x\n    id: B\n", encoding="utf-8")
    with pytest.raises(KBLoadError, match=r"x\.yaml:4:5: key ganda"):
        load_yaml_file(path)


def test_invalid_yaml_syntax_reports_location(make_kb: Callable[..., Path]) -> None:
    root = make_kb("invalid_yaml")
    with pytest.raises(KBLoadError) as info:
        load_kb(root)
    assert f"{root / 'extraction' / 'synonyms.yaml'}:" in _issues(info)
    assert "YAML tidak valid" in _issues(info)


def test_non_utf8_rejected(tmp_path: Path) -> None:
    path = tmp_path / "x.yaml"
    path.write_bytes(b"a: \xff\xfe\n")
    with pytest.raises(KBLoadError, match="UTF-8"):
        load_yaml_file(path)


def test_utf8_bom_tolerated() -> None:
    assert parse_yaml_bytes(b"\xef\xbb\xbfa: 1\n", Path("x.yaml")) == {"a": 1}


def test_empty_file_rejected(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    (root / "extraction" / "prompts.yaml").write_text("# kosong\n", encoding="utf-8")
    with pytest.raises(KBLoadError, match="prompts.yaml: isi file harus berupa mapping, bukan kosong"):
        load_kb(root)


def test_top_level_list_rejected(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    (root / "rulesets" / "2026.1" / "invoice.yaml").write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(KBLoadError, match="harus berupa mapping"):
        load_kb(root)


# --------------------------------------------------------------------------- validasi skema


@pytest.mark.parametrize(
    ("variant", "fragment"),
    [
        ("unknown_field", "items.0.severity: Extra inputs are not permitted"),
        ("unknown_field_extraction", "normalization.yaml: lowercase: Extra inputs are not permitted"),
    ],
)
def test_unknown_field_rejected(make_kb: Callable[..., Path], variant: str, fragment: str) -> None:
    with pytest.raises(KBLoadError) as info:
        load_kb(make_kb(variant))
    assert fragment in _issues(info)


@pytest.mark.parametrize(
    ("variant", "fragment"),
    [
        ("missing_source_row", "wajib berpenanda disusun_manual"),
        ("version_mismatch", "harus sama dengan nama folder"),
        ("approved_without_approver", "wajib mencantumkan approver"),
        ("int_version", "version: Input should be a valid string"),
        ("bad_date", "tanggal harus berformat YYYY-MM-DD"),
        ("invalid_regex", "regex tidak valid"),
        ("missing_synonym", "tanpa sinonim judul: ['CERTIFICATE_OF_ORIGIN']"),
        ("stray_yml", "pakai ekstensi .yaml"),
        ("unknown_pattern_ref", "pola disebut_khusus tidak dikenal ['hand_signed']"),
        ("unsupported_document", "'BL_CHARTER_PARTY' ditandai tidak didukung"),
        ("overlapping_approved", "tumpang tindih"),
    ],
)
def test_invalid_variants_rejected(make_kb: Callable[..., Path], variant: str, fragment: str) -> None:
    with pytest.raises(KBLoadError) as info:
        load_kb(make_kb(variant))
    assert fragment in _issues(info)


@pytest.mark.parametrize("variant", BROKEN_VARIANTS)
def test_every_broken_fixture_is_rejected(make_kb: Callable[..., Path], variant: str) -> None:
    with pytest.raises(KBLoadError):
        load_kb(make_kb(variant))


def test_all_issues_reported_together(make_kb: Callable[..., Path]) -> None:
    with pytest.raises(KBLoadError) as info:
        load_kb(make_kb("unknown_field", "invalid_yaml", "missing_source_row"))
    text = _issues(info)
    assert "synonyms.yaml" in text
    assert "bill_of_lading.yaml" in text


def test_load_error_is_problem_ready() -> None:
    err = KBLoadError(["a: satu", "b: dua"])
    assert err.code == "kb_tidak_valid"
    assert err.extra["issues"] == ["a: satu", "b: dua"]


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


_ITEM = """document_type: INVOICE
items:
  - id: {id}
    item: Title
    mandatory: true
    check_type: judul_dokumen
    rule_text: {{tidak_disebut: x, disebut: y}}
    disusun_manual: true
"""


@pytest.mark.parametrize(
    ("rel", "text", "fragment"),
    [
        # tag SWIFT tidak valid
        (
            "rulesets/2026.1/invoice.yaml",
            "document_type: INVOICE\nitems:\n  - id: A\n    item: x\n    source_tags: [4A]\n    mandatory: true\n"
            "    check_type: t\n    rule_text: {tidak_disebut: x, disebut: y}\n    disusun_manual: true\n",
            "source_tags.0",
        ),
        # rule text "disebut" wajib ada
        (
            "rulesets/2026.1/invoice.yaml",
            "document_type: INVOICE\nitems:\n  - id: A\n    item: x\n    mandatory: true\n    check_type: t\n"
            "    rule_text: {tidak_disebut: x}\n    disusun_manual: true\n",
            "rule_text.disebut: Field required",
        ),
        # strict: boolean tidak boleh berupa string
        (
            "rulesets/2026.1/invoice.yaml",
            "document_type: INVOICE\nitems:\n  - id: A\n    item: x\n    mandatory: 'yes'\n    check_type: t\n"
            "    rule_text: {tidak_disebut: x, disebut: y}\n    disusun_manual: true\n",
            "mandatory: Input should be a valid boolean",
        ),
        # status tidak dikenal
        (
            "rulesets/2026.1/manifest.yaml",
            'version: "2026.1"\nstatus: active\napplicable_rules: [UCP LATEST VERSION]\n',
            "status: Input should be 'draft', 'approved' or 'retired'",
        ),
        # applicable_rules kosong
        ("rulesets/2026.1/manifest.yaml", 'version: "2026.1"\nstatus: draft\napplicable_rules: []\n', "applicable_rules"),
        # applicable_rules ganda setelah normalisasi
        (
            "rulesets/2026.1/manifest.yaml",
            'version: "2026.1"\nstatus: draft\napplicable_rules: [UCP LATEST VERSION, " ucp latest  version"]\n',
            "applicable_rules ganda",
        ),
        # valid_to sebelum valid_from
        (
            "rulesets/2026.1/manifest.yaml",
            'version: "2026.1"\nstatus: draft\nvalid_from: 2026-02-01\nvalid_to: 2026-01-01\n'
            "applicable_rules: [UCP LATEST VERSION]\n",
            "valid_to tidak boleh lebih awal",
        ),
        # tanggal dengan jam ditolak
        (
            "rulesets/2026.1/manifest.yaml",
            'version: "2026.1"\nstatus: draft\nvalid_from: 2026-02-01 10:00:00\napplicable_rules: [UCP LATEST VERSION]\n',
            "tidak boleh memuat jam",
        ),
        # ID item ganda dalam satu dokumen
        (
            "rulesets/2026.1/invoice.yaml",
            _ITEM.format(id="A") + _ITEM.format(id="A").split("items:\n", 1)[1],
            "ID item ganda",
        ),
        # ID item ganda lintas dokumen dalam satu rule set
        ("rulesets/2026.1/bill_of_lading.yaml", _ITEM.format(id="INV-TITLE").replace("INVOICE", "BILL_OF_LADING"), "ID item ganda di rule set"),
        # dua file untuk jenis dokumen yang sama
        ("rulesets/2026.1/invoice2.yaml", _ITEM.format(id="Z"), "jenis dokumen ganda"),
        # jenis dokumen tidak dikenal knowledge ekstraksi
        ("rulesets/2026.1/packing.yaml", _ITEM.format(id="Z").replace("INVOICE", "UNKNOWN_DOC"), "tidak ada di knowledge ekstraksi"),
        # rule set tanpa file dokumen
        ("rulesets/2027.1/manifest.yaml", 'version: "2027.1"\nstatus: retired\napplicable_rules: [X]\n', "tidak punya file dokumen"),
        # source_tags rule harus ada di katalog tag MT700
        (
            "rulesets/2026.1/invoice.yaml",
            "document_type: INVOICE\nitems:\n  - id: A\n    item: x\n    source_tags: [\"99Z\"]\n    mandatory: true\n"
            "    check_type: t\n    rule_text: {tidak_disebut: x, disebut: y}\n    disusun_manual: true\n",
            "tidak ada di katalog tag MT700",
        ),
        # katalog tag wajib mencakup semua jenis pesan yang didukung
        ("extraction/tag_catalog.yaml", 'message_types:\n  MT700: {"20": Documentary Credit Number}\n', "katalog tag tanpa jenis pesan"),
        # katalog tag: jenis pesan yang tidak didukung kode
        (
            "extraction/tag_catalog.yaml",
            'message_types:\n  MT700: {"20": A}\n  MT701: {"20": A}\n  MT707: {"20": A}\n  MT708: {"20": A}\n  MT799: {"20": A}\n',
            "jenis pesan tidak didukung",
        ),
        # katalog tag: format tag salah
        (
            "extraction/tag_catalog.yaml",
            'message_types:\n  MT700: {"2X0": A}\n  MT701: {"20": A}\n  MT707: {"20": A}\n  MT708: {"20": A}\n',
            "String should match pattern",
        ),
        # pola: phrase dan regex bersamaan
        ("extraction/patterns.yaml", "semua_dokumen:\n  - {id: a, phrase: X, regex: Y}\n", "tepat satu dari phrase atau regex"),
        # pola dokumen tanpa document_type
        ("extraction/patterns.yaml", "dokumen:\n  - {id: a, phrase: INVOICE}\n", "wajib punya document_type"),
        # pola rujukan_tag tanpa grup tag dan tanpa field tag
        ("extraction/patterns.yaml", "rujukan_tag:\n  - {id: a, regex: 'FIELD \\d+'}\n", "rujukan_tag"),
        # pola tidak_didukung menunjuk jenis dokumen yang didukung
        ("extraction/patterns.yaml", "tidak_didukung:\n  - {id: a, phrase: X, document_type: INVOICE}\n", "menunjuk jenis dokumen yang didukung"),
        # ID pola ganda lintas kategori
        ("extraction/patterns.yaml", "semua_dokumen:\n  - {id: a, phrase: X}\ndisebut_khusus:\n  - {id: a, phrase: Y}\n", "ID pola ganda"),
        # sinonim ganda lintas jenis dokumen
        (
            "extraction/synonyms.yaml",
            "synonyms:\n  - {document_type: INVOICE, titles: [INVOICE]}\n"
            "  - {document_type: BILL_OF_LADING, titles: [' invoice']}\n"
            "  - {document_type: CERTIFICATE_OF_ORIGIN, titles: [COO]}\n",
            "sinonim judul ganda",
        ),
        # sinonim untuk jenis dokumen yang tidak dikenal
        (
            "extraction/synonyms.yaml",
            "synonyms:\n  - {document_type: INVOICE, titles: [INVOICE]}\n  - {document_type: BILL_OF_LADING, titles: [B/L]}\n"
            "  - {document_type: CERTIFICATE_OF_ORIGIN, titles: [COO]}\n  - {document_type: NOPE, titles: [N]}\n",
            "jenis dokumen tidak dikenal 'NOPE'",
        ),
        # kode jenis dokumen ganda
        (
            "extraction/documents.yaml",
            "document_types:\n  - {code: INVOICE, name: a, supported: true}\n  - {code: INVOICE, name: b, supported: true}\n",
            "kode jenis dokumen ganda",
        ),
        # placeholder prompt tidak dikenal
        (
            "extraction/prompts.yaml",
            "prompts:\n  - {id: p, version: '1', system: 'Halo {nama}', user: '{clause}'}\n",
            "placeholder tidak dikenal ['nama']",
        ),
        # prompt user tanpa {clause}
        ("extraction/prompts.yaml", "prompts:\n  - {id: p, version: '1', system: s, user: u}\n", "wajib memuat {clause}"),
        # template format rusak
        ("extraction/prompts.yaml", "prompts:\n  - {id: p, version: '1', system: 'a {', user: '{clause}'}\n", "template tidak valid"),
        # decimal_separator di luar pilihan
        ("extraction/normalization.yaml", "decimal_separator: ';'\n", "decimal_separator"),
        # file tak dikenal di folder extraction
        ("extraction/extra.yaml", "a: 1\n", "file tidak dikenal"),
    ],
)
def test_schema_and_cross_validation(make_kb: Callable[..., Path], rel: str, text: str, fragment: str) -> None:
    root = make_kb()
    _write(root, rel, text)
    with pytest.raises(KBLoadError) as info:
        load_kb(root)
    assert fragment in _issues(info)


def test_missing_extraction_file(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    (root / "extraction" / "patterns.yaml").unlink()
    with pytest.raises(KBLoadError, match="patterns.yaml: file tidak ditemukan"):
        load_extraction(root / "extraction")


def test_missing_rule_set_manifest(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    (root / "rulesets" / "2026.1" / "manifest.yaml").unlink()
    with pytest.raises(KBLoadError, match="manifest.yaml: file tidak ditemukan"):
        load_kb(root)


def test_no_rule_sets(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    for d in (root / "rulesets").iterdir():
        for f in d.iterdir():
            f.unlink()
        d.rmdir()
    with pytest.raises(KBLoadError, match="tidak ada versi rule set"):
        load_kb(root)


def test_hash_matches_file_bytes(make_kb: Callable[..., Path]) -> None:
    """Hash rule set hanya bergantung pada nama dan byte file di foldernya."""
    root = make_kb()
    rs_dir = root / "rulesets" / "2025.9"
    h = hashlib.sha256()
    for path in sorted(rs_dir.glob("*.yaml")):
        for part in (path.name.encode(), path.read_bytes()):
            h.update(len(part).to_bytes(8, "big"))
            h.update(part)
    assert load_rule_set(rs_dir).content_sha256 == h.hexdigest()
