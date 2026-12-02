"""Kontrak LC efektif: skema serah terima Tahap 1 → Tahap 2 (origin R10, R37, R38, R41).

Kontrak adalah bentuk JSON berversi (``schema_version``) dari
:class:`lc_service.amend.CandidateSet`, ditambah cap Tahap 1 (versi parser, versi dan hash
knowledge ekstraksi), hash input, entri ``koreksi_manual`` opsional, dan tanda tangan HMAC
(:mod:`lc_service.contract.signing`). Tahap 2 berjalan dari kontrak ini saja.

Bentuk JSON (ringkas)::

    {
      "schema_version": "effective_lc/1",
      "identity": {"number", "date_of_issue", "date_of_issue_raw", "applicable_rules"},
      "input_sha256": "<hex64>",
      "stamps": {"parser_version", "extraction_kb": {"version", "content_sha256"}},
      "amendments": [{"number", "position", "status", "status_defaulted", "cancellation",
                      "operations": [{"seq", "kind", "source_tag", "target", "code",
                                      "direction", "partial", "reason", "flags"}],
                      "flags": [Flag]}],
      "flags": [Flag],                        # flag yang berlaku untuk SEMUA kandidat
      "candidates": [{
        "id": "k0", "label": "v0+am1", "pending_applied", "status", "applied", "pending",
        "skipped", "cancelled_by",
        "fields": [{"tag", "name", "kind", "raw", "value", "provenance": ["v0", "am1"],
                    "flags"}],
        "applicant" | "beneficiary": {"party": {...}, "provenance", "flags"} | null,
        "clauses": [{"id", "source", "tag", "ordinal", "marker", "number", "lines", "body",
                     "origins", "segment_flags", "provenance", "state", "removed_by",
                     "removal", "menggantikan", "flags"}],
        "links": [{"clause_id", "tag", "pattern_ids", "referenced_from_tag",
                   "target_present"}],
        "flags": [Flag],                      # khusus kandidat ini
        "warnings": [{"code", "tags", "detail"}]
      }],
      "koreksi_manual": [{"path", "editor", "timestamp", "original"}],
      "signature": {"kid", "alg": "HMAC-SHA256", "mac": "<hex64>"} | null
    }

Nilai field bertipe sesuai ``kind`` (union terdiskriminasi): ``tanggal`` → ``"YYYY-MM-DD"``,
``jumlah`` → ``{"currency", "value": "<desimal>"}``, ``kedaluwarsa`` → ``{"date", "place"}``,
``toleransi`` → ``{"plus", "minus"}``, ``periode_presentasi`` → ``{"days", "narrative"}``,
``urutan`` → ``{"number", "total"}``, ``bilangan`` → int, ``teks`` → string, gagal
normalisasi → ``null``. Desimal selalu ditulis sebagai string titik tetap
(``format(d, "f")``) dan tanggal ISO, sehingga bentuk JSON stabil untuk penandatanganan.

Semua model frozen, ``extra="forbid"``, dan dibatasi ukurannya. Versi skema yang tidak dikenal
ditolak dengan :class:`UnknownSchemaVersionError` (422).

``koreksi_manual``: setiap entri menunjuk (JSON Pointer terbatas) ke nilai di dalam field,
pihak, atau klausul sebuah kandidat, dan menyimpan klaim pengedit, waktu, dan nilai semula
(JSON apa adanya). Pemilik nilai yang dikoreksi wajib membawa provenance ``koreksi_manual``.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    PlainSerializer,
    PlainValidator,
    StrictBool,
    StrictInt,
    StrictStr,
    StringConstraints,
    ValidationError,
    WithJsonSchema,
    field_validator,
    model_validator,
)

from lc_service import __version__ as PARSER_VERSION
from lc_service.amend.model import (
    AmendmentRecord,
    Candidate,
    CandidateSet,
    ClauseLink,
    EffectiveClause,
    EffectiveField,
    EffectiveParty,
    Flag,
    Provenance,
    SanityWarning,
)
from lc_service.amend.operations import (
    AdjustAmount,
    CancelCredit,
    ChangeParty,
    ClauseOperation,
    Operation,
    ReplaceExpiryDate,
    ReplaceField,
    ReviewOnly,
)
from lc_service.clauses import Clause
from lc_service.errors import ServiceError, safe_loc
from lc_service.kb import ExtractionKnowledge
from lc_service.swift import LcIdentity, Party
from lc_service.swift.normalize import (
    Amount,
    Expiry,
    NormalizedValue,
    PresentationPeriod,
    SequenceOfTotal,
    Tolerance,
)

SCHEMA_VERSION = "effective_lc/1"
SUPPORTED_SCHEMA_VERSIONS: frozenset[str] = frozenset({SCHEMA_VERSION})
SIGNATURE_ALG = "HMAC-SHA256"

#: Provenance yang wajib dibawa nilai hasil koreksi manual.
KOREKSI_MANUAL = "koreksi_manual"

ERROR_KONTRAK_TIDAK_VALID = "kontrak_tidak_valid"
ERROR_VERSI_SKEMA_TIDAK_DIKENAL = "versi_skema_tidak_dikenal"

# --- batas ukuran --------------------------------------------------------------------

MAX_CANDIDATES = 32
MAX_AMENDMENTS = 100
MAX_OPERATIONS = 500
MAX_FIELDS = 300
MAX_CLAUSES = 2_000
MAX_CLAUSE_LINES = 1_000
MAX_LINKS = 2_000
MAX_FLAGS = 1_000
MAX_WARNINGS = 200
MAX_CODES = 32
MAX_PROVENANCE = 64
MAX_PARTY_LINES = 50
MAX_CORRECTIONS = 500
MAX_TEXT = 100_000
MAX_LINE = 2_000
MAX_SHORT = 256
MAX_DETAIL = 500
MAX_ORIGINAL_JSON = 200_000

# --- tipe dasar ----------------------------------------------------------------------

Text = Annotated[StrictStr, StringConstraints(max_length=MAX_TEXT)]
Line = Annotated[StrictStr, StringConstraints(max_length=MAX_LINE)]
Short = Annotated[StrictStr, StringConstraints(max_length=MAX_SHORT)]
Detail = Annotated[StrictStr, StringConstraints(max_length=MAX_DETAIL)]
Tag = Annotated[StrictStr, StringConstraints(pattern=r"^\d{2}[A-Z]?$")]
Code = Annotated[StrictStr, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_:.\-]*$", max_length=96)]
Identifier = Annotated[StrictStr, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:\-]*$", max_length=96)]
ClauseSource = Annotated[StrictStr, StringConstraints(pattern=r"^(?:v0|am[1-9]\d{0,3})$")]
CandidateId = Annotated[StrictStr, StringConstraints(pattern=r"^k\d{1,3}$")]
Sha256Hex = Annotated[StrictStr, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
KeyId = Annotated[StrictStr, StringConstraints(pattern=r"^[A-Za-z0-9._-]+$", min_length=1, max_length=64)]
VersionStr = Annotated[StrictStr, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._+\-]*$", max_length=64)]
AmendmentNumber = Annotated[StrictInt, Field(ge=0, le=9_999)]
Count = Annotated[StrictInt, Field(ge=0, le=100_000)]
Codes = Annotated[tuple[Code, ...], Field(max_length=MAX_CODES)]
Numbers = Annotated[tuple[AmendmentNumber, ...], Field(max_length=MAX_AMENDMENTS)]

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DECIMAL_RE = re.compile(r"^-?\d{1,24}(?:\.\d{1,15})?$")


def _validate_date(value: object) -> dt.date:
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value
    if isinstance(value, str) and _DATE_RE.match(value):
        try:
            return dt.date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("tanggal harus berbentuk YYYY-MM-DD")


def format_decimal(value: Decimal) -> str:
    """Bentuk kanonik desimal: titik tetap tanpa eksponen, digit pecahan dipertahankan."""
    return format(value, "f")


def _validate_decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("desimal harus berhingga")
        text = format_decimal(value)
    elif isinstance(value, str):
        text = value
    else:
        raise ValueError("desimal harus ditulis sebagai string")
    if not _DECIMAL_RE.match(text):
        raise ValueError("desimal harus berbentuk titik tetap, mis. 1234.50")
    try:
        return Decimal(text)
    except InvalidOperation:  # pragma: no cover - sudah dicegah regex
        raise ValueError("desimal tidak valid") from None


#: Tanggal: hanya ``YYYY-MM-DD`` (atau ``date``), diserialisasi ISO.
CanonicalDate = Annotated[
    dt.date,
    PlainValidator(_validate_date),
    PlainSerializer(lambda d: d.isoformat(), return_type=str),
    WithJsonSchema({"type": "string", "format": "date"}),
]
#: Desimal: string titik tetap (bukan float), diserialisasi dengan :func:`format_decimal`.
CanonicalDecimal = Annotated[
    Decimal,
    PlainValidator(_validate_decimal),
    PlainSerializer(format_decimal, return_type=str),
    WithJsonSchema({"type": "string", "pattern": _DECIMAL_RE.pattern}),
]


def _check_provenance(text: str) -> str:
    try:
        parsed = Provenance.parse(text)
    except ValueError:
        raise ValueError("provenance tidak dikenal") from None
    if str(parsed) != text:
        raise ValueError("provenance tidak kanonik")
    return text


ProvenanceText = Annotated[StrictStr, StringConstraints(max_length=128)]
ProvenanceChain = Annotated[tuple[ProvenanceText, ...], Field(min_length=1, max_length=MAX_PROVENANCE)]


class ContractModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _WithProvenance(ContractModel):
    provenance: ProvenanceChain

    @field_validator("provenance")
    @classmethod
    def _valid_provenance(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_check_provenance(p) for p in value)

    @property
    def provenance_chain(self) -> tuple[Provenance, ...]:
        return tuple(Provenance.parse(p) for p in self.provenance)

    @property
    def manually_corrected(self) -> bool:
        return KOREKSI_MANUAL in self.provenance


# --- identitas dan cap ---------------------------------------------------------------


class ContractIdentity(ContractModel):
    """Identitas LC dari MT700: field 20, 31C, 40E."""

    number: Annotated[StrictStr, StringConstraints(min_length=1, max_length=64)]
    date_of_issue: CanonicalDate | None
    date_of_issue_raw: Annotated[StrictStr, StringConstraints(max_length=32)] | None
    applicable_rules: Short | None

    @classmethod
    def from_domain(cls, identity: LcIdentity) -> Self:
        return cls(
            number=identity.number,
            date_of_issue=identity.date_of_issue,
            date_of_issue_raw=identity.date_of_issue_raw,
            applicable_rules=identity.applicable_rules,
        )

    def to_domain(self) -> LcIdentity:
        return LcIdentity(
            number=self.number,
            date_of_issue=self.date_of_issue,
            date_of_issue_raw=self.date_of_issue_raw,
            applicable_rules=self.applicable_rules,
        )


class ExtractionKbStamp(ContractModel):
    version: VersionStr
    content_sha256: Sha256Hex


class ContractStamps(ContractModel):
    """Cap Tahap 1 (origin R41): versi parser dan versi + hash knowledge ekstraksi."""

    parser_version: VersionStr
    extraction_kb: ExtractionKbStamp

    @classmethod
    def from_knowledge(cls, knowledge: ExtractionKnowledge, *, parser_version: str = PARSER_VERSION) -> Self:
        stamp = knowledge.stamp
        return cls(
            parser_version=parser_version,
            extraction_kb=ExtractionKbStamp(version=stamp.version, content_sha256=stamp.content_sha256),
        )


class Signature(ContractModel):
    kid: KeyId
    alg: Literal["HMAC-SHA256"] = SIGNATURE_ALG
    mac: Sha256Hex


# --- flag, peringatan, tautan --------------------------------------------------------


class ContractFlag(ContractModel):
    code: Code
    perlu_review: StrictBool = True
    amendment: AmendmentNumber | None = None
    tag: Tag | None = None
    clause_id: Identifier | None = None
    detail: Detail | None = None

    @classmethod
    def from_domain(cls, flag: Flag) -> Self:
        return cls(
            code=flag.code,
            perlu_review=flag.perlu_review,
            amendment=flag.amendment,
            tag=flag.tag,
            clause_id=flag.clause_id,
            detail=flag.detail,
        )

    def to_domain(self) -> Flag:
        return Flag(
            code=self.code,
            perlu_review=self.perlu_review,
            amendment=self.amendment,
            tag=self.tag,
            clause_id=self.clause_id,
            detail=self.detail,
        )


FlagList = Annotated[tuple[ContractFlag, ...], Field(max_length=MAX_FLAGS)]


class ContractWarning(ContractModel):
    code: Code
    tags: Annotated[tuple[Tag, ...], Field(max_length=16)]
    detail: Detail

    @classmethod
    def from_domain(cls, warning: SanityWarning) -> Self:
        return cls(code=warning.code, tags=warning.tags, detail=warning.detail)

    def to_domain(self) -> SanityWarning:
        return SanityWarning(code=self.code, tags=self.tags, detail=self.detail)


class ContractLink(ContractModel):
    clause_id: Identifier
    tag: Tag
    pattern_ids: Annotated[tuple[Identifier, ...], Field(max_length=MAX_CODES)]
    referenced_from_tag: StrictBool
    target_present: StrictBool

    @classmethod
    def from_domain(cls, link: ClauseLink) -> Self:
        return cls(
            clause_id=link.clause_id,
            tag=link.tag,
            pattern_ids=link.pattern_ids,
            referenced_from_tag=link.referenced_from_tag,
            target_present=link.target_present,
        )

    def to_domain(self) -> ClauseLink:
        return ClauseLink(
            clause_id=self.clause_id,
            tag=self.tag,
            pattern_ids=self.pattern_ids,
            referenced_from_tag=self.referenced_from_tag,
            target_present=self.target_present,
        )

    @property
    def provenance(self) -> Provenance:
        return Provenance.of_clause_47a(self.clause_id)


# --- nilai bertipe -------------------------------------------------------------------


class AmountValue(ContractModel):
    currency: Annotated[StrictStr, StringConstraints(pattern=r"^[A-Z]{3}$")]
    value: CanonicalDecimal

    def to_domain(self) -> Amount:
        return Amount(currency=self.currency, value=self.value)


class ExpiryValue(ContractModel):
    date: CanonicalDate
    place: Text

    def to_domain(self) -> Expiry:
        return Expiry(date=self.date, place=self.place)


class ToleranceValue(ContractModel):
    plus: Annotated[StrictInt, Field(ge=0, le=999)]
    minus: Annotated[StrictInt, Field(ge=0, le=999)]

    def to_domain(self) -> Tolerance:
        return Tolerance(plus=self.plus, minus=self.minus)


class PresentationPeriodValue(ContractModel):
    days: Annotated[StrictInt, Field(ge=0, le=9_999)]
    narrative: Text | None

    def to_domain(self) -> PresentationPeriod:
        return PresentationPeriod(days=self.days, narrative=self.narrative)


class SequenceValue(ContractModel):
    number: Annotated[StrictInt, Field(ge=1, le=999)]
    total: Annotated[StrictInt, Field(ge=1, le=999)]

    def to_domain(self) -> SequenceOfTotal:
        return SequenceOfTotal(number=self.number, total=self.total)


class _FieldBase(_WithProvenance):
    tag: Tag
    name: Short
    raw: Text
    flags: Codes = ()

    def typed_value(self) -> NormalizedValue | None:
        """Nilai ternormalisasi sebagai tipe domain (``date``, :class:`Amount`, …)."""
        value: Any = getattr(self, "value")
        if value is None or isinstance(value, (dt.date, int, str)):
            return value
        return value.to_domain()

    def to_domain(self) -> EffectiveField:
        return EffectiveField(
            tag=self.tag,
            name=self.name,
            kind=getattr(self, "kind"),
            raw=self.raw,
            value=self.typed_value(),
            provenance=self.provenance_chain,
            flags=self.flags,
        )

    @property
    def needs_review(self) -> bool:
        return "perlu_review" in self.flags


class DateField(_FieldBase):
    kind: Literal["tanggal"]
    value: CanonicalDate | None


class AmountField(_FieldBase):
    kind: Literal["jumlah"]
    value: AmountValue | None


class ExpiryField(_FieldBase):
    kind: Literal["kedaluwarsa"]
    value: ExpiryValue | None


class ToleranceField(_FieldBase):
    kind: Literal["toleransi"]
    value: ToleranceValue | None


class PresentationPeriodField(_FieldBase):
    kind: Literal["periode_presentasi"]
    value: PresentationPeriodValue | None


class SequenceField(_FieldBase):
    kind: Literal["urutan"]
    value: SequenceValue | None


class NumberField(_FieldBase):
    kind: Literal["bilangan"]
    value: Annotated[StrictInt, Field(ge=0, le=10**9)] | None


class TextField(_FieldBase):
    kind: Literal["teks"]
    value: Text | None


ContractField = Annotated[
    DateField
    | AmountField
    | ExpiryField
    | ToleranceField
    | PresentationPeriodField
    | SequenceField
    | NumberField
    | TextField,
    Field(discriminator="kind"),
]

_FIELD_BY_KIND: dict[str, type[_FieldBase]] = {
    "tanggal": DateField,
    "jumlah": AmountField,
    "kedaluwarsa": ExpiryField,
    "toleransi": ToleranceField,
    "periode_presentasi": PresentationPeriodField,
    "urutan": SequenceField,
    "bilangan": NumberField,
    "teks": TextField,
}


def _value_to_contract(value: NormalizedValue | None) -> object:
    if isinstance(value, Amount):
        return AmountValue(currency=value.currency, value=value.value)
    if isinstance(value, Expiry):
        return ExpiryValue(date=value.date, place=value.place)
    if isinstance(value, Tolerance):
        return ToleranceValue(plus=value.plus, minus=value.minus)
    if isinstance(value, PresentationPeriod):
        return PresentationPeriodValue(days=value.days, narrative=value.narrative)
    if isinstance(value, SequenceOfTotal):
        return SequenceValue(number=value.number, total=value.total)
    return value


def field_from_domain(f: EffectiveField) -> _FieldBase:
    cls = _FIELD_BY_KIND[f.kind]
    return cls(
        tag=f.tag,
        name=f.name,
        kind=f.kind,
        raw=f.raw,
        value=_value_to_contract(f.value),
        provenance=tuple(str(p) for p in f.provenance),
        flags=f.flags,
    )


# --- pihak ---------------------------------------------------------------------------


class PartyData(ContractModel):
    role: Literal["applicant", "beneficiary"]
    format: Literal["lama", "sr2026"]
    name: Text
    address_lines: Annotated[tuple[Line, ...], Field(max_length=MAX_PARTY_LINES)]
    town: Short | None = None
    post_code: Short | None = None
    country: Short | None = None
    account: Short | None = None
    source_tags: Annotated[tuple[Tag, ...], Field(max_length=16)] = ()
    flags: Codes = ()

    @classmethod
    def from_domain(cls, party: Party) -> Self:
        return cls(
            role=party.role,
            format=party.format,
            name=party.name,
            address_lines=party.address_lines,
            town=party.town,
            post_code=party.post_code,
            country=party.country,
            account=party.account,
            source_tags=party.source_tags,
            flags=party.flags,
        )

    def to_domain(self) -> Party:
        return Party(
            role=self.role,
            format=self.format,
            name=self.name,
            address_lines=self.address_lines,
            town=self.town,
            post_code=self.post_code,
            country=self.country,
            account=self.account,
            source_tags=self.source_tags,
            flags=self.flags,
        )


class ContractParty(_WithProvenance):
    party: PartyData
    flags: Codes = ()

    @classmethod
    def from_domain(cls, party: EffectiveParty) -> Self:
        return cls(
            party=PartyData.from_domain(party.party),
            provenance=tuple(str(p) for p in party.provenance),
            flags=party.flags,
        )

    def to_domain(self) -> EffectiveParty:
        return EffectiveParty(party=self.party.to_domain(), provenance=self.provenance_chain, flags=self.flags)

    @property
    def role(self) -> str:
        return self.party.role


# --- klausul -------------------------------------------------------------------------


class ContractClause(_WithProvenance):
    """Klausul 45A/46A/47A/49G/49H dengan status di kandidat (klausul terhapus tetap ada)."""

    id: Identifier
    source: ClauseSource
    tag: Tag
    ordinal: Annotated[StrictInt, Field(ge=1, le=MAX_CLAUSES)]
    marker: Annotated[StrictStr, StringConstraints(max_length=16)] | None
    number: Annotated[StrictInt, Field(ge=0, le=9_999)] | None
    lines: Annotated[tuple[Line, ...], Field(max_length=MAX_CLAUSE_LINES)]
    body: Text
    origins: Annotated[tuple[Annotated[StrictInt, Field(ge=1, le=99)], ...], Field(max_length=MAX_CLAUSE_LINES)] = ()
    #: Flag hasil pemecahan klausul (``Clause.flags``).
    segment_flags: Codes = ()
    state: Literal["aktif", "dihapus"] = "aktif"
    removed_by: AmendmentNumber | None = None
    removal: Literal["delete", "repall"] | None = None
    menggantikan: Annotated[tuple[Identifier, ...], Field(max_length=MAX_CODES)] = ()
    #: Flag klausul di kandidat (``EffectiveClause.flags``).
    flags: Codes = ()

    @classmethod
    def from_domain(cls, clause: EffectiveClause) -> Self:
        c = clause.clause
        return cls(
            id=c.id,
            source=c.source,
            tag=c.tag,
            ordinal=c.ordinal,
            marker=c.marker,
            number=c.number,
            lines=c.lines,
            body=c.body,
            origins=c.origins,
            segment_flags=c.flags,
            provenance=tuple(str(p) for p in clause.provenance),
            state=clause.state,
            removed_by=clause.removed_by,
            removal=clause.removal,
            menggantikan=clause.menggantikan,
            flags=clause.flags,
        )

    def to_domain(self) -> EffectiveClause:
        return EffectiveClause(
            clause=Clause(
                id=self.id,
                source=self.source,
                tag=self.tag,
                ordinal=self.ordinal,
                marker=self.marker,
                number=self.number,
                lines=self.lines,
                body=self.body,
                origins=self.origins,
                flags=self.segment_flags,
            ),
            provenance=self.provenance_chain,
            state=self.state,
            removed_by=self.removed_by,
            removal=self.removal,
            menggantikan=self.menggantikan,
            flags=self.flags,
        )

    @property
    def active(self) -> bool:
        return self.state == "aktif"

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def needs_review(self) -> bool:
        return "perlu_review" in self.flags or "perlu_review" in self.segment_flags


# --- amandemen -----------------------------------------------------------------------

OperationKind = Literal[
    "ganti_field",
    "ganti_tanggal_kedaluwarsa",
    "ubah_jumlah",
    "klausul",
    "ganti_pihak",
    "pembatalan",
    "hanya_review",
]


class OperationSummary(ContractModel):
    """Ringkasan satu operasi MT707 (tanpa nilai LC)."""

    seq: Annotated[StrictInt, Field(ge=0, le=MAX_OPERATIONS)]
    kind: OperationKind
    source_tag: Tag
    #: Tag LC yang dituju, atau ``applicant``/``beneficiary`` untuk perubahan pihak.
    target: Annotated[StrictStr, StringConstraints(pattern=r"^(?:\d{2}[A-Z]?|applicant|beneficiary)$")] | None = None
    code: Literal["ADD", "DELETE", "REPALL"] | None = None
    direction: Literal["tambah", "kurang"] | None = None
    partial: StrictBool | None = None
    reason: Code | None = None
    flags: Codes = ()

    @classmethod
    def from_domain(cls, op: Operation) -> Self:
        base: dict[str, Any] = {"seq": op.seq, "source_tag": op.source_tag, "flags": op.flags}
        if isinstance(op, ReplaceField):
            return cls(kind="ganti_field", target=op.target, **base)
        if isinstance(op, ReplaceExpiryDate):
            return cls(kind="ganti_tanggal_kedaluwarsa", target=op.target, **base)
        if isinstance(op, AdjustAmount):
            return cls(kind="ubah_jumlah", target=op.target, direction=op.direction, **base)
        if isinstance(op, ClauseOperation):
            return cls(kind="klausul", target=op.target, code=op.code, **base)
        if isinstance(op, ChangeParty):
            return cls(kind="ganti_pihak", target=op.role, partial=op.partial, **base)
        if isinstance(op, CancelCredit):
            return cls(kind="pembatalan", **base)
        if isinstance(op, ReviewOnly):
            return cls(kind="hanya_review", target=op.target, reason=op.reason, **base)
        raise TypeError(f"operasi tidak dikenal: {type(op).__name__}")


class AmendmentSummary(ContractModel):
    number: AmendmentNumber
    position: Annotated[StrictInt, Field(ge=0, le=MAX_AMENDMENTS)]
    status: Literal["accepted", "pending", "rejected"]
    status_defaulted: StrictBool
    cancellation: StrictBool
    operations: Annotated[tuple[OperationSummary, ...], Field(max_length=MAX_OPERATIONS)] = ()
    flags: FlagList = ()

    @classmethod
    def from_domain(cls, record: AmendmentRecord) -> Self:
        return cls(
            number=record.number,
            position=record.position,
            status=record.status,
            status_defaulted=record.status_defaulted,
            cancellation=record.cancellation,
            operations=tuple(OperationSummary.from_domain(op) for op in record.operations),
            flags=tuple(ContractFlag.from_domain(f) for f in record.flags),
        )

    def to_domain(self) -> AmendmentRecord:
        """Rekaman amandemen tanpa objek operasi (kontrak hanya membawa ringkasannya)."""
        return AmendmentRecord(
            number=self.number,
            position=self.position,
            status=self.status,
            status_defaulted=self.status_defaulted,
            cancellation=self.cancellation,
            operations=(),
            flags=tuple(f.to_domain() for f in self.flags),
        )


# --- kandidat ------------------------------------------------------------------------


class ContractCandidate(ContractModel):
    id: CandidateId
    label: Annotated[StrictStr, StringConstraints(pattern=r"^v0(?:\+am\d{1,4})*$", max_length=1_024)]
    pending_applied: Annotated[StrictInt, Field(ge=0, le=MAX_AMENDMENTS)]
    status: Literal["aktif", "dibatalkan"]
    applied: Numbers = ()
    pending: Numbers = ()
    skipped: Numbers = ()
    cancelled_by: AmendmentNumber | None = None
    fields: Annotated[tuple[ContractField, ...], Field(max_length=MAX_FIELDS)] = ()
    applicant: ContractParty | None = None
    beneficiary: ContractParty | None = None
    clauses: Annotated[tuple[ContractClause, ...], Field(max_length=MAX_CLAUSES)] = ()
    links: Annotated[tuple[ContractLink, ...], Field(max_length=MAX_LINKS)] = ()
    #: Flag khusus kandidat ini; flag yang berlaku untuk semua kandidat ada di kontrak.
    flags: FlagList = ()
    warnings: Annotated[tuple[ContractWarning, ...], Field(max_length=MAX_WARNINGS)] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.applicant is not None and self.applicant.role != "applicant":
            raise ValueError("applicant harus berperan applicant")
        if self.beneficiary is not None and self.beneficiary.role != "beneficiary":
            raise ValueError("beneficiary harus berperan beneficiary")
        ids = [c.id for c in self.clauses]
        if len(ids) != len(set(ids)):
            raise ValueError("ID klausul harus unik di dalam kandidat")
        return self

    @classmethod
    def from_domain(cls, candidate: Candidate, *, exclude_flags: Iterable[Flag] = ()) -> Self:
        excluded = set(exclude_flags)
        return cls(
            id=candidate.id,
            label=candidate.label,
            pending_applied=candidate.pending_applied,
            status=candidate.status,
            applied=candidate.applied,
            pending=candidate.pending,
            skipped=candidate.skipped,
            cancelled_by=candidate.cancelled_by,
            fields=tuple(field_from_domain(f) for f in candidate.fields),  # type: ignore[misc]
            applicant=ContractParty.from_domain(candidate.applicant) if candidate.applicant else None,
            beneficiary=ContractParty.from_domain(candidate.beneficiary) if candidate.beneficiary else None,
            clauses=tuple(ContractClause.from_domain(c) for c in candidate.clauses),
            links=tuple(ContractLink.from_domain(link) for link in candidate.links),
            flags=tuple(ContractFlag.from_domain(f) for f in candidate.flags if f not in excluded),
            warnings=tuple(ContractWarning.from_domain(w) for w in candidate.warnings),
        )

    def to_domain(self, request_flags: Iterable[ContractFlag] = ()) -> Candidate:
        """Kandidat domain U7; flag tingkat request ditaruh di depan flag kandidat."""
        flags = [f.to_domain() for f in request_flags] + [f.to_domain() for f in self.flags]
        return Candidate(
            id=self.id,
            label=self.label,
            pending_applied=self.pending_applied,
            status=self.status,
            applied=self.applied,
            pending=self.pending,
            skipped=self.skipped,
            cancelled_by=self.cancelled_by,
            fields=tuple(f.to_domain() for f in self.fields),
            applicant=self.applicant.to_domain() if self.applicant else None,
            beneficiary=self.beneficiary.to_domain() if self.beneficiary else None,
            clauses=tuple(c.to_domain() for c in self.clauses),
            links=tuple(link.to_domain() for link in self.links),
            flags=tuple(dict.fromkeys(flags)),
            warnings=tuple(w.to_domain() for w in self.warnings),
        )

    # --- accessor untuk Tahap 2 ---

    @property
    def active(self) -> bool:
        return self.status == "aktif"

    def field(self, tag: str) -> _FieldBase | None:
        return next((f for f in self.fields if f.tag == tag), None)

    def value(self, tag: str) -> NormalizedValue | None:
        """Nilai ternormalisasi field ``tag`` dalam tipe domain, atau ``None``."""
        f = self.field(tag)
        return f.typed_value() if f is not None else None

    def party(self, role: Literal["applicant", "beneficiary"]) -> ContractParty | None:
        return self.applicant if role == "applicant" else self.beneficiary

    def clauses_for(self, tag: str, *, include_removed: bool = False) -> tuple[ContractClause, ...]:
        return tuple(c for c in self.clauses if c.tag == tag and (include_removed or c.active))

    def clause(self, clause_id: str) -> ContractClause | None:
        return next((c for c in self.clauses if c.id == clause_id), None)

    def links_for(self, tag: str) -> tuple[ContractLink, ...]:
        return tuple(link for link in self.links if link.tag == tag)

    def flags_with(self, code: str) -> tuple[ContractFlag, ...]:
        return tuple(f for f in self.flags if f.code == code)


# --- koreksi manual ------------------------------------------------------------------

#: JSON Pointer terbatas ke nilai yang boleh dikoreksi di dalam kandidat.
KOREKSI_PATH_RE = re.compile(
    r"^/candidates/(?P<cand>0|[1-9]\d{0,2})/"
    r"(?:(?P<coll>fields|clauses)/(?P<idx>0|[1-9]\d{0,3})/(?P<key>[a-z_]+)"
    r"|(?P<role>applicant|beneficiary)/(?P<pkey>party))"
    r"(?P<rest>(?:/[A-Za-z0-9_]{1,64}){0,4})$"
)
_CORRECTABLE_KEYS: dict[str, frozenset[str]] = {
    "fields": frozenset({"value", "raw"}),
    "clauses": frozenset({"lines", "body", "state"}),
}


def parse_koreksi_path(path: str) -> tuple[tuple[str | int, ...], tuple[str | int, ...]]:
    """``(pointer pemilik, pointer nilai)`` sebagai token; ``ValueError`` jika tidak valid.

    Pemilik adalah field, pihak, atau klausul yang membawa provenance.
    """
    match = KOREKSI_PATH_RE.match(path)
    if match is None:
        raise ValueError("path koreksi_manual tidak valid")
    cand = int(match["cand"])
    rest = tuple(int(t) if t.isdigit() else t for t in match["rest"].split("/")[1:])
    if match["coll"] is not None:
        if match["key"] not in _CORRECTABLE_KEYS[match["coll"]]:
            raise ValueError("bagian ini tidak boleh dikoreksi")
        owner: tuple[str | int, ...] = ("candidates", cand, match["coll"], int(match["idx"]))
        return owner, (*owner, match["key"], *rest)
    owner = ("candidates", cand, match["role"])
    return owner, (*owner, match["pkey"], *rest)


def _check_original_size(value: JsonValue) -> JsonValue:
    if len(json.dumps(value, ensure_ascii=False)) > MAX_ORIGINAL_JSON:
        raise ValueError("nilai semula terlalu besar")
    return value


class KoreksiManual(ContractModel):
    """Satu koreksi manual (origin R38). Identitas pengedit hanya klaim."""

    #: JSON Pointer ke nilai yang dikoreksi, mis. ``/candidates/0/fields/3/value``.
    path: Annotated[StrictStr, StringConstraints(max_length=256)]
    editor: Annotated[StrictStr, StringConstraints(min_length=1, max_length=MAX_SHORT)]
    timestamp: AwareDatetime
    #: Nilai hasil parser sebelum dikoreksi, persis seperti di JSON kontrak.
    original: JsonValue

    @field_validator("path")
    @classmethod
    def _valid_path(cls, value: str) -> str:
        parse_koreksi_path(value)
        return value

    @field_validator("original")
    @classmethod
    def _valid_original(cls, value: JsonValue) -> JsonValue:
        return _check_original_size(value)

    @property
    def owner_pointer(self) -> tuple[str | int, ...]:
        return parse_koreksi_path(self.path)[0]

    @property
    def value_pointer(self) -> tuple[str | int, ...]:
        return parse_koreksi_path(self.path)[1]


# --- kontrak -------------------------------------------------------------------------


class ContractError(ServiceError):
    """Kontrak LC efektif tidak lolos skema (422)."""

    status = 422
    code = ERROR_KONTRAK_TIDAK_VALID
    title = "Kontrak LC efektif tidak valid"


class UnknownSchemaVersionError(ContractError):
    code = ERROR_VERSI_SKEMA_TIDAK_DIKENAL
    title = "Versi skema kontrak tidak dikenal"


class EffectiveLcContract(ContractModel):
    """Kontrak LC efektif berversi dan bertanda tangan (serah terima Tahap 1 → Tahap 2)."""

    SCHEMA_VERSION: ClassVar[str] = SCHEMA_VERSION

    schema_version: Literal["effective_lc/1"]
    identity: ContractIdentity
    input_sha256: Sha256Hex
    stamps: ContractStamps
    amendments: Annotated[tuple[AmendmentSummary, ...], Field(max_length=MAX_AMENDMENTS)] = ()
    #: Flag yang berlaku untuk semua kandidat (disimpan sekali).
    flags: FlagList = ()
    candidates: Annotated[tuple[ContractCandidate, ...], Field(min_length=1, max_length=MAX_CANDIDATES)]
    koreksi_manual: Annotated[tuple[KoreksiManual, ...], Field(max_length=MAX_CORRECTIONS)] = ()
    signature: Signature | None = None

    @model_validator(mode="before")
    @classmethod
    def _known_schema_version(cls, data: Any) -> Any:
        if isinstance(data, Mapping) and "schema_version" in data:
            version = data["schema_version"]
            if not isinstance(version, str) or version not in SUPPORTED_SCHEMA_VERSIONS:
                # Bukan ValueError: diteruskan pydantic apa adanya sebagai error 422 khusus.
                raise UnknownSchemaVersionError(
                    "Versi skema kontrak LC efektif tidak didukung.",
                    extra={"supported_schema_versions": sorted(SUPPORTED_SCHEMA_VERSIONS)},
                )
        return data

    @model_validator(mode="after")
    def _check(self) -> Self:
        ids = [c.id for c in self.candidates]
        if len(ids) != len(set(ids)):
            raise ValueError("ID kandidat harus unik")
        pointers = [k.value_pointer for k in self.koreksi_manual]
        for i, a in enumerate(pointers):
            for b in pointers[i + 1 :]:
                shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
                if longer[: len(shorter)] == shorter:
                    raise ValueError("path koreksi_manual tidak boleh sama atau bertumpang tindih")
        return self

    # --- accessor ---

    def candidate(self, candidate_id: str) -> ContractCandidate | None:
        return next((c for c in self.candidates if c.id == candidate_id), None)

    @property
    def active_candidates(self) -> tuple[ContractCandidate, ...]:
        return tuple(c for c in self.candidates if c.active)

    def flags_for(self, candidate_id: str) -> tuple[ContractFlag, ...]:
        """Flag tingkat request ditambah flag khusus kandidat."""
        candidate = self.candidate(candidate_id)
        if candidate is None:
            raise KeyError(candidate_id)
        return (*self.flags, *candidate.flags)

    def domain_candidate(self, candidate_id: str) -> Candidate | None:
        """Kandidat sebagai model domain U7 (dengan flag tingkat request digabung)."""
        candidate = self.candidate(candidate_id)
        return candidate.to_domain(self.flags) if candidate is not None else None

    def to_candidate_set(self) -> CandidateSet:
        """Adapter balik ke :class:`CandidateSet` (operasi amandemen hanya ringkasan → ``()``)."""
        return CandidateSet(
            identity=self.identity.to_domain(),
            amendments=tuple(a.to_domain() for a in self.amendments),
            candidates=tuple(c.to_domain(self.flags) for c in self.candidates),
        )

    @property
    def corrected_paths(self) -> tuple[str, ...]:
        return tuple(k.path for k in self.koreksi_manual)


def _request_level_flags(candidates: tuple[Candidate, ...]) -> tuple[Flag, ...]:
    """Flag yang ada di setiap kandidat (urut kandidat pertama)."""
    if not candidates:
        return ()
    common = set(candidates[0].flags)
    for c in candidates[1:]:
        common &= set(c.flags)
    return tuple(f for f in dict.fromkeys(candidates[0].flags) if f in common)


def from_candidate_set(
    candidate_set: CandidateSet, *, stamps: ContractStamps, input_sha256: str
) -> EffectiveLcContract:
    """Bangun kontrak (belum ditandatangani) dari hasil mesin amandemen U7."""
    request_flags = _request_level_flags(candidate_set.candidates)
    return EffectiveLcContract(
        schema_version=SCHEMA_VERSION,
        identity=ContractIdentity.from_domain(candidate_set.identity),
        input_sha256=input_sha256,
        stamps=stamps,
        amendments=tuple(AmendmentSummary.from_domain(a) for a in candidate_set.amendments),
        flags=tuple(ContractFlag.from_domain(f) for f in request_flags),
        candidates=tuple(
            ContractCandidate.from_domain(c, exclude_flags=request_flags) for c in candidate_set.candidates
        ),
    )


def load_contract(data: bytes | str | Mapping[str, Any]) -> EffectiveLcContract:
    """Validasi input Tahap 2 menjadi kontrak.

    Melempar :class:`UnknownSchemaVersionError` (422) untuk versi skema yang tidak dikenal dan
    :class:`ContractError` (422) untuk input yang tidak lolos skema. Lokasi error disamarkan
    dan nilai input tidak pernah ikut di error.
    """
    try:
        if isinstance(data, (bytes, str)):
            return EffectiveLcContract.model_validate_json(data)
        return EffectiveLcContract.model_validate(data)
    except ValidationError as exc:
        errors = [
            {"loc": safe_loc(err.get("loc", ())), "type": str(err.get("type", "unknown"))}
            for err in exc.errors(include_input=False, include_url=False)
        ]
        raise ContractError(
            "Kontrak LC efektif tidak sesuai skema.", extra={"errors": errors[:50]}
        ) from None
