"""Gateway API: upload dokumen, status job, hasil validasi, review analis, dan audit.

Knowledge (rule, katalog tag, master data, sumber UCP/ISBP) dikelola service ``knowledge``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime
from contextlib import asynccontextmanager
from typing import Annotated, Any

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import Body, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import Response

from tm_common import jobs, storage
from tm_common.config import get_settings
from tm_common.db import Jsonb, mongo, pg_execute, pg_fetchall
from tm_common.kb import repo
from tm_common.logging_setup import setup_logging
from tm_common.queue import Q_ORCHESTRATOR, arq_pool
from tm_common.schemas import SUPPORTED_DOC_TYPES

log = setup_logging("gateway")
_pool: dict[str, Any] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    _pool["arq"] = await arq_pool()
    yield
    await _pool["arq"].aclose()


app = FastAPI(title="trade-machine gateway", version="0.1.0", lifespan=lifespan)



def _actor(x_user: str | None) -> str:
    return (x_user or "analis").strip()[:64] or "analis"


def _clean(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    doc = dict(doc)
    if "_id" in doc:
        doc["id"] = str(doc.pop("_id"))
    return doc


async def _read_pdf(upload: UploadFile) -> bytes:
    settings = get_settings()
    data = await upload.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, f"{upload.filename}: melebihi {settings.max_upload_bytes // (1024 * 1024)} MB")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(400, f"{upload.filename}: bukan file PDF")
    return data


# ======================================================================================
# Health & job
# ======================================================================================


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok"}


@app.post("/api/jobs", status_code=201)
async def create_job(
    lc_file: Annotated[UploadFile, File(description="PDF SWIFT LC (MT700 + amandemen MT707 jika ada)")],
    documents: Annotated[list[UploadFile], File(description="Dokumen yang dipresentasikan (PDF)")],
    doc_types: Annotated[str | None, Form(description='JSON list tipe per dokumen, mis. ["INVOICE","AUTO"]')] = None,
    reference: Annotated[str | None, Form()] = None,
    presentation_date: Annotated[str | None, Form(description="YYYY-MM-DD; default hari ini")] = None,
    x_user: Annotated[str | None, Header(alias="X-User")] = None,
) -> dict[str, Any]:
    settings = get_settings()
    if len(documents) + 1 > settings.max_files_per_job:
        raise HTTPException(413, f"maksimal {settings.max_files_per_job} file per job")
    types: list[str | None] = [None] * len(documents)
    if doc_types:
        try:
            parsed = json.loads(doc_types)
        except json.JSONDecodeError as exc:
            raise HTTPException(400, "doc_types harus JSON list") from exc
        if not isinstance(parsed, list) or len(parsed) != len(documents):
            raise HTTPException(400, "doc_types harus list sepanjang jumlah dokumen")
        for i, t in enumerate(parsed):
            if t in (None, "", "AUTO"):
                continue
            if t not in SUPPORTED_DOC_TYPES:
                raise HTTPException(400, f"tipe dokumen tidak didukung: {t}")
            types[i] = t

    versions = repo.active_versions()
    if not versions["bundle"]:
        raise HTTPException(409, "Belum ada rule set aktif. Jalankan seed knowledge atau aktifkan versi di halaman Admin.")

    lc_bytes = await _read_pdf(lc_file)
    doc_bytes = [await _read_pdf(d) for d in documents]

    actor = _actor(x_user)
    job = jobs.create_job(reference=reference, created_by=actor, versions=versions,
                          presentation_date=presentation_date)
    job_id = str(job["id"])
    for role, upload, data, declared in [("LC", lc_file, lc_bytes, "LC")] + [
        ("DOCUMENT", d, b, t) for d, b, t in zip(documents, doc_bytes, types, strict=True)
    ]:
        file_id = str(uuid.uuid4())
        path, sha = storage.save_job_file(job_id, file_id, upload.filename or "file.pdf", data)
        jobs.add_file(job_id, file_id=file_id, role=role, declared_type=declared,
                      file_name=storage.safe_name(upload.filename or "file.pdf"),
                      storage_path=path, size_bytes=len(data), sha256=sha)
    await _pool["arq"].enqueue_job("orchestrate", job_id, _queue_name=Q_ORCHESTRATOR)
    log.info("job %s dibuat oleh %s (%d dokumen)", job_id, actor, len(documents))
    return {"id": job_id, "status": job["status"]}


@app.get("/api/jobs")
def list_jobs(limit: int = 50) -> list[dict[str, Any]]:
    rows = jobs.list_jobs(min(max(limit, 1), 200))
    counts = {}
    for row in mongo().findings.aggregate([
        {"$match": {"job_id": {"$in": [str(r["id"]) for r in rows]}}},
        {"$group": {"_id": {"job": "$job_id", "status": "$status"}, "n": {"$sum": 1}}},
    ]):
        counts.setdefault(row["_id"]["job"], {})[row["_id"]["status"]] = row["n"]
    return [{**r, "finding_counts": counts.get(str(r["id"]), {})} for r in rows]


@app.get("/api/jobs/{job_id}")
def get_job(job_id: uuid.UUID) -> dict[str, Any]:
    job = jobs.get_job(str(job_id))
    if not job:
        raise HTTPException(404, "job tidak ditemukan")
    return {**job, "steps": jobs.job_steps(str(job_id)), "files": jobs.job_files(str(job_id))}


@app.get("/api/jobs/{job_id}/result")
def job_result(job_id: uuid.UUID) -> dict[str, Any]:
    jid = str(job_id)
    if not jobs.get_job(jid):
        raise HTTPException(404, "job tidak ditemukan")
    db = mongo()
    lc = db.lc_extractions.find_one({"job_id": jid}, {"_id": 0, "contract": 0, "requirements": 0})
    documents = [_clean(d) for d in db.documents.find({"job_id": jid}, {"pages": 0}).sort("order", 1)]
    findings = [_clean(f) for f in db.findings.find({"job_id": jid}).sort([("category", 1), ("document_type", 1)])]
    report = _clean(db.reports.find_one({"job_id": jid}))
    plan = pg_fetchall("SELECT plan FROM app.rule_plan WHERE job_id = %s", (jid,))
    return {"lc": lc, "documents": documents, "findings": findings, "report": report,
            "completeness": plan[0]["plan"].get("completeness") if plan else None}


@app.get("/api/jobs/{job_id}/documents/{doc_id}/pages")
def document_pages(job_id: uuid.UUID, doc_id: str) -> dict[str, Any]:
    doc = mongo().documents.find_one({"_id": doc_id, "job_id": str(job_id)},
                                     {"pages.markdown": 0})
    if not doc:
        raise HTTPException(404, "dokumen tidak ditemukan")
    return _clean(doc)  # type: ignore[return-value]


@app.get("/api/jobs/{job_id}/lc")
def lc_detail(job_id: uuid.UUID) -> dict[str, Any]:
    doc = mongo().lc_extractions.find_one({"job_id": str(job_id)}, {"_id": 0})
    if not doc:
        raise HTTPException(404, "hasil ekstraksi LC belum ada")
    return doc


@app.get("/api/jobs/{job_id}/files/{file_id}")
def download_file(job_id: uuid.UUID, file_id: uuid.UUID) -> Response:
    row = next((f for f in jobs.job_files(str(job_id)) if str(f["id"]) == str(file_id)), None)
    if not row:
        raise HTTPException(404, "file tidak ditemukan")
    return Response(storage.read(row["storage_path"]), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{row["file_name"]}"'})


def _file_row(job_id: uuid.UUID, file_id: uuid.UUID) -> dict[str, Any]:
    row = next((f for f in jobs.job_files(str(job_id)) if str(f["id"]) == str(file_id)), None)
    if not row:
        raise HTTPException(404, "file tidak ditemukan")
    return row


@app.get("/api/jobs/{job_id}/files/{file_id}/pages")
def file_pages(job_id: uuid.UUID, file_id: uuid.UUID) -> dict[str, Any]:
    row = _file_row(job_id, file_id)
    return {"file_id": str(file_id), "file_name": row["file_name"], "page_count": storage.page_count(row["storage_path"])}


@app.get("/api/jobs/{job_id}/files/{file_id}/pages/{page}.png")
async def file_page_image(job_id: uuid.UUID, file_id: uuid.UUID, page: int) -> Response:
    row = _file_row(job_id, file_id)
    try:
        png = await asyncio.to_thread(storage.page_image, str(job_id), str(file_id), row["storage_path"], page)
    except IndexError as exc:
        raise HTTPException(404, str(exc)) from exc
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


@app.put("/api/jobs/{job_id}/findings/{finding_id}/review")
def review_finding(job_id: uuid.UUID, finding_id: str, body: Annotated[dict[str, Any], Body()],
                   x_user: Annotated[str | None, Header(alias="X-User")] = None) -> dict[str, Any]:
    """Catatan analis atas satu temuan: setuju / tidak setuju dengan status sistem (+ catatan)."""
    verdict = body.get("verdict")
    if verdict not in ("agree", "disagree", None):
        raise HTTPException(400, "verdict harus 'agree', 'disagree', atau null")
    try:
        oid = ObjectId(finding_id)
    except InvalidId as exc:
        raise HTTPException(404, "temuan tidak ditemukan") from exc
    review = None if verdict is None else {
        "verdict": verdict, "note": str(body.get("note") or "")[:2000], "by": _actor(x_user),
        "at": datetime.now(UTC).isoformat()}
    res = mongo().findings.update_one({"_id": oid, "job_id": str(job_id)}, {"$set": {"review": review}})
    if res.matched_count == 0:
        raise HTTPException(404, "temuan tidak ditemukan")
    pg_execute("INSERT INTO app.audit_event (actor, action, subject, detail) VALUES (%s, %s, %s, %s)",
               (_actor(x_user), "finding.review", f"job:{job_id}/finding:{finding_id}", Jsonb(review or {"verdict": None})))
    return {"id": finding_id, "review": review}


@app.post("/api/jobs/{job_id}/rerun", status_code=202)
async def rerun(job_id: uuid.UUID) -> dict[str, Any]:
    jid = str(job_id)
    if not jobs.get_job(jid):
        raise HTTPException(404, "job tidak ditemukan")
    await _pool["arq"].enqueue_job("orchestrate", jid, _queue_name=Q_ORCHESTRATOR)
    return {"id": jid, "status": "QUEUED"}


# ======================================================================================
# Audit (knowledge dikelola service knowledge: /api/kb/*)
# ======================================================================================


@app.get("/api/admin/audit")
def audit(limit: int = 100) -> list[dict[str, Any]]:
    return pg_fetchall("SELECT * FROM app.audit_event ORDER BY at DESC LIMIT %s", (min(max(limit, 1), 500),))
