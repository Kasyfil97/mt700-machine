"""Worker terisolasi untuk gerbang dan ekstraksi PDF (origin R7).

Desain
------

- Satu tugas berjalan di satu proses worker (proses ``spawn`` berumur panjang yang dipakai
  ulang). Kumpulan (:class:`PdfWorkerPool`) meminjamkan satu worker yang sedang idle per
  tugas; jumlah worker dibatasi ``max_workers``. Gerbang pypdf dan ekstraksi pdfplumber
  berjalan bersama di dalam worker (:func:`lc_service.pdf.extract.gate_and_extract`).
- ``ProcessPoolExecutor`` tidak dipakai karena tidak bisa membatalkan satu tugas, dan
  mendaur ulang pool menggagalkan tugas lain. Di sini, jika satu tugas melewati timeout,
  hanya proses worker itu yang dimatikan; tugas lain di worker lain tidak terpengaruh, dan
  worker baru dibuat saat dibutuhkan.
- Timeout dihitung sejak tugas dikirim ke worker yang sudah siap, jadi waktu start proses
  (impor pdfplumber) tidak ikut dihitung.
- Data masuk berupa bytes lewat pipe dan keluar berupa data biasa. Tidak ada file
  sementara; teks tidak pernah ditulis ke disk atau log.

Batas memori per worker
-----------------------

- **Windows**: ``resource.setrlimit`` tidak tersedia. Setiap worker dimasukkan ke Job Object
  (ctypes, kernel32) dengan ``JOB_OBJECT_LIMIT_PROCESS_MEMORY``: komit memori per proses
  dibatasi, sehingga alokasi yang melewati batas gagal dan Python melempar ``MemoryError``.
  Job yang sama memakai ``KILL_ON_JOB_CLOSE`` (worker ikut mati jika proses API mati) dan
  ``DIE_ON_UNHANDLED_EXCEPTION`` (tidak ada dialog Windows Error Reporting yang menggantung).
- **POSIX (Linux, deployment)**: worker memanggil ``resource.setrlimit(RLIMIT_AS, …)`` sebelum
  menyatakan siap. Ruang alamat virtual dibatasi, sehingga ``mmap``/``malloc`` yang melewati
  batas gagal dan Python melempar ``MemoryError``.

Keduanya membatasi *alokasi* (bukan memantau RSS), jadi pelanggaran dihentikan saat terjadi,
tanpa jendela waktu seperti pada pemantauan berkala ala psutil, dan tanpa dependensi baru.
Jika batas memori gagal dipasang, worker tidak dipakai (fail closed). Worker yang mengalami
``MemoryError`` melaporkannya lalu keluar, dan diganti worker baru. Worker yang mati tanpa
balasan (misalnya crash di kode C atau dibunuh OOM killer) dilaporkan sebagai
:class:`PdfWorkerCrashedError` (atau :class:`PdfMemoryLimitError` jika dibunuh SIGKILL).

Catatan: ``RLIMIT_AS`` menghitung seluruh ruang alamat (termasuk library yang dimuat), jadi
batas di Linux sebaiknya tidak di bawah ~256 MB.
"""

from __future__ import annotations

import asyncio
import atexit
import functools
import logging
import os
import signal
import threading
import warnings
from collections.abc import Callable
from multiprocessing.connection import Connection
from typing import Any, TypeVar

import multiprocessing

from lc_service.errors import ServiceError
from lc_service.pdf.errors import (
    WORKER_ERROR_TYPES,
    PdfMemoryLimitError,
    PdfParsingTimeoutError,
    PdfWorkerCrashedError,
    PdfWorkerUnavailableError,
    caused_by_memory_error,
)
from lc_service.pdf.extract import ExtractedPdf, gate_and_extract
from lc_service.pdf.gate import check_pdf_header

logger = logging.getLogger(__name__)

T = TypeVar("T")

_CTX = multiprocessing.get_context("spawn")

_READY = "ready"
_OK = "ok"
_SERVICE_ERROR = "service_error"
_MEMORY = "memory"
_ERROR = "error"

DEFAULT_MAX_WORKERS = 2
DEFAULT_MAX_TASKS_PER_WORKER = 100
DEFAULT_STARTUP_TIMEOUT_SECONDS = 60.0


# --------------------------------------------------------------------------------------
# Sisi worker
# --------------------------------------------------------------------------------------


def _worker_main(conn: Connection, memory_limit_bytes: int) -> None:
    """Loop proses worker: terima ``(fn, args)``, kirim balik ``(jenis, payload)``."""
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # shutdown diatur proses API
    except (ValueError, OSError):  # pragma: no cover
        pass
    if os.name == "posix":
        _apply_posix_memory_limit(memory_limit_bytes)  # gagal => worker tidak pernah siap
    # pypdf/pdfminer menulis peringatan ke logging/warnings (stderr) yang bisa memuat potongan
    # isi PDF; worker tidak punya log sendiri, jadi semuanya dimatikan.
    logging.disable(logging.CRITICAL)
    warnings.simplefilter("ignore")

    import lc_service.pdf.extract  # noqa: F401  - pemanasan impor pdfplumber/pypdf

    conn.send((_READY, os.getpid()))
    while True:
        try:
            job = conn.recv()
        except (EOFError, OSError):
            return
        if job is None:
            return
        reply = _run_job(job)
        job = None  # lepaskan bytes input sebelum mengirim balasan
        if reply is None:
            _send_quietly(conn, (_MEMORY, None))
            return  # state proses tidak bisa dipercaya setelah MemoryError
        try:
            conn.send(reply)
        except MemoryError:
            reply = None
            _send_quietly(conn, (_MEMORY, None))
            return
        except Exception as exc:  # noqa: BLE001 - mis. hasil tidak bisa dipickle
            reply = None
            if not _send_quietly(conn, (_ERROR, type(exc).__name__)):
                return


def _run_job(job: tuple[Callable[..., Any], tuple[Any, ...]]) -> tuple[str, Any] | None:
    """Jalankan satu tugas. ``None`` berarti terjadi ``MemoryError``."""
    try:
        fn, args = job
        result = fn(*args)
    except MemoryError:
        return None
    except ServiceError as exc:
        return (_SERVICE_ERROR, (exc.code, exc.status, exc.title, exc.detail, dict(exc.extra)))
    except BaseException as exc:  # noqa: BLE001 - hanya nama jenis yang dikirim, bukan pesannya
        if caused_by_memory_error(exc):
            return None
        return (_ERROR, type(exc).__name__)
    return (_OK, result)


def _send_quietly(conn: Connection, message: Any) -> bool:
    try:
        conn.send(message)
        return True
    except BaseException:  # noqa: BLE001
        return False


def _apply_posix_memory_limit(limit_bytes: int) -> None:
    import resource

    _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    new = limit_bytes if hard == resource.RLIM_INFINITY else min(limit_bytes, hard)
    resource.setrlimit(resource.RLIMIT_AS, (new, new))


# --------------------------------------------------------------------------------------
# Job Object Windows
# --------------------------------------------------------------------------------------


class _WindowsJob:
    """Job Object dengan batas komit memori per proses (hanya Windows)."""

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _LIMIT_PROCESS_MEMORY = 0x00000100
    _LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
    _LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    def __init__(self, memory_limit_bytes: int) -> None:
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):  # noqa: N801
            _fields_ = [
                (name, ctypes.c_ulonglong)
                for name in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):  # noqa: N801
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):  # noqa: N801
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        self._ctypes = ctypes
        self._k32 = k32

        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            self._LIMIT_PROCESS_MEMORY | self._LIMIT_DIE_ON_UNHANDLED_EXCEPTION | self._LIMIT_KILL_ON_JOB_CLOSE
        )
        info.ProcessMemoryLimit = memory_limit_bytes
        ok = k32.SetInformationJobObject(
            handle, self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not ok:
            error = ctypes.get_last_error()
            k32.CloseHandle(handle)
            raise ctypes.WinError(error)
        self._handle: int | None = handle

    def assign(self, pid: int) -> None:
        if self._handle is None:
            raise RuntimeError("job object sudah ditutup")
        ctypes, k32 = self._ctypes, self._k32
        process = k32.OpenProcess(self._PROCESS_SET_QUOTA | self._PROCESS_TERMINATE, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not k32.AssignProcessToJobObject(self._handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            k32.CloseHandle(process)

    def close(self) -> None:
        if self._handle is not None:
            self._k32.CloseHandle(self._handle)  # KILL_ON_JOB_CLOSE: sisa worker ikut mati
            self._handle = None


# --------------------------------------------------------------------------------------
# Sisi proses API
# --------------------------------------------------------------------------------------


class _Worker:
    def __init__(self, memory_limit_bytes: int) -> None:
        parent_conn, child_conn = _CTX.Pipe(duplex=True)
        self.process = _CTX.Process(
            target=_worker_main, args=(child_conn, memory_limit_bytes), name="lc-pdf-worker", daemon=True
        )
        self.process.start()
        child_conn.close()
        self.conn: Connection = parent_conn
        self.tasks_done = 0

    def kill(self) -> None:
        try:
            self.process.kill()
            self.process.join(5)
        except Exception:  # noqa: BLE001
            pass
        self._close_conn()

    def retire(self) -> None:
        """Berhenti dengan sopan; dimatikan paksa jika tidak keluar."""
        try:
            self.conn.send(None)
        except Exception:  # noqa: BLE001
            pass
        self.process.join(2)
        if self.process.is_alive():
            self.kill()
        else:
            self._close_conn()

    def _close_conn(self) -> None:
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


class PdfWorkerPool:
    """Kumpulan worker satu-proses dengan timeout dan batas memori per worker.

    Thread-safe. :meth:`run` memblok thread pemanggil; :meth:`run_async` menjalankannya di
    executor default event loop. Fungsi yang dijalankan harus bisa dipickle (fungsi
    top-level) dan hanya boleh dilempar error ``lc_service.pdf.errors`` yang terdaftar di
    ``WORKER_ERROR_TYPES``; error lain dilaporkan sebagai :class:`PdfWorkerCrashedError`.
    """

    def __init__(
        self,
        *,
        memory_limit_mb: int,
        timeout_seconds: float,
        max_workers: int = DEFAULT_MAX_WORKERS,
        max_tasks_per_worker: int = DEFAULT_MAX_TASKS_PER_WORKER,
        startup_timeout_seconds: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
    ) -> None:
        if memory_limit_mb <= 0 or timeout_seconds <= 0 or max_workers <= 0 or max_tasks_per_worker <= 0:
            raise ValueError("batas worker PDF harus positif")
        self.memory_limit_bytes = memory_limit_mb * 1024 * 1024
        self.timeout_seconds = timeout_seconds
        self.max_workers = max_workers
        self.max_tasks_per_worker = max_tasks_per_worker
        self.startup_timeout_seconds = startup_timeout_seconds
        self._slots = threading.BoundedSemaphore(max_workers)
        self._lock = threading.Lock()
        self._idle: list[_Worker] = []
        self._closed = False
        self._job = _WindowsJob(self.memory_limit_bytes) if os.name == "nt" else None

    @classmethod
    def from_settings(cls, settings: Any, **kwargs: Any) -> PdfWorkerPool:
        return cls(
            memory_limit_mb=settings.worker_memory_limit_mb,
            timeout_seconds=settings.parse_timeout_seconds,
            **kwargs,
        )

    # -- API publik -------------------------------------------------------------------

    def run(self, fn: Callable[..., T], *args: Any, timeout: float | None = None) -> T:
        """Jalankan ``fn(*args)`` di satu worker dan kembalikan hasilnya.

        Timeout -> :class:`PdfParsingTimeoutError` (504), hanya worker ini yang dimatikan.
        ``MemoryError`` di worker -> :class:`PdfMemoryLimitError`.
        """
        timeout = self.timeout_seconds if timeout is None else timeout
        if self._closed:
            raise PdfWorkerUnavailableError()
        with self._slots:
            worker = self._checkout()
            try:
                return self._execute(worker, fn, args, timeout)
            finally:
                self._checkin(worker)

    async def run_async(self, fn: Callable[..., T], *args: Any, timeout: float | None = None) -> T:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, functools.partial(self.run, fn, *args, timeout=timeout))

    def close(self) -> None:
        with self._lock:
            self._closed = True
            idle, self._idle = self._idle, []
        for worker in idle:
            worker.retire()
        if self._job is not None:
            self._job.close()

    def __enter__(self) -> PdfWorkerPool:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def idle_count(self) -> int:
        with self._lock:
            return len(self._idle)

    # -- internal ---------------------------------------------------------------------

    def _checkout(self) -> _Worker:
        while True:
            with self._lock:
                if self._closed:
                    raise PdfWorkerUnavailableError()
                worker = self._idle.pop() if self._idle else None
            if worker is None:
                return self._start_worker()
            if worker.process.is_alive():
                return worker
            worker.kill()

    def _start_worker(self) -> _Worker:
        worker: _Worker | None = None
        try:
            worker = _Worker(self.memory_limit_bytes)
            if self._job is not None:
                self._job.assign(worker.process.pid)  # sebelum tugas apa pun dikirim
            if not worker.conn.poll(self.startup_timeout_seconds):
                raise TimeoutError("worker tidak siap")
            kind, _pid = worker.conn.recv()
            if kind != _READY:
                raise RuntimeError("balasan worker tidak dikenal")
            return worker
        except Exception as exc:  # noqa: BLE001
            logger.error("worker PDF gagal start: %s", type(exc).__name__)
            if worker is not None:
                worker.kill()
            raise PdfWorkerUnavailableError() from None

    def _execute(self, worker: _Worker, fn: Callable[..., T], args: tuple[Any, ...], timeout: float) -> T:
        try:
            worker.conn.send((fn, args))
        except (OSError, EOFError, ValueError):
            worker.kill()
            raise PdfWorkerCrashedError() from None

        if not worker.conn.poll(timeout):
            logger.warning("worker PDF melewati batas waktu %.1fs; dimatikan", timeout)
            worker.kill()
            raise PdfParsingTimeoutError(extra={"timeout_seconds": timeout})

        try:
            kind, payload = worker.conn.recv()
        except (EOFError, OSError):
            worker.process.join(5)
            exitcode = worker.process.exitcode
            worker.kill()
            logger.warning("worker PDF berhenti tanpa balasan (exitcode=%s)", exitcode)
            if os.name == "posix" and exitcode == -signal.SIGKILL:
                raise PdfMemoryLimitError() from None  # kemungkinan besar OOM killer
            raise PdfWorkerCrashedError() from None

        worker.tasks_done += 1
        if kind == _OK:
            return payload
        if kind == _SERVICE_ERROR:
            raise _rebuild_error(payload)
        if kind == _MEMORY:
            logger.warning("worker PDF melewati batas memori; diganti")
            worker.process.join(5)
            worker.kill()
            raise PdfMemoryLimitError()
        logger.warning("worker PDF gagal dengan exception tipe %s", payload)
        raise PdfWorkerCrashedError()

    def _checkin(self, worker: _Worker) -> None:
        # Worker yang melaporkan error domain (mis. PDF terenkripsi) tetap bisa dipakai ulang;
        # worker yang timeout, kehabisan memori, atau crash sudah dimatikan di _execute.
        reusable = (
            worker.process.is_alive()
            and not worker.conn.closed
            and worker.tasks_done < self.max_tasks_per_worker
        )
        if reusable:
            with self._lock:
                if not self._closed:
                    self._idle.append(worker)
                    return
        if worker.process.is_alive():
            worker.retire()
        else:
            worker.kill()


def _rebuild_error(payload: tuple[str, int, str, str | None, dict[str, Any]]) -> ServiceError:
    code, status, title, detail, extra = payload
    cls = WORKER_ERROR_TYPES.get(code)
    if cls is not None:
        return cls(detail, extra=extra)
    return ServiceError(detail, code=code, status=status, title=title, extra=extra)


# --------------------------------------------------------------------------------------
# API ekstraksi
# --------------------------------------------------------------------------------------

_default_pools: dict[int, PdfWorkerPool] = {}
_default_lock = threading.Lock()


def get_default_pool(settings: Any) -> PdfWorkerPool:
    """Pool bersama per batas memori, dibuat saat pertama dipakai."""
    key = settings.worker_memory_limit_mb
    with _default_lock:
        pool = _default_pools.get(key)
        if pool is None:
            pool = PdfWorkerPool.from_settings(settings)
            _default_pools[key] = pool
        return pool


def shutdown_default_pools() -> None:
    with _default_lock:
        pools = list(_default_pools.values())
        _default_pools.clear()
    for pool in pools:
        pool.close()


atexit.register(shutdown_default_pools)


def extract_pdf_sync(data: bytes, settings: Any, *, pool: PdfWorkerPool | None = None) -> ExtractedPdf:
    """Versi sinkron: cek ukuran dan magic byte di proses ini, lalu gerbang + ekstraksi di worker."""
    check_pdf_header(data, max_file_bytes=settings.max_file_bytes)
    pool = pool or get_default_pool(settings)
    return pool.run(gate_and_extract, data, settings.max_pages_per_file, timeout=settings.parse_timeout_seconds)


async def extract_pdf(data: bytes, settings: Any, *, pool: PdfWorkerPool | None = None) -> ExtractedPdf:
    """Versi async untuk endpoint: pekerjaan blocking berjalan di executor."""
    check_pdf_header(data, max_file_bytes=settings.max_file_bytes)
    pool = pool or get_default_pool(settings)
    return await pool.run_async(
        gate_and_extract, data, settings.max_pages_per_file, timeout=settings.parse_timeout_seconds
    )
