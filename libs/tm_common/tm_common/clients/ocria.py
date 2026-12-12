"""Klien OCRIA-1 (VLM document parser, ``ocria-service``). Opsional: kosongkan OCRIA_URL."""

from __future__ import annotations

import logging

import requests

from tm_common.config import get_settings

logger = logging.getLogger(__name__)


def available() -> bool:
    url = get_settings().ocria_url
    if not url:
        return False
    try:
        return requests.get(f"{url.rstrip('/')}/health", timeout=5).status_code == 200
    except requests.RequestException:
        return False


def parse_pdf(data: bytes, filename: str = "document.pdf", pages: str | None = None) -> dict[int, str]:
    """Markdown per halaman (1-based). Kosong jika layanan tidak tersedia/gagal."""
    settings = get_settings()
    if not settings.ocria_url:
        return {}
    params = {"pages": pages} if pages else None
    try:
        resp = requests.post(
            f"{settings.ocria_url.rstrip('/')}/v1/parse",
            params=params,
            files={"file": (filename, data, "application/pdf")},
            timeout=settings.ocria_timeout_seconds,
        )
    except requests.RequestException as exc:
        logger.warning("OCRIA-1 gagal dihubungi: %s", type(exc).__name__)
        return {}
    if resp.status_code != 200:
        logger.warning("OCRIA-1 HTTP %s", resp.status_code)
        return {}
    return {int(p["page"]): p.get("markdown", "") for p in resp.json().get("pages", [])}
