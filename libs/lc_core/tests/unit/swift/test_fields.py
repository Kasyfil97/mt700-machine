"""Parser field SWIFT dengan teks sintetis."""

from __future__ import annotations

from lc_core.swift import (
    FLAG_NILAI_KOSONG,
    FLAG_TAG_TIDAK_DIKENAL,
    is_known_tag,
    match_field_start,
    name_keys,
    parse_fields,
)
from tests.tag_catalog import CATALOG

KEYS = name_keys(CATALOG)


def test_heading_starts_field_and_following_lines_are_value() -> None:
    parsed = parse_fields(
        [
            "20: Documentary Credit Number",
            "SYNLC0001",
            "50: Applicant",
            "ACME IMPORT CO LTD",
            "1 SAMPLE ROAD",
            "",
            "SAMPLE CITY",
            "",
        ],
        "MT700", CATALOG,
    )
    assert [(f.tag, f.name) for f in parsed.fields] == [("20", "Documentary Credit Number"), ("50", "Applicant")]
    assert parsed.fields[0].raw == "SYNLC0001"
    # struktur baris dipertahankan, baris kosong di tengah tetap, di akhir dibuang
    assert parsed.fields[1].lines == ("ACME IMPORT CO LTD", "1 SAMPLE ROAD", "", "SAMPLE CITY")
    assert [f.order for f in parsed.fields] == [0, 1]
    assert parsed.leading_lines == ()


def test_value_line_that_looks_like_a_tag_does_not_start_a_field() -> None:
    parsed = parse_fields(
        ["47A: Additional Conditions", "+DOCUMENTS MUST SHOW:", "20: COPIES OF INVOICE", "+NEXT"], "MT700", CATALOG
    )
    assert len(parsed.fields) == 1
    assert parsed.fields[0].lines == ("+DOCUMENTS MUST SHOW:", "20: COPIES OF INVOICE", "+NEXT")


def test_uppercase_heading_with_official_name_is_still_a_field() -> None:
    assert match_field_start("46A: DOCUMENTS REQUIRED", KEYS) == ("46A", "DOCUMENTS REQUIRED")
    assert match_field_start("46A: DOCUMENTS FOR PRESENTATION", KEYS) is None


def test_unknown_tag_is_kept_and_flagged_without_failing() -> None:
    parsed = parse_fields(["20: Documentary Credit Number", "X", "99Z: Mystery Field", "SOMETHING"], "MT700", CATALOG)
    assert [f.tag for f in parsed.fields] == ["20", "99Z"]
    assert parsed.fields[1].raw == "SOMETHING"
    assert FLAG_TAG_TIDAK_DIKENAL in parsed.fields[1].flags
    assert FLAG_TAG_TIDAK_DIKENAL not in parsed.fields[0].flags


def test_tag_known_elsewhere_is_unknown_for_this_message_type() -> None:
    # 26E milik MT707, bukan MT700
    parsed = parse_fields(["26E: Number of Amendment", "1"], "MT700", CATALOG)
    assert FLAG_TAG_TIDAK_DIKENAL in parsed.fields[0].flags
    assert is_known_tag(CATALOG, "MT707", "26E")


def test_repeated_tags_are_recorded_in_order() -> None:
    parsed = parse_fields(
        ["47A: Additional Conditions", "+FIRST", "71D: Charges", "ALL", "47A: Additional Conditions", "+SECOND"],
        "MT700", CATALOG,
    )
    assert [(f.tag, f.raw, f.order) for f in parsed.fields] == [
        ("47A", "+FIRST", 0),
        ("71D", "ALL", 1),
        ("47A", "+SECOND", 2),
    ]


def test_empty_value_is_flagged_and_lines_before_first_field_are_reported() -> None:
    parsed = parse_fields(["stray metadata", "49: Confirmation Instructions"], "MT700", CATALOG)
    assert parsed.leading_lines == ("stray metadata",)
    assert parsed.fields[0].lines == ()
    assert FLAG_NILAI_KOSONG in parsed.fields[0].flags


def test_sr2026_party_tags_are_known() -> None:
    for tag in ("50N", "50S", "50T", "50P", "50R", "59N", "59S", "59T", "59P", "59R"):
        assert is_known_tag(CATALOG, "MT700", tag)
        assert is_known_tag(CATALOG, "MT707", tag)


def test_catalog_from_knowledge_base_drives_recognition() -> None:
    # nama resmi dan tag dikenal berasal dari katalog yang diberikan, bukan dari kode
    custom = {"MT700": {"20": "Documentary Credit Number", "99Z": "Mystery Field"}}
    parsed = parse_fields(["99Z: MYSTERY FIELD", "X", "46A: DOCUMENTS REQUIRED", "Y"], "MT700", custom)
    assert [f.tag for f in parsed.fields] == ["99Z"]
    assert FLAG_TAG_TIDAK_DIKENAL not in parsed.fields[0].flags
    assert parsed.fields[0].lines == ("X", "46A: DOCUMENTS REQUIRED", "Y")
