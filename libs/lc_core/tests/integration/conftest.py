"""Fixture bersama untuk integrasi pada sampel asli di ``documents/`` (dilewati jika tidak ada).

Teks sampel hanya ada di memori; tidak ada teks sampel yang ditulis ke file.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from lc_core.config import Settings
from lc_core.pdf import PdfWorkerPool, extract_pdf_sync, parse_layout
from lc_core.swift import ParsedMessage, parse_messages
from tests.tag_catalog import CATALOG

SAMPLES_DIR = Path(__file__).resolve().parents[4] / "documents" / "Sampel Dokumen Eksplorasi"


def sample_pdfs() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in sorted(SAMPLES_DIR.glob("*/Copy SWIFT Incoming-*.pdf")):
        found[path.parent.name[:2]] = path
    return found


SAMPLE_PDFS = sample_pdfs()
SAMPLES_AVAILABLE = len(SAMPLE_PDFS) == 10
requires_samples = pytest.mark.skipif(not SAMPLES_AVAILABLE, reason="sampel asli di documents/ tidak tersedia")


@pytest.fixture(scope="session")
def sample_messages() -> Iterator[dict[str, tuple[ParsedMessage, ...]]]:
    """Pesan terparse per nomor sampel ("01".."10")."""
    if not SAMPLES_AVAILABLE:
        pytest.skip("sampel asli di documents/ tidak tersedia")
    settings = Settings(environment="local", max_pages_per_file=50, parse_timeout_seconds=60)
    with PdfWorkerPool.from_settings(settings, max_workers=2) as pool:
        result = {}
        for sample_id, path in SAMPLE_PDFS.items():
            extracted = extract_pdf_sync(path.read_bytes(), settings, pool=pool)
            result[sample_id] = parse_messages(parse_layout(extracted.pages).messages, CATALOG)
    yield result
