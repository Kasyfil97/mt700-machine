"""Buat draf YAML rule set (Invoice, B/L, CoO) dari spreadsheet Mapping Rules.

Pemakaian::

    python scripts/draft_mapping_from_xlsx.py                     # tulis ke stdout
    python scripts/draft_mapping_from_xlsx.py --out-dir /tmp/draf  # satu file per dokumen
    python scripts/draft_mapping_from_xlsx.py --xlsx "path/ke/Mapping Rules.xlsx"

Sumber:

- Sheet "Rules": satu item per baris yang kolom "Item"-nya terisi. Baris berikutnya yang
  kolom "Item"-nya kosong adalah lanjutan item tersebut (teks digabung per kolom).
- Sheet "Invoice", "Bill of Lading", "Certificate of Origin": hanya kolom nama kolom
  dokumen, "Field MT 700", dan "Value Compare to MT 700 Should Be" yang dibaca, lalu
  ditulis sebagai komentar petunjuk. Kolom contoh pengisian (berisi data nasabah) tidak
  pernah dibaca.

Hasilnya adalah DRAF: ``check_type``, ``mandatory``, ``citation`` pasal, dan pola "disebut
khusus" masih harus dikurasi manual sebelum disalin ke ``knowledge_base/rulesets/<versi>/``.
Setiap item membawa ``source_row`` ke baris sheet "Rules" asalnya.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_XLSX_GLOB = "Mapping Rules*.xlsx"

RULES_SHEET = "Rules"
RULES_HEADERS = {
    "title": "Document Title",
    "alt_names": "Alternative Name of Document Title",
    "item": "Item",
    "field": "Field in LC",
    "not_mentioned": "Not specifically mentioned in LC",
    "mentioned": "Specifically mentioned in LC",
    "reject": "To be rejected",
    "rules": "Rules",
}

# Kode dokumen dan prefiks ID item, dicocokkan dengan awalan judul dokumen di sheet "Rules".
DOCUMENTS: tuple[tuple[str, str, str, str, str], ...] = (
    # (awalan judul, kode dokumen, prefiks ID, nama file, sheet detail)
    ("invoice", "INVOICE", "INV", "invoice.yaml", "Invoice"),
    ("bill of lad", "BILL_OF_LADING", "BL", "bill_of_lading.yaml", "Bill of Lading"),
    ("certificate of origin", "CERTIFICATE_OF_ORIGIN", "COO", "certificate_of_origin.yaml", "Certificate of Origin"),
)

DETAIL_HEADERS = {
    "identifier": "Kolom Identifier",
    "column": "Kolom",
    "field": "Field MT 700",
    "compare": "Value Compare to MT 700 Should Be",
}

TAG_RE = re.compile(r"^F?(\d{2}[A-Z]?)$")
TODO = "TODO"


@dataclass
class DraftItem:
    row: int
    item: str
    tags: list[str] = field(default_factory=list)
    unknown_tags: list[str] = field(default_factory=list)
    not_mentioned: list[str] = field(default_factory=list)
    mentioned: list[str] = field(default_factory=list)
    reject: list[str] = field(default_factory=list)
    rules: str | None = None
    continuation_rows: list[int] = field(default_factory=list)


@dataclass
class DraftDocument:
    code: str
    prefix: str
    filename: str
    detail_sheet: str
    title: str
    title_row: int
    alt_names: list[str] = field(default_factory=list)
    items: list[DraftItem] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)


def _text(value: object) -> str | None:
    """Teks sel yang sudah dibersihkan; ``None`` untuk sel kosong, ``-``, atau satu karakter."""
    if value is None:
        return None
    text = "\n".join(line.rstrip() for line in str(value).replace("\r\n", "\n").split("\n")).strip()
    if len(text) <= 1:  # "-" berarti tidak ada; satu huruf (mis. "a") dianggap salah ketik
        return None
    return text


def _append(target: list[str], value: object) -> None:
    text = _text(value)
    if text is not None and text not in target:  # buang baris kembar (mis. Rules!G56 = G57)
        target.append(text)


def _header_index(ws, headers: dict[str, str], header_row: int = 1) -> dict[str, int]:
    found = {str(c.value).strip(): c.column for c in ws[header_row] if c.value is not None}
    missing = [h for h in headers.values() if h not in found]
    if missing:
        raise SystemExit(f"sheet '{ws.title}': kolom header tidak ditemukan: {missing}")
    return {key: found[h] for key, h in headers.items()}


def _document_for(title: str) -> tuple[str, str, str, str] | None:
    lowered = title.lower()
    for start, code, prefix, filename, sheet in DOCUMENTS:
        if lowered.startswith(start):
            return code, prefix, filename, sheet
    return None


def _split_names(value: object) -> list[str]:
    text = _text(value)
    if text is None:
        return []
    names = [re.sub(r"^[-•]\s*", "", line).strip() for line in text.split("\n")]
    return [n for n in names if n and not n.lower().startswith("atau ")]


def read_rules(wb) -> list[DraftDocument]:
    """Baca sheet "Rules" menjadi dokumen beserta item dan baris lanjutannya."""
    ws = wb[RULES_SHEET]
    col = _header_index(ws, RULES_HEADERS)
    documents: list[DraftDocument] = []
    current_doc: DraftDocument | None = None
    current_item: DraftItem | None = None
    for row in range(2, ws.max_row + 1):
        cell = lambda key: ws.cell(row=row, column=col[key]).value  # noqa: E731
        title = _text(cell("title"))
        if title is not None:
            match = _document_for(title)
            if match is None:
                print(f"peringatan: Rules!{row}: judul dokumen tidak dikenal '{title}', dilewati", file=sys.stderr)
                current_doc, current_item = None, None
                continue
            code, prefix, filename, sheet = match
            current_doc = DraftDocument(code, prefix, filename, sheet, title, row, _split_names(cell("alt_names")))
            documents.append(current_doc)
            current_item = None
        if current_doc is None:
            continue
        item_name = _text(cell("item"))
        if item_name is not None:
            current_item = DraftItem(row=row, item=" ".join(item_name.split()))
            current_doc.items.append(current_item)
            for token in (_text(cell("field")) or "").replace(",", " ").split():
                m = TAG_RE.match(token.strip().upper())
                (current_item.tags if m else current_item.unknown_tags).append(m.group(1) if m else token)
            current_item.rules = _text(cell("rules"))
        elif current_item is None:
            continue
        else:
            has_content = any(_text(cell(k)) for k in ("not_mentioned", "mentioned", "reject"))
            if not has_content:
                continue
            current_item.continuation_rows.append(row)
        _append(current_item.not_mentioned, cell("not_mentioned"))
        _append(current_item.mentioned, cell("mentioned"))
        _append(current_item.reject, cell("reject"))
    return documents


def read_detail_hints(wb, sheet: str) -> list[str]:
    """Petunjuk kolom dokumen → field MT 700 dari sheet detail (tanpa contoh pengisian)."""
    if sheet not in wb.sheetnames:
        return [f"sheet '{sheet}' tidak ada"]
    ws = wb[sheet]
    col = _header_index(ws, DETAIL_HEADERS)
    hints = []
    for row in range(2, ws.max_row + 1):
        get = lambda key: _text(ws.cell(row=row, column=col[key]).value)  # noqa: E731
        name = get("column") or get("identifier")
        tag, compare = get("field"), get("compare")
        if not (tag or compare):
            continue
        label = " ".join((name or "(tanpa nama kolom)").split())
        parts = [f"{sheet}!{row}: {label}"]
        if tag:
            parts.append(f"-> {tag}")
        if compare:
            parts.append("banding: " + " / ".join(compare.split("\n")))
        hints.append(" ".join(parts))
    return hints


# --------------------------------------------------------------------------- YAML


def _scalar(text: str) -> str:
    """Skalar YAML: string bertanda kutip ganda (escape JSON juga sah di YAML)."""
    return json.dumps(text, ensure_ascii=False)


def _block(key: str, text: str, indent: int) -> list[str]:
    pad = " " * indent
    if "\n" not in text:
        return [f"{pad}{key}: {_scalar(text)}"]
    lines = [f"{pad}{key}: |-"]
    lines += [f"{pad}  {line}" if line else "" for line in text.split("\n")]
    return lines


def render_document(doc: DraftDocument, sheet_name: str = RULES_SHEET) -> str:
    out = [
        "# DRAF hasil scripts/draft_mapping_from_xlsx.py — kurasi manual sebelum dipakai.",
        f"# Sumber: sheet '{sheet_name}' baris {doc.title_row} ('{doc.title}').",
    ]
    if doc.alt_names:
        out.append("# Alternative Name of Document Title: " + "; ".join(doc.alt_names))
    out += [f"document_type: {doc.code}", "items:"]
    for n, item in enumerate(doc.items, start=1):
        out.append(f"  - id: {doc.prefix}-{n:03d}")
        if item.continuation_rows:
            out.append(f"    # baris lanjutan: {', '.join(map(str, item.continuation_rows))}")
        out.append(f"    item: {_scalar(item.item)}")
        tags = ", ".join(_scalar(t) for t in item.tags)
        out.append(f"    source_tags: [{tags}]" + ("" if item.tags else "  # TODO: kolom Field in LC kosong"))
        if item.unknown_tags:
            out.append(f"    # token Field in LC tidak dikenali: {item.unknown_tags}")
        out.append(f"    mandatory: true  # {TODO}")
        out.append(f"    check_type: todo")
        out.append("    rule_text:")
        out += _block("tidak_disebut", "\n".join(item.not_mentioned) or TODO, 6)
        out += _block("disebut", "\n".join(item.mentioned) or TODO, 6)
        if item.reject:
            out += _block("reject_condition", "\n".join(item.reject), 4)
        out.append(f"    citation: {_scalar(item.rules or TODO)}  # {TODO}: pasal UCP 600 / ISBP 745")
        out.append(f"    source_row: {{sheet: {sheet_name}, row: {item.row}}}")
    if doc.hints:
        out.append("")
        out.append(f"# Petunjuk field dari sheet '{doc.detail_sheet}':")
        out += [f"#   {h}" for h in doc.hints]
    return "\n".join(out) + "\n"


def find_default_xlsx() -> Path:
    matches = sorted((REPO_ROOT / "documents").glob(DEFAULT_XLSX_GLOB))
    if not matches:
        raise SystemExit(f"spreadsheet tidak ditemukan: {REPO_ROOT / 'documents' / DEFAULT_XLSX_GLOB}")
    return matches[0]


def load_drafts(xlsx: Path) -> list[DraftDocument]:
    import openpyxl

    wb = openpyxl.load_workbook(xlsx, read_only=False, data_only=True)
    documents = read_rules(wb)
    for doc in documents:
        doc.hints = read_detail_hints(wb, doc.detail_sheet)
    return documents


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--xlsx", type=Path, help=f"path spreadsheet (default: documents/{DEFAULT_XLSX_GLOB})")
    parser.add_argument("--out-dir", type=Path, help="folder tujuan; tanpa opsi ini hasil ditulis ke stdout")
    args = parser.parse_args(argv)
    xlsx = args.xlsx or find_default_xlsx()
    documents = load_drafts(xlsx)
    if args.out_dir:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        for doc in documents:
            path = args.out_dir / doc.filename
            path.write_text(render_document(doc), encoding="utf-8")
            print(f"{path}: {len(doc.items)} item", file=sys.stderr)
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        for doc in documents:
            sys.stdout.write(f"--- # {doc.filename}\n")
            sys.stdout.write(render_document(doc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
