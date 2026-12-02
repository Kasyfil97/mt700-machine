"""Penerapan klausul 47A ke dokumen (U10). Teks klausul sintetis."""

from __future__ import annotations

import asyncio

import pytest

from lc_service.llm import FakeClassifier
from lc_service.mapping import (
    PROMPT_47A,
    SEMUA_DOKUMEN,
    TIDAK_DIDUKUNG,
    amap_candidate,
    labels_47a,
    map_candidate,
)
from tests.unit.mapping.helpers import candidate, cond, doc, knowledge, link, reply, session

LABELS_47A = (
    "INVOICE",
    "BILL_OF_LADING",
    "CERTIFICATE_OF_ORIGIN",
    "SEMUA_DOKUMEN",
    "TIDAK_DIDUKUNG",
    "TIDAK_TAHU",
)


def _only(result):
    (assignment,) = result.additional_conditions
    (status,) = result.statuses
    assert status.clause_id == assignment.clause_id
    assert status.status == assignment.status
    return assignment, status


def test_labels_47a_align_with_prompt() -> None:
    kn = knowledge()
    assert labels_47a(kn) == LABELS_47A
    system = kn.prompts.get(PROMPT_47A).system
    for label in LABELS_47A:
        assert label in system


def test_ae13_documents_issued_clause_applies_to_all_without_llm() -> None:
    fake = FakeClassifier()
    body = "DOCUMENTS ISSUED EARLIER THAN L/C ISSUING DATE ARE NOT\nACCEPTABLE."
    cand = candidate(
        doc(1, "SIGNED COMMERCIAL INVOICE IN 3 COPIES"),
        doc(2, "FULL SET OF CLEAN ON BOARD OCEAN BILLS OF LADING MADE OUT TO ORDER"),
        doc(3, "CERTIFICATE OF ORIGIN IN 1 ORIGINAL"),
        cond(1, body),
    )
    result = map_candidate(cand, knowledge(), session(fake))

    assert fake.call_count == 0
    assignment = result.assignment("v0:47A:1")
    assert assignment.all_documents and assignment.targets == ()
    assert (assignment.status, assignment.source, assignment.reason) == ("diterapkan", "rule", "pola_semua_dokumen")
    assert assignment.pattern_ids == ("documents_issued",)
    assert not assignment.perlu_review
    for code in ("INVOICE", "BILL_OF_LADING", "CERTIFICATE_OF_ORIGIN"):
        assert result.conditions_for(code) == (assignment,)


def test_document_pattern_targets_named_document_only() -> None:
    fake = FakeClassifier()
    result = map_candidate(candidate(cond(1, "SHORT FORM/BLANK BACK B/L IS NOT ACCEPTABLE.")), knowledge(), session(fake))
    assignment, status = _only(result)
    assert assignment.targets == ("BILL_OF_LADING",)
    assert not assignment.all_documents
    assert (status.status, status.source) == ("diterapkan", "rule")
    assert result.conditions_for("INVOICE") == ()
    assert fake.call_count == 0


def test_clause_naming_two_documents_applies_to_each() -> None:
    body = "BILL OF LADING AND SIGNED COMMERCIAL INVOICE MUST INDICATE CREDIT NUMBER."
    assignment, _ = _only(map_candidate(candidate(cond(1, body)), knowledge(), session(FakeClassifier())))
    assert assignment.targets == ("INVOICE", "BILL_OF_LADING")


def test_all_documents_pattern_wins_over_document_mention() -> None:
    body = "THIRD PARTY DOCUMENTS ARE ACCEPTABLE EXCEPT COMMERCIAL INVOICE."
    assignment, _ = _only(map_candidate(candidate(cond(1, body)), knowledge(), session(FakeClassifier())))
    assert assignment.all_documents
    assert assignment.mentioned_types == ("INVOICE",)


@pytest.mark.parametrize(
    "body", ["TANKER/CHARTER PARTY B/L ACCEPTABLE.", "CHARTER PARTY OR TANKER BILL OF LADING ACCEPTABLE."]
)
def test_charter_party_bl_acceptable_is_recorded_as_unsupported(body: str) -> None:
    fake = FakeClassifier()
    result = map_candidate(candidate(cond(1, body)), knowledge(), session(fake))
    assignment, status = _only(result)
    assert (status.status, status.source, status.reason) == ("tidak_berlaku", "rule", "pola_tidak_didukung")
    assert assignment.targets == () and not assignment.all_documents
    (entry,) = result.unsupported
    assert (entry.tag, entry.document_types, entry.source) == ("47A", ("BL_CHARTER_PARTY",), "rule")
    assert fake.call_count == 0


def test_charter_party_bl_not_acceptable_applies_to_bl() -> None:
    result = map_candidate(
        candidate(cond(1, "CHARTER PARTY B/L IS NOT ACCEPTABLE.")), knowledge(), session(FakeClassifier())
    )
    assignment, _ = _only(result)
    assert assignment.targets == ("BILL_OF_LADING",)
    assert result.unsupported == ()


def test_party_continuation_is_not_applied_to_documents() -> None:
    clause = cond(1, "BENEFICIARY'S ADDRESS:\nJALAN CONTOH 1, KOTA CONTOH")
    fake = FakeClassifier()
    result = map_candidate(
        candidate(clause, links=[link(clause.id, "59", "alamat_beneficiary")]), knowledge(), session(fake)
    )
    assignment, status = _only(result)
    assert (status.status, status.source, status.reason) == ("tidak_berlaku", "rule", "lanjutan_pihak")
    assert assignment.pattern_ids == ("alamat_beneficiary",)
    assert fake.call_count == 0


def test_non_party_link_still_goes_to_classifier() -> None:
    clause = cond(1, "5PCT MORE OR LESS IN QUANTITY AND AMOUNT ALLOWED")
    fake = FakeClassifier([("MORE OR LESS", reply("INVOICE"))])
    result = map_candidate(
        candidate(clause, links=[link(clause.id, "39A", "toleransi_more_or_less")]), knowledge(), session(fake)
    )
    assignment, _ = _only(result)
    assert fake.call_count == 1
    assert (assignment.targets, assignment.source, assignment.perlu_review) == (("INVOICE",), "llm", False)
    assert fake.calls[0].request.labels == LABELS_47A
    assert fake.calls[0].request.prompt.prompt_id == PROMPT_47A


def test_unclassified_clause_is_attached_to_all_documents_with_review() -> None:
    fake = FakeClassifier()  # TIDAK_TAHU
    assignment, status = _only(
        map_candidate(candidate(cond(1, "SATURDAY IS NOT A BANKING DAY.")), knowledge(), session(fake))
    )
    assert assignment.all_documents
    assert (status.status, status.source, status.reason) == ("perlu_review", "llm", "tidak_terklasifikasi")
    assert assignment.flags == ("perlu_review",)
    assert assignment.classification.label == "TIDAK_TAHU"


@pytest.mark.parametrize(
    ("fake_kwargs", "session_kwargs", "expected_status"),
    [
        ({"unavailable": True}, {}, "tidak_tersedia"),
        ({"fail_with": RuntimeError("AccessDenied")}, {}, "tidak_tersedia"),
        ({}, {"total_budget": 0.0}, "anggaran_habis"),
    ],
)
def test_llm_unavailable_or_budget_exhausted_attaches_to_all(fake_kwargs, session_kwargs, expected_status) -> None:
    fake = FakeClassifier(**fake_kwargs)
    result = map_candidate(
        candidate(cond(1, "SATURDAY IS NOT A BANKING DAY.")), knowledge(), session(fake, **session_kwargs)
    )
    assignment, status = _only(result)
    assert assignment.all_documents and assignment.perlu_review
    assert status.status == "perlu_review"
    assert assignment.classification.status == expected_status


def test_without_session_unclassified_clause_attaches_to_all() -> None:
    assignment, _ = _only(map_candidate(candidate(cond(1, "SATURDAY IS NOT A BANKING DAY.")), knowledge(), None))
    assert assignment.all_documents and assignment.perlu_review
    assert assignment.classification.status == "tidak_tersedia"
    assert assignment.classification.prompt_id == PROMPT_47A


def test_llm_semua_dokumen_applies_to_all_and_is_flagged() -> None:
    fake = FakeClassifier([("LANGUAGE", reply(SEMUA_DOKUMEN))])
    assignment, status = _only(
        map_candidate(candidate(cond(1, "EVERY PAPER IN ENGLISH LANGUAGE.")), knowledge(), session(fake))
    )
    assert assignment.all_documents
    assert (status.status, status.source, status.reason, status.perlu_review) == (
        "perlu_review",
        "llm",
        "llm_semua_dokumen",
        True,
    )


def test_llm_tidak_didukung_is_not_applied_and_is_flagged() -> None:
    fake = FakeClassifier([("FEE", reply(TIDAK_DIDUKUNG))])
    result = map_candidate(candidate(cond(1, "A HANDLING FEE OF USD 50 WILL BE CHARGED.")), knowledge(), session(fake))
    assignment, status = _only(result)
    assert assignment.targets == () and not assignment.all_documents
    assert (status.status, status.source, status.reason) == ("perlu_review", "llm", "llm_tidak_didukung")
    assert result.unsupported == ()
    assert result.conditions_for("INVOICE") == ()


def test_removed_47a_clause_is_excluded() -> None:
    cand = candidate(
        cond(1, "ALL DOCUMENTS MUST BE ISSUED IN ENGLISH.", state="dihapus"),
        cond(2, "FORWARDER'S B/L IS NOT ACCEPTABLE."),
    )
    result = map_candidate(cand, knowledge(), session(FakeClassifier()))
    assert [s.clause_id for s in result.statuses] == ["v0:47A:2"]


def test_async_path_matches_sync_and_classifies_concurrently() -> None:
    cand = candidate(
        doc(1, "SPECIAL PAPER IN 2 COPIES"),
        cond(1, "SATURDAY IS NOT A BANKING DAY."),
        cond(2, "A HANDLING FEE OF USD 50 WILL BE CHARGED."),
        cond(3, "ALL DOCUMENTS MUST BE ISSUED IN ENGLISH."),
    )
    replies = [("FEE", reply(TIDAK_DIDUKUNG)), ("SPECIAL PAPER", reply(TIDAK_DIDUKUNG))]
    sync_fake = FakeClassifier(replies)
    async_fake = FakeClassifier(replies)
    expected = map_candidate(cand, knowledge(), session(sync_fake))
    actual = asyncio.run(amap_candidate(cand, knowledge(), session(async_fake)))
    assert actual == expected
    assert sync_fake.call_count == async_fake.call_count == 3
    assert [s.status for s in actual.statuses] == ["perlu_review", "perlu_review", "perlu_review", "diterapkan"]
