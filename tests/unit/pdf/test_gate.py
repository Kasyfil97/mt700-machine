from __future__ import annotations

import pytest

from lc_service.pdf import (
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
    check_pdf_header,
    gate_and_extract,
    inspect_pdf,
)
from tests.unit.pdf import pdf_factory as f

BASE = f.text_pdf([["40A: Form of Documentary Credit", "IRREVOCABLE"], ["20: Documentary Credit Number", "SYN-1"]])


def test_valid_pdf_passes_gate_and_reports_page_count() -> None:
    assert inspect_pdf(BASE, max_pages=5) == 2


@pytest.mark.parametrize("data", [b"", b"hello", b"PK\x03\x04zip", b" %PDF-1.4", b"%PDF1.4"])
def test_header_rejects_non_pdf(data: bytes) -> None:
    with pytest.raises(NotAPdfError) as exc:
        check_pdf_header(data)
    assert exc.value.code == "bukan_pdf"
    assert exc.value.status == 422


def test_header_rejects_oversized_file_with_413() -> None:
    with pytest.raises(PdfTooLargeError) as exc:
        check_pdf_header(BASE, max_file_bytes=len(BASE) - 1)
    assert exc.value.status == 413
    assert exc.value.code == "pdf_terlalu_besar"
    check_pdf_header(BASE, max_file_bytes=len(BASE))


@pytest.mark.parametrize(
    ("build", "max_pages", "error", "code"),
    [
        (lambda: b"not a pdf at all", 5, NotAPdfError, "bukan_pdf"),
        (lambda: f.encrypted(BASE), 5, PdfEncryptedError, "pdf_terenkripsi"),
        (lambda: f.with_open_action(BASE), 5, PdfOpenActionError, "pdf_berisi_openaction"),
        (lambda: BASE, 1, PdfTooManyPagesError, "pdf_terlalu_banyak_halaman"),
        (lambda: f.with_catalog_aa(BASE), 5, PdfAdditionalActionsError, "pdf_berisi_aksi_tambahan"),
        (lambda: f.with_page_aa(BASE), 5, PdfAdditionalActionsError, "pdf_berisi_aksi_tambahan"),
        (lambda: f.with_names_javascript(BASE), 5, PdfJavaScriptError, "pdf_berisi_javascript"),
        (lambda: f.with_annotation_javascript(BASE), 5, PdfJavaScriptError, "pdf_berisi_javascript"),
        (lambda: f.with_embedded_file(BASE), 5, PdfEmbeddedFilesError, "pdf_berisi_berkas_sisipan"),
        (lambda: f.with_xfa(BASE), 5, PdfXfaError, "pdf_berisi_xfa"),
        (lambda: b"%PDF-1.4\nthis is not a real pdf body", 5, PdfMalformedError, "pdf_rusak"),
    ],
    ids=[
        "not_pdf",
        "encrypted",
        "open_action",
        "too_many_pages",
        "catalog_aa",
        "page_aa",
        "names_javascript",
        "annotation_javascript",
        "embedded_file",
        "xfa",
        "malformed",
    ],
)
def test_gate_rejections(build, max_pages: int, error: type[PdfError], code: str) -> None:
    with pytest.raises(error) as exc:
        gate_and_extract(build(), max_pages)
    assert exc.value.code == code
    assert exc.value.status == 422


def test_core_rejection_codes_are_distinct() -> None:
    """Bukan PDF, terenkripsi, OpenAction, dan melebihi batas halaman punya kode berbeda."""
    codes = {NotAPdfError.code, PdfEncryptedError.code, PdfOpenActionError.code, PdfTooManyPagesError.code}
    assert len(codes) == 4


def test_page_limit_is_inclusive() -> None:
    assert inspect_pdf(BASE, max_pages=2) == 2


def test_malformed_error_does_not_echo_library_message() -> None:
    with pytest.raises(PdfMalformedError) as exc:
        inspect_pdf(b"%PDF-1.4\nSECRET-LC-CONTENT", max_pages=5)
    assert "SECRET" not in str(exc.value)
    assert exc.value.__cause__ is None
