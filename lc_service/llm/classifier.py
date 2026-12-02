"""Classifier klausul berbasis LLM (origin R20, R22, R23, R40, R41).

Lapisan
-------

- :class:`ClauseClassifier` adalah antarmuka yang bisa diganti (Bedrock untuk produksi,
  :class:`~lc_service.llm.fake.FakeClassifier` untuk test). Seluruh pengerasan ada di sini
  (template method): render prompt dari knowledge ekstraksi, netralisasi delimiter, batas
  panjang klausul, pembersihan ``<reasoning>``, parsing JSON, validasi enum dengan model
  pydantic berbasis ``Literal``, dan ambang keyakinan. Subkelas hanya mengimplementasikan
  :meth:`ClauseClassifier._complete` (satu panggilan model → teks mentah).
- :class:`ClassificationSession` dibuat per request: cache per hash teks klausul + prompt +
  himpunan label (satu panggilan dipakai bersama oleh semua kandidat), anggaran waktu total,
  dan timeout per panggilan yang menyesuaikan sisa anggaran.

Kontrak
-------

- ``classify`` tidak pernah melempar exception karena kegagalan LLM (setup, AccessDenied,
  timeout, jawaban rusak). Hasilnya selalu :class:`Classification`; kegagalan menjadi label
  ``TIDAK_TAHU`` dengan ``status`` yang menjelaskan sebabnya dan ``perlu_review`` bernilai
  benar. Exception hanya dilempar untuk pelanggaran kontrak pemanggil (label tidak valid).
- Teks klausul dan prompt tidak pernah ditulis ke log.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import enum
import functools
import hashlib
import json
import logging
import re
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from lc_service.llm.bedrock_session import strip_reasoning

if TYPE_CHECKING:
    from lc_service.config import Settings
    from lc_service.kb.models import PromptCatalog, PromptTemplate

logger = logging.getLogger(__name__)

TIDAK_TAHU = "TIDAK_TAHU"
"""Label wajib: selalu ditambahkan ke himpunan label yang diizinkan."""

DEFAULT_MAX_CLAUSE_CHARS = 4000
"""Batas panjang klausul yang dikirim ke model (setelah netralisasi delimiter)."""

TRUNCATION_MARKER = "[... teks klausul dipotong ...]"

_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_MAX_LABEL_LEN = 64

# Tag pembatas di dalam teks klausul: "<klausul>", "</klausul>", "< /KLAUSUL >", "</klausul"
# (tanpa ">"), termasuk kurung sudut fullwidth/small. Diganti menjadi "[klausul]" /
# "[/klausul]" sehingga model tidak bisa melihat blok data ditutup lebih awal.
_DELIMITER_RE = re.compile(r"[<＜﹤](\s*/?\s*)(klausul)\s*[>＞﹥]?", re.IGNORECASE)
# Karakter kontrol selain tab dan newline.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ClassificationStatus(enum.StrEnum):
    OK = "ok"
    """Model menjawab dengan JSON valid dan label di dalam enum (label bisa tetap
    ``TIDAK_TAHU`` jika model ragu atau keyakinan di bawah ambang)."""
    TIDAK_TERSEDIA = "tidak_tersedia"
    """LLM tidak bisa dipakai: setup/federasi gagal, AccessDenied, error lain dari backend."""
    TIDAK_VALID = "tidak_valid"
    """Jawaban bukan JSON yang valid, atau label di luar enum (AE14)."""
    TIMEOUT = "timeout"
    """Panggilan melewati timeout per panggilan."""
    ANGGARAN_HABIS = "anggaran_habis"
    """Anggaran waktu total request habis sebelum klausul sempat diproses."""


class LLMUnavailableError(RuntimeError):
    """LLM tidak tersedia (setup gagal atau masih dalam jeda percobaan ulang)."""


class LLMTimeoutError(TimeoutError):
    """Panggilan ke model melewati batas waktu."""


@dataclass(frozen=True, slots=True)
class Classification:
    """Hasil klasifikasi satu klausul. Selalu dicatat apa adanya di output (R41)."""

    label: str
    keyakinan: float | None
    status: ClassificationStatus
    model_id: str | None
    prompt_id: str
    prompt_version: str | None
    prompt_sha256: str | None
    alasan: str | None = None
    """Kode mesin penjelas (misalnya ``label_di_luar_enum``, ``keyakinan_rendah``)."""
    label_model: str | None = None
    """Label dari model jika lolos validasi enum (dicatat walau diturunkan ke TIDAK_TAHU
    karena keyakinan rendah). Jawaban di luar enum tidak pernah disalin ke sini."""
    teks_dipotong: bool = False
    source: Literal["llm"] = "llm"

    @property
    def perlu_review(self) -> bool:
        return self.label == TIDAK_TAHU or self.status is not ClassificationStatus.OK

    def as_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "keyakinan": self.keyakinan,
            "status": self.status.value,
            "source": self.source,
            "model_id": self.model_id,
            "prompt_id": self.prompt_id,
            "prompt_version": self.prompt_version,
            "prompt_sha256": self.prompt_sha256,
            "alasan": self.alasan,
            "label_model": self.label_model,
            "teks_dipotong": self.teks_dipotong,
            "perlu_review": self.perlu_review,
        }


@dataclass(frozen=True, slots=True)
class ClassifierOptions:
    confidence_threshold: float = 0.7
    max_tokens: int = 1024
    max_clause_chars: int = DEFAULT_MAX_CLAUSE_CHARS

    @classmethod
    def from_settings(cls, settings: Settings, **overrides: Any) -> ClassifierOptions:
        values: dict[str, Any] = {
            "confidence_threshold": settings.llm_confidence_threshold,
            "max_tokens": settings.llm_max_tokens,
        }
        values.update(overrides)
        return cls(**values)


# --------------------------------------------------------------------------- prompt


@dataclass(frozen=True, slots=True)
class RenderedPrompt:
    prompt_id: str
    prompt_version: str
    prompt_sha256: str
    system: str
    user: str
    teks_dipotong: bool


def prompt_sha256(template: PromptTemplate) -> str:
    """Hash template (bukan hasil render) supaya perubahan teks prompt terlihat di output."""
    canonical = json.dumps(
        {"id": template.id, "version": template.version, "system": template.system, "user": template.user},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def neutralize_clause(text: str, *, max_chars: int = DEFAULT_MAX_CLAUSE_CHARS) -> tuple[str, bool]:
    """Siapkan teks klausul sebagai data di antara ``<klausul>``/``</klausul>``.

    Newline dinormalisasi, karakter kontrol dibuang, tag pembatas di dalam teks diganti
    ``[klausul]``/``[/klausul]``, lalu panjangnya dibatasi. Mengembalikan (teks, dipotong).
    """
    out = text.replace("\r\n", "\n").replace("\r", "\n")
    out = _CONTROL_RE.sub("", out)
    out = _DELIMITER_RE.sub(lambda m: f"[{'/' if '/' in m.group(1) else ''}{m.group(2)}]", out)
    out = out.strip()
    truncated = len(out) > max_chars
    if truncated:
        out = out[:max_chars].rstrip() + "\n" + TRUNCATION_MARKER
    return out, truncated


def render_prompt(
    template: PromptTemplate,
    clause_text: str,
    labels: Sequence[str],
    *,
    max_clause_chars: int = DEFAULT_MAX_CLAUSE_CHARS,
) -> RenderedPrompt:
    """Isi template KB: ``{labels}`` = label dipisah koma, ``{clause}`` = klausul ternetralisasi.

    ``str.format`` tidak menafsirkan ulang nilai argumen, jadi kurung kurawal di dalam
    klausul aman.
    """
    clause, truncated = neutralize_clause(clause_text, max_chars=max_clause_chars)
    values = {"labels": ", ".join(labels), "clause": clause}
    return RenderedPrompt(
        prompt_id=template.id,
        prompt_version=template.version,
        prompt_sha256=prompt_sha256(template),
        system=template.system.format(**values).strip(),
        user=template.user.format(**values).strip(),
        teks_dipotong=truncated,
    )


def normalize_labels(allowed_labels: Iterable[str]) -> tuple[str, ...]:
    """Urutan pemanggil dipertahankan, duplikat dibuang, ``TIDAK_TAHU`` dijamin ada.

    Melempar ``ValueError`` untuk label yang bukan kode huruf besar (kontrak pemanggil).
    """
    labels: list[str] = []
    for label in allowed_labels:
        if not isinstance(label, str) or len(label) > _MAX_LABEL_LEN or not _LABEL_RE.match(label):
            raise ValueError(f"label tidak valid: {label!r}")
        if label not in labels:
            labels.append(label)
    if TIDAK_TAHU not in labels:
        labels.append(TIDAK_TAHU)
    return tuple(labels)


# --------------------------------------------------------------------------- parsing jawaban


@functools.lru_cache(maxsize=64)
def _answer_model(labels: tuple[str, ...]) -> type[BaseModel]:
    label_type = Literal.__getitem__(labels)  # type: ignore[attr-defined]
    return create_model(
        "JawabanKlasifikasi",
        __config__=ConfigDict(strict=True, extra="ignore", frozen=True),
        label=(label_type, ...),
        keyakinan=(Annotated[float, Field(ge=0, le=1)], ...),
    )


def extract_first_json_object(text: str) -> dict[str, Any] | None:
    """Objek JSON pertama di dalam teks (teks pembuka/penutup dan pagar kode diabaikan)."""
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            value, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            pass
        else:
            if isinstance(value, dict):
                return value
        start = text.find("{", start + 1)
    return None


@dataclass(frozen=True, slots=True)
class ParsedAnswer:
    label: str | None
    keyakinan: float | None
    alasan: str | None


def parse_answer(raw: str, labels: tuple[str, ...]) -> ParsedAnswer:
    """Bersihkan ``<reasoning>``, ambil objek JSON pertama, lalu validasi terhadap enum."""
    data = extract_first_json_object(strip_reasoning(raw or ""))
    if data is None:
        return ParsedAnswer(None, None, "json_tidak_valid")
    try:
        answer = _answer_model(labels).model_validate(data)
    except ValidationError as exc:
        locs = {err["loc"][0] for err in exc.errors() if err["loc"]}
        if "label" in locs and any(e["type"] == "literal_error" for e in exc.errors()):
            return ParsedAnswer(None, None, "label_di_luar_enum")
        return ParsedAnswer(None, None, "jawaban_tidak_valid")
    return ParsedAnswer(answer.label, float(answer.keyakinan), None)  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- classifier


@dataclass(frozen=True, slots=True)
class ClassificationRequest:
    """Satu panggilan model: teks asli (untuk fake/test), label, dan prompt hasil render."""

    text: str
    labels: tuple[str, ...]
    prompt: RenderedPrompt
    max_tokens: int
    temperature: float = 0.0


class ClauseClassifier(ABC):
    """Antarmuka classifier klausul. Subkelas cukup mengimplementasikan :meth:`_complete`."""

    def __init__(self, options: ClassifierOptions | None = None) -> None:
        self.options = options or ClassifierOptions()

    @property
    @abstractmethod
    def model_id(self) -> str | None:
        """ID model yang dicatat per klasifikasi (R41)."""

    @abstractmethod
    def _complete(self, request: ClassificationRequest) -> str:
        """Satu panggilan model; kembalikan teks jawaban mentah atau lempar exception."""

    def _exception_status(self, exc: BaseException) -> tuple[ClassificationStatus, str]:
        """Petakan exception backend ke status. Subkelas boleh memperluas."""
        if isinstance(exc, TimeoutError):
            return ClassificationStatus.TIMEOUT, "timeout_panggilan"
        if isinstance(exc, LLMUnavailableError):
            return ClassificationStatus.TIDAK_TERSEDIA, "llm_tidak_tersedia"
        return ClassificationStatus.TIDAK_TERSEDIA, "galat_backend"

    def fallback(
        self,
        template: PromptTemplate | None,
        status: ClassificationStatus,
        alasan: str,
        *,
        prompt_id: str | None = None,
        teks_dipotong: bool = False,
    ) -> Classification:
        """``TIDAK_TAHU`` dengan status dan alasan, tanpa memanggil model."""
        return Classification(
            label=TIDAK_TAHU,
            keyakinan=None,
            status=status,
            model_id=self.model_id,
            prompt_id=template.id if template is not None else (prompt_id or ""),
            prompt_version=template.version if template is not None else None,
            prompt_sha256=prompt_sha256(template) if template is not None else None,
            alasan=alasan,
            teks_dipotong=teks_dipotong,
        )

    def classify(self, text: str, allowed_labels: Iterable[str], *, prompt: PromptTemplate) -> Classification:
        """Klasifikasikan satu klausul. Tidak melempar exception untuk kegagalan LLM."""
        labels = normalize_labels(allowed_labels)
        if not text or not text.strip():
            return self.fallback(prompt, ClassificationStatus.TIDAK_VALID, "teks_kosong")
        try:
            rendered = render_prompt(prompt, text, labels, max_clause_chars=self.options.max_clause_chars)
        except Exception as exc:  # noqa: BLE001 - template KB rusak tidak boleh menggagalkan request
            logger.error("prompt '%s' gagal dirender (%s)", prompt.id, type(exc).__name__)
            return self.fallback(prompt, ClassificationStatus.TIDAK_TERSEDIA, "prompt_tidak_valid")
        request = ClassificationRequest(
            text=text, labels=labels, prompt=rendered, max_tokens=self.options.max_tokens
        )
        started = time.monotonic()
        try:
            raw = self._complete(request)
        except Exception as exc:  # noqa: BLE001 - kontrak: tidak pernah melempar ke pemanggil
            status, alasan = self._exception_status(exc)
            logger.warning(
                "klasifikasi LLM gagal: prompt=%s status=%s sebab=%s",
                prompt.id,
                status.value,
                type(exc).__name__,
            )
            return self.fallback(prompt, status, alasan, teks_dipotong=rendered.teks_dipotong)
        result = self._interpret(raw, rendered, labels)
        logger.info(
            "klasifikasi LLM: prompt=%s v%s status=%s label=%s keyakinan=%s durasi_ms=%d",
            rendered.prompt_id,
            rendered.prompt_version,
            result.status.value,
            result.label,
            result.keyakinan,
            int((time.monotonic() - started) * 1000),
        )
        return result

    def _interpret(self, raw: str, rendered: RenderedPrompt, labels: tuple[str, ...]) -> Classification:
        parsed = parse_answer(raw, labels)
        common: dict[str, Any] = {
            "model_id": self.model_id,
            "prompt_id": rendered.prompt_id,
            "prompt_version": rendered.prompt_version,
            "prompt_sha256": rendered.prompt_sha256,
            "teks_dipotong": rendered.teks_dipotong,
        }
        if parsed.label is None:
            return Classification(
                label=TIDAK_TAHU, keyakinan=None, status=ClassificationStatus.TIDAK_VALID, alasan=parsed.alasan, **common
            )
        assert parsed.keyakinan is not None
        if parsed.label != TIDAK_TAHU and parsed.keyakinan < self.options.confidence_threshold:
            return Classification(
                label=TIDAK_TAHU,
                keyakinan=parsed.keyakinan,
                status=ClassificationStatus.OK,
                alasan="keyakinan_rendah",
                label_model=parsed.label,
                **common,
            )
        return Classification(
            label=parsed.label,
            keyakinan=parsed.keyakinan,
            status=ClassificationStatus.OK,
            alasan="model_ragu" if parsed.label == TIDAK_TAHU else None,
            label_model=parsed.label,
            **common,
        )


# --------------------------------------------------------------------------- sesi per request

_shared_executor: concurrent.futures.ThreadPoolExecutor | None = None
_shared_executor_lock = threading.Lock()


def shared_executor() -> concurrent.futures.ThreadPoolExecutor:
    """Executor thread bersama untuk panggilan LLM yang blocking (dibuat saat pertama dipakai)."""
    global _shared_executor
    with _shared_executor_lock:
        if _shared_executor is None:
            _shared_executor = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="llm")
        return _shared_executor


def cache_key(text: str, prompt: PromptTemplate, labels: Iterable[str]) -> str:
    canonical = json.dumps(
        [prompt.id, prompt.version, sorted(set(labels)), text], ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class ClassificationSession:
    """Pembungkus per request: cache, anggaran waktu total, dan timeout per panggilan.

    Jam anggaran mulai berjalan saat klasifikasi pertama. Sisa anggaran membatasi timeout
    per panggilan (``min(call_timeout, sisa)``); setelah habis, klausul berikutnya langsung
    menjadi ``TIDAK_TAHU`` dengan status ``anggaran_habis``. Panggilan blocking berjalan di
    thread executor, baik di jalur sync (:meth:`classify`) maupun async (:meth:`aclassify`,
    memakai ``asyncio.wait_for``). Klausul yang sama (teks + prompt + himpunan label) hanya
    dikirim sekali, termasuk jika diminta bersamaan.
    """

    classifier: ClauseClassifier
    prompts: PromptCatalog
    call_timeout: float = 10.0
    total_budget: float = 60.0
    executor: concurrent.futures.Executor | None = None
    clock: Callable[[], float] = time.monotonic
    calls: int = field(default=0, init=False)
    """Jumlah panggilan ke classifier (bukan cache hit)."""
    _deadline: float | None = field(default=None, init=False, repr=False)
    _results: dict[str, Classification] = field(default_factory=dict, init=False, repr=False)
    _pending: dict[str, concurrent.futures.Future[Classification]] = field(
        default_factory=dict, init=False, repr=False
    )
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    @classmethod
    def from_settings(
        cls, classifier: ClauseClassifier, prompts: PromptCatalog, settings: Settings, **kwargs: Any
    ) -> ClassificationSession:
        return cls(
            classifier,
            prompts,
            call_timeout=settings.llm_call_timeout_seconds,
            total_budget=settings.llm_total_budget_seconds,
            **kwargs,
        )

    # ------------------------------------------------------------------ status anggaran

    def remaining_budget(self) -> float:
        with self._lock:
            if self._deadline is None:
                return self.total_budget
            return max(0.0, self._deadline - self.clock())

    def _start_and_remaining(self) -> float:
        with self._lock:
            now = self.clock()
            if self._deadline is None:
                self._deadline = now + self.total_budget
            return max(0.0, self._deadline - now)

    # ------------------------------------------------------------------ API

    def classify(self, text: str, allowed_labels: Iterable[str], *, prompt_id: str) -> Classification:
        """Jalur sync (test, atau pemanggil yang sudah di thread)."""
        prepared = self._prepare(text, allowed_labels, prompt_id)
        if isinstance(prepared, Classification):
            return prepared
        key, labels, template = prepared
        owner, pending = self._claim(key)
        if not owner:
            return pending.result()
        result: Classification | None = None
        try:
            result = self._run_sync(text, labels, template)
        finally:
            self._finish(key, pending, result, template)
        return result

    async def aclassify(self, text: str, allowed_labels: Iterable[str], *, prompt_id: str) -> Classification:
        """Jalur async: panggilan blocking di executor, dibatasi ``asyncio.wait_for``."""
        prepared = self._prepare(text, allowed_labels, prompt_id)
        if isinstance(prepared, Classification):
            return prepared
        key, labels, template = prepared
        owner, pending = self._claim(key)
        if not owner:
            return await asyncio.wrap_future(pending)
        result: Classification | None = None
        try:
            result = await self._run_async(text, labels, template)
        finally:
            self._finish(key, pending, result, template)
        return result

    # ------------------------------------------------------------------ internal

    def _prepare(
        self, text: str, allowed_labels: Iterable[str], prompt_id: str
    ) -> Classification | tuple[str, tuple[str, ...], PromptTemplate]:
        labels = normalize_labels(allowed_labels)
        template = self.prompts.get(prompt_id)
        if template is None:
            logger.error("prompt '%s' tidak ada di knowledge ekstraksi", prompt_id)
            return self.classifier.fallback(
                None, ClassificationStatus.TIDAK_TERSEDIA, "prompt_tidak_dikenal", prompt_id=prompt_id
            )
        return cache_key(text, template, labels), labels, template

    def _claim(self, key: str) -> tuple[bool, concurrent.futures.Future[Classification]]:
        with self._lock:
            done = self._results.get(key)
            if done is not None:
                fut: concurrent.futures.Future[Classification] = concurrent.futures.Future()
                fut.set_result(done)
                return False, fut
            pending = self._pending.get(key)
            if pending is not None:
                return False, pending
            pending = concurrent.futures.Future()
            self._pending[key] = pending
            return True, pending

    def _finish(
        self,
        key: str,
        pending: concurrent.futures.Future[Classification],
        result: Classification | None,
        template: PromptTemplate,
    ) -> None:
        with self._lock:
            self._pending.pop(key, None)
            if result is not None:
                self._results[key] = result
        if result is None:
            # Pemilik dibatalkan atau gagal tak terduga: pemanggil lain tetap mendapat hasil.
            result = self.classifier.fallback(template, ClassificationStatus.TIDAK_TERSEDIA, "dibatalkan")
        pending.set_result(result)

    def _call_timeout(self) -> float | None:
        remaining = self._start_and_remaining()
        if remaining <= 0:
            return None
        return min(self.call_timeout, remaining)

    def _submit(self, text: str, labels: tuple[str, ...], template: PromptTemplate) -> concurrent.futures.Future[Classification]:
        with self._lock:
            self.calls += 1
        executor = self.executor or shared_executor()
        return executor.submit(self.classifier.classify, text, labels, prompt=template)

    def _budget_exhausted(self, template: PromptTemplate) -> Classification:
        logger.warning("anggaran waktu LLM habis: prompt=%s", template.id)
        return self.classifier.fallback(template, ClassificationStatus.ANGGARAN_HABIS, "anggaran_habis")

    def _timed_out(self, template: PromptTemplate, timeout: float) -> Classification:
        logger.warning("panggilan LLM melewati %.2fs: prompt=%s", timeout, template.id)
        return self.classifier.fallback(template, ClassificationStatus.TIMEOUT, "timeout_panggilan")

    def _run_sync(self, text: str, labels: tuple[str, ...], template: PromptTemplate) -> Classification:
        timeout = self._call_timeout()
        if timeout is None:
            return self._budget_exhausted(template)
        future = self._submit(text, labels, template)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            return self._timed_out(template, timeout)
        except Exception as exc:  # noqa: BLE001 - classify seharusnya tidak melempar; jaga-jaga
            logger.error("classifier melempar %s", type(exc).__name__)
            return self.classifier.fallback(template, ClassificationStatus.TIDAK_TERSEDIA, "galat_backend")

    async def _run_async(self, text: str, labels: tuple[str, ...], template: PromptTemplate) -> Classification:
        timeout = self._call_timeout()
        if timeout is None:
            return self._budget_exhausted(template)
        future = self._submit(text, labels, template)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), timeout=timeout)
        except TimeoutError:
            future.cancel()
            return self._timed_out(template, timeout)
        except asyncio.CancelledError:
            future.cancel()
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error("classifier melempar %s", type(exc).__name__)
            return self.classifier.fallback(template, ClassificationStatus.TIDAK_TERSEDIA, "galat_backend")
