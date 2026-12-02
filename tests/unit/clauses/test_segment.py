"""Pemecahan klausul 45A/46A/47A dengan teks sintetis (meniru konvensi penandaan di sampel)."""

from __future__ import annotations

import pytest

from lc_service.clauses import (
    CONVENTION_BERNOMOR,
    CONVENTION_BERNOMOR_PLUS,
    CONVENTION_BUTIR_PLUS,
    CONVENTION_KOSONG,
    CONVENTION_PEMISAH,
    CONVENTION_PLUS_SETIAP_BARIS,
    CONVENTION_TANPA_PENANDA,
    FLAG_BATAS_HEURISTIK,
    FLAG_KONVENSI_CAMPURAN,
    FLAG_PENOMORAN_TIDAK_BERURUTAN,
    FLAG_TANPA_NOMOR,
    PERLU_REVIEW,
    clause_id,
    segment_field,
    segment_merged_field,
)
from lc_service.swift import MergedField

PLUS_BULLETS = [
    "+SIGNED COMMERCIAL INVOICE IN 3 ORIGINALS AND 3",
    "COPIES INDICATING THIS L/C NO.",
    "+FULL SET OF CLEAN ON BOARD OCEAN BILLS OF LADING MADE OUT TO",
    "ORDER AND BLANK ENDORSED.",
    "+ PACKING LIST IN 3 COPIES",
    "+CERTIFICATE OF ORIGIN IN 1 ORIGINAL",
]

NUMBERED_DOT_SEPARATOR = [
    "1. FULL SET OF CLEAN ON BOARD BILLS OF LADING MADE OUT TO ORDER",
    "AND BLANK ENDORSED, NOTIFY APPLICANT.",
    ".",
    "2. COMMERCIAL INVOICE IN 1 ORIGINAL AND 1 COPY.",
    ".",
    "3. CERTIFICATE OF ORIGIN IN 1 ORIGINAL + 1 COPY (SIGNATURE NOT",
    "REQUIRED)",
    ".",
]

NUMBERED_SLASH = [
    "1/ SIGNED COMMERCIAL INVOICE IN 03 ORIGINALS, SHOWING CONTRACT",
    "NUMBER AND DATE.",
    "2/ FULL SET (3/3) OF ORIGINAL CLEAN ON BOARD BILLS OF LADING",
    "MADE OUT TO ORDER.",
    "3/ CERTIFICATE OF WEIGHT ISSUED BY AN INDEPENDENT SURVEYOR.",
]

PLUS_EVERY_LINE = [
    "+",
    "+1. SIGNED COPY OF COMMERCIAL",
    "+INVOICE IN 1 COPY.",
    "+",
    "+2. COPY OF BILL OF LADING",
    "+MARKED FREIGHT PREPAID.",
    "+",
    "+GRADE A",
    "+STILL PART OF ITEM TWO",
    "+",
    "+3.THIRD ITEM WITHOUT SPACE",
    "+",
]

UNMARKED_DOCUMENTS = [
    "COMMERCIAL INVOICE IN 1",
    "ORIGINAL AND 3 COPIES",
    "PACKING LIST IN 1 ORIGINAL AND 3 COPIES",
    "FULL SET OF MARINE BILL OF LADING CONSIGNED TO THE ORDER OF",
    "SYNTHETIC BANK LTD, 1 SAMPLE STREET, SAMPLE DISTRICT, SAMPLE CITY,",
    "MARKED NOTIFY APPLICANT",
    "CERTIFICATE OF ORIGIN IN 1 ORIGINAL AND 3 COPIES",
    "SIGNED BENEFICIARY CERTIFICATE STATING THAT ONE SET OF DOCUMENTS,",
    "INSPECTION REPORT AND PACKING LIST HAVE BEEN SENT TO APPLICANT.",
]


def test_plus_bullets_one_clause_per_document() -> None:
    result = segment_field(PLUS_BULLETS, tag="46A")
    assert result.convention == CONVENTION_BUTIR_PLUS
    assert [c.ordinal for c in result.clauses] == [1, 2, 3, 4]
    assert [c.marker for c in result.clauses] == ["+"] * 4
    assert result.clauses[0].lines == tuple(PLUS_BULLETS[:2])
    assert result.clauses[0].body == "SIGNED COMMERCIAL INVOICE IN 3 ORIGINALS AND 3\nCOPIES INDICATING THIS L/C NO."
    assert result.clauses[2].body == "PACKING LIST IN 3 COPIES"
    assert result.flags == ()
    assert not result.needs_review


def test_numbered_with_dot_separator_lines() -> None:
    result = segment_field(NUMBERED_DOT_SEPARATOR, tag="46A")
    assert result.convention == CONVENTION_BERNOMOR
    assert [(c.marker, c.number) for c in result.clauses] == [("1.", 1), ("2.", 2), ("3.", 3)]
    # baris pemisah "." tidak ikut ke klausul
    assert all("." not in c.lines for c in result.clauses)
    assert result.clauses[0].body.startswith("FULL SET")
    assert result.flags == ()


def test_quantity_plus_inside_clause_does_not_split() -> None:
    result = segment_field(NUMBERED_DOT_SEPARATOR, tag="46A")
    assert "1 ORIGINAL + 1 COPY" in result.clauses[2].text
    assert len(result.clauses) == 3


def test_quantity_plus_at_line_start_is_not_a_bullet() -> None:
    lines = [
        "+CERTIFICATE OF ORIGIN IN 1 ORIGINAL",
        "+ 1 COPY ISSUED BY CHAMBER OF COMMERCE",
        "+PACKING LIST IN 2 COPIES",
    ]
    result = segment_field(lines, tag="46A")
    assert len(result.clauses) == 2
    assert result.clauses[0].lines == tuple(lines[:2])


def test_numbered_slash_with_fraction_inside() -> None:
    result = segment_field(NUMBERED_SLASH, tag="46A")
    assert result.convention == CONVENTION_BERNOMOR
    assert [c.number for c in result.clauses] == [1, 2, 3]
    assert result.clauses[1].body.startswith("FULL SET (3/3)")


def test_plus_on_every_line_new_item_only_at_number() -> None:
    result = segment_field(PLUS_EVERY_LINE, tag="47A")
    assert result.convention == CONVENTION_BERNOMOR_PLUS
    assert [(c.marker, c.number) for c in result.clauses] == [("+1.", 1), ("+2.", 2), ("+3.", 3)]
    # "+GRADE A" setelah "+" tunggal tetap bagian item 2
    assert "GRADE A" in result.clauses[1].body
    assert result.clauses[1].body.endswith("STILL PART OF ITEM TWO")
    assert result.clauses[2].body == "THIRD ITEM WITHOUT SPACE"
    assert result.flags == ()


def test_plus_on_every_line_without_numbers_splits_at_bare_plus() -> None:
    lines = ["+", "+A) FIRST BLOCK", "+FIRST CONTINUED", "+", "+B) SECOND BLOCK", "+SECOND CONTINUED", "+"]
    result = segment_field(lines, tag="45A")
    assert result.convention == CONVENTION_PLUS_SETIAP_BARIS
    assert [c.body for c in result.clauses] == ["A) FIRST BLOCK\nFIRST CONTINUED", "B) SECOND BLOCK\nSECOND CONTINUED"]


def test_one_line_plus_items_without_separator_are_bullets() -> None:
    lines = ["+ INVOICE IN 3 COPIES", "+ PACKING LIST IN 3 COPIES", "+ CERTIFICATE OF ORIGIN"]
    result = segment_field(lines, tag="46A")
    assert result.convention == CONVENTION_BUTIR_PLUS
    assert len(result.clauses) == 3


def test_plus_with_space_before_number_marker() -> None:
    lines = ["+ 1. FIRST", "CONTINUED", "+ 2. SECOND"]
    result = segment_field(lines, tag="46A")
    assert [(c.marker, c.number, c.body) for c in result.clauses] == [
        ("+ 1.", 1, "FIRST\nCONTINUED"),
        ("+ 2.", 2, "SECOND"),
    ]


def test_out_of_sequence_number_in_continuation_does_not_split() -> None:
    lines = [
        "1. BILL OF LADING NOTIFYING:",
        "SYNTHETIC CEREALS CO., LTD",
        "18/F SAMPLE BUILDING, 210005",
        "2. COMMERCIAL INVOICE",
    ]
    result = segment_field(lines, tag="46A")
    assert [c.number for c in result.clauses] == [1, 2]
    assert "18/F SAMPLE BUILDING, 210005" in result.clauses[0].lines


def test_decimal_numbers_are_not_markers() -> None:
    lines = ["1. AMOUNT AND QUANTITY", "2.00% MORE OR LESS ALLOWED.", "2. ALL DOCUMENTS IN ENGLISH."]
    result = segment_field(lines, tag="47A")
    assert [c.number for c in result.clauses] == [1, 2]
    assert result.clauses[0].lines[1] == "2.00% MORE OR LESS ALLOWED."


def test_plus_sub_bullets_inside_numbered_item_stay_in_item() -> None:
    lines = [
        "1/ PRICE ADJUSTMENT AS FOLLOWS:",
        "+ BY CALORIFIC VALUE",
        "+ BY ASH CONTENT",
        "2/ PARTIAL DRAWING NOT ALLOWED.",
    ]
    result = segment_field(lines, tag="47A")
    assert len(result.clauses) == 2
    assert result.clauses[0].lines == tuple(lines[:3])
    assert result.flags == ()


def test_mixed_conventions_are_flagged_for_review() -> None:
    lines = [
        "+DISCREPANCY FEE USD 50 FOR BENEFICIARY.",
        "1. ALL DOCUMENTS IN ENGLISH.",
        ".",
        "2. THIRD PARTY DOCUMENTS ACCEPTABLE.",
        ".",
        "+INSTRUCTIONS TO THE NEGOTIATING BANK:",
        "SEND DOCUMENTS IN ONE LOT.",
    ]
    result = segment_field(lines, tag="47A")
    assert [c.number for c in result.clauses] == [None, 1, 2, None]
    assert FLAG_KONVENSI_CAMPURAN in result.flags
    assert result.needs_review
    assert FLAG_TANPA_NOMOR in result.clauses[0].flags
    assert PERLU_REVIEW in result.clauses[3].flags
    assert PERLU_REVIEW not in result.clauses[1].flags


def test_unmarked_lines_before_bullets_are_flagged() -> None:
    result = segment_field(["SOME HEADING", "+FIRST", "+SECOND"], tag="47A")
    assert len(result.clauses) == 3
    assert FLAG_KONVENSI_CAMPURAN in result.flags and result.needs_review


def test_skipped_numbering_after_separator_is_flagged() -> None:
    lines = ["1. FIRST", ".", "2. SECOND", ".", "4. FOURTH"]
    result = segment_field(lines, tag="47A")
    assert [c.number for c in result.clauses] == [1, 2, 4]
    assert FLAG_PENOMORAN_TIDAK_BERURUTAN in result.flags
    assert result.needs_review


def test_unmarked_documents_use_structural_signals_and_are_flagged() -> None:
    result = segment_field(UNMARKED_DOCUMENTS, tag="46A")
    assert result.convention == CONVENTION_TANPA_PENANDA
    assert [c.lines[0] for c in result.clauses] == [
        "COMMERCIAL INVOICE IN 1",
        "PACKING LIST IN 1 ORIGINAL AND 3 COPIES",
        "FULL SET OF MARINE BILL OF LADING CONSIGNED TO THE ORDER OF",
        "CERTIFICATE OF ORIGIN IN 1 ORIGINAL AND 3 COPIES",
        "SIGNED BENEFICIARY CERTIFICATE STATING THAT ONE SET OF DOCUMENTS,",
    ]
    # "INSPECTION REPORT AND PACKING LIST ..." setelah koma adalah lanjutan, bukan dokumen baru
    assert len(result.clauses[-1].lines) == 2
    assert FLAG_BATAS_HEURISTIK in result.flags
    assert result.needs_review


def test_unmarked_conditions_split_at_sentence_end_and_short_lines() -> None:
    lines = [
        "INSURANCE EFFECTED BY BUYER",
        "ALL DOCUMENTS MUST BE ISSUED IN ENGLISH.",
        "DOCUMENTS ISSUED BEFORE THE ISSUANCE DATE OF THIS CREDIT ARE NOT",
        "ACCEPTABLE.",
        "NOTWITHSTANDING FIELD 48 PERIOD FOR PRESENTATION IN DAYS HEREIN",
        "DOCUMENTS MUST BE PRESENTED WITHIN THE VALIDITY OF THE CREDIT.",
    ]
    result = segment_field(lines, tag="47A")
    assert [len(c.lines) for c in result.clauses] == [1, 1, 2, 2]
    assert result.needs_review


def test_unmarked_goods_description_is_one_clause_without_review() -> None:
    lines = ["SYNTHETIC GOODS GRADE A", "QUANTITY: 100 MT", "UNIT PRICE: USD 10/MT"]
    result = segment_field(lines, tag="45A")
    assert result.convention == CONVENTION_TANPA_PENANDA
    assert len(result.clauses) == 1
    assert result.flags == ()


def test_heuristic_can_be_forced() -> None:
    lines = ["SHORT LINE ONE.", "SHORT LINE TWO."]
    assert len(segment_field(lines, tag="45A", heuristic=True).clauses) == 2
    assert len(segment_field(lines, tag="47A", heuristic=False).clauses) == 1


def test_separator_blocks_without_markers() -> None:
    lines = ["12,000 MT SYNTHETIC OIL", ".", "LOT A - 2000MT", "LOT B - 3000MT", ".", "PACKING: IN BULK", "."]
    result = segment_field(lines, tag="45A")
    assert result.convention == CONVENTION_PEMISAH
    assert [len(c.lines) for c in result.clauses] == [1, 2, 1]
    assert result.flags == ()


def test_single_unmarked_line_is_not_flagged() -> None:
    result = segment_field(["ALL DOCUMENTS MUST BE IN ENGLISH."], tag="47A")
    assert len(result.clauses) == 1
    assert result.flags == ()


@pytest.mark.parametrize("lines", [[], ["", "."], ["+"]])
def test_empty_field(lines: list[str]) -> None:
    result = segment_field(lines, tag="46A")
    assert result.convention == CONVENTION_KOSONG
    assert result.clauses == ()


def test_clause_ids_follow_source_tag_ordinal_and_are_stable() -> None:
    first = segment_field(NUMBERED_DOT_SEPARATOR, tag="46A")
    second = segment_field(list(NUMBERED_DOT_SEPARATOR), tag="46A")
    assert [c.id for c in first.clauses] == ["v0:46A:1", "v0:46A:2", "v0:46A:3"]
    assert first == second
    amended = segment_field(NUMBERED_DOT_SEPARATOR, tag="46B", source="am2")
    assert [c.id for c in amended.clauses] == ["am2:46B:1", "am2:46B:2", "am2:46B:3"]
    assert all(c.source == "am2" and c.tag == "46B" for c in amended.clauses)
    assert clause_id("am2", "47B", 4) == "am2:47B:4"


def test_line_origins_follow_clause_across_mt700_mt701_boundary() -> None:
    merged = MergedField(
        tag="47A",
        lines=("+", "+1. FIRST", "+", "+2. SECOND STARTS", "+SECOND CONTINUES IN MT701", "+", "+3. THIRD"),
        line_origins=(1, 1, 1, 1, 2, 2, 2),
    )
    result = segment_merged_field(merged)
    assert [c.origins for c in result.clauses] == [(1,), (1, 2), (2,)]
    assert result.clauses[1].body == "SECOND STARTS\nSECOND CONTINUES IN MT701"


def test_line_origins_must_align() -> None:
    with pytest.raises(ValueError):
        segment_field(["A", "B"], tag="47A", line_origins=[1])


def test_repr_does_not_leak_clause_text() -> None:
    result = segment_field(["+SECRET CLAUSE TEXT"], tag="47A")
    assert "SECRET" not in repr(result)
