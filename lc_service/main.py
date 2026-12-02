"""App factory FastAPI.

Jalankan lokal: ``uvicorn lc_service.main:create_app --factory``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request

from lc_service import __version__
from lc_service.config import Settings
from lc_service.errors import TraceIdMiddleware, install_error_handlers
from lc_service.kb.registry import KBRegistry
from lc_service.llm import BedrockClassifier, ClauseClassifier

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    kb_registry: KBRegistry | None = None,
    classifier: ClauseClassifier | None = None,
) -> FastAPI:
    """Bangun aplikasi.

    ``settings`` default dibaca dari environment (``ConfigError`` jika tidak valid, termasuk
    autentikasi dimatikan di luar lingkungan lokal). ``kb_registry`` default dimuat dari
    ``settings.kb_dir`` saat startup; KB yang tidak valid membuat startup gagal.
    ``classifier`` default adalah :class:`BedrockClassifier` yang lazy: membuat aplikasi dan
    startup tidak menyentuh Bedrock; federasi baru berjalan saat klausul pertama
    diklasifikasikan.
    """
    settings = settings or Settings.from_env()
    if settings.auth_disabled:
        logger.warning("AUTENTIKASI DIMATIKAN (LC_AUTH_DISABLED) — hanya untuk pengembangan lokal")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.kb_registry = kb_registry or KBRegistry(settings.kb_dir)
        yield

    app = FastAPI(title="LC Requirement Builder", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.classifier = classifier or BedrockClassifier.from_settings(settings)
    install_error_handlers(app)
    app.add_middleware(TraceIdMiddleware)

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


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_kb_registry(request: Request) -> KBRegistry:
    return request.app.state.kb_registry


def get_classifier(request: Request) -> ClauseClassifier:
    return request.app.state.classifier
