"""Dependency bersama endpoint: settings, snapshot KB per request, pool PDF, dan pembacaan input."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request

from lc_service.config import Settings
from lc_service.contract import ContractError, EffectiveLcContract, load_contract
from lc_service.errors import ServiceError, trace_id_for
from lc_service.kb import KBSnapshot
from lc_service.kb.registry import KBRegistry
from lc_service.llm import ClauseClassifier
from lc_service.pdf import PdfWorkerPool
from lc_service.security.limits import (
    UnsupportedMediaTypeError,
    UploadLimits,
    read_limited_body,
    read_multipart_upload,
)

#: Nama field multipart untuk status amandemen (JSON: ``{"1": "accepted", "2": "pending"}``).
STATUS_FIELD = "status_amandemen"
#: Key respons tambahan yang bukan bagian kontrak; dibuang sebelum validasi Tahap 2.
AUDIT_KEY = "audit"

_AMENDMENT_NUMBER = re.compile(r"^[0-9]{1,3}$")


# --- state aplikasi ------------------------------------------------------------------


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_kb_registry(request: Request) -> KBRegistry:
    return request.app.state.kb_registry


def get_classifier(request: Request) -> ClauseClassifier:
    return request.app.state.classifier


def get_pdf_pool(request: Request) -> PdfWorkerPool | None:
    return getattr(request.app.state, "pdf_pool", None)


def get_kb_snapshot(request: Request) -> KBSnapshot:
    """Snapshot KB request ini: dibaca sekali lalu dipakai kedua tahap (R45).

    Reload admin di tengah request menukar referensi di registry, tetapi tidak mengubah
    snapshot yang sudah dipegang request ini.
    """
    snapshot = getattr(request.state, "kb_snapshot", None)
    if snapshot is None:
        snapshot = get_kb_registry(request).current()
        request.state.kb_snapshot = snapshot
    return snapshot


def request_id(request: Request) -> str:
    return trace_id_for(request)


# --- input Tahap 1 / gabungan --------------------------------------------------------


class StatusFieldError(ServiceError):
    status = 422
    code = "status_amandemen_tidak_valid"
    title = "Status amandemen tidak valid"


@dataclass
class Stage1Input:
    files: list[bytes] = field(repr=False)
    statuses: dict[int, str]


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise StatusFieldError("Nomor amandemen pada status_amandemen tidak boleh ganda.")
        out[key] = value
    return out


def parse_statuses(raw: str | None) -> dict[int, str]:
    """``status_amandemen`` (JSON object nomor → status) menjadi ``{int: str}``.

    Validitas nilai status dan keberadaan PDF amandemen dicek mesin amandemen (422).
    """
    if raw is None or not raw.strip():
        return {}
    try:
        data = json.loads(raw, object_pairs_hook=_reject_duplicate_keys)
    except StatusFieldError:
        raise
    except (ValueError, RecursionError):
        raise StatusFieldError("status_amandemen harus berupa JSON object.") from None
    if not isinstance(data, dict):
        raise StatusFieldError("status_amandemen harus berupa JSON object.")
    statuses: dict[int, str] = {}
    for key, value in data.items():
        if not _AMENDMENT_NUMBER.match(key):
            raise StatusFieldError("Key status_amandemen harus nomor amandemen (angka).")
        number = int(key)
        if number in statuses:
            raise StatusFieldError("Nomor amandemen pada status_amandemen tidak boleh ganda.")
        if not isinstance(value, str):
            raise StatusFieldError("Nilai status_amandemen harus accepted, pending, atau rejected.")
        statuses[number] = value
    return statuses


async def read_stage1_input(request: Request) -> Stage1Input:
    """Multipart: ``files`` (satu atau lebih PDF) dan ``status_amandemen`` opsional."""
    settings = get_settings(request)
    upload = await read_multipart_upload(request, UploadLimits.from_settings(settings))
    unknown = set(upload.fields) - {STATUS_FIELD}
    if unknown:
        raise ServiceError(
            "Field multipart yang diterima hanya 'files' dan 'status_amandemen'.",
            code="field_tidak_dikenal",
            title="Field tidak dikenal",
        )
    if not upload.files:
        raise ServiceError("Request tidak memuat file PDF (field 'files').", code="file_tidak_ada", title="File tidak ada")
    return Stage1Input(files=upload.files, statuses=parse_statuses(upload.fields.get(STATUS_FIELD)))


# --- input Tahap 2 -------------------------------------------------------------------


@dataclass
class Stage2Input:
    contract: EffectiveLcContract = field(repr=False)
    body_sha256: str


def _is_json_media_type(content_type: str | None) -> bool:
    if not content_type:
        return False
    media = content_type.split(";", 1)[0].strip().lower()
    return media == "application/json" or (media.startswith("application/") and media.endswith("+json"))


def parse_stage2_contract(body: bytes) -> EffectiveLcContract:
    """Body Tahap 2 → kontrak tervalidasi skema (422 tanpa menggemakan isi input).

    Key ``audit`` di level atas (cap audit respons Tahap 1) dibuang lebih dulu, sehingga
    respons Tahap 1 bisa dikirim apa adanya. Key ini tidak termasuk tanda tangan.
    """
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise ContractError("Body bukan JSON yang valid.") from None
    if not isinstance(data, dict):
        raise ContractError("Body harus berupa JSON object kontrak LC efektif.")
    data.pop(AUDIT_KEY, None)
    return load_contract(data)


async def read_stage2_input(request: Request) -> Stage2Input:
    if not _is_json_media_type(request.headers.get("content-type")):
        raise UnsupportedMediaTypeError("Request Tahap 2 harus berupa application/json.")
    body = await read_limited_body(request, get_settings(request).max_stage2_body_bytes)
    body_sha256 = hashlib.sha256(body).hexdigest()
    contract = parse_stage2_contract(body)
    return Stage2Input(contract=contract, body_sha256=body_sha256)
