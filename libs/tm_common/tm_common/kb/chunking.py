"""Potong teks UCP 600 / ISBP menjadi chunk per pasal/paragraf."""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass

import pdfplumber

MAX_CHUNK_CHARS = 1800

_UCP_HEADER = re.compile(r"^UCP\s*600\s*-\s*Article\s+(\d{1,2})\s*$", re.IGNORECASE)
_ISBP_PARA = re.compile(r"^([A-Q]{1,2})(\d{1,3})\s+(?=\S)")


@dataclass(frozen=True)
class Chunk:
    article_ref: str
    heading: str | None
    ordinal: int
    text: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(f"{self.article_ref}\x00{self.text}".encode()).hexdigest()


def pdf_lines(data: bytes) -> list[str]:
    lines: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            lines.extend(line.rstrip() for line in text.splitlines())
    return lines


def _split_long(ref: str, heading: str | None, body: str, start_ordinal: int) -> list[Chunk]:
    body = body.strip()
    if len(body) <= MAX_CHUNK_CHARS:
        return [Chunk(ref, heading, start_ordinal, body)]
    chunks: list[Chunk] = []
    current: list[str] = []
    size = 0
    for para in re.split(r"\n(?=[a-z]\.\s|[ivx]+\.\s)", body):
        if size + len(para) > MAX_CHUNK_CHARS and current:
            chunks.append(Chunk(ref, heading, start_ordinal + len(chunks), "\n".join(current)))
            current, size = [], 0
        current.append(para)
        size += len(para)
    if current:
        chunks.append(Chunk(ref, heading, start_ordinal + len(chunks), "\n".join(current)))
    return chunks


def chunk_ucp600(lines: list[str]) -> list[Chunk]:
    chunks: list[Chunk] = []
    ref: str | None = None
    heading: str | None = None
    body: list[str] = []
    expect_heading = False

    def flush() -> None:
        if ref and body:
            chunks.extend(_split_long(ref, heading, "\n".join(body), len(chunks)))

    for line in lines:
        m = _UCP_HEADER.match(line.strip())
        if m:
            flush()
            ref, heading, body, expect_heading = f"UCP600-{int(m.group(1))}", None, [], True
            continue
        if ref is None or not line.strip():
            continue
        if expect_heading:
            heading, expect_heading = line.strip(), False
            body.append(f"Article {ref.split('-')[1]} {heading}")
            continue
        body.append(line)
    flush()
    return chunks


def chunk_isbp(lines: list[str], publication: str = "745") -> list[Chunk]:
    chunks: list[Chunk] = []
    ref: str | None = None
    body: list[str] = []
    section_heading: str | None = None
    started = False

    def flush() -> None:
        if ref and body:
            chunks.extend(_split_long(ref, section_heading, "\n".join(body), len(chunks)))

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        m = _ISBP_PARA.match(line)
        if m and (started or (m.group(1) == "A" and m.group(2) == "1")):
            started = True
            flush()
            ref, body = f"ISBP{publication}-{m.group(1)}{int(m.group(2))}", [line]
            continue
        if not started:
            continue
        if line.isupper() and len(line) < 60 and not re.search(r"\d", line):
            section_heading = line.title()  # judul berjalan (header halaman/section)
            continue
        body.append(line)
    flush()
    return chunks


def chunk_source(source_code: str, data: bytes) -> list[Chunk]:
    lines = pdf_lines(data)
    code = source_code.upper()
    if code.startswith("UCP"):
        return chunk_ucp600(lines)
    if code.startswith("ISBP"):
        return chunk_isbp(lines, publication=code.removeprefix("ISBP") or "745")
    raise ValueError(f"source_code tidak dikenal: {source_code}")
