"""Pemecahan field teks bebas 45A/46A/47A (dan 45B/46B/47B) menjadi klausul (origin R18).

Konvensi penandaan yang dikenali, berurutan menurut prioritas:

1. **Bernomor** — ``1.``, ``1/``, ``1)``, ``+1.``, ``+ 1.`` di awal baris. Nomor hanya diterima
   jika berurutan (nomor berikutnya = nomor sebelumnya + 1), atau jika muncul tepat setelah
   baris pemisah (diberi flag karena loncat/ganda). Dengan begitu baris lanjutan seperti
   ``18/F CHANGJIANG BUILDING`` tidak memecah klausul. Mode ini aktif jika ada minimal dua
   nomor yang diterima; item baru hanya dimulai oleh nomor. Butir ``+`` di dalam item bernomor
   adalah sub-butir (bagian item itu), kecuali muncul setelah baris pemisah: itu item tanpa
   nomor, dan field diberi flag konvensi campuran.
2. **``+`` di setiap baris** — jika hampir semua baris diawali ``+`` dan ada ``+`` tunggal
   atau nomor ``+N.``, ``+`` hanyalah awalan baris. Item baru hanya dimulai oleh ``+`` tunggal
   (pemisah) atau ``+N.``.
3. **Butir ``+``** — setiap baris berawalan ``+`` memulai item; baris tanpa penanda adalah
   lanjutan. ``+ 1 COPY`` di awal baris (lanjutan "1 ORIGINAL + 1 COPY"), ``+/-``, dan garis
   ``+-----`` bukan butir.
4. **Pemisah** — tanpa penanda tetapi ada baris pemisah (kosong, ``.``, atau ``+`` tunggal):
   setiap blok di antara pemisah adalah satu item.
5. **Tanpa penanda** — untuk 46x/47x dipakai sinyal struktural terbaik: awal klausul ditebak dari
   akhir baris sebelumnya (titik atau baris pendek) dan judul dokumen di awal baris, kecuali
   baris sebelumnya jelas bersambung (koma, kata sambung, angka). Batasnya tidak pasti, jadi
   field diberi flag ``perlu_review``. 45x tanpa penanda dibiarkan satu klausul (uraian barang
   adalah satu kesatuan) tanpa flag.

ID klausul: ``<sumber>:<tag>:<urutan>`` (urutan 1-based), mis. ``v0:46A:3``. Fungsi ini murni
dan deterministik, sehingga ID stabil untuk input yang sama.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

PERLU_REVIEW = "perlu_review"

# Flag field
FLAG_KONVENSI_CAMPURAN = "konvensi_campuran"
FLAG_BATAS_HEURISTIK = "batas_heuristik"
FLAG_PENOMORAN_TIDAK_BERURUTAN = "penomoran_tidak_berurutan"
FLAG_LANJUTAN_SETELAH_PEMISAH = "baris_tanpa_penanda_setelah_pemisah"
# Flag klausul
FLAG_TANPA_NOMOR = "tanpa_nomor"

CONVENTION_BERNOMOR = "bernomor"
CONVENTION_BERNOMOR_PLUS = "bernomor_plus_setiap_baris"
CONVENTION_PLUS_SETIAP_BARIS = "plus_setiap_baris"
CONVENTION_BUTIR_PLUS = "butir_plus"
CONVENTION_PEMISAH = "pemisah"
CONVENTION_TANPA_PENANDA = "tanpa_penanda"
CONVENTION_KOSONG = "kosong"

_PLUS_EVERYWHERE_RATIO = 0.9

_NUMBER_MARKER_RE = re.compile(r"^(\+?\s*)(\d{1,3})([./)])(?![\d/.)])")
_QUANTITY_PLUS_RE = re.compile(r"^\+\s*\d+\s+(?:ORIGINALS?|COPY|COPIES|SETS?|FOLDS?|ORIGINAL)\b", re.IGNORECASE)
_DECORATIVE_PLUS_RE = re.compile(r"^\+\s*(?:/\s*-|-{3,})")

# Heuristik tanpa penanda
_CONTINUES_END_PUNCT = (",", ";", ":", "/", "&", "(", "-")
_CONTINUES_END_WORDS = frozenset(
    """
    A AN AND ARE AS AT BE BEEN BY FOR FROM IN INCLUDING INDICATING IS ITS NO NOR NOT OF ON OR OTHER
    OUR PER PLUS SHOWING STATING CERTIFYING THAN THAT THE THEIR THESE THIS TO VIA WAS WERE WHICH
    WITH WITHOUT YOUR ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN
    """.split()
)
_CONTINUES_START_WORDS = frozenset("AND OR OF TO WITH THAT WHICH BY NOR BUT".split())
_DOC_TITLE_RE = re.compile(
    r"^(?:[A-Z0-9'&()/.-]+\s+){0,5}?"
    r"(?:INVOICES?|PACKING\s+LISTS?|WEIGHT\s+(?:MEMO|LIST|NOTE)S?|BILLS?\s+OF\s+LADING|B/L|"
    r"AIR\s*WAY\s*BILLS?|CERTIFICATES?|REPORTS?|LETTERS?\s+OF\s+(?:GUARANTEE|INDEMNITY)|POLICY|POLICIES|"
    r"DECLARATIONS?|MANIFESTS?|ATTESTATIONS?)\b"
)
_SHORT_LINE_RATIO = 0.75


@dataclass(frozen=True)
class Clause:
    """Satu klausul hasil pemecahan."""

    id: str
    source: str
    tag: str
    #: Urutan klausul di field (1-based); dipakai di ID.
    ordinal: int
    #: Penanda asli di awal klausul, mis. ``"1."``, ``"+2."``, ``"1/"``, ``"+"``, atau ``None``.
    marker: str | None
    #: Nomor asli dari penanda (``None`` jika tidak bernomor).
    number: int | None
    #: Baris asli klausul (termasuk penanda dan awalan ``+``).
    lines: tuple[str, ...] = field(repr=False)
    #: Teks tanpa penanda dan tanpa awalan ``+`` per baris (untuk pencocokan pola di hilir).
    body: str = field(repr=False)
    #: Nomor urut field 27 pesan asal baris-baris klausul (kosong jika tidak diketahui).
    origins: tuple[int, ...] = ()
    flags: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        """Teks asli klausul."""
        return "\n".join(self.lines)


@dataclass(frozen=True)
class SegmentedField:
    tag: str
    source: str
    convention: str
    clauses: tuple[Clause, ...]
    flags: tuple[str, ...] = ()

    @property
    def needs_review(self) -> bool:
        return PERLU_REVIEW in self.flags


def clause_id(source: str, tag: str, ordinal: int) -> str:
    return f"{source}:{tag}:{ordinal}"


@dataclass
class _Item:
    indices: list[int]
    marker: str | None
    number: int | None
    flags: list[str]
    pending: list[int] = field(default_factory=list)


def segment_field(
    lines: Sequence[str],
    *,
    tag: str,
    source: str = "v0",
    line_origins: Sequence[int] | None = None,
    heuristic: bool | None = None,
) -> SegmentedField:
    """Pecah baris nilai field menjadi klausul.

    ``line_origins`` (opsional, sejajar dengan ``lines``) adalah nomor urut field 27 pesan asal
    setiap baris, dan diteruskan ke :attr:`Clause.origins`. ``heuristic`` mengaktifkan heuristik
    tanpa penanda; defaultnya aktif untuk 46x/47x dan mati untuk tag lain.
    """
    if line_origins is not None and len(line_origins) != len(lines):
        raise ValueError("line_origins harus sejajar dengan lines")
    if heuristic is None:
        heuristic = tag[:2] in {"46", "47"}

    raw = [line.rstrip() for line in lines]
    kinds = [_classify(line) for line in raw]
    content = [i for i, k in enumerate(kinds) if k != "sep"]
    if not content:
        return SegmentedField(tag=tag, source=source, convention=CONVENTION_KOSONG, clauses=())

    field_flags: list[str] = []
    accepted, numbering_flags = _accept_numbers(raw, kinds)
    numbered = len(accepted) >= 2
    if not numbered:
        accepted = {}
    else:
        field_flags.extend(numbering_flags)

    plus_lines = sum(1 for i in content if raw[i].lstrip().startswith("+"))
    has_plus_sep = any(raw[i].strip() == "+" for i in range(len(raw)))
    plus_everywhere = (
        len(content) >= 2
        and plus_lines >= _PLUS_EVERYWHERE_RATIO * len(content)
        and (has_plus_sep or numbered)
    )
    has_bullets = any(kinds[i] == "bullet" for i in content)
    has_seps = len(content) != len(raw) and any(k == "sep" for k in kinds[content[0] : content[-1] + 1])

    if numbered:
        convention = CONVENTION_BERNOMOR_PLUS if plus_everywhere else CONVENTION_BERNOMOR
    elif plus_everywhere:
        convention = CONVENTION_PLUS_SETIAP_BARIS
    elif has_bullets:
        convention = CONVENTION_BUTIR_PLUS
    elif has_seps:
        convention = CONVENTION_PEMISAH
    else:
        convention = CONVENTION_TANPA_PENANDA

    max_len = max(len(raw[i].strip()) for i in content)
    items: list[_Item] = []
    cur: _Item | None = None
    after_sep = True
    prev_content: int | None = None

    for i, line in enumerate(raw):
        kind = kinds[i]
        if kind == "sep":
            if cur is not None:
                cur.pending.append(i)
            after_sep = True
            continue

        start: _Item | None = None
        if numbered:
            if i in accepted:
                start = _Item([i], _marker_text(line), accepted[i], [])
            elif cur is None:
                start = _Item([i], "+" if kind == "bullet" and not plus_everywhere else None, None, [FLAG_TANPA_NOMOR])
                field_flags.append(FLAG_KONVENSI_CAMPURAN)
            elif not plus_everywhere and after_sep:
                if kind == "bullet":
                    start = _Item([i], "+", None, [FLAG_TANPA_NOMOR])
                    field_flags.append(FLAG_KONVENSI_CAMPURAN)
                else:
                    field_flags.append(FLAG_LANJUTAN_SETELAH_PEMISAH)
        elif plus_everywhere:
            if cur is None or after_sep:
                start = _Item([i], "+", None, [])
        elif has_bullets:
            if kind == "bullet":
                start = _Item([i], "+", None, [])
            elif cur is None:
                start = _Item([i], None, None, [])
                field_flags.append(FLAG_KONVENSI_CAMPURAN)
            elif after_sep:
                start = _Item([i], None, None, [])
        elif has_seps:
            if cur is None or after_sep:
                start = _Item([i], None, None, [])
        else:
            if cur is None:
                start = _Item([i], None, None, [])
            elif heuristic and prev_content is not None and _heuristic_boundary(raw[prev_content], line, max_len):
                start = _Item([i], None, None, [])

        if start is not None:
            # Pemisah di akhir item sebelumnya tidak ikut ke klausul mana pun.
            items.append(start)
            cur = start
        else:
            assert cur is not None
            cur.indices.extend(cur.pending)  # pemisah di tengah item tetap bagian teks asli
            cur.pending.clear()
            cur.indices.append(i)
        after_sep = False
        prev_content = i

    if convention == CONVENTION_TANPA_PENANDA and heuristic and len(content) > 1:
        field_flags.append(FLAG_BATAS_HEURISTIK)
    if any(f in field_flags for f in _REVIEW_REASONS):
        field_flags.append(PERLU_REVIEW)

    clauses = tuple(
        _build_clause(item, ordinal, raw, line_origins, tag=tag, source=source, strip_plus=plus_everywhere)
        for ordinal, item in enumerate(items, start=1)
    )
    return SegmentedField(
        tag=tag, source=source, convention=convention, clauses=clauses, flags=tuple(dict.fromkeys(field_flags))
    )


_REVIEW_REASONS = (
    FLAG_KONVENSI_CAMPURAN,
    FLAG_BATAS_HEURISTIK,
    FLAG_PENOMORAN_TIDAK_BERURUTAN,
    FLAG_LANJUTAN_SETELAH_PEMISAH,
)


def _classify(line: str) -> str:
    """``sep`` (kosong, ``.``, ``+`` tunggal), ``bullet`` (butir ``+``), atau ``text``."""
    stripped = line.strip()
    if stripped in {"", ".", "+"}:
        return "sep"
    if stripped.startswith("+") and not _QUANTITY_PLUS_RE.match(stripped) and not _DECORATIVE_PLUS_RE.match(stripped):
        return "bullet"
    return "text"


def _accept_numbers(raw: Sequence[str], kinds: Sequence[str]) -> tuple[dict[int, int], list[str]]:
    """Baris dengan nomor yang diterima sebagai awal item → nomornya."""
    accepted: dict[int, int] = {}
    flags: list[str] = []
    expected: int | None = None
    prev_is_sep = True
    for i, line in enumerate(raw):
        if kinds[i] == "sep":
            prev_is_sep = True
            continue
        match = _NUMBER_MARKER_RE.match(line.strip())
        if match is not None and not _QUANTITY_PLUS_RE.match(line.strip()):
            number = int(match.group(2))
            ok = False
            if expected is None:
                ok = number == 1 or prev_is_sep
            elif number == expected:
                ok = True
            elif prev_is_sep:
                ok = True
                flags.append(FLAG_PENOMORAN_TIDAK_BERURUTAN)
            if ok:
                accepted[i] = number
                expected = number + 1
        prev_is_sep = False
    return accepted, flags


def _marker_text(line: str) -> str:
    match = _NUMBER_MARKER_RE.match(line.strip())
    assert match is not None
    return match.group(0).strip()


def _heuristic_boundary(prev: str, line: str, max_len: int) -> bool:
    """Tebakan awal klausul baru pada teks tanpa penanda."""
    prev_s, line_s = prev.strip(), line.strip()
    prev_words = prev_s.split()
    last = prev_words[-1] if prev_words else ""
    first = line_s.split()[0] if line_s else ""
    if prev_s.endswith(_CONTINUES_END_PUNCT):
        return False
    if last.upper() in _CONTINUES_END_WORDS or last.isdigit() or last.upper().endswith("'S"):
        return False
    if first.upper() in _CONTINUES_START_WORDS:
        return False
    if prev_s.endswith("."):
        return True
    if len(prev_s) < _SHORT_LINE_RATIO * max_len:
        return True
    return bool(_DOC_TITLE_RE.match(line_s.upper()))


def _build_clause(
    item: _Item,
    ordinal: int,
    raw: Sequence[str],
    line_origins: Sequence[int] | None,
    *,
    tag: str,
    source: str,
    strip_plus: bool,
) -> Clause:
    indices = item.indices
    body_lines: list[str] = []
    for n, i in enumerate(indices):
        text = raw[i].strip()
        if text in {".", "+"}:
            text = ""
        elif strip_plus and text.startswith("+"):
            text = text[1:]
        if n == 0 and item.marker is not None:
            if item.number is not None:
                text = _NUMBER_MARKER_RE.sub("", raw[i].strip(), count=1)
            elif text.startswith("+") and not strip_plus:
                text = text[1:]
        body_lines.append(text.strip())
    flags = list(item.flags)
    if FLAG_TANPA_NOMOR in flags:
        flags.append(PERLU_REVIEW)
    origins = tuple(sorted({line_origins[i] for i in indices})) if line_origins is not None else ()
    return Clause(
        id=clause_id(source, tag, ordinal),
        source=source,
        tag=tag,
        ordinal=ordinal,
        marker=item.marker,
        number=item.number,
        lines=tuple(raw[i] for i in indices),
        body="\n".join(body_lines).strip("\n"),
        origins=origins,
        flags=tuple(dict.fromkeys(flags)),
    )


class _MergedLike(Protocol):
    tag: str
    lines: tuple[str, ...]
    line_origins: tuple[int, ...]


def segment_merged_field(merged: _MergedLike, *, source: str = "v0") -> SegmentedField:
    """Pecah :class:`lc_service.swift.MergedField` (gabungan MT700/MT701) dengan provenance baris."""
    return segment_field(merged.lines, tag=merged.tag, source=source, line_origins=merged.line_origins)
