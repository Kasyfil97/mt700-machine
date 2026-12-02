from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from lc_service.kb import KBLoadError, KBRegistry, KBSnapshot, RuleSetSelectionError, load_kb
from tests.conftest import VALID_KB_DIR
from tests.unit.kb.conftest import apply_variant

# --------------------------------------------------------------------------- registry dan reload


def test_registry_loads_initial_snapshot() -> None:
    reg = KBRegistry(VALID_KB_DIR)
    snap = reg.current()
    assert isinstance(snap, KBSnapshot)
    assert reg.current() is snap


def test_registry_init_fails_on_invalid_kb(make_kb: Callable[..., Path]) -> None:
    with pytest.raises(KBLoadError):
        KBRegistry(make_kb("duplicate_key"))


def test_reload_swaps_to_new_snapshot(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    reg = KBRegistry(root)
    old = reg.current()
    manifest = root / "extraction" / "manifest.yaml"
    manifest.write_text('version: "2026.12.2"\n', encoding="utf-8")
    new = reg.reload()
    assert reg.current() is new
    assert new.extraction.version == "2026.12.2"
    assert new.content_sha256 != old.content_sha256


def test_reload_with_broken_rule_set_keeps_old_snapshot(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    reg = KBRegistry(root)
    old = reg.current()
    apply_variant(root, "unknown_field")
    with pytest.raises(KBLoadError) as info:
        reg.reload()
    assert any("severity" in issue for issue in info.value.issues)
    assert reg.current() is old


def test_reload_with_broken_extraction_keeps_old_pair(make_kb: Callable[..., Path]) -> None:
    """Rule set baru valid tetapi knowledge ekstraksi rusak: pasangan lama tetap aktif."""
    root = make_kb()
    reg = KBRegistry(root)
    old = reg.current()
    (root / "rulesets" / "2026.1" / "invoice.yaml").write_text(
        (root / "rulesets" / "2026.1" / "invoice.yaml").read_text(encoding="utf-8") + "\n# ubah\n",
        encoding="utf-8",
    )
    apply_variant(root, "invalid_regex")
    with pytest.raises(KBLoadError):
        reg.reload()
    assert reg.current() is old
    assert reg.current().rule_set("2026.1").content_sha256 == old.rule_set("2026.1").content_sha256  # type: ignore[union-attr]


def test_reload_recovers_after_fix(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    reg = KBRegistry(root)
    original = (root / "rulesets" / "2026.1" / "manifest.yaml").read_bytes()
    apply_variant(root, "duplicate_key")
    with pytest.raises(KBLoadError):
        reg.reload()
    (root / "rulesets" / "2026.1" / "manifest.yaml").write_bytes(original)
    assert reg.reload().content_sha256 == load_kb(root).content_sha256


def test_request_started_before_reload_keeps_old_snapshot(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    reg = KBRegistry(root)
    held = reg.current()  # "request" mulai
    held_sha = held.content_sha256
    (root / "extraction" / "manifest.yaml").write_text('version: "2026.12.9"\n', encoding="utf-8")
    reg.reload()
    # Request yang sedang berjalan tetap memegang versi lama, utuh.
    assert held.extraction.version == "2026.12.1"
    assert held.content_sha256 == held_sha
    assert reg.current().extraction.version == "2026.12.9"


def test_concurrent_reload_and_reads_are_consistent(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    reg = KBRegistry(root)
    valid_hashes = {reg.current().content_sha256}
    errors: list[BaseException] = []
    seen: set[str] = set()
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            snap = reg.current()
            seen.add(snap.content_sha256)
            # Pasangan selalu utuh: ekstraksi dan rule set berasal dari snapshot yang sama.
            if snap.extraction.version not in {"2026.12.1", "2026.12.5"}:
                errors.append(AssertionError(snap.extraction.version))
            time.sleep(0.001)  # beri giliran GIL ke thread reload

    def reloader() -> None:
        try:
            for _ in range(3):
                valid_hashes.add(reg.reload().content_sha256)
        except BaseException as exc:  # pragma: no cover - dilaporkan lewat errors
            errors.append(exc)

    (root / "extraction" / "manifest.yaml").write_text('version: "2026.12.5"\n', encoding="utf-8")
    threads = [threading.Thread(target=reader) for _ in range(3)] + [threading.Thread(target=reloader) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads[3:]:
        t.join()
    stop.set()
    for t in threads[:3]:
        t.join()
    assert not errors
    assert seen <= valid_hashes


def test_custom_loader_is_used(tmp_path: Path) -> None:
    calls: list[Path] = []
    snapshot = load_kb(VALID_KB_DIR)

    def loader(root: Path) -> KBSnapshot:
        calls.append(root)
        return snapshot

    reg = KBRegistry(tmp_path, loader=loader)
    reg.reload()
    assert calls == [tmp_path, tmp_path]


# --------------------------------------------------------------------------- pemilihan rule set


@pytest.fixture(scope="module")
def snapshot() -> KBSnapshot:
    return load_kb(VALID_KB_DIR)


def test_issue_date_in_range_selects_approved_version(snapshot: KBSnapshot) -> None:
    rs = snapshot.select_rule_set(date(2025, 6, 15), "UCP LATEST VERSION")
    assert rs.version == "2025.9"
    assert rs.stamp.status == "approved"


@pytest.mark.parametrize("boundary", [date(2025, 1, 1), date(2025, 12, 31)])
def test_range_bounds_are_inclusive(snapshot: KBSnapshot, boundary: date) -> None:
    assert snapshot.select_rule_set(boundary, "UCP LATEST VERSION").version == "2025.9"


def test_approved_preferred_over_draft_when_both_match(snapshot: KBSnapshot) -> None:
    # 2026.1 (draft, tanpa batas tanggal) juga mencakup 2025-06-15.
    assert snapshot.rule_set("2026.1").manifest.covers_date(date(2025, 6, 15))  # type: ignore[union-attr]
    assert snapshot.select_rule_set(date(2025, 6, 15), "UCP LATEST VERSION").status == "approved"


def test_draft_selected_and_status_recorded(snapshot: KBSnapshot) -> None:
    rs = snapshot.select_rule_set(date(2026, 9, 10), "UCP LATEST VERSION")
    assert rs.version == "2026.1"
    assert rs.status == "draft"
    assert rs.stamp.status == "draft"
    assert rs.stamp.content_sha256 == rs.content_sha256


def test_no_lower_bound_covers_old_issue_dates(snapshot: KBSnapshot) -> None:
    # 40E yang hanya dicakup 2026.1, dengan 31C jauh sebelum rule set dibuat.
    assert snapshot.select_rule_set(date(1999, 1, 1), "UCPURR LATEST VERSION").version == "2026.1"


def test_applicable_rules_match_is_normalized(snapshot: KBSnapshot) -> None:
    assert snapshot.select_rule_set(date(2026, 9, 10), "  ucpurr   latest version\n").version == "2026.1"


def test_unknown_applicable_rules_raises(snapshot: KBSnapshot) -> None:
    with pytest.raises(RuleSetSelectionError) as info:
        snapshot.select_rule_set(date(2026, 9, 10), "ISP LATEST VERSION")
    err = info.value
    assert err.status == 422
    assert err.code == "rule_set_tidak_ditemukan"
    assert err.available_versions == ("1.10", "2025.9", "2026.1")
    # Nilai input tidak masuk detail.
    assert "ISP" not in (err.detail or "")


def test_issue_date_outside_all_ranges_raises(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    (root / "rulesets" / "2026.1" / "manifest.yaml").write_text(
        'version: "2026.1"\nstatus: draft\nvalid_from: 2026-01-01\nvalid_to: 2026-12-31\n'
        "applicable_rules: [UCP LATEST VERSION, UCPURR LATEST VERSION]\n",
        encoding="utf-8",
    )
    snap = load_kb(root)
    assert snap.select_rule_set(date(2026, 3, 1), "UCP LATEST VERSION").version == "2026.1"
    for outside in (date(2024, 12, 31), date(2027, 1, 1)):
        with pytest.raises(RuleSetSelectionError):
            snap.select_rule_set(outside, "UCP LATEST VERSION")


def test_retired_version_never_selected(snapshot: KBSnapshot) -> None:
    # 1.10 (retired) mencakup 2019, tetapi 2026.1 (draft, tanpa batas bawah) yang terpilih.
    rs = snapshot.select_rule_set(date(2019, 5, 1), "UCP LATEST VERSION")
    assert rs.version == "2026.1"
    assert snapshot.rule_set("1.10").status == "retired"  # type: ignore[union-attr]


def test_retired_only_match_raises(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    (root / "rulesets" / "1.10" / "manifest.yaml").write_text(
        "version: 1.10\nstatus: retired\napplicable_rules: [EUCP LATEST VERSION]\n", encoding="utf-8"
    )
    snap = load_kb(root)
    with pytest.raises(RuleSetSelectionError):
        snap.select_rule_set(date(2019, 5, 1), "EUCP LATEST VERSION")


def test_overlapping_drafts_rejected_but_draft_overlapping_approved_allowed(make_kb: Callable[..., Path]) -> None:
    root = make_kb()
    # draft 2026.1 tumpang tindih dengan approved 2025.9: diizinkan (sudah ada di KB valid).
    load_kb(root)
    d = root / "rulesets" / "2026.5"
    d.mkdir()
    (d / "manifest.yaml").write_text(
        'version: "2026.5"\nstatus: draft\nvalid_from: 2026-05-01\napplicable_rules: [UCPURR LATEST VERSION]\n',
        encoding="utf-8",
    )
    (d / "invoice.yaml").write_bytes((root / "rulesets" / "2025.9" / "invoice.yaml").read_bytes())
    with pytest.raises(KBLoadError, match="tumpang tindih"):
        load_kb(root)
    # Setelah 2026.1 dibatasi sampai 2026-04-30, keduanya bisa hidup berdampingan.
    (root / "rulesets" / "2026.1" / "manifest.yaml").write_text(
        'version: "2026.1"\nstatus: draft\nvalid_to: 2026-04-30\n'
        "applicable_rules: [UCP LATEST VERSION, UCPURR LATEST VERSION]\n",
        encoding="utf-8",
    )
    snap = load_kb(root)
    assert snap.select_rule_set(date(2026, 4, 30), "UCPURR LATEST VERSION").version == "2026.1"
    assert snap.select_rule_set(date(2026, 5, 1), "UCPURR LATEST VERSION").version == "2026.5"
