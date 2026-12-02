"""Mesin amandemen: MT700/MT701 (v0) + MT707 → kandidat LC efektif (origin R8–R14, R46).

Algoritma (lihat diagram "Model kandidat amandemen" di plan):

- Amandemen diurutkan menurut 26E (lalu posisi input untuk nomor ganda).
- Status per nomor amandemen dari pemanggil: ``accepted``, ``pending``, atau ``rejected``.
  Nomor tanpa status dianggap pending (R11). Status untuk nomor yang PDF-nya tidak ada
  ditolak (422).
- Kandidat ke-i = v0 + semua amandemen accepted + i amandemen pending pertama, diterapkan
  ulang dari v0 sesuai urutan 26E, sehingga ada k+1 kandidat untuk k pending (R12).
  Amandemen rejected dilewati. Jumlah pending dibatasi ``max_pending`` (R46, 422).
- Flag (bukan error, R13/R14): accepted setelah pending/rejected yang lebih awal, nomor 26E
  loncat atau ganda, target operasi tidak ada, ``/DELETE/`` tanpa target, perubahan naratif
  72Z, operasi setelah ``CANCEL``, dan klausul 46A baru yang mungkin bertentangan.
- 23S ``CANCEL`` membuat kandidat berstatus ``dibatalkan``; operasi lain di amandemen itu
  dan amandemen setelahnya tidak diterapkan dan diberi flag.
- ``/ADD/`` dan ``/REPALL/`` membuat klausul baru berasal ``am<N>`` (ID
  ``am<N>:<tag LC>:<urutan>``, urutan berlanjut di dalam satu amandemen per tag). Klausul yang
  dihapus ditandai, tidak dibuang. Klausul 46A baru yang jenis dokumennya (judul di awal
  klausul, dicocokkan ke sinonim KB) sama dengan klausul yang dihapus oleh amandemen yang
  sama diberi tautan ``menggantikan``.

Setelah amandemen, setiap kandidat melewati tautan 47A (:mod:`lc_service.amend.crossref`)
dan sanity check (:mod:`lc_service.amend.sanity`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal

from lc_service.amend.crossref import apply_crossref
from lc_service.amend.model import (
    AMENDMENT_STATUSES,
    CLAUSE_TAGS,
    STATUS_AKTIF,
    STATUS_DIBATALKAN,
    V0,
    AmendmentRecord,
    AmendmentStatus,
    Candidate,
    CandidateSet,
    CandidateStatus,
    EffectiveClause,
    EffectiveField,
    EffectiveParty,
    Flag,
    Provenance,
    amendment_source,
)
from lc_service.amend.operations import (
    PARTY_TAGS,
    AdjustAmount,
    CancelCredit,
    ChangeParty,
    ClauseOperation,
    Operation,
    ParsedAmendment,
    ReplaceExpiryDate,
    ReplaceField,
    ReviewOnly,
    option_family,
    parse_operations,
)
from lc_service.amend.sanity import check_sanity
from lc_service.clauses import PERLU_REVIEW, SegmentedField, clause_id, segment_field, segment_merged_field
from lc_service.config import Settings
from lc_service.errors import ServiceError
from lc_service.kb import ExtractionKnowledge
from lc_service.swift import (
    FLAG_TAG_TIDAK_DIKENAL,
    Amount,
    BaseLc,
    Expiry,
    MessageBundle,
    build_base_lc,
)
from lc_service.swift.normalize import FLAG_NORMALISASI_GAGAL

DEFAULT_MAX_PENDING: int = Settings.model_fields["max_pending_amendments"].default

# --- kode flag -----------------------------------------------------------------------

FLAG_DITERIMA_TIDAK_BERURUTAN = "amandemen_diterima_tidak_berurutan"
FLAG_NOMOR_AMANDEMEN_LONCAT = "nomor_amandemen_loncat"
FLAG_NOMOR_AMANDEMEN_GANDA = "nomor_amandemen_ganda"
FLAG_TARGET_OPERASI_TIDAK_ADA = "target_operasi_tidak_ada"
FLAG_TARGET_HAPUS_TIDAK_DITEMUKAN = "target_hapus_tidak_ditemukan"
FLAG_TARGET_HAPUS_GANDA = "target_hapus_ganda"
FLAG_MATA_UANG_BERBEDA = "mata_uang_berbeda"
FLAG_PERUBAHAN_PIHAK_SEBAGIAN = "perubahan_pihak_sebagian"
FLAG_OPERASI_SETELAH_PEMBATALAN = "operasi_setelah_pembatalan"
FLAG_KLAUSUL_MUNGKIN_BERTENTANGAN = "klausul_mungkin_bertentangan"
FLAG_MENGGANTIKAN_AMBIGU = "menggantikan_ambigu"
FLAG_FIELD_DITAMBAH_AMANDEMEN = "field_ditambah_amandemen"
FLAG_AMANDEMEN_TANPA_OPERASI = "amandemen_tanpa_operasi"
#: Prefiks flag field naratif dari pemecah klausul, mis. ``segmentasi:konvensi_campuran``.
SEGMENTATION_FLAG_PREFIX = "segmentasi:"

# Flag di nilai (EffectiveField/EffectiveParty/EffectiveClause)
VALUE_FLAG_DARI_AMANDEMEN_GENERIK = "ganti_generik"

# --- error ---------------------------------------------------------------------------

ERROR_STATUS_TANPA_PDF = "status_amandemen_tanpa_pdf"
ERROR_STATUS_TIDAK_VALID = "status_amandemen_tidak_valid"
ERROR_PENDING_MELEBIHI_BATAS = "amandemen_pending_melebihi_batas"


class AmendmentError(ServiceError):
    """Input amandemen tidak bisa diproses. Seluruh request ditolak (422)."""

    status = 422
    code = "amandemen_tidak_valid"
    title = "Amandemen tidak valid"


# --- API -----------------------------------------------------------------------------


def resolve_statuses(
    statuses: Mapping[int, str] | None, numbers: Sequence[int]
) -> dict[int, tuple[AmendmentStatus, bool]]:
    """Status per nomor amandemen: ``{nomor: (status, defaulted)}``.

    Melempar :class:`AmendmentError` jika status dikirim untuk nomor yang tidak ada di
    request, atau nilainya bukan accepted/pending/rejected.
    """
    known = set(numbers)
    given: dict[int, AmendmentStatus] = {}
    for key, value in (statuses or {}).items():
        if isinstance(key, bool) or not isinstance(key, int):
            raise AmendmentError("Nomor amandemen pada status harus bilangan bulat.", code=ERROR_STATUS_TIDAK_VALID)
        if key not in known:
            raise AmendmentError(
                "Status dikirim untuk nomor amandemen yang PDF MT707-nya tidak ada di request.",
                code=ERROR_STATUS_TANPA_PDF,
                extra={"nomor_amandemen": key},
            )
        if value not in AMENDMENT_STATUSES:
            raise AmendmentError(
                "Status amandemen harus accepted, pending, atau rejected.",
                code=ERROR_STATUS_TIDAK_VALID,
                extra={"nomor_amandemen": key},
            )
        given[key] = value  # type: ignore[assignment]
    return {n: (given[n], False) if n in given else ("pending", True) for n in known}


def build_candidates(
    bundle: MessageBundle,
    statuses: Mapping[int, str] | None = None,
    *,
    knowledge: ExtractionKnowledge,
    max_pending: int = DEFAULT_MAX_PENDING,
    base: BaseLc | None = None,
) -> CandidateSet:
    """Bangun kandidat LC efektif dari himpunan pesan satu request (origin R8–R16)."""
    separator = knowledge.normalization.decimal_separator
    if base is None:
        base = build_base_lc(bundle, decimal_separator=separator)

    indexed = sorted(
        ((pos, parse_operations(a, decimal_separator=separator)) for pos, a in enumerate(bundle.amendments)),
        key=lambda item: (item[1].number, item[0]),
    )
    resolved = resolve_statuses(statuses, [p.number for _, p in indexed])
    records = tuple(
        AmendmentRecord(
            number=parsed.number,
            position=pos,
            status=resolved[parsed.number][0],
            status_defaulted=resolved[parsed.number][1],
            cancellation=parsed.cancellation,
            operations=parsed.operations,
            flags=parsed.flags,
        )
        for pos, parsed in indexed
    )
    parsed_list = [parsed for _, parsed in indexed]

    pending = [i for i, r in enumerate(records) if r.status == "pending"]
    if len(pending) > max_pending:
        raise AmendmentError(
            "Jumlah amandemen pending melewati batas konfigurasi.",
            code=ERROR_PENDING_MELEBIHI_BATAS,
            extra={"jumlah_pending": len(pending), "batas": max_pending},
        )
    accepted = {i for i, r in enumerate(records) if r.status == "accepted"}

    request_flags = _numbering_flags([r.number for r in records]) + _order_flags(records)
    initial = _initial_state(base)

    candidates: list[Candidate] = []
    for k in range(len(pending) + 1):
        included = accepted | set(pending[:k])
        state = initial.copy()
        state.flags[:0] = request_flags
        for i, parsed in enumerate(parsed_list):
            if i in included:
                _apply_amendment(state, parsed, knowledge)
        candidate = Candidate(
            id=f"k{k}",
            label="".join(["v0", *(f"+am{records[i].number}" for i in sorted(included))]),
            pending_applied=k,
            status=state.status,
            applied=tuple(records[i].number for i in sorted(included)),
            pending=tuple(records[i].number for i in pending[k:]),
            skipped=tuple(r.number for r in records if r.status == "rejected"),
            cancelled_by=state.cancelled_by,
            fields=tuple(state.fields),
            applicant=state.applicant,
            beneficiary=state.beneficiary,
            clauses=tuple(state.clauses),
            flags=tuple(dict.fromkeys(state.flags)),
        )
        candidate = apply_crossref(candidate, knowledge)
        candidate = replace(candidate, warnings=check_sanity(candidate))
        candidates.append(candidate)

    return CandidateSet(identity=bundle.identity, amendments=records, candidates=tuple(candidates))


# --- state ---------------------------------------------------------------------------


@dataclass
class _State:
    fields: list[EffectiveField]
    applicant: EffectiveParty | None
    beneficiary: EffectiveParty | None
    clauses: list[EffectiveClause]
    flags: list[Flag]
    status: CandidateStatus = STATUS_AKTIF
    cancelled_by: int | None = None

    def copy(self) -> _State:
        return _State(
            fields=list(self.fields),
            applicant=self.applicant,
            beneficiary=self.beneficiary,
            clauses=list(self.clauses),
            flags=list(self.flags),
            status=self.status,
            cancelled_by=self.cancelled_by,
        )

    def field_index(self, tags: frozenset[str]) -> int | None:
        return next((i for i, f in enumerate(self.fields) if f.tag in tags), None)


@dataclass
class _AmendmentContext:
    number: int
    added: dict[str, list[str]] = field(default_factory=dict)
    removed: dict[str, list[str]] = field(default_factory=dict)
    ordinals: dict[str, int] = field(default_factory=dict)

    @property
    def provenance(self) -> Provenance:
        return Provenance.of_amendment(self.number)

    def next_ordinal(self, tag: str) -> int:
        self.ordinals[tag] = self.ordinals.get(tag, 0) + 1
        return self.ordinals[tag]


def _initial_state(base: BaseLc) -> _State:
    fields = [
        EffectiveField(
            tag=f.tag, name=f.name, kind=f.kind, raw=f.raw, value=f.value, provenance=(V0,), flags=f.flags
        )
        for f in base.fields
        if f.tag not in PARTY_TAGS and f.tag != "27"
    ]
    flags = [
        Flag(FLAG_TAG_TIDAK_DIKENAL, tag=tag, detail=f"Tag tidak dikenal di {mt}.") for mt, tag in base.unknown_tags
    ]
    clauses: list[EffectiveClause] = []
    for tag in CLAUSE_TAGS:
        merged = base.narrative.get(tag)
        if merged is None:
            continue
        segmented = segment_merged_field(merged)
        clauses.extend(EffectiveClause(clause=c, provenance=(V0,)) for c in segmented.clauses)
        flags.extend(_segmentation_flags(segmented, amendment=None))
    return _State(
        fields=fields,
        applicant=EffectiveParty(base.applicant, (V0,)) if base.applicant is not None else None,
        beneficiary=EffectiveParty(base.beneficiary, (V0,)) if base.beneficiary is not None else None,
        clauses=clauses,
        flags=flags,
    )


def _segmentation_flags(segmented: SegmentedField, *, amendment: int | None) -> list[Flag]:
    return [
        Flag(
            SEGMENTATION_FLAG_PREFIX + code,
            perlu_review=segmented.needs_review,
            amendment=amendment,
            tag=segmented.tag,
        )
        for code in segmented.flags
        if code != PERLU_REVIEW
    ]


# --- flag tingkat request ------------------------------------------------------------


def _numbering_flags(numbers: Sequence[int]) -> list[Flag]:
    flags: list[Flag] = []
    if not numbers:
        return flags
    counts: dict[int, int] = {}
    for n in numbers:
        counts[n] = counts.get(n, 0) + 1
    for n in sorted(n for n, c in counts.items() if c > 1):
        flags.append(Flag(FLAG_NOMOR_AMANDEMEN_GANDA, amendment=n, detail="Nomor 26E muncul lebih dari sekali."))
    for n in sorted(set(range(1, max(numbers) + 1)) - set(numbers)):
        flags.append(
            Flag(FLAG_NOMOR_AMANDEMEN_LONCAT, amendment=n, detail="Nomor 26E ini tidak ada di request (loncat).")
        )
    return flags


def _order_flags(records: Sequence[AmendmentRecord]) -> list[Flag]:
    flags: list[Flag] = []
    for r in records:
        if r.status != "accepted":
            continue
        earlier = sorted({e.number for e in records if e.number < r.number and e.status != "accepted"})
        if earlier:
            flags.append(
                Flag(
                    FLAG_DITERIMA_TIDAK_BERURUTAN,
                    amendment=r.number,
                    detail=f"Amandemen accepted setelah amandemen pending/rejected nomor {earlier}.",
                )
            )
    return flags


# --- penerapan -----------------------------------------------------------------------


def _apply_amendment(state: _State, parsed: ParsedAmendment, knowledge: ExtractionKnowledge) -> None:
    number = parsed.number
    state.flags.extend(parsed.flags)
    if state.status == STATUS_DIBATALKAN:
        state.flags.append(
            Flag(
                FLAG_OPERASI_SETELAH_PEMBATALAN,
                amendment=number,
                detail="Amandemen setelah pembatalan (23S CANCEL) tidak diterapkan.",
            )
        )
        return
    if parsed.cancellation:
        state.status = STATUS_DIBATALKAN
        state.cancelled_by = number
        for op in parsed.operations:
            if not isinstance(op, CancelCredit):
                state.flags.append(
                    Flag(
                        FLAG_OPERASI_SETELAH_PEMBATALAN,
                        amendment=number,
                        tag=op.source_tag,
                        detail="Operasi di amandemen pembatalan tidak diterapkan.",
                    )
                )
        return
    if not parsed.operations:
        state.flags.append(Flag(FLAG_AMANDEMEN_TANPA_OPERASI, perlu_review=False, amendment=number))
        return

    ctx = _AmendmentContext(number)
    for op in parsed.operations:
        for code in op.flags:
            state.flags.append(Flag(code, amendment=number, tag=op.source_tag))
        _apply_operation(state, op, ctx)
    _link_replacements(state, ctx, knowledge)


def _apply_operation(state: _State, op: Operation, ctx: _AmendmentContext) -> None:
    if isinstance(op, ReplaceField):
        _replace_field(state, op, ctx)
    elif isinstance(op, ReplaceExpiryDate):
        _replace_expiry_date(state, op, ctx)
    elif isinstance(op, AdjustAmount):
        _adjust_amount(state, op, ctx)
    elif isinstance(op, ChangeParty):
        _change_party(state, op, ctx)
    elif isinstance(op, ClauseOperation):
        _clause_operation(state, op, ctx)
    elif isinstance(op, ReviewOnly):
        state.flags.append(Flag(op.reason, amendment=ctx.number, tag=op.source_tag))
    # CancelCredit ditangani di tingkat amandemen.


def _dedupe(provenance: Sequence[Provenance]) -> tuple[Provenance, ...]:
    return tuple(dict.fromkeys(provenance))


def _with_review(flags: Sequence[str], *extra: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*flags, *extra)))


def _replace_field(state: _State, op: ReplaceField, ctx: _AmendmentContext) -> None:
    family = option_family(op.target)
    index = state.field_index(family)
    normalization_failed = FLAG_NORMALISASI_GAGAL in op.field.flags
    if normalization_failed:
        state.flags.append(Flag(FLAG_NORMALISASI_GAGAL, amendment=ctx.number, tag=op.source_tag))
    review = PERLU_REVIEW if (op.generic or normalization_failed) else None
    value_flags = [f for f in op.field.flags if f != FLAG_TAG_TIDAK_DIKENAL]
    if op.generic:
        value_flags.append(VALUE_FLAG_DARI_AMANDEMEN_GENERIK)
    name = state.fields[index].name if index is not None and state.fields[index].tag == op.target else op.field.name
    new = EffectiveField(
        tag=op.target,
        name=name,
        kind=op.field.kind,
        raw=op.field.raw,
        value=op.field.value,
        provenance=(ctx.provenance,),
        flags=_with_review(value_flags, *([review] if review else [])),
    )
    if index is None:
        state.fields.append(new)
        state.flags.append(
            Flag(FLAG_FIELD_DITAMBAH_AMANDEMEN, perlu_review=False, amendment=ctx.number, tag=op.target)
        )
        return
    state.fields[index] = new
    state.fields[:] = [f for i, f in enumerate(state.fields) if i == index or f.tag not in family]


def _target_missing(state: _State, ctx: _AmendmentContext, tag: str, detail: str) -> None:
    state.flags.append(Flag(FLAG_TARGET_OPERASI_TIDAK_ADA, amendment=ctx.number, tag=tag, detail=detail))


def _replace_expiry_date(state: _State, op: ReplaceExpiryDate, ctx: _AmendmentContext) -> None:
    index = state.field_index(frozenset({"31D"}))
    old = state.fields[index] if index is not None else None
    if old is None or not isinstance(old.value, Expiry):
        _target_missing(
            state, ctx, "31D", "31E tidak bisa diterapkan: 31D tidak ada atau tidak ternormalisasi."
        )
        return
    if op.date is None:
        return  # flag normalisasi sudah dicatat dari op.flags
    value = Expiry(date=op.date, place=old.value.place)
    assert index is not None
    state.fields[index] = replace(
        old,
        raw=f"{op.raw}{old.value.place}",
        value=value,
        provenance=_dedupe((*old.provenance, ctx.provenance)),
    )


def _format_amount(amount: Amount, separator: str = ",") -> str:
    text = format(amount.value, "f")
    return f"{amount.currency}{text.replace('.', separator)}"


def _adjust_amount(state: _State, op: AdjustAmount, ctx: _AmendmentContext) -> None:
    index = state.field_index(frozenset({"32B"}))
    old = state.fields[index] if index is not None else None
    if old is None or not isinstance(old.value, Amount):
        _target_missing(
            state, ctx, "32B", "Kenaikan/penurunan nilai tidak bisa diterapkan: 32B tidak ada atau tidak ternormalisasi."
        )
        return
    if op.amount is None:
        return  # flag normalisasi sudah dicatat dari op.flags
    if op.amount.currency != old.value.currency:
        state.flags.append(
            Flag(
                FLAG_MATA_UANG_BERBEDA,
                amendment=ctx.number,
                tag=op.source_tag,
                detail="Mata uang amandemen berbeda dari 32B LC; tidak diterapkan.",
            )
        )
        return
    delta = op.amount.value if op.direction == "tambah" else -op.amount.value
    new_value = Amount(currency=old.value.currency, value=(old.value.value + delta).quantize(Decimal("0.01")))
    assert index is not None
    state.fields[index] = replace(
        old,
        raw=_format_amount(new_value),
        value=new_value,
        provenance=_dedupe((*old.provenance, ctx.provenance)),
    )


_SUFFIX_ATTR = {"N": "name", "S": "address_lines", "T": "town", "P": "post_code", "R": "country"}


def _change_party(state: _State, op: ChangeParty, ctx: _AmendmentContext) -> None:
    old = state.applicant if op.role == "applicant" else state.beneficiary
    if not op.partial:
        new = EffectiveParty(op.party, (ctx.provenance,))
    elif old is None:
        _target_missing(state, ctx, op.source_tag, "Perubahan sebagian pihak tanpa pihak di LC.")
        new = EffectiveParty(op.party, (ctx.provenance,), flags=(PERLU_REVIEW,))
    else:
        changes = {_SUFFIX_ATTR[t[-1]]: getattr(op.party, _SUFFIX_ATTR[t[-1]]) for t in op.source_tags}
        merged = replace(
            old.party,
            format="sr2026",
            source_tags=tuple(dict.fromkeys((*old.party.source_tags, *op.source_tags))),
            flags=(),
            **changes,
        )
        state.flags.append(
            Flag(
                FLAG_PERUBAHAN_PIHAK_SEBAGIAN,
                amendment=ctx.number,
                tag=op.source_tag,
                detail="Amandemen hanya mengubah sebagian komponen pihak; komponen lain dari nilai sebelumnya.",
            )
        )
        new = EffectiveParty(merged, _dedupe((*old.provenance, ctx.provenance)), flags=(PERLU_REVIEW,))
    if op.role == "applicant":
        state.applicant = new
    else:
        state.beneficiary = new


# --- operasi klausul -----------------------------------------------------------------


def _clause_operation(state: _State, op: ClauseOperation, ctx: _AmendmentContext) -> None:
    if not op.lines:
        return  # flag operand_kosong sudah dicatat dari op.flags
    if op.code == "DELETE":
        _delete_clauses(state, op, ctx)
        return
    if op.code == "REPALL":
        for i, c in enumerate(state.clauses):
            if c.tag == op.target and c.active:
                state.clauses[i] = replace(c, state="dihapus", removed_by=ctx.number, removal="repall")
                ctx.removed.setdefault(op.target, []).append(c.id)
    _add_clauses(state, op, ctx)


def _add_clauses(state: _State, op: ClauseOperation, ctx: _AmendmentContext) -> None:
    source = amendment_source(ctx.number)
    segmented = segment_field(
        op.lines, tag=op.target, source=source, line_origins=op.line_origins or None, heuristic=False
    )
    for c in segmented.clauses:
        ordinal = ctx.next_ordinal(op.target)
        renumbered = replace(c, id=clause_id(source, op.target, ordinal), ordinal=ordinal)
        state.clauses.append(EffectiveClause(clause=renumbered, provenance=(ctx.provenance,)))
        ctx.added.setdefault(op.target, []).append(renumbered.id)
    state.flags.extend(_segmentation_flags(segmented, amendment=ctx.number))


_PLUS_RE = re.compile(r"\+")
_MARKER_RE = re.compile(r"^\s*\+?\s*\d{1,3}[./)](?![\d/.)])\s*")
_TRAILING_RE = re.compile(r"[\s.;,]+$")


def _norm(text: str) -> str:
    compact = " ".join(_PLUS_RE.sub(" ", text).split()).upper()
    return _TRAILING_RE.sub("", compact)


def match_keys(text: str) -> frozenset[str]:
    """Bentuk pembanding teks klausul untuk ``/DELETE/``.

    Spasi dan pergantian baris dirapatkan, huruf besar, ``+`` dibuang, penanda butir di awal
    (``1.``, ``1/``, ``+1.``) opsional, dan tanda baca di akhir diabaikan.
    """
    keys = {_norm(text), _norm(_MARKER_RE.sub("", text, count=1))}
    keys.discard("")
    return frozenset(keys)


def _clause_keys(c: EffectiveClause) -> frozenset[str]:
    return match_keys(c.clause.text) | match_keys(c.body)


def _delete_clauses(state: _State, op: ClauseOperation, ctx: _AmendmentContext) -> None:
    active = [(i, c) for i, c in enumerate(state.clauses) if c.tag == op.target and c.active]
    keys = match_keys("\n".join(op.lines))
    hits = [i for i, c in active if _clause_keys(c) & keys]
    if len(hits) > 1:
        state.flags.append(
            Flag(
                FLAG_TARGET_HAPUS_GANDA,
                amendment=ctx.number,
                tag=op.target,
                detail="Teks /DELETE/ cocok dengan lebih dari satu klausul; tidak diterapkan.",
            )
        )
        return
    if not hits:
        hits = _match_multi(active, op)
    if not hits:
        state.flags.append(
            Flag(
                FLAG_TARGET_HAPUS_TIDAK_DITEMUKAN,
                amendment=ctx.number,
                tag=op.target,
                detail="Teks /DELETE/ tidak ditemukan di klausul aktif; tidak diterapkan.",
            )
        )
        return
    for i in hits:
        c = state.clauses[i]
        state.clauses[i] = replace(c, state="dihapus", removed_by=ctx.number, removal="delete")
        ctx.removed.setdefault(op.target, []).append(c.id)


def _match_multi(active: Sequence[tuple[int, EffectiveClause]], op: ClauseOperation) -> list[int]:
    """Operand ``/DELETE/`` yang memuat beberapa klausul sekaligus: semua harus cocok tepat satu."""
    parts = segment_field(op.lines, tag=op.target, source="hapus", heuristic=False).clauses
    if len(parts) < 2:
        return []
    chosen: list[int] = []
    for part in parts:
        keys = match_keys(part.text) | match_keys(part.body)
        hits = [i for i, c in active if i not in chosen and _clause_keys(c) & keys]
        if len(hits) != 1:
            return []
        chosen.append(hits[0])
    return chosen


# --- tautan menggantikan -------------------------------------------------------------

_TITLE_WINDOW = 80


def leading_document_type(text: str, knowledge: ExtractionKnowledge) -> str | None:
    """Jenis dokumen dari judul di awal klausul 46A (sinonim KB), atau ``None``.

    Sinonim yang muncul paling awal di jendela awal klausul menang; jika posisinya sama,
    sinonim terpanjang menang. Pemetaan lengkap tetap tugas U10; ini hanya untuk tautan
    ``menggantikan``.
    """
    normalized = knowledge.normalization.apply(_MARKER_RE.sub("", text.lstrip("+ "), count=1))[:_TITLE_WINDOW]
    best: tuple[int, int, str] | None = None
    for entry in knowledge.synonyms.synonyms:
        for title in entry.titles:
            match = re.search(rf"(?<![A-Z0-9]){re.escape(title.upper())}(?![A-Z0-9])", normalized)
            if match is None:
                continue
            key = (match.start(), -len(title), entry.document_type)
            if best is None or key < best:
                best = key
    return best[2] if best is not None else None


def _link_replacements(state: _State, ctx: _AmendmentContext, knowledge: ExtractionKnowledge) -> None:
    added = ctx.added.get("46A", [])
    if not added:
        return
    by_id = {c.id: i for i, c in enumerate(state.clauses)}
    removed = ctx.removed.get("46A", [])
    removed_types = {cid: leading_document_type(state.clauses[by_id[cid]].body, knowledge) for cid in removed}
    added_set = set(added)
    for cid in added:
        index = by_id[cid]
        new = state.clauses[index]
        doc_type = leading_document_type(new.body, knowledge)
        if doc_type is None:
            continue
        replaced = tuple(old for old, t in removed_types.items() if t == doc_type)
        if replaced:
            flags = new.flags
            if len(replaced) > 1:
                flags = _with_review(flags, PERLU_REVIEW)
                state.flags.append(Flag(FLAG_MENGGANTIKAN_AMBIGU, amendment=ctx.number, tag="46A", clause_id=cid))
            state.clauses[index] = replace(new, menggantikan=replaced, flags=flags)
            continue
        conflicts = [
            c.id
            for c in state.clauses
            if c.tag == "46A"
            and c.active
            and c.id not in added_set
            and leading_document_type(c.body, knowledge) == doc_type
        ]
        if conflicts:
            state.clauses[index] = replace(new, flags=_with_review(new.flags, PERLU_REVIEW))
            state.flags.append(
                Flag(
                    FLAG_KLAUSUL_MUNGKIN_BERTENTANGAN,
                    amendment=ctx.number,
                    tag="46A",
                    clause_id=cid,
                    detail=f"Klausul 46A baru berjenis dokumen sama dengan klausul aktif {conflicts}.",
                )
            )


__all__ = [
    "DEFAULT_MAX_PENDING",
    "ERROR_PENDING_MELEBIHI_BATAS",
    "ERROR_STATUS_TANPA_PDF",
    "ERROR_STATUS_TIDAK_VALID",
    "FLAG_AMANDEMEN_TANPA_OPERASI",
    "FLAG_DITERIMA_TIDAK_BERURUTAN",
    "FLAG_FIELD_DITAMBAH_AMANDEMEN",
    "FLAG_KLAUSUL_MUNGKIN_BERTENTANGAN",
    "FLAG_MATA_UANG_BERBEDA",
    "FLAG_MENGGANTIKAN_AMBIGU",
    "FLAG_NOMOR_AMANDEMEN_GANDA",
    "FLAG_NOMOR_AMANDEMEN_LONCAT",
    "FLAG_OPERASI_SETELAH_PEMBATALAN",
    "FLAG_PERUBAHAN_PIHAK_SEBAGIAN",
    "FLAG_TARGET_HAPUS_GANDA",
    "FLAG_TARGET_HAPUS_TIDAK_DITEMUKAN",
    "FLAG_TARGET_OPERASI_TIDAK_ADA",
    "SEGMENTATION_FLAG_PREFIX",
    "AmendmentError",
    "build_candidates",
    "leading_document_type",
    "match_keys",
    "resolve_statuses",
]

