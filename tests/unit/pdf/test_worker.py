"""Test worker PDF: lintas proses, timeout, batas memori, dan crash."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable, Iterator

import pytest

from lc_service.config import Settings
from lc_service.pdf import (
    ExtractedPdf,
    NotAPdfError,
    PdfEncryptedError,
    PdfMemoryLimitError,
    PdfNoTextLayerError,
    PdfParsingTimeoutError,
    PdfTooLargeError,
    PdfWorkerCrashedError,
    PdfWorkerPool,
    PdfWorkerUnavailableError,
    extract_pdf,
    extract_pdf_sync,
)
from tests.unit.pdf import pdf_factory as f
from tests.unit.pdf import worker_hooks as hooks

TEXT_PDF = f.text_pdf([["Message type: MT700"], ["20: Documentary Credit Number", "SYN-1"]])


@pytest.fixture(scope="module")
def pool() -> Iterator[PdfWorkerPool]:
    with PdfWorkerPool(memory_limit_mb=512, timeout_seconds=30, max_workers=2) as p:
        yield p


@pytest.fixture
def settings(make_settings: Callable[..., Settings]) -> Settings:
    return make_settings(LC_MAX_PAGES_PER_FILE="5", LC_PARSE_TIMEOUT_SECONDS="30")


class _UnusablePool:
    def run(self, *args: object, **kwargs: object) -> object:  # pragma: no cover - harus tidak dipanggil
        raise AssertionError("pool tidak boleh dipakai")

    async def run_async(self, *args: object, **kwargs: object) -> object:  # pragma: no cover
        raise AssertionError("pool tidak boleh dipakai")


def test_extract_pdf_sync_runs_in_separate_process(pool: PdfWorkerPool, settings: Settings) -> None:
    result = extract_pdf_sync(TEXT_PDF, settings, pool=pool)
    assert isinstance(result, ExtractedPdf)
    assert result.page_count == 2
    assert result.pages[1] == "20: Documentary Credit Number\nSYN-1"
    assert pool.run(hooks.worker_pid) != os.getpid()


def test_extract_pdf_async(pool: PdfWorkerPool, settings: Settings) -> None:
    result = asyncio.run(extract_pdf(TEXT_PDF, settings, pool=pool))
    assert result.pages[0] == "Message type: MT700"


def test_header_checks_run_in_api_process_before_worker(settings: Settings) -> None:
    with pytest.raises(NotAPdfError):
        extract_pdf_sync(b"GIF89a", settings, pool=_UnusablePool())  # type: ignore[arg-type]
    with pytest.raises(NotAPdfError):
        asyncio.run(extract_pdf(b"GIF89a", settings, pool=_UnusablePool()))  # type: ignore[arg-type]
    small = settings.model_copy(update={"max_file_bytes": 10})
    with pytest.raises(PdfTooLargeError):
        extract_pdf_sync(TEXT_PDF, small, pool=_UnusablePool())  # type: ignore[arg-type]


def test_domain_errors_cross_process_boundary_and_worker_is_reused(pool: PdfWorkerPool, settings: Settings) -> None:
    pid_before = pool.run(hooks.worker_pid)
    with pytest.raises(PdfEncryptedError) as exc:
        extract_pdf_sync(f.encrypted(TEXT_PDF), settings, pool=pool)
    assert exc.value.code == "pdf_terenkripsi"
    with pytest.raises(PdfNoTextLayerError):
        extract_pdf_sync(f.image_only_pdf(), settings, pool=pool)
    # Error domain tidak mematikan worker.
    assert pool.run(hooks.worker_pid) == pid_before


def test_unexpected_worker_exception_is_reported_without_message(pool: PdfWorkerPool) -> None:
    with pytest.raises(PdfWorkerCrashedError) as exc:
        pool.run(hooks.raise_unexpected)
    assert "RAHASIA" not in str(exc.value)
    assert "RAHASIA" not in str(exc.value.extra)
    assert pool.run(hooks.sleep_then_return, 0, "masih jalan") == "masih jalan"


def test_worker_dying_mid_task_is_reported_and_replaced(pool: PdfWorkerPool) -> None:
    with pytest.raises(PdfWorkerCrashedError):
        pool.run(hooks.exit_hard)
    assert pool.run(hooks.sleep_then_return, 0, 1) == 1


def test_timeout_kills_only_that_worker_while_concurrent_extraction_succeeds(settings: Settings) -> None:
    async def scenario(p: PdfWorkerPool) -> tuple[BaseException | None, ExtractedPdf, float, float]:
        # Panaskan dua worker supaya kedua tugas benar-benar berjalan bersamaan.
        await asyncio.gather(p.run_async(hooks.sleep_then_return, 0.5, 0), p.run_async(hooks.sleep_then_return, 0.5, 0))
        assert p.idle_count == 2
        start = time.monotonic()
        marks: dict[str, float] = {}

        async def slow() -> BaseException | None:
            try:
                await p.run_async(hooks.sleep_then_return, 60, "tidak pernah", timeout=1.0)
            except PdfParsingTimeoutError as exc:
                marks["timeout"] = time.monotonic() - start
                return exc
            return None

        async def concurrent() -> ExtractedPdf:
            result = await p.run_async(hooks.sleep_then_extract, 2.5, TEXT_PDF, 5, timeout=30)
            marks["done"] = time.monotonic() - start
            return result

        timeout_exc, result = await asyncio.gather(slow(), concurrent())
        return timeout_exc, result, marks["timeout"], marks["done"]

    with PdfWorkerPool(memory_limit_mb=512, timeout_seconds=30, max_workers=2) as p:
        timeout_exc, result, timed_out_at, done_at = asyncio.run(scenario(p))
        assert isinstance(timeout_exc, PdfParsingTimeoutError)
        assert timeout_exc.status == 504
        assert timeout_exc.code == "parsing_timeout"
        # Ekstraksi lain masih berjalan saat worker yang timeout dimatikan, dan tetap sukses.
        assert timed_out_at < done_at
        assert result.pages[1] == "20: Documentary Credit Number\nSYN-1"
        # Pool pulih: worker pengganti dibuat untuk tugas berikutnya.
        assert p.run(hooks.sleep_then_return, 0, "pulih") == "pulih"


def test_memory_limit_kills_worker_and_api_process_survives() -> None:
    with PdfWorkerPool(memory_limit_mb=256, timeout_seconds=60, max_workers=1) as p:
        pid_before = p.run(hooks.worker_pid)
        # Di bawah batas: berhasil.
        assert p.run(hooks.allocate_mb, 32) == 32 * 1024 * 1024
        with pytest.raises(PdfMemoryLimitError) as exc:
            p.run(hooks.allocate_mb, 1024)
        assert exc.value.code == "pdf_melebihi_batas_memori"
        # Worker yang melanggar diganti; proses API (proses ini) tetap berjalan normal.
        pid_after = p.run(hooks.worker_pid)
        assert pid_after != pid_before
        assert p.run(hooks.sleep_then_return, 0, "ok") == "ok"
        # Batas hanya berlaku untuk worker: proses API masih bisa mengalokasikan sebesar itu.
        assert len(bytearray(300 * 1024 * 1024)) == 300 * 1024 * 1024


def test_decompression_bomb_is_rejected_by_worker_memory_limit(make_settings: Callable[..., Settings]) -> None:
    bomb = f.flate_bomb_pdf(decompressed_mb=600)
    assert len(bomb) < 1024 * 1024  # file kecil, lolos batas ukuran upload
    settings = make_settings(LC_WORKER_MEMORY_LIMIT_MB="256", LC_PARSE_TIMEOUT_SECONDS="60")
    with PdfWorkerPool.from_settings(settings, max_workers=1) as p:
        with pytest.raises(PdfMemoryLimitError):
            extract_pdf_sync(bomb, settings, pool=p)
        # Worker diganti dan ekstraksi berikutnya tetap berjalan.
        assert extract_pdf_sync(TEXT_PDF, settings, pool=p).page_count == 2


def test_workers_are_recycled_after_max_tasks() -> None:
    with PdfWorkerPool(memory_limit_mb=512, timeout_seconds=30, max_workers=1, max_tasks_per_worker=2) as p:
        pids = [p.run(hooks.worker_pid) for _ in range(3)]
    assert pids[0] == pids[1]
    assert pids[2] != pids[0]


def test_closed_pool_rejects_work() -> None:
    p = PdfWorkerPool(memory_limit_mb=512, timeout_seconds=30)
    p.close()
    with pytest.raises(PdfWorkerUnavailableError) as exc:
        p.run(hooks.worker_pid)
    assert exc.value.status == 503


@pytest.mark.parametrize("kwargs", [{"memory_limit_mb": 0}, {"timeout_seconds": 0}, {"max_workers": 0}])
def test_invalid_pool_limits(kwargs: dict[str, float]) -> None:
    params = {"memory_limit_mb": 512, "timeout_seconds": 30.0, **kwargs}
    with pytest.raises(ValueError):
        PdfWorkerPool(**params)  # type: ignore[arg-type]
