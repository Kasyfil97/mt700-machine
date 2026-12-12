"""Edit knowledge per nilai di draft (butuh Postgres stack compose; di-skip bila tidak tersedia).

Jalankan dengan ``TM_PG_DSN=postgresql://trade:trade@localhost:5433/trade``. Setiap test membuat
versi draft bernama ``test-<acak>`` dan menghapusnya lagi.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

os.environ.setdefault("TM_PG_DSN", "postgresql://trade:trade@localhost:5433/trade")
os.environ["EMBED_URL"] = ""  # jangan memanggil layanan embedding dari test

psycopg = pytest.importorskip("psycopg")

from tm_common.config import get_settings  # noqa: E402
from tm_common.db import pg, pg_fetchone  # noqa: E402
from tm_common.kb import edit, repo  # noqa: E402

REPO_KB = Path(__file__).resolve().parents[3] / "knowledge_base"


def _db_available() -> bool:
    try:
        get_settings.cache_clear() if hasattr(get_settings, "cache_clear") else None
        with psycopg.connect(get_settings().pg_dsn, connect_timeout=2) as conn:
            conn.execute("SELECT revision FROM kb.bundle_version LIMIT 0")
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="Postgres compose (dengan migrasi 002) tidak tersedia")


@pytest.fixture()
def bundle_draft():
    version = f"test-{uuid.uuid4().hex[:8]}"
    repo.create_bundle_version(version, repo.read_bundle_dir(REPO_KB), actor="pytest")
    yield version
    try:
        repo.delete_draft("bundle", version, "pytest")
    except repo.KnowledgeError:
        pass


@pytest.fixture()
def master_draft():
    version = f"test-{uuid.uuid4().hex[:8]}"
    repo.create_master_data_version(version, {"port_alias": {"BUSAN": {"country": "KR", "aliases": ["BUSAN"]}}},
                                    actor="pytest")
    yield version
    try:
        repo.delete_draft("master_data", version, "pytest")
    except repo.KnowledgeError:
        pass


def _rev(version: str) -> int:
    return edit.version_info("bundle", version)["revision"]


def _rule_row(version: str, code: str) -> dict:
    return pg_fetchone("SELECT r.* FROM kb.rule r JOIN kb.bundle_version v ON v.id = r.bundle_id "
                       "WHERE v.version = %s AND r.rule_code = %s", (version, code))


def test_update_rule_changes_yaml_and_rule_row_and_keeps_comments(bundle_draft: str) -> None:
    out = edit.update_rule(bundle_draft, "2026.1", "INV-TITLE",
                           {"rule_text": {"tidak_disebut": "Invoice\nCommercial Invoice", "disebut": "Sesuai LC"}},
                           revision=0, actor="pytest")
    assert out["revision"] == 1
    assert _rule_row(bundle_draft, "INV-TITLE")["rule_text"]["disebut"] == "Sesuai LC"
    content = edit.get_file(bundle_draft, "rulesets/2026.1/invoice.yaml")["content"]
    assert "# Rules!2" in content  # komentar item tetap ada
    assert 'disebut: "Sesuai LC"' in content
    assert "tidak_disebut: |-\n        Invoice\n        Commercial Invoice" in content


def test_stale_revision_is_rejected(bundle_draft: str) -> None:
    edit.update_rule(bundle_draft, "2026.1", "INV-TITLE", {"citation": "ISBP 745 C1"}, revision=0, actor="pytest")
    with pytest.raises(edit.ConflictError):
        edit.update_rule(bundle_draft, "2026.1", "INV-TITLE", {"citation": "ISBP 745 C2"}, revision=0, actor="pytest")


def test_invalid_value_is_rejected_and_db_unchanged(bundle_draft: str) -> None:
    before = edit.get_file(bundle_draft, "rulesets/2026.1/invoice.yaml")["content"]
    with pytest.raises(repo.KnowledgeError, match="katalog tag MT700"):
        edit.update_rule(bundle_draft, "2026.1", "INV-TITLE", {"source_tags": ["99Z"]}, revision=0, actor="pytest")
    assert edit.get_file(bundle_draft, "rulesets/2026.1/invoice.yaml")["content"] == before
    assert _rev(bundle_draft) == 0


def test_tag_catalog_edit_and_delete_guarded_by_rules(bundle_draft: str) -> None:
    edit.put_tag(bundle_draft, "MT700", "48", "Period for Presentation", revision=0, actor="pytest")
    assert edit.list_tags(bundle_draft)["message_types"]["MT700"]["48"] == "Period for Presentation"
    # 46A dipakai rule -> tidak boleh dihapus
    with pytest.raises(repo.KnowledgeError):
        edit.delete_tag(bundle_draft, "MT700", "46A", revision=1, actor="pytest")
    edit.put_tag(bundle_draft, "MT700", "99Z", "Test Field", revision=1, actor="pytest", create=True)
    edit.delete_tag(bundle_draft, "MT700", "99Z", revision=2, actor="pytest")
    assert "99Z" not in edit.list_tags(bundle_draft)["message_types"]["MT700"]


def test_extraction_entry_edit(bundle_draft: str) -> None:
    ext = edit.list_extraction(bundle_draft)["files"]["synonyms"]["collections"]["synonyms"]
    assert ext["id_field"] == "document_type"
    entry = next(e for e in ext["entries"] if e["document_type"] == "INVOICE")
    edit.put_extraction_entry(bundle_draft, "synonyms", "synonyms", "INVOICE",
                              {**entry, "titles": [*entry["titles"], "SALES INVOICE"]}, revision=0, actor="pytest")
    again = edit.list_extraction(bundle_draft)["files"]["synonyms"]["collections"]["synonyms"]["entries"]
    assert "SALES INVOICE" in next(e for e in again if e["document_type"] == "INVOICE")["titles"]


def test_locked_version_cannot_be_edited(bundle_draft: str) -> None:
    repo.approve("bundle", bundle_draft, "pytest")
    with pytest.raises(repo.KnowledgeError, match="tidak bisa diubah"):
        edit.update_rule(bundle_draft, "2026.1", "INV-TITLE", {"citation": "X"}, revision=None, actor="pytest")
    # bersihkan: versi approved tidak bisa dihapus lewat API; hapus langsung untuk data test
    with pg() as conn:
        conn.execute("ALTER TABLE kb.bundle_version DISABLE TRIGGER bundle_version_guard")
        conn.execute("ALTER TABLE kb.bundle_file DISABLE TRIGGER bundle_file_guard")
        conn.execute("ALTER TABLE kb.rule DISABLE TRIGGER rule_guard")
        conn.execute("DELETE FROM kb.bundle_version WHERE version = %s", (bundle_draft,))
        conn.execute("ALTER TABLE kb.rule ENABLE TRIGGER rule_guard")
        conn.execute("ALTER TABLE kb.bundle_file ENABLE TRIGGER bundle_file_guard")
        conn.execute("ALTER TABLE kb.bundle_version ENABLE TRIGGER bundle_version_guard")


def test_master_data_entry_edit(master_draft: str) -> None:
    edit.put_master_entry(master_draft, "port_alias", "BUSAN", {"country": "KR", "aliases": ["BUSAN", "PUSAN"]},
                          revision=0, actor="pytest")
    edit.put_master_entry(master_draft, "port_alias", "NINGBO", {"country": "CN", "aliases": ["NINGBO"]},
                          revision=1, actor="pytest", create=True)
    data = edit.list_master_data(master_draft)["data"]["port_alias"]
    assert data["BUSAN"]["aliases"] == ["BUSAN", "PUSAN"] and "NINGBO" in data
    edit.delete_master_entry(master_draft, "port_alias", "NINGBO", revision=2, actor="pytest")
    assert "NINGBO" not in edit.list_master_data(master_draft)["data"]["port_alias"]
    assert edit.version_info("master_data", master_draft)["edits"] == 3
