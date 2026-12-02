"""Model pihak kanonik untuk applicant dan beneficiary (origin R4).

Dua bentuk sumber:

- **Format lama** (50, 59): baris pertama nama, sisanya alamat. Baris akun ``/…`` di awal 59
  disimpan terpisah. Teks rujukan seperti "ADD SEE 47A" dibiarkan apa adanya; penautan ke 47A
  adalah tugas U7. Kota, kode pos, dan negara tidak diisi karena tidak terstruktur.
- **SR2026** (50N/50S/50T/50P/50R, 59N/59S/59T/59P/59R): setiap bagian diambil dari tag-nya.

:meth:`Party.comparable_text` memberi bentuk teks seragam supaya kedua format bisa
dibandingkan.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from lc_service.swift.fields import SwiftField

Role = Literal["applicant", "beneficiary"]
PartyFormat = Literal["lama", "sr2026"]

FLAG_FORMAT_PIHAK_GANDA = "format_pihak_ganda"
FLAG_PIHAK_TIDAK_LENGKAP = "pihak_tidak_lengkap"

_ROLE_PREFIX: dict[Role, str] = {"applicant": "50", "beneficiary": "59"}
_SR2026_MANDATORY = ("N", "S", "T", "R")
_SR2026_SUFFIXES = ("N", "S", "T", "P", "R")


@dataclass(frozen=True)
class Party:
    role: Role
    format: PartyFormat
    name: str = field(repr=False)
    address_lines: tuple[str, ...] = field(repr=False)
    town: str | None = field(default=None, repr=False)
    post_code: str | None = field(default=None, repr=False)
    country: str | None = field(default=None, repr=False)
    #: Nomor akun ``/34x`` di baris pertama field 59 format lama.
    account: str | None = field(default=None, repr=False)
    source_tags: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()

    def comparable_text(self) -> str:
        """Nama dan alamat lengkap dalam satu baris huruf besar dengan spasi dirapatkan."""
        parts = [self.name, *self.address_lines, self.town or "", self.post_code or "", self.country or ""]
        return " ".join(" ".join(parts).upper().split())


def party_from_fields(fields: Sequence[SwiftField], role: Role) -> Party | None:
    """Bangun pihak dari field sebuah pesan; ``None`` jika tidak ada field pihak sama sekali.

    Jika format lama dan SR2026 sama-sama ada, SR2026 dipakai dan pihak diberi flag
    :data:`FLAG_FORMAT_PIHAK_GANDA`.
    """
    prefix = _ROLE_PREFIX[role]
    by_tag = {f.tag: f for f in fields}
    sr_tags = [prefix + suffix for suffix in _SR2026_SUFFIXES if prefix + suffix in by_tag]
    legacy = by_tag.get(prefix)

    if sr_tags:
        party = _from_sr2026(by_tag, prefix, role)
        if legacy is not None:
            party = _with_flag(party, FLAG_FORMAT_PIHAK_GANDA)
        return party
    if legacy is not None:
        return _from_legacy(legacy, role)
    return None


def _from_legacy(source: SwiftField, role: Role) -> Party:
    lines = [line.strip() for line in source.lines if line.strip()]
    account = None
    if role == "beneficiary" and lines and lines[0].startswith("/"):
        account = lines.pop(0)[1:].strip() or None
    flags: tuple[str, ...] = () if lines else (FLAG_PIHAK_TIDAK_LENGKAP,)
    return Party(
        role=role,
        format="lama",
        name=lines[0] if lines else "",
        address_lines=tuple(lines[1:]),
        account=account,
        source_tags=(source.tag,),
        flags=flags,
    )


def _from_sr2026(by_tag: dict[str, SwiftField], prefix: str, role: Role) -> Party:
    def lines_of(suffix: str) -> list[str]:
        f = by_tag.get(prefix + suffix)
        return [line.strip() for line in f.lines if line.strip()] if f is not None else []

    def single(suffix: str) -> str | None:
        return " ".join(lines_of(suffix)) or None

    missing = [s for s in _SR2026_MANDATORY if not lines_of(s)]
    return Party(
        role=role,
        format="sr2026",
        name=" ".join(lines_of("N")),
        address_lines=tuple(lines_of("S")),
        town=single("T"),
        post_code=single("P"),
        country=single("R"),
        source_tags=tuple(prefix + s for s in _SR2026_SUFFIXES if prefix + s in by_tag),
        flags=(FLAG_PIHAK_TIDAK_LENGKAP,) if missing else (),
    )


def _with_flag(party: Party, flag: str) -> Party:
    return replace(party, flags=(*party.flags, flag))
