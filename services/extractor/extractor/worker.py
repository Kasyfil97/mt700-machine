"""Worker extractor: ekstraksi LC (lc_core) dan dokumen pendukung (OCR + LLM)."""

from __future__ import annotations

from typing import Any

from lc_core.pdf import PdfWorkerPool

from tm_common.logging_setup import setup_logging
from tm_common.queue import Q_EXTRACTOR, redis_settings

from extractor.docs import extract_document as _extract_document
from extractor.lc import extract_lc as _extract_lc
from extractor.lc import lc_settings

log = setup_logging("extractor")


async def startup(ctx: dict[str, Any]) -> None:
    settings = lc_settings()
    pool = PdfWorkerPool(memory_limit_mb=settings.worker_memory_limit_mb,
                         timeout_seconds=settings.parse_timeout_seconds, max_workers=2)
    ctx["pdf_pool"] = pool.__enter__()


async def shutdown(ctx: dict[str, Any]) -> None:
    pool = ctx.get("pdf_pool")
    if pool is not None:
        pool.__exit__(None, None, None)


async def extract_lc(ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    log.info("extract_lc %s", job_id)
    return await _extract_lc(job_id, ctx.get("pdf_pool"))


async def extract_document(ctx: dict[str, Any], job_id: str, file_id: str) -> dict[str, Any]:
    log.info("extract_document %s/%s", job_id, file_id)
    return await _extract_document(job_id, file_id)


class WorkerSettings:
    functions = [extract_lc, extract_document]
    on_startup = startup
    on_shutdown = shutdown
    queue_name = Q_EXTRACTOR
    redis_settings = redis_settings()
    max_jobs = 6
    job_timeout = 1800
    keep_result = 3600
