"""Format error problem+json (RFC 9457).

Setiap respons error memuat ``type``, ``title``, ``status``, ``code``, dan ``trace_id``.
Isi input (teks LC, nilai field, isi body) tidak pernah ikut di respons maupun log.
Pesan ``detail`` hanya boleh berisi teks yang ditulis developer, bukan nilai dari input.
"""

from __future__ import annotations

import logging
import re
from http import HTTPStatus
import uuid
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

PROBLEM_MEDIA_TYPE = "application/problem+json"
PROBLEM_TYPE_PREFIX = "urn:lc-service:problem:"
TRACE_HEADER = "X-Trace-ID"

_SAFE_LOC_PART = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_REDACTED = "<disamarkan>"

_HTTP_CODES: dict[int, tuple[str, str]] = {
    400: ("request_tidak_valid", "Request tidak valid"),
    401: ("tidak_terautentikasi", "Tidak terautentikasi"),
    403: ("tidak_diizinkan", "Tidak diizinkan"),
    404: ("tidak_ditemukan", "Tidak ditemukan"),
    405: ("metode_tidak_diizinkan", "Metode tidak diizinkan"),
    413: ("payload_terlalu_besar", "Payload terlalu besar"),
    415: ("media_type_tidak_didukung", "Media type tidak didukung"),
    422: ("request_tidak_valid", "Request tidak valid"),
    429: ("terlalu_banyak_request", "Terlalu banyak request"),
    503: ("layanan_tidak_tersedia", "Layanan tidak tersedia"),
    504: ("batas_waktu_habis", "Batas waktu habis"),
}


class ServiceError(Exception):
    """Error domain yang dipetakan ke problem+json.

    Subkelas cukup mengganti ``status``, ``code``, dan ``title``. ``detail`` dan
    ``extra`` harus aman untuk dikirim ke pemanggil (tanpa isi LC).
    """

    status: int = 422
    code: str = "kesalahan_layanan"
    title: str = "Kesalahan layanan"

    def __init__(
        self,
        detail: str | None = None,
        *,
        code: str | None = None,
        status: int | None = None,
        title: str | None = None,
        extra: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status
        if title is not None:
            self.title = title
        self.detail = detail
        self.extra: dict[str, Any] = dict(extra or {})
        #: Header respons tambahan (mis. ``WWW-Authenticate``); nilainya harus buatan developer.
        self.headers: dict[str, str] = dict(headers or {})
        super().__init__(detail or self.title)


def new_trace_id() -> str:
    return uuid.uuid4().hex


def trace_id_for(request: Request) -> str:
    """Trace ID request ini; dibuat jika middleware belum mengisinya."""
    trace_id = getattr(request.state, "trace_id", None)
    if not trace_id:
        trace_id = new_trace_id()
        request.state.trace_id = trace_id
    return trace_id


def problem_body(
    *,
    trace_id: str,
    status: int,
    code: str,
    title: str,
    detail: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Isi dokumen problem+json (dipakai juga untuk ``stage2_error`` di alur gabungan)."""
    body: dict[str, Any] = {
        "type": PROBLEM_TYPE_PREFIX + code,
        "title": title,
        "status": status,
        "code": code,
        "trace_id": trace_id,
    }
    if detail:
        body["detail"] = detail
    for key, value in (extra or {}).items():
        body.setdefault(key, value)
    return body


def service_error_body(exc: ServiceError, trace_id: str) -> dict[str, Any]:
    return problem_body(
        trace_id=trace_id, status=exc.status, code=exc.code, title=exc.title, detail=exc.detail, extra=exc.extra
    )


def problem_response(
    request: Request,
    *,
    status: int,
    code: str,
    title: str,
    detail: str | None = None,
    extra: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    trace_id = trace_id_for(request)
    body = problem_body(trace_id=trace_id, status=status, code=code, title=title, detail=detail, extra=extra)
    all_headers = {TRACE_HEADER: trace_id, **(headers or {})}
    return JSONResponse(body, status_code=status, media_type=PROBLEM_MEDIA_TYPE, headers=all_headers)


def safe_loc(loc: tuple[Any, ...] | list[Any]) -> list[str | int]:
    """Lokasi error validasi, dengan bagian yang tidak berbentuk identifier disamarkan.

    Nama key bisa berasal dari input pemanggil, sehingga hanya bentuk aman yang dibiarkan.
    """
    out: list[str | int] = []
    for part in loc:
        if isinstance(part, int) and not isinstance(part, bool):
            out.append(part)
        elif isinstance(part, str) and _SAFE_LOC_PART.match(part):
            out.append(part)
        else:
            out.append(_REDACTED)
    return out


async def _service_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ServiceError)
    return problem_response(
        request,
        status=exc.status,
        code=exc.code,
        title=exc.title,
        detail=exc.detail,
        extra=exc.extra,
        headers=getattr(exc, "headers", None),
    )


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = [{"loc": safe_loc(err.get("loc", ())), "type": str(err.get("type", "unknown"))} for err in exc.errors()]
    return problem_response(
        request,
        status=422,
        code="validasi_request_gagal",
        title="Request tidak lolos validasi",
        detail="Struktur request tidak sesuai skema.",
        extra={"errors": errors},
    )


async def _http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code, title = _HTTP_CODES.get(exc.status_code, ("http_error", "Kesalahan HTTP"))
    detail = exc.detail if isinstance(exc.detail, str) else None
    if detail is not None and detail in {title, _status_phrase(exc.status_code)}:
        detail = None  # frasa standar Starlette tidak menambah informasi
    return problem_response(
        request, status=exc.status_code, code=code, title=title, detail=detail, headers=exc.headers
    )


def _status_phrase(status: int) -> str | None:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return None


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    trace_id = trace_id_for(request)
    # Hanya jenis exception yang dicatat: pesan exception bisa memuat isi LC.
    logger.error("unhandled exception type=%s trace_id=%s", type(exc).__name__, trace_id)
    return problem_response(
        request, status=500, code="kesalahan_internal", title="Kesalahan internal"
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ServiceError, _service_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)


class TraceIdMiddleware:
    """Middleware ASGI murni: membuat trace ID per request dan memasangnya di header respons.

    Trace ID selalu dibuat server; header dari pemanggil tidak dipakai supaya nilai input
    tidak pernah digemakan.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        trace_id = new_trace_id()
        scope.setdefault("state", {})["trace_id"] = trace_id
        header = (TRACE_HEADER.lower().encode("latin-1"), trace_id.encode("latin-1"))

        async def send_with_trace(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [h for h in message.get("headers", []) if h[0].lower() != header[0]]
                headers.append(header)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_trace)
