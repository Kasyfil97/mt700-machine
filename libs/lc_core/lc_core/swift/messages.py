"""Pesan SWIFT terparse, validasi himpunan pesan satu request, dan penggabungan MT700/MT701.

- :func:`parse_message` mengubah :class:`lc_core.pdf.SwiftMessage` (hasil U4) menjadi
  :class:`ParsedMessage` berisi field bertag.
- :func:`validate_message_set` memeriksa himpunan pesan satu request (origin R43, R44): tepat
  satu MT700 beserta MT701-nya, sejumlah MT707 (+ MT708). Field 23 setiap MT707/MT708 harus
  sama dengan field 20 MT700, dan 31C MT707 (jika ada) harus sama dengan 31C MT700. 40E tidak
  dicek karena opsional di MT707. Field 20/21 MT707 adalah referensi pesan, bukan nomor LC
  (21 boleh berisi NONREF). Pelanggaran ditolak dengan :class:`MessageSetError` (422).
- :func:`build_base_lc` menyusun LC v0: field MT700 ternormalisasi, 45A/46A/47A/49G/49H yang
  digabung dari MT700 dan MT701 sesuai urutan field 27 (origin R5), dan pihak kanonik.

Semantik operasi MT707 adalah tugas U7; di sini hanya header MT707 yang diparse.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from lc_core.errors import ServiceError
from lc_core.swift.fields import (
    FLAG_TAG_TIDAK_DIKENAL,
    SUPPORTED_MESSAGE_TYPES,
    SwiftField,
    TagCatalogMap,
    parse_fields,
)
from lc_core.swift.normalize import (
    NormalizationError,
    NormalizedField,
    SequenceOfTotal,
    normalize_field,
    parse_number,
    parse_sequence,
    parse_swift_date,
)
from lc_core.swift.parties import Party, party_from_fields

if TYPE_CHECKING:
    from lc_core.pdf.layout import SwiftMessage

FLAG_BARIS_SEBELUM_FIELD = "baris_sebelum_field"

#: Field teks bebas yang bisa berlanjut di MT701 dan digabung sesuai urutan field 27.
MERGED_TAGS = ("45A", "46A", "47A", "49G", "49H")


class MessageSetError(ServiceError):
    """Himpunan pesan satu request tidak valid. Seluruh request ditolak (422)."""

    status = 422
    code = "himpunan_pesan_tidak_valid"
    title = "Himpunan pesan SWIFT tidak valid"


# --- pesan terparse ------------------------------------------------------------------


@dataclass(frozen=True)
class ParsedMessage:
    """Satu pesan SWIFT dengan field bertag."""

    type: str
    #: "n/m" dari baris pemisah PDF, atau ``None``.
    layout_sequence: str | None
    fields: tuple[SwiftField, ...]
    leading_lines: tuple[str, ...] = field(default=(), repr=False)
    flags: tuple[str, ...] = ()

    def get(self, tag: str) -> SwiftField | None:
        """Kemunculan pertama ``tag``."""
        return next((f for f in self.fields if f.tag == tag), None)

    def get_all(self, tag: str) -> tuple[SwiftField, ...]:
        return tuple(f for f in self.fields if f.tag == tag)

    def value(self, tag: str) -> str | None:
        f = self.get(tag)
        return f.raw if f is not None else None

    @property
    def sequence(self) -> SequenceOfTotal | None:
        """Field 27; jika tidak ada atau tidak valid, dari baris pemisah PDF."""
        for text in (self.value("27"), self.layout_sequence):
            if text:
                try:
                    return parse_sequence(text)
                except NormalizationError:
                    continue
        return None

    @property
    def unknown_tags(self) -> tuple[str, ...]:
        return tuple(f.tag for f in self.fields if FLAG_TAG_TIDAK_DIKENAL in f.flags)


def parse_message(message: SwiftMessage, catalog: TagCatalogMap) -> ParsedMessage:
    """``catalog``: katalog tag knowledge base (``snapshot.extraction.tag_catalog.message_types``)."""
    parsed = parse_fields(message.lines, message.type, catalog)
    flags = (FLAG_BARIS_SEBELUM_FIELD,) if parsed.leading_lines else ()
    return ParsedMessage(
        type=message.type.upper(),
        layout_sequence=message.sequence,
        fields=parsed.fields,
        leading_lines=parsed.leading_lines,
        flags=flags,
    )


def parse_messages(messages: Iterable[SwiftMessage], catalog: TagCatalogMap) -> tuple[ParsedMessage, ...]:
    return tuple(parse_message(m, catalog) for m in messages)


# --- identitas -----------------------------------------------------------------------


@dataclass(frozen=True)
class LcIdentity:
    """Identitas LC dari MT700: field 20, 31C, dan 40E."""

    number: str
    date_of_issue: dt.date | None
    date_of_issue_raw: str | None
    applicable_rules: str | None


@dataclass(frozen=True)
class AmendmentHeader:
    """Header MT707 (parse ringan; operasi amandemen diparse di U7)."""

    sender_reference: str | None  # 20
    receiver_reference: str | None  # 21, boleh "NONREF"
    issuing_bank_reference: str  # 23 = nomor LC
    date_of_issue: dt.date | None  # 31C (opsional)
    date_of_issue_raw: str | None
    number: int  # 26E
    date_of_amendment: dt.date | None  # 30
    purpose: str | None  # 22A
    cancellation_request: str | None  # 23S


@dataclass(frozen=True)
class Amendment:
    header: AmendmentHeader
    mt707: ParsedMessage
    mt708: tuple[ParsedMessage, ...] = ()


@dataclass(frozen=True)
class MessageBundle:
    """Himpunan pesan satu request yang sudah lolos validasi."""

    identity: LcIdentity
    mt700: ParsedMessage
    #: MT701 terurut menurut field 27.
    mt701: tuple[ParsedMessage, ...]
    #: Sesuai urutan input; U7 mengurutkan menurut 26E.
    amendments: tuple[Amendment, ...]


def _ref(text: str | None) -> str | None:
    if text is None:
        return None
    compact = " ".join(text.split()).upper()
    return compact or None


def _date_or_none(text: str | None) -> dt.date | None:
    if text is None:
        return None
    try:
        return parse_swift_date(text)
    except NormalizationError:
        return None


def lc_identity(mt700: ParsedMessage) -> LcIdentity:
    number = _ref(mt700.value("20"))
    if number is None:
        raise MessageSetError(
            "MT700 tidak memuat field 20 (Documentary Credit Number).", code="mt700_tidak_valid"
        )
    raw_31c = _ref(mt700.value("31C"))
    return LcIdentity(
        number=number,
        date_of_issue=_date_or_none(raw_31c),
        date_of_issue_raw=raw_31c,
        applicable_rules=_ref(mt700.value("40E")),
    )


def amendment_header(message: ParsedMessage, *, index: int | None = None) -> AmendmentHeader:
    """Parse header MT707. Field 23 dan 26E wajib ada; jika tidak, :class:`MessageSetError`."""
    extra = _index_extra(index)
    reference = _ref(message.value("23"))
    if reference is None:
        raise MessageSetError(
            "MT707 tidak memuat field 23 (Issuing Bank's Reference).", code="mt707_tidak_valid", extra=extra
        )
    number = _amendment_number(message, code="mt707_tidak_valid", extra=extra)
    raw_31c = _ref(message.value("31C"))
    return AmendmentHeader(
        sender_reference=_ref(message.value("20")),
        receiver_reference=_ref(message.value("21")),
        issuing_bank_reference=reference,
        date_of_issue=_date_or_none(raw_31c),
        date_of_issue_raw=raw_31c,
        number=number,
        date_of_amendment=_date_or_none(_ref(message.value("30"))),
        purpose=_ref(message.value("22A")),
        cancellation_request=_ref(message.value("23S")),
    )


def _amendment_number(message: ParsedMessage, *, code: str, extra: dict[str, Any]) -> int:
    raw = message.value("26E")
    try:
        if raw is None:
            raise NormalizationError("26E tidak ada")
        return parse_number(raw)
    except NormalizationError:
        raise MessageSetError(
            f"{message.type} tidak memuat field 26E (Number of Amendment) yang valid.", code=code, extra=extra
        ) from None


def _index_extra(index: int | None) -> dict[str, Any]:
    return {"indeks_pesan": index} if index is not None else {}


# --- validasi himpunan pesan ---------------------------------------------------------


def validate_message_set(messages: Sequence[ParsedMessage]) -> MessageBundle:
    """Validasi pesan satu request (R43, R44) dan kelompokkan menjadi :class:`MessageBundle`.

    ``messages`` adalah gabungan pesan dari semua PDF request. ``indeks_pesan`` di error
    menunjuk posisi pesan di daftar ini.
    """
    for i, message in enumerate(messages):
        if message.type not in SUPPORTED_MESSAGE_TYPES:
            raise MessageSetError(
                "Jenis pesan SWIFT tidak didukung (hanya MT700, MT701, MT707, MT708).",
                code="jenis_pesan_tidak_didukung",
                extra=_index_extra(i),
            )

    mt700s = [m for m in messages if m.type == "MT700"]
    if not mt700s:
        raise MessageSetError("Request tidak memuat MT700.", code="mt700_tidak_ada")
    if len(mt700s) > 1:
        raise MessageSetError("Request memuat lebih dari satu MT700.", code="mt700_lebih_dari_satu")
    mt700 = mt700s[0]
    identity = lc_identity(mt700)

    mt701 = _validate_mt701(messages, mt700, identity)

    amendments: list[Amendment] = []
    for i, message in enumerate(messages):
        if message.type != "MT707":
            continue
        header = amendment_header(message, index=i)
        _check_lc_reference(header.issuing_bank_reference, identity, message.type, i)
        if header.date_of_issue_raw is not None and not _same_issue_date(header, identity):
            raise MessageSetError(
                "Field 31C MT707 tidak sama dengan 31C MT700.",
                code="tanggal_terbit_tidak_cocok",
                extra=_index_extra(i),
            )
        amendments.append(Amendment(header=header, mt707=message))

    attached: dict[int, list[ParsedMessage]] = {}
    for i, message in enumerate(messages):
        if message.type != "MT708":
            continue
        reference = _ref(message.value("23"))
        if reference is None:
            raise MessageSetError(
                "MT708 tidak memuat field 23 (Issuing Bank's Reference).",
                code="mt708_tidak_valid",
                extra=_index_extra(i),
            )
        _check_lc_reference(reference, identity, message.type, i)
        number = _amendment_number(message, code="mt708_tidak_valid", extra=_index_extra(i))
        target = _mt707_for(amendments, number, _ref(message.value("20")))
        if target is None:
            raise MessageSetError(
                "MT708 tidak punya MT707 dengan nomor amandemen (26E) yang sama.",
                code="mt708_tanpa_mt707",
                extra=_index_extra(i),
            )
        attached.setdefault(target, []).append(message)

    for target, extra_messages in attached.items():
        ordered = sorted(extra_messages, key=lambda m: m.sequence.number if m.sequence else 0)
        amendments[target] = Amendment(
            header=amendments[target].header, mt707=amendments[target].mt707, mt708=tuple(ordered)
        )

    return MessageBundle(identity=identity, mt700=mt700, mt701=mt701, amendments=tuple(amendments))


def _validate_mt701(
    messages: Sequence[ParsedMessage], mt700: ParsedMessage, identity: LcIdentity
) -> tuple[ParsedMessage, ...]:
    indexed = [(i, m) for i, m in enumerate(messages) if m.type == "MT701"]
    for i, message in indexed:
        reference = _ref(message.value("20"))
        if reference is None or message.sequence is None:
            raise MessageSetError(
                "MT701 tidak memuat field 20 atau 27 yang valid.", code="mt701_tidak_valid", extra=_index_extra(i)
            )
        if reference != identity.number:
            raise MessageSetError(
                "Field 20 MT701 tidak sama dengan field 20 MT700.", code="mt701_tidak_cocok", extra=_index_extra(i)
            )

    mt701 = sorted((m for _, m in indexed), key=lambda m: m.sequence.number)  # type: ignore[union-attr]
    total = 1 + len(mt701)
    head = mt700.sequence
    numbers = [m.sequence.number for m in mt701]  # type: ignore[union-attr]
    totals = {m.sequence.total for m in mt701}  # type: ignore[union-attr]
    expected_total = head.total if head is not None else total
    if (
        (head is not None and head.number != 1)
        or expected_total != total
        or numbers != list(range(2, total + 1))
        or (totals and totals != {expected_total})
    ):
        raise MessageSetError(
            "Urutan field 27 MT700/MT701 tidak lengkap atau tidak konsisten.",
            code="urutan_mt701_tidak_lengkap",
        )
    return tuple(mt701)


def _check_lc_reference(reference: str, identity: LcIdentity, message_type: str, index: int) -> None:
    if reference != identity.number:
        raise MessageSetError(
            f"Field 23 {message_type} tidak sama dengan field 20 MT700.",
            code="nomor_lc_tidak_cocok",
            extra=_index_extra(index),
        )


def _same_issue_date(header: AmendmentHeader, identity: LcIdentity) -> bool:
    if header.date_of_issue is not None and identity.date_of_issue is not None:
        return header.date_of_issue == identity.date_of_issue
    return header.date_of_issue_raw == identity.date_of_issue_raw


def _mt707_for(amendments: Sequence[Amendment], number: int, sender_reference: str | None) -> int | None:
    candidates = [i for i, a in enumerate(amendments) if a.header.number == number]
    if len(candidates) > 1 and sender_reference is not None:
        narrowed = [i for i in candidates if amendments[i].header.sender_reference == sender_reference]
        candidates = narrowed or candidates
    return candidates[0] if candidates else None


# --- penggabungan MT700/MT701 --------------------------------------------------------


@dataclass(frozen=True)
class MergedField:
    """Field teks bebas hasil penggabungan MT700 + MT701 sesuai urutan field 27."""

    tag: str
    lines: tuple[str, ...] = field(repr=False)
    #: Nomor urut field 27 pesan asal untuk setiap baris (sejajar dengan ``lines``).
    line_origins: tuple[int, ...]

    @property
    def raw(self) -> str:
        return "\n".join(self.lines)

    @property
    def origins(self) -> tuple[int, ...]:
        return tuple(sorted(set(self.line_origins)))


def merge_continuation_fields(
    messages: Sequence[ParsedMessage], tags: Sequence[str] = MERGED_TAGS
) -> dict[str, MergedField]:
    """Gabungkan nilai ``tags`` dari pesan-pesan (MT700 lalu MT701) sesuai urutan field 27.

    Tag yang muncul berulang di satu pesan juga digabung sesuai urutan kemunculannya.
    """
    ordered = sorted(messages, key=lambda m: m.sequence.number if m.sequence else 1)
    merged: dict[str, MergedField] = {}
    for tag in tags:
        lines: list[str] = []
        origins: list[int] = []
        for message in ordered:
            origin = message.sequence.number if message.sequence else 1
            for f in message.get_all(tag):
                lines.extend(f.lines)
                origins.extend([origin] * len(f.lines))
        if lines:
            merged[tag] = MergedField(tag=tag, lines=tuple(lines), line_origins=tuple(origins))
    return merged


@dataclass(frozen=True)
class BaseLc:
    """LC v0 (MT700 + MT701) sebelum amandemen."""

    identity: LcIdentity
    #: Field MT700 ternormalisasi sesuai urutan, kecuali tag di :data:`MERGED_TAGS`.
    fields: tuple[NormalizedField, ...]
    #: 45A/46A/47A/49G/49H hasil penggabungan.
    narrative: dict[str, MergedField]
    applicant: Party | None
    beneficiary: Party | None
    #: Tag tak dikenal per jenis pesan, mis. ``("MT700", "99Z")``.
    unknown_tags: tuple[tuple[str, str], ...]

    def get(self, tag: str) -> NormalizedField | None:
        return next((f for f in self.fields if f.tag == tag), None)


def build_base_lc(bundle: MessageBundle, *, decimal_separator: str = ",") -> BaseLc:
    parts = (bundle.mt700, *bundle.mt701)
    fields = tuple(
        normalize_field(f, decimal_separator=decimal_separator)
        for f in bundle.mt700.fields
        if f.tag not in MERGED_TAGS
    )
    unknown = tuple((m.type, tag) for m in parts for tag in m.unknown_tags)
    return BaseLc(
        identity=bundle.identity,
        fields=fields,
        narrative=merge_continuation_fields(parts),
        applicant=party_from_fields(bundle.mt700.fields, "applicant"),
        beneficiary=party_from_fields(bundle.mt700.fields, "beneficiary"),
        unknown_tags=unknown,
    )
