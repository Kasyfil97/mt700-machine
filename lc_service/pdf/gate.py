"""Gerbang keamanan PDF (origin R7).

Dua lapis:

- :func:`check_pdf_header` berjalan di proses API: ukuran file dan magic byte ``%PDF-``.
  Murah dan tidak mem-parse apa pun.
- :func:`inspect_pdf` berjalan di worker terisolasi (lihat ``worker.py``): pypdf membaca
  struktur dan menolak PDF terenkripsi, PDF yang jumlah halamannya melewati batas, dan PDF
  yang memuat ``/OpenAction``, ``/AA``, JavaScript, berkas sisipan, atau formulir XFA.

pypdf hanya dipakai sebagai gerbang; teks diekstrak dengan pdfplumber (``extract.py``).
"""

from __future__ import annotations

import io
from typing import Any

from lc_service.pdf.errors import (
    NotAPdfError,
    PdfAdditionalActionsError,
    PdfEmbeddedFilesError,
    PdfEncryptedError,
    PdfError,
    PdfJavaScriptError,
    PdfMalformedError,
    PdfOpenActionError,
    PdfTooLargeError,
    PdfTooManyPagesError,
    PdfXfaError,
    caused_by_memory_error,
)

PDF_MAGIC = b"%PDF-"


def check_pdf_header(data: bytes, *, max_file_bytes: int | None = None) -> None:
    """Pemeriksaan di proses API: ukuran (jika ``max_file_bytes`` diberikan) dan magic byte."""
    if max_file_bytes is not None and len(data) > max_file_bytes:
        raise PdfTooLargeError(extra={"max_file_bytes": max_file_bytes})
    if not data.startswith(PDF_MAGIC):
        raise NotAPdfError()


def inspect_pdf(data: bytes, *, max_pages: int) -> int:
    """Periksa struktur PDF dengan pypdf dan kembalikan jumlah halamannya.

    Dipanggil di dalam worker. Semua kegagalan baca pypdf dipetakan ke
    :class:`PdfMalformedError` tanpa pesan aslinya. ``MemoryError`` diteruskan apa adanya
    supaya worker bisa melaporkan pelanggaran batas memori.
    """
    check_pdf_header(data)
    try:
        return _inspect(data, max_pages=max_pages)
    except (PdfError, MemoryError):
        raise
    except Exception as exc:  # noqa: BLE001 - pesan library bisa memuat isi PDF; jangan diteruskan
        if caused_by_memory_error(exc):
            raise MemoryError() from None  # dibungkus library; laporkan sebagai batas memori
        raise PdfMalformedError() from None


def _inspect(data: bytes, *, max_pages: int) -> int:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data), strict=False)
    if reader.is_encrypted:
        raise PdfEncryptedError()

    root = _resolve(reader.trailer.get("/Root"))
    if not isinstance(root, dict):
        raise PdfMalformedError()

    page_count = len(reader.pages)
    if page_count > max_pages:
        raise PdfTooManyPagesError(extra={"max_pages": max_pages})

    if "/OpenAction" in root:
        raise PdfOpenActionError()
    if "/AA" in root:
        raise PdfAdditionalActionsError()

    names = _resolve(root.get("/Names"))
    if isinstance(names, dict):
        if "/JavaScript" in names:
            raise PdfJavaScriptError()
        if "/EmbeddedFiles" in names:
            raise PdfEmbeddedFilesError()

    acro_form = _resolve(root.get("/AcroForm"))
    if isinstance(acro_form, dict) and "/XFA" in acro_form:
        raise PdfXfaError()

    for index in range(page_count):
        _inspect_page(reader.pages[index])
    return page_count


def _inspect_page(page: Any) -> None:
    if "/AA" in page:
        raise PdfAdditionalActionsError()
    annots = _resolve(page.get("/Annots"))
    if not isinstance(annots, list):
        return
    for ref in annots:
        annot = _resolve(ref)
        if not isinstance(annot, dict):
            continue
        if "/AA" in annot:
            raise PdfAdditionalActionsError()
        if annot.get("/Subtype") == "/FileAttachment":
            raise PdfEmbeddedFilesError()
        action = _resolve(annot.get("/A"))
        if isinstance(action, dict) and action.get("/S") == "/JavaScript":
            raise PdfJavaScriptError()


def _resolve(obj: Any) -> Any:
    """Ikuti referensi tidak langsung pypdf; ``None`` tetap ``None``."""
    if obj is None:
        return None
    get_object = getattr(obj, "get_object", None)
    return get_object() if callable(get_object) else obj
