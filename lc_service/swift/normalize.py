"""Normalisasi nilai field SWIFT (origin R3).

Setiap fungsi ``parse_*`` menerima teks mentah dan melempar :class:`NormalizationError` jika
bentuknya tidak dikenali. :func:`normalize_field` membungkus semuanya: nilai mentah selalu
disimpan, dan kegagalan normalisasi menjadi flag (bukan exception), karena masalah semantik
ditangani dengan flag ``perlu_review`` di hilir, bukan penolakan request.

Pesan exception tidak pernah memuat nilai input.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from lc_service.swift.fields import SwiftField

FLAG_NORMALISASI_GAGAL = "normalisasi_gagal"

DATE_TAGS = frozenset({"31C", "44C", "30", "31E"})
AMOUNT_TAGS = frozenset({"32B", "33B"})

ValueKind = Literal[
    "tanggal",
    "jumlah",
    "kedaluwarsa",
    "toleransi",
    "periode_presentasi",
    "urutan",
    "bilangan",
    "teks",
]


class NormalizationError(ValueError):
    """Nilai field tidak berbentuk sesuai format SWIFT. Pesannya tidak memuat nilai input."""


@dataclass(frozen=True)
class Amount:
    currency: str
    value: Decimal


@dataclass(frozen=True)
class Expiry:
    date: dt.date
    place: str


@dataclass(frozen=True)
class Tolerance:
    plus: int
    minus: int


@dataclass(frozen=True)
class PresentationPeriod:
    days: int
    narrative: str | None


@dataclass(frozen=True)
class SequenceOfTotal:
    number: int
    total: int


NormalizedValue = dt.date | Amount | Expiry | Tolerance | PresentationPeriod | SequenceOfTotal | int | str


@dataclass(frozen=True)
class NormalizedField:
    """Field dengan nilai mentah dan nilai ternormalisasi (``None`` jika gagal)."""

    tag: str
    name: str
    kind: ValueKind
    raw: str = field(repr=False)
    value: NormalizedValue | None = field(repr=False)
    flags: tuple[str, ...] = ()


# --- tanggal -------------------------------------------------------------------------

_YYMMDD_RE = re.compile(r"^(\d{2})(\d{2})(\d{2})$")


def parse_swift_date(text: str) -> dt.date:
    """``yymmdd`` → tanggal. Tahun 00–79 menjadi 20xx, 80–99 menjadi 19xx."""
    match = _YYMMDD_RE.match(text.strip())
    if match is None:
        raise NormalizationError("tanggal bukan yymmdd")
    yy, mm, dd = (int(g) for g in match.groups())
    year = 2000 + yy if yy < 80 else 1900 + yy
    try:
        return dt.date(year, mm, dd)
    except ValueError:
        raise NormalizationError("tanggal tidak valid") from None


# --- jumlah --------------------------------------------------------------------------

_AMOUNT_RE = re.compile(r"^([A-Z]{3})(\d+)(?:[,.](\d*))?$")


def parse_amount(text: str, *, decimal_separator: str = ",") -> Amount:
    """``USD26117,`` → USD 26117.00; ``USD70767,62`` → USD 70767.62.

    Format SWIFT 15d memakai koma sebagai pemisah desimal dan tidak punya pemisah ribuan.
    Hasil minimal dua angka desimal.
    """
    compact = re.sub(r"\s+", "", text)
    match = _AMOUNT_RE.match(compact)
    if match is None:
        raise NormalizationError("jumlah tidak berformat <mata uang><angka>")
    separator = compact[3 + len(match.group(2))] if match.group(3) is not None else None
    if separator is not None and separator != decimal_separator:
        raise NormalizationError("pemisah desimal tidak sesuai")
    whole, frac = match.group(2), match.group(3) or ""
    value = Decimal(f"{whole}.{frac or '0'}")
    if len(frac) < 2:
        value = value.quantize(Decimal("0.01"))
    return Amount(currency=match.group(1), value=value)


# --- 31D -----------------------------------------------------------------------------

_EXPIRY_RE = re.compile(r"^(\d{6})\s*(.*)$", re.DOTALL)


def parse_expiry(text: str) -> Expiry:
    """``261105INDONESIA`` → (2026-11-05, "INDONESIA"). Tempat yang terpotong baris digabung."""
    match = _EXPIRY_RE.match(text.strip())
    if match is None:
        raise NormalizationError("31D tidak diawali tanggal yymmdd")
    place = " ".join(part.strip() for part in match.group(2).splitlines() if part.strip())
    return Expiry(date=parse_swift_date(match.group(1)), place=place)


# --- 39A -----------------------------------------------------------------------------

_TOLERANCE_SLASH_RE = re.compile(r"^(\d{1,2})\s*/\s*(\d{1,2})$")
_TOLERANCE_LABEL_RE = re.compile(r"Tolerance\s*([12])\s*:\s*(\d{1,2})", re.IGNORECASE)


def parse_tolerance(text: str) -> Tolerance:
    """``10/10`` → +10/-10. Bentuk berlabel ``Tolerance 1: 5`` / ``Tolerance 2: 5`` juga diterima."""
    compact = " ".join(text.split())
    match = _TOLERANCE_SLASH_RE.match(compact)
    if match is not None:
        return Tolerance(plus=int(match.group(1)), minus=int(match.group(2)))
    labelled = dict(_TOLERANCE_LABEL_RE.findall(compact))
    if set(labelled) == {"1", "2"}:
        return Tolerance(plus=int(labelled["1"]), minus=int(labelled["2"]))
    raise NormalizationError("39A tidak berformat plus/minus")


# --- 48 ------------------------------------------------------------------------------

_PERIOD_RE = re.compile(r"^(\d{1,3})(?:\s*/\s*(.*))?$", re.DOTALL)


def parse_presentation_period(text: str) -> PresentationPeriod:
    """``21/TRANSPORT DOCUMENTS ISSUANCE DATE`` → 21 hari + narasi; ``15`` → 15 hari tanpa narasi."""
    match = _PERIOD_RE.match(text.strip())
    if match is None:
        raise NormalizationError("48 tidak diawali jumlah hari")
    narrative = match.group(2)
    if narrative is not None:
        narrative = " ".join(part.strip() for part in narrative.splitlines() if part.strip()) or None
    return PresentationPeriod(days=int(match.group(1)), narrative=narrative)


# --- 27 dan 26E ----------------------------------------------------------------------

_SEQUENCE_RE = re.compile(r"^(\d{1,2})\s*/\s*(\d{1,2})$")


def parse_sequence(text: str) -> SequenceOfTotal:
    """``1/2`` → (1, 2)."""
    match = _SEQUENCE_RE.match(text.strip())
    if match is None:
        raise NormalizationError("27 tidak berformat n/m")
    number, total = int(match.group(1)), int(match.group(2))
    if not 1 <= number <= total:
        raise NormalizationError("27 di luar rentang")
    return SequenceOfTotal(number=number, total=total)


def parse_number(text: str) -> int:
    stripped = text.strip()
    if not stripped.isdigit():
        raise NormalizationError("bukan bilangan")
    return int(stripped)


# --- dispatcher ----------------------------------------------------------------------


def normalize_field(swift_field: SwiftField, *, decimal_separator: str = ",") -> NormalizedField:
    """Normalisasi satu field sesuai tag-nya. Tag tanpa normalisasi khusus menjadi ``teks``."""
    tag, raw = swift_field.tag, swift_field.raw
    kind: ValueKind
    try:
        if tag in DATE_TAGS:
            kind = "tanggal"
            value: NormalizedValue = parse_swift_date(raw)
        elif tag in AMOUNT_TAGS:
            kind = "jumlah"
            value = parse_amount(raw, decimal_separator=decimal_separator)
        elif tag == "31D":
            kind = "kedaluwarsa"
            value = parse_expiry(raw)
        elif tag == "39A":
            kind = "toleransi"
            value = parse_tolerance(raw)
        elif tag == "48":
            kind = "periode_presentasi"
            value = parse_presentation_period(raw)
        elif tag == "27":
            kind = "urutan"
            value = parse_sequence(raw)
        elif tag == "26E":
            kind = "bilangan"
            value = parse_number(raw)
        else:
            kind = "teks"
            value = raw
    except NormalizationError:
        return NormalizedField(
            tag=tag,
            name=swift_field.name,
            kind=kind,
            raw=raw,
            value=None,
            flags=(*swift_field.flags, FLAG_NORMALISASI_GAGAL),
        )
    return NormalizedField(tag=tag, name=swift_field.name, kind=kind, raw=raw, value=value, flags=swift_field.flags)
