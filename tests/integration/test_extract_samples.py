"""Integrasi U4 pada kesepuluh sampel asli di ``documents/`` (dilewati jika folder tidak ada).

Teks sampel hanya dibaca di memori; tidak ada teks sampel yang ditulis ke fixture/golden.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from lc_service.config import Settings
from lc_service.pdf import PdfWorkerPool, SwiftLayout, extract_pdf_sync, parse_layout
from lc_service.pdf.layout import BANK_HEADER_RE, BRANCH_HEADER_RE

SAMPLES_DIR = Path(__file__).resolve().parents[2] / "documents" / "Sampel Dokumen Eksplorasi"


def _sample_pdfs() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in sorted(SAMPLES_DIR.glob("*/Copy SWIFT Incoming-*.pdf")):
        found[path.parent.name[:2]] = path
    return found


SAMPLES = _sample_pdfs()

pytestmark = pytest.mark.skipif(len(SAMPLES) != 10, reason="sampel asli di documents/ tidak tersedia")

MULTI_MESSAGE = {"05", "08"}
FOOTER_RE = re.compile(r"^ELC\d+ADV\d+ \d+/\d+$")


@pytest.fixture(scope="module")
def settings() -> Settings:
    return Settings(environment="local", max_pages_per_file=50, parse_timeout_seconds=60)


@pytest.fixture(scope="module")
def layouts(settings: Settings) -> Iterator[dict[str, tuple[int, SwiftLayout]]]:
    with PdfWorkerPool.from_settings(settings, max_workers=2) as pool:
        result = {}
        for sample_id, path in SAMPLES.items():
            extracted = extract_pdf_sync(path.read_bytes(), settings, pool=pool)
            assert len(extracted.pages) == extracted.page_count
            result[sample_id] = (extracted.page_count, parse_layout(extracted.pages))
        yield result


def _message_lines(layout: SwiftLayout) -> list[str]:
    return [line for message in layout.messages for line in message.lines]


def test_ae2_field_50_of_sample_01_is_joined_without_bank_header(layouts) -> None:
    _, layout = layouts["01"]
    lines = list(layout.messages[0].lines)
    start = lines.index("50: Applicant")
    end = next(i for i in range(start + 1, len(lines)) if re.match(r"^\d{2}[A-Z]?: ", lines[i]))
    value = lines[start + 1 : end]
    assert value, "field 50 kosong"
    assert value[0].startswith("JIASHAN NEW TIANMA WOOD CO.,LTD")
    for line in value:
        assert not BANK_HEADER_RE.match(line)
        assert not BRANCH_HEADER_RE.match(line)
        assert "ADV001" not in line


@pytest.mark.parametrize("sample_id", sorted(SAMPLES) or ["--"])
def test_each_page_loses_exactly_one_footer_and_headers(layouts, sample_id: str) -> None:
    page_count, layout = layouts[sample_id]
    assert layout.footers_removed == (1,) * page_count
    assert layout.headers_removed == (2,) * page_count
    for line in _message_lines(layout):
        # "PT. BANK RAKYAT" boleh muncul sebagai isi LC (mis. "+PT. BANK RAKYAT ... TBK" di 47A
        # sampel 08), tetapi tidak boleh ada sisa baris header halaman.
        assert not line.startswith("PT. BANK RAKYAT"), "header bank tersisa"
        assert not BANK_HEADER_RE.match(line.strip())
        assert not line.startswith("CABANG "), "header cabang tersisa"
        assert "ADV001" not in line
        assert not FOOTER_RE.match(line.strip())
    assert all("Copy of SWIFT message" not in line for line in _message_lines(layout))


@pytest.mark.parametrize("sample_id", ["01", "07"])
def test_46a_heading_keeps_spaces(layouts, sample_id: str) -> None:
    _, layout = layouts[sample_id]
    assert "46A: Documents Required" in _message_lines(layout)


@pytest.mark.parametrize("sample_id", sorted(SAMPLES) or ["--"])
def test_message_split(layouts, sample_id: str) -> None:
    _, layout = layouts[sample_id]
    assert layout.declared_type == "MT700"
    if sample_id in MULTI_MESSAGE:
        assert [(m.type, m.sequence) for m in layout.messages] == [("MT700", "1/2"), ("MT701", "2/2")]
    else:
        assert [(m.type, m.sequence) for m in layout.messages] == [("MT700", None)]
    for message in layout.messages:
        assert re.match(r"^\d{2}[A-Z]?: ", message.lines[0]), "pesan harus diawali tag field"
