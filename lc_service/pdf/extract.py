"""Ekstraksi teks per halaman dengan pdfplumber.

``x_tolerance=1.5`` dipilih dari uji pada kesepuluh sampel: tolerance default (3)
menempelkan kata, sedangkan pypdf menghilangkan spasi di separuh sampel.

:func:`gate_and_extract` adalah fungsi yang dijalankan di dalam worker: gerbang pypdf lalu
ekstraksi, dengan bytes masuk dan data biasa (:class:`ExtractedPdf`) keluar. Teks tidak
pernah ditulis ke disk atau log.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

from lc_service.pdf.errors import PdfError, PdfMalformedError, PdfNoTextLayerError, caused_by_memory_error
from lc_service.pdf.gate import inspect_pdf

X_TOLERANCE = 1.5


@dataclass(frozen=True)
class ExtractedPdf:
    """Hasil ekstraksi: teks mentah per halaman (sebelum pembersihan layout)."""

    page_count: int
    pages: tuple[str, ...] = field(repr=False)  # isi LC: jangan sampai tercetak di repr/log


def extract_text_pages(data: bytes, *, max_pages: int) -> tuple[str, ...]:
    """Ekstrak teks maksimal ``max_pages`` halaman pertama.

    Melempar :class:`PdfNoTextLayerError` jika tidak ada teks sama sekali (origin R6).
    """
    try:
        pages = _extract(data, max_pages=max_pages)
    except (PdfError, MemoryError):
        raise
    except Exception as exc:  # noqa: BLE001 - pesan library bisa memuat isi PDF; jangan diteruskan
        if caused_by_memory_error(exc):
            raise MemoryError() from None  # dibungkus library; laporkan sebagai batas memori
        raise PdfMalformedError() from None
    if not any(text.strip() for text in pages):
        raise PdfNoTextLayerError()
    return pages


def _extract(data: bytes, *, max_pages: int) -> tuple[str, ...]:
    import pdfplumber

    texts: list[str] = []
    with pdfplumber.open(io.BytesIO(data), pages=list(range(1, max_pages + 1))) as pdf:
        for page in pdf.pages[:max_pages]:
            try:
                texts.append(page.extract_text(x_tolerance=X_TOLERANCE) or "")
            finally:
                page.close()
    return tuple(texts)


def gate_and_extract(data: bytes, max_pages: int) -> ExtractedPdf:
    """Gerbang pypdf lalu ekstraksi pdfplumber. Dijalankan di dalam worker."""
    page_count = inspect_pdf(data, max_pages=max_pages)
    pages = extract_text_pages(data, max_pages=max_pages)
    return ExtractedPdf(page_count=page_count, pages=pages)
