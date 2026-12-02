"""Fixture bersama untuk integrasi pada sampel asli di ``documents/`` (dilewati jika tidak ada).

Teks sampel hanya ada di memori; tidak ada teks sampel yang ditulis ke file.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from lc_service.config import Settings
from lc_service.pdf import PdfWorkerPool, extract_pdf_sync, parse_layout
from lc_service.swift import ParsedMessage, parse_messages

SAMPLES_DIR = Path(__file__).resolve().parents[2] / "documents" / "Sampel Dokumen Eksplorasi"


def sample_pdfs() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in sorted(SAMPLES_DIR.glob("*/Copy SWIFT Incoming-*.pdf")):
        found[path.parent.name[:2]] = path
    return found


SAMPLE_PDFS = sample_pdfs()
SAMPLES_AVAILABLE = len(SAMPLE_PDFS) == 10
requires_samples = pytest.mark.skipif(not SAMPLES_AVAILABLE, reason="sampel asli di documents/ tidak tersedia")


@pytest.fixture(scope="session")
def sample_messages() -> Iterator[dict[str, tuple[ParsedMessage, ...]]]:
    """Pesan terparse per nomor sampel ("01".."10")."""
    if not SAMPLES_AVAILABLE:
        pytest.skip("sampel asli di documents/ tidak tersedia")
    settings = Settings(environment="local", max_pages_per_file=50, parse_timeout_seconds=60)
    with PdfWorkerPool.from_settings(settings, max_workers=2) as pool:
        result = {}
        for sample_id, path in SAMPLE_PDFS.items():
            extracted = extract_pdf_sync(path.read_bytes(), settings, pool=pool)
            result[sample_id] = parse_messages(parse_layout(extracted.pages).messages)
    yield result


# --- fixture API (U12) ---------------------------------------------------------------


@pytest.fixture(scope="session")
def api_pool() -> Iterator[PdfWorkerPool]:
    """Satu pool worker PDF untuk semua test API (start worker spawn mahal di Windows)."""
    with PdfWorkerPool(memory_limit_mb=512, timeout_seconds=60, max_workers=2) as pool:
        yield pool


@pytest.fixture(scope="session")
def repo_registry():
    from lc_service.kb import KBRegistry
    from tests.integration.api_support import repo_kb_dir

    return KBRegistry(repo_kb_dir())


@pytest.fixture
def make_app(api_pool: PdfWorkerPool, repo_registry):
    from tests.integration.api_support import ApiFactory, StubJwks

    return ApiFactory(pool=api_pool, registry=repo_registry, jwks=StubJwks())


# --- output gabungan sampel asli (U13) ----------------------------------------------------


@pytest.fixture(scope="session")
def combined_sample_outputs(api_pool: PdfWorkerPool, repo_registry) -> dict[str, dict]:
    """Respons ``POST /v1/gabungan`` per nomor sampel ("01".."10"), deterministik.

    Lokal tanpa autentikasi, kunci HMAC tetap, dan classifier palsu yang selalu menjawab
    ``TIDAK_TAHU`` (tanpa jaringan). Respons hanya disimpan di memori.
    """
    if not SAMPLES_AVAILABLE:
        pytest.skip("sampel asli di documents/ tidak tersedia")
    from fastapi.testclient import TestClient

    from lc_service.llm import FakeClassifier
    from tests.integration.api_support import ApiFactory, StubJwks, local_env, multipart_files

    factory = ApiFactory(pool=api_pool, registry=repo_registry, jwks=StubJwks())
    outputs: dict[str, dict] = {}
    with TestClient(factory(local_env(), classifier=FakeClassifier())) as client:
        for sample_id, path in SAMPLE_PDFS.items():
            resp = client.post("/v1/gabungan", files=multipart_files(path.read_bytes()))
            assert resp.status_code == 200, f"sampel {sample_id}: HTTP {resp.status_code}"
            outputs[sample_id] = resp.json()
    return outputs
