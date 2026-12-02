"""Tautan klausul 47A ke tag LC, per kandidat setelah amandemen (origin R15, AE7).

Dua arah pola dari knowledge ekstraksi (``extraction/patterns.yaml``):

- ``rujukan_tag`` dipindai pada setiap klausul 47A aktif. Kecocokan menautkan klausul ke tag
  (dari grup regex ``tag`` atau field ``tag`` pola), misalnya "BENEFICIARY'S ADDRESS" → 59,
  "NOTWITHSTANDING FIELD 48" → 48, "5PCT MORE OR LESS" → 39A.
- ``rujukan_47a`` dipindai pada nilai field dan pihak kanonik. Nilai yang berbunyi
  "ADD SEE 47A"/"REFER TO F47A" menandai tautannya sebagai ``referenced_from_tag``; jika tidak
  ada klausul 47A yang tertaut ke tag itu, kandidat diberi flag
  :data:`FLAG_RUJUKAN_47A_TANPA_KLAUSUL`.

Nilai yang tertaut (field atau pihak) mendapat provenance ``47A:<clause-id>`` dan flag
``perlu_review``. Jika nilai itu diubah amandemen yang lebih baru dari klausul 47A-nya,
kandidat diberi flag :data:`FLAG_47A_TERTAUT_KE_NILAI_DIAMANDEMEN` (klausul mungkin
bertentangan setelah amandemen, R14).

Teks dinormalisasi dengan ``normalization.yaml`` sebelum dicocokkan, sehingga pergantian baris
tidak memutus frasa. Modul ini murni.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from lc_service.amend.model import (
    Candidate,
    ClauseLink,
    EffectiveClause,
    EffectiveField,
    EffectiveParty,
    Flag,
    Provenance,
)
from lc_service.clauses import PERLU_REVIEW
from lc_service.kb import ExtractionKnowledge

FLAG_TERTAUT_47A = "tertaut_47a"
FLAG_RUJUKAN_47A_TANPA_KLAUSUL = "rujukan_47a_tanpa_klausul"
FLAG_47A_TERTAUT_KE_NILAI_DIAMANDEMEN = "klausul_47a_tertaut_ke_nilai_diamandemen"

_APPLICANT_TAGS = frozenset({"50", "50N", "50S", "50T", "50P", "50R"})
_BENEFICIARY_TAGS = frozenset({"59", "59N", "59S", "59T", "59P", "59R"})
APPLICANT_KEY = "50"
BENEFICIARY_KEY = "59"


def canonical_tag(tag: str) -> str:
    """Tag pihak (format lama atau SR2026) menjadi ``50``/``59``; tag lain apa adanya."""
    tag = tag.upper()
    if tag in _APPLICANT_TAGS:
        return APPLICANT_KEY
    if tag in _BENEFICIARY_TAGS:
        return BENEFICIARY_KEY
    return tag


def find_tag_links(
    clauses: Iterable[EffectiveClause], knowledge: ExtractionKnowledge
) -> dict[tuple[str, str], tuple[str, ...]]:
    """``{(clause_id, tag kanonik): (pattern_id, ...)}`` untuk klausul 47A aktif."""
    found: dict[tuple[str, str], list[str]] = {}
    normalize = knowledge.normalization.apply
    for clause in clauses:
        if clause.tag != "47A" or not clause.active:
            continue
        text = normalize(clause.body)
        for pattern in knowledge.patterns.rujukan_tag:
            match = pattern.search(text)
            if match is None:
                continue
            raw_tag = pattern.tag if pattern.tag is not None else match.group("tag")
            found.setdefault((clause.id, canonical_tag(raw_tag)), []).append(pattern.id)
    return {key: tuple(ids) for key, ids in found.items()}


def references_47a(text: str, knowledge: ExtractionKnowledge) -> tuple[str, ...]:
    """ID pola ``rujukan_47a`` yang cocok dengan ``text``."""
    normalized = knowledge.normalization.apply(text)
    return tuple(p.id for p in knowledge.patterns.rujukan_47a if p.search(normalized))


def _resolve_fields(tag: str, fields: Iterable[EffectiveField]) -> list[str]:
    tags = [f.tag for f in fields]
    if tag in tags:
        return [tag]
    if len(tag) == 2:  # "FIELD 39" → 39A/39C
        return [t for t in tags if len(t) == 3 and t.startswith(tag)]
    return []


def _amendments(provenance: Iterable[Provenance]) -> int:
    return max((p.amendment or 0 for p in provenance if p.kind == "amandemen"), default=0)


def apply_crossref(candidate: Candidate, knowledge: ExtractionKnowledge) -> Candidate:
    """Tautkan klausul 47A kandidat ke tag dan tandai nilai yang terdampak."""
    parties: dict[str, EffectiveParty | None] = {
        APPLICANT_KEY: candidate.applicant,
        BENEFICIARY_KEY: candidate.beneficiary,
    }
    referencing: set[str] = set()
    for f in candidate.fields:
        if references_47a(f.raw, knowledge):
            referencing.add(f.tag)
    for key, party in parties.items():
        if party is not None and references_47a(party.party.comparable_text(), knowledge):
            referencing.add(key)

    clauses = {c.id: c for c in candidate.clauses}
    fields = list(candidate.fields)
    links: list[ClauseLink] = []
    flags: list[Flag] = []
    linked_keys: set[str] = set()

    for (clause_id, tag), pattern_ids in find_tag_links(candidate.clauses, knowledge).items():
        clause = clauses[clause_id]
        provenance = Provenance.of_clause_47a(clause_id)
        clause_amendment = _amendments(clause.provenance)
        if tag in parties:
            targets = [tag] if parties[tag] is not None else []
        else:
            targets = _resolve_fields(tag, fields)
        linked_keys.update(targets)
        links.append(
            ClauseLink(
                clause_id=clause_id,
                tag=tag,
                pattern_ids=pattern_ids,
                referenced_from_tag=bool(referencing & {tag, *targets}),
                target_present=bool(targets),
            )
        )
        for target in targets:
            if target in parties:
                party = parties[target]
                assert party is not None
                target_amendment = _amendments(party.provenance)
                parties[target] = _mark_party(party, provenance)
            else:
                index = next(i for i, f in enumerate(fields) if f.tag == target)
                target_amendment = _amendments(fields[index].provenance)
                fields[index] = _mark_field(fields[index], provenance)
            if target_amendment > clause_amendment:
                flags.append(
                    Flag(
                        FLAG_47A_TERTAUT_KE_NILAI_DIAMANDEMEN,
                        amendment=target_amendment,
                        tag=target,
                        clause_id=clause_id,
                        detail="Nilai tag diubah amandemen, tetapi klausul 47A yang merujuknya tidak.",
                    )
                )

    for tag in sorted(referencing - linked_keys):
        flags.append(
            Flag(
                FLAG_RUJUKAN_47A_TANPA_KLAUSUL,
                tag=tag,
                detail="Nilai tag merujuk ke 47A, tetapi tidak ada klausul 47A yang tertaut.",
            )
        )
        if tag in parties and parties[tag] is not None:
            party = parties[tag]
            assert party is not None
            parties[tag] = replace(party, flags=_add(party.flags, PERLU_REVIEW))
        else:
            index = next((i for i, f in enumerate(fields) if f.tag == tag), None)
            if index is not None:
                fields[index] = replace(fields[index], flags=_add(fields[index].flags, PERLU_REVIEW))

    return replace(
        candidate,
        fields=tuple(fields),
        applicant=parties[APPLICANT_KEY],
        beneficiary=parties[BENEFICIARY_KEY],
        links=tuple(links),
        flags=tuple(dict.fromkeys((*candidate.flags, *flags))),
    )


def _add(flags: tuple[str, ...], *extra: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*flags, *extra)))


def _mark_field(f: EffectiveField, provenance: Provenance) -> EffectiveField:
    return replace(
        f,
        provenance=tuple(dict.fromkeys((*f.provenance, provenance))),
        flags=_add(f.flags, FLAG_TERTAUT_47A, PERLU_REVIEW),
    )


def _mark_party(p: EffectiveParty, provenance: Provenance) -> EffectiveParty:
    return replace(
        p,
        provenance=tuple(dict.fromkeys((*p.provenance, provenance))),
        flags=_add(p.flags, FLAG_TERTAUT_47A, PERLU_REVIEW),
    )
