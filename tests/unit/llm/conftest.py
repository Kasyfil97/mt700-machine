from __future__ import annotations

import concurrent.futures
from collections.abc import Iterator
from pathlib import Path

import pytest

from lc_service.kb import load_extraction
from lc_service.kb.models import PromptCatalog

REPO_ROOT = Path(__file__).resolve().parents[3]
REPO_EXTRACTION_DIR = REPO_ROOT / "knowledge_base" / "extraction"

LABELS_46A = ("INVOICE", "BILL_OF_LADING", "CERTIFICATE_OF_ORIGIN", "TIDAK_DIDUKUNG", "TIDAK_TAHU")


@pytest.fixture(scope="session")
def prompts() -> PromptCatalog:
    """Prompt asli dari knowledge base repo."""
    return load_extraction(REPO_EXTRACTION_DIR).prompts


@pytest.fixture
def executor() -> Iterator[concurrent.futures.ThreadPoolExecutor]:
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="test-llm")
    yield pool
    pool.shutdown(wait=True, cancel_futures=True)


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()
