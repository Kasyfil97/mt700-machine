"""App factory FastAPI.

Jalankan lokal: ``uvicorn lc_service.main:create_app --factory``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from starlette.types import Scope

from lc_service import __version__
from lc_service.api import ROUTERS
from lc_service.api.deps import get_classifier, get_kb_registry, get_settings
from lc_service.config import Settings
from lc_service.errors import TraceIdMiddleware, install_error_handlers
from lc_service.kb.registry import KBRegistry
from lc_service.llm import BedrockClassifier, ClauseClassifier
from lc_service.pdf import PdfWorkerPool
from lc_service.security import BodySizeLimitMiddleware, EntraTokenValidator, UploadLimits
from lc_service.security.limits import DEFAULT_BODY_LIMIT_BYTES

__all__ = ["create_app", "get_classifier", "get_kb_registry", "get_settings"]

MULTIPART_PATHS = frozenset({"/v1/tahap1", "/v1/gabungan"})
STAGE2_PATH = "/v1/tahap2"

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    kb_registry: KBRegistry | None = None,
    classifier: ClauseClassifier | None = None,
    pdf_pool: PdfWorkerPool | None = None,
    token_validator: EntraTokenValidator | None = None,
) -> FastAPI:
    """Bangun aplikasi.

    ``settings`` default dibaca dari environment (``ConfigError`` jika tidak valid, termasuk
    autentikasi dimatikan di luar lingkungan lokal). ``kb_registry`` default dimuat dari
    ``settings.kb_dir`` saat startup; KB yang tidak valid membuat startup gagal.
    ``classifier`` default adalah :class:`BedrockClassifier` yang lazy: membuat aplikasi dan
    startup tidak menyentuh Bedrock; federasi baru berjalan saat klausul pertama
    diklasifikasikan.
    ``pdf_pool`` default dibuat saat startup (proses worker baru di-spawn saat PDF pertama
    diproses) dan ditutup saat shutdown; pool yang diinjeksi tidak ditutup aplikasi.
    ``token_validator`` default dibangun dari konfigurasi Entra ID (JWKS diambil saat token
    pertama divalidasi, bukan saat startup).
    """
    settings = settings or Settings.from_env()
    if settings.auth_disabled:
        logger.warning("AUTENTIKASI DIMATIKAN (LC_AUTH_DISABLED) — hanya untuk pengembangan lokal")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.kb_registry = kb_registry or KBRegistry(settings.kb_dir)
        owned_pool = pdf_pool is None
        app.state.pdf_pool = pdf_pool or PdfWorkerPool.from_settings(settings)
        try:
            yield
        finally:
            if owned_pool:
                app.state.pdf_pool.close()

    app = FastAPI(title="LC Requirement Builder", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.classifier = classifier or BedrockClassifier.from_settings(settings)
    app.state.pdf_pool = pdf_pool
    app.state.token_validator = token_validator or EntraTokenValidator.from_settings(settings)
    if not settings.auth_disabled and app.state.token_validator is None:
        logger.error("konfigurasi Entra ID belum lengkap; semua endpoint berautentikasi menolak request (503)")
    install_error_handlers(app)
    upload_body_limit = UploadLimits.from_settings(settings).body_limit

    def body_limit_for(scope: Scope) -> int | None:
        path = str(scope.get("path", "")).rstrip("/")
        if path in MULTIPART_PATHS:
            return upload_body_limit
        if path == STAGE2_PATH:
            return settings.max_stage2_body_bytes
        return DEFAULT_BODY_LIMIT_BYTES

    # Urutan: middleware yang ditambahkan terakhir berada paling luar. Trace ID dipasang lebih
    # dulu supaya respons 413 dari middleware batas body juga membawa trace ID.
    app.add_middleware(BodySizeLimitMiddleware, limit_for=body_limit_for)
    app.add_middleware(TraceIdMiddleware)
    for router in ROUTERS:
        app.include_router(router)

    @app.get("/health", tags=["ops"])
    async def health(request: Request) -> dict[str, Any]:
        snapshot = get_kb_registry(request).current()
        return {
            "status": "ok",
            "version": __version__,
            "kb": {
                "content_sha256": snapshot.content_sha256,
                "extraction_version": snapshot.extraction.version,
                "rule_sets": [{"version": rs.version, "status": rs.status} for rs in snapshot.rule_sets],
            },
        }

    return app

