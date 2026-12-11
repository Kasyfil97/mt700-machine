"""Konfigurasi bersama semua service, dibaca dari environment."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    environment: str = "local"
    log_level: str = "INFO"

    # Penyimpanan
    pg_dsn: str = "postgresql://trade:trade@localhost:5432/trade"
    mongo_url: str = "mongodb://localhost:27017"
    mongo_db: str = "trade_machine"
    redis_url: str = "redis://localhost:6379/0"
    data_dir: Path = Path("data")

    # Engine eksternal
    paddle_ocr_url: str = "http://10.213.128.67:8070/ocr"
    paddle_timeout_seconds: float = 300.0
    ocria_url: str = ""  # kosong = OCRIA-1 tidak dipakai
    ocria_timeout_seconds: float = 900.0
    embed_url: str = ""
    embed_token: str = ""
    embed_model: str = "/data/bge-m3"
    embed_dim: int = 1024

    # LLM
    llm_mode: str = "bedrock"  # bedrock | fake
    llm_max_tokens: int = 2048
    llm_concurrency: int = 4
    llm_call_timeout_seconds: float = 120.0

    # Batas upload
    max_upload_bytes: int = 30 * 1024 * 1024
    max_files_per_job: int = 20

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            environment=_env("TM_ENVIRONMENT", "local"),
            log_level=_env("TM_LOG_LEVEL", "INFO"),
            pg_dsn=_env("TM_PG_DSN", cls.model_fields["pg_dsn"].default),
            mongo_url=_env("TM_MONGO_URL", cls.model_fields["mongo_url"].default),
            mongo_db=_env("TM_MONGO_DB", "trade_machine"),
            redis_url=_env("TM_REDIS_URL", cls.model_fields["redis_url"].default),
            data_dir=Path(_env("TM_DATA_DIR", "data")),
            paddle_ocr_url=_env("PADDLE_OCR_URL", cls.model_fields["paddle_ocr_url"].default),
            paddle_timeout_seconds=float(_env("PADDLE_TIMEOUT_SECONDS", "300")),
            ocria_url=_env("OCRIA_URL", ""),
            ocria_timeout_seconds=float(_env("OCRIA_TIMEOUT_SECONDS", "900")),
            embed_url=_env("EMBED_URL", ""),
            embed_token=_env("EMBED_TOKEN", ""),
            embed_model=_env("EMBED_MODEL", "/data/bge-m3"),
            embed_dim=int(_env("EMBED_DIM", "1024")),
            llm_mode=_env("TM_LLM_MODE", "bedrock"),
            llm_max_tokens=int(_env("TM_LLM_MAX_TOKENS", "2048")),
            llm_concurrency=int(_env("TM_LLM_CONCURRENCY", "4")),
            llm_call_timeout_seconds=float(_env("TM_LLM_CALL_TIMEOUT_SECONDS", "120")),
            max_upload_bytes=int(_env("TM_MAX_UPLOAD_BYTES", str(30 * 1024 * 1024))),
            max_files_per_job=int(_env("TM_MAX_FILES_PER_JOB", "20")),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()
