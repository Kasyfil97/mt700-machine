"""Klien PaddleOCR (PP-OCRv6) via HTTP: ``POST {PADDLE_OCR_URL}`` multipart ``file``.

Respons layanan: ``{"pages": [{"page_index", "width", "height", "texts": [{"text", "score",
"poly": [[x, y] x4]}]}]}``. Token teks dikelompokkan menjadi baris berdasarkan posisi vertikal
supaya urutan baca (kiri→kanan, atas→bawah) terjaga untuk LLM.
"""

from __future__ import annotations

import statistics
from typing import Any

import requests

from tm_common.config import get_settings
from tm_common.schemas import OcrLine, OcrPage, OcrSpan


class PaddleOcrError(RuntimeError):
    pass


def _bbox(poly: list[list[float]]) -> list[float]:
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return [min(xs), min(ys), max(xs), max(ys)]


def group_lines(tokens: list[dict[str, Any]]) -> list[OcrLine]:
    """Kelompokkan token OCR menjadi baris (token bertumpuk vertikal = satu baris)."""
    items = []
    for tok in tokens:
        text = (tok.get("text") or "").strip()
        poly = tok.get("poly")
        if not text or not poly:
            continue
        x0, y0, x1, y1 = _bbox(poly)
        items.append({"text": text, "bbox": [x0, y0, x1, y1], "score": tok.get("score"),
                      "yc": (y0 + y1) / 2, "h": max(y1 - y0, 1.0)})
    if not items:
        return []
    median_h = statistics.median(i["h"] for i in items)
    items.sort(key=lambda i: (i["yc"], i["bbox"][0]))
    rows: list[list[dict[str, Any]]] = []
    for item in items:
        if rows and abs(item["yc"] - rows[-1][-1]["yc"]) <= median_h * 0.5:
            rows[-1].append(item)
        else:
            rows.append([item])
    lines: list[OcrLine] = []
    for row in rows:
        row.sort(key=lambda i: i["bbox"][0])
        # Token yang berjauhan di baris yang sama biasanya kolom/kotak berbeda (mis. consignee vs logo
        # carrier). Tandai dengan " | " supaya LLM tidak menggabungkannya menjadi satu nilai.
        parts = [row[0]["text"]]
        for prev, cur in zip(row, row[1:]):
            gap = cur["bbox"][0] - prev["bbox"][2]
            parts.append(("  |  " if gap > median_h * 4 else "   ") + cur["text"])
        text = "".join(parts)
        bbox = [min(i["bbox"][0] for i in row), min(i["bbox"][1] for i in row),
                max(i["bbox"][2] for i in row), max(i["bbox"][3] for i in row)]
        scores = [i["score"] for i in row if isinstance(i["score"], (int, float))]
        spans = [OcrSpan(text=i["text"], bbox=[round(v, 1) for v in i["bbox"]]) for i in row] if len(row) > 1 else None
        lines.append(OcrLine(text=text, bbox=bbox, score=min(scores) if scores else None, spans=spans))
    return lines


def ocr_pdf(data: bytes, filename: str = "document.pdf") -> list[OcrPage]:
    settings = get_settings()
    try:
        resp = requests.post(
            settings.paddle_ocr_url,
            files={"file": (filename, data, "application/pdf")},
            timeout=settings.paddle_timeout_seconds,
        )
    except requests.RequestException as exc:
        raise PaddleOcrError(f"PaddleOCR tidak bisa dihubungi: {type(exc).__name__}") from exc
    if resp.status_code != 200:
        raise PaddleOcrError(f"PaddleOCR HTTP {resp.status_code}")
    body = resp.json()
    pages: list[OcrPage] = []
    for raw in body.get("pages", []):
        pages.append(OcrPage(
            page=int(raw.get("page_index", len(pages))) + 1,
            width=raw.get("width"),
            height=raw.get("height"),
            source="paddle",
            lines=group_lines(raw.get("texts", [])),
        ))
    return pages
