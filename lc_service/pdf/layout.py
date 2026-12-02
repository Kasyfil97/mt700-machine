"""Pembersihan layout PDF Copy SWIFT Incoming BRI dan pemecahan per pesan SWIFT.

Urutan:

1. Per halaman: buang footer ``ELC…ADV… n/m`` dan dua baris header di awal halaman
   (nama bank dan cabang), supaya nilai field yang terpotong pergantian halaman tersambung
   kembali (origin R2, AE2).
2. Buang blok surat pengantar sampai dan termasuk baris "Copy of SWIFT message".
3. Jika ada baris pemisah ``----SWIFT_MT7xx----n/m----``, teks dipecah per segmen dan jenis
   setiap segmen diambil dari pemisahnya (origin R1). Jika tidak ada, seluruh teks adalah
   satu pesan dengan jenis dari baris "Message type:".

Baris metadata pesan (Received, Message type, From Institution, Reference, …) dipisahkan
ke :attr:`SwiftLayout.preamble`, sehingga baris pesan diawali tag field.

Modul ini murni (tanpa I/O) dan tidak menulis teks ke disk maupun log.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from lc_service.pdf.errors import SwiftMessageNotFoundError

FOOTER_RE = re.compile(r"^ELC\d+ADV\d+ \d+/\d+$")
BANK_HEADER_RE = re.compile(r"^PT\.?\s*BANK\s+RAKYAT\s+INDONESIA\s*\(PERSERO\)\s*,?\s*TBK\.?$")
BRANCH_HEADER_RE = re.compile(r"^CABANG\b")
COVER_END_RE = re.compile(r"^Copy of SWIFT message$", re.IGNORECASE)
SEPARATOR_RE = re.compile(r"^-+SWIFT_(MT7\d\d)-+(\d+/\d+)-+$")
MESSAGE_TYPE_RE = re.compile(r"^Message type:\s*(MT\d{3})\b", re.IGNORECASE)
FIELD_TAG_RE = re.compile(r"^\d{2}[A-Z]?:\s")


@dataclass(frozen=True)
class CleanPage:
    """Satu halaman setelah header dan footer dibuang."""

    lines: tuple[str, ...] = field(repr=False)
    footers_removed: int
    headers_removed: int


@dataclass(frozen=True)
class SwiftMessage:
    """Satu pesan SWIFT. ``sequence`` berisi "n/m" dari baris pemisah, atau ``None``."""

    type: str
    sequence: str | None
    lines: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True)
class SwiftLayout:
    """Hasil pembersihan layout seluruh PDF."""

    messages: tuple[SwiftMessage, ...]
    #: Jenis pesan dari baris "Message type:" (jika ada).
    declared_type: str | None
    #: Metadata di antara "Copy of SWIFT message" dan awal pesan pertama.
    preamble: tuple[str, ...] = field(repr=False)
    #: Jumlah footer yang dibuang per halaman (untuk verifikasi).
    footers_removed: tuple[int, ...]
    headers_removed: tuple[int, ...]


def clean_page(text: str) -> CleanPage:
    """Buang footer (di mana pun di halaman) dan dua baris header bank di awal halaman."""
    lines = [line.rstrip() for line in text.splitlines()]

    footers = sum(1 for line in lines if FOOTER_RE.match(line.strip()))
    lines = [line for line in lines if not FOOTER_RE.match(line.strip())]

    headers = 0
    first = _first_non_empty(lines, 0)
    if first is not None and BANK_HEADER_RE.match(lines[first].strip()):
        headers = 1
        drop_until = first + 1
        second = _first_non_empty(lines, first + 1)
        if second is not None and BRANCH_HEADER_RE.match(lines[second].strip()):
            headers = 2
            drop_until = second + 1
        lines = lines[drop_until:]

    return CleanPage(lines=tuple(lines), footers_removed=footers, headers_removed=headers)


def parse_layout(pages: Sequence[str]) -> SwiftLayout:
    """Bersihkan seluruh halaman lalu pecah menjadi pesan SWIFT.

    Melempar :class:`SwiftMessageNotFoundError` jika jenis pesan tidak bisa ditentukan
    atau tidak ada baris field sama sekali.
    """
    cleaned = [clean_page(text) for text in pages]
    lines = [line for page in cleaned for line in page.lines]
    lines = _drop_cover_letter(lines)

    declared_type = _declared_type(lines)
    separators = [i for i, line in enumerate(lines) if SEPARATOR_RE.match(line.strip())]

    if separators:
        preamble = lines[: separators[0]]
        messages = []
        bounds = [*separators, len(lines)]
        for start, end in zip(bounds, bounds[1:]):
            match = SEPARATOR_RE.match(lines[start].strip())
            assert match is not None
            messages.append(
                SwiftMessage(type=match.group(1), sequence=match.group(2), lines=tuple(lines[start + 1 : end]))
            )
    else:
        first_field = next((i for i, line in enumerate(lines) if FIELD_TAG_RE.match(line)), None)
        if first_field is None or declared_type is None:
            raise SwiftMessageNotFoundError()
        preamble = lines[:first_field]
        messages = [SwiftMessage(type=declared_type, sequence=None, lines=tuple(lines[first_field:]))]

    return SwiftLayout(
        messages=tuple(messages),
        declared_type=declared_type,
        preamble=tuple(preamble),
        footers_removed=tuple(p.footers_removed for p in cleaned),
        headers_removed=tuple(p.headers_removed for p in cleaned),
    )


def split_messages(pages: Sequence[str]) -> tuple[SwiftMessage, ...]:
    """Ringkasan :func:`parse_layout` yang hanya mengembalikan daftar pesan."""
    return parse_layout(pages).messages


def _first_non_empty(lines: Sequence[str], start: int) -> int | None:
    return next((i for i in range(start, len(lines)) if lines[i].strip()), None)


def _drop_cover_letter(lines: list[str]) -> list[str]:
    for i, line in enumerate(lines):
        if COVER_END_RE.match(line.strip()):
            return lines[i + 1 :]
    return lines


def _declared_type(lines: Sequence[str]) -> str | None:
    """Jenis dari baris "Message type:" pertama yang muncul sebelum field pertama."""
    for line in lines:
        if FIELD_TAG_RE.match(line):
            return None
        match = MESSAGE_TYPE_RE.match(line.strip())
        if match:
            return match.group(1).upper()
    return None
