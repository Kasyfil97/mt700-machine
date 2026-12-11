"""Repository knowledge berversi di PostgreSQL.

Tiga jenis knowledge, masing-masing berversi dan immutable setelah approved:

- ``bundle``      : rule set + extraction KB (folder ``knowledge_base/rulesets`` & ``/extraction``)
                    yang dimuat lc_core. Satu versi aktif.
- ``source``      : teks sumber normatif (UCP600, ISBP745) yang dipotong per pasal + embedding.
                    Satu versi aktif per ``source_code``.
- ``master_data`` : alias pelabuhan, bentuk badan usaha, satuan, sinonim judul. Satu versi aktif.

Alur: ``create_*`` (draft) → ``approve`` → ``activate`` (versi aktif lama otomatis ``retired``).
Job membekukan versi aktif saat dibuat (:func:`active_versions`) sehingga perubahan knowledge
hanya berlaku untuk job baru.
"""

from __future__ import annotations

import hashlib
import json
import logging
import tempfile
import threading
from pathlib import Path
from typing import Any, Literal

from lc_core.kb import load_kb
from lc_core.kb.errors import KBLoadError
from lc_core.kb.models import KBSnapshot

from tm_common.clients import embed as embed_client
from tm_common.config import get_settings
from tm_common.db import Jsonb, pg, pg_fetchall, pg_fetchone
from tm_common.kb.chunking import chunk_source
from tm_common.kb.refs import citation_refs

logger = logging.getLogger(__name__)

Kind = Literal["bundle", "source", "master_data"]
_TABLE = {"bundle": "kb.bundle_version", "source": "kb.source_version", "master_data": "kb.master_data_version"}
BUNDLE_SUBDIRS = ("rulesets", "extraction")


class KnowledgeError(ValueError):
    """Operasi knowledge ditolak (validasi gagal, konflik versi, status salah)."""


def _sha(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _audit(conn: Any, actor: str, action: str, subject: str, detail: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO app.audit_event (actor, action, subject, detail) VALUES (%s, %s, %s, %s)",
        (actor, action, subject, Jsonb(detail)),
    )


# =====================================================================================
# Bundle (rule set + extraction KB)
# =====================================================================================


def read_bundle_dir(root: Path) -> dict[str, str]:
    """Baca semua YAML di ``root/rulesets/**`` dan ``root/extraction/**`` (path relatif POSIX)."""
    files: dict[str, str] = {}
    for sub in BUNDLE_SUBDIRS:
        for path in sorted((root / sub).rglob("*")):
            if path.is_file() and path.suffix in {".yaml", ".yml"}:
                files[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    return files


def bundle_sha(files: dict[str, str]) -> str:
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.encode())
        h.update(b"\x00")
        h.update(_sha(files[path]).encode())
        h.update(b"\x00")
    return h.hexdigest()


def _write_bundle(files: dict[str, str], target: Path) -> None:
    for rel, content in files.items():
        if rel.startswith("/") or ".." in Path(rel).parts or rel.split("/")[0] not in BUNDLE_SUBDIRS:
            raise KnowledgeError(f"path file tidak diizinkan: {rel}")
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def validate_bundle(files: dict[str, str]) -> KBSnapshot:
    """Validasi bundle dengan loader lc_core (skema ketat + validasi silang)."""
    if not files:
        raise KnowledgeError("bundle kosong")
    with tempfile.TemporaryDirectory(prefix="tm_kb_validate_") as tmp:
        _write_bundle(files, Path(tmp))
        try:
            return load_kb(Path(tmp))
        except KBLoadError as exc:
            raise KnowledgeError(f"bundle tidak valid: {exc}") from exc


def _rule_rows(snapshot: KBSnapshot) -> list[dict[str, Any]]:
    rows = []
    for rule_set in snapshot.rule_sets:
        for doc in rule_set.documents:
            for item in doc.items:
                rows.append({
                    "ruleset_version": rule_set.version,
                    "document_type": doc.document_type,
                    "rule_code": item.id,
                    "item": item.item,
                    "check_type": item.check_type,
                    "mandatory": item.mandatory,
                    "source_tags": list(item.source_tags),
                    "rule_text": {"disebut": item.rule_text.disebut, "tidak_disebut": item.rule_text.tidak_disebut},
                    "reject_condition": item.reject_condition,
                    "citation": item.citation,
                    "citation_refs": citation_refs(item.citation),
                })
    return rows


def create_bundle_version(version: str, files: dict[str, str], *, description: str | None = None,
                          actor: str = "system") -> dict[str, Any]:
    """Buat versi bundle (draft). Idempoten: versi sama + isi sama → kembalikan yang ada."""
    snapshot = validate_bundle(files)
    sha = bundle_sha(files)
    with pg() as conn:
        existing = conn.execute("SELECT * FROM kb.bundle_version WHERE version = %s", (version,)).fetchone()
        if existing:
            if existing["content_sha256"] == sha:
                return {**existing, "created": False}
            raise KnowledgeError(f"versi bundle {version} sudah ada dengan isi berbeda; gunakan nomor versi baru")
        row = conn.execute(
            "INSERT INTO kb.bundle_version (version, description, content_sha256, created_by) "
            "VALUES (%s, %s, %s, %s) RETURNING *",
            (version, description, sha, actor),
        ).fetchone()
        for rel, content in files.items():
            conn.execute("INSERT INTO kb.bundle_file (bundle_id, path, content, sha256) VALUES (%s, %s, %s, %s)",
                         (row["id"], rel, content, _sha(content)))
        for r in _rule_rows(snapshot):
            conn.execute(
                "INSERT INTO kb.rule (bundle_id, ruleset_version, document_type, rule_code, item, check_type, "
                "mandatory, source_tags, rule_text, reject_condition, citation, citation_refs) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (row["id"], r["ruleset_version"], r["document_type"], r["rule_code"], r["item"], r["check_type"],
                 r["mandatory"], r["source_tags"], Jsonb(r["rule_text"]), r["reject_condition"], r["citation"],
                 r["citation_refs"]),
            )
        _audit(conn, actor, "kb.bundle.create", f"bundle:{version}",
               {"sha256": sha, "files": len(files), "rules": len(_rule_rows(snapshot))})
    return {**row, "created": True}


def bundle_files(version: str) -> dict[str, str]:
    rows = pg_fetchall(
        "SELECT f.path, f.content FROM kb.bundle_file f JOIN kb.bundle_version v ON v.id = f.bundle_id "
        "WHERE v.version = %s", (version,))
    if not rows:
        raise KnowledgeError(f"bundle {version} tidak ditemukan")
    return {r["path"]: r["content"] for r in rows}


_snapshot_lock = threading.Lock()
_snapshots: dict[str, KBSnapshot] = {}


def materialize_bundle(version: str) -> Path:
    """Tulis bundle ke folder cache (per versi; versi immutable sehingga aman di-cache)."""
    files = bundle_files(version)
    target = Path(tempfile.gettempdir()) / "tm_kb" / f"{version}-{bundle_sha(files)[:12]}"
    if not (target / ".complete").exists():
        target.mkdir(parents=True, exist_ok=True)
        _write_bundle(files, target)
        (target / ".complete").write_text("ok")
    return target


def load_bundle_snapshot(version: str) -> KBSnapshot:
    with _snapshot_lock:
        if version not in _snapshots:
            _snapshots[version] = load_kb(materialize_bundle(version))
        return _snapshots[version]


def rules_for(version: str) -> list[dict[str, Any]]:
    return pg_fetchall(
        "SELECT r.* FROM kb.rule r JOIN kb.bundle_version v ON v.id = r.bundle_id WHERE v.version = %s "
        "ORDER BY r.document_type, r.rule_code", (version,))


def diff_bundles(old: str, new: str) -> dict[str, Any]:
    """Perbedaan dua versi bundle: per file YAML dan per rule (kunci: tipe dokumen + kode rule)."""
    fields = ("item", "check_type", "mandatory", "source_tags", "rule_text", "reject_condition", "citation")
    a = {(r["document_type"], r["rule_code"]): r for r in rules_for(old)}
    b = {(r["document_type"], r["rule_code"]): r for r in rules_for(new)}

    def brief(r: dict[str, Any]) -> dict[str, Any]:
        return {"document_type": r["document_type"], "rule_code": r["rule_code"], "item": r["item"]}

    changed = []
    for key in sorted(a.keys() & b.keys()):
        diffs = {f: {"old": a[key][f], "new": b[key][f]} for f in fields if a[key][f] != b[key][f]}
        if diffs:
            changed.append({**brief(b[key]), "fields": sorted(diffs), "changes": diffs})
    try:
        fa, fb = bundle_files(old), bundle_files(new)
    except KnowledgeError:
        fa, fb = {}, {}
    return {
        "from": old,
        "to": new,
        "files": {"added": sorted(fb.keys() - fa.keys()), "removed": sorted(fa.keys() - fb.keys()),
                  "changed": sorted(k for k in fa.keys() & fb.keys() if fa[k] != fb[k])},
        "rules": {"added": [brief(b[k]) for k in sorted(b.keys() - a.keys())],
                  "removed": [brief(a[k]) for k in sorted(a.keys() - b.keys())],
                  "changed": changed},
    }


# =====================================================================================
# Sumber normatif (UCP600 / ISBP745)
# =====================================================================================


def create_source_version(source_code: str, version: str, title: str, data: bytes, *,
                          file_name: str | None = None, actor: str = "system") -> dict[str, Any]:
    """Potong PDF sumber per pasal, buat embedding, simpan sebagai draft. Idempoten per isi file.

    Embedding chunk yang isinya sama dengan versi lain (model embedding sama) dipakai ulang,
    sehingga update sumber hanya meng-embed pasal yang berubah.
    """
    source_code = source_code.upper()
    file_sha = _sha(data)
    existing = pg_fetchone("SELECT * FROM kb.source_version WHERE source_code = %s AND version = %s",
                           (source_code, version))
    if existing:
        if existing["file_sha256"] == file_sha:
            return {**existing, "created": False}
        raise KnowledgeError(f"sumber {source_code}/{version} sudah ada dengan isi berbeda")
    chunks = chunk_source(source_code, data)
    if not chunks:
        raise KnowledgeError("tidak ada pasal yang berhasil dipotong dari PDF")

    settings = get_settings()
    model = settings.embed_model if embed_client.configured() else None
    reuse: dict[str, str] = {}
    if model:
        for r in pg_fetchall(
            "SELECT DISTINCT ON (content_sha256) content_sha256, embedding::text AS emb FROM kb.knowledge_chunk "
            "WHERE embed_model = %s AND embedding IS NOT NULL AND content_sha256 = ANY(%s)",
            (model, [c.sha256 for c in chunks]),
        ):
            reuse[r["content_sha256"]] = r["emb"]
        todo = [c for c in chunks if c.sha256 not in reuse]
        if todo:
            vectors = embed_client.embed([c.text for c in todo])
            for c, v in zip(todo, vectors, strict=True):
                reuse[c.sha256] = embed_client.to_pgvector(v)
        logger.info("sumber %s/%s: %d chunk, %d embedding baru", source_code, version, len(chunks), len(todo))

    with pg() as conn:
        row = conn.execute(
            "INSERT INTO kb.source_version (source_code, version, title, file_name, file_sha256, embed_model, created_by) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (source_code, version, title, file_name, file_sha, model, actor),
        ).fetchone()
        for c in chunks:
            conn.execute(
                "INSERT INTO kb.knowledge_chunk (source_version_id, article_ref, heading, ordinal, text, content_sha256, "
                "embed_model, embedding) VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector)",
                (row["id"], c.article_ref, c.heading, c.ordinal, c.text, c.sha256, model if model else None,
                 reuse.get(c.sha256)),
            )
        _audit(conn, actor, "kb.source.create", f"source:{source_code}/{version}",
               {"sha256": file_sha, "chunks": len(chunks), "embed_model": model})
    return {**row, "created": True, "chunks": len(chunks)}


def reembed_source(source_code: str, version: str, actor: str = "system") -> int:
    """Isi ulang embedding dengan model saat ini (teks tidak berubah; diizinkan trigger)."""
    if not embed_client.configured():
        raise KnowledgeError("EMBED_URL belum dikonfigurasi")
    model = get_settings().embed_model
    rows = pg_fetchall(
        "SELECT c.id, c.text FROM kb.knowledge_chunk c JOIN kb.source_version s ON s.id = c.source_version_id "
        "WHERE s.source_code = %s AND s.version = %s ORDER BY c.id", (source_code.upper(), version))
    vectors = embed_client.embed([r["text"] for r in rows])
    with pg() as conn:
        for r, v in zip(rows, vectors, strict=True):
            conn.execute("UPDATE kb.knowledge_chunk SET embedding = %s::vector, embed_model = %s WHERE id = %s",
                         (embed_client.to_pgvector(v), model, r["id"]))
        conn.execute("UPDATE kb.source_version SET embed_model = %s WHERE source_code = %s AND version = %s",
                     (model, source_code.upper(), version))
        _audit(conn, actor, "kb.source.reembed", f"source:{source_code}/{version}", {"chunks": len(rows), "model": model})
    return len(rows)


# =====================================================================================
# Master data
# =====================================================================================


def create_master_data_version(version: str, data: dict[str, dict[str, Any]], *, description: str | None = None,
                               actor: str = "system") -> dict[str, Any]:
    """``data``: ``{category: {key: value}}``. Idempoten per isi."""
    sha = _sha(json.dumps(data, sort_keys=True, ensure_ascii=False))
    with pg() as conn:
        existing = conn.execute("SELECT * FROM kb.master_data_version WHERE version = %s", (version,)).fetchone()
        if existing:
            if existing["content_sha256"] == sha:
                return {**existing, "created": False}
            raise KnowledgeError(f"master data {version} sudah ada dengan isi berbeda")
        row = conn.execute(
            "INSERT INTO kb.master_data_version (version, description, content_sha256, created_by) "
            "VALUES (%s,%s,%s,%s) RETURNING *", (version, description, sha, actor)).fetchone()
        for category, entries in data.items():
            for key, value in entries.items():
                conn.execute("INSERT INTO kb.master_data (version_id, category, key, value) VALUES (%s,%s,%s,%s)",
                             (row["id"], category, str(key), Jsonb(value)))
        _audit(conn, actor, "kb.master_data.create", f"master_data:{version}", {"sha256": sha})
    return {**row, "created": True}


_md_cache: dict[str, dict[str, dict[str, Any]]] = {}


def load_master_data(version: str | None) -> dict[str, dict[str, Any]]:
    if not version:
        return {}
    if version not in _md_cache:
        out: dict[str, dict[str, Any]] = {}
        for r in pg_fetchall(
            "SELECT m.category, m.key, m.value FROM kb.master_data m JOIN kb.master_data_version v "
            "ON v.id = m.version_id WHERE v.version = %s", (version,)):
            out.setdefault(r["category"], {})[r["key"]] = r["value"]
        _md_cache[version] = out
    return _md_cache[version]


# =====================================================================================
# Siklus hidup versi (approve / activate) dan daftar
# =====================================================================================


def _where(kind: Kind, version: str, source_code: str | None) -> tuple[str, tuple[Any, ...]]:
    if kind == "source":
        if not source_code:
            raise KnowledgeError("source_code wajib untuk kind=source")
        return "source_code = %s AND version = %s", (source_code.upper(), version)
    return "version = %s", (version,)


def approve(kind: Kind, version: str, approver: str, *, source_code: str | None = None) -> dict[str, Any]:
    if not approver.strip():
        raise KnowledgeError("approver wajib diisi")
    where, params = _where(kind, version, source_code)
    with pg() as conn:
        row = conn.execute(f"SELECT * FROM {_TABLE[kind]} WHERE {where}", params).fetchone()
        if not row:
            raise KnowledgeError("versi tidak ditemukan")
        if row["status"] != "draft":
            raise KnowledgeError(f"versi berstatus {row['status']}, hanya draft yang bisa di-approve")
        row = conn.execute(
            f"UPDATE {_TABLE[kind]} SET status = 'approved', approved_by = %s, approved_at = now() "
            f"WHERE {where} RETURNING *", (approver, *params)).fetchone()
        _audit(conn, approver, f"kb.{kind}.approve", f"{kind}:{source_code + '/' if source_code else ''}{version}", {})
    return row


def activate(kind: Kind, version: str, actor: str, *, source_code: str | None = None) -> dict[str, Any]:
    """Aktifkan versi approved; versi aktif sebelumnya menjadi ``retired`` (satu transaksi)."""
    where, params = _where(kind, version, source_code)
    with pg() as conn:
        row = conn.execute(f"SELECT * FROM {_TABLE[kind]} WHERE {where}", params).fetchone()
        if not row:
            raise KnowledgeError("versi tidak ditemukan")
        if row["status"] != "approved":
            raise KnowledgeError(f"versi berstatus {row['status']}; approve dulu sebelum diaktifkan")
        if row["is_active"]:
            return row
        scope, scope_params = ("source_code = %s", (row["source_code"],)) if kind == "source" else ("TRUE", ())
        previous = conn.execute(
            f"UPDATE {_TABLE[kind]} SET is_active = FALSE, status = 'retired' WHERE is_active AND {scope} "
            "RETURNING version", scope_params).fetchall()
        row = conn.execute(
            f"UPDATE {_TABLE[kind]} SET is_active = TRUE, activated_at = now() WHERE {where} RETURNING *",
            params).fetchone()
        _audit(conn, actor, f"kb.{kind}.activate", f"{kind}:{source_code + '/' if source_code else ''}{version}",
               {"retired": [p["version"] for p in previous]})
    return row


def delete_draft(kind: Kind, version: str, actor: str, *, source_code: str | None = None) -> None:
    where, params = _where(kind, version, source_code)
    with pg() as conn:
        row = conn.execute(f"DELETE FROM {_TABLE[kind]} WHERE {where} AND status = 'draft' RETURNING id",
                           params).fetchone()
        if not row:
            raise KnowledgeError("hanya versi draft yang bisa dihapus")
        _audit(conn, actor, f"kb.{kind}.delete", f"{kind}:{version}", {})


def list_versions() -> dict[str, list[dict[str, Any]]]:
    cols = "version, status, is_active, description, content_sha256, created_by, created_at, approved_by, approved_at, activated_at"
    bundles = pg_fetchall(
        f"SELECT v.id, {', '.join('v.' + c.strip() for c in cols.split(','))}, "
        "(SELECT count(*) FROM kb.rule r WHERE r.bundle_id = v.id) AS rules "
        "FROM kb.bundle_version v ORDER BY v.created_at DESC")
    sources = pg_fetchall(
        "SELECT s.id, s.source_code, s.version, s.title, s.status, s.is_active, s.file_name, s.file_sha256, "
        "s.embed_model, s.created_by, s.created_at, s.approved_by, s.approved_at, s.activated_at, "
        "(SELECT count(*) FROM kb.knowledge_chunk c WHERE c.source_version_id = s.id) AS chunks, "
        "(SELECT count(*) FROM kb.knowledge_chunk c WHERE c.source_version_id = s.id AND c.embedding IS NOT NULL) AS embedded "
        "FROM kb.source_version s ORDER BY s.source_code, s.created_at DESC")
    master = pg_fetchall(
        f"SELECT v.id, {', '.join('v.' + c.strip() for c in cols.split(','))}, "
        "(SELECT count(*) FROM kb.master_data m WHERE m.version_id = v.id) AS entries "
        "FROM kb.master_data_version v ORDER BY v.created_at DESC")
    return {"bundles": bundles, "sources": sources, "master_data": master}


def active_versions() -> dict[str, Any]:
    bundle = pg_fetchone("SELECT version FROM kb.bundle_version WHERE is_active")
    master = pg_fetchone("SELECT version FROM kb.master_data_version WHERE is_active")
    sources = pg_fetchall("SELECT source_code, version FROM kb.source_version WHERE is_active")
    return {
        "bundle": bundle["version"] if bundle else None,
        "sources": {r["source_code"]: r["version"] for r in sources},
        "master_data": master["version"] if master else None,
    }


# =====================================================================================
# Retrieval
# =====================================================================================


def _source_filter(source_versions: dict[str, str]) -> tuple[str, list[Any]]:
    if not source_versions:
        return "FALSE", []
    parts, params = [], []
    for code, ver in source_versions.items():
        parts.append("(s.source_code = %s AND s.version = %s)")
        params += [code, ver]
    return "(" + " OR ".join(parts) + ")", params


def chunks_by_refs(refs: list[str], source_versions: dict[str, str], limit: int = 6) -> list[dict[str, Any]]:
    if not refs:
        return []
    cond, params = _source_filter(source_versions)
    return pg_fetchall(
        "SELECT c.article_ref, c.heading, c.text, s.source_code, s.version FROM kb.knowledge_chunk c "
        f"JOIN kb.source_version s ON s.id = c.source_version_id WHERE {cond} AND c.article_ref = ANY(%s) "
        "ORDER BY array_position(%s, c.article_ref), c.ordinal LIMIT %s",
        (*params, refs, refs, limit))


def search_chunks(query: str, source_versions: dict[str, str], k: int = 3,
                  exclude_refs: list[str] | None = None) -> list[dict[str, Any]]:
    """Top-k chunk paling mirip (cosine) dengan model embedding yang sama dengan konfigurasi aktif."""
    if not embed_client.configured() or not query.strip():
        return []
    try:
        vector = embed_client.to_pgvector(embed_client.embed([query[:4000]])[0])
    except embed_client.EmbeddingError as exc:
        logger.warning("retrieval vektor dilewati: %s", exc)
        return []
    cond, params = _source_filter(source_versions)
    return pg_fetchall(
        "SELECT c.article_ref, c.heading, c.text, s.source_code, s.version, "
        "1 - (c.embedding <=> %s::vector) AS score FROM kb.knowledge_chunk c "
        f"JOIN kb.source_version s ON s.id = c.source_version_id WHERE {cond} AND c.embedding IS NOT NULL "
        "AND c.embed_model = %s AND NOT (c.article_ref = ANY(%s)) "
        "ORDER BY c.embedding <=> %s::vector LIMIT %s",
        (vector, *params, get_settings().embed_model, exclude_refs or [], vector, k))
