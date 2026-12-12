"""Service knowledge: satu-satunya pintu baca/tulis knowledge berversi.

Knowledge: bundle (rule set + extraction KB + katalog tag), master data, dan sumber normatif
(UCP 600 / ISBP 745). Alur edit: buat draft dari versi lain → ubah per nilai (langsung di DB) →
approve → aktifkan. Worker validasi hanya membaca versi yang dibekukan job dari Postgres.

Setiap request yang mengubah draft mengirim ``revision`` yang terakhir dilihat klien; bila
draft sudah diubah orang lain, respons 409. Pelaku dicatat dari header ``X-User``.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from ruamel.yaml import YAML

from tm_common.clients.embed import EmbeddingError
from tm_common.db import pg_fetchall
from tm_common.kb import edit, repo
from tm_common.kb.refs import citation_refs
from tm_common.kb.repo import KnowledgeError
from tm_common.logging_setup import setup_logging

log = setup_logging("knowledge")
app = FastAPI(title="trade-machine knowledge", version="0.1.0")

User = Annotated[str | None, Header(alias="X-User")]


def _actor(x_user: str | None) -> str:
    return (x_user or "analis").strip()[:64] or "analis"


@app.exception_handler(EmbeddingError)
async def _embedding_error(_request: Request, exc: EmbeddingError) -> JSONResponse:
    # Teks pasal hanya disimpan bersama embedding-nya; bila endpoint embedding mati, tidak ada yang berubah.
    return JSONResponse(status_code=503, content={
        "detail": "Layanan pencarian pasal sedang tidak tersedia, jadi perubahan teks pasal belum disimpan. Coba lagi beberapa saat lagi."})


@app.exception_handler(KnowledgeError)
async def _knowledge_error(_request: Request, exc: KnowledgeError) -> JSONResponse:
    status = 404 if isinstance(exc, edit.NotFoundError) else 409 if isinstance(exc, edit.ConflictError) else 422
    return JSONResponse({"detail": friendly_message(str(exc))}, status_code=status)


_TECH_NOISE = [
    (re.compile(r"^bundle tidak valid:\s*"), "Perubahan tidak bisa disimpan: "),
    (re.compile(r"/tmp/\S+?:\s*"), ""),                         # folder validasi sementara
    (re.compile(r"\b[\w./-]+\.ya?ml(:\d+)?:?\s*"), ""),         # nama file knowledge
    (re.compile(r"Value error,\s*"), ""),                       # awalan pesan pydantic
    (re.compile(r"\bitems\.\d+\.(\w+):\s*"), r"\1: "),          # lokasi field pydantic
    (re.compile(r"rule set [\w.]+, item '([^']+)'"), r"pemeriksaan \1"),
    (re.compile(r"source_tags (\[[^\]]*\])"), r"field LC \1"),
    (re.compile(r"katalog tag"), "daftar field SWIFT"),
    (re.compile(r"String should have at least 1 character"), "wajib diisi"),
    (re.compile(r"List should have at least 1 item[^,\]]*"), "minimal satu nilai"),
    (re.compile(r"\[type=[^\]]+\]|For further information visit \S+"), ""),
]


def friendly_message(message: str) -> str:
    """Bersihkan pesan validasi dari detail teknis (path file, istilah pydantic) untuk analis."""
    for pattern, repl in _TECH_NOISE:
        message = pattern.sub(repl, message)
    return re.sub(r"\s{2,}", " ", message).strip()


class Edit(BaseModel):
    """Body umum perubahan: ``revision`` yang dilihat klien (None = tanpa cek konkurensi)."""

    revision: int | None = None


class DraftIn(BaseModel):
    kind: repo.Kind
    from_version: str
    version: str
    description: str | None = None
    source_code: str | None = None


class ValuesIn(Edit):
    values: dict[str, Any] = Field(default_factory=dict)


class RuleIn(ValuesIn):
    document_type: str


class TagIn(Edit):
    name: str


class NewTagIn(TagIn):
    message_type: str
    tag: str


class ScalarIn(Edit):
    value: Any = None


class EntryIn(Edit):
    entry: dict[str, Any]


class MasterIn(Edit):
    value: dict[str, Any]
    new_key: str | None = None


class NewMasterIn(MasterIn):
    category: str
    key: str


class FileIn(Edit):
    content: str


class LifecycleIn(BaseModel):
    source_code: str | None = None
    approver: str | None = None


# ======================================================================================
# Versi
# ======================================================================================


@app.get("/api/kb/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/kb/active")
def active() -> dict[str, Any]:
    return repo.active_versions()


@app.get("/api/kb/versions")
def versions() -> dict[str, Any]:
    out = repo.list_versions()
    extra = {
        "bundles": pg_fetchall("SELECT version, base_version, revision, updated_by, updated_at FROM kb.bundle_version"),
        "master_data": pg_fetchall(
            "SELECT version, base_version, revision, updated_by, updated_at FROM kb.master_data_version"),
        "sources": pg_fetchall(
            "SELECT source_code || '/' || version AS version, base_version, revision, updated_by, updated_at "
            "FROM kb.source_version"),
    }
    for kind, rows in extra.items():
        by_version = {r["version"]: r for r in rows}
        for row in out[kind]:
            key = f"{row['source_code']}/{row['version']}" if kind == "sources" else row["version"]
            row.update({k: v for k, v in by_version.get(key, {}).items() if k != "version"})
    return {**out, "active": repo.active_versions()}


@app.get("/api/kb/citations")
def citations(text: str, sources: str | None = None) -> dict[str, Any]:
    """Pratinjau sitasi rule: rujukan pasal yang dikenali + teks pasalnya dari sumber aktif."""
    refs = citation_refs(text)
    versions = json.loads(sources) if sources else repo.active_versions()["sources"]
    return {"refs": refs, "chunks": repo.chunks_by_refs(refs, versions, limit=12)}


@app.get("/api/kb/{kind}/{version}/info")
def info(kind: repo.Kind, version: str, source_code: str | None = None) -> dict[str, Any]:
    return edit.version_info(kind, version, source_code)


@app.get("/api/kb/{kind}/{version}/history")
def history(kind: repo.Kind, version: str, source_code: str | None = None) -> list[dict[str, Any]]:
    return edit.history(kind, version, source_code)


@app.get("/api/kb/diff")
def diff(kind: repo.Kind, from_version: str, to_version: str, source_code: str | None = None) -> dict[str, Any]:
    return edit.diff(kind, from_version, to_version, source_code)


@app.post("/api/kb/drafts", status_code=201)
def create_draft(body: DraftIn, x_user: User = None) -> dict[str, Any]:
    return edit.create_draft(body.kind, body.from_version, body.version, actor=_actor(x_user),
                             description=body.description, source_code=body.source_code)


@app.post("/api/kb/{kind}/{version}/approve")
def approve(kind: repo.Kind, version: str, body: LifecycleIn | None = None, x_user: User = None) -> dict[str, Any]:
    body = body or LifecycleIn()
    return repo.approve(kind, version, body.approver or _actor(x_user), source_code=body.source_code)


@app.post("/api/kb/{kind}/{version}/activate")
def activate(kind: repo.Kind, version: str, body: LifecycleIn | None = None, x_user: User = None) -> dict[str, Any]:
    body = body or LifecycleIn()
    return repo.activate(kind, version, _actor(x_user), source_code=body.source_code)


@app.delete("/api/kb/{kind}/{version}", status_code=204)
def delete_draft(kind: repo.Kind, version: str, source_code: str | None = None, x_user: User = None) -> Response:
    repo.delete_draft(kind, version, _actor(x_user), source_code=source_code)
    return Response(status_code=204)


# ======================================================================================
# Bundle: rule, katalog tag, extraction KB, file mentah
# ======================================================================================


@app.get("/api/kb/bundles/{version}/rules")
def rules(version: str) -> dict[str, Any]:
    return edit.list_rules(version)


@app.put("/api/kb/bundles/{version}/rules/{ruleset}/{rule_id}")
def update_rule(version: str, ruleset: str, rule_id: str, body: ValuesIn, x_user: User = None) -> dict[str, Any]:
    return edit.update_rule(version, ruleset, rule_id, body.values, revision=body.revision, actor=_actor(x_user))


@app.post("/api/kb/bundles/{version}/rules/{ruleset}", status_code=201)
def add_rule(version: str, ruleset: str, body: RuleIn, x_user: User = None) -> dict[str, Any]:
    return edit.add_rule(version, ruleset, body.document_type, body.values, revision=body.revision,
                         actor=_actor(x_user))


@app.delete("/api/kb/bundles/{version}/rules/{ruleset}/{rule_id}")
def delete_rule(version: str, ruleset: str, rule_id: str, revision: int | None = None,
                x_user: User = None) -> dict[str, Any]:
    return edit.delete_rule(version, ruleset, rule_id, revision=revision, actor=_actor(x_user))


@app.get("/api/kb/bundles/{version}/tags")
def tags(version: str) -> dict[str, Any]:
    return edit.list_tags(version)


@app.put("/api/kb/bundles/{version}/tags/{message_type}/{tag}")
def update_tag(version: str, message_type: str, tag: str, body: TagIn, x_user: User = None) -> dict[str, Any]:
    return edit.put_tag(version, message_type, tag, body.name, revision=body.revision, actor=_actor(x_user))


@app.post("/api/kb/bundles/{version}/tags", status_code=201)
def add_tag(version: str, body: NewTagIn, x_user: User = None) -> dict[str, Any]:
    return edit.put_tag(version, body.message_type, body.tag, body.name, revision=body.revision,
                        actor=_actor(x_user), create=True)


@app.delete("/api/kb/bundles/{version}/tags/{message_type}/{tag}")
def delete_tag(version: str, message_type: str, tag: str, revision: int | None = None,
               x_user: User = None) -> dict[str, Any]:
    return edit.delete_tag(version, message_type, tag, revision=revision, actor=_actor(x_user))


@app.get("/api/kb/bundles/{version}/extraction")
def extraction(version: str) -> dict[str, Any]:
    return edit.list_extraction(version)


@app.put("/api/kb/bundles/{version}/extraction/{name}/scalars/{key}")
def update_scalar(version: str, name: str, key: str, body: ScalarIn, x_user: User = None) -> dict[str, Any]:
    return edit.put_extraction_scalar(version, name, key, body.value, revision=body.revision, actor=_actor(x_user))


@app.put("/api/kb/bundles/{version}/extraction/{name}/{collection}/{entry_id}")
def update_entry(version: str, name: str, collection: str, entry_id: str, body: EntryIn,
                 x_user: User = None) -> dict[str, Any]:
    return edit.put_extraction_entry(version, name, collection, entry_id, body.entry, revision=body.revision,
                                     actor=_actor(x_user))


@app.post("/api/kb/bundles/{version}/extraction/{name}/{collection}", status_code=201)
def add_entry(version: str, name: str, collection: str, body: EntryIn, x_user: User = None) -> dict[str, Any]:
    return edit.put_extraction_entry(version, name, collection, None, body.entry, revision=body.revision,
                                     actor=_actor(x_user))


@app.delete("/api/kb/bundles/{version}/extraction/{name}/{collection}/{entry_id}")
def delete_entry(version: str, name: str, collection: str, entry_id: str, revision: int | None = None,
                 x_user: User = None) -> dict[str, Any]:
    return edit.delete_extraction_entry(version, name, collection, entry_id, revision=revision, actor=_actor(x_user))


@app.get("/api/kb/bundles/{version}/files")
def files(version: str) -> dict[str, Any]:
    return {"files": sorted(repo.bundle_files(version))}


@app.get("/api/kb/bundles/{version}/files/{path:path}")
def get_file(version: str, path: str) -> dict[str, Any]:
    return edit.get_file(version, path)


@app.put("/api/kb/bundles/{version}/files/{path:path}")
def put_file(version: str, path: str, body: FileIn, x_user: User = None) -> dict[str, Any]:
    return edit.put_file(version, path, body.content, revision=body.revision, actor=_actor(x_user))


# ======================================================================================
# Master data
# ======================================================================================


@app.get("/api/kb/master-data/{version}")
def master_data(version: str) -> dict[str, Any]:
    return edit.list_master_data(version)


@app.put("/api/kb/master-data/{version}/entries/{category}/{key}")
def update_master(version: str, category: str, key: str, body: MasterIn, x_user: User = None) -> dict[str, Any]:
    return edit.put_master_entry(version, category, key, body.value, new_key=body.new_key, revision=body.revision,
                                 actor=_actor(x_user))


@app.post("/api/kb/master-data/{version}/entries", status_code=201)
def add_master(version: str, body: NewMasterIn, x_user: User = None) -> dict[str, Any]:
    return edit.put_master_entry(version, body.category, body.key, body.value, revision=body.revision,
                                 actor=_actor(x_user), create=True)


@app.delete("/api/kb/master-data/{version}/entries/{category}/{key}")
def delete_master(version: str, category: str, key: str, revision: int | None = None,
                  x_user: User = None) -> dict[str, Any]:
    return edit.delete_master_entry(version, category, key, revision=revision, actor=_actor(x_user))


# ======================================================================================
# Sumber UCP / ISBP
# ======================================================================================


@app.get("/api/kb/sources/{source_code}/{version}/chunks")
def chunks(source_code: str, version: str, q: str | None = None, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    return edit.list_chunks(source_code, version, q, max(offset, 0), min(max(limit, 1), 200))


@app.put("/api/kb/sources/{source_code}/{version}/chunks/{chunk_id}")
def update_chunk(source_code: str, version: str, chunk_id: int, body: ValuesIn, x_user: User = None) -> dict[str, Any]:
    return edit.put_chunk(source_code, version, chunk_id, body.values, revision=body.revision, actor=_actor(x_user))


@app.post("/api/kb/sources/{source_code}/{version}/chunks", status_code=201)
def add_chunk(source_code: str, version: str, body: ValuesIn, x_user: User = None) -> dict[str, Any]:
    return edit.put_chunk(source_code, version, None, body.values, revision=body.revision, actor=_actor(x_user))


@app.delete("/api/kb/sources/{source_code}/{version}/chunks/{chunk_id}")
def delete_chunk(source_code: str, version: str, chunk_id: int, revision: int | None = None,
                 x_user: User = None) -> dict[str, Any]:
    return edit.delete_chunk(source_code, version, chunk_id, revision=revision, actor=_actor(x_user))


# ======================================================================================
# Upload versi utuh (dipindah dari gateway)
# ======================================================================================


@app.post("/api/kb/bundles", status_code=201)
async def upload_bundle(
    version: Annotated[str, Form()],
    files: Annotated[list[UploadFile], File(description="YAML pengganti, atau satu ZIP folder knowledge_base")],
    paths: Annotated[str | None, Form(description='JSON list path tujuan per file')] = None,
    base_version: Annotated[str | None, Form(description="versi dasar; file yang tidak diganti diambil dari sini")] = None,
    description: Annotated[str | None, Form()] = None,
    x_user: User = None,
) -> dict[str, Any]:
    bundle: dict[str, str] = dict(repo.bundle_files(base_version)) if base_version else {}
    targets: list[str | None] = [None] * len(files)
    if paths:
        try:
            parsed = json.loads(paths)
        except json.JSONDecodeError as exc:
            raise HTTPException(400, "paths harus JSON list") from exc
        if not isinstance(parsed, list) or len(parsed) != len(files):
            raise HTTPException(400, "paths harus sepanjang jumlah file")
        targets = parsed
    for upload, target in zip(files, targets, strict=True):
        data = await upload.read(10 * 1024 * 1024)
        name = upload.filename or ""
        if name.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for item in zf.infolist():
                    if item.is_dir() or not item.filename.endswith((".yaml", ".yml")):
                        continue
                    parts = item.filename.split("/")
                    while parts and parts[0] not in repo.BUNDLE_SUBDIRS:
                        parts = parts[1:]
                    if parts:
                        bundle["/".join(parts)] = zf.read(item).decode("utf-8")
            continue
        if not target:
            raise HTTPException(400, f"path tujuan untuk {name} wajib diisi (mis. rulesets/2026.1/invoice.yaml)")
        bundle[target] = data.decode("utf-8")
    row = repo.create_bundle_version(version, bundle, description=description, actor=_actor(x_user))
    return {"version": row["version"], "status": row["status"], "created": row["created"],
            "diff": edit.diff("bundle", base_version, version) if base_version else None}


@app.post("/api/kb/sources", status_code=201)
def upload_source(
    source_code: Annotated[str, Form()],
    version: Annotated[str, Form()],
    title: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    x_user: User = None,
) -> dict[str, Any]:
    data = file.file.read(50 * 1024 * 1024)
    if not data.startswith(b"%PDF-"):
        raise HTTPException(400, "sumber harus PDF")
    row = repo.create_source_version(source_code, version, title, data, file_name=file.filename, actor=_actor(x_user))
    return {"source_code": row["source_code"], "version": row["version"], "status": row["status"],
            "created": row["created"], "chunks": row.get("chunks")}


@app.post("/api/kb/master-data", status_code=201)
async def upload_master_data(
    file: Annotated[UploadFile, File(description="YAML berisi version, description, data")],
    x_user: User = None,
) -> dict[str, Any]:
    try:
        doc = YAML(typ="safe").load((await file.read(5 * 1024 * 1024)).decode("utf-8"))
        version, data = str(doc["version"]), doc["data"]
        if not isinstance(data, dict):
            raise ValueError
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, "YAML master data harus memuat 'version' dan 'data' (mapping)") from exc
    row = repo.create_master_data_version(version, data, description=doc.get("description"), actor=_actor(x_user))
    return {"version": row["version"], "status": row["status"], "created": row["created"]}
