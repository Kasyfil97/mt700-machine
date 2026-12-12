"""Penyimpanan file job di volume bersama (pengganti MinIO sementara).

Semua akses file lewat modul ini supaya nanti mudah diganti object storage (MinIO/S3).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from tm_common.config import get_settings

_SAFE = re.compile(r"[^A-Za-z0-9._ -]+")


def safe_name(name: str) -> str:
    base = Path(name).name or "file"
    cleaned = _SAFE.sub("_", base).strip(" .") or "file"
    return cleaned[:150]


def job_dir(job_id: str) -> Path:
    path = get_settings().data_dir / "jobs" / str(job_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_job_file(job_id: str, file_id: str, name: str, data: bytes) -> tuple[str, str]:
    """Simpan file; kembalikan (path relatif terhadap data_dir, sha256)."""
    rel = Path("jobs") / str(job_id) / "files" / f"{file_id}_{safe_name(name)}"
    full = get_settings().data_dir / rel
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(data)
    return rel.as_posix(), hashlib.sha256(data).hexdigest()


def read(rel_path: str) -> bytes:
    full = (get_settings().data_dir / rel_path).resolve()
    root = get_settings().data_dir.resolve()
    if root not in full.parents:
        raise ValueError("path di luar data_dir")
    return full.read_bytes()


def absolute(rel_path: str) -> Path:
    return get_settings().data_dir / rel_path


RENDER_SCALE = 2.0  # 144 dpi: cukup tajam untuk membaca stempel/tanda tangan


def page_image(job_id: str, file_id: str, rel_path: str, page: int) -> bytes:
    """PNG satu halaman PDF (1-based), di-cache di volume job.

    Dipakai UI agar analis bisa melihat halaman asli di samping temuan.
    """
    cache = job_dir(job_id) / "pages" / f"{safe_name(file_id)}_{int(page)}.png"
    if cache.exists():
        return cache.read_bytes()
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(read(rel_path))
    try:
        if not 1 <= page <= len(pdf):
            raise IndexError(f"halaman {page} di luar 1..{len(pdf)}")
        image = pdf[page - 1].render(scale=RENDER_SCALE).to_pil()
    finally:
        pdf.close()
    buf = io.BytesIO()
    image.save(buf, format="PNG", optimize=True)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(buf.getvalue())
    return buf.getvalue()


def page_count(rel_path: str) -> int:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(read(rel_path))
    try:
        return len(pdf)
    finally:
        pdf.close()
