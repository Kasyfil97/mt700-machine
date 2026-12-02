"""``POST /v1/tahap1``: PDF Copy SWIFT → kontrak LC efektif bertanda tangan (origin R36)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from lc_service import pipeline
from lc_service.api.deps import (
    Stage1Input,
    get_kb_snapshot,
    get_pdf_pool,
    get_settings,
    read_stage1_input,
    request_id,
)
from lc_service.audit import Flow, audit_json, build_audit_stamp, log_event, log_success
from lc_service.config import Settings
from lc_service.contract import EffectiveLcContract, contract_json
from lc_service.errors import ServiceError
from lc_service.kb import KBSnapshot
from lc_service.pdf import PdfWorkerPool
from lc_service.security import ROLE_TAHAP1, Principal, require_role

router = APIRouter(prefix="/v1", tags=["tahap1"])

MULTIPART_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["files"],
                    "properties": {
                        "files": {
                            "type": "array",
                            "items": {"type": "string", "format": "binary"},
                            "description": "PDF Copy SWIFT: tepat satu MT700 (+MT701) dan semua MT707/MT708.",
                        },
                        "status_amandemen": {
                            "type": "string",
                            "description": 'JSON object nomor amandemen → status, mis. {"1": "accepted", '
                            '"2": "pending"}. Nomor tanpa status dianggap pending.',
                        },
                    },
                }
            }
        },
    }
}


@asynccontextmanager
async def audited(flow: Flow, request: Request, principal: Principal) -> AsyncIterator[None]:
    """Catat kegagalan domain ke log audit (metadata saja) lalu teruskan error-nya."""
    try:
        yield
    except ServiceError as exc:
        log_event(
            f"{flow}_gagal",
            level=logging.WARNING,
            azp=principal.azp,
            trace_id=request_id(request),
            status=exc.status,
            code=exc.code,
        )
        raise


async def execute_stage1(
    upload: Stage1Input, snapshot: KBSnapshot, settings: Settings, pool: PdfWorkerPool | None
) -> EffectiveLcContract:
    return await pipeline.run_stage1(upload.files, upload.statuses, snapshot, settings, pool)


@router.post(
    "/tahap1",
    summary="Tahap 1: PDF ke LC efektif",
    openapi_extra=MULTIPART_OPENAPI,
    response_description="Kontrak LC efektif bertanda tangan ditambah blok `audit` (di luar tanda tangan).",
)
async def tahap1(
    request: Request,
    principal: Principal = Depends(require_role(ROLE_TAHAP1)),
    upload: Stage1Input = Depends(read_stage1_input),
    snapshot: KBSnapshot = Depends(get_kb_snapshot),
    settings: Settings = Depends(get_settings),
    pool: PdfWorkerPool | None = Depends(get_pdf_pool),
) -> JSONResponse:
    async with audited("tahap1", request, principal):
        contract = await execute_stage1(upload, snapshot, settings, pool)
    stamp = build_audit_stamp(
        flow="tahap1",
        caller_azp=principal.azp,
        auth_disabled=principal.auth_disabled,
        request_id=request_id(request),
        input_sha256=contract.input_sha256,
        snapshot=snapshot,
        contract=contract,
    )
    log_success(stamp, jumlah_file=len(upload.files), jumlah_kandidat=len(contract.candidates))
    body = contract_json(contract)
    body["audit"] = audit_json(stamp)
    return JSONResponse(body)
