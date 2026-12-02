"""Golden test alur gabungan pada kesepuluh sampel asli (U13, success criteria origin, R29).

Output ``POST /v1/gabungan`` (lokal, kunci HMAC tetap, classifier palsu ``TIDAK_TAHU``) dibandingkan
dengan ``tests/golden/samples/<nama folder sampel>.json``. Folder itu di-gitignore karena berisi
data nasabah; hanya fixture sintetis yang di-commit.

Regenerasi golden::

    $env:LC_UPDATE_GOLDEN = "1"   # PowerShell (bash: LC_UPDATE_GOLDEN=1)
    .venv/Scripts/python -m pytest tests/integration/test_golden_samples.py

Test dilewati jika ``documents/`` tidak ada.
"""

from __future__ import annotations

import copy
import difflib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from lc_service.config import Settings
from lc_service.contract import STATUS_PARSER_OUTPUT, load_contract, verify_with_settings
from lc_service.requirements.completeness import STATUS_46A, STATUS_47A
from tests.integration.api_support import local_env
from tests.integration.conftest import SAMPLE_PDFS, requires_samples

SAMPLE_IDS = sorted(SAMPLE_PDFS) or ["--"]
GOLDEN_DIR = Path(__file__).resolve().parents[1] / "golden" / "samples"
UPDATE_ENV = "LC_UPDATE_GOLDEN"

#: Field volatil per path (berubah setiap request).
VOLATILE_PATHS: tuple[tuple[str, ...], ...] = (
    ("audit", "request_id"),
    ("audit", "timestamp"),
    ("tahap2", "verification", "submitted_by"),
)
#: Kunci volatil di kedalaman mana pun.
VOLATILE_KEYS = frozenset({"loaded_at", "trace_id", "request_id"})
MAX_DIFF_LINES = 80


def _update_requested() -> bool:
    return os.environ.get(UPDATE_ENV, "").strip().lower() in ("1", "true", "yes")


def _drop_keys(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _drop_keys(v) for k, v in node.items() if k not in VOLATILE_KEYS}
    if isinstance(node, list):
        return [_drop_keys(v) for v in node]
    return node


def normalize(body: dict[str, Any]) -> dict[str, Any]:
    """Salinan respons tanpa field volatil; hash yang stabil tetap dipertahankan."""
    out = copy.deepcopy(body)
    for path in VOLATILE_PATHS:
        node: Any = out
        for key in path[:-1]:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, dict):
            node.pop(path[-1], None)
    return _drop_keys(out)


def serialize(body: dict[str, Any]) -> str:
    return json.dumps(normalize(body), sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def golden_path(sample_id: str) -> Path:
    return GOLDEN_DIR / f"{SAMPLE_PDFS[sample_id].parent.name}.json"


def assert_matches_golden(sample_id: str, actual: str) -> None:
    path = golden_path(sample_id)
    if _update_requested():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual, encoding="utf-8", newline="\n")
        return
    if not path.exists():
        pytest.fail(
            f"golden sampel {sample_id} belum ada ({path.name} di {GOLDEN_DIR}). "
            f"Buat dengan menjalankan test ini dengan {UPDATE_ENV}=1, lalu review isinya "
            f"(folder ini di-gitignore dan tidak boleh di-commit).",
            pytrace=False,
        )
    expected = path.read_text(encoding="utf-8")
    if actual == expected:
        return
    diff = list(
        difflib.unified_diff(
            expected.splitlines(), actual.splitlines(), "golden", "aktual", lineterm="", n=2
        )
    )
    shown = "\n".join(diff[:MAX_DIFF_LINES])
    more = f"\n... ({len(diff) - MAX_DIFF_LINES} baris diff lagi)" if len(diff) > MAX_DIFF_LINES else ""
    pytest.fail(
        f"output sampel {sample_id} berbeda dari golden {path.name}. Jika perubahan disengaja, "
        f"regenerasi dengan {UPDATE_ENV}=1 dan review hasilnya.\n{shown}{more}",
        pytrace=False,
    )


@requires_samples
@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_output_matches_golden(combined_sample_outputs, sample_id: str) -> None:
    body = combined_sample_outputs[sample_id]
    assert body["stage2_error"] is None
    assert_matches_golden(sample_id, serialize(body))


@requires_samples
@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_every_46a_47a_clause_has_status(combined_sample_outputs, sample_id: str) -> None:
    body = combined_sample_outputs[sample_id]
    contract = load_contract(body["tahap1"])
    result = body["tahap2"]
    assert [c["candidate_id"] for c in result["candidates"]] == [c.id for c in contract.candidates]
    for cand, contract_cand in zip(result["candidates"], contract.candidates, strict=True):
        if cand["status"] == "dibatalkan":
            continue
        allowed = {"46A": STATUS_46A, "47A": STATUS_47A}
        statuses = {s["clause_id"]: s for s in cand["completeness"]["klausul"]}
        expected = [c.id for tag in ("46A", "47A") for c in contract_cand.clauses_for(tag)]
        assert expected, f"sampel {sample_id}: kandidat {cand['candidate_id']} tanpa klausul 46A/47A"
        missing = [cid for cid in expected if cid not in statuses]
        assert not missing, f"sampel {sample_id}: klausul tanpa status: {missing}"
        for cid in expected:
            entry = statuses[cid]
            assert entry["status"] in allowed[entry["tag"]], (sample_id, cid, entry["status"])


@requires_samples
@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_contract_verifies_as_parser_output(combined_sample_outputs, sample_id: str) -> None:
    body = combined_sample_outputs[sample_id]
    settings = Settings.from_env(local_env())
    assert verify_with_settings(load_contract(body["tahap1"]), settings).status == STATUS_PARSER_OUTPUT
    assert body["tahap2"]["verification"]["status"] == STATUS_PARSER_OUTPUT


def test_normalize_removes_only_volatile_fields() -> None:
    body = {
        "audit": {"request_id": "r", "timestamp": "t", "input_sha256": "a" * 64},
        "tahap2": {"verification": {"submitted_by": "x", "status": "parser_output"}},
        "stage2_error": {"trace_id": "r", "code": "c"},
        "kb": {"loaded_at": "t", "content_sha256": "b" * 64},
    }
    assert normalize(body) == {
        "audit": {"input_sha256": "a" * 64},
        "tahap2": {"verification": {"status": "parser_output"}},
        "stage2_error": {"code": "c"},
        "kb": {"content_sha256": "b" * 64},
    }
    assert body["audit"]["request_id"] == "r"  # input tidak diubah
