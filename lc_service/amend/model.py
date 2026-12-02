"""Model kandidat LC efektif hasil mesin amandemen (U7), in-memory dan immutable.

U8 menserialisasi model ini menjadi kontrak LC efektif yang ditandatangani. Bentuknya:

- :class:`CandidateSet` — identitas LC, ringkasan setiap amandemen (status, operasi), dan
  daftar :class:`Candidate`.
- :class:`Candidate` — satu kandidat LC efektif: ID, amandemen yang diterapkan/pending/
  dilewati, status ``aktif`` atau ``dibatalkan``, field ternormalisasi
  (:class:`EffectiveField`), pihak kanonik (:class:`EffectiveParty`), klausul
  45A/46A/47A/49G/49H (:class:`EffectiveClause`), tautan 47A → tag (:class:`ClauseLink`),
  flag (:class:`Flag`), dan peringatan sanity (:class:`SanityWarning`).

Setiap nilai membawa provenance (:class:`Provenance`): ``v0``, ``amN``,
``47A:<clause-id>``, atau ``koreksi_manual`` (diisi U8). Nilai yang dibentuk dari beberapa
sumber (misalnya 32B v0 + kenaikan am1) membawa beberapa provenance sesuai urutan.

Teks LC tidak pernah muncul di ``repr`` (``field(repr=False)``) supaya tidak bocor ke log.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from lc_service.clauses import PERLU_REVIEW, Clause
from lc_service.swift import LcIdentity, Party
from lc_service.swift.normalize import NormalizedValue, ValueKind

if TYPE_CHECKING:
    from lc_service.amend.operations import Operation

AmendmentStatus = Literal["accepted", "pending", "rejected"]
AMENDMENT_STATUSES: frozenset[str] = frozenset({"accepted", "pending", "rejected"})

CandidateStatus = Literal["aktif", "dibatalkan"]
STATUS_AKTIF: CandidateStatus = "aktif"
STATUS_DIBATALKAN: CandidateStatus = "dibatalkan"

ClauseState = Literal["aktif", "dihapus"]
ClauseRemoval = Literal["delete", "repall"]

#: Tag yang dipecah menjadi klausul dan bisa diubah lewat /ADD/, /DELETE/, /REPALL/.
CLAUSE_TAGS = ("45A", "46A", "47A", "49G", "49H")

# --- provenance ----------------------------------------------------------------------

ProvenanceKind = Literal["v0", "amandemen", "klausul_47a", "koreksi_manual"]

_PROVENANCE_AM_RE = re.compile(r"^am([1-9]\d*)$")


@dataclass(frozen=True)
class Provenance:
    """Asal-usul satu nilai (origin R10).

    Bentuk teks (:meth:`__str__` / :meth:`parse`): ``v0``, ``am3``, ``47A:v0:47A:4``,
    ``koreksi_manual``. Detail koreksi manual (pengedit, nilai asli) disimpan U8 di kontrak,
    bukan di sini.
    """

    kind: ProvenanceKind
    amendment: int | None = None
    clause_id: str | None = None

    def __post_init__(self) -> None:
        if (self.kind == "amandemen") != (self.amendment is not None):
            raise ValueError("provenance amandemen wajib (dan hanya) membawa nomor amandemen")
        if (self.kind == "klausul_47a") != (self.clause_id is not None):
            raise ValueError("provenance klausul 47A wajib (dan hanya) membawa ID klausul")

    @classmethod
    def v0(cls) -> Provenance:
        return cls("v0")

    @classmethod
    def of_amendment(cls, number: int) -> Provenance:
        return cls("amandemen", amendment=number)

    @classmethod
    def of_clause_47a(cls, clause_id: str) -> Provenance:
        return cls("klausul_47a", clause_id=clause_id)

    @classmethod
    def manual_correction(cls) -> Provenance:
        return cls("koreksi_manual")

    @classmethod
    def parse(cls, text: str) -> Provenance:
        if text == "v0":
            return cls.v0()
        if text == "koreksi_manual":
            return cls.manual_correction()
        if text.startswith("47A:") and len(text) > 4:
            return cls.of_clause_47a(text[4:])
        match = _PROVENANCE_AM_RE.match(text)
        if match:
            return cls.of_amendment(int(match.group(1)))
        raise ValueError("bentuk provenance tidak dikenal")

    def __str__(self) -> str:
        if self.kind == "amandemen":
            return f"am{self.amendment}"
        if self.kind == "klausul_47a":
            return f"47A:{self.clause_id}"
        return self.kind


V0 = Provenance.v0()


def amendment_source(number: int) -> str:
    """Sumber ID klausul dari amandemen ``number``: ``am<N>``."""
    return f"am{number}"


# --- flag dan peringatan ------------------------------------------------------------


@dataclass(frozen=True)
class Flag:
    """Masalah semantik yang tidak ditebak (origin R13, R14, R15).

    ``detail`` hanya berisi teks yang ditulis developer, tidak pernah nilai dari LC.
    ``perlu_review`` False untuk flag informatif (misalnya field baru dari amandemen).
    """

    code: str
    perlu_review: bool = True
    amendment: int | None = None
    tag: str | None = None
    clause_id: str | None = None
    detail: str | None = None


@dataclass(frozen=True)
class SanityWarning:
    """Peringatan sanity check (origin R16); bukan penolakan, bukan flag review."""

    code: str
    tags: tuple[str, ...]
    detail: str


# --- nilai efektif -------------------------------------------------------------------


@dataclass(frozen=True)
class EffectiveField:
    """Field LC efektif (selain pihak dan field naratif) dengan provenance."""

    tag: str
    name: str
    kind: ValueKind
    raw: str = field(repr=False)
    value: NormalizedValue | None = field(repr=False)
    provenance: tuple[Provenance, ...]
    flags: tuple[str, ...] = ()

    @property
    def needs_review(self) -> bool:
        return PERLU_REVIEW in self.flags


@dataclass(frozen=True)
class EffectiveParty:
    """Applicant/beneficiary kanonik dengan provenance."""

    party: Party
    provenance: tuple[Provenance, ...]
    flags: tuple[str, ...] = ()

    @property
    def role(self) -> str:
        return self.party.role

    @property
    def needs_review(self) -> bool:
        return PERLU_REVIEW in self.flags or PERLU_REVIEW in self.party.flags


@dataclass(frozen=True)
class EffectiveClause:
    """Klausul dengan status di kandidat. Klausul yang dihapus tetap ada di daftar."""

    clause: Clause
    provenance: tuple[Provenance, ...]
    state: ClauseState = "aktif"
    #: Nomor amandemen yang menghapus klausul ini (``/DELETE/`` atau ``/REPALL/``).
    removed_by: int | None = None
    removal: ClauseRemoval | None = None
    #: ID klausul lama (dihapus/diganti oleh amandemen yang sama) yang digantikan klausul ini.
    menggantikan: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()

    @property
    def id(self) -> str:
        return self.clause.id

    @property
    def tag(self) -> str:
        return self.clause.tag

    @property
    def body(self) -> str:
        return self.clause.body

    @property
    def active(self) -> bool:
        return self.state == "aktif"

    @property
    def needs_review(self) -> bool:
        return PERLU_REVIEW in self.flags or PERLU_REVIEW in self.clause.flags


@dataclass(frozen=True)
class ClauseLink:
    """Tautan klausul 47A → tag (origin R15), dengan provenance ``47A:<clause-id>``."""

    clause_id: str
    #: Tag yang dirujuk, sesuai pola (mis. ``"59"``, ``"48"``, ``"39A"``).
    tag: str
    pattern_ids: tuple[str, ...]
    #: True jika nilai tag itu sendiri merujuk ke 47A (mis. "ADD SEE 47A").
    referenced_from_tag: bool
    #: True jika tag (atau pihak) itu ada di kandidat.
    target_present: bool

    @property
    def provenance(self) -> Provenance:
        return Provenance.of_clause_47a(self.clause_id)


# --- kandidat ------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """Satu kandidat LC efektif."""

    #: ``k<i>``: i = jumlah amandemen pending yang ikut diterapkan.
    id: str
    #: Label yang bisa dibaca: ``v0`` lalu ``+am<N>`` per amandemen yang diterapkan.
    label: str
    pending_applied: int
    status: CandidateStatus
    #: Nomor amandemen yang diterapkan (accepted + pending prefix), urut 26E.
    applied: tuple[int, ...]
    #: Amandemen pending yang tidak ikut di kandidat ini.
    pending: tuple[int, ...]
    #: Amandemen rejected (dilewati).
    skipped: tuple[int, ...]
    cancelled_by: int | None
    fields: tuple[EffectiveField, ...]
    applicant: EffectiveParty | None
    beneficiary: EffectiveParty | None
    clauses: tuple[EffectiveClause, ...]
    links: tuple[ClauseLink, ...] = ()
    flags: tuple[Flag, ...] = ()
    warnings: tuple[SanityWarning, ...] = ()

    def field(self, tag: str) -> EffectiveField | None:
        return next((f for f in self.fields if f.tag == tag), None)

    def clauses_for(self, tag: str, *, include_removed: bool = False) -> tuple[EffectiveClause, ...]:
        return tuple(c for c in self.clauses if c.tag == tag and (include_removed or c.active))

    def clause(self, clause_id: str) -> EffectiveClause | None:
        return next((c for c in self.clauses if c.id == clause_id), None)

    def links_for(self, tag: str) -> tuple[ClauseLink, ...]:
        return tuple(link for link in self.links if link.tag == tag)

    def flags_with(self, code: str) -> tuple[Flag, ...]:
        return tuple(f for f in self.flags if f.code == code)

    @property
    def active(self) -> bool:
        return self.status == STATUS_AKTIF

    @property
    def needs_review(self) -> bool:
        return (
            any(f.perlu_review for f in self.flags)
            or any(f.needs_review for f in self.fields)
            or any(c.needs_review for c in self.clauses if c.active)
            or any(p is not None and p.needs_review for p in (self.applicant, self.beneficiary))
        )


@dataclass(frozen=True)
class AmendmentRecord:
    """Ringkasan satu amandemen di request: status dari pemanggil dan operasinya."""

    number: int
    #: Posisi MT707 di input (untuk membedakan nomor 26E ganda).
    position: int
    status: AmendmentStatus
    #: Status tidak dikirim pemanggil, sehingga dianggap pending (origin R11).
    status_defaulted: bool
    cancellation: bool
    #: Operasi hasil :func:`lc_service.amend.operations.parse_operations`.
    operations: tuple[Operation, ...] = field(repr=False)
    flags: tuple[Flag, ...] = ()


@dataclass(frozen=True)
class CandidateSet:
    """Hasil mesin amandemen untuk satu request."""

    identity: LcIdentity
    #: Urut 26E (lalu posisi input).
    amendments: tuple[AmendmentRecord, ...]
    #: k+1 kandidat untuk k amandemen pending, urut jumlah pending yang diterapkan.
    candidates: tuple[Candidate, ...]

    @property
    def active_candidates(self) -> tuple[Candidate, ...]:
        return tuple(c for c in self.candidates if c.active)

    def candidate(self, candidate_id: str) -> Candidate | None:
        return next((c for c in self.candidates if c.id == candidate_id), None)
