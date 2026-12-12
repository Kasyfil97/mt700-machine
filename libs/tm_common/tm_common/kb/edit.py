"""Edit knowledge per nilai pada versi draft.

Alur: :func:`create_draft` menyalin isi sebuah versi (biasanya versi aktif) menjadi draft baru,
fungsi ``update_*`` / ``add_*`` / ``delete_*`` mengubah satu nilai di draft itu (langsung di DB),
lalu draft di-approve dan diaktifkan lewat :mod:`tm_common.kb.repo`. Versi non-draft ditolak
(dan juga dikunci trigger DB).

Bundle (rule set + extraction KB, termasuk katalog tag) disimpan sebagai YAML di
``kb.bundle_file`` karena lc_core memuatnya sebagai folder. Edit per nilai memakai ruamel
round-trip sehingga komentar dan urutan tetap terjaga; setiap perubahan divalidasi ulang
dengan loader lc_core sebelum ditulis, lalu tabel turunan ``kb.rule`` dibangun ulang dalam
transaksi yang sama. Bila validasi gagal, DB tidak berubah.

Setiap perubahan menaikkan ``revision`` versi. Pemanggil mengirim revision yang dilihatnya;
bila berbeda (diubah orang lain), :class:`ConflictError`. Semua perubahan dicatat di
``app.audit_event`` dengan nilai sebelum dan sesudah.
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Callable
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString, LiteralScalarString

from tm_common.clients import embed as embed_client
from tm_common.config import get_settings
from tm_common.db import Jsonb, pg
from tm_common.kb import repo
from tm_common.kb.repo import KnowledgeError, Kind, _audit, _rule_rows, _sha, bundle_sha, validate_bundle

logger = logging.getLogger(__name__)

TAG_CATALOG_FILE = "extraction/tag_catalog.yaml"
EXTRACTION_FILES = ("manifest", "documents", "synonyms", "patterns", "normalization", "prompts")
#: Field identitas entri koleksi (urutan prioritas). Koleksi tanpa field ini diidentifikasi per indeks.
_ID_FIELDS = ("id", "code", "document_type")
RULE_FIELDS = ("item", "source_tags", "mandatory", "condition", "check_type", "rule_text",
               "disebut_khusus_patterns", "reject_condition", "citation", "source_row", "disusun_manual")


class NotFoundError(KnowledgeError):
    """Versi atau entri tidak ditemukan."""


class ConflictError(KnowledgeError):
    """Draft sudah diubah orang lain (revision berbeda) atau entri sudah ada."""


# =====================================================================================
# YAML round-trip
# =====================================================================================


def _yaml() -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    y.representer.add_representer(type(None), lambda r, _d: r.represent_scalar("tag:yaml.org,2002:null", "null"))
    return y


def _load(text: str) -> Any:
    return _yaml().load(text)


def _dump(data: Any) -> str:
    buf = io.StringIO()
    _yaml().dump(data, buf)
    return buf.getvalue()


def plain(value: Any) -> Any:
    """Nilai ruamel → JSON biasa (dict/list/str/int/bool/None)."""
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    if isinstance(value, str):
        return str(value)
    return value


def _to_yaml(value: Any, old: Any = None) -> Any:
    """Nilai JSON → nilai ruamel; teks multi-baris jadi block scalar, gaya flow lama dipertahankan."""
    if isinstance(value, str):
        return LiteralScalarString(value) if "\n" in value else value
    if isinstance(value, list):
        seq = CommentedSeq(_to_yaml(v) for v in value)
        if isinstance(old, CommentedSeq) and old.fa.flow_style():
            seq.fa.set_flow_style()
        return seq
    if isinstance(value, dict):
        cm = old if isinstance(old, CommentedMap) else CommentedMap()
        _assign_map(cm, value)
        return cm
    return value


def _assign_map(target: CommentedMap, values: dict[str, Any]) -> None:
    """Samakan isi ``target`` dengan ``values`` tanpa membuang komentar key yang tetap ada."""
    for key in [k for k in target if k not in values]:
        del target[key]
    for key, value in values.items():
        if value is None and key not in target:
            continue
        target[key] = _to_yaml(value, target.get(key))


# =====================================================================================
# Header versi: kunci draft, revision, audit
# =====================================================================================


def _subject(kind: Kind, version: str, source_code: str | None = None) -> str:
    return f"{kind}:{source_code.upper() + '/' if source_code else ''}{version}"


def _lock_draft(conn: Any, kind: Kind, version: str, revision: int | None,
                source_code: str | None = None) -> dict[str, Any]:
    where, params = repo._where(kind, version, source_code)
    row = conn.execute(f"SELECT * FROM {repo._TABLE[kind]} WHERE {where} FOR UPDATE", params).fetchone()
    if row is None:
        raise NotFoundError(f"versi {_subject(kind, version, source_code)} tidak ditemukan")
    if row["status"] != "draft":
        raise KnowledgeError(f"Versi {version} sudah disetujui dan tidak bisa diubah. Klik Edit untuk membuat draft baru.")
    if revision is not None and revision != row["revision"]:
        raise ConflictError(
            f"Draft {version} baru saja diubah oleh pengguna lain. Muat ulang halaman, lalu ulangi perubahan Anda.")
    return row


def _bump(conn: Any, kind: Kind, row: dict[str, Any], actor: str, *, sha: str | None = None) -> int:
    sets = "revision = revision + 1, updated_by = %s, updated_at = now()"
    params: list[Any] = [actor]
    if sha is not None:
        sets += ", content_sha256 = %s"
        params.append(sha)
    new = conn.execute(f"UPDATE {repo._TABLE[kind]} SET {sets} WHERE id = %s RETURNING revision",
                       (*params, row["id"])).fetchone()
    return int(new["revision"])


def _record(conn: Any, kind: Kind, row: dict[str, Any], actor: str, target: str, op: str,
            before: Any, after: Any, revision: int) -> None:
    _audit(conn, actor, "kb.edit", _subject(kind, row["version"], row.get("source_code")),
           {"target": target, "op": op, "before": before, "after": after, "revision": revision})


# =====================================================================================
# Draft: salin isi versi lain
# =====================================================================================


def create_draft(kind: Kind, from_version: str, version: str, *, actor: str, description: str | None = None,
                 source_code: str | None = None) -> dict[str, Any]:
    """Draft baru berisi salinan ``from_version``. Nomor versi harus belum dipakai."""
    version = version.strip()
    if not version:
        raise KnowledgeError("nomor versi wajib diisi")
    if kind == "bundle":
        files = repo.bundle_files(from_version)
        row = repo.create_bundle_version(version, files, description=description, actor=actor)
    elif kind == "master_data":
        data = _master_data(from_version)
        if not data:
            raise NotFoundError(f"master data {from_version} tidak ditemukan")
        row = repo.create_master_data_version(version, data, description=description, actor=actor)
    else:
        row = _clone_source(source_code or "", from_version, version, actor)
    if kind != "source" and not row.get("created", True):
        raise ConflictError(f"Versi {version} sudah ada; gunakan nomor versi lain")
    with pg() as conn:
        where, params = repo._where(kind, version, source_code)
        out = conn.execute(f"UPDATE {repo._TABLE[kind]} SET base_version = %s WHERE {where} RETURNING *",
                           (from_version, *params)).fetchone()
        _audit(conn, actor, f"kb.{kind}.draft", _subject(kind, version, source_code), {"from": from_version})
    return out


def _clone_source(source_code: str, from_version: str, version: str, actor: str) -> dict[str, Any]:
    code = source_code.upper()
    with pg() as conn:
        src = conn.execute("SELECT * FROM kb.source_version WHERE source_code = %s AND version = %s",
                           (code, from_version)).fetchone()
        if src is None:
            raise NotFoundError(f"sumber {code}/{from_version} tidak ditemukan")
        if conn.execute("SELECT 1 FROM kb.source_version WHERE source_code = %s AND version = %s",
                        (code, version)).fetchone():
            raise ConflictError(f"sumber {code}/{version} sudah ada")
        row = conn.execute(
            "INSERT INTO kb.source_version (source_code, version, title, file_name, file_sha256, embed_model, created_by) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (code, version, src["title"], src["file_name"], src["file_sha256"], src["embed_model"], actor)).fetchone()
        conn.execute(
            "INSERT INTO kb.knowledge_chunk (source_version_id, article_ref, heading, ordinal, text, content_sha256, "
            "embed_model, embedding) SELECT %s, article_ref, heading, ordinal, text, content_sha256, embed_model, embedding "
            "FROM kb.knowledge_chunk WHERE source_version_id = %s ORDER BY ordinal", (row["id"], src["id"]))
    return row


def version_info(kind: Kind, version: str, source_code: str | None = None) -> dict[str, Any]:
    """Header versi + jumlah perubahan sejak draft dibuat."""
    where, params = repo._where(kind, version, source_code)
    with pg() as conn:
        row = conn.execute(f"SELECT * FROM {repo._TABLE[kind]} WHERE {where}", params).fetchone()
        if row is None:
            raise NotFoundError(f"versi {_subject(kind, version, source_code)} tidak ditemukan")
        edits = conn.execute("SELECT count(*) AS n FROM app.audit_event WHERE action = 'kb.edit' AND subject = %s "
                             "AND at >= %s", (_subject(kind, version, source_code), row["created_at"])).fetchone()
    return {**row, "edits": edits["n"]}


def history(kind: Kind, version: str, source_code: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """Riwayat versi ini saja: kejadian sebelum versi dibuat (mis. draft lama bernomor sama yang
    sudah dibuang) tidak ikut ditampilkan."""
    info = version_info(kind, version, source_code)
    with pg() as conn:
        return list(conn.execute(
            "SELECT id, at, actor, action, detail FROM app.audit_event WHERE subject = %s AND at >= %s "
            "ORDER BY at DESC, id DESC LIMIT %s", (_subject(kind, version, source_code), info["created_at"], limit)).fetchall())


# =====================================================================================
# Bundle: transaksi edit YAML
# =====================================================================================


def _bundle_files(conn: Any, bundle_id: int) -> dict[str, str]:
    return {r["path"]: r["content"] for r in conn.execute(
        "SELECT path, content FROM kb.bundle_file WHERE bundle_id = %s", (bundle_id,)).fetchall()}


def _mutate_bundle(version: str, revision: int | None, actor: str, target: str, op: str,
                   change: Callable[[dict[str, str]], tuple[dict[str, str | None], Any, Any]]) -> dict[str, Any]:
    """Terapkan ``change(files) -> (file_baru_atau_None_untuk_hapus, before, after)`` secara atomik."""
    with pg() as conn:
        row = _lock_draft(conn, "bundle", version, revision)
        files = _bundle_files(conn, row["id"])
        changed, before, after = change(dict(files))
        merged = dict(files)
        for path, content in changed.items():
            if content is None:
                merged.pop(path, None)
            else:
                merged[path] = content
        snapshot = validate_bundle(merged)  # KnowledgeError bila tidak valid -> rollback
        for path, content in changed.items():
            if content is None:
                conn.execute("DELETE FROM kb.bundle_file WHERE bundle_id = %s AND path = %s", (row["id"], path))
            else:
                conn.execute(
                    "INSERT INTO kb.bundle_file (bundle_id, path, content, sha256) VALUES (%s,%s,%s,%s) "
                    "ON CONFLICT (bundle_id, path) DO UPDATE SET content = EXCLUDED.content, sha256 = EXCLUDED.sha256",
                    (row["id"], path, content, _sha(content)))
        conn.execute("DELETE FROM kb.rule WHERE bundle_id = %s", (row["id"],))
        for r in _rule_rows(snapshot):
            conn.execute(
                "INSERT INTO kb.rule (bundle_id, ruleset_version, document_type, rule_code, item, check_type, "
                "mandatory, source_tags, rule_text, reject_condition, citation, citation_refs) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (row["id"], r["ruleset_version"], r["document_type"], r["rule_code"], r["item"], r["check_type"],
                 r["mandatory"], r["source_tags"], Jsonb(r["rule_text"]), r["reject_condition"], r["citation"],
                 r["citation_refs"]))
        new_rev = _bump(conn, "bundle", row, actor, sha=bundle_sha(merged))
        _record(conn, "bundle", row, actor, target, op, before, after, new_rev)
    return {"version": version, "revision": new_rev, "after": after}


def _read_bundle(version: str) -> tuple[dict[str, Any], dict[str, str]]:
    with pg() as conn:
        row = conn.execute("SELECT * FROM kb.bundle_version WHERE version = %s", (version,)).fetchone()
        if row is None:
            raise NotFoundError(f"bundle {version} tidak ditemukan")
        return row, _bundle_files(conn, row["id"])


def _header(row: dict[str, Any]) -> dict[str, Any]:
    return {"version": row["version"], "status": row["status"], "revision": row["revision"],
            "editable": row["status"] == "draft"}


# ---- rule ------------------------------------------------------------------------------


def _rule_files(files: dict[str, str]) -> dict[str, tuple[str, str]]:
    """path → (ruleset_version_dir, document_type) untuk file dokumen rule set."""
    out = {}
    for path, content in files.items():
        parts = path.split("/")
        if parts[0] == "rulesets" and len(parts) == 3 and parts[2] != "manifest.yaml":
            data = _load(content) or {}
            out[path] = (parts[1], str(data.get("document_type", "")))
    return out


def list_rules(version: str) -> dict[str, Any]:
    row, files = _read_bundle(version)
    rules = []
    for path, (ruleset, doc_type) in sorted(_rule_files(files).items()):
        for item in (_load(files[path]) or {}).get("items") or []:
            rules.append({"ruleset": ruleset, "document_type": doc_type, "path": path, **plain(item)})
    return {**_header(row), "rules": rules}


def _find_rule(files: dict[str, str], ruleset: str, rule_id: str) -> tuple[str, Any, int]:
    for path, (rs, _doc) in _rule_files(files).items():
        if rs != ruleset:
            continue
        data = _load(files[path])
        for i, item in enumerate(data.get("items") or []):
            if item.get("id") == rule_id:
                return path, data, i
    raise NotFoundError(f"rule {ruleset}/{rule_id} tidak ditemukan")


def update_rule(version: str, ruleset: str, rule_id: str, values: dict[str, Any], *, revision: int | None,
                actor: str) -> dict[str, Any]:
    unknown = sorted(set(values) - set(RULE_FIELDS))
    if unknown:
        raise KnowledgeError(f"field rule tidak dikenal: {unknown}")

    def change(files: dict[str, str]):
        path, data, i = _find_rule(files, ruleset, rule_id)
        item = data["items"][i]
        before = {k: plain(item.get(k)) for k in values}
        for key, value in values.items():
            if value is None or value == "" or value == []:
                if key in item:
                    del item[key]
            else:
                item[key] = _to_yaml(value, item.get(key))
        return {path: _dump(data)}, before, {k: plain(item.get(k)) for k in values}

    return _mutate_bundle(version, revision, actor, f"rule:{ruleset}/{rule_id}", "update", change)


def add_rule(version: str, ruleset: str, document_type: str, values: dict[str, Any], *, revision: int | None,
             actor: str) -> dict[str, Any]:
    rule_id = str(values.get("id") or "").strip()
    if not rule_id:
        raise KnowledgeError("Kode pemeriksaan wajib diisi")

    def change(files: dict[str, str]):
        try:
            _find_rule(files, ruleset, rule_id)
            raise ConflictError(f"Kode pemeriksaan {rule_id} sudah dipakai")
        except NotFoundError:
            pass
        target = next((p for p, (rs, doc) in _rule_files(files).items() if rs == ruleset and doc == document_type), None)
        if target is None:
            raise NotFoundError(f"file rule {document_type} di rule set {ruleset} tidak ditemukan")
        data = _load(files[target])
        entry = CommentedMap()
        entry["id"] = rule_id
        _assign_map(entry, {"id": rule_id, **{k: v for k, v in values.items() if k != "id" and v not in (None, "", [])}})
        data["items"].append(entry)
        return {target: _dump(data)}, None, plain(entry)

    return _mutate_bundle(version, revision, actor, f"rule:{ruleset}/{rule_id}", "add", change)


def delete_rule(version: str, ruleset: str, rule_id: str, *, revision: int | None, actor: str) -> dict[str, Any]:
    def change(files: dict[str, str]):
        path, data, i = _find_rule(files, ruleset, rule_id)
        before = plain(data["items"][i])
        del data["items"][i]
        return {path: _dump(data)}, before, None

    return _mutate_bundle(version, revision, actor, f"rule:{ruleset}/{rule_id}", "delete", change)


# ---- katalog tag -----------------------------------------------------------------------


def list_tags(version: str) -> dict[str, Any]:
    row, files = _read_bundle(version)
    if TAG_CATALOG_FILE not in files:
        return {**_header(row), "message_types": {}, "used_by": {}}
    used: dict[str, list[str]] = {}
    for path, (rs, _doc) in _rule_files(files).items():
        for item in (_load(files[path]) or {}).get("items") or []:
            for tag in item.get("source_tags") or []:
                used.setdefault(str(tag), []).append(f"{rs}/{item.get('id')}")
    catalog = plain((_load(files[TAG_CATALOG_FILE]) or {}).get("message_types") or {})
    return {**_header(row), "message_types": catalog, "used_by": used}


def _tag_change(message_type: str, tag: str, name: str | None, op: str):
    message_type, tag = message_type.upper(), tag.strip().upper()

    def change(files: dict[str, str]):
        if TAG_CATALOG_FILE not in files:
            raise NotFoundError("Versi ini belum memiliki daftar field SWIFT")
        data = _load(files[TAG_CATALOG_FILE])
        tags = (data.get("message_types") or {}).get(message_type)
        if tags is None:
            raise NotFoundError(f"jenis pesan {message_type} tidak ada di katalog")
        before = str(tags[tag]) if tag in tags else None
        if op == "add" and before is not None:
            raise ConflictError(f"Field {tag} sudah ada di {message_type}")
        if op in ("update", "delete") and before is None:
            raise NotFoundError(f"tag {tag} tidak ada di {message_type}")
        if op == "delete":
            del tags[tag]
        else:
            if not (name or "").strip():
                raise KnowledgeError("Nama field wajib diisi")
            key = next((k for k in tags if k == tag), DoubleQuotedScalarString(tag))
            tags[key] = DoubleQuotedScalarString(name.strip())
        return {TAG_CATALOG_FILE: _dump(data)}, before, None if op == "delete" else name.strip()

    return change


def put_tag(version: str, message_type: str, tag: str, name: str, *, revision: int | None, actor: str,
            create: bool = False) -> dict[str, Any]:
    op = "add" if create else "update"
    return _mutate_bundle(version, revision, actor, f"tag:{message_type.upper()}/{tag.upper()}", op,
                          _tag_change(message_type, tag, name, op))


def delete_tag(version: str, message_type: str, tag: str, *, revision: int | None, actor: str) -> dict[str, Any]:
    return _mutate_bundle(version, revision, actor, f"tag:{message_type.upper()}/{tag.upper()}", "delete",
                          _tag_change(message_type, tag, None, "delete"))


# ---- extraction KB (generik per file) ---------------------------------------------------


def _ext_path(name: str) -> str:
    if name not in EXTRACTION_FILES:
        raise NotFoundError(f"file extraction '{name}' tidak dikenal")
    return f"extraction/{name}.yaml"


def _id_field(entries: list[Any]) -> str | None:
    for field in _ID_FIELDS:
        if entries and all(isinstance(e, dict) and field in e for e in entries):
            return field
    return None


def describe_extraction(data: Any) -> dict[str, Any]:
    """Pisahkan satu file extraction menjadi nilai skalar dan koleksi (daftar entri)."""
    scalars, collections = {}, {}
    for key, value in (data or {}).items():
        if isinstance(value, list) and all(isinstance(e, dict) for e in value):
            collections[str(key)] = {"id_field": _id_field(value), "entries": plain(value)}
        else:
            scalars[str(key)] = plain(value)
    return {"scalars": scalars, "collections": collections}


def list_extraction(version: str) -> dict[str, Any]:
    row, files = _read_bundle(version)
    out = {}
    for name in EXTRACTION_FILES:
        path = f"extraction/{name}.yaml"
        if path in files:
            out[name] = describe_extraction(_load(files[path]))
    return {**_header(row), "files": out}


def _entry_index(entries: list[Any], entry_id: str) -> int:
    field = _id_field(entries)
    for i, e in enumerate(entries):
        if (str(e.get(field)) if field else str(i)) == entry_id:
            return i
    raise NotFoundError(f"entri '{entry_id}' tidak ditemukan")


def put_extraction_scalar(version: str, name: str, key: str, value: Any, *, revision: int | None,
                          actor: str) -> dict[str, Any]:
    path = _ext_path(name)

    def change(files: dict[str, str]):
        data = _load(files[path])
        if key not in data or isinstance(data[key], list):
            raise NotFoundError(f"nilai '{key}' tidak ada di {name}")
        before = plain(data[key])
        data[key] = _to_yaml(value, data[key])
        return {path: _dump(data)}, before, value

    return _mutate_bundle(version, revision, actor, f"extraction:{name}/{key}", "update", change)


def put_extraction_entry(version: str, name: str, collection: str, entry_id: str | None, entry: dict[str, Any], *,
                         revision: int | None, actor: str) -> dict[str, Any]:
    """``entry_id`` None → tambah entri baru di akhir koleksi."""
    path = _ext_path(name)

    def change(files: dict[str, str]):
        data = _load(files[path])
        entries = data.get(collection)
        if not isinstance(entries, list):
            raise NotFoundError(f"koleksi '{collection}' tidak ada di {name}")
        if entry_id is None:
            field = _id_field(entries)
            if field and any(str(e.get(field)) == str(entry.get(field)) for e in entries):
                raise ConflictError(f"entri {entry.get(field)} sudah ada di {name}.{collection}")
            cm = CommentedMap()
            if entries and isinstance(entries[-1], CommentedMap) and entries[-1].fa.flow_style():
                cm.fa.set_flow_style()
            _assign_map(cm, entry)
            entries.append(cm)
            return {path: _dump(data)}, None, plain(cm)
        i = _entry_index(entries, entry_id)
        before = plain(entries[i])
        _assign_map(entries[i], entry)
        return {path: _dump(data)}, before, plain(entries[i])

    target = f"extraction:{name}/{collection}/{entry_id or entry.get('id') or entry.get('code') or '+'}"
    return _mutate_bundle(version, revision, actor, target, "update" if entry_id else "add", change)


def delete_extraction_entry(version: str, name: str, collection: str, entry_id: str, *, revision: int | None,
                            actor: str) -> dict[str, Any]:
    path = _ext_path(name)

    def change(files: dict[str, str]):
        data = _load(files[path])
        entries = data.get(collection)
        if not isinstance(entries, list):
            raise NotFoundError(f"koleksi '{collection}' tidak ada di {name}")
        i = _entry_index(entries, entry_id)
        before = plain(entries[i])
        del entries[i]
        return {path: _dump(data)}, before, None

    return _mutate_bundle(version, revision, actor, f"extraction:{name}/{collection}/{entry_id}", "delete", change)


# ---- file mentah (jalur darurat) ----------------------------------------------------------


def get_file(version: str, path: str) -> dict[str, Any]:
    row, files = _read_bundle(version)
    if path not in files:
        raise NotFoundError(f"file {path} tidak ada di bundle {version}")
    return {**_header(row), "path": path, "content": files[path]}


def put_file(version: str, path: str, content: str, *, revision: int | None, actor: str) -> dict[str, Any]:
    def change(files: dict[str, str]):
        if path not in files:
            raise NotFoundError(f"file {path} tidak ada di bundle {version}")
        return {path: content}, {"sha256": _sha(files[path])}, {"sha256": _sha(content)}

    return _mutate_bundle(version, revision, actor, f"file:{path}", "update", change)


# =====================================================================================
# Master data
# =====================================================================================


def _master_data(version: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    with pg() as conn:
        for r in conn.execute(
                "SELECT m.category, m.key, m.value FROM kb.master_data m JOIN kb.master_data_version v "
                "ON v.id = m.version_id WHERE v.version = %s ORDER BY m.category, m.key", (version,)).fetchall():
            out.setdefault(r["category"], {})[r["key"]] = r["value"]
    return out


def list_master_data(version: str) -> dict[str, Any]:
    info = version_info("master_data", version)
    return {**_header(info), "data": _master_data(version)}


def _master_sha(conn: Any, version_id: int) -> str:
    data: dict[str, dict[str, Any]] = {}
    for r in conn.execute("SELECT category, key, value FROM kb.master_data WHERE version_id = %s",
                          (version_id,)).fetchall():
        data.setdefault(r["category"], {})[r["key"]] = r["value"]
    return _sha(json.dumps(data, sort_keys=True, ensure_ascii=False))


def put_master_entry(version: str, category: str, key: str, value: Any, *, revision: int | None, actor: str,
                     new_key: str | None = None, create: bool = False) -> dict[str, Any]:
    category, key = category.strip(), key.strip()
    new_key = (new_key or key).strip()
    if not category or not new_key:
        raise KnowledgeError("kategori dan kunci wajib diisi")
    if not isinstance(value, dict):
        raise KnowledgeError("nilai master data harus berupa objek JSON")
    with pg() as conn:
        row = _lock_draft(conn, "master_data", version, revision)
        old = conn.execute("SELECT value FROM kb.master_data WHERE version_id = %s AND category = %s AND key = %s",
                           (row["id"], category, key)).fetchone()
        if create and old:
            raise ConflictError(f"{key} sudah ada")
        if not create and not old:
            raise NotFoundError(f"{category}/{key} tidak ditemukan")
        if new_key != key and conn.execute(
                "SELECT 1 FROM kb.master_data WHERE version_id = %s AND category = %s AND key = %s",
                (row["id"], category, new_key)).fetchone():
            raise ConflictError(f"{new_key} sudah ada")
        if old:
            conn.execute("DELETE FROM kb.master_data WHERE version_id = %s AND category = %s AND key = %s",
                         (row["id"], category, key))
        conn.execute("INSERT INTO kb.master_data (version_id, category, key, value) VALUES (%s,%s,%s,%s)",
                     (row["id"], category, new_key, Jsonb(value)))
        rev = _bump(conn, "master_data", row, actor, sha=_master_sha(conn, row["id"]))
        _record(conn, "master_data", row, actor, f"master:{category}/{key}", "add" if create else "update",
                {"key": key, "value": old["value"]} if old else None, {"key": new_key, "value": value}, rev)
    return {"version": version, "revision": rev}


def delete_master_entry(version: str, category: str, key: str, *, revision: int | None, actor: str) -> dict[str, Any]:
    with pg() as conn:
        row = _lock_draft(conn, "master_data", version, revision)
        old = conn.execute("DELETE FROM kb.master_data WHERE version_id = %s AND category = %s AND key = %s "
                           "RETURNING value", (row["id"], category, key)).fetchone()
        if not old:
            raise NotFoundError(f"{category}/{key} tidak ditemukan")
        rev = _bump(conn, "master_data", row, actor, sha=_master_sha(conn, row["id"]))
        _record(conn, "master_data", row, actor, f"master:{category}/{key}", "delete",
                {"key": key, "value": old["value"]}, None, rev)
    return {"version": version, "revision": rev}


# =====================================================================================
# Sumber UCP / ISBP: chunk per pasal
# =====================================================================================


def list_chunks(source_code: str, version: str, q: str | None = None, offset: int = 0,
                limit: int = 50) -> dict[str, Any]:
    info = version_info("source", version, source_code)
    cond, params = "c.source_version_id = %s", [info["id"]]
    if q and q.strip():
        cond += " AND (c.article_ref ILIKE %s OR c.heading ILIKE %s OR c.text ILIKE %s)"
        like = f"%{q.strip()}%"
        params += [like, like, like]
    with pg() as conn:
        total = conn.execute(f"SELECT count(*) AS n FROM kb.knowledge_chunk c WHERE {cond}", params).fetchone()["n"]
        rows = conn.execute(
            "SELECT c.id, c.article_ref, c.heading, c.ordinal, c.text, c.embed_model, (c.embedding IS NOT NULL) AS embedded "
            f"FROM kb.knowledge_chunk c WHERE {cond} ORDER BY c.ordinal LIMIT %s OFFSET %s",
            (*params, limit, offset)).fetchall()
    return {**_header(info), "source_code": info["source_code"], "title": info["title"], "total": total,
            "chunks": list(rows)}


def _embedding_for(text: str) -> tuple[str | None, str | None]:
    if not embed_client.configured():
        return None, None
    model = get_settings().embed_model
    return embed_client.to_pgvector(embed_client.embed([text])[0]), model


def put_chunk(source_code: str, version: str, chunk_id: int | None, values: dict[str, Any], *,
              revision: int | None, actor: str) -> dict[str, Any]:
    """Ubah (atau tambah bila ``chunk_id`` None) satu chunk; teks yang berubah di-embed ulang."""
    article_ref = str(values.get("article_ref") or "").strip()
    text = str(values.get("text") or "").strip()
    heading = (str(values.get("heading")).strip() or None) if values.get("heading") is not None else None
    if not article_ref or not text:
        raise KnowledgeError("Nomor pasal dan teks pasal wajib diisi")
    with pg() as conn:
        row = _lock_draft(conn, "source", version, revision, source_code)
        old = None
        if chunk_id is not None:
            old = conn.execute("SELECT id, article_ref, heading, text, ordinal, content_sha256 FROM kb.knowledge_chunk "
                               "WHERE id = %s AND source_version_id = %s", (chunk_id, row["id"])).fetchone()
            if old is None:
                raise NotFoundError(f"chunk {chunk_id} tidak ditemukan")
        sha = _sha(text)
        reembed = old is None or old["content_sha256"] != sha
        vector, model = _embedding_for(text) if reembed else (None, None)
        if old is None:
            ordinal = conn.execute("SELECT coalesce(max(ordinal), 0) + 1 AS n FROM kb.knowledge_chunk "
                                   "WHERE source_version_id = %s", (row["id"],)).fetchone()["n"]
            new = conn.execute(
                "INSERT INTO kb.knowledge_chunk (source_version_id, article_ref, heading, ordinal, text, content_sha256, "
                "embed_model, embedding) VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector) RETURNING id",
                (row["id"], article_ref, heading, ordinal, text, sha, model, vector)).fetchone()
            chunk_id = new["id"]
        elif reembed:
            conn.execute("UPDATE kb.knowledge_chunk SET article_ref = %s, heading = %s, text = %s, content_sha256 = %s, "
                         "embed_model = %s, embedding = %s::vector WHERE id = %s",
                         (article_ref, heading, text, sha, model, vector, chunk_id))
        else:
            conn.execute("UPDATE kb.knowledge_chunk SET article_ref = %s, heading = %s WHERE id = %s",
                         (article_ref, heading, chunk_id))
        rev = _bump(conn, "source", row, actor)
        after = {"article_ref": article_ref, "heading": heading, "text": text}
        _record(conn, "source", row, actor, f"chunk:{chunk_id}", "add" if old is None else "update",
                {k: old[k] for k in ("article_ref", "heading", "text")} if old else None, after, rev)
    return {"version": version, "revision": rev, "id": chunk_id, "reembedded": bool(reembed and vector)}


def delete_chunk(source_code: str, version: str, chunk_id: int, *, revision: int | None, actor: str) -> dict[str, Any]:
    with pg() as conn:
        row = _lock_draft(conn, "source", version, revision, source_code)
        old = conn.execute("DELETE FROM kb.knowledge_chunk WHERE id = %s AND source_version_id = %s "
                           "RETURNING article_ref, heading, text", (chunk_id, row["id"])).fetchone()
        if not old:
            raise NotFoundError(f"chunk {chunk_id} tidak ditemukan")
        rev = _bump(conn, "source", row, actor)
        _record(conn, "source", row, actor, f"chunk:{chunk_id}", "delete", dict(old), None, rev)
    return {"version": version, "revision": rev}


# =====================================================================================
# Diff antar versi (per nilai)
# =====================================================================================


def _changes(a: dict[str, Any], b: dict[str, Any], brief: Callable[[str, Any], dict[str, Any]]) -> dict[str, Any]:
    changed = []
    for k in sorted(a.keys() & b.keys()):
        if a[k] != b[k]:
            if isinstance(a[k], dict) and isinstance(b[k], dict):
                fields = sorted(f for f in a[k].keys() | b[k].keys() if a[k].get(f) != b[k].get(f))
                changes = {f: {"old": a[k].get(f), "new": b[k].get(f)} for f in fields}
            else:
                fields, changes = ["value"], {"value": {"old": a[k], "new": b[k]}}
            changed.append({**brief(k, b[k]), "fields": fields, "changes": changes})
    return {"added": [brief(k, b[k]) for k in sorted(b.keys() - a.keys())],
            "removed": [brief(k, a[k]) for k in sorted(a.keys() - b.keys())],
            "changed": changed}


def diff(kind: Kind, old: str, new: str, source_code: str | None = None) -> dict[str, Any]:
    if kind == "bundle":
        out = repo.diff_bundles(old, new)
        fa, fb = repo.bundle_files(old), repo.bundle_files(new)

        def tags(files: dict[str, str]) -> dict[str, Any]:
            data = plain((_load(files.get(TAG_CATALOG_FILE, "")) or {}).get("message_types") or {})
            return {f"{mt}/{tag}": name for mt, t in data.items() for tag, name in t.items()}

        out["tags"] = _changes(tags(fa), tags(fb), lambda k, _v: {"key": k})

        def ext(files: dict[str, str]) -> dict[str, Any]:
            flat = {}
            for name in EXTRACTION_FILES:
                d = describe_extraction(_load(files.get(f"extraction/{name}.yaml", "")))
                for key, value in d["scalars"].items():
                    flat[f"{name}/{key}"] = value
                for coll, c in d["collections"].items():
                    for i, e in enumerate(c["entries"]):
                        flat[f"{name}/{coll}/{e.get(c['id_field']) if c['id_field'] else i}"] = e
            return flat

        out["extraction"] = _changes(ext(fa), ext(fb), lambda k, _v: {"key": k})
        return out
    if kind == "master_data":
        a = {f"{c}/{k}": v for c, e in _master_data(old).items() for k, v in e.items()}
        b = {f"{c}/{k}": v for c, e in _master_data(new).items() for k, v in e.items()}
        return {"from": old, "to": new, "entries": _changes(a, b, lambda k, _v: {"key": k})}

    def chunks(version: str) -> dict[str, Any]:
        info = version_info("source", version, source_code)
        with pg() as conn:
            rows = conn.execute("SELECT article_ref, ordinal, heading, text FROM kb.knowledge_chunk "
                                "WHERE source_version_id = %s", (info["id"],)).fetchall()
        return {f"{r['article_ref']}#{r['ordinal']}": {"heading": r["heading"], "text": r["text"]} for r in rows}

    return {"from": old, "to": new, "chunks": _changes(chunks(old), chunks(new), lambda k, _v: {"key": k})}
