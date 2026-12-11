"""Adapter tipis di atas ``bedrock_session.py`` milik tim (di root repo, gitignored).

Modul vendor dimuat dari ``BEDROCK_SESSION_PATH`` (default: ``bedrock_session.py`` yang
ditemukan di ``sys.path`` atau di folder induk working directory). Adapter ini hanya
menambahkan: setup lazy dengan error bertipe, refresh kredensial sebelum tiap panggilan,
dan helper kecil (``error_code``, ``strip_reasoning``).
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

DEFAULT_REGION = "ap-southeast-3"
DEFAULT_MODEL_ID = "openai.gpt-oss-120b-1:0"

_vendor_lock = threading.Lock()
_vendor: ModuleType | None = None


class BedrockSetupError(RuntimeError):
    """Setup sesi Bedrock (Entra → STS → Bedrock) gagal."""


def _find_vendor_path() -> Path | None:
    explicit = os.environ.get("BEDROCK_SESSION_PATH")
    if explicit:
        return Path(explicit)
    for base in [Path.cwd(), *Path.cwd().parents]:
        candidate = base / "bedrock_session.py"
        if candidate.is_file():
            return candidate
    return None


def load_vendor_module() -> ModuleType:
    """Muat ``bedrock_session`` (sekali per proses)."""
    global _vendor
    with _vendor_lock:
        if _vendor is not None:
            return _vendor
        path = _find_vendor_path()
        if path is not None and path.is_file():
            spec = importlib.util.spec_from_file_location("bedrock_session", path)
            if spec is None or spec.loader is None:
                raise BedrockSetupError(f"tidak bisa memuat {path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules["bedrock_session"] = module
            spec.loader.exec_module(module)
        else:
            try:
                module = importlib.import_module("bedrock_session")
            except ImportError as exc:
                raise BedrockSetupError(
                    "bedrock_session.py tidak ditemukan; set BEDROCK_SESSION_PATH"
                ) from exc
        _vendor = module
        return module


@dataclass(frozen=True)
class BedrockEnv:
    region: str = DEFAULT_REGION
    model_id: str = DEFAULT_MODEL_ID

    @classmethod
    def from_environ(cls, environ: dict[str, str] | None = None) -> BedrockEnv:
        env = os.environ if environ is None else environ
        return cls(
            region=env.get("AWS_REGION") or DEFAULT_REGION,
            model_id=env.get("BEDROCK_MODEL_ID") or DEFAULT_MODEL_ID,
        )


class BedrockSession:
    """Membungkus ``bedrock_session.BedrockSession`` dengan setup lazy yang bertipe."""

    def __init__(self, env: BedrockEnv | None = None, *, call_timeout: float | None = None) -> None:
        self.env = env or BedrockEnv.from_environ()
        self.call_timeout = call_timeout
        self._inner: Any = None
        self._lock = threading.Lock()

    def setup(self) -> None:
        with self._lock:
            if self._inner is not None:
                return
            vendor = load_vendor_module()
            try:
                self._inner = vendor.BedrockSession(region=self.env.region, model_id=self.env.model_id)
            except Exception as exc:  # noqa: BLE001 - semua kegagalan setup jadi satu tipe
                raise BedrockSetupError(f"setup Bedrock gagal: {error_code(exc)}") from exc

    def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.0,
        *,
        tool_choice: Any = None,
    ) -> dict[str, Any]:
        if self._inner is None:
            self.setup()
        try:
            self._inner.refresh_if_needed()
        except Exception as exc:  # noqa: BLE001
            raise BedrockSetupError(f"refresh kredensial gagal: {error_code(exc)}") from exc
        return self._inner.invoke(
            messages, tools=tools, max_tokens=max_tokens, temperature=temperature, tool_choice=tool_choice
        )


def error_code(exc: BaseException) -> str:
    """Kode error AWS jika ada (aman dicatat), selain itu nama tipe exception."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code")
        if code:
            return str(code)
    return type(exc).__name__


_REASONING = re.compile(r"<reasoning>.*?(</reasoning>|$)", re.IGNORECASE | re.DOTALL)


def strip_reasoning(text: str) -> str:
    """Buang blok ``<reasoning>...</reasoning>`` (juga yang terpotong tanpa penutup)."""
    return _REASONING.sub("", text or "").strip()
