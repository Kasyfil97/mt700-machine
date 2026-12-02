"""Batas ukuran request dan upload (origin R7, R37).

Dua lapis:

1. :class:`BodySizeLimitMiddleware` — middleware ASGI murni yang menegakkan batas total byte
   body per rute: ``Content-Length`` yang melebihi batas langsung ditolak 413 tanpa membaca
   body, dan byte yang di-stream dihitung sehingga body tanpa ``Content-Length`` (chunked) atau
   dengan ``Content-Length`` palsu juga berhenti di batas. FastAPI yang terpasang tidak
   menegakkan batas body sendiri (lihat KTD plan).
2. :func:`read_multipart_upload` — parser multipart dengan batas jumlah file, ukuran per file,
   dan total ukuran file, dicek *saat* byte masuk (bukan setelah seluruh body dibaca).
   Data file disimpan di memori: ``spool_max_size`` parser di atas batas per file, sehingga
   file sementara tidak pernah dibuat di disk. Bytes dikembalikan ke pemanggil dan objek
   upload langsung ditutup; tidak ada yang disimpan setelah request selesai.

Semua penolakan berupa problem+json tanpa isi input.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from python_multipart.multipart import parse_options_header
from starlette.datastructures import Headers, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from lc_service.errors import PROBLEM_MEDIA_TYPE, TRACE_HEADER, ServiceError, service_error_body
from lc_service.pdf import PdfTooLargeError

#: Ruang untuk header multipart (boundary, Content-Disposition) dan field teks di luar data file.
MULTIPART_OVERHEAD_BYTES = 64 * 1024
#: Tambahan ruang per file untuk header bagian multipart.
MULTIPART_PER_FILE_OVERHEAD_BYTES = 1024
#: Batas body untuk rute tanpa batas khusus (mis. admin, health).
DEFAULT_BODY_LIMIT_BYTES = 64 * 1024
#: Ukuran maksimum satu field teks multipart (mis. ``status_amandemen``).
MAX_FIELD_BYTES = 16 * 1024
#: Jumlah maksimum field teks multipart.
MAX_TEXT_FIELDS = 8

FILE_FIELD_NAMES = frozenset({"files", "files[]"})


class UploadLimitError(ServiceError):
    """Upload melewati batas (413)."""

    status = 413
    code = "payload_terlalu_besar"
    title = "Payload terlalu besar"


class RequestBodyTooLargeError(UploadLimitError):
    code = "body_terlalu_besar"
    title = "Body request terlalu besar"


class TooManyFilesError(UploadLimitError):
    code = "terlalu_banyak_file"
    title = "Terlalu banyak file"


class TotalUploadTooLargeError(UploadLimitError):
    code = "total_upload_terlalu_besar"
    title = "Total upload terlalu besar"


class MultipartError(ServiceError):
    status = 422
    code = "multipart_tidak_valid"
    title = "Multipart tidak valid"


class UnsupportedMediaTypeError(ServiceError):
    status = 415
    code = "media_type_tidak_didukung"
    title = "Media type tidak didukung"


# --------------------------------------------------------------------------------------
# Middleware batas body
# --------------------------------------------------------------------------------------

LimitResolver = Callable[[Scope], int | None]


class BodySizeLimitMiddleware:
    """Middleware ASGI murni: tolak body yang melebihi batas rute dengan 413 problem+json.

    ``limit_for(scope)`` mengembalikan batas byte untuk request itu (``None`` = tanpa batas).
    Jika body melewati batas saat di-stream, ``receive`` melempar
    :class:`RequestBodyTooLargeError`; handler error aplikasi mengubahnya menjadi 413, dan
    middleware ini menjadi cadangan jika exception lolos sebelum respons dimulai.
    """

    def __init__(self, app: ASGIApp, *, limit_for: LimitResolver) -> None:
        self.app = app
        self.limit_for = limit_for

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope)
        if limit is None:
            await self.app(scope, receive, send)
            return

        declared = _content_length(scope)
        if declared is not None and declared > limit:
            await _send_problem(scope, send, RequestBodyTooLargeError(_too_large_detail(limit), extra={"batas_byte": limit}))
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise RequestBodyTooLargeError(_too_large_detail(limit), extra={"batas_byte": limit})
            return message

        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except RequestBodyTooLargeError as exc:
            if started:
                raise
            await _send_problem(scope, send, exc)


def _too_large_detail(limit: int) -> str:
    return f"Ukuran body request melebihi batas {limit} byte."


def _content_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", ()):
        if name.lower() == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


async def _send_problem(scope: Scope, send: Send, exc: ServiceError) -> None:
    trace_id = str(scope.get("state", {}).get("trace_id") or "")
    payload = json.dumps(service_error_body(exc, trace_id)).encode("utf-8")
    headers = [
        (b"content-type", PROBLEM_MEDIA_TYPE.encode("latin-1")),
        (b"content-length", str(len(payload)).encode("latin-1")),
        # Body tidak dibaca habis; minta klien menutup koneksi.
        (b"connection", b"close"),
    ]
    if trace_id:
        headers.append((TRACE_HEADER.lower().encode("latin-1"), trace_id.encode("latin-1")))
    await send({"type": "http.response.start", "status": exc.status, "headers": headers})
    await send({"type": "http.response.body", "body": payload})


# --------------------------------------------------------------------------------------
# Multipart dengan batas
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class UploadLimits:
    max_files: int
    max_file_bytes: int
    max_total_bytes: int
    max_field_bytes: int = MAX_FIELD_BYTES
    max_text_fields: int = MAX_TEXT_FIELDS

    @classmethod
    def from_settings(cls, settings: Any) -> UploadLimits:
        return cls(
            max_files=settings.max_files,
            max_file_bytes=settings.max_file_bytes,
            max_total_bytes=settings.max_total_bytes,
        )

    @property
    def body_limit(self) -> int:
        """Batas total body multipart untuk middleware."""
        return self.max_total_bytes + MULTIPART_OVERHEAD_BYTES + MULTIPART_PER_FILE_OVERHEAD_BYTES * self.max_files


@dataclass
class MultipartUpload:
    """Isi multipart yang sudah dibaca: bytes file (urut upload) dan field teks."""

    files: list[bytes] = field(default_factory=list, repr=False)
    fields: dict[str, str] = field(default_factory=dict, repr=False)


class _LimitedMultiPartParser(MultiPartParser):
    def __init__(self, headers: Headers, stream: Any, *, limits: UploadLimits) -> None:
        super().__init__(
            headers,
            stream,
            max_files=limits.max_files,
            max_fields=limits.max_text_fields,
            max_part_size=limits.max_field_bytes,
        )
        self.limits = limits
        # File tetap di memori: SpooledTemporaryFile baru pindah ke disk di atas ukuran ini,
        # sedangkan batas per file sudah ditegakkan lebih dulu.
        self.spool_max_size = limits.max_file_bytes + 1
        self._current_file_bytes = 0
        self._total_file_bytes = 0

    def on_headers_finished(self) -> None:
        _, options = parse_options_header(self._current_part.content_disposition)
        if b"filename" in options and self._current_files >= self.limits.max_files:
            raise TooManyFilesError(
                f"Jumlah file melebihi batas {self.limits.max_files}.", extra={"batas_file": self.limits.max_files}
            )
        super().on_headers_finished()
        self._current_file_bytes = 0

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._current_part.file is not None:
            size = end - start
            self._current_file_bytes += size
            self._total_file_bytes += size
            if self._current_file_bytes > self.limits.max_file_bytes:
                raise PdfTooLargeError(extra={"indeks_file": self._current_files - 1})
            if self._total_file_bytes > self.limits.max_total_bytes:
                raise TotalUploadTooLargeError(
                    f"Total ukuran file melebihi batas {self.limits.max_total_bytes} byte.",
                    extra={"batas_byte": self.limits.max_total_bytes},
                )
        super().on_part_data(data, start, end)


async def read_multipart_upload(request: Request, limits: UploadLimits) -> MultipartUpload:
    """Baca body multipart dengan batas; bytes file dikembalikan dan objek upload ditutup.

    Field file harus bernama ``files`` (atau ``files[]``) dan setiap field teks hanya boleh
    muncul sekali. Nama field teks divalidasi pemanggil.
    """
    content_type, _ = parse_options_header(request.headers.get("content-type"))
    if content_type != b"multipart/form-data":
        raise UnsupportedMediaTypeError("Request harus berupa multipart/form-data.")
    parser = _LimitedMultiPartParser(request.headers, request.stream(), limits=limits)
    try:
        form = await parser.parse()
    except MultiPartException:
        # Pesan Starlette tidak diteruskan; cukup kode yang jelas.
        raise MultipartError("Body multipart tidak bisa dibaca.") from None
    except ClientDisconnect:
        raise MultipartError("Koneksi terputus saat upload.") from None

    upload = MultipartUpload()
    try:
        for name, value in form.multi_items():
            if isinstance(value, UploadFile):
                if name not in FILE_FIELD_NAMES:
                    raise MultipartError(
                        "Field file harus bernama 'files'.", code="field_tidak_dikenal", title="Field tidak dikenal"
                    )
                upload.files.append(value.file.read())
            else:
                if name in upload.fields:
                    raise MultipartError(
                        "Field teks multipart tidak boleh dikirim lebih dari sekali.",
                        code="field_ganda",
                        title="Field ganda",
                    )
                upload.fields[name] = value
    finally:
        await form.close()
    return upload


async def read_limited_body(request: Request, max_bytes: int) -> bytes:
    """Baca body (non-multipart) dengan batas byte; melebihi batas → 413."""
    chunks: list[bytes] = []
    size = 0
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if size > max_bytes:
                raise RequestBodyTooLargeError(_too_large_detail(max_bytes), extra={"batas_byte": max_bytes})
            chunks.append(chunk)
    except ClientDisconnect:
        raise MultipartError("Koneksi terputus saat mengirim body.", code="koneksi_terputus") from None
    return b"".join(chunks)
