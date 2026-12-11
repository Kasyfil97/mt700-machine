"""Ekstraksi LC: lc_core tahap 1 (kontrak effective LC) + tahap 2 (requirement per dokumen)."""

from __future__ import annotations

import os
from typing import Any

from lc_core.config import Settings as LcSettings
from lc_core.contract.signing import verify_with_settings
from lc_core.llm import BedrockClassifier, ClassificationSession, FakeClassifier
from lc_core.pdf import PdfWorkerPool
from lc_core.pipeline import run_stage1
from lc_core.requirements.builder import arun_stage2

from tm_common import jobs, storage
from tm_common.config import get_settings
from tm_common.db import mongo
from tm_common.kb import repo

_lc_settings: LcSettings | None = None
_classifier = None


def lc_settings() -> LcSettings:
    global _lc_settings
    if _lc_settings is None:
        env = {k: v for k, v in os.environ.items() if k.startswith("LC_")}
        env.setdefault("LC_ENVIRONMENT", "local")
        env.setdefault("LC_AUTH_DISABLED", "true")
        env.setdefault("LC_LLM_CALL_TIMEOUT_SECONDS", "60")
        env.setdefault("LC_LLM_TOTAL_BUDGET_SECONDS", "300")
        _lc_settings = LcSettings.from_env(env)
    return _lc_settings


def classifier():
    global _classifier
    if _classifier is None:
        if get_settings().llm_mode == "fake":
            _classifier = FakeClassifier()
        else:
            _classifier = BedrockClassifier.from_settings(lc_settings())
    return _classifier


def _party(party: dict[str, Any] | None) -> dict[str, Any] | None:
    if not party:
        return None
    p = party.get("party") or {}
    return {"name": p.get("name"), "address": "\n".join(p.get("address_lines") or []), "country": p.get("country")}


def build_facts(contract: dict[str, Any]) -> dict[str, Any]:
    """Ringkasan fakta LC dari kandidat aktif pertama (untuk validator & UI)."""
    candidates = [c for c in contract.get("candidates", []) if c.get("status") == "aktif"]
    cand = candidates[0] if candidates else (contract.get("candidates") or [{}])[0]
    fields = {f["tag"]: {"name": f.get("name"), "raw": f.get("raw"), "value": f.get("value"), "kind": f.get("kind")}
              for f in cand.get("fields", [])}

    def val(tag: str) -> Any:
        return (fields.get(tag) or {}).get("value")

    clauses = [{"id": c["id"], "tag": c["tag"], "ordinal": c.get("ordinal"), "body": c.get("body")}
               for c in cand.get("clauses", [])]
    amount = val("32B") or {}
    expiry = val("31D") or {}
    period = val("48") or {}
    return {
        "candidate_id": cand.get("id"),
        "lc_number": (contract.get("identity") or {}).get("number") or val("20"),
        "issue_date": (contract.get("identity") or {}).get("date_of_issue") or val("31C"),
        "applicable_rules": val("40E"),
        "expiry_date": expiry.get("date") if isinstance(expiry, dict) else None,
        "expiry_place": expiry.get("place") if isinstance(expiry, dict) else None,
        "currency": amount.get("currency") if isinstance(amount, dict) else None,
        "amount": amount.get("value") if isinstance(amount, dict) else None,
        "tolerance_39a": (fields.get("39A") or {}).get("raw"),
        "tolerance_39a_value": val("39A"),
        "partial_shipments": val("43P"),
        "transhipment": val("43T"),
        "place_of_receipt": val("44A"),
        "port_of_loading": val("44E"),
        "port_of_discharge": val("44F"),
        "final_destination": val("44B"),
        "latest_shipment_date": val("44C"),
        "shipment_period": val("44D"),
        "presentation_days": period.get("days") if isinstance(period, dict) else None,
        "presentation_narrative": period.get("narrative") if isinstance(period, dict) else None,
        "applicant": _party(cand.get("applicant")),
        "beneficiary": _party(cand.get("beneficiary")),
        "goods_45a": "\n".join(c["body"] or "" for c in clauses if c["tag"] == "45A"),
        "documents_46a": [c for c in clauses if c["tag"] == "46A"],
        "conditions_47a": [c for c in clauses if c["tag"] == "47A"],
        "clauses": {c["id"]: c for c in clauses},
        "fields": fields,
    }


async def extract_lc(job_id: str, pool: PdfWorkerPool | None) -> dict[str, Any]:
    job = jobs.get_job(job_id)
    if not job:
        raise ValueError(f"job {job_id} tidak ditemukan")
    lc_file = next((f for f in jobs.job_files(job_id) if f["role"] == "LC"), None)
    if not lc_file:
        raise ValueError("job tidak memiliki file LC")
    db = mongo()
    db.lc_extractions.delete_many({"job_id": job_id})

    snapshot = repo.load_bundle_snapshot(job["bundle_version"])
    settings = lc_settings()
    data = storage.read(lc_file["storage_path"])
    contract = await run_stage1([data], None, snapshot, settings, pool)
    verification = verify_with_settings(contract, settings)
    session = ClassificationSession.from_settings(classifier(), snapshot.extraction.prompts, settings)
    requirements = await arun_stage2(contract, verification, snapshot, session)

    contract_json = contract.model_dump(mode="json")
    req_json = requirements.model_dump(mode="json")
    facts = build_facts(contract_json)
    active = next((c for c in req_json.get("candidates", []) if c.get("status") == "aktif"), None)
    required_docs = [
        {"key": i["key"], "document_type": i["document_type"], "document_name": i.get("document_name"),
         "jumlah_dokumen": i.get("jumlah_dokumen"), "perlu_review": i.get("perlu_review"),
         "klausul_46a": i.get("klausul_46a")}
        for i in (active or {}).get("instances", [])
    ]
    db.lc_extractions.insert_one({
        "job_id": job_id,
        "file_id": str(lc_file["id"]),
        "bundle_version": job["bundle_version"],
        "contract": contract_json,
        "requirements": req_json,
        "facts": facts,
        "required_documents": required_docs,
        "unsupported_documents": (active or {}).get("unsupported", []),
        "requirements_status": req_json.get("status"),
        "requirements_completeness": req_json.get("completeness"),
        "llm_calls": session.calls,
    })
    return {"lc_number": facts["lc_number"], "required_documents": len(required_docs),
            "requirements_status": req_json.get("status"), "llm_calls": session.calls}
