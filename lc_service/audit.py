"""Cap audit output dan log audit (origin R39, R41, R42).

Setiap output sukses membawa blok ``audit`` (:class:`AuditStamp`): identitas pemanggil (``azp``),
request ID (= trace ID), hash input, dan versi yang dipakai — versi service dan parser, knowledge
ekstraksi, snapshot KB, rule set, serta model dan prompt LLM yang benar-benar dipakai (diambil
dari metadata klasifikasi di hasil Tahap 2).

Log audit (logger ``lc_service.audit``) berisi satu baris JSON per kejadian dengan metadata
saja: tidak pernah teks LC, nilai field, isi body, atau token.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Iterator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from lc_service import __version__
from lc_service.contract import EffectiveLcContract
from lc_service.kb import KBSnapshot, RuleSetStamp
from lc_service.requirements import RequirementsResult

AUDIT_LOGGER_NAME = "lc_service.audit"
audit_logger = logging.getLogger(AUDIT_LOGGER_NAME)

Flow = Literal["tahap1", "tahap2", "gabungan"]


class _AuditModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class KbVersion(_AuditModel):
    version: str
    content_sha256: str


class LlmVersion(_AuditModel):
    model_id: str | None
    prompt_id: str
    prompt_version: str | None
    prompt_sha256: str | None


class AuditVersions(_AuditModel):
    service_version: str
    #: Versi parser Tahap 1 (dari kontrak).
    parser_version: str
    #: Snapshot KB request ini (R45): satu snapshot untuk kedua tahap.
    kb_snapshot_sha256: str
    extraction_kb: KbVersion
    #: Knowledge ekstraksi yang dipakai Tahap 1 (dari kontrak; sama dengan ``extraction_kb``
    #: pada alur gabungan).
    tahap1_extraction_kb: KbVersion
    rule_set: RuleSetStamp | None = None
    #: Model dan prompt LLM yang dipakai (kosong jika tidak ada klasifikasi LLM).
    llm: tuple[LlmVersion, ...] = ()


class AuditStamp(_AuditModel):
    flow: Flow
    caller_azp: str
    #: True hanya jika autentikasi dimatikan (lingkungan lokal).
    auth_disabled: bool = False
    request_id: str
    timestamp: dt.datetime
    #: Hash input request ini: PDF + status (Tahap 1/gabungan) atau body kontrak (Tahap 2).
    input_sha256: str
    #: ``input_sha256`` kontrak (hash PDF asal Tahap 1); pada Tahap 2 berbeda dari hash body.
    contract_input_sha256: str
    versions: AuditVersions


def _llm_versions(result: RequirementsResult | None) -> tuple[LlmVersion, ...]:
    if result is None:
        return ()
    seen: dict[tuple[Any, ...], LlmVersion] = {}
    for node in _walk(result.model_dump(mode="json")):
        if "model_id" in node and "prompt_id" in node:
            version = LlmVersion(
                model_id=node.get("model_id"),
                prompt_id=str(node["prompt_id"]),
                prompt_version=node.get("prompt_version"),
                prompt_sha256=node.get("prompt_sha256"),
            )
            seen.setdefault(tuple(version.model_dump().values()), version)
    return tuple(sorted(seen.values(), key=lambda v: (v.prompt_id, v.model_id or "", v.prompt_version or "")))


def _walk(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def build_audit_stamp(
    *,
    flow: Flow,
    caller_azp: str,
    auth_disabled: bool,
    request_id: str,
    input_sha256: str,
    snapshot: KBSnapshot,
    contract: EffectiveLcContract,
    result: RequirementsResult | None = None,
) -> AuditStamp:
    extraction = snapshot.extraction.stamp
    tahap1 = contract.stamps.extraction_kb
    return AuditStamp(
        flow=flow,
        caller_azp=caller_azp,
        auth_disabled=auth_disabled,
        request_id=request_id,
        timestamp=dt.datetime.now(dt.UTC),
        input_sha256=input_sha256,
        contract_input_sha256=contract.input_sha256,
        versions=AuditVersions(
            service_version=__version__,
            parser_version=contract.stamps.parser_version,
            kb_snapshot_sha256=snapshot.content_sha256,
            extraction_kb=KbVersion(version=extraction.version, content_sha256=extraction.content_sha256),
            tahap1_extraction_kb=KbVersion(version=tahap1.version, content_sha256=tahap1.content_sha256),
            rule_set=result.stamps.rule_set if result is not None else None,
            llm=_llm_versions(result),
        ),
    )


def audit_json(stamp: AuditStamp) -> dict[str, Any]:
    return stamp.model_dump(mode="json")


def log_event(event: str, *, level: int = logging.INFO, **fields: Any) -> None:
    """Satu baris log audit JSON. ``fields`` hanya boleh berisi metadata (ID, kode, hash, versi)."""
    record = {"event": event, **fields}
    audit_logger.log(level, "audit %s", json.dumps(record, sort_keys=True, default=str, ensure_ascii=True))


def log_success(stamp: AuditStamp, **fields: Any) -> None:
    versions = stamp.versions
    log_event(
        f"{stamp.flow}_sukses",
        azp=stamp.caller_azp,
        trace_id=stamp.request_id,
        input_sha256=stamp.input_sha256,
        contract_input_sha256=stamp.contract_input_sha256,
        kb_snapshot_sha256=versions.kb_snapshot_sha256,
        extraction_kb=versions.extraction_kb.version,
        rule_set=versions.rule_set.version if versions.rule_set else None,
        llm_models=sorted({v.model_id or "-" for v in versions.llm}),
        **fields,
    )
