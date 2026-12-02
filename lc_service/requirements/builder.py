"""Builder JSON requirement per instance dokumen per kandidat (U11, origin R17, R24–R31, R45).

Masukan: kontrak LC efektif (sudah diverifikasi), hasil verifikasinya, snapshot KB request, dan
hasil pemetaan U10 per kandidat aktif. Keluaran: :class:`RequirementsResult` (skema
``requirements/1``). Builder murni: tidak memanggil LLM; :func:`run_stage2` /
:func:`arun_stage2` menjalankan pemetaan lalu builder.

Bentuk JSON (ringkas)::

    {
      "schema_version": "requirements/1",
      "lc": {"number", "date_of_issue", "date_of_issue_raw", "applicable_rules"},
      "stamps": {"rule_set": {"version", "status", "approver", "content_sha256"},
                 "extraction_kb": {"version", "content_sha256"}, "kb_snapshot_sha256",
                 "parser_version", "tahap1_extraction_kb": {"version", "content_sha256"}},
      "verification": {"status", "kid", "reason", "corrected_paths", "submitted_by", "flags"},
      "candidates": [{
        "candidate_id", "label", "status": "aktif"|"dibatalkan", "applied", "pending",
        "skipped", "cancelled_by", "catatan", "flags": [Flag], "warnings": [...],
        "instances": [{
          "key": "INVOICE:v0:46A:1", "document_type", "document_name",
          "klausul_46a": {"id", "tag", "teks", "provenance", "flags", "perlu_review"},
          "menggantikan": ["v0:46A:1"], "menggantikan_kunci": ["INVOICE:v0:46A:1"],
          "jumlah_dokumen": {"originals", "copies", "rangkap", "full_set"} | null,
          "keputusan": {"source": "rule"|"llm", "reason", "title", "matched", "classification"},
          "klausul_47a": [{"clause_id", "teks", "all_documents", "targets", "status", "source",
                           "reason", "pattern_ids", "perlu_review"}],
          "klausul_45a": [{"id", "tag", "teks", "provenance", "flags", "perlu_review"}],
          "check_points": [{
            "item_id", "item", "source_tags", "mandatory", "condition", "check_type",
            "kasus": "disebut"|"tidak_disebut", "dasar_kasus": "pola"|"nilai_tag"|"default",
            "bukti_kasus": {"pola", "dipindai", "cocok": [{"pattern_id", "clause_id", "tag",
                            "perlu_review"}], "tag_bernilai"},
            "teks_aturan", "kasus_berpengaruh", "reject_condition", "citation",
            "source_row": {"sheet", "row"} | null, "disusun_manual",
            "nilai_lc": [{"tag", "jenis": "field"|"pihak"|"klausul", "ada", "nilai", "raw",
                          "klausul_ids", "provenance", "tautan_47a", "koreksi_manual", "flags",
                          "perlu_review"}],
            "status": "terisi"|"tag_tidak_ada"|"kosong_opsional"|"tanpa_tag",
            "perlu_review", "alasan_review", "flags"}],
          "perlu_review", "flags"}],
        "unsupported": [{... UnsupportedDocument, "teks"}],
        "additional_conditions": [{... AdditionalConditionAssignment, "teks"}],
        "completeness": CandidateCompleteness | null
      }],
      "completeness": OverallCompleteness,
      "status": "lengkap"|"belum_lengkap"
    }

Pemilihan kasus "disebut khusus" (R26) per poin cek, dicatat di ``dasar_kasus``:

- ``pola`` — item punya ``disebut_khusus_patterns``: pola dipindai pada klausul 46A instance dan
  semua klausul 47A yang berlaku untuk jenis dokumennya (termasuk klausul semua dokumen).
  Untuk item yang ``source_tags``-nya memuat 45A (harga satuan, trade term, potongan,
  toleransi), klausul 45A kandidat ikut dipindai, karena isi itu umumnya ada di uraian barang.
  Ini deviasi yang disengaja dari R26 (yang hanya menyebut 46A/47A) dan tercatat di
  ``bukti_kasus.dipindai``. Cocok minimal satu → ``disebut``.
- ``nilai_tag`` — item tanpa pola tetapi punya tag sumber bukan teks bebas (selain 45A/46A/47A),
  misalnya pelabuhan 44E/44F atau 43P/43T: ``disebut`` jika salah satu tag itu bernilai di
  kandidat, selain itu ``tidak_disebut``.
- ``default`` — selain itu: ``tidak_disebut``.

Status poin cek: ``tag_tidak_ada`` jika item wajib dan tidak satu pun tag sumbernya bernilai
(46A selalu bernilai: klausul instance itu sendiri; 47A bernilai jika ada klausul 47A yang
berlaku untuk dokumen; 45A jika kandidat punya klausul 45A aktif). Nilai yang ditandai
``perlu_review`` atau tertaut ke klausul 47A (origin R15, AE7) membuat poin cek ``perlu_review``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue

from lc_service.contract import (
    KOREKSI_MANUAL,
    ContractCandidate,
    ContractClause,
    ContractFlag,
    ContractIdentity,
    ContractWarning,
    EffectiveLcContract,
    ExtractionKbStamp,
    VerificationResult,
    VerificationStatus,
)
from lc_service.kb import ExtractionKnowledge, ExtractionStamp, KBSnapshot, RuleItem, RuleSet, RuleSetStamp
from lc_service.kb.models import SourceRow
from lc_service.llm import ClassificationSession
from lc_service.mapping import (
    AdditionalConditionAssignment,
    ClassificationInfo,
    DecisionSource,
    DocumentInstance,
    MappingResult,
    UnsupportedDocument,
    amap_contract,
    map_contract,
)
from lc_service.requirements.completeness import (
    CandidateCompleteness,
    CompletenessStatus,
    OverallCompleteness,
    summarize_candidate,
    summarize_overall,
)
from lc_service.requirements.ruleset import select_rule_set

SCHEMA_VERSION = "requirements/1"

#: Tag teks bebas: nilainya klausul, bukan field ternormalisasi.
FREE_TEXT_TAGS: frozenset[str] = frozenset({"45A", "46A", "47A"})
#: Tag yang klausulnya ikut dipindai untuk item ber-pola yang bersumber dari 45A (deviasi R26).
TAG_45A = "45A"
TAG_46A = "46A"
TAG_47A = "47A"

PERLU_REVIEW = "perlu_review"
TAG_TIDAK_ADA = "tag_tidak_ada"
FLAG_TERTAUT_47A = "tertaut_47a"
FLAG_RULE_SET_TANPA_DOKUMEN = "rule_set_tanpa_dokumen"

# Alasan review poin cek / instance (kode mesin, stabil).
ALASAN_NILAI_PERLU_REVIEW = "nilai_perlu_review"
ALASAN_TERTAUT_47A = "tertaut_47a"
ALASAN_KASUS_DARI_47A_PERLU_REVIEW = "kasus_dari_47a_perlu_review"
ALASAN_PEMETAAN_PERLU_REVIEW = "pemetaan_perlu_review"
ALASAN_KLAUSUL_PERLU_REVIEW = "klausul_perlu_review"

CATATAN_DIBATALKAN = "Kandidat dibatalkan (23S CANCEL); tidak ada requirement dokumen."

Case = Literal["disebut", "tidak_disebut"]
CaseBasis = Literal["pola", "nilai_tag", "default"]
CheckPointStatus = Literal["terisi", "tag_tidak_ada", "kosong_opsional", "tanpa_tag"]
ValueKind = Literal["field", "pihak", "klausul"]

_PARTY_ROLE = {"50": "applicant", "59": "beneficiary"}


class RequirementModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------------- model output


class LcValue(RequirementModel):
    """Nilai satu tag sumber dari kandidat LC efektif, beserta asal-usulnya (R25)."""

    tag: str
    jenis: ValueKind
    ada: bool
    #: Nilai ternormalisasi (field), data pihak kanonik (pihak), atau ``None`` (klausul).
    nilai: JsonValue = None
    raw: str | None = None
    #: ID klausul untuk tag teks bebas (46A instance, 47A yang berlaku, 45A kandidat).
    klausul_ids: tuple[str, ...] = ()
    #: Rantai provenance: ``v0``, ``amN``, ``47A:<clause-id>``, ``koreksi_manual``.
    provenance: tuple[str, ...] = ()
    #: Klausul 47A yang tertaut ke tag ini (origin R15).
    tautan_47a: tuple[str, ...] = ()
    koreksi_manual: bool = False
    flags: tuple[str, ...] = ()
    perlu_review: bool = False


class PatternHit(RequirementModel):
    pattern_id: str
    clause_id: str
    tag: str
    #: Klausul tempat pola cocok sendiri berstatus perlu review (mis. 47A tak terklasifikasi).
    perlu_review: bool = False


class CaseEvidence(RequirementModel):
    #: Pola ``disebut_khusus`` item (kosong jika dasar kasus bukan pola).
    pola: tuple[str, ...] = ()
    #: Tag yang klausulnya dipindai (``46A``, ``47A``, dan ``45A`` untuk item bersumber 45A).
    dipindai: tuple[str, ...] = ()
    cocok: tuple[PatternHit, ...] = ()
    #: Tag sumber bukan teks bebas yang bernilai (dasar ``nilai_tag``).
    tag_bernilai: tuple[str, ...] = ()


class CheckPoint(RequirementModel):
    """Satu poin cek dari entri rule set (R25)."""

    item_id: str
    item: str
    source_tags: tuple[str, ...]
    mandatory: bool
    condition: str | None = None
    check_type: str
    kasus: Case
    dasar_kasus: CaseBasis
    bukti_kasus: CaseEvidence
    teks_aturan: str
    #: False jika teks "disebut" dan "tidak disebut" sama (pilihan kasus tidak mengubah aturan).
    kasus_berpengaruh: bool
    reject_condition: str | None = None
    citation: str | None = None
    source_row: SourceRow | None = None
    disusun_manual: bool
    nilai_lc: tuple[LcValue, ...] = ()
    status: CheckPointStatus
    perlu_review: bool = False
    alasan_review: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()


class ClauseRef(RequirementModel):
    id: str
    tag: str
    teks: str
    provenance: tuple[str, ...]
    flags: tuple[str, ...] = ()
    perlu_review: bool = False


class ConditionRef(RequirementModel):
    """Klausul 47A yang berlaku untuk instance dokumen (R24, R26)."""

    clause_id: str
    teks: str
    all_documents: bool
    targets: tuple[str, ...] = ()
    status: str
    source: DecisionSource
    reason: str
    pattern_ids: tuple[str, ...] = ()
    perlu_review: bool = False


class DocumentCounts(RequirementModel):
    """Jumlah original/copy yang terbaca dari klausul 46A (heuristik, opsional)."""

    originals: int | None = None
    copies: int | None = None
    #: "IN DUPLICATE/TRIPLICATE/..." (jumlah rangkap, tanpa membedakan original/copy).
    rangkap: int | None = None
    full_set: bool = False


class DecisionInfo(RequirementModel):
    source: DecisionSource
    reason: str
    title: str
    matched: str | None = None
    classification: ClassificationInfo | None = None


class DocumentRequirement(RequirementModel):
    """JSON requirement satu instance dokumen di satu kandidat (R24)."""

    key: str
    candidate_id: str
    document_type: str
    document_name: str | None = None
    klausul_46a: ClauseRef
    menggantikan: tuple[str, ...] = ()
    #: Kunci instance yang digantikan (kode dokumen yang sama + ID klausul lama).
    menggantikan_kunci: tuple[str, ...] = ()
    jumlah_dokumen: DocumentCounts | None = None
    keputusan: DecisionInfo
    klausul_47a: tuple[ConditionRef, ...] = ()
    klausul_45a: tuple[ClauseRef, ...] = ()
    check_points: tuple[CheckPoint, ...] = ()
    perlu_review: bool = False
    alasan_review: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()

    def check_point(self, item_id: str) -> CheckPoint | None:
        return next((cp for cp in self.check_points if cp.item_id == item_id), None)


class UnsupportedRequirement(UnsupportedDocument):
    """Entri daftar dokumen tidak didukung beserta teks klausul aslinya (R28)."""

    teks: str = ""


class ConditionAssignmentSummary(AdditionalConditionAssignment):
    """Penerapan satu klausul 47A di kandidat beserta teksnya (R22, R29)."""

    teks: str = ""


class CandidateRequirements(RequirementModel):
    candidate_id: str
    label: str
    status: Literal["aktif", "dibatalkan"]
    applied: tuple[int, ...] = ()
    pending: tuple[int, ...] = ()
    skipped: tuple[int, ...] = ()
    cancelled_by: int | None = None
    #: Penanda kandidat dibatalkan (hanya untuk ``status == "dibatalkan"``).
    catatan: str | None = None
    #: Flag tingkat request ditambah flag khusus kandidat.
    flags: tuple[ContractFlag, ...] = ()
    warnings: tuple[ContractWarning, ...] = ()
    instances: tuple[DocumentRequirement, ...] = ()
    unsupported: tuple[UnsupportedRequirement, ...] = ()
    additional_conditions: tuple[ConditionAssignmentSummary, ...] = ()
    completeness: CandidateCompleteness | None = None

    def instance(self, key: str) -> DocumentRequirement | None:
        return next((i for i in self.instances if i.key == key), None)

    def instances_for(self, document_type: str) -> tuple[DocumentRequirement, ...]:
        return tuple(i for i in self.instances if i.document_type == document_type)


class RequirementStamps(RequirementModel):
    """Cap versi output (R41, R45)."""

    rule_set: RuleSetStamp
    #: Knowledge ekstraksi snapshot request (dipakai pemetaan dan pola Tahap 2).
    extraction_kb: ExtractionStamp
    kb_snapshot_sha256: str
    #: Versi parser Tahap 1, dari kontrak.
    parser_version: str
    #: Knowledge ekstraksi yang dipakai Tahap 1, dari kontrak.
    tahap1_extraction_kb: ExtractionKbStamp


class VerificationInfo(RequirementModel):
    status: VerificationStatus
    kid: str | None = None
    reason: str | None = None
    corrected_paths: tuple[str, ...] = ()
    submitted_by: str | None = None
    flags: tuple[str, ...] = ()

    @classmethod
    def from_result(cls, result: VerificationResult) -> VerificationInfo:
        return cls(
            status=result.status,
            kid=result.kid,
            reason=result.reason,
            corrected_paths=result.corrected_paths,
            submitted_by=result.submitted_by,
            flags=result.flags,
        )


class RequirementsResult(RequirementModel):
    """Hasil Tahap 2: requirement per instance dokumen per kandidat dan kelengkapannya."""

    schema_version: Literal["requirements/1"] = SCHEMA_VERSION
    lc: ContractIdentity
    stamps: RequirementStamps
    verification: VerificationInfo
    candidates: tuple[CandidateRequirements, ...]
    completeness: OverallCompleteness
    status: CompletenessStatus

    def candidate(self, candidate_id: str) -> CandidateRequirements | None:
        return next((c for c in self.candidates if c.candidate_id == candidate_id), None)


# --------------------------------------------------------------------------- jumlah dokumen

_NUMBER_WORDS = {
    "ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5,
    "SIX": 6, "SEVEN": 7, "EIGHT": 8, "NINE": 9, "TEN": 10,
}  # fmt: skip
_RANGKAP = {"DUPLICATE": 2, "TRIPLICATE": 3, "QUADRUPLICATE": 4, "QUINTUPLICATE": 5}
_NUM = r"(\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")"
_NUM_GLOSS = r"(?:\s*\(\s*(?:\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")\s*\))?"
_ORIGINAL_RE = re.compile(rf"\b{_NUM}{_NUM_GLOSS}\s+(?:SIGNED\s+)?ORIGINALS?\b")
_COPY_RE = re.compile(rf"\b{_NUM}{_NUM_GLOSS}\s+(?:NON[- ]?NEGOTIABLE\s+|SIGNED\s+)?COP(?:Y|IES)\b")
_RANGKAP_RE = re.compile(r"\bIN\s+(" + "|".join(_RANGKAP) + r")\b")
_FULL_SET_RE = re.compile(r"\bFULL\s+SETS?\b|\b([1-9])\s*/\s*\1\s+(?:FULL\s+)?SETS?\b")


def _number(token: str) -> int:
    return int(token) if token.isdigit() else _NUMBER_WORDS[token]


def detect_counts(normalized: str) -> DocumentCounts | None:
    """Jumlah original/copy dari teks 46A yang sudah dinormalisasi; ``None`` jika tidak terbaca."""
    original = _ORIGINAL_RE.search(normalized)
    copy = _COPY_RE.search(normalized)
    rangkap = _RANGKAP_RE.search(normalized)
    full_set = _FULL_SET_RE.search(normalized) is not None
    if not (original or copy or rangkap or full_set):
        return None
    return DocumentCounts(
        originals=_number(original.group(1)) if original else None,
        copies=_number(copy.group(1)) if copy else None,
        rangkap=_RANGKAP[rangkap.group(1)] if rangkap else None,
        full_set=full_set,
    )


# --------------------------------------------------------------------------- konteks kandidat


def _dedup(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


class _ScannedClause:
    """Klausul yang dipindai untuk kasus "disebut khusus" (teks sudah dinormalisasi)."""

    __slots__ = ("clause", "normalized", "perlu_review")

    def __init__(self, clause: ContractClause, normalized: str, perlu_review: bool) -> None:
        self.clause = clause
        self.normalized = normalized
        self.perlu_review = perlu_review


class _CandidateContext:
    """Data kandidat yang dipakai bersama oleh semua instance dokumennya."""

    def __init__(
        self,
        candidate: ContractCandidate,
        mapping: MappingResult,
        knowledge: ExtractionKnowledge,
    ) -> None:
        self.candidate = candidate
        self.mapping = mapping
        self.knowledge = knowledge
        self._normalized: dict[str, str] = {}
        self.clauses_45a = candidate.clauses_for(TAG_45A)
        self.scanned_45a = tuple(_ScannedClause(c, self.normalize(c), c.needs_review) for c in self.clauses_45a)

    def normalize(self, clause: ContractClause) -> str:
        text = self._normalized.get(clause.id)
        if text is None:
            text = self.knowledge.normalization.apply(clause.body)
            self._normalized[clause.id] = text
        return text

    def clause_text(self, clause_id: str) -> str:
        clause = self.candidate.clause(clause_id)
        return clause.text if clause is not None else ""

    def links(self, tag: str) -> tuple[str, ...]:
        return _dedup(link.clause_id for link in self.candidate.links_for(tag))


def _clause_ref(clause: ContractClause) -> ClauseRef:
    return ClauseRef(
        id=clause.id,
        tag=clause.tag,
        teks=clause.text,
        provenance=clause.provenance,
        flags=_dedup((*clause.segment_flags, *clause.flags)),
        perlu_review=clause.needs_review,
    )


# --------------------------------------------------------------------------- nilai LC


def _with_link_provenance(provenance: Sequence[str], links: Sequence[str]) -> tuple[str, ...]:
    tautan = [p[len("47A:") :] for p in provenance if p.startswith("47A:")]
    return _dedup((*tautan, *links))


def _field_value(ctx: _CandidateContext, tag: str) -> LcValue:
    links = ctx.links(tag)
    field = ctx.candidate.field(tag)
    if field is None:
        return LcValue(tag=tag, jenis="field", ada=False, tautan_47a=links, perlu_review=bool(links))
    dumped = field.model_dump(mode="json")
    tautan = _with_link_provenance(field.provenance, links)
    corrected = field.manually_corrected
    flags = _dedup((*field.flags, *((KOREKSI_MANUAL,) if corrected else ())))
    return LcValue(
        tag=tag,
        jenis="field",
        ada=field.raw.strip() != "" or dumped.get("value") is not None,
        nilai=dumped.get("value"),
        raw=field.raw,
        provenance=field.provenance,
        tautan_47a=tautan,
        koreksi_manual=corrected,
        flags=flags,
        perlu_review=field.needs_review or bool(tautan),
    )


def _party_value(ctx: _CandidateContext, tag: str, role: Literal["applicant", "beneficiary"]) -> LcValue:
    links = ctx.links(tag)
    party = ctx.candidate.party(role)
    if party is None:
        return LcValue(tag=tag, jenis="pihak", ada=False, tautan_47a=links, perlu_review=bool(links))
    tautan = _with_link_provenance(party.provenance, links)
    corrected = party.manually_corrected
    flags = _dedup((*party.flags, *party.party.flags, *((KOREKSI_MANUAL,) if corrected else ())))
    return LcValue(
        tag=tag,
        jenis="pihak",
        ada=True,
        nilai=party.party.model_dump(mode="json"),
        provenance=party.provenance,
        tautan_47a=tautan,
        koreksi_manual=corrected,
        flags=flags,
        perlu_review=PERLU_REVIEW in flags or bool(tautan),
    )


def _clause_value(tag: str, clauses: Sequence[ContractClause]) -> LcValue:
    provenance = _dedup(p for c in clauses for p in c.provenance)
    corrected = KOREKSI_MANUAL in provenance
    flags = _dedup(
        (*(f for c in clauses for f in (*c.segment_flags, *c.flags)), *((KOREKSI_MANUAL,) if corrected else ()))
    )
    return LcValue(
        tag=tag,
        jenis="klausul",
        ada=bool(clauses),
        klausul_ids=tuple(c.id for c in clauses),
        provenance=provenance,
        koreksi_manual=corrected,
        flags=flags,
        perlu_review=any(c.needs_review for c in clauses),
    )


class _InstanceContext:
    """Data satu instance dokumen: klausul 46A, klausul 47A yang berlaku, dan nilai per tag."""

    def __init__(self, ctx: _CandidateContext, instance: DocumentInstance, clause: ContractClause) -> None:
        self.ctx = ctx
        self.instance = instance
        self.clause = clause
        self.assignments = ctx.mapping.conditions_for(instance.document_type)
        conditions: list[ContractClause] = []
        scanned: list[_ScannedClause] = [_ScannedClause(clause, ctx.normalize(clause), False)]
        for a in self.assignments:
            c = ctx.candidate.clause(a.clause_id)
            if c is None:
                continue
            conditions.append(c)
            scanned.append(_ScannedClause(c, ctx.normalize(c), a.perlu_review or c.needs_review))
        self.conditions = tuple(conditions)
        self.scanned_46a_47a = tuple(scanned)
        self._values: dict[str, LcValue] = {}

    def value(self, tag: str) -> LcValue:
        cached = self._values.get(tag)
        if cached is not None:
            return cached
        if tag == TAG_46A:
            value = _clause_value(tag, (self.clause,))
        elif tag == TAG_47A:
            value = _clause_value(tag, self.conditions)
        elif tag == TAG_45A:
            value = _clause_value(tag, self.ctx.clauses_45a)
        elif tag in _PARTY_ROLE:
            value = _party_value(self.ctx, tag, _PARTY_ROLE[tag])  # type: ignore[arg-type]
        else:
            value = _field_value(self.ctx, tag)
        self._values[tag] = value
        return value


# --------------------------------------------------------------------------- kasus dan poin cek


def _select_case(
    item: RuleItem, inst: _InstanceContext, knowledge: ExtractionKnowledge
) -> tuple[Case, CaseBasis, CaseEvidence]:
    if item.disebut_khusus_patterns:
        scanned = list(inst.scanned_46a_47a)
        scanned_tags = [TAG_46A, TAG_47A]
        if TAG_45A in item.source_tags:
            scanned.extend(inst.ctx.scanned_45a)
            scanned_tags.append(TAG_45A)
        hits: list[PatternHit] = []
        for pattern_id in item.disebut_khusus_patterns:
            pattern = knowledge.patterns.get(pattern_id)
            if pattern is None:  # pragma: no cover - dicegah validasi silang KBSnapshot
                continue
            for s in scanned:
                if pattern.search(s.normalized):
                    hits.append(
                        PatternHit(
                            pattern_id=pattern_id, clause_id=s.clause.id, tag=s.clause.tag, perlu_review=s.perlu_review
                        )
                    )
        evidence = CaseEvidence(pola=item.disebut_khusus_patterns, dipindai=tuple(scanned_tags), cocok=tuple(hits))
        return ("disebut" if hits else "tidak_disebut"), "pola", evidence

    value_tags = [t for t in item.source_tags if t not in FREE_TEXT_TAGS]
    if value_tags:
        present = tuple(t for t in value_tags if inst.value(t).ada)
        return ("disebut" if present else "tidak_disebut"), "nilai_tag", CaseEvidence(tag_bernilai=present)
    return "tidak_disebut", "default", CaseEvidence()


def build_check_point(item: RuleItem, inst: _InstanceContext, knowledge: ExtractionKnowledge) -> CheckPoint:
    kasus, basis, evidence = _select_case(item, inst, knowledge)
    values = tuple(inst.value(t) for t in item.source_tags)

    if not item.source_tags:
        status: CheckPointStatus = "tanpa_tag"
    elif any(v.ada for v in values):
        status = "terisi"
    elif item.mandatory:
        status = "tag_tidak_ada"
    else:
        status = "kosong_opsional"

    reasons: list[str] = []
    for v in values:
        if v.jenis == "klausul":
            continue  # status klausul 46A/47A dilaporkan di instance dan ringkasan kelengkapan
        if v.tautan_47a:
            reasons.append(f"{ALASAN_TERTAUT_47A}:{v.tag}")
        if PERLU_REVIEW in v.flags:
            reasons.append(f"{ALASAN_NILAI_PERLU_REVIEW}:{v.tag}")
    if kasus == "disebut" and evidence.cocok and all(h.perlu_review for h in evidence.cocok):
        reasons.append(ALASAN_KASUS_DARI_47A_PERLU_REVIEW)
    reasons_t = _dedup(reasons)

    # ``perlu_review`` hanya dipasang dari alasan di atas; flag review klausul 46A/47A tetap
    # tercatat di nilai_lc dan di klausul instance.
    flags = _dedup(
        (
            *(f for v in values for f in v.flags if f != PERLU_REVIEW),
            *((FLAG_TERTAUT_47A,) if any(v.tautan_47a for v in values if v.jenis != "klausul") else ()),
            *((TAG_TIDAK_ADA,) if status == "tag_tidak_ada" else ()),
            *((PERLU_REVIEW,) if reasons_t else ()),
        )
    )
    return CheckPoint(
        item_id=item.id,
        item=item.item,
        source_tags=item.source_tags,
        mandatory=item.mandatory,
        condition=item.condition,
        check_type=item.check_type,
        kasus=kasus,
        dasar_kasus=basis,
        bukti_kasus=evidence,
        teks_aturan=item.rule_text.disebut if kasus == "disebut" else item.rule_text.tidak_disebut,
        kasus_berpengaruh=item.rule_text.disebut != item.rule_text.tidak_disebut,
        reject_condition=item.reject_condition,
        citation=item.citation,
        source_row=item.source_row,
        disusun_manual=item.disusun_manual,
        nilai_lc=values,
        status=status,
        perlu_review=bool(reasons_t),
        alasan_review=reasons_t,
        flags=flags,
    )


# --------------------------------------------------------------------------- instance dan kandidat


def build_instance(
    ctx: _CandidateContext, instance: DocumentInstance, rule_set: RuleSet
) -> DocumentRequirement:
    clause = ctx.candidate.clause(instance.clause_id)
    if clause is None:
        raise ValueError(f"klausul instance {instance.clause_id} tidak ada di kandidat {ctx.candidate.id}")
    inst = _InstanceContext(ctx, instance, clause)
    rules = rule_set.document(instance.document_type)
    check_points = tuple(build_check_point(item, inst, ctx.knowledge) for item in rules.items) if rules else ()

    reasons: list[str] = []
    if instance.perlu_review:
        reasons.append(ALASAN_PEMETAAN_PERLU_REVIEW)
    if clause.needs_review:
        reasons.append(ALASAN_KLAUSUL_PERLU_REVIEW)
    flags: list[str] = []
    if rules is None:
        reasons.append(FLAG_RULE_SET_TANPA_DOKUMEN)
        flags.append(FLAG_RULE_SET_TANPA_DOKUMEN)
    if reasons:
        flags.append(PERLU_REVIEW)

    doc_type = ctx.knowledge.documents.get(instance.document_type)
    return DocumentRequirement(
        key=instance.key,
        candidate_id=ctx.candidate.id,
        document_type=instance.document_type,
        document_name=doc_type.name if doc_type is not None else None,
        klausul_46a=_clause_ref(clause),
        menggantikan=instance.menggantikan,
        menggantikan_kunci=tuple(f"{instance.document_type}:{cid}" for cid in instance.menggantikan),
        jumlah_dokumen=detect_counts(ctx.normalize(clause)),
        keputusan=DecisionInfo(
            source=instance.source,
            reason=instance.reason,
            title=instance.title,
            matched=instance.matched,
            classification=instance.classification,
        ),
        klausul_47a=tuple(
            ConditionRef(
                clause_id=a.clause_id,
                teks=ctx.clause_text(a.clause_id),
                all_documents=a.all_documents,
                targets=a.targets,
                status=a.status,
                source=a.source,
                reason=a.reason,
                pattern_ids=a.pattern_ids,
                perlu_review=a.perlu_review,
            )
            for a in inst.assignments
        ),
        klausul_45a=tuple(_clause_ref(c) for c in ctx.clauses_45a),
        check_points=check_points,
        perlu_review=bool(reasons),
        alasan_review=tuple(reasons),
        flags=tuple(flags),
    )


def _candidate_header(contract: EffectiveLcContract, candidate: ContractCandidate) -> dict[str, object]:
    return {
        "candidate_id": candidate.id,
        "label": candidate.label,
        "status": candidate.status,
        "applied": candidate.applied,
        "pending": candidate.pending,
        "skipped": candidate.skipped,
        "cancelled_by": candidate.cancelled_by,
        "flags": contract.flags_for(candidate.id),
        "warnings": candidate.warnings,
    }


def build_candidate(
    contract: EffectiveLcContract,
    candidate: ContractCandidate,
    mapping: MappingResult | None,
    rule_set: RuleSet,
    knowledge: ExtractionKnowledge,
) -> CandidateRequirements:
    """Requirement satu kandidat. Kandidat dibatalkan hanya menghasilkan penanda (R31)."""
    header = _candidate_header(contract, candidate)
    if not candidate.active:
        return CandidateRequirements(**header, catatan=CATATAN_DIBATALKAN)  # type: ignore[arg-type]
    if mapping is None:
        raise ValueError(f"hasil pemetaan untuk kandidat aktif {candidate.id} tidak ada")
    ctx = _CandidateContext(candidate, mapping, knowledge)
    instances = tuple(build_instance(ctx, inst, rule_set) for inst in mapping.documents)
    unsupported = tuple(
        UnsupportedRequirement(**u.model_dump(), teks=ctx.clause_text(u.clause_id)) for u in mapping.unsupported
    )
    conditions = tuple(
        ConditionAssignmentSummary(**a.model_dump(), teks=ctx.clause_text(a.clause_id))
        for a in mapping.additional_conditions
    )
    completeness = summarize_candidate(mapping, instances, contract.flags_for(candidate.id))
    return CandidateRequirements(
        **header,  # type: ignore[arg-type]
        instances=instances,
        unsupported=unsupported,
        additional_conditions=conditions,
        completeness=completeness,
    )


def _mapping_by_candidate(mapping_results: Iterable[MappingResult]) -> Mapping[str, MappingResult]:
    by_id: dict[str, MappingResult] = {}
    for result in mapping_results:
        if result.candidate_id in by_id:
            raise ValueError(f"hasil pemetaan ganda untuk kandidat {result.candidate_id}")
        by_id[result.candidate_id] = result
    return by_id


def build_requirements(
    contract: EffectiveLcContract,
    verification: VerificationResult,
    kb_snapshot: KBSnapshot,
    mapping_results: Iterable[MappingResult],
    *,
    rule_set: RuleSet | None = None,
) -> RequirementsResult:
    """Susun :class:`RequirementsResult` dari kontrak dan hasil pemetaan U10.

    ``rule_set`` boleh diberikan jika sudah dipilih sebelumnya (:func:`run_stage2`); jika tidak,
    dipilih dari 31C/40E kontrak memakai ``kb_snapshot`` (melempar ``RuleSetSelectionError``).
    """
    if rule_set is None:
        rule_set = select_rule_set(contract, kb_snapshot)
    knowledge = kb_snapshot.extraction
    by_id = _mapping_by_candidate(mapping_results)
    candidates = tuple(
        build_candidate(contract, c, by_id.get(c.id), rule_set, knowledge) for c in contract.candidates
    )
    overall = summarize_overall([(c.candidate_id, c.completeness) for c in candidates], verification)
    return RequirementsResult(
        lc=contract.identity,
        stamps=RequirementStamps(
            rule_set=rule_set.stamp,
            extraction_kb=knowledge.stamp,
            kb_snapshot_sha256=kb_snapshot.content_sha256,
            parser_version=contract.stamps.parser_version,
            tahap1_extraction_kb=contract.stamps.extraction_kb,
        ),
        verification=VerificationInfo.from_result(verification),
        candidates=candidates,
        completeness=overall,
        status=overall.status,
    )


# --------------------------------------------------------------------------- Tahap 2 lengkap


def run_stage2(
    contract: EffectiveLcContract,
    verification: VerificationResult,
    kb_snapshot: KBSnapshot,
    session: ClassificationSession | None = None,
) -> RequirementsResult:
    """Tahap 2 (sync): pilih rule set, petakan klausul (U10), lalu susun requirement.

    Rule set dipilih lebih dulu supaya kegagalan pemilihan tidak menghabiskan panggilan LLM.
    """
    rule_set = select_rule_set(contract, kb_snapshot)
    mapping = map_contract(contract, kb_snapshot.extraction, session)
    return build_requirements(contract, verification, kb_snapshot, mapping, rule_set=rule_set)


async def arun_stage2(
    contract: EffectiveLcContract,
    verification: VerificationResult,
    kb_snapshot: KBSnapshot,
    session: ClassificationSession | None = None,
) -> RequirementsResult:
    """Versi async :func:`run_stage2` (klasifikasi klausul berjalan bersamaan)."""
    rule_set = select_rule_set(contract, kb_snapshot)
    mapping = await amap_contract(contract, kb_snapshot.extraction, session)
    return build_requirements(contract, verification, kb_snapshot, mapping, rule_set=rule_set)
