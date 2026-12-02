"""Pembangun kandidat sintetis dan session classifier palsu untuk test pemetaan (U10).

Semua teks klausul di test ini sintetis (bukan teks sampel nasabah).
"""

from __future__ import annotations

from collections.abc import Iterable

from lc_service.contract import ContractCandidate, ContractClause, ContractLink
from lc_service.kb import ExtractionKnowledge
from lc_service.llm import ClassificationSession, FakeClassifier
from tests.unit.amend.fixtures import repo_knowledge

__all__ = ["candidate", "clause", "cond", "doc", "knowledge", "link", "reply", "session"]


def knowledge() -> ExtractionKnowledge:
    return repo_knowledge()


def clause(
    tag: str,
    ordinal: int,
    body: str,
    *,
    source: str = "v0",
    state: str = "aktif",
    menggantikan: tuple[str, ...] = (),
) -> ContractClause:
    return ContractClause(
        id=f"{source}:{tag}:{ordinal}",
        source=source,
        tag=tag,
        ordinal=ordinal,
        marker=None,
        number=None,
        lines=tuple(body.split("\n")),
        body=body,
        provenance=(source,),
        state=state,  # type: ignore[arg-type]
        removed_by=1 if state == "dihapus" else None,
        removal="delete" if state == "dihapus" else None,
        menggantikan=menggantikan,
    )


def doc(ordinal: int, body: str, **kwargs: object) -> ContractClause:
    return clause("46A", ordinal, body, **kwargs)  # type: ignore[arg-type]


def cond(ordinal: int, body: str, **kwargs: object) -> ContractClause:
    return clause("47A", ordinal, body, **kwargs)  # type: ignore[arg-type]


def link(clause_id: str, tag: str, *pattern_ids: str) -> ContractLink:
    return ContractLink(
        clause_id=clause_id, tag=tag, pattern_ids=pattern_ids, referenced_from_tag=True, target_present=True
    )


def candidate(
    *clauses: ContractClause, links: Iterable[ContractLink] = (), candidate_id: str = "k0"
) -> ContractCandidate:
    return ContractCandidate(
        id=candidate_id,
        label="v0",
        pending_applied=0,
        status="aktif",
        clauses=tuple(clauses),
        links=tuple(links),
    )


def reply(label: str, keyakinan: float = 0.95) -> str:
    return f'{{"label": "{label}", "keyakinan": {keyakinan}}}'


def session(fake: FakeClassifier, **kwargs: object) -> ClassificationSession:
    return ClassificationSession(fake, knowledge().prompts, **kwargs)  # type: ignore[arg-type]
