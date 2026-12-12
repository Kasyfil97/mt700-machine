"""Worker validator: rule plan + kelengkapan, validasi vertikal, validasi horizontal."""

from __future__ import annotations

from typing import Any

from tm_common.logging_setup import setup_logging
from tm_common.queue import Q_VALIDATOR, redis_settings

from validator.context import load_context
from validator.horizontal import validate_horizontal as _horizontal
from validator.plan import build_rule_plan as _plan
from validator.vertical import validate_vertical as _vertical

log = setup_logging("validator")


async def build_rule_plan(ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    return _plan(load_context(job_id))


async def validate_vertical(ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    return await _vertical(load_context(job_id, with_pages=True))


async def validate_horizontal(ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    return await _horizontal(load_context(job_id))


class WorkerSettings:
    functions = [build_rule_plan, validate_vertical, validate_horizontal]
    queue_name = Q_VALIDATOR
    redis_settings = redis_settings()
    max_jobs = 4
    job_timeout = 2400
    keep_result = 3600
