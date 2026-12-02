"""Integrasi U5 pada kesepuluh sampel asli (dilewati jika ``documents/`` tidak ada).

Hanya nilai yang disebut di plan (sampel 01) dan jumlah/struktur yang di-hardcode; teks
sampel tidak ditulis ke file yang di-commit.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from lc_service.clauses import segment_merged_field
from lc_service.swift import Amount, BaseLc, build_base_lc, validate_message_set
from tests.integration.conftest import SAMPLE_PDFS, requires_samples

pytestmark = requires_samples

SAMPLE_IDS = sorted(SAMPLE_PDFS) or ["--"]


@pytest.fixture(scope="module")
def base_lcs(sample_messages) -> dict[str, BaseLc]:
    return {sid: build_base_lc(validate_message_set(messages)) for sid, messages in sample_messages.items()}


@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_all_tags_are_recognized(sample_messages, sample_id: str) -> None:
    for message in sample_messages[sample_id]:
        assert message.unknown_tags == (), f"tag tidak dikenal di {message.type}"
        assert message.leading_lines == ()
        assert message.fields, "pesan tanpa field"


@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_v0_is_built_with_identity_dates_amount_and_parties(base_lcs, sample_id: str) -> None:
    base = base_lcs[sample_id]
    assert base.unknown_tags == ()
    assert base.identity.number
    assert base.identity.date_of_issue is not None
    assert base.identity.applicable_rules in {"UCP LATEST VERSION", "UCPURR LATEST VERSION"}
    for tag in ("27", "31C", "31D", "32B", "44C"):
        normalized = base.get(tag)
        assert normalized is not None and normalized.value is not None, tag
    for tag in ("39A", "48"):
        normalized = base.get(tag)
        if normalized is not None:
            assert normalized.value is not None, tag
    assert base.applicant is not None and base.applicant.format == "lama" and base.applicant.name
    assert base.beneficiary is not None and base.beneficiary.format == "lama" and base.beneficiary.name
    assert {"45A", "46A", "47A"} <= set(base.narrative)


def test_sample_01_normalized_values(base_lcs) -> None:
    base = base_lcs["01"]
    assert base.get("32B").value == Amount("USD", Decimal("26117.00"))  # type: ignore[union-attr]
    assert base.get("31C").value == dt.date(2026, 9, 10)  # type: ignore[union-attr]
    expiry = base.get("31D").value  # type: ignore[union-attr]
    assert expiry.date == dt.date(2026, 11, 5)
    assert expiry.place == "INDONESIA"


def test_sample_03_period_for_presentation_keeps_narrative(base_lcs) -> None:
    period = base_lcs["03"].get("48").value  # type: ignore[union-attr]
    assert period.days == 21
    assert period.narrative


@pytest.mark.parametrize("sample_id", ["05", "08"])
def test_mt700_and_mt701_are_grouped(sample_messages, sample_id: str) -> None:
    bundle = validate_message_set(sample_messages[sample_id])
    assert len(bundle.mt701) == 1
    assert bundle.mt701[0].sequence.number == 2  # type: ignore[union-attr]
    assert bundle.amendments == ()


def test_sample_05_documents_and_conditions_come_only_from_mt701(base_lcs) -> None:
    narrative = base_lcs["05"].narrative
    assert narrative["46A"].origins == (2,)
    assert narrative["47A"].origins == (2,)
    assert narrative["45A"].origins == (1,)


def test_ae4_sample_08_47a_is_mt700_items_then_mt701_items(base_lcs) -> None:
    merged = base_lcs["08"].narrative["47A"]
    assert merged.origins == (1, 2)
    # semua baris MT700 lebih dulu, lalu baris MT701
    first_mt701 = merged.line_origins.index(2)
    assert set(merged.line_origins[:first_mt701]) == {1}
    assert set(merged.line_origins[first_mt701:]) == {2}

    clauses = segment_merged_field(merged).clauses
    assert [c.number for c in clauses] == list(range(1, 27))
    assert all(c.origins == (1,) for c in clauses[:10])
    # klausul 11 terpotong di perbatasan MT700/MT701 dan tersambung utuh
    assert clauses[10].origins == (1, 2)
    # item 12 dan seterusnya berasal dari MT701
    assert all(c.origins == (2,) for c in clauses[11:])
