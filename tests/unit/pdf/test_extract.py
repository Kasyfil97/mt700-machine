from __future__ import annotations

import pytest

from lc_service.pdf import ExtractedPdf, PdfNoTextLayerError, extract_text_pages, gate_and_extract
from lc_service.pdf.errors import caused_by_memory_error
from tests.unit.pdf import pdf_factory as f


def test_extracts_lines_per_page_with_spaces_intact() -> None:
    data = f.text_pdf([["46A: Documents Required", "+SIGNED COMMERCIAL INVOICE (3 COPIES)"], ["47A: Additional Conditions"]])
    result = gate_and_extract(data, 5)
    assert isinstance(result, ExtractedPdf)
    assert result.page_count == 2
    assert result.pages == (
        "46A: Documents Required\n+SIGNED COMMERCIAL INVOICE (3 COPIES)",
        "47A: Additional Conditions",
    )


def test_page_cap_limits_extracted_pages() -> None:
    data = f.text_pdf([["satu"], ["dua"], ["tiga"]])
    assert extract_text_pages(data, max_pages=2) == ("satu", "dua")


def test_image_only_pdf_is_rejected_without_text_layer() -> None:
    with pytest.raises(PdfNoTextLayerError) as exc:
        gate_and_extract(f.image_only_pdf(page_count=2), 5)
    assert exc.value.code == "pdf_tanpa_text_layer"
    assert exc.value.status == 422


def test_whitespace_only_text_counts_as_no_text_layer() -> None:
    with pytest.raises(PdfNoTextLayerError):
        gate_and_extract(f.text_pdf([["   "], [""]]), 5)


def test_repr_does_not_include_text() -> None:
    result = gate_and_extract(f.text_pdf([["RAHASIA NASABAH"]]), 5)
    assert "RAHASIA" not in repr(result)


def test_memory_error_detected_through_library_wrapping() -> None:
    class WrappedError(Exception):
        pass

    try:
        try:
            raise MemoryError("Unable to allocate output buffer.")
        except MemoryError as inner:
            raise WrappedError(inner)  # meniru pdfplumber.PdfminerException
    except WrappedError as exc:
        assert caused_by_memory_error(exc)
    assert caused_by_memory_error(WrappedError("tanpa memori")) is False
