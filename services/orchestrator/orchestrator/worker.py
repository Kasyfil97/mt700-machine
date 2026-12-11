"""Orchestrator: state machine per job, menjalankan tahap secara berurutan via antrian arq.

Urutan: extract_lc → extract_docs (paralel per file) → rule_plan → vertical → horizontal → summarize.
Kegagalan satu tahap dicatat di app.job_step; tahap berikutnya tetap jalan dan menandai
pemeriksaan yang bergantung padanya sebagai NOT_CHECKED.
"""

from __future__ import annotations

import asyncio
import logging
import traceback
from typing import Any

from arq.connections import ArqRedis

from tm_common import jobs
from tm_common.logging_setup import setup_logging
from tm_common.queue import Q_EXTRACTOR, Q_ORCHESTRATOR, Q_SUMMARIZER, Q_VALIDATOR, redis_settings

log = setup_logging("orchestrator")

STEP_TIMEOUT = {"extract_lc": 600, "extract_docs": 1800, "rule_plan": 300, "vertical": 2400,
                "horizontal": 1200, "summarize": 600}


async def _call(redis: ArqRedis, func: str, queue: str, job_id: str, *args: Any, timeout: float) -> Any:
    job = await redis.enqueue_job(func, job_id, *args, _queue_name=queue)
    if job is None:
        raise RuntimeError(f"gagal enqueue {func}")
    return await job.result(timeout=timeout, poll_delay=1.0)


async def _step(job_id: str, step: str, coro_factory) -> Any:
    jobs.set_step(job_id, step, "RUNNING")
    try:
        detail = await coro_factory()
    except Exception as exc:  # noqa: BLE001 - tahap gagal dicatat, job lanjut
        log.error("job %s tahap %s gagal: %s", job_id, step, exc)
        jobs.set_step(job_id, step, "FAILED", error=f"{type(exc).__name__}: {exc}"[:2000],
                      detail={"trace": traceback.format_exc()[-4000:]})
        return None
    status = "SKIPPED" if isinstance(detail, dict) and detail.get("skipped") else "DONE"
    jobs.set_step(job_id, step, status, detail=detail if isinstance(detail, dict) else {"result": detail})
    return detail


async def orchestrate(ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    redis: ArqRedis = ctx["redis"]
    log.info("job %s mulai", job_id)
    jobs.set_job_status(job_id, "RUNNING")
    for step in STEP_TIMEOUT:
        jobs.set_step(job_id, step, "PENDING", detail={})

    await _step(job_id, "extract_lc",
                lambda: _call(redis, "extract_lc", Q_EXTRACTOR, job_id, timeout=STEP_TIMEOUT["extract_lc"]))

    async def extract_docs() -> dict[str, Any]:
        files = [f for f in jobs.job_files(job_id) if f["role"] == "DOCUMENT"]
        results = await asyncio.gather(*[
            _call(redis, "extract_document", Q_EXTRACTOR, job_id, str(f["id"]), timeout=STEP_TIMEOUT["extract_docs"])
            for f in files
        ], return_exceptions=True)
        out = {"files": len(files), "documents": 0, "errors": []}
        for f, r in zip(files, results, strict=True):
            if isinstance(r, BaseException):
                out["errors"].append({"file": f["file_name"], "error": f"{type(r).__name__}: {r}"[:500]})
            else:
                out["documents"] += int(r.get("documents", 0))
        if out["errors"] and out["documents"] == 0:
            raise RuntimeError(f"semua dokumen gagal diekstrak: {out['errors'][:3]}")
        return out

    await _step(job_id, "extract_docs", extract_docs)
    await _step(job_id, "rule_plan",
                lambda: _call(redis, "build_rule_plan", Q_VALIDATOR, job_id, timeout=STEP_TIMEOUT["rule_plan"]))
    await _step(job_id, "vertical",
                lambda: _call(redis, "validate_vertical", Q_VALIDATOR, job_id, timeout=STEP_TIMEOUT["vertical"]))
    await _step(job_id, "horizontal",
                lambda: _call(redis, "validate_horizontal", Q_VALIDATOR, job_id, timeout=STEP_TIMEOUT["horizontal"]))
    await _step(job_id, "summarize",
                lambda: _call(redis, "summarize", Q_SUMMARIZER, job_id, timeout=STEP_TIMEOUT["summarize"]))

    failed = [s["step"] for s in jobs.job_steps(job_id) if s["status"] == "FAILED"]
    jobs.set_job_status(job_id, "DONE", error=f"tahap gagal: {', '.join(failed)}" if failed else None)
    log.info("job %s selesai (gagal: %s)", job_id, failed or "-")
    return {"failed_steps": failed}


class WorkerSettings:
    functions = [orchestrate]
    queue_name = Q_ORCHESTRATOR
    redis_settings = redis_settings()
    max_jobs = 4
    job_timeout = 3 * 3600
    keep_result = 3600
