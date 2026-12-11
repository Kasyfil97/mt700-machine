"""Summarizer: agregasi findings → ringkasan terstruktur + narasi Bahasa Indonesia untuk analis.

Narasi LLM HANYA disusun dari findings (bukan dari dokumen), supaya tidak ada klaim baru.
Jika LLM tidak tersedia, narasi dibuat dari template.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from tm_common import jobs
from tm_common.db import mongo
from tm_common.llm import get_llm
from tm_common.logging_setup import setup_logging
from tm_common.queue import Q_SUMMARIZER, redis_settings

log = setup_logging("summarizer")

ORDER = {"DISCREPANT": 0, "NEEDS_REVIEW": 1, "NOT_CHECKED": 2, "COMPLIANT": 3}
SYSTEM = """Anda menyusun ringkasan pemeriksaan dokumen LC untuk analis trade finance.
Gunakan HANYA daftar temuan yang diberikan; jangan menambah fakta baru. Bahasa Indonesia formal, ringkas.
Jawab JSON: {"headline": "1 kalimat kesimpulan", "narrative": "2-4 paragraf",
"key_discrepancies": ["..."], "review_items": ["..."], "recommendation": "TERIMA|TOLAK_ATAU_KONFIRMASI|PERLU_REVIEW_MANUAL"}"""


def _overall(counts: dict[str, int], steps_failed: list[str]) -> str:
    if counts.get("DISCREPANT"):
        return "DISCREPANT"
    if counts.get("NEEDS_REVIEW") or counts.get("NOT_CHECKED") or steps_failed:
        return "NEEDS_REVIEW"
    return "COMPLIANT"


def _template(lc: dict[str, Any], overall: str, counts: dict[str, int], top: list[dict[str, Any]]) -> dict[str, Any]:
    head = {"COMPLIANT": "Dokumen sesuai dengan LC (tidak ditemukan discrepancy).",
            "DISCREPANT": f"Ditemukan {counts.get('DISCREPANT', 0)} discrepancy yang perlu ditindaklanjuti.",
            "NEEDS_REVIEW": "Tidak ada discrepancy pasti, tetapi beberapa pemeriksaan perlu review manual."}[overall]
    return {"headline": head,
            "narrative": f"LC {lc.get('lc_number') or '-'}: {counts}. Ringkasan otomatis (LLM tidak tersedia).",
            "key_discrepancies": [f"{f['item']}: {f['message']}" for f in top if f["status"] == "DISCREPANT"][:10],
            "review_items": [f"{f['item']}: {f['message']}" for f in top if f["status"] == "NEEDS_REVIEW"][:10],
            "recommendation": {"COMPLIANT": "TERIMA", "DISCREPANT": "TOLAK_ATAU_KONFIRMASI"}.get(overall, "PERLU_REVIEW_MANUAL"),
            "generated_by": "template"}


async def summarize(ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    db = mongo()
    findings = list(db.findings.find({"job_id": job_id}, {"_id": 0}))
    lc = (db.lc_extractions.find_one({"job_id": job_id}, {"facts": 1}) or {}).get("facts") or {}
    steps_failed = [s["step"] for s in jobs.job_steps(job_id) if s["status"] == "FAILED"]
    counts: dict[str, int] = {}
    by_category: dict[str, dict[str, int]] = {}
    by_document: dict[str, dict[str, int]] = {}
    for f in findings:
        counts[f["status"]] = counts.get(f["status"], 0) + 1
        by_category.setdefault(f["category"], {}).setdefault(f["status"], 0)
        by_category[f["category"]][f["status"]] += 1
        key = f.get("document_type") or "-"
        by_document.setdefault(key, {}).setdefault(f["status"], 0)
        by_document[key][f["status"]] += 1
    overall = _overall(counts, steps_failed)
    top = sorted([f for f in findings if f["status"] in ("DISCREPANT", "NEEDS_REVIEW")],
                 key=lambda f: (ORDER[f["status"]], f.get("severity") != "high"))[:40]

    brief = [{"kategori": f["category"], "dokumen": f.get("document_type"), "aturan": f["item"],
              "status": f["status"], "pesan": f["message"][:400], "sitasi": f.get("citation")} for f in top]
    user = (f"LC: {json.dumps({k: lc.get(k) for k in ('lc_number', 'currency', 'amount', 'applicant', 'beneficiary', 'expiry_date', 'latest_shipment_date')}, ensure_ascii=False, default=str)}\n"
            f"Status keseluruhan (deterministik): {overall}\nJumlah per status: {counts}\n"
            f"Tahap gagal: {steps_failed or '-'}\nTemuan utama:\n{json.dumps(brief, ensure_ascii=False)}")
    narrative = await get_llm().acomplete_json(SYSTEM, user, max_tokens=2500)
    if narrative and isinstance(narrative.get("narrative"), str):
        narrative["generated_by"] = "llm"
    else:
        narrative = _template(lc, overall, counts, top)

    report = {"job_id": job_id, "overall_status": overall, "counts": counts, "by_category": by_category,
              "by_document": by_document, "steps_failed": steps_failed, "lc_number": lc.get("lc_number"),
              "summary": narrative, "created_at": datetime.now(UTC).isoformat()}
    db.reports.replace_one({"job_id": job_id}, report, upsert=True)
    return {"overall_status": overall, **counts}


class WorkerSettings:
    functions = [summarize]
    queue_name = Q_SUMMARIZER
    redis_settings = redis_settings()
    max_jobs = 4
    job_timeout = 600
    keep_result = 3600
