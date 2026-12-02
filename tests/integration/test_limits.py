"""Batas ukuran body, jumlah file, ukuran per file, dan total upload (U12, origin R7, R37)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from lc_service.security import ROLE_GABUNGAN, ROLE_TAHAP1, ROLE_TAHAP2, UploadLimits
from lc_service.security.limits import MULTIPART_OVERHEAD_BYTES, _LimitedMultiPartParser
from tests.integration.api_support import auth_env, bearer, mt700_pdf, multipart_files

MAX_FILE = 4096
MAX_TOTAL = 10_000
MAX_STAGE2 = 2048
LIMIT_ENV = {
    "LC_MAX_FILES": "2",
    "LC_MAX_FILE_BYTES": str(MAX_FILE),
    "LC_MAX_TOTAL_BYTES": str(MAX_TOTAL),
    "LC_MAX_STAGE2_BODY_BYTES": str(MAX_STAGE2),
}


@pytest.fixture
def client(make_app):
    with TestClient(make_app(auth_env(**LIMIT_ENV))) as c:
        yield c


def _pdf_like(size: int) -> bytes:
    """Bytes berawalan %PDF- (lolos cek magic byte) dengan ukuran tertentu."""
    return b"%PDF-1.4\n" + b"0" * (size - 9)


def _problem(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["code"] == code
    assert body["trace_id"] == resp.headers["X-Trace-ID"]
    return body


@pytest.mark.parametrize(("path", "role"), [("/v1/tahap1", ROLE_TAHAP1), ("/v1/gabungan", ROLE_GABUNGAN)])
def test_body_over_limit_is_413_before_reading(client: TestClient, path: str, role: str) -> None:
    files = multipart_files(_pdf_like(MAX_TOTAL + MULTIPART_OVERHEAD_BYTES + 10 * 1024))
    body = _problem(client.post(path, files=files, headers=bearer(role)), 413, "body_terlalu_besar")
    assert body["batas_byte"] == UploadLimits(2, MAX_FILE, MAX_TOTAL).body_limit


def test_streamed_body_without_content_length_is_counted(client: TestClient) -> None:
    chunk = b"x" * 8192
    total = UploadLimits(2, MAX_FILE, MAX_TOTAL).body_limit + len(chunk)

    def stream():
        sent = 0
        while sent < total:
            sent += len(chunk)
            yield chunk

    headers = {**bearer(ROLE_TAHAP1), "Content-Type": "multipart/form-data; boundary=batas"}
    resp = client.post("/v1/tahap1", content=stream(), headers=headers)
    assert "content-length" not in {k.lower() for k in resp.request.headers}
    _problem(resp, 413, "body_terlalu_besar")


def test_too_many_files_is_413(client: TestClient) -> None:
    files = multipart_files(mt700_pdf(), mt700_pdf(), mt700_pdf())
    body = _problem(client.post("/v1/tahap1", files=files, headers=bearer(ROLE_TAHAP1)), 413, "terlalu_banyak_file")
    assert body["batas_file"] == 2


def test_single_file_over_limit_is_413(client: TestClient) -> None:
    files = multipart_files(_pdf_like(100), _pdf_like(MAX_FILE + 1))
    body = _problem(client.post("/v1/tahap1", files=files, headers=bearer(ROLE_TAHAP1)), 413, "pdf_terlalu_besar")
    assert body["indeks_file"] == 1


def test_total_over_limit_is_413(make_app) -> None:
    env = auth_env(**{**LIMIT_ENV, "LC_MAX_FILES": "5"})
    files = multipart_files(*(_pdf_like(MAX_FILE) for _ in range(3)))  # 12 288 > 10 000
    with TestClient(make_app(env)) as c:
        resp = c.post("/v1/tahap1", files=files, headers=bearer(ROLE_TAHAP1))
    _problem(resp, 413, "total_upload_terlalu_besar")


def test_stage2_body_over_limit_is_413(client: TestClient) -> None:
    resp = client.post("/v1/tahap2", json={"x": "y" * MAX_STAGE2}, headers=bearer(ROLE_TAHAP2))
    _problem(resp, 413, "body_terlalu_besar")


def test_other_routes_have_small_default_limit(client: TestClient) -> None:
    from lc_service.security.limits import DEFAULT_BODY_LIMIT_BYTES

    resp = client.post("/v1/admin/kb/reload", content=b"x" * (DEFAULT_BODY_LIMIT_BYTES + 1))
    _problem(resp, 413, "body_terlalu_besar")


def test_uploads_stay_in_memory() -> None:
    limits = UploadLimits(max_files=2, max_file_bytes=MAX_FILE, max_total_bytes=MAX_TOTAL)

    async def empty():
        if False:
            yield b""

    parser = _LimitedMultiPartParser(Headers({"content-type": "multipart/form-data; boundary=b"}), empty(), limits=limits)
    # File di atas batas sudah ditolak sebelum SpooledTemporaryFile pindah ke disk.
    assert parser.spool_max_size > limits.max_file_bytes
