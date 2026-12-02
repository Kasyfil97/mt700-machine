"""Orkestrasi pemetaan per kandidat: rule dulu, lalu classifier untuk sisa klausul (U10).

Klausul terhapus (``state == "dihapus"``) tidak dipetakan. Klasifikasi dipakai ulang lintas
kandidat lewat cache :class:`~lc_service.llm.ClassificationSession` (kunci: teks klausul +
prompt + himpunan label), jadi klausul yang sama di beberapa kandidat hanya memicu satu
panggilan. Tanpa session (LLM tidak dikonfigurasi) setiap klausul yang butuh classifier
diperlakukan sebagai ``TIDAK_TAHU`` berstatus ``tidak_tersedia``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from lc_service.contract import ContractCandidate, EffectiveLcContract
from lc_service.kb import ExtractionKnowledge
from lc_service.llm import TIDAK_TAHU, Classification, ClassificationSession, ClassificationStatus
from lc_service.llm.classifier import prompt_sha256
from lc_service.mapping.additional_conditions import (
    TAG_47A,
    ConditionDecision,
    PendingCondition,
    plan_condition_clause,
    resolve_condition_clause,
)
from lc_service.mapping.documents import (
    TAG_46A,
    DocumentDecision,
    LlmRequest,
    PendingDocument,
    plan_document_clause,
    resolve_document_clause,
)
from lc_service.mapping.result import MappingResult

ALASAN_LLM_TIDAK_DIKONFIGURASI = "llm_tidak_dikonfigurasi"

_Plan = DocumentDecision | PendingDocument | ConditionDecision | PendingCondition


def unavailable_classification(knowledge: ExtractionKnowledge, prompt_id: str) -> Classification:
    """``TIDAK_TAHU`` tanpa memanggil model (tidak ada session classifier)."""
    template = knowledge.prompts.get(prompt_id)
    return Classification(
        label=TIDAK_TAHU,
        keyakinan=None,
        status=ClassificationStatus.TIDAK_TERSEDIA,
        model_id=None,
        prompt_id=prompt_id,
        prompt_version=template.version if template is not None else None,
        prompt_sha256=prompt_sha256(template) if template is not None else None,
        alasan=ALASAN_LLM_TIDAK_DIKONFIGURASI,
    )


def _plan(candidate: ContractCandidate, knowledge: ExtractionKnowledge) -> list[_Plan]:
    plans: list[_Plan] = [plan_document_clause(c, knowledge) for c in candidate.clauses_for(TAG_46A)]
    plans.extend(
        plan_condition_clause(c, knowledge, links=candidate.links) for c in candidate.clauses_for(TAG_47A)
    )
    return plans


def _requests(plans: Sequence[_Plan]) -> list[LlmRequest]:
    return [p.request for p in plans if isinstance(p, PendingDocument | PendingCondition)]


def _assemble(
    candidate_id: str,
    plans: Sequence[_Plan],
    classifications: Sequence[Classification],
    knowledge: ExtractionKnowledge,
) -> MappingResult:
    answers = iter(classifications)
    documents, unsupported, assignments, statuses = [], [], [], []
    for plan in plans:
        if isinstance(plan, PendingDocument):
            plan = resolve_document_clause(plan, next(answers), knowledge)
        elif isinstance(plan, PendingCondition):
            plan = resolve_condition_clause(plan, next(answers), knowledge)
        statuses.append(plan.status)
        if isinstance(plan, DocumentDecision):
            if plan.instance is not None:
                documents.append(plan.instance)
            if plan.unsupported is not None:
                unsupported.append(plan.unsupported)
        else:
            assignments.append(plan.assignment)
            if plan.unsupported is not None:
                unsupported.append(plan.unsupported)
    return MappingResult(
        candidate_id=candidate_id,
        documents=tuple(documents),
        unsupported=tuple(unsupported),
        additional_conditions=tuple(assignments),
        statuses=tuple(statuses),
    )


def map_candidate(
    candidate: ContractCandidate,
    knowledge: ExtractionKnowledge,
    session: ClassificationSession | None = None,
) -> MappingResult:
    """Pemetaan 46A/47A satu kandidat (jalur sync)."""
    plans = _plan(candidate, knowledge)
    results = [
        session.classify(r.text, r.labels, prompt_id=r.prompt_id)
        if session is not None
        else unavailable_classification(knowledge, r.prompt_id)
        for r in _requests(plans)
    ]
    return _assemble(candidate.id, plans, results, knowledge)


async def amap_candidate(
    candidate: ContractCandidate,
    knowledge: ExtractionKnowledge,
    session: ClassificationSession | None = None,
) -> MappingResult:
    """Pemetaan 46A/47A satu kandidat (jalur async; klausul diklasifikasikan bersamaan)."""
    plans = _plan(candidate, knowledge)
    requests = _requests(plans)
    if session is None:
        results = [unavailable_classification(knowledge, r.prompt_id) for r in requests]
    else:
        results = list(
            await asyncio.gather(*(session.aclassify(r.text, r.labels, prompt_id=r.prompt_id) for r in requests))
        )
    return _assemble(candidate.id, plans, results, knowledge)


def _candidates(contract: EffectiveLcContract, include_cancelled: bool) -> tuple[ContractCandidate, ...]:
    return contract.candidates if include_cancelled else contract.active_candidates


def map_contract(
    contract: EffectiveLcContract,
    knowledge: ExtractionKnowledge,
    session: ClassificationSession | None = None,
    *,
    include_cancelled: bool = False,
) -> tuple[MappingResult, ...]:
    """Pemetaan semua kandidat aktif (kandidat dibatalkan hanya menjadi penanda di U11)."""
    return tuple(map_candidate(c, knowledge, session) for c in _candidates(contract, include_cancelled))


async def amap_contract(
    contract: EffectiveLcContract,
    knowledge: ExtractionKnowledge,
    session: ClassificationSession | None = None,
    *,
    include_cancelled: bool = False,
) -> tuple[MappingResult, ...]:
    """Versi async :func:`map_contract`. Kandidat diproses bersamaan; klausul yang sama
    lintas kandidat hanya diklasifikasikan sekali (session menggabungkan permintaan)."""
    return tuple(
        await asyncio.gather(*(amap_candidate(c, knowledge, session) for c in _candidates(contract, include_cancelled)))
    )
