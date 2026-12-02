"""Fungsi top-level yang dijalankan di worker PDF oleh test (harus bisa dipickle)."""

from __future__ import annotations

import os
import time

from lc_service.pdf.extract import ExtractedPdf, gate_and_extract


def sleep_then_return(seconds: float, value: object) -> object:
    time.sleep(seconds)
    return value


def sleep_then_extract(seconds: float, data: bytes, max_pages: int) -> ExtractedPdf:
    time.sleep(seconds)
    return gate_and_extract(data, max_pages)


def allocate_mb(megabytes: int) -> int:
    """Alokasikan dan sentuh ``megabytes`` MB; kembalikan ukurannya."""
    buffer = bytearray(megabytes * 1024 * 1024)
    for i in range(0, len(buffer), 4096):
        buffer[i] = 1
    return len(buffer)


def worker_pid() -> int:
    return os.getpid()


def raise_unexpected() -> None:
    raise RuntimeError("ISI RAHASIA LC 46A")


def exit_hard() -> None:
    os._exit(3)
