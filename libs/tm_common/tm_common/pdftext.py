"""Ekstraksi text layer PDF (pdfplumber) dan deteksi apakah PDF hasil scan."""

from __future__ import annotations

import io

import pdfplumber

from tm_common.schemas import OcrLine, OcrPage

MIN_CHARS_PER_PAGE = 40


def page_count(data: bytes) -> int:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return len(pdf.pages)


def text_layer_pages(data: bytes) -> list[OcrPage]:
    pages: list[OcrPage] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for index, page in enumerate(pdf.pages, start=1):
            lines = []
            for line in page.extract_text_lines(x_tolerance=1.5) or []:
                text = (line.get("text") or "").strip()
                if text:
                    lines.append(OcrLine(text=text, bbox=[line["x0"], line["top"], line["x1"], line["bottom"]], score=1.0))
            pages.append(OcrPage(page=index, width=float(page.width), height=float(page.height),
                                 source="text_layer", lines=lines))
    return pages


def has_text_layer(pages: list[OcrPage]) -> bool:
    if not pages:
        return False
    good = sum(1 for p in pages if len(p.text()) >= MIN_CHARS_PER_PAGE)
    return good >= max(1, len(pages) // 2 + len(pages) % 2)
