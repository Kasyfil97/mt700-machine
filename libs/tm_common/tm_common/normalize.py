"""Normalisasi nilai dokumen untuk perbandingan deterministik (angka, tanggal, nama, pelabuhan)."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from rapidfuzz import fuzz

_NUM = re.compile(r"[-+]?\d[\d.,\s]*\d|\d")
_MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}
_MONTHS.update({"MEI": 5, "AGU": 8, "AGT": 8, "OKT": 10, "DES": 12, "PEB": 2})


def parse_number(text: Any) -> Decimal | None:
    """Angka dari teks dengan format 1,234.56 / 1.234,56 / 26117, / 13,0."""
    if text is None:
        return None
    if isinstance(text, (int, float, Decimal)) and not isinstance(text, bool):
        return Decimal(str(text))
    m = _NUM.search(str(text).replace(" ", " "))
    if not m:
        return None
    s = re.sub(r"\s", "", m.group(0))
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")  # 1.234,56
        else:
            s = s.replace(",", "")  # 1,234.56
    elif "," in s:
        groups = s.split(",")
        if all(len(g) == 3 for g in groups[1:]) and 1 <= len(groups[0]) <= 3:
            s = s.replace(",", "")  # 26,117 / 1,234,567 → pemisah ribuan
        else:
            s = ".".join([groups[0], groups[-1]]) if groups[-1] else groups[0]  # 13,0 / 26117,
    elif s.count(".") > 1:
        s = s.replace(".", "")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def parse_date(text: Any) -> date | None:
    """Tanggal dari berbagai format umum dokumen (ISO, 17-Sep-2026, SEPTEMBER 17, 2026, 260917)."""
    if text is None:
        return None
    if isinstance(text, date):
        return text
    s = str(text).strip().upper()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            pass
    m = re.search(r"\b(\d{1,2})[\s\-/.]*([A-Z]{3})[A-Z]*[\s\-/.,]*(\d{2,4})\b", s)
    if m and m.group(2) in _MONTHS:
        y = int(m.group(3))
        return _safe_date(y + 2000 if y < 100 else y, _MONTHS[m.group(2)], int(m.group(1)))
    m = re.search(r"\b([A-Z]{3})[A-Z]*[\s.\-/]*(\d{1,2})(?:ST|ND|RD|TH)?[\s.,\-/]+(\d{4})\b", s)
    if m and m.group(1) in _MONTHS:
        return _safe_date(int(m.group(3)), _MONTHS[m.group(1)], int(m.group(2)))
    m = re.fullmatch(r"(\d{2})(\d{2})(\d{2})", re.sub(r"\D", "", s)) if len(re.sub(r"\D", "", s)) == 6 else None
    if m:
        return _safe_date(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def norm_text(text: Any) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", str(text or "").upper()).strip()


def norm_party(name: Any, master_data: dict[str, dict[str, Any]] | None = None) -> str:
    """Nama pihak tanpa bentuk badan usaha dan tanda baca (PT. ABC = ABC PT = ABC)."""
    s = " " + norm_text(name) + " "
    variants: list[str] = []
    for entry in ((master_data or {}).get("company_suffix") or {}).values():
        variants += entry.get("variants", [])
    variants += ["PT", "CV", "CO LTD", "COMPANY LIMITED", "LTD", "LIMITED", "INC", "LLC", "TBK"]
    for v in sorted({norm_text(v) for v in variants if norm_text(v)}, key=len, reverse=True):
        s = s.replace(f" {v} ", " ")
    return re.sub(r"\s+", " ", s).strip()


def party_similar(a: Any, b: Any, master_data: dict[str, dict[str, Any]] | None = None) -> float:
    na, nb = norm_party(a, master_data), norm_party(b, master_data)
    if not na or not nb:
        return 0.0
    return max(fuzz.ratio(na, nb), fuzz.token_set_ratio(na, nb)) / 100


def port_info(text: Any, master_data: dict[str, dict[str, Any]] | None) -> tuple[str | None, str | None]:
    """(nama pelabuhan kanonik, kode negara) dari teks bebas."""
    s = " " + norm_text(text) + " "
    best: tuple[str | None, str | None, int] = (None, None, 0)
    for canon, entry in ((master_data or {}).get("port_alias") or {}).items():
        for alias in [canon, *entry.get("aliases", [])]:
            a = norm_text(alias)
            if a and f" {a} " in s and len(a) > best[2]:
                best = (canon, entry.get("country"), len(a))
    country = best[1]
    if country is None:
        for code, entry in ((master_data or {}).get("country_alias") or {}).items():
            if any(f" {norm_text(a)} " in s for a in entry.get("aliases", [])):
                country = code
                break
    return best[0], country


def same_value(a: Any, b: Any) -> bool:
    """Perbandingan longgar: angka sama nilainya, atau teks sama setelah normalisasi."""
    na, nb = parse_number(a), parse_number(b)
    ta, tb = norm_text(a), norm_text(b)
    if ta == tb and ta:
        return True
    if na is not None and nb is not None and re.fullmatch(r"[\d.,\s]+[A-Z ]*", ta or "") and re.fullmatch(
            r"[\d.,\s]+[A-Z ]*", tb or ""):
        return na == nb
    return False


def tolerance_from_39a(raw: Any) -> tuple[Decimal, Decimal] | None:
    """``10/10`` → (0.10, 0.10)."""
    if not raw:
        return None
    m = re.search(r"(\d{1,3})\s*/\s*(\d{1,3})", str(raw))
    if not m:
        return None
    return Decimal(m.group(1)) / 100, Decimal(m.group(2)) / 100
