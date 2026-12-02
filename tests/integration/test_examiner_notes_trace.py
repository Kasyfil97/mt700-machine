"""Penelusuran catatan examiner ke poin cek (U13).

Membaca tabel di ``docs/validation/examiner-notes-trace.md`` dan memastikan setiap ``item_id``
yang dirujuk ada di instance dengan kunci dan kode dokumen yang sama pada output alur gabungan
sampel tersebut. Bagian yang membutuhkan sampel dilewati jika ``documents/`` tidak ada.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.integration.conftest import SAMPLE_PDFS, requires_samples

REPO_ROOT = Path(__file__).resolve().parents[2]
TRACE_DOC = REPO_ROOT / "docs" / "validation" / "examiner-notes-trace.md"
VALIDATION_DOCS = sorted((REPO_ROOT / "docs" / "validation").glob("*.md"))
SECTION = "## Penelusuran"
COLUMNS = ("sampel", "kategori", "kode_dokumen", "instance", "item_id", "cakupan")
DOCUMENT_TYPES = {"INVOICE", "BILL_OF_LADING", "CERTIFICATE_OF_ORIGIN"}


@dataclass(frozen=True)
class TraceRow:
    sample_id: str
    kategori: str
    document_type: str
    instance_key: str
    item_ids: tuple[str, ...]
    cakupan: str


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_trace(text: str) -> list[TraceRow]:
    """Baris tabel di bawah heading ``## Penelusuran`` sampai heading berikutnya."""
    lines = text.splitlines()
    start = lines.index(SECTION) + 1
    rows: list[TraceRow] = []
    header_seen = False
    for line in lines[start:]:
        if line.startswith("## "):
            break
        if not line.startswith("|"):
            continue
        cells = _cells(line)
        if not header_seen:
            assert tuple(cells) == COLUMNS, f"header tabel penelusuran tidak sesuai: {cells}"
            header_seen = True
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        assert len(cells) == len(COLUMNS), f"jumlah kolom salah: {line}"
        sample_id, kategori, document_type, instance_key, item_ids, cakupan = cells
        rows.append(
            TraceRow(
                sample_id=sample_id,
                kategori=kategori,
                document_type=document_type,
                instance_key=instance_key,
                item_ids=tuple(i.strip() for i in item_ids.split(",") if i.strip()),
                cakupan=cakupan,
            )
        )
    return rows


TRACE_ROWS = parse_trace(TRACE_DOC.read_text(encoding="utf-8"))


def test_trace_table_is_well_formed() -> None:
    assert TRACE_ROWS, "tabel penelusuran kosong"
    for row in TRACE_ROWS:
        assert re.fullmatch(r"(0[1-9]|10)", row.sample_id), row
        assert row.document_type in DOCUMENT_TYPES, row
        assert row.instance_key.startswith(f"{row.document_type}:"), row
        assert re.fullmatch(r"[A-Z_]+:v\d+:46A:\d+", row.instance_key), row
        assert row.item_ids and all(re.fullmatch(r"[A-Z]+(-[A-Z0-9]+)+", i) for i in row.item_ids), row
        assert row.cakupan in ("langsung", "parsial"), row
        assert row.kategori, row


def test_validation_docs_contain_no_sample_identifiers() -> None:
    """Dokumen validasi ikut di-commit: tidak boleh memuat nomor LC/referensi sampel."""
    forbidden = re.compile(r"\b(ELC|LC[A-Z]{2,})\d{6,}|\d{8,}")
    for doc in VALIDATION_DOCS:
        text = doc.read_text(encoding="utf-8")
        assert not forbidden.search(text), f"{doc.name} memuat nomor yang mirip identitas sampel"
        for path in SAMPLE_PDFS.values():
            reference = path.parent.name[3:].strip()
            assert not reference or reference not in text, f"{doc.name} memuat referensi sampel"


@requires_samples
@pytest.mark.parametrize("row", TRACE_ROWS, ids=lambda r: f"{r.sample_id}-{r.instance_key}-{'+'.join(r.item_ids)}")
def test_trace_refers_to_existing_check_points(combined_sample_outputs, row: TraceRow) -> None:
    body = combined_sample_outputs[row.sample_id]
    assert body["tahap2"] is not None, f"sampel {row.sample_id} tanpa hasil Tahap 2"
    instances = [
        inst
        for cand in body["tahap2"]["candidates"]
        if cand["status"] == "aktif"
        for inst in cand["instances"]
        if inst["key"] == row.instance_key
    ]
    assert instances, f"sampel {row.sample_id}: instance {row.instance_key} tidak ada di output"
    for inst in instances:
        assert inst["document_type"] == row.document_type
        item_ids = {cp["item_id"] for cp in inst["check_points"]}
        missing = [i for i in row.item_ids if i not in item_ids]
        assert not missing, f"sampel {row.sample_id} {row.instance_key}: poin cek tidak ada: {missing}"
