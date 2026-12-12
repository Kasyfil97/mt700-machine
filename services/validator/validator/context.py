"""Konteks validasi satu job: fakta LC, requirement, dokumen terekstrak, knowledge terbekukan."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from tm_common import jobs
from tm_common.db import mongo, pg_fetchone
from tm_common.kb import repo
from tm_common.schemas import Finding


@dataclass
class JobContext:
    job_id: str
    job: dict[str, Any]
    lc: dict[str, Any] | None
    documents: list[dict[str, Any]]
    master_data: dict[str, dict[str, Any]]
    source_versions: dict[str, str]
    plan: dict[str, Any] | None = None
    findings: list[Finding] = field(default_factory=list)

    @property
    def facts(self) -> dict[str, Any]:
        return (self.lc or {}).get("facts") or {}

    @property
    def active_candidate(self) -> dict[str, Any] | None:
        req = (self.lc or {}).get("requirements") or {}
        return next((c for c in req.get("candidates", []) if c.get("status") == "aktif"), None)

    def documents_of(self, doc_type: str) -> list[dict[str, Any]]:
        return [d for d in self.documents if d.get("document_type") == doc_type]

    def doc_fields(self, doc: dict[str, Any]) -> dict[str, Any]:
        return {k: v.get("value") for k, v in (doc.get("fields") or {}).items() if v.get("value") is not None}

    def clause_text(self, clause_id: str) -> str | None:
        clause = (self.facts.get("clauses") or {}).get(clause_id)
        return clause.get("body") if clause else None


def load_context(job_id: str, *, with_pages: bool = False) -> JobContext:
    job = jobs.get_job(job_id)
    if not job:
        raise ValueError(f"job {job_id} tidak ditemukan")
    db = mongo()
    lc = db.lc_extractions.find_one({"job_id": job_id}, {"_id": 0})
    projection = None if with_pages else {"pages": 0}
    documents = list(db.documents.find({"job_id": job_id}, projection).sort("order", 1))
    plan_row = pg_fetchone("SELECT plan FROM app.rule_plan WHERE job_id = %s", (job_id,))
    return JobContext(
        job_id=job_id,
        job=job,
        lc=lc,
        documents=documents,
        master_data=repo.load_master_data(job.get("master_data_version")),
        source_versions=job.get("source_versions") or {},
        plan=plan_row["plan"] if plan_row else None,
    )


def save_findings(job_id: str, category: str, findings: list[Finding]) -> None:
    """Ganti temuan satu kategori; review analis dari run sebelumnya dibawa ke temuan yang sama."""
    db = mongo()
    previous = {(f.get("document_key"), f.get("rule_code")): f
                for f in db.findings.find({"job_id": job_id, "category": category, "review": {"$ne": None}},
                                          {"document_key": 1, "rule_code": 1, "status": 1, "review": 1})}
    docs = []
    for finding in findings:
        doc = finding.model_dump(mode="json")
        old = previous.get((doc.get("document_key"), doc.get("rule_code")))
        if old and old.get("review"):
            review = dict(old["review"])
            if old.get("status") != doc["status"]:
                review["stale"] = True  # status sistem berubah sejak analis mereview
                review["reviewed_status"] = old.get("status")
            doc["review"] = review
        docs.append(doc)
    db.findings.delete_many({"job_id": job_id, "category": category})
    if docs:
        db.findings.insert_many(docs)
