"""Integrasi U6 (AE3) pada sampel asli (dilewati jika ``documents/`` tidak ada).

Jumlah klausul yang diharapkan dihitung dari penomoran/butir asli di PDF sampel (dibaca
examiner); hanya jumlahnya yang di-hardcode, bukan teksnya.
"""

from __future__ import annotations

import pytest

from lc_service.clauses import SegmentedField, segment_merged_field
from lc_service.swift import build_base_lc, validate_message_set
from tests.integration.conftest import SAMPLE_PDFS, requires_samples

pytestmark = requires_samples

SAMPLE_IDS = sorted(SAMPLE_PDFS) or ["--"]

# (jumlah klausul, bernomor asli?) per sampel dan tag
EXPECTED_46A = {
    "01": (7, False),  # butir "+", satu per dokumen
    "05": (9, False),  # tanpa penanda (di MT701)
    "06": (5, True),  # "1." dengan baris "."
    "07": (7, True),  # "1/"
    "08": (7, True),  # "+" di setiap baris, "+N."
}
EXPECTED_47A = {
    "05": (17, False),
    "06": (15, True),
    "07": (24, True),
    "08": (26, True),  # MT700 1–11, MT701 lanjutan 11 + 12–26
}
NEEDS_REVIEW = {("05", "46A"), ("05", "47A"), ("10", "47A")}


@pytest.fixture(scope="module")
def segmented(sample_messages) -> dict[tuple[str, str], SegmentedField]:
    result = {}
    for sid, messages in sample_messages.items():
        base = build_base_lc(validate_message_set(messages))
        for tag in ("45A", "46A", "47A"):
            result[(sid, tag)] = segment_merged_field(base.narrative[tag])
    return result


@pytest.mark.parametrize(("sample_id", "expected"), sorted(EXPECTED_46A.items()))
def test_ae3_46a_clause_count_matches_original_items(segmented, sample_id: str, expected) -> None:
    _check(segmented[(sample_id, "46A")], *expected)


@pytest.mark.parametrize(("sample_id", "expected"), sorted(EXPECTED_47A.items()))
def test_ae3_47a_clause_count_matches_original_items(segmented, sample_id: str, expected) -> None:
    _check(segmented[(sample_id, "47A")], *expected)


def _check(field: SegmentedField, count: int, numbered: bool) -> None:
    assert len(field.clauses) == count
    if numbered:
        assert [c.number for c in field.clauses] == list(range(1, count + 1))
    # tanpa fragmen per baris: tidak ada klausul kosong
    assert all(c.body.strip() for c in field.clauses)


def test_sample_05_unmarked_fields_are_flagged_for_review(segmented) -> None:
    assert segmented[("05", "46A")].needs_review
    assert segmented[("05", "47A")].needs_review


@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
@pytest.mark.parametrize("tag", ["45A", "46A", "47A"])
def test_review_flag_only_where_boundaries_are_uncertain(segmented, sample_id: str, tag: str) -> None:
    assert segmented[(sample_id, tag)].needs_review == ((sample_id, tag) in NEEDS_REVIEW)


@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_clause_ids_are_stable_and_ordered(sample_messages, segmented, sample_id: str) -> None:
    base = build_base_lc(validate_message_set(sample_messages[sample_id]))
    for tag in ("45A", "46A", "47A"):
        again = segment_merged_field(base.narrative[tag])
        first = segmented[(sample_id, tag)]
        assert again == first
        assert [c.id for c in first.clauses] == [f"v0:{tag}:{i}" for i in range(1, len(first.clauses) + 1)]
        # setiap baris isi masuk tepat satu klausul, urutan terjaga
        joined = [line for c in first.clauses for line in c.lines]
        content = [line for line in base.narrative[tag].lines if line.strip() not in {"", ".", "+"}]
        assert [line for line in joined if line.strip() not in {"", ".", "+"}] == content
