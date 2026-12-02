"""Model hasil pemetaan klausul 46A/47A ke dokumen per kandidat (U10, origin R19–R22, R28, R29).

Semua model frozen dan bisa diserialisasi ke JSON (dipakai builder requirement U11 dan
respons API). Setiap keputusan mencatat sumbernya (``rule`` atau ``llm``) beserta metadata
klasifikasi LLM jika ada (R41).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from lc_service.llm import Classification

DecisionSource = Literal["rule", "llm"]

Status46A = Literal["terpetakan", "tidak_didukung", "perlu_review"]
Status47A = Literal["diterapkan", "tidak_berlaku", "perlu_review"]

SEMUA_DOKUMEN = "SEMUA_DOKUMEN"
TIDAK_DIDUKUNG = "TIDAK_DIDUKUNG"
FLAG_PERLU_REVIEW = "perlu_review"

# --- kode alasan keputusan (kode mesin, stabil) ---------------------------------------

#: 46A: judul cocok dengan tepat satu jenis dokumen yang didukung.
ALASAN_JUDUL_SINONIM = "judul_sinonim"
#: 46A: judul hanya cocok dengan jenis dokumen yang tidak didukung.
ALASAN_JUDUL_TIDAK_DIDUKUNG = "judul_tidak_didukung"
#: 46A/47A: pola ``tidak_didukung`` (charter party) mengarahkan klausul ke daftar tidak didukung.
ALASAN_POLA_TIDAK_DIDUKUNG = "pola_tidak_didukung"
#: 47A: pola ``semua_dokumen``.
ALASAN_POLA_SEMUA_DOKUMEN = "pola_semua_dokumen"
#: 47A: pola ``dokumen`` yang menyebut jenis dokumen yang didukung.
ALASAN_POLA_DOKUMEN = "pola_dokumen"
#: 47A: pola ``dokumen`` hanya menyebut jenis dokumen yang tidak didukung.
ALASAN_POLA_DOKUMEN_TIDAK_DIDUKUNG = "pola_dokumen_tidak_didukung"
#: 47A: klausul hanya melanjutkan data applicant/beneficiary (tautan 47A → tag pihak dari Tahap 1).
ALASAN_LANJUTAN_PIHAK = "lanjutan_pihak"
#: Keputusan dari LLM: label jenis dokumen.
ALASAN_LLM_DOKUMEN = "llm_dokumen"
#: Keputusan dari LLM: ``TIDAK_DIDUKUNG``.
ALASAN_LLM_TIDAK_DIDUKUNG = "llm_tidak_didukung"
#: Keputusan dari LLM: ``SEMUA_DOKUMEN`` (47A).
ALASAN_LLM_SEMUA_DOKUMEN = "llm_semua_dokumen"
#: Tidak terklasifikasi: ``TIDAK_TAHU``, LLM tidak tersedia, timeout, atau anggaran habis.
ALASAN_TIDAK_TERKLASIFIKASI = "tidak_terklasifikasi"


class MappingModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ClassificationInfo(MappingModel):
    """Metadata klasifikasi LLM yang dicatat per klausul (R41)."""

    label: str
    keyakinan: float | None
    status: str
    model_id: str | None
    prompt_id: str
    prompt_version: str | None
    prompt_sha256: str | None
    alasan: str | None = None
    label_model: str | None = None
    teks_dipotong: bool = False

    @classmethod
    def from_classification(cls, c: Classification) -> ClassificationInfo:
        return cls(
            label=c.label,
            keyakinan=c.keyakinan,
            status=c.status.value,
            model_id=c.model_id,
            prompt_id=c.prompt_id,
            prompt_version=c.prompt_version,
            prompt_sha256=c.prompt_sha256,
            alasan=c.alasan,
            label_model=c.label_model,
            teks_dipotong=c.teks_dipotong,
        )


class DocumentInstance(MappingModel):
    """Satu instance dokumen yang didukung, berasal dari satu klausul 46A (origin R24)."""

    document_type: str
    clause_id: str
    #: Tautan ``menggantikan`` dari Tahap 1 (klausul amandemen yang menggantikan klausul lama).
    menggantikan: tuple[str, ...] = ()
    source: DecisionSource
    reason: str
    #: Teks judul (frasa nomina awal, ternormalisasi) yang dipakai untuk pencocokan.
    title: str
    #: Sinonim judul yang cocok (keputusan rule).
    matched: str | None = None
    classification: ClassificationInfo | None = None
    perlu_review: bool = False

    @property
    def key(self) -> str:
        """Kunci instance: kode dokumen + ID klausul asal (stabil lintas kandidat)."""
        return f"{self.document_type}:{self.clause_id}"


class UnsupportedDocument(MappingModel):
    """Entri daftar dokumen tidak didukung (origin R21, R28), beserta klausul aslinya."""

    clause_id: str
    tag: Literal["46A", "47A"]
    #: Jenis dokumen tidak didukung yang dikenali (kosong jika LLM menjawab ``TIDAK_DIDUKUNG``).
    document_types: tuple[str, ...] = ()
    #: Sinonim judul atau ID pola yang cocok.
    matched: str | None = None
    reason: str
    source: DecisionSource
    menggantikan: tuple[str, ...] = ()
    classification: ClassificationInfo | None = None
    perlu_review: bool = False


class AdditionalConditionAssignment(MappingModel):
    """Penerapan satu klausul 47A ke dokumen (origin R22, R29)."""

    clause_id: str
    #: Kode dokumen yang dikenai klausul. Kosong jika ``all_documents`` atau tidak berlaku.
    targets: tuple[str, ...] = ()
    all_documents: bool = False
    status: Status47A
    source: DecisionSource
    reason: str
    #: ID pola KB yang cocok (``semua_dokumen``/``dokumen``/``tidak_didukung``) atau tag pihak.
    pattern_ids: tuple[str, ...] = ()
    #: Jenis dokumen yang disebut pola ``dokumen`` (informasi, juga saat ``all_documents``).
    mentioned_types: tuple[str, ...] = ()
    classification: ClassificationInfo | None = None
    perlu_review: bool = False

    @property
    def flags(self) -> tuple[str, ...]:
        return (FLAG_PERLU_REVIEW,) if self.perlu_review else ()

    def applies_to(self, document_type: str) -> bool:
        return self.all_documents or document_type in self.targets


class ClauseStatus(MappingModel):
    """Status kelengkapan satu klausul 46A/47A (origin R29)."""

    clause_id: str
    tag: Literal["46A", "47A"]
    status: Status46A | Status47A
    source: DecisionSource
    reason: str
    perlu_review: bool = False
    #: Metadata klasifikasi LLM jika klausul dikirim ke classifier (R41).
    classification: ClassificationInfo | None = None


class MappingResult(MappingModel):
    """Hasil pemetaan satu kandidat LC efektif."""

    candidate_id: str
    documents: tuple[DocumentInstance, ...] = ()
    unsupported: tuple[UnsupportedDocument, ...] = ()
    additional_conditions: tuple[AdditionalConditionAssignment, ...] = ()
    statuses: tuple[ClauseStatus, ...] = ()

    # --- accessor ---

    def instances_for(self, document_type: str) -> tuple[DocumentInstance, ...]:
        return tuple(d for d in self.documents if d.document_type == document_type)

    def conditions_for(self, document_type: str) -> tuple[AdditionalConditionAssignment, ...]:
        """Klausul 47A yang berlaku untuk jenis dokumen ini (termasuk klausul semua dokumen)."""
        return tuple(a for a in self.additional_conditions if a.applies_to(document_type))

    def status_of(self, clause_id: str) -> ClauseStatus | None:
        return next((s for s in self.statuses if s.clause_id == clause_id), None)

    def assignment(self, clause_id: str) -> AdditionalConditionAssignment | None:
        return next((a for a in self.additional_conditions if a.clause_id == clause_id), None)

    @property
    def needs_review(self) -> bool:
        return any(s.perlu_review for s in self.statuses)

    @property
    def llm_decisions(self) -> int:
        """Jumlah klausul yang keputusannya melibatkan LLM (bukan jumlah panggilan)."""
        return sum(1 for s in self.statuses if s.source == "llm")
