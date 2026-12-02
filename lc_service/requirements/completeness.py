"""Ringkasan kelengkapan requirement per kandidat dan status level atas (origin R29, R30).

Per kandidat aktif:

- status setiap klausul 46A (``terpetakan`` / ``tidak_didukung`` / ``perlu_review``) dan 47A
  (``diterapkan`` / ``tidak_berlaku`` / ``perlu_review``), langsung dari hasil pemetaan U10;
- jumlah poin cek berstatus ``tag_tidak_ada`` (tag wajib kosong, sudah ditandai);
- jumlah item ``perlu_review``: poin cek, instance dokumen, klausul 46A/47A, dan flag kandidat
  (termasuk flag tingkat request) yang meminta review.

Status kandidat ``belum_lengkap`` jika ada satu saja item ``perlu_review``. Status level atas
``belum_lengkap`` jika ada kandidat aktif yang belum lengkap, kontrak belum terverifikasi
(HMAC gagal dan bukan koreksi manual yang sah), atau tidak ada kandidat aktif sama sekali
(tidak ada requirement yang bisa dianggap final). ``tag_tidak_ada`` saja tidak membuat
``belum_lengkap``: tag wajib yang kosong sudah ditandai sesuai R29.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

from lc_service.contract import ContractFlag, VerificationResult, VerificationStatus
from lc_service.mapping import ClauseStatus, MappingResult

if TYPE_CHECKING:
    from lc_service.requirements.builder import DocumentRequirement

CompletenessStatus = Literal["lengkap", "belum_lengkap"]
STATUS_LENGKAP: CompletenessStatus = "lengkap"
STATUS_BELUM_LENGKAP: CompletenessStatus = "belum_lengkap"

STATUS_46A = ("terpetakan", "tidak_didukung", "perlu_review")
STATUS_47A = ("diterapkan", "tidak_berlaku", "perlu_review")

# Alasan status level atas ``belum_lengkap`` (kode mesin, stabil).
ALASAN_PERLU_REVIEW = "perlu_review"
ALASAN_BELUM_TERVERIFIKASI = "belum_terverifikasi"
ALASAN_TANPA_KANDIDAT_AKTIF = "tidak_ada_kandidat_aktif"


class CompletenessModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ReviewBreakdown(CompletenessModel):
    """Rincian jumlah item ``perlu_review`` di satu kandidat."""

    poin_cek: int = 0
    instance: int = 0
    klausul: int = 0
    flag_kandidat: int = 0

    @property
    def total(self) -> int:
        return self.poin_cek + self.instance + self.klausul + self.flag_kandidat


class CandidateCompleteness(CompletenessModel):
    """Ringkasan kelengkapan satu kandidat aktif."""

    #: Jumlah klausul 46A per status (semua status selalu ada, nilai 0 jika kosong).
    status_46a: dict[str, int]
    #: Jumlah klausul 47A per status.
    status_47a: dict[str, int]
    #: Status setiap klausul 46A/47A aktif, urut klausul (dari pemetaan U10).
    klausul: tuple[ClauseStatus, ...]
    tag_tidak_ada: int
    #: ``<kunci instance>#<id item>`` untuk setiap poin cek ``tag_tidak_ada``.
    tag_tidak_ada_poin: tuple[str, ...] = ()
    perlu_review: int
    perlu_review_rincian: ReviewBreakdown
    status: CompletenessStatus


class OverallCompleteness(CompletenessModel):
    """Ringkasan level atas semua kandidat."""

    status: CompletenessStatus
    #: Kode alasan ``belum_lengkap`` (kosong jika ``lengkap``).
    alasan: tuple[str, ...] = ()
    verifikasi: VerificationStatus
    kandidat_aktif: int
    kandidat_belum_lengkap: tuple[str, ...] = ()
    total_perlu_review: int
    total_tag_tidak_ada: int


def _count(statuses: Sequence[ClauseStatus], tag: str, keys: Sequence[str]) -> dict[str, int]:
    counts = dict.fromkeys(keys, 0)
    for s in statuses:
        if s.tag == tag:
            counts[s.status] = counts.get(s.status, 0) + 1
    return counts


def summarize_candidate(
    mapping: MappingResult,
    instances: Sequence[DocumentRequirement],
    flags: Sequence[ContractFlag] = (),
) -> CandidateCompleteness:
    """Ringkasan kelengkapan satu kandidat aktif dari hasil pemetaan dan requirement-nya.

    ``flags`` adalah flag kandidat ditambah flag tingkat request
    (:meth:`EffectiveLcContract.flags_for`).
    """
    missing = tuple(
        f"{inst.key}#{cp.item_id}" for inst in instances for cp in inst.check_points if cp.status == "tag_tidak_ada"
    )
    breakdown = ReviewBreakdown(
        poin_cek=sum(1 for inst in instances for cp in inst.check_points if cp.perlu_review),
        instance=sum(1 for inst in instances if inst.perlu_review),
        klausul=sum(1 for s in mapping.statuses if s.perlu_review),
        flag_kandidat=sum(1 for f in flags if f.perlu_review),
    )
    total = breakdown.total
    return CandidateCompleteness(
        status_46a=_count(mapping.statuses, "46A", STATUS_46A),
        status_47a=_count(mapping.statuses, "47A", STATUS_47A),
        klausul=mapping.statuses,
        tag_tidak_ada=len(missing),
        tag_tidak_ada_poin=missing,
        perlu_review=total,
        perlu_review_rincian=breakdown,
        status=STATUS_BELUM_LENGKAP if total else STATUS_LENGKAP,
    )


def summarize_overall(
    candidates: Sequence[tuple[str, CandidateCompleteness | None]],
    verification: VerificationResult,
) -> OverallCompleteness:
    """Status level atas dari ringkasan per kandidat (``None`` untuk kandidat dibatalkan)."""
    active = [(cid, c) for cid, c in candidates if c is not None]
    incomplete = tuple(cid for cid, c in active if c.status == STATUS_BELUM_LENGKAP)
    reasons: list[str] = []
    if incomplete:
        reasons.append(ALASAN_PERLU_REVIEW)
    if not verification.verified:
        reasons.append(ALASAN_BELUM_TERVERIFIKASI)
    if not active:
        reasons.append(ALASAN_TANPA_KANDIDAT_AKTIF)
    return OverallCompleteness(
        status=STATUS_BELUM_LENGKAP if reasons else STATUS_LENGKAP,
        alasan=tuple(reasons),
        verifikasi=verification.status,
        kandidat_aktif=len(active),
        kandidat_belum_lengkap=incomplete,
        total_perlu_review=sum(c.perlu_review for _, c in active),
        total_tag_tidak_ada=sum(c.tag_tidak_ada for _, c in active),
    )
