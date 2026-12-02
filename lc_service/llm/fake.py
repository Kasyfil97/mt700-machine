"""Classifier palsu untuk test: jawaban berskrip, simulasi latensi, dan mode gagal.

Jawaban berupa *teks mentah model*, sehingga seluruh pengerasan di
:class:`~lc_service.llm.classifier.ClauseClassifier` (parsing, enum, ambang) ikut teruji.
Tidak ada jaringan.

Contoh::

    fake = FakeClassifier(
        [
            ("COMMERCIAL INVOICE", '{"label": "INVOICE", "keyakinan": 0.95}'),
            ("PACKING LIST", lambda call: '{"label": "TIDAK_DIDUKUNG", "keyakinan": 0.9}'),
            ("RUSAK", RuntimeError("AccessDenied")),
        ],
        latency=0.0,
    )
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from lc_service.llm.classifier import (
    ClassificationRequest,
    ClassifierOptions,
    ClauseClassifier,
    LLMUnavailableError,
)

Reply = str | BaseException | Callable[[ClassificationRequest], str]
"""Teks mentah, exception yang dilempar, atau callable yang menerima request."""

DEFAULT_REPLY = '{"label": "TIDAK_TAHU", "keyakinan": 1.0}'


@dataclass(frozen=True, slots=True)
class FakeCall:
    request: ClassificationRequest
    thread_name: str


class FakeClassifier(ClauseClassifier):
    def __init__(
        self,
        responses: Mapping[str, Reply] | Iterable[tuple[str, Reply]] | None = None,
        *,
        default: Reply = DEFAULT_REPLY,
        latency: float = 0.0,
        fail_with: BaseException | None = None,
        unavailable: bool = False,
        model_id: str | None = "fake-model",
        options: ClassifierOptions | None = None,
    ) -> None:
        super().__init__(options)
        items = responses.items() if isinstance(responses, Mapping) else (responses or ())
        self.responses: list[tuple[str, Reply]] = list(items)
        self.default = default
        self.latency = latency
        self.fail_with = fail_with
        self.unavailable = unavailable
        self._model_id = model_id
        self._lock = threading.Lock()
        self.calls: list[FakeCall] = []

    @property
    def model_id(self) -> str | None:
        return self._model_id

    @property
    def call_count(self) -> int:
        with self._lock:
            return len(self.calls)

    def _pick(self, request: ClassificationRequest) -> Reply:
        """Pola pertama yang menjadi substring teks klausul asli (tidak peka huruf besar)."""
        haystack = request.text.upper()
        for needle, reply in self.responses:
            if needle.upper() in haystack:
                return reply
        return self.default

    def _complete(self, request: ClassificationRequest) -> str:
        with self._lock:
            self.calls.append(FakeCall(request, threading.current_thread().name))
        if self.latency > 0:
            time.sleep(self.latency)
        if self.unavailable:
            raise LLMUnavailableError("fake: LLM tidak tersedia")
        if self.fail_with is not None:
            raise self.fail_with
        reply = self._pick(request)
        if isinstance(reply, BaseException):
            raise reply
        if callable(reply):
            return reply(request)
        return reply
