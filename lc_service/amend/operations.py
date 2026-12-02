"""MT707 (+MT708) → daftar operasi amandemen terurut (origin R8, R9, R14).

Operasi yang dikenali, sesuai urutan field di MT707:

- :class:`ReplaceField` — penggantian nilai field (31D, 44C, 39A, 44E/44F, 48, …). Tag yang
  tidak terdaftar di :data:`REPLACE_TAGS` tetap diganti secara generik, tetapi diberi flag
  :data:`FLAG_OPERASI_GANTI_GENERIK`.
- :class:`ReplaceExpiryDate` — 31E (format MT707 lama) mengganti tanggal 31D dan
  mempertahankan tempatnya.
- :class:`AdjustAmount` — 32B menambah dan 33B mengurangi nilai 32B LC.
- :class:`ClauseOperation` — ``/ADD/``, ``/DELETE/``, ``/REPALL/`` pada 45B/46B/47B/49M/49N
  (menargetkan 45A/46A/47A/49G/49H). Nilai MT708 untuk tag yang sama digabung sesuai field 27.
- :class:`ChangeParty` — 50/59 format lama atau 50N…50R/59N…59R (SR2026), menargetkan model
  pihak kanonik.
- :class:`CancelCredit` — 23S ``CANCEL``.
- :class:`ReviewOnly` — perubahan yang tidak diterapkan karena tidak bisa diputuskan pasti:
  narasi 72Z, teks bebas tanpa kode ``/ADD/``…, dan 23S selain ``CANCEL``. Selalu diberi
  flag ``perlu_review``.

Modul ini murni. Pesan flag tidak pernah memuat isi LC.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from lc_service.amend.model import Flag
from lc_service.swift import (
    FLAG_TAG_TIDAK_DIKENAL,
    Amendment,
    AmendmentHeader,
    Amount,
    NormalizedField,
    Party,
    SwiftField,
    merge_continuation_fields,
    normalize_field,
    party_from_fields,
)
from lc_service.swift.normalize import FLAG_NORMALISASI_GAGAL, NormalizationError, parse_swift_date

# --- kode flag -----------------------------------------------------------------------

FLAG_OPERASI_GANTI_GENERIK = "operasi_ganti_generik"
FLAG_PERUBAHAN_NARASI_72Z = "perubahan_narasi_72z"
FLAG_TEKS_BEBAS_AMANDEMEN = "teks_bebas_amandemen"
FLAG_NARASI_TANPA_KODE = "narasi_tanpa_kode"
FLAG_OPERAND_KOSONG = "operand_kosong"
FLAG_PEMBATALAN_TIDAK_DIKENAL = "permintaan_pembatalan_tidak_dikenal"

# --- katalog tag ---------------------------------------------------------------------

#: Field header/identitas MT707/MT708, bukan operasi atas LC. 23S ditangani terpisah.
HEADER_TAGS = frozenset(
    {"27", "20", "21", "23", "52A", "52D", "50B", "50E", "50I", "50M", "50U", "50W", "31C", "26E", "30", "22A", "71N"}
)

#: Field naratif MT707/MT708 → field LC yang diubah.
NARRATIVE_TARGETS: dict[str, str] = {"45B": "45A", "46B": "46A", "47B": "47A", "49M": "49G", "49N": "49H"}

APPLICANT_TAGS = ("50", "50N", "50S", "50T", "50P", "50R")
BENEFICIARY_TAGS = ("59", "59N", "59S", "59T", "59P", "59R")
PARTY_TAGS = frozenset((*APPLICANT_TAGS, *BENEFICIARY_TAGS))

#: Tag yang diganti nilainya oleh amandemen (penggantian terdaftar, tanpa flag).
REPLACE_TAGS = frozenset(
    {
        "40A", "40E", "31D", "39A", "39C", "41A", "41D", "42A", "42C", "42D", "42M", "42P",
        "43P", "43T", "44A", "44B", "44C", "44D", "44E", "44F", "44I", "45H", "48", "49",
        "53A", "53B", "53D", "57A", "57B", "57D", "58A", "58D", "71D", "78", "78K",
    }
)  # fmt: skip

#: Tag dengan opsi huruf berbeda untuk field yang sama; mengganti satu menghapus yang lain.
OPTION_FAMILIES: tuple[frozenset[str], ...] = (
    frozenset({"41A", "41D"}),
    frozenset({"42A", "42D"}),
    frozenset({"51A", "51D"}),
    frozenset({"53A", "53B", "53D"}),
    frozenset({"57A", "57B", "57D"}),
    frozenset({"58A", "58D"}),
)

ClauseCode = Literal["ADD", "DELETE", "REPALL"]
PartyRole = Literal["applicant", "beneficiary"]

_CODE_RE = re.compile(r"^\s*/(ADD|DELETE|REPALL)/\s?(.*)$", re.IGNORECASE)
CANCEL_VALUE = "CANCEL"


def option_family(tag: str) -> frozenset[str]:
    """Himpunan tag yang mewakili field yang sama dengan ``tag`` (minimal ``{tag}``)."""
    return next((fam for fam in OPTION_FAMILIES if tag in fam), frozenset({tag}))


# --- operasi -------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class _OperationBase:
    amendment: int
    #: Urutan operasi di dalam amandemen (0-based).
    seq: int
    #: Tag sumber di MT707/MT708.
    source_tag: str
    flags: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ReplaceField(_OperationBase):
    target: str
    field: NormalizedField
    #: True jika tag tidak terdaftar di :data:`REPLACE_TAGS` (diberi flag).
    generic: bool = False


@dataclass(frozen=True, kw_only=True)
class ReplaceExpiryDate(_OperationBase):
    """31E: ganti tanggal 31D, pertahankan tempat."""

    target: str = "31D"
    raw: str = field(repr=False)
    date: dt.date | None


@dataclass(frozen=True, kw_only=True)
class AdjustAmount(_OperationBase):
    """32B (tambah) atau 33B (kurang) terhadap 32B LC."""

    target: str = "32B"
    direction: Literal["tambah", "kurang"]
    raw: str = field(repr=False)
    amount: Amount | None = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class ClauseOperation(_OperationBase):
    """``/ADD/``, ``/DELETE/``, atau ``/REPALL/`` pada field naratif."""

    code: ClauseCode
    target: str
    #: Baris operand setelah kode (kode dibuang dari baris pertama).
    lines: tuple[str, ...] = field(repr=False)
    #: Nomor urut field 27 pesan asal setiap baris (MT707 = 1, MT708 = 2..n).
    line_origins: tuple[int, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ChangeParty(_OperationBase):
    role: PartyRole
    #: Pihak dari tag di amandemen. Jika ``partial``, hanya komponen yang ada di
    #: ``source_tags`` yang menggantikan komponen pihak lama.
    party: Party
    partial: bool
    source_tags: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class CancelCredit(_OperationBase):
    """23S ``CANCEL``."""


@dataclass(frozen=True, kw_only=True)
class ReviewOnly(_OperationBase):
    """Perubahan yang tidak diterapkan dan diberi flag review."""

    reason: str
    target: str | None = None


Operation = ReplaceField | ReplaceExpiryDate | AdjustAmount | ClauseOperation | ChangeParty | CancelCredit | ReviewOnly


@dataclass(frozen=True)
class ParsedAmendment:
    """Satu amandemen (MT707 + MT708) sebagai daftar operasi terurut."""

    header: AmendmentHeader
    operations: tuple[Operation, ...]
    #: Flag saat parsing (tag tak dikenal, teks sebelum field pertama).
    flags: tuple[Flag, ...] = ()

    @property
    def number(self) -> int:
        return self.header.number

    @property
    def cancellation(self) -> bool:
        return any(isinstance(op, CancelCredit) for op in self.operations)


# --- parser --------------------------------------------------------------------------


def parse_operations(amendment: Amendment, *, decimal_separator: str = ",") -> ParsedAmendment:
    """Ubah satu :class:`lc_service.swift.Amendment` menjadi :class:`ParsedAmendment`."""
    number = amendment.header.number
    mt707 = amendment.mt707
    messages = (mt707, *amendment.mt708)
    narrative = merge_continuation_fields(messages, tuple(NARRATIVE_TARGETS))

    flags: list[Flag] = []
    for message in messages:
        if message.leading_lines:
            flags.append(
                Flag(
                    FLAG_TEKS_BEBAS_AMANDEMEN,
                    amendment=number,
                    detail="Ada teks sebelum field pertama pesan amandemen.",
                )
            )
        for f in message.fields:
            if FLAG_TAG_TIDAK_DIKENAL in f.flags:
                flags.append(Flag(FLAG_TAG_TIDAK_DIKENAL, amendment=number, tag=f.tag))

    ops: list[Operation] = []
    seen_party: set[PartyRole] = set()
    seen_narrative: set[str] = set()

    def seq() -> int:
        return len(ops)

    # Urutan field MT707, lalu tag naratif yang hanya ada di MT708.
    ordered_tags: list[SwiftField] = list(mt707.fields)
    mt707_tags = {f.tag for f in mt707.fields}
    for message in amendment.mt708:
        for f in message.fields:
            if f.tag in NARRATIVE_TARGETS and f.tag not in mt707_tags:
                ordered_tags.append(f)
                mt707_tags.add(f.tag)

    for f in ordered_tags:
        tag = f.tag
        if tag in HEADER_TAGS:
            continue
        if tag == "23S":
            ops.append(_cancel_op(f, number, seq()))
        elif tag in NARRATIVE_TARGETS:
            if tag in seen_narrative:
                continue  # sudah digabung lewat merge_continuation_fields
            seen_narrative.add(tag)
            merged = narrative[tag]
            ops.extend(_clause_ops(tag, merged.lines, merged.line_origins, number, seq()))
        elif tag in PARTY_TAGS:
            role: PartyRole = "applicant" if tag.startswith("50") else "beneficiary"
            if role in seen_party:
                continue
            seen_party.add(role)
            ops.append(_party_op(mt707.fields, role, number, seq()))
        elif tag == "72Z":
            ops.append(ReviewOnly(amendment=number, seq=seq(), source_tag=tag, reason=FLAG_PERUBAHAN_NARASI_72Z))
        elif tag == "31E":
            ops.append(_expiry_date_op(f, number, seq()))
        elif tag in {"32B", "33B"}:
            normalized = normalize_field(f, decimal_separator=decimal_separator)
            amount = normalized.value if isinstance(normalized.value, Amount) else None
            ops.append(
                AdjustAmount(
                    amendment=number,
                    seq=seq(),
                    source_tag=tag,
                    direction="tambah" if tag == "32B" else "kurang",
                    raw=f.raw,
                    amount=amount,
                    flags=() if amount is not None else (FLAG_NORMALISASI_GAGAL,),
                )
            )
        else:
            generic = tag not in REPLACE_TAGS
            normalized = normalize_field(f, decimal_separator=decimal_separator)
            ops.append(
                ReplaceField(
                    amendment=number,
                    seq=seq(),
                    source_tag=tag,
                    target=tag,
                    field=normalized,
                    generic=generic,
                    flags=(FLAG_OPERASI_GANTI_GENERIK,) if generic else (),
                )
            )

    return ParsedAmendment(header=amendment.header, operations=tuple(ops), flags=tuple(flags))


def _cancel_op(f: SwiftField, number: int, seq: int) -> Operation:
    value = " ".join(f.raw.split()).upper()
    if value == CANCEL_VALUE:
        return CancelCredit(amendment=number, seq=seq, source_tag=f.tag)
    return ReviewOnly(amendment=number, seq=seq, source_tag=f.tag, reason=FLAG_PEMBATALAN_TIDAK_DIKENAL)


def _expiry_date_op(f: SwiftField, number: int, seq: int) -> ReplaceExpiryDate:
    try:
        date: dt.date | None = parse_swift_date(f.raw)
    except NormalizationError:
        date = None
    return ReplaceExpiryDate(
        amendment=number,
        seq=seq,
        source_tag=f.tag,
        raw=f.raw.strip(),
        date=date,
        flags=() if date is not None else (FLAG_NORMALISASI_GAGAL,),
    )


def _party_op(fields: Sequence[SwiftField], role: PartyRole, number: int, seq: int) -> ChangeParty:
    tags = APPLICANT_TAGS if role == "applicant" else BENEFICIARY_TAGS
    present = tuple(f.tag for f in fields if f.tag in tags)
    party = party_from_fields([f for f in fields if f.tag in tags], role)
    assert party is not None  # minimal satu tag pihak ada
    legacy, name_tag = tags[0], tags[1]
    partial = legacy not in present and name_tag not in present
    return ChangeParty(
        amendment=number,
        seq=seq,
        source_tag=present[0],
        role=role,
        party=party,
        partial=partial,
        source_tags=present,
    )


def _clause_ops(
    tag: str, lines: Sequence[str], origins: Sequence[int], number: int, start_seq: int
) -> list[Operation]:
    target = NARRATIVE_TARGETS[tag]
    ops: list[Operation] = []
    current: tuple[ClauseCode, list[str], list[int]] | None = None
    free_text = False

    def flush() -> None:
        if current is None:
            return
        code, op_lines, op_origins = current
        trimmed, trimmed_origins = _trim(op_lines, op_origins)
        flags = () if trimmed else (FLAG_OPERAND_KOSONG,)
        ops.append(
            ClauseOperation(
                amendment=number,
                seq=start_seq + len(ops),
                source_tag=tag,
                code=code,
                target=target,
                lines=tuple(trimmed),
                line_origins=tuple(trimmed_origins),
                flags=flags,
            )
        )

    for line, origin in zip(lines, origins, strict=True):
        match = _CODE_RE.match(line)
        if match is not None:
            flush()
            code: ClauseCode = match.group(1).upper()  # type: ignore[assignment]
            rest = match.group(2).rstrip()
            current = (code, [rest] if rest.strip() else [], [origin] if rest.strip() else [])
        elif current is not None:
            current[1].append(line)
            current[2].append(origin)
        elif line.strip():
            free_text = True
    flush()
    if free_text:
        ops.insert(
            0,
            ReviewOnly(amendment=number, seq=start_seq, source_tag=tag, reason=FLAG_NARASI_TANPA_KODE, target=target),
        )
        ops = [_with_seq(op, start_seq + i) for i, op in enumerate(ops)]
    return ops


def _with_seq(op: Operation, seq: int) -> Operation:
    return replace(op, seq=seq)


def _trim(lines: list[str], origins: list[int]) -> tuple[list[str], list[int]]:
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end], origins[start:end]
