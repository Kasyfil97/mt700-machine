"""Penerapan klausul 47A ke dokumen (U10, origin R21, R22, R29).

Urutan keputusan per klausul (teks dinormalisasi dengan ``normalization.yaml``):

1. Pola ``tidak_didukung`` (``CHARTER PARTY``) tanpa penolakan ("NOT ACCEPTABLE", …) →
   klausul menyatakan charter party B/L dapat diterima: dicatat di daftar tidak didukung,
   status ``tidak_berlaku`` (rule). Jika ditolak ("CHARTER PARTY B/L NOT ACCEPTABLE"),
   klausul diteruskan ke langkah berikutnya seperti klausul B/L biasa.
2. Pola ``semua_dokumen`` → semua dokumen, ``diterapkan`` (rule; AE13).
3. Pola ``dokumen`` → jenis dokumen yang disebut (yang didukung), ``diterapkan`` (rule). Jika
   pola hanya menyebut jenis yang tidak didukung → ``tidak_berlaku`` (rule).
4. Klausul yang oleh Tahap 1 hanya ditautkan ke tag pihak (50*/59*, mis. "BENEFICIARY'S
   ADDRESS: …", "FIELD 59 CONTINUED") → ``tidak_berlaku`` (rule). Isinya sudah masuk ke pihak
   kanonik dengan provenance ``47A:<clause-id>``.
5. Selain itu → classifier (prompt ``klasifikasi_47a``) dengan label kode dokumen yang
   didukung + ``SEMUA_DOKUMEN`` + ``TIDAK_DIDUKUNG`` + ``TIDAK_TAHU``:

   - kode dokumen → ``diterapkan`` ke dokumen itu (sumber ``llm``);
   - ``SEMUA_DOKUMEN`` → semua dokumen + ``perlu_review``;
   - ``TIDAK_DIDUKUNG`` (dokumen lain atau bukan syarat dokumen) → tidak diterapkan +
     ``perlu_review``;
   - ``TIDAK_TAHU`` / LLM tidak tersedia / timeout / anggaran habis → semua dokumen +
     ``perlu_review`` (R29: default ke semua dokumen).

Keputusan LLM yang mempersempit (``TIDAK_DIDUKUNG``) atau memperluas (``SEMUA_DOKUMEN``)
requirement selalu diberi ``perlu_review`` sehingga statusnya ``perlu_review``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from lc_service.contract import ContractClause, ContractLink
from lc_service.kb import ExtractionKnowledge
from lc_service.llm import TIDAK_TAHU, Classification
from lc_service.mapping.documents import LlmRequest, normalize, supported_codes
from lc_service.mapping.result import (
    ALASAN_LANJUTAN_PIHAK,
    ALASAN_LLM_DOKUMEN,
    ALASAN_LLM_SEMUA_DOKUMEN,
    ALASAN_LLM_TIDAK_DIDUKUNG,
    ALASAN_POLA_DOKUMEN,
    ALASAN_POLA_DOKUMEN_TIDAK_DIDUKUNG,
    ALASAN_POLA_SEMUA_DOKUMEN,
    ALASAN_POLA_TIDAK_DIDUKUNG,
    ALASAN_TIDAK_TERKLASIFIKASI,
    SEMUA_DOKUMEN,
    TIDAK_DIDUKUNG,
    AdditionalConditionAssignment,
    ClassificationInfo,
    ClauseStatus,
    UnsupportedDocument,
)

TAG_47A = "47A"
PROMPT_47A = "klasifikasi_47a"

#: Penolakan di klausul charter party ("CHARTER PARTY B/L NOT ACCEPTABLE"): klausul tidak
#: menyatakan charter party B/L dapat diterima, jadi tidak masuk daftar tidak didukung.
_NEGATION_RE = re.compile(
    r"\bNOT\s+(?:BE\s+)?(?:ACCEPTABLE|ACCEPTED|ALLOWED|PERMITTED)\b|\bUNACCEPTABLE\b|\bPROHIBITED\b"
)
#: Tag pihak (format lama dan SR2026).
_PARTY_TAG_RE = re.compile(r"^(?:50|59)[A-Z]?$")


def labels_47a(knowledge: ExtractionKnowledge) -> tuple[str, ...]:
    """Label classifier 47A sesuai prompt ``klasifikasi_47a``."""
    return (*supported_codes(knowledge), SEMUA_DOKUMEN, TIDAK_DIDUKUNG, TIDAK_TAHU)


@dataclass(frozen=True, slots=True)
class ConditionDecision:
    status: ClauseStatus
    assignment: AdditionalConditionAssignment
    unsupported: UnsupportedDocument | None = None


@dataclass(frozen=True, slots=True)
class PendingCondition:
    clause: ContractClause
    request: LlmRequest


def _decision(
    clause: ContractClause,
    *,
    status: str,
    source: str,
    reason: str,
    targets: tuple[str, ...] = (),
    all_documents: bool = False,
    pattern_ids: tuple[str, ...] = (),
    mentioned: tuple[str, ...] = (),
    classification: ClassificationInfo | None = None,
    review: bool = False,
    unsupported: UnsupportedDocument | None = None,
) -> ConditionDecision:
    final_status = "perlu_review" if review else status
    assignment = AdditionalConditionAssignment(
        clause_id=clause.id,
        targets=targets,
        all_documents=all_documents,
        status=final_status,  # type: ignore[arg-type]
        source=source,  # type: ignore[arg-type]
        reason=reason,
        pattern_ids=pattern_ids,
        mentioned_types=mentioned,
        classification=classification,
        perlu_review=review,
    )
    clause_status = ClauseStatus(
        clause_id=clause.id,
        tag=TAG_47A,
        status=final_status,  # type: ignore[arg-type]
        source=source,  # type: ignore[arg-type]
        reason=reason,
        perlu_review=review,
        classification=classification,
    )
    return ConditionDecision(status=clause_status, assignment=assignment, unsupported=unsupported)


def plan_condition_clause(
    clause: ContractClause,
    knowledge: ExtractionKnowledge,
    *,
    links: Iterable[ContractLink] = (),
) -> ConditionDecision | PendingCondition:
    """Keputusan rule untuk satu klausul 47A, atau permintaan classifier.

    ``links`` adalah tautan 47A → tag dari Tahap 1 untuk klausul ini.
    """
    text = normalize(clause.body, knowledge)
    supported = frozenset(supported_codes(knowledge))

    if not _NEGATION_RE.search(text):
        for pattern in knowledge.patterns.tidak_didukung:
            if pattern.search(text):
                entry = UnsupportedDocument(
                    clause_id=clause.id,
                    tag=TAG_47A,
                    document_types=(pattern.document_type or "",),
                    matched=pattern.id,
                    reason=ALASAN_POLA_TIDAK_DIDUKUNG,
                    source="rule",
                )
                return _decision(
                    clause,
                    status="tidak_berlaku",
                    source="rule",
                    reason=ALASAN_POLA_TIDAK_DIDUKUNG,
                    pattern_ids=(pattern.id,),
                    unsupported=entry,
                )

    all_hits = tuple(p.id for p in knowledge.patterns.semua_dokumen if p.search(text))
    doc_hits = [p for p in knowledge.patterns.dokumen if p.search(text)]
    mentioned: list[str] = []
    for p in doc_hits:
        if p.document_type and p.document_type not in mentioned:
            mentioned.append(p.document_type)
    if all_hits:
        return _decision(
            clause,
            status="diterapkan",
            source="rule",
            reason=ALASAN_POLA_SEMUA_DOKUMEN,
            all_documents=True,
            pattern_ids=(*all_hits, *(p.id for p in doc_hits)),
            mentioned=tuple(mentioned),
        )
    if doc_hits:
        targets = tuple(code for code in mentioned if code in supported)
        if targets:
            return _decision(
                clause,
                status="diterapkan",
                source="rule",
                reason=ALASAN_POLA_DOKUMEN,
                targets=targets,
                pattern_ids=tuple(p.id for p in doc_hits),
                mentioned=tuple(mentioned),
            )
        return _decision(
            clause,
            status="tidak_berlaku",
            source="rule",
            reason=ALASAN_POLA_DOKUMEN_TIDAK_DIDUKUNG,
            pattern_ids=tuple(p.id for p in doc_hits),
            mentioned=tuple(mentioned),
        )

    clause_links = [link for link in links if link.clause_id == clause.id]
    if clause_links and all(_PARTY_TAG_RE.match(link.tag) for link in clause_links):
        return _decision(
            clause,
            status="tidak_berlaku",
            source="rule",
            reason=ALASAN_LANJUTAN_PIHAK,
            pattern_ids=tuple(dict.fromkeys(pid for link in clause_links for pid in link.pattern_ids)),
        )

    return PendingCondition(
        clause=clause, request=LlmRequest(text=clause.body, labels=labels_47a(knowledge), prompt_id=PROMPT_47A)
    )


def resolve_condition_clause(
    pending: PendingCondition, classification: Classification, knowledge: ExtractionKnowledge
) -> ConditionDecision:
    """Keputusan akhir dari jawaban classifier untuk klausul 47A."""
    clause = pending.clause
    info = ClassificationInfo.from_classification(classification)
    label = classification.label
    if label in supported_codes(knowledge):
        return _decision(
            clause,
            status="diterapkan",
            source="llm",
            reason=ALASAN_LLM_DOKUMEN,
            targets=(label,),
            classification=info,
        )
    if label == SEMUA_DOKUMEN:
        return _decision(
            clause,
            status="diterapkan",
            source="llm",
            reason=ALASAN_LLM_SEMUA_DOKUMEN,
            all_documents=True,
            classification=info,
            review=True,
        )
    if label == TIDAK_DIDUKUNG:
        return _decision(
            clause,
            status="tidak_berlaku",
            source="llm",
            reason=ALASAN_LLM_TIDAK_DIDUKUNG,
            classification=info,
            review=True,
        )
    return _decision(
        clause,
        status="diterapkan",
        source="llm",
        reason=ALASAN_TIDAK_TERKLASIFIKASI,
        all_documents=True,
        classification=info,
        review=True,
    )
