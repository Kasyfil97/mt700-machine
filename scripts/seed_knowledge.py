"""Seed knowledge ke PostgreSQL (berversi, idempoten).

Contoh (dari root repo, atau di container: ``docker compose run --rm gateway python scripts/seed_knowledge.py``):

    python scripts/seed_knowledge.py --bundle-version 2026.12.1 --activate --approver "trade-ops"

- Bundle rule set + extraction KB dari ``knowledge_base/`` (versi = --bundle-version).
- Sumber UCP/ISBP dari ``knowledge_base/sources/sources.yaml`` (PDF di ``documents/``), dipotong per
  pasal dan di-embed lewat EMBED_URL. Chunk yang isinya tidak berubah tidak di-embed ulang.
- Master data dari ``knowledge_base/master_data/master_data.yaml``.

Menjalankan ulang dengan versi & isi yang sama tidak membuat duplikat. Mengubah isi tanpa menaikkan
versi akan ditolak (versi approved bersifat immutable).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from ruamel.yaml import YAML

from tm_common.kb import repo

ROOT = Path(__file__).resolve().parents[1]


def _yaml(path: Path) -> dict:
    return YAML(typ="safe").load(path.read_text(encoding="utf-8"))


def _finish(kind: str, row: dict, args: argparse.Namespace, source_code: str | None = None) -> None:
    label = f"{kind} {source_code + '/' if source_code else ''}{row['version']}"
    print(f"{label}: {'dibuat' if row.get('created') else 'sudah ada'} (status {row['status']})")
    if not args.activate:
        return
    if row["status"] == "draft":
        repo.approve(kind, row["version"], args.approver, source_code=source_code)  # type: ignore[arg-type]
    repo.activate(kind, row["version"], args.approver, source_code=source_code)  # type: ignore[arg-type]
    print(f"{label}: aktif")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kb-dir", type=Path, default=ROOT / "knowledge_base")
    parser.add_argument("--bundle-version", required=True, help="nomor versi bundle rule set, mis. 2026.12.1")
    parser.add_argument("--description", default=None)
    parser.add_argument("--activate", action="store_true", help="approve + aktifkan versi yang di-seed")
    parser.add_argument("--approver", default="seed-script")
    parser.add_argument("--skip-sources", action="store_true")
    parser.add_argument("--skip-master-data", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    files = repo.read_bundle_dir(args.kb_dir)
    row = repo.create_bundle_version(args.bundle_version, files, description=args.description, actor=args.approver)
    _finish("bundle", row, args)

    if not args.skip_master_data:
        md = _yaml(args.kb_dir / "master_data" / "master_data.yaml")
        row = repo.create_master_data_version(str(md["version"]), md["data"], description=md.get("description"),
                                              actor=args.approver)
        _finish("master_data", row, args)

    if not args.skip_sources:
        for src in _yaml(args.kb_dir / "sources" / "sources.yaml")["sources"]:
            path = ROOT / src["path"]
            if not path.exists():
                print(f"PERINGATAN: {path} tidak ada; sumber {src['source_code']} dilewati", file=sys.stderr)
                continue
            row = repo.create_source_version(src["source_code"], str(src["version"]), src["title"],
                                             path.read_bytes(), file_name=path.name, actor=args.approver)
            _finish("source", row, args, source_code=src["source_code"])
    print("aktif sekarang:", repo.active_versions())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
