"""Classifier Bedrock (gpt-oss-120b) di atas :class:`BedrockSession`.

Session dibuat secara lazy saat classifier pertama kali dipakai, di balik lock; membuat
classifier atau aplikasi tidak menyentuh jaringan. Jika setup gagal, LLM dianggap tidak
tersedia dan setup baru dicoba lagi setelah ``LC_LLM_RETRY_AFTER_SECONDS``. Selama jeda itu
setiap klasifikasi langsung menjadi ``TIDAK_TAHU`` dengan status ``tidak_tersedia``.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from lc_service.llm.bedrock_session import BedrockEnv, BedrockSession, BedrockSetupError, error_code
from lc_service.llm.classifier import (
    ClassificationRequest,
    ClassificationStatus,
    ClassifierOptions,
    ClauseClassifier,
    LLMTimeoutError,
    LLMUnavailableError,
)

if TYPE_CHECKING:
    from lc_service.config import Settings

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], BedrockSession]


class BedrockClassifier(ClauseClassifier):
    def __init__(
        self,
        *,
        options: ClassifierOptions | None = None,
        call_timeout: float = 10.0,
        retry_after: float = 60.0,
        env: BedrockEnv | None = None,
        session_factory: SessionFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(options)
        self._env = env or BedrockEnv.from_environ()
        self._call_timeout = call_timeout
        self._retry_after = retry_after
        self._session_factory = session_factory or self._default_session_factory
        self._clock = clock
        self._lock = threading.Lock()
        self._session: BedrockSession | None = None
        self._unavailable_until: float | None = None
        self.setup_attempts = 0

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs: Any) -> BedrockClassifier:
        return cls(
            options=ClassifierOptions.from_settings(settings),
            call_timeout=settings.llm_call_timeout_seconds,
            retry_after=settings.llm_retry_after_seconds,
            **kwargs,
        )

    @property
    def model_id(self) -> str | None:
        return self._env.model_id

    @property
    def available(self) -> bool:
        """False selama jeda setelah setup gagal (tanpa memicu setup)."""
        with self._lock:
            return self._unavailable_until is None or self._clock() >= self._unavailable_until

    def _default_session_factory(self) -> BedrockSession:
        session = BedrockSession(self._env, call_timeout=self._call_timeout)
        session.setup()
        return session

    def _mark_unavailable(self, exc: BaseException) -> None:
        self._unavailable_until = self._clock() + self._retry_after
        logger.warning(
            "LLM Bedrock tidak tersedia (%s: %s); dicoba lagi setelah %.0fs",
            type(exc).__name__,
            error_code(exc),
            self._retry_after,
        )

    def _get_session(self) -> BedrockSession:
        with self._lock:
            if self._session is not None:
                if self._unavailable_until is not None and self._clock() < self._unavailable_until:
                    raise LLMUnavailableError("refresh kredensial Bedrock gagal; menunggu jeda")
                return self._session
            if self._unavailable_until is not None and self._clock() < self._unavailable_until:
                raise LLMUnavailableError("setup Bedrock gagal; menunggu jeda percobaan ulang")
            self.setup_attempts += 1
            try:
                session = self._session_factory()
            except Exception as exc:
                self._mark_unavailable(exc)
                raise LLMUnavailableError("setup Bedrock gagal") from exc
            self._session = session
            self._unavailable_until = None
            return session

    def _complete(self, request: ClassificationRequest) -> str:
        session = self._get_session()
        messages = [
            {"role": "system", "content": request.prompt.system},
            {"role": "user", "content": request.prompt.user},
        ]
        try:
            message = session.invoke(messages, max_tokens=request.max_tokens, temperature=request.temperature)
        except Exception as exc:
            if _is_timeout(exc):
                raise LLMTimeoutError("panggilan Bedrock melewati batas waktu") from exc
            if isinstance(exc, BedrockSetupError):
                # Refresh kredensial gagal: perlakukan sebagai tidak tersedia dengan jeda.
                with self._lock:
                    self._mark_unavailable(exc)
                raise LLMUnavailableError("refresh kredensial Bedrock gagal") from exc
            raise
        with self._lock:
            self._unavailable_until = None
        return message_text(message)

    def _exception_status(self, exc: BaseException) -> tuple[ClassificationStatus, str]:
        status, alasan = super()._exception_status(exc)
        if alasan == "galat_backend":
            # Kode error AWS (misalnya AccessDeniedException) aman dicatat; pesannya tidak.
            logger.warning("Bedrock menolak panggilan: %s", error_code(exc))
        return status, alasan


def message_text(message: Any) -> str:
    """Teks dari ``choices[0].message`` gaya OpenAI (string atau daftar bagian ``text``)."""
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text"), str)]
        return "".join(parts)
    return ""


def _is_timeout(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    try:
        from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError
    except ImportError:  # pragma: no cover
        return False
    return isinstance(exc, ReadTimeoutError | ConnectTimeoutError)
