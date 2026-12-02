"""``POST /v1/tahap2``: kontrak LC efektif → JSON requirement per dokumen (origin R36–R38)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from lc_service.api.deps import (
    Stage2Input,
    get_classifier,
    get_kb_snapshot,
    get_settings,
    read_stage2_input,
    request_id,
)
from lc_service.api.stage1 import audited
from lc_service.audit import audit_json, build_audit_stamp, log_success
from lc_service.config import Settings
from lc_service.contract import EffectiveLcContract, verify_with_settings
from lc_service.kb import KBSnapshot
from lc_service.llm import ClassificationSession, ClauseClassifier
from lc_service.requirements import RequirementsResult, arun_stage2
from lc_service.security import ROLE_TAHAP2, Principal, require_role

router = APIRouter(prefix="/v1", tags=["tahap2"])


async def execute_stage2(
    contract: EffectiveLcContract,
    principal: Principal,
    snapshot: KBSnapshot,
    settings: Settings,
    classifier: ClauseClassifier,
) -> RequirementsResult:
    """Verifikasi tanda tangan (pengirim = ``azp`` pemanggil) lalu jalankan Tahap 2.

    Kontrak yang tidak lolos verifikasi tetap diproses dengan flag ``belum_terverifikasi``
    (status level atas "belum lengkap"); hanya kegagalan skema yang ditolak.
    """
    verification = verify_with_settings(contract, settings).with_caller(principal.azp)
    session = ClassificationSession.from_settings(classifier, snapshot.extraction.prompts, settings)
    return await arun_stage2(contract, verification, snapshot, session)


@router.post(
    "/tahap2",
    summary="Tahap 2: LC efektif ke requirement per dokumen",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object", "description": "Kontrak effective_lc/1."}}},
        }
    },
    response_description="RequirementsResult (requirements/1) ditambah blok `audit`.",
)
async def tahap2(
    request: Request,
    principal: Principal = Depends(require_role(ROLE_TAHAP2)),
    payload: Stage2Input = Depends(read_stage2_input),
    snapshot: KBSnapshot = Depends(get_kb_snapshot),
    settings: Settings = Depends(get_settings),
    classifier: ClauseClassifier = Depends(get_classifier),
) -> JSONResponse:
    async with audited("tahap2", request, principal):
        result = await execute_stage2(payload.contract, principal, snapshot, settings, classifier)
    stamp = build_audit_stamp(
        flow="tahap2",
        caller_azp=principal.azp,
        auth_disabled=principal.auth_disabled,
        request_id=request_id(request),
        input_sha256=payload.body_sha256,
        snapshot=snapshot,
        contract=payload.contract,
        result=result,
    )
    log_success(stamp, verifikasi=result.verification.status, status_kelengkapan=result.status)
    body = result.model_dump(mode="json")
    body["audit"] = audit_json(stamp)
    return JSONResponse(body)
