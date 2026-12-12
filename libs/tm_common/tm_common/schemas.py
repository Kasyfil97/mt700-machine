"""Skema data bersama antar service (disimpan di MongoDB / dikirim ke UI)."""

from __future__ import annotations

import enum
from typing import Any, Literal

from pydantic import BaseModel, Field

DocType = Literal["LC", "INVOICE", "BILL_OF_LADING", "CERTIFICATE_OF_ORIGIN", "OTHER"]
SUPPORTED_DOC_TYPES: tuple[str, ...] = ("INVOICE", "BILL_OF_LADING", "CERTIFICATE_OF_ORIGIN")

STEPS: tuple[str, ...] = ("extract_lc", "extract_docs", "rule_plan", "vertical", "horizontal", "summarize")


class FindingStatus(enum.StrEnum):
    COMPLIANT = "COMPLIANT"
    DISCREPANT = "DISCREPANT"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    NOT_CHECKED = "NOT_CHECKED"


class OcrSpan(BaseModel):
    """Satu token OCR di dalam baris (untuk sorotan bukti yang presisi di UI)."""

    text: str
    bbox: list[float]


class OcrLine(BaseModel):
    text: str
    bbox: list[float] | None = None  # [x0, y0, x1, y1] dalam piksel halaman
    score: float | None = None
    spans: list[OcrSpan] | None = None  # token penyusun baris (PaddleOCR); None untuk text layer


class OcrPage(BaseModel):
    page: int  # 1-based
    width: float | None = None
    height: float | None = None
    source: Literal["text_layer", "paddle", "ocria"] = "paddle"
    lines: list[OcrLine] = Field(default_factory=list)
    markdown: str | None = None  # hasil OCRIA-1 (jika ada)

    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    def layout_text(self, numbered: bool = False) -> str:
        """Teks per baris dengan posisi horizontal (x = % lebar halaman) per kolom.

        Contoh: ``[x05] TO ORDER  |  [x61] SKR`` lalu ``[x62] SINOKOR MERCHANT MARINE`` menunjukkan
        baris kedua milik kolom kanan (logo carrier), bukan lanjutan kotak consignee di kiri.
        """
        out = []
        for i, line in enumerate(self.lines):
            text = line.text
            if self.width and line.bbox:
                pieces = text.split("  |  ")
                spans = line.spans or []
                starts, idx = [], 0  # posisi x tiap kolom = span pertama setelah penanda " | "
                for piece in pieces:
                    starts.append(spans[idx].bbox[0] if idx < len(spans) else line.bbox[0])
                    idx += len(piece.split("   "))
                text = "  |  ".join(f"[x{int(100 * x / self.width):02d}] {p}" for x, p in zip(starts, pieces))
            out.append(f"{i + 1:03d}| {text}" if numbered else text)
        return "\n".join(out)


class FieldValue(BaseModel):
    value: Any = None
    page: int | None = None
    quote: str | None = None
    grounded: bool = False  # kutipan ditemukan di teks OCR


class Evidence(BaseModel):
    file_id: str | None = None
    document_type: str | None = None
    page: int | None = None
    quote: str | None = None


class Finding(BaseModel):
    job_id: str
    category: Literal["completeness", "vertical", "horizontal"]
    document_type: str | None = None
    document_key: str | None = None
    rule_code: str
    item: str
    status: FindingStatus
    severity: Literal["high", "medium", "low"] = "medium"
    message: str
    lc_value: Any = None
    document_value: Any = None
    evidence: list[Evidence] = Field(default_factory=list)
    citation: str | None = None
    evaluator: Literal["deterministic", "llm", "none"] = "none"
    confidence: float | None = None
