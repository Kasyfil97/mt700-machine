from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.conftest import BROKEN_KB_DIR, VALID_KB_DIR

BROKEN_VARIANTS = sorted(p.name for p in BROKEN_KB_DIR.iterdir() if p.is_dir())


@pytest.fixture
def make_kb(tmp_path: Path) -> Callable[..., Path]:
    """Salin KB valid ke folder sementara, lalu timpa dengan varian rusak (jika ada)."""
    counter = iter(range(1000))

    def factory(*variants: str) -> Path:
        root = tmp_path / f"kb{next(counter)}"
        shutil.copytree(VALID_KB_DIR, root)
        for variant in variants:
            apply_variant(root, variant)
        return root

    return factory


def apply_variant(root: Path, variant: str) -> None:
    source = BROKEN_KB_DIR / variant
    assert source.is_dir(), f"varian tidak dikenal: {variant}"
    shutil.copytree(source, root, dirs_exist_ok=True)
