"""Klien embedding OpenAI-compatible (``EMBED_URL``, mis. bge-m3)."""

from __future__ import annotations

import requests

from tm_common.config import get_settings


class EmbeddingError(RuntimeError):
    pass


def configured() -> bool:
    return bool(get_settings().embed_url)


def embed(texts: list[str], batch_size: int = 16) -> list[list[float]]:
    settings = get_settings()
    if not settings.embed_url:
        raise EmbeddingError("EMBED_URL belum dikonfigurasi")
    headers = {"Content-Type": "application/json"}
    if settings.embed_token:
        headers["Authorization"] = f"Bearer {settings.embed_token}"
    out: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start:start + batch_size]
        try:
            resp = requests.post(settings.embed_url, headers=headers,
                                 json={"model": settings.embed_model, "input": batch}, timeout=120)
        except requests.RequestException as exc:
            raise EmbeddingError(f"endpoint embedding gagal: {type(exc).__name__}") from exc
        if resp.status_code != 200:
            raise EmbeddingError(f"endpoint embedding HTTP {resp.status_code}")
        data = sorted(resp.json()["data"], key=lambda d: d.get("index", 0))
        for item in data:
            vec = item["embedding"]
            if len(vec) != settings.embed_dim:
                raise EmbeddingError(f"dimensi embedding {len(vec)} != EMBED_DIM {settings.embed_dim}")
            out.append(vec)
    return out


def to_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.7f}" for v in vec) + "]"
