"""Pemetaan klausul 46A ke jenis dokumen (U10, origin R19–R21, R28).

Alur per klausul
----------------

1. Teks klausul dinormalisasi dengan ``normalization.yaml`` (huruf besar, spasi tunggal,
   penggantian literal).
2. Judul diambil dari frasa nomina di awal klausul: awalan ``FULL SET (…) OF`` dibuang, lalu
   teks dipotong pada kata/tanda yang memulai keterangan (``IN``, ``ISSUED``, ``SHOWING``,
   ``INDICATING``, ``MADE``, ``CONSIGNED``, ``STATING``, ``FOR``, ``BY``, koma, kurung, titik
   akhir kalimat, …). Dokumen lain yang disebut setelah judul tidak dihitung.
3. Judul dicocokkan ke sinonim judul KB. Kecocokan terpanjang menang dan kecocokan yang
   bertumpang tindih dibuang, sehingga "E-CERTIFICATE OF ORIGIN" tidak ikut dihitung sebagai
   "CERTIFICATE OF ORIGIN" kedua.
4. Keputusan rule:

   - judul B/L dan klausul memuat pola ``tidak_didukung`` (``CHARTER PARTY``) → daftar tidak
     didukung sebagai ``BL_CHARTER_PARTY`` (AE5);
   - tepat satu jenis dokumen yang didukung → instance dokumen;
   - hanya jenis dokumen yang tidak didukung → daftar tidak didukung;
   - nol kecocokan, atau lebih dari satu jenis dengan setidaknya satu yang didukung →
     classifier LLM (prompt ``klasifikasi_46a``).

5. Jawaban LLM: kode dokumen → instance (sumber ``llm``); ``TIDAK_DIDUKUNG`` → daftar tidak
   didukung + ``perlu_review``; ``TIDAK_TAHU`` (termasuk LLM tidak tersedia, timeout, anggaran
   habis) → ``perlu_review`` tanpa instance.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

from lc_service.contract import ContractClause
from lc_service.kb import ExtractionKnowledge, KeywordPattern
from lc_service.llm import TIDAK_TAHU, Classification
from lc_service.mapping.result import (
    ALASAN_JUDUL_SINONIM,
    ALASAN_JUDUL_TIDAK_DIDUKUNG,
    ALASAN_LLM_DOKUMEN,
    ALASAN_LLM_TIDAK_DIDUKUNG,
    ALASAN_POLA_TIDAK_DIDUKUNG,
    ALASAN_TIDAK_TERKLASIFIKASI,
    TIDAK_DIDUKUNG,
    ClassificationInfo,
    ClauseStatus,
    DocumentInstance,
    UnsupportedDocument,
)

TAG_46A = "46A"
PROMPT_46A = "klasifikasi_46a"

#: Jenis dokumen tidak didukung yang merupakan varian dari jenis yang didukung. Pola
#: ``tidak_didukung`` untuk varian ini berlaku jika judul klausul adalah jenis dasarnya
#: (mis. klausul B/L yang memuat "CHARTER PARTY" di mana saja). Pola untuk jenis lain hanya
#: berlaku jika cocok di dalam judul.
VARIANT_BASE: dict[str, str] = {"BL_CHARTER_PARTY": "BILL_OF_LADING"}

# Awalan "FULL SET", "FULL SET (3/3)", "FULL SET(INCLUDED ...)", diikuti "OF" opsional.
_FULL_SET_RE = re.compile(r"^FULL\s*SETS?\b\s*(?:\([^)]*\)\s*)?(?:OF\b\s*)?")
_LEADING_JUNK_RE = re.compile(r"^[\s+*.:;,\-]+")
# Batas akhir judul: kata yang memulai keterangan dokumen, atau tanda baca pemisah.
_TITLE_END_RE = re.compile(
    r"\s(?:IN|ISSUED|SHOWING|INDICATING|EVIDENCING|MADE|CONSIGNED|STATING|CONFIRMING|CERTIFYING|"
    r"COVERING|FOR|BASED|MARKED|BY|WITH|DULY|DETAILING|SPECIFYING|QUOTING|CONTAINING|BEARING|"
    r"WHICH|THAT)\b"
    r"|[,;:(\"]|\.(?=\s|$)"
)
#: Batas jumlah kata judul jika tidak ada penanda akhir (mencegah klausul panjang tanpa
#: tanda baca ikut dipindai seluruhnya).
MAX_TITLE_WORDS = 14


def normalize(text: str, knowledge: ExtractionKnowledge) -> str:
    return knowledge.normalization.apply(text)


def extract_title(normalized: str) -> str:
    """Frasa nomina di awal klausul 46A (teks sudah dinormalisasi)."""
    text = _LEADING_JUNK_RE.sub("", normalized)
    text = _FULL_SET_RE.sub("", text)
    text = _LEADING_JUNK_RE.sub("", text)
    m = _TITLE_END_RE.search(text)
    title = text[: m.start()] if m else text
    words = title.split()
    return " ".join(words[:MAX_TITLE_WORDS])


# --------------------------------------------------------------------------- sinonim judul


@dataclass(frozen=True, slots=True)
class TitleMatch:
    document_type: str
    synonym: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _Matcher:
    synonyms: tuple[tuple[re.Pattern[str], str, str], ...]
    """(regex, sinonim ternormalisasi, kode dokumen)."""
    supported: frozenset[str]
    known: frozenset[str]


_matchers: dict[str, _Matcher] = {}
_matchers_lock = threading.Lock()
_MAX_MATCHERS = 8


def _matcher(knowledge: ExtractionKnowledge) -> _Matcher:
    key = knowledge.content_sha256
    cached = _matchers.get(key)
    if cached is not None:
        return cached
    entries: list[tuple[re.Pattern[str], str, str]] = []
    for group in knowledge.synonyms.synonyms:
        for title in group.titles:
            norm = normalize(title, knowledge)
            # Batas kata manual (judul bisa diawali/diakhiri tanda baca, mis. "B/L"); bentuk
            # jamak "S" opsional ("INVOICES").
            regex = re.compile(rf"(?<![A-Z0-9]){re.escape(norm)}S?(?![A-Z0-9])")
            entries.append((regex, norm, group.document_type))
    matcher = _Matcher(
        synonyms=tuple(entries),
        supported=frozenset(d.code for d in knowledge.documents.document_types if d.supported),
        known=frozenset(d.code for d in knowledge.documents.document_types),
    )
    with _matchers_lock:
        if len(_matchers) >= _MAX_MATCHERS:
            _matchers.clear()
        _matchers[key] = matcher
    return matcher


def supported_codes(knowledge: ExtractionKnowledge) -> tuple[str, ...]:
    """Kode dokumen yang didukung, dalam urutan katalog KB."""
    return tuple(d.code for d in knowledge.documents.document_types if d.supported)


def labels_46a(knowledge: ExtractionKnowledge) -> tuple[str, ...]:
    """Label classifier 46A: kode dokumen yang didukung + ``TIDAK_DIDUKUNG`` + ``TIDAK_TAHU``."""
    return (*supported_codes(knowledge), TIDAK_DIDUKUNG, TIDAK_TAHU)


def match_title(title: str, knowledge: ExtractionKnowledge) -> tuple[TitleMatch, ...]:
    """Kecocokan sinonim di judul: terpanjang menang, tanpa tumpang tindih, urut posisi."""
    found: list[TitleMatch] = []
    for regex, synonym, code in _matcher(knowledge).synonyms:
        for m in regex.finditer(title):
            found.append(TitleMatch(code, synonym, m.start(), m.end()))
    found.sort(key=lambda t: (-(t.end - t.start), t.start))
    chosen: list[TitleMatch] = []
    for cand in found:
        if all(cand.end <= c.start or cand.start >= c.end for c in chosen):
            chosen.append(cand)
    chosen.sort(key=lambda t: t.start)
    return tuple(chosen)


def _distinct_codes(matches: tuple[TitleMatch, ...]) -> tuple[str, ...]:
    codes: list[str] = []
    for m in matches:
        if m.document_type not in codes:
            codes.append(m.document_type)
    return tuple(codes)


def unsupported_variant(
    full_text: str, title: str, base_codes: tuple[str, ...], knowledge: ExtractionKnowledge
) -> KeywordPattern | None:
    """Pola ``tidak_didukung`` pertama yang berlaku untuk klausul ini (lihat :data:`VARIANT_BASE`)."""
    for pattern in knowledge.patterns.tidak_didukung:
        base = VARIANT_BASE.get(pattern.document_type or "")
        if base is not None and base in base_codes and pattern.search(full_text):
            return pattern
        if pattern.search(title):
            return pattern
    return None


# --------------------------------------------------------------------------- keputusan


@dataclass(frozen=True, slots=True)
class LlmRequest:
    text: str
    labels: tuple[str, ...]
    prompt_id: str


@dataclass(frozen=True, slots=True)
class DocumentDecision:
    """Keputusan akhir untuk satu klausul 46A."""

    status: ClauseStatus
    instance: DocumentInstance | None = None
    unsupported: UnsupportedDocument | None = None


@dataclass(frozen=True, slots=True)
class PendingDocument:
    """Klausul 46A yang butuh classifier."""

    clause: ContractClause
    normalized: str
    title: str
    matches: tuple[TitleMatch, ...]
    request: LlmRequest


def _status(
    clause: ContractClause,
    status: str,
    source: str,
    reason: str,
    review: bool,
    classification: ClassificationInfo | None = None,
) -> ClauseStatus:
    return ClauseStatus(
        clause_id=clause.id,
        tag=TAG_46A,
        status=status,  # type: ignore[arg-type]
        source=source,  # type: ignore[arg-type]
        reason=reason,
        perlu_review=review,
        classification=classification,
    )


def _unsupported(
    clause: ContractClause,
    *,
    document_types: tuple[str, ...],
    matched: str | None,
    reason: str,
    source: str,
    classification: ClassificationInfo | None = None,
    review: bool = False,
) -> DocumentDecision:
    entry = UnsupportedDocument(
        clause_id=clause.id,
        tag=TAG_46A,
        document_types=document_types,
        matched=matched,
        reason=reason,
        source=source,  # type: ignore[arg-type]
        menggantikan=clause.menggantikan,
        classification=classification,
        perlu_review=review,
    )
    status = "perlu_review" if review else "tidak_didukung"
    return DocumentDecision(status=_status(clause, status, source, reason, review, classification), unsupported=entry)


def _instance(
    clause: ContractClause,
    code: str,
    *,
    title: str,
    matched: str | None,
    reason: str,
    source: str,
    classification: ClassificationInfo | None = None,
) -> DocumentDecision:
    instance = DocumentInstance(
        document_type=code,
        clause_id=clause.id,
        menggantikan=clause.menggantikan,
        source=source,  # type: ignore[arg-type]
        reason=reason,
        title=title,
        matched=matched,
        classification=classification,
    )
    return DocumentDecision(
        status=_status(clause, "terpetakan", source, reason, False, classification), instance=instance
    )


def plan_document_clause(
    clause: ContractClause, knowledge: ExtractionKnowledge
) -> DocumentDecision | PendingDocument:
    """Keputusan rule untuk satu klausul 46A, atau permintaan classifier jika rule tidak cukup."""
    normalized = normalize(clause.body, knowledge)
    title = extract_title(normalized)
    matches = match_title(title, knowledge)
    codes = _distinct_codes(matches)
    supported = _matcher(knowledge).supported
    supported_hits = tuple(c for c in codes if c in supported)

    pattern = unsupported_variant(normalized, title, supported_hits if len(supported_hits) == 1 else (), knowledge)
    if pattern is not None:
        return _unsupported(
            clause,
            document_types=(pattern.document_type or "",),
            matched=pattern.id,
            reason=ALASAN_POLA_TIDAK_DIDUKUNG,
            source="rule",
        )
    if len(codes) == 1 and supported_hits:
        match = matches[0] if len(matches) == 1 else max(matches, key=lambda m: m.end - m.start)
        return _instance(
            clause, codes[0], title=title, matched=match.synonym, reason=ALASAN_JUDUL_SINONIM, source="rule"
        )
    if codes and not supported_hits:
        return _unsupported(
            clause,
            document_types=codes,
            matched=" | ".join(m.synonym for m in matches),
            reason=ALASAN_JUDUL_TIDAK_DIDUKUNG,
            source="rule",
        )
    return PendingDocument(
        clause=clause,
        normalized=normalized,
        title=title,
        matches=matches,
        request=LlmRequest(text=clause.body, labels=labels_46a(knowledge), prompt_id=PROMPT_46A),
    )


def resolve_document_clause(
    pending: PendingDocument, classification: Classification, knowledge: ExtractionKnowledge
) -> DocumentDecision:
    """Keputusan akhir dari jawaban classifier untuk klausul 46A."""
    clause = pending.clause
    info = ClassificationInfo.from_classification(classification)
    label = classification.label
    supported = _matcher(knowledge).supported
    if label in supported:
        pattern = unsupported_variant(pending.normalized, pending.title, (label,), knowledge)
        if pattern is not None:
            # Rule charter party tetap berlaku walau LLM menjawab B/L.
            return _unsupported(
                clause,
                document_types=(pattern.document_type or "",),
                matched=pattern.id,
                reason=ALASAN_POLA_TIDAK_DIDUKUNG,
                source="rule",
                classification=info,
            )
        return _instance(
            clause, label, title=pending.title, matched=None, reason=ALASAN_LLM_DOKUMEN, source="llm", classification=info
        )
    if label == TIDAK_DIDUKUNG:
        codes = tuple(c for c in _distinct_codes(pending.matches) if c not in supported)
        return _unsupported(
            clause,
            document_types=codes,
            matched=None,
            reason=ALASAN_LLM_TIDAK_DIDUKUNG,
            source="llm",
            classification=info,
            review=True,
        )
    return DocumentDecision(status=_status(clause, "perlu_review", "llm", ALASAN_TIDAK_TERKLASIFIKASI, True, info))
