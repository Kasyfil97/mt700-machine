"""Parser field SWIFT dari baris teks pesan (origin R3).

Bentuk teks di PDF Copy SWIFT BRI: setiap field diawali baris ``NN[A-Z]?: Nama Field`` dan
nilainya ada di baris-baris berikutnya sampai field berikutnya. Struktur baris nilai
dipertahankan apa adanya, karena pemecahan klausul (U6) dan model pihak memakainya.

Baris dianggap awal field jika cocok dengan ``^(\\d{2}[A-Z]?): <nama>`` dan namanya berupa nama
field, bukan nilai: nama mengandung huruf kecil (nilai SWIFT praktis selalu huruf besar), atau
sama dengan nama resmi tag tersebut di katalog tag knowledge base. Tag yang tidak ada di katalog jenis pesannya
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

#: Jenis pesan yang bisa diproses parser/amandemen. Nama resmi tag per jenis pesan tidak ada di
#: kode: katalognya bagian dari knowledge base (``extraction/tag_catalog.yaml``) dan diberikan
#: pemanggil sebagai ``catalog`` (jenis pesan -> {tag: nama resmi}).
SUPPORTED_MESSAGE_TYPES = frozenset({"MT700", "MT701", "MT707", "MT708"})

TagCatalogMap = Mapping[str, Mapping[str, str]]


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def name_keys(catalog: TagCatalogMap) -> Mapping[str, frozenset[str]]:
    """Tag -> kunci nama resmi (dari semua jenis pesan di katalog), untuk mengenali baris judul."""
    keys: dict[str, set[str]] = {}
    for tags in catalog.values():
        for tag, name in tags.items():
            keys.setdefault(tag, set()).add(_name_key(name))
    return MappingProxyType({tag: frozenset(v) for tag, v in keys.items()})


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


def known_tags(catalog: TagCatalogMap, message_type: str) -> Mapping[str, str]:
    """Tag → nama resmi untuk satu jenis pesan (kosong jika jenisnya tidak ada di katalog)."""
    return catalog.get(message_type.upper(), MappingProxyType({}))


def is_known_tag(catalog: TagCatalogMap, message_type: str, tag: str) -> bool:
    return tag in known_tags(catalog, message_type)


def match_field_start(line: str, keys: Mapping[str, frozenset[str]]) -> tuple[str, str] | None:
    """``(tag, nama)`` jika baris adalah judul field, selain itu ``None``.

    ``keys`` adalah hasil :func:`name_keys` dari katalog tag.
    """
    match = FIELD_START_RE.match(line)
    if match is None:
        return None
    tag, name = match.group(1), match.group(2)
    if any(ch.islower() for ch in name) or _name_key(name) in keys.get(tag, frozenset()):
        return tag, name
    return None


@dataclass(frozen=True)
class ParsedFields:
    """Hasil :func:`parse_fields`."""

    fields: tuple[SwiftField, ...]
    #: Baris sebelum judul field pertama (seharusnya kosong setelah pembersihan layout).
    leading_lines: tuple[str, ...] = field(repr=False)


def parse_fields(lines: Iterable[str], message_type: str, catalog: TagCatalogMap) -> ParsedFields:
    """Pecah baris pesan menjadi field.

    Baris kosong di awal dan akhir nilai dibuang; baris kosong di tengah nilai dipertahankan.
    """
    known = known_tags(catalog, message_type)
    keys = name_keys(catalog)
    leading: list[str] = []
    collected: list[tuple[str, str, list[str]]] = []
    for raw_line in lines:
        line = raw_line.rstrip()
        start = match_field_start(line, keys)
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
        if tag not in known:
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
