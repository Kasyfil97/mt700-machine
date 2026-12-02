"""``POST /v1/gabungan``: PDF → LC efektif → requirement per dokumen (origin R36, R47).

Kedua tahap memakai satu snapshot KB (R45). Kegagalan Tahap 1 ditolak seperti ``/v1/tahap1``
(4xx/504). Jika Tahap 1 berhasil tetapi Tahap 2 gagal (mis. tidak ada rule set untuk 31C/40E),
respons tetap 200 dengan hasil Tahap 1 dan ``stage2_error`` berbentuk problem+json.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from lc_service.api.deps import (
    Stage1Input,
    get_classifier,
    get_kb_snapshot,
    get_pdf_pool,
    get_settings,
    read_stage1_input,
    request_id,
)
from lc_service.api.stage1 import MULTIPART_OPENAPI, audited, execute_stage1
from lc_service.api.stage2 import execute_stage2
from lc_service.audit import audit_json, build_audit_stamp, log_event, log_success
from lc_service.config import Settings
from lc_service.contract import contract_json
from lc_service.errors import ServiceError, problem_body, service_error_body
from lc_service.kb import KBSnapshot
from lc_service.llm import ClauseClassifier
from lc_service.pdf import PdfWorkerPool
from lc_service.requirements import RequirementsResult
from lc_service.security import ROLE_GABUNGAN, Principal, require_role

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["gabungan"])


@router.post(
    "/gabungan",
    summary="Gabungan: PDF ke requirement per dokumen",
    openapi_extra=MULTIPART_OPENAPI,
    response_description='{"tahap1": kontrak, "tahap2": RequirementsResult | null, '
    '"stage2_error": problem | null, "audit": cap audit}',
)
async def gabungan(
    request: Request,
    principal: Principal = Depends(require_role(ROLE_GABUNGAN)),
    upload: Stage1Input = Depends(read_stage1_input),
    snapshot: KBSnapshot = Depends(get_kb_snapshot),
    settings: Settings = Depends(get_settings),
    pool: PdfWorkerPool | None = Depends(get_pdf_pool),
    classifier: ClauseClassifier = Depends(get_classifier),
) -> JSONResponse:
    trace_id = request_id(request)
    async with audited("gabungan", request, principal):
        contract = await execute_stage1(upload, snapshot, settings, pool)

    result: RequirementsResult | None = None
    stage2_error: dict[str, Any] | None = None
    try:
        result = await execute_stage2(contract, principal, snapshot, settings, classifier)
    except ServiceError as exc:
        stage2_error = service_error_body(exc, trace_id)
    except Exception as exc:  # noqa: BLE001 - R47: hasil Tahap 1 tetap dikembalikan
        # Hanya jenis exception yang dicatat: pesannya bisa memuat isi LC.
        logger.error("Tahap 2 gagal tak terduga type=%s trace_id=%s", type(exc).__name__, trace_id)
        stage2_error = problem_body(
            trace_id=trace_id, status=500, code="kesalahan_internal", title="Kesalahan internal"
        )
    if stage2_error is not None:
        log_event(
            "gabungan_tahap2_gagal",
            level=logging.WARNING,
            azp=principal.azp,
            trace_id=trace_id,
            status=stage2_error["status"],
            code=stage2_error["code"],
        )

    stamp = build_audit_stamp(
        flow="gabungan",
        caller_azp=principal.azp,
        auth_disabled=principal.auth_disabled,
        request_id=trace_id,
        input_sha256=contract.input_sha256,
        snapshot=snapshot,
        contract=contract,
        result=result,
    )
    log_success(
        stamp,
        jumlah_file=len(upload.files),
        jumlah_kandidat=len(contract.candidates),
        tahap2=result.status if result is not None else None,
    )
    return JSONResponse(
        {
            "tahap1": contract_json(contract),
            "tahap2": result.model_dump(mode="json") if result is not None else None,
            "stage2_error": stage2_error,
            "audit": audit_json(stamp),
        }
    )
