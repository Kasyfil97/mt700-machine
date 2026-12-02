from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from lc_service.errors import PROBLEM_MEDIA_TYPE, TRACE_HEADER, ServiceError

SECRET = "PT RAHASIA NASABAH LC-0099"


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: int
    name: str


class _DomainError(ServiceError):
    status = 409
    code = "contoh_konflik"
    title = "Contoh konflik"


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    @app.get("/_test/domain")
    async def domain() -> None:
        raise _DomainError("Penjelasan aman.", extra={"jumlah": 2})

    @app.get("/_test/generic")
    async def generic() -> None:
        raise ServiceError(code="kode_khusus", status=400, title="Judul khusus")

    @app.post("/_test/body")
    async def body(payload: _Body) -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/_test/http")
    async def http() -> None:
        raise HTTPException(status_code=403, detail="Peran tidak cukup.")

    @app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError(f"gagal memproses {SECRET}")

    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _assert_problem(resp, status: int, code: str) -> dict:
    assert resp.status_code == status
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = resp.json()
    for key in ("type", "title", "status", "code", "trace_id"):
        assert key in body, key
    assert body["status"] == status
    assert body["code"] == code
    assert body["type"].endswith(code)
    assert body["trace_id"] and resp.headers[TRACE_HEADER] == body["trace_id"]
    return body


def test_domain_error_is_problem_json(client: TestClient) -> None:
    body = _assert_problem(client.get("/_test/domain"), 409, "contoh_konflik")
    assert body["title"] == "Contoh konflik"
    assert body["detail"] == "Penjelasan aman."
    assert body["jumlah"] == 2


def test_service_error_overrides_via_constructor(client: TestClient) -> None:
    body = _assert_problem(client.get("/_test/generic"), 400, "kode_khusus")
    assert body["title"] == "Judul khusus"
    assert "detail" not in body


def test_trace_ids_differ_per_request(client: TestClient) -> None:
    a = client.get("/_test/domain").json()["trace_id"]
    b = client.get("/_test/domain").json()["trace_id"]
    assert a != b


def test_caller_trace_header_is_not_echoed(client: TestClient) -> None:
    resp = client.get("/_test/domain", headers={TRACE_HEADER: SECRET})
    assert SECRET not in resp.text
    assert resp.headers[TRACE_HEADER] != SECRET


def test_request_validation_error_does_not_echo_input(client: TestClient) -> None:
    payload = {"amount": SECRET, "name": 123, SECRET: "x", "extra_ok": SECRET}
    resp = client.post("/_test/body", json=payload)
    body = _assert_problem(resp, 422, "validasi_request_gagal")
    assert SECRET not in resp.text
    assert "RAHASIA" not in resp.text
    locs = [e["loc"] for e in body["errors"]]
    assert ["body", "amount"] in locs
    # Key berbentuk aneh dari input disamarkan; key berbentuk identifier dibiarkan.
    assert ["body", "<disamarkan>"] in locs
    assert ["body", "extra_ok"] in locs
    for err in body["errors"]:
        assert set(err) == {"loc", "type"}


def test_malformed_json_body_is_problem_json(client: TestClient) -> None:
    resp = client.post(
        "/_test/body", content=b'{"amount": ' + SECRET.encode(), headers={"content-type": "application/json"}
    )
    _assert_problem(resp, 422, "validasi_request_gagal")
    assert SECRET not in resp.text


def test_http_exception_is_problem_json(client: TestClient) -> None:
    body = _assert_problem(client.get("/_test/http"), 403, "tidak_diizinkan")
    assert body["detail"] == "Peran tidak cukup."


def test_not_found_is_problem_json(client: TestClient) -> None:
    _assert_problem(client.get("/tidak-ada"), 404, "tidak_ditemukan")


def test_method_not_allowed_is_problem_json(client: TestClient) -> None:
    _assert_problem(client.post("/health"), 405, "metode_tidak_diizinkan")


def test_unhandled_error_hides_message_in_response_and_log(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        resp = client.get("/_test/boom")
    body = _assert_problem(resp, 500, "kesalahan_internal")
    assert "detail" not in body
    assert SECRET not in resp.text
    assert SECRET not in caplog.text
    assert "RuntimeError" in caplog.text
