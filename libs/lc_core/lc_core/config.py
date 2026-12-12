"""Konfigurasi service, dibaca dari environment (dan `.env` lewat python-dotenv).

Semua variabel memakai prefiks ``LC_``. Nilai rahasia (kunci HMAC) disimpan sebagai
``SecretStr`` supaya tidak ikut tercetak di repr/log.

Aturan keamanan yang ditegakkan saat konfigurasi dibuat (aplikasi menolak start):

- ``LC_AUTH_DISABLED=true`` hanya boleh jika ``LC_ENVIRONMENT=local``.
- Di luar lingkungan lokal, kunci HMAC dan konfigurasi Entra ID wajib diisi.
"""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator

logger = logging.getLogger(__name__)

ENV_PREFIX = "LC_"
LOCAL_ENVIRONMENT = "local"
EPHEMERAL_HMAC_KEY_ID = "local-ephemeral"
MIN_HMAC_KEY_BYTES = 32

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


class ConfigError(RuntimeError):
    """Konfigurasi tidak valid; aplikasi tidak boleh start."""


class HmacKey(BaseModel):
    """Satu kunci HMAC beserta ID-nya (``kid``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kid: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    secret: SecretStr

    @model_validator(mode="after")
    def _check_length(self) -> Self:
        if len(self.secret.get_secret_value().encode("utf-8")) < MIN_HMAC_KEY_BYTES:
            raise ValueError(f"kunci HMAC '{self.kid}' harus minimal {MIN_HMAC_KEY_BYTES} byte")
        return self


class Settings(BaseModel):
    """Seluruh konfigurasi service. Immutable setelah dibuat."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Lingkungan
    environment: str = Field(default="production", min_length=1)
    log_level: str = "INFO"

    # Knowledge base: folder berisi `rulesets/` dan `extraction/`.
    kb_dir: Path = Path("knowledge_base")

    # Batas upload dan parsing (origin R7, R46)
    max_file_bytes: int = Field(default=5 * 1024 * 1024, gt=0)
    max_files: int = Field(default=20, gt=0)
    max_total_bytes: int = Field(default=25 * 1024 * 1024, gt=0)
    max_pages_per_file: int = Field(default=50, gt=0)
    max_stage2_body_bytes: int = Field(default=2 * 1024 * 1024, gt=0)
    max_pending_amendments: int = Field(default=5, ge=0)
    parse_timeout_seconds: float = Field(default=30.0, gt=0)
    worker_memory_limit_mb: int = Field(default=512, gt=0)

    # Anggaran LLM (U9)
    llm_call_timeout_seconds: float = Field(default=10.0, gt=0)
    llm_total_budget_seconds: float = Field(default=60.0, gt=0)
    llm_max_tokens: int = Field(default=1024, gt=0)
    llm_confidence_threshold: float = Field(default=0.7, ge=0, le=1)
    llm_retry_after_seconds: float = Field(default=60.0, ge=0)

    # Penandatanganan kontrak LC efektif (U8)
    hmac_current_key: HmacKey | None = None
    hmac_previous_key: HmacKey | None = None

    # Autentikasi Entra ID (U12)
    auth_disabled: bool = False
    entra_tenant_id: str | None = None
    entra_audience: str | None = None
    entra_allowed_azp: tuple[str, ...] = ()

    @property
    def is_local(self) -> bool:
        return self.environment == LOCAL_ENVIRONMENT

    @property
    def hmac_keys(self) -> tuple[HmacKey, ...]:
        """Kunci untuk verifikasi: kunci saat ini lalu kunci sebelumnya (masa rotasi)."""
        return tuple(k for k in (self.hmac_current_key, self.hmac_previous_key) if k is not None)

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.auth_disabled and not self.is_local:
            raise ValueError(
                f"LC_AUTH_DISABLED hanya diizinkan jika LC_ENVIRONMENT={LOCAL_ENVIRONMENT}"
            )
        if self.max_file_bytes > self.max_total_bytes:
            raise ValueError("LC_MAX_FILE_BYTES tidak boleh melebihi LC_MAX_TOTAL_BYTES")
        if self.llm_call_timeout_seconds > self.llm_total_budget_seconds:
            raise ValueError("LC_LLM_CALL_TIMEOUT_SECONDS tidak boleh melebihi LC_LLM_TOTAL_BUDGET_SECONDS")
        if self.hmac_current_key is None and self.hmac_previous_key is not None:
            raise ValueError("LC_HMAC_PREVIOUS_KEY butuh LC_HMAC_KEY")
        if (
            self.hmac_current_key is not None
            and self.hmac_previous_key is not None
            and self.hmac_current_key.kid == self.hmac_previous_key.kid
        ):
            raise ValueError("kid kunci HMAC saat ini dan sebelumnya harus berbeda")
        if not self.is_local:
            if self.hmac_current_key is None:
                raise ValueError("LC_HMAC_KEY dan LC_HMAC_KEY_ID wajib diisi di luar lingkungan lokal")
            if not self.auth_disabled:
                missing = [
                    name
                    for name, value in (
                        ("LC_ENTRA_TENANT_ID", self.entra_tenant_id),
                        ("LC_ENTRA_AUDIENCE", self.entra_audience),
                        ("LC_ENTRA_ALLOWED_AZP", self.entra_allowed_azp),
                    )
                    if not value
                ]
                if missing:
                    raise ValueError(f"konfigurasi Entra ID wajib diisi: {', '.join(missing)}")
        return self

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Bangun ``Settings`` dari environment.

        Jika ``environ`` tidak diberikan, ``.env`` dimuat (tanpa menimpa variabel yang
        sudah ada) lalu ``os.environ`` dibaca. Melempar ``ConfigError`` jika tidak valid.
        """
        if environ is None:
            from dotenv import load_dotenv

            load_dotenv()
            environ = os.environ
        try:
            return cls.model_validate(_values_from_env(environ))
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'settings'}: {err['msg']}"
                for err in exc.errors(include_input=False, include_url=False)
            )
            raise ConfigError(f"konfigurasi tidak valid: {problems}") from None
        except ValueError as exc:
            raise ConfigError(f"konfigurasi tidak valid: {exc}") from None


_SIMPLE_FIELDS: dict[str, str] = {
    "environment": "ENVIRONMENT",
    "log_level": "LOG_LEVEL",
    "kb_dir": "KB_DIR",
    "max_file_bytes": "MAX_FILE_BYTES",
    "max_files": "MAX_FILES",
    "max_total_bytes": "MAX_TOTAL_BYTES",
    "max_pages_per_file": "MAX_PAGES_PER_FILE",
    "max_stage2_body_bytes": "MAX_STAGE2_BODY_BYTES",
    "max_pending_amendments": "MAX_PENDING_AMENDMENTS",
    "parse_timeout_seconds": "PARSE_TIMEOUT_SECONDS",
    "worker_memory_limit_mb": "WORKER_MEMORY_LIMIT_MB",
    "llm_call_timeout_seconds": "LLM_CALL_TIMEOUT_SECONDS",
    "llm_total_budget_seconds": "LLM_TOTAL_BUDGET_SECONDS",
    "llm_max_tokens": "LLM_MAX_TOKENS",
    "llm_confidence_threshold": "LLM_CONFIDENCE_THRESHOLD",
    "llm_retry_after_seconds": "LLM_RETRY_AFTER_SECONDS",
    "entra_tenant_id": "ENTRA_TENANT_ID",
    "entra_audience": "ENTRA_AUDIENCE",
}


def _get(environ: Mapping[str, str], name: str) -> str | None:
    value = environ.get(ENV_PREFIX + name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _parse_bool(name: str, raw: str | None) -> bool:
    if raw is None:
        return False
    lowered = raw.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ValueError(f"{ENV_PREFIX}{name} harus bernilai boolean (true/false)")


def _hmac_key(environ: Mapping[str, str], kid_var: str, key_var: str) -> dict[str, str] | None:
    kid, secret = _get(environ, kid_var), _get(environ, key_var)
    if kid is None and secret is None:
        return None
    if kid is None or secret is None:
        raise ValueError(f"{ENV_PREFIX}{kid_var} dan {ENV_PREFIX}{key_var} harus diisi bersama")
    return {"kid": kid, "secret": secret}


def _values_from_env(environ: Mapping[str, str]) -> dict[str, object]:
    values: dict[str, object] = {}
    for field, var in _SIMPLE_FIELDS.items():
        raw = _get(environ, var)
        if raw is not None:
            values[field] = raw
    if "environment" in values:
        values["environment"] = str(values["environment"]).lower()
    values["auth_disabled"] = _parse_bool("AUTH_DISABLED", _get(environ, "AUTH_DISABLED"))
    azp = _get(environ, "ENTRA_ALLOWED_AZP")
    if azp:
        values["entra_allowed_azp"] = tuple(p.strip() for p in azp.split(",") if p.strip())

    current = _hmac_key(environ, "HMAC_KEY_ID", "HMAC_KEY")
    previous = _hmac_key(environ, "HMAC_PREVIOUS_KEY_ID", "HMAC_PREVIOUS_KEY")
    environment = str(values.get("environment", "production"))
    if current is None and environment == LOCAL_ENVIRONMENT and previous is None:
        # Pengembangan lokal tanpa kunci: pakai kunci acak per proses. Kontrak yang
        # ditandatangani tidak bisa diverifikasi setelah restart, dan itu disengaja.
        logger.warning("LC_HMAC_KEY tidak diisi; memakai kunci HMAC sementara (hanya lokal)")
        current = {"kid": EPHEMERAL_HMAC_KEY_ID, "secret": secrets.token_urlsafe(48)}
    if current is not None:
        values["hmac_current_key"] = current
    if previous is not None:
        values["hmac_previous_key"] = previous
    return values
