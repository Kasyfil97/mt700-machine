"""Tahap 1 end-to-end: PDF Copy SWIFT → kontrak LC efektif bertanda tangan (U12).

Fungsi ini hanya merangkai modul U4–U8; tidak ada logika domain baru di sini:

1. Setiap PDF diekstrak di worker terisolasi (:func:`lc_core.pdf.extract_pdf`), lalu layout
   dibersihkan dan dipecah per pesan SWIFT. Jenis pesan setiap file diambil dari layout
   (baris pemisah ``----SWIFT_MT7xx----`` atau baris "Message type:").
2. Pesan semua file digabung sesuai urutan file lalu divalidasi sebagai satu himpunan
   (tepat satu MT700, field 23 MT707 = field 20 MT700, R43/R44).
3. Kandidat LC efektif dibangun dengan status amandemen dari pemanggil (R46: batas pending).
4. Kontrak dibuat dengan cap knowledge ekstraksi snapshot request dan hash input, lalu
   ditandatangani.

Hash input (``input_sha256``) adalah SHA-256 dari bentuk kanonik
``{"file_sha256": [sha256 per file, terurut], "status_amandemen": {"<nomor>": status}}``,
sehingga urutan upload tidak memengaruhi hash, sedangkan perubahan isi file atau status
mengubahnya.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping, Sequence

from lc_core.amend import build_candidates
from lc_core.config import Settings
from lc_core.contract import (
    ContractStamps,
    EffectiveLcContract,
    canonical_json,
    from_candidate_set,
    sign_with_settings,
)
from lc_core.errors import ServiceError
from lc_core.kb import KBSnapshot
from lc_core.pdf import ExtractedPdf, PdfWorkerPool, extract_pdf, parse_layout
from lc_core.swift import ParsedMessage, parse_messages, validate_message_set

#: Nama key indeks file di ``extra`` error per file (posisi di daftar upload, mulai 0).
FILE_INDEX_KEY = "indeks_file"


def compute_input_sha256(files: Sequence[bytes], statuses: Mapping[int, str] | None) -> str:
    """Hash input Tahap 1: SHA-256 per file (terurut) ditambah status amandemen kanonik."""
    payload = {
        "file_sha256": sorted(hashlib.sha256(data).hexdigest() for data in files),
        "status_amandemen": {str(number): status for number, status in sorted((statuses or {}).items())},
    }
    return hashlib.sha256(canonical_json(payload)).hexdigest()


async def _extract_one(index: int, data: bytes, settings: Settings, pool: PdfWorkerPool | None) -> ExtractedPdf:
    try:
        return await extract_pdf(data, settings, pool=pool)
    except ServiceError as exc:
        exc.extra.setdefault(FILE_INDEX_KEY, index)
        raise


def _messages_of(index: int, extracted: ExtractedPdf, snapshot: KBSnapshot) -> tuple[ParsedMessage, ...]:
    try:
        return parse_messages(parse_layout(extracted.pages).messages, snapshot.extraction.tag_catalog.message_types)
    except ServiceError as exc:
        exc.extra.setdefault(FILE_INDEX_KEY, index)
        raise


def _build_contract(
    extracted: Sequence[ExtractedPdf],
    statuses: Mapping[int, str] | None,
    snapshot: KBSnapshot,
    settings: Settings,
    input_sha256: str,
) -> EffectiveLcContract:
    messages: list[ParsedMessage] = []
    for index, pdf in enumerate(extracted):
        messages.extend(_messages_of(index, pdf, snapshot))
    bundle = validate_message_set(messages)
    knowledge = snapshot.extraction
    candidate_set = build_candidates(
        bundle, dict(statuses or {}), knowledge=knowledge, max_pending=settings.max_pending_amendments
    )
    contract = from_candidate_set(
        candidate_set, stamps=ContractStamps.from_knowledge(knowledge), input_sha256=input_sha256
    )
    return sign_with_settings(contract, settings)


async def run_stage1(
    files: Sequence[bytes],
    statuses: Mapping[int, str] | None,
    snapshot: KBSnapshot,
    settings: Settings,
    pool: PdfWorkerPool | None = None,
) -> EffectiveLcContract:
    """Tahap 1 untuk satu request: PDF → kontrak LC efektif bertanda tangan.

    Error domain (PDF, himpunan pesan, amandemen) diteruskan sebagai :class:`ServiceError`
    (4xx/504); error per file membawa ``indeks_file``. ``snapshot`` adalah snapshot KB milik
    request (R45) yang juga dipakai Tahap 2 pada alur gabungan.
    """
    if not files:
        raise ServiceError("Request tidak memuat file PDF.", code="file_tidak_ada", title="File tidak ada")
    input_sha256 = compute_input_sha256(files, statuses)
    extracted = await asyncio.gather(*(_extract_one(i, data, settings, pool) for i, data in enumerate(files)))
    # Parsing dan mesin amandemen murni CPU; dijalankan di thread supaya event loop tetap responsif.
    return await asyncio.to_thread(_build_contract, extracted, statuses, snapshot, settings, input_sha256)
