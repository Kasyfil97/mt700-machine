"""``POST /v1/admin/kb/reload``: muat ulang knowledge base dengan swap atomik (origin R34, R35).

Rule set dan knowledge ekstraksi divalidasi bersama; jika gagal, snapshot lama tetap aktif dan
respons 422 ``kb_reload_gagal`` memuat daftar masalah (dari file KB server, bukan input
pemanggil). Request yang sedang berjalan tetap memakai snapshot yang sudah dipegangnya.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, Request

from lc_service.api.deps import get_kb_registry, request_id
from lc_service.audit import log_event
from lc_service.errors import ServiceError
from lc_service.kb import KBLoadError, KBSnapshot
from lc_service.security import ROLE_ADMIN, Principal, require_role

router = APIRouter(prefix="/v1/admin", tags=["admin"])


def snapshot_summary(snapshot: KBSnapshot) -> dict[str, Any]:
    extraction = snapshot.extraction.stamp
    return {
        "content_sha256": snapshot.content_sha256,
        "loaded_at": snapshot.loaded_at.isoformat(),
        "extraction": {"version": extraction.version, "content_sha256": extraction.content_sha256},
        "rule_sets": [rs.stamp.model_dump(mode="json") for rs in snapshot.rule_sets],
    }


@router.post("/kb/reload", summary="Muat ulang knowledge base")
async def reload_kb(request: Request, principal: Principal = Depends(require_role(ROLE_ADMIN))) -> dict[str, Any]:
    registry = get_kb_registry(request)
    previous = registry.current()
    trace_id = request_id(request)
    try:
        fresh = await asyncio.to_thread(registry.reload)
    except KBLoadError as exc:
        log_event(
            "admin_kb_reload_gagal",
            level=logging.WARNING,
            azp=principal.azp,
            trace_id=trace_id,
            jumlah_masalah=len(exc.issues),
            kb_aktif=previous.content_sha256,
        )
        raise ServiceError(
            "Knowledge base baru tidak valid; snapshot lama tetap aktif.",
            code="kb_reload_gagal",
            status=422,
            title="Reload knowledge base gagal",
            extra={"issues": list(exc.issues), "kb_aktif": snapshot_summary(registry.current())},
        ) from None
    log_event(
        "admin_kb_reload",
        azp=principal.azp,
        trace_id=trace_id,
        sebelumnya=previous.content_sha256,
        sekarang=fresh.content_sha256,
        rule_sets=[f"{rs.version}({rs.status})" for rs in fresh.rule_sets],
        extraction=fresh.extraction.version,
    )
    return {"status": "dimuat_ulang", "sebelumnya": snapshot_summary(previous), "kb": snapshot_summary(fresh)}
