"""Parser field SWIFT dari baris teks pesan (origin R3).

Bentuk teks di PDF Copy SWIFT BRI: setiap field diawali baris ``NN[A-Z]?: Nama Field`` dan
nilainya ada di baris-baris berikutnya sampai field berikutnya. Struktur baris nilai
dipertahankan apa adanya, karena pemecahan klausul (U6) dan model pihak memakainya.

Baris dianggap awal field jika cocok dengan ``^(\\d{2}[A-Z]?): <nama>`` dan namanya berupa nama
field, bukan nilai: nama mengandung huruf kecil (nilai SWIFT praktis selalu huruf besar), atau
sama dengan nama resmi tag tersebut di katalog. Tag yang tidak ada di katalog jenis pesannya
tetap disimpan dan diberi flag :data:`FLAG_TAG_TIDAK_DIKENAL`. Tag yang berulang dicatat
sesuai urutan kemunculannya.

Modul ini murni dan tidak menulis teks ke log.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

FLAG_TAG_TIDAK_DIKENAL = "tag_tidak_dikenal"
FLAG_NILAI_KOSONG = "nilai_kosong"

FIELD_START_RE = re.compile(r"^(\d{2}[A-Z]?):\s+(\S.*?)\s*$")

_PARTY_SR2026_APPLICANT = {
    "50N": "Applicant Name",
    "50S": "Applicant Address",
    "50T": "Applicant Town/City/State",
    "50P": "Applicant Post Code",
    "50R": "Applicant Country",
}
_PARTY_SR2026_BENEFICIARY = {
    "59N": "Beneficiary Name",
    "59S": "Beneficiary Address",
    "59T": "Beneficiary Town/City/State",
    "59P": "Beneficiary Post Code",
    "59R": "Beneficiary Country",
}
_COMMON_TERMS = {
    "39A": "Percentage Credit Amount Tolerance",
    "39C": "Additional Amounts Covered",
    "41A": "Available With ... By ...",
    "41D": "Available With ... By ...",
    "42C": "Drafts at ...",
    "42A": "Drawee",
    "42D": "Drawee",
    "42M": "Mixed Payment Details",
    "42P": "Negotiation/Deferred Payment Details",
    "43P": "Partial Shipments",
    "43T": "Transhipment",
    "44A": "Place of Taking in Charge/Dispatch from .../Place of Receipt",
    "44E": "Port of Loading/Airport of Departure",
    "44F": "Port of Discharge/Airport of Destination",
    "44B": "Place of Final Destination/For Transportation to .../Place of Delivery",
    "44C": "Latest Date of Shipment",
    "44D": "Shipment Period",
    "44I": "Incoterms",
    "45H": "HS Code",
    "71D": "Charges",
    "48": "Period for Presentation in Days",
    "49": "Confirmation Instructions",
    "58A": "Requested Confirmation Party",
    "58D": "Requested Confirmation Party",
    "53A": "Reimbursing Bank",
    "53B": "Reimbursing Bank",
    "53D": "Reimbursing Bank",
    "78": "Instructions to the Paying/Accepting/Negotiating Bank",
    "78K": "Instructions to the Paying/Accepting/Negotiating Bank",
    "57A": "'Advise Through' Bank",
    "57B": "'Advise Through' Bank",
    "57D": "'Advise Through' Bank",
    "72Z": "Sender to Receiver Information",
}

#: Katalog tag per jenis pesan (Standards MT November 2026, termasuk tag format lama yang
#: masih muncul di sampel seperti 50/59 dan 78). Sumber: guidebook SWIFT 7xx di documents/.
TAG_CATALOG: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {
        "MT700": MappingProxyType(
            {
                "27": "Sequence of Total",
                "40A": "Form of Documentary Credit",
                "20": "Documentary Credit Number",
                "23": "Reference to Pre-Advice",
                "31C": "Date of Issue",
                "40E": "Applicable Rules",
                "31D": "Date and Place of Expiry",
                "51A": "Applicant Bank",
                "51D": "Applicant Bank",
                **_PARTY_SR2026_APPLICANT,
                **_PARTY_SR2026_BENEFICIARY,
                "50": "Applicant",
                "59": "Beneficiary",
                "32B": "Currency Code, Amount",
                **_COMMON_TERMS,
                "45A": "Description of Goods and/or Services",
                "46A": "Documents Required",
                "47A": "Additional Conditions",
                "49G": "Special Payment Conditions for Beneficiary",
                "49H": "Special Payment Conditions for Bank Only",
            }
        ),
        "MT701": MappingProxyType(
            {
                "27": "Sequence of Total",
                "20": "Documentary Credit Number",
                "45A": "Description of Goods and/or Services",
                "46A": "Documents Required",
                "47A": "Additional Conditions",
                "49G": "Special Payment Conditions for Beneficiary",
                "49H": "Special Payment Conditions for Bank Only",
            }
        ),
        "MT707": MappingProxyType(
            {
                "27": "Sequence of Total",
                "20": "Sender's Reference",
                "21": "Receiver's Reference",
                "23": "Issuing Bank's Reference",
                "52A": "Issuing Bank",
                "52D": "Issuing Bank",
                "50B": "Non-Bank Issuer",
                "50E": "Non-Bank Issuer Name",
                "50I": "Non-Bank Issuer Address",
                "50M": "Non-Bank Issuer Town/City/State",
                "50U": "Non-Bank Issuer Post Code",
                "50W": "Non-Bank Issuer Country",
                "31C": "Date of Issue",
                "26E": "Number of Amendment",
                "30": "Date of Amendment",
                "22A": "Purpose of Message",
                "23S": "Cancellation Request",
                "40A": "Form of Documentary Credit",
                "40E": "Applicable Rules",
                "31D": "Date and Place of Expiry",
                # Format MT707 sebelum SR2018; masih diterima supaya tidak dianggap asing.
                "31E": "New Date of Expiry",
                **{tag: f"Changed {name}" for tag, name in _PARTY_SR2026_APPLICANT.items()},
                **_PARTY_SR2026_BENEFICIARY,
                "50": "Changed Applicant Details",
                "59": "Beneficiary",
                "32B": "Increase of Documentary Credit Amount",
                "33B": "Decrease of Documentary Credit Amount",
                **_COMMON_TERMS,
                "45B": "Description of Goods and/or Services",
                "46B": "Documents Required",
                "47B": "Additional Conditions",
                "49M": "Special Payment Conditions for Beneficiary",
                "49N": "Special Payment Conditions for Bank Only",
                "71N": "Amendment Charge Payable By",
            }
        ),
        "MT708": MappingProxyType(
            {
                "27": "Sequence of Total",
                "20": "Sender's Reference",
                "21": "Receiver's Reference",
                "23": "Issuing Bank's Reference",
                "26E": "Number of Amendment",
                "30": "Date of Amendment",
                "45B": "Description of Goods and/or Services",
                "46B": "Documents Required",
                "47B": "Additional Conditions",
                "49M": "Special Payment Conditions for Beneficiary",
                "49N": "Special Payment Conditions for Bank Only",
            }
        ),
    }
)

SUPPORTED_MESSAGE_TYPES = frozenset(TAG_CATALOG)


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


_KNOWN_NAME_KEYS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        tag: frozenset(_name_key(cat[tag]) for cat in TAG_CATALOG.values() if tag in cat)
        for tag in {t for cat in TAG_CATALOG.values() for t in cat}
    }
)


@dataclass(frozen=True)
class SwiftField:
    """Satu field SWIFT: tag, nama dari baris judul, dan baris nilai apa adanya."""

    tag: str
    name: str
    lines: tuple[str, ...] = field(repr=False)  # isi LC: jangan tercetak di repr/log
    #: Urutan field di dalam pesan (0-based).
    order: int
    flags: tuple[str, ...] = ()

    @property
    def raw(self) -> str:
        """Nilai mentah: baris nilai digabung dengan ``\\n``."""
        return "\n".join(self.lines)


def known_tags(message_type: str) -> Mapping[str, str]:
    """Katalog tag → nama resmi untuk satu jenis pesan (kosong jika jenisnya tidak didukung)."""
    return TAG_CATALOG.get(message_type.upper(), MappingProxyType({}))


def is_known_tag(message_type: str, tag: str) -> bool:
    return tag in known_tags(message_type)


def match_field_start(line: str) -> tuple[str, str] | None:
    """``(tag, nama)`` jika baris adalah judul field, selain itu ``None``."""
    match = FIELD_START_RE.match(line)
    if match is None:
        return None
    tag, name = match.group(1), match.group(2)
    if any(ch.islower() for ch in name) or _name_key(name) in _KNOWN_NAME_KEYS.get(tag, frozenset()):
        return tag, name
    return None


@dataclass(frozen=True)
class ParsedFields:
    """Hasil :func:`parse_fields`."""

    fields: tuple[SwiftField, ...]
    #: Baris sebelum judul field pertama (seharusnya kosong setelah pembersihan layout).
    leading_lines: tuple[str, ...] = field(repr=False)


def parse_fields(lines: Iterable[str], message_type: str) -> ParsedFields:
    """Pecah baris pesan menjadi field.

    Baris kosong di awal dan akhir nilai dibuang; baris kosong di tengah nilai dipertahankan.
    """
    catalog = known_tags(message_type)
    leading: list[str] = []
    collected: list[tuple[str, str, list[str]]] = []
    for raw_line in lines:
        line = raw_line.rstrip()
        start = match_field_start(line)
        if start is not None:
            collected.append((start[0], start[1], []))
        elif collected:
            collected[-1][2].append(line)
        else:
            leading.append(line)

    fields: list[SwiftField] = []
    for order, (tag, name, value_lines) in enumerate(collected):
        value = _trim_blank(value_lines)
        flags: list[str] = []
        if tag not in catalog:
            flags.append(FLAG_TAG_TIDAK_DIKENAL)
        if not value:
            flags.append(FLAG_NILAI_KOSONG)
        fields.append(SwiftField(tag=tag, name=name, lines=value, order=order, flags=tuple(flags)))
    return ParsedFields(fields=tuple(fields), leading_lines=_trim_blank(leading))


def _trim_blank(lines: Sequence[str]) -> tuple[str, ...]:
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return tuple(lines[start:end])
