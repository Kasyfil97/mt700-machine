"""Test pembersihan layout dengan teks sintetis (meniru bentuk PDF Copy SWIFT BRI)."""

from __future__ import annotations

import pytest

from lc_service.pdf import SwiftMessageNotFoundError, clean_page, parse_layout, split_messages

BANK = "PT. BANK RAKYAT INDONESIA (PERSERO), TBK"
BRANCH = "CABANG KC Contoh Sintetis"


def page(*body: str, n: int, total: int, ref: str = "ELC0000000000001ADV001") -> str:
    return "\n".join([BANK, BRANCH, *body, f"{ref} {n}/{total}"])


COVER = (
    "SWIFT INCOMING message details",
    "To : PT CONTOH EKSPORTIR",
    "Our Reference : ELC0000000000001ADV001",
    "Please find enclosed a copy of the following SWIFT message.",
    "Yours faithfully,",
    "PT. Bank Rakyat Indonesia (Persero) Tbk.",
    "Copy of SWIFT message",
)
META = (
    "Received: 26/01/01 10:00",
    "Message type: MT700",
    "From Institution: SYNTBANKXXX",
    "Reference: ELC0000000000001-ADV001",
)


# --- clean_page -------------------------------------------------------------------


def test_clean_page_removes_footer_and_two_header_lines() -> None:
    cleaned = clean_page(page("50: Applicant", "ACME TRADING CO", n=1, total=2))
    assert cleaned.lines == ("50: Applicant", "ACME TRADING CO")
    assert cleaned.footers_removed == 1
    assert cleaned.headers_removed == 2


def test_clean_page_keeps_bank_name_that_is_not_at_top() -> None:
    text = "\n".join([BANK, BRANCH, "57A: Advise Through Bank", BANK, "ELC1ADV001 1/1"])
    assert clean_page(text).lines == ("57A: Advise Through Bank", BANK)


def test_clean_page_branch_line_only_removed_after_bank_line() -> None:
    cleaned = clean_page("CABANG KC Lain\n50: Applicant")
    assert cleaned.lines == ("CABANG KC Lain", "50: Applicant")
    assert cleaned.headers_removed == 0


@pytest.mark.parametrize(
    "line",
    ["ELC0000000000001ADV001 1/3 EXTRA", "REF ELC0000000000001ADV001 1/3", "ELC0000000000001ADV001 1-3"],
)
def test_clean_page_footer_must_match_whole_line(line: str) -> None:
    cleaned = clean_page(f"{BANK}\n{BRANCH}\n{line}")
    assert cleaned.lines == (line,)
    assert cleaned.footers_removed == 0


# --- parse_layout -------------------------------------------------------------------


def test_field_split_by_page_break_is_rejoined_without_bank_header() -> None:
    pages = [
        page(*COVER, *META, "20: Documentary Credit Number", "SYN-1", "50: Applicant", n=1, total=2),
        page("ACME TRADING CO", "1 CONTOH STREET", "59: Beneficiary", "PT CONTOH", n=2, total=2),
    ]
    layout = parse_layout(pages)
    (message,) = layout.messages
    lines = list(message.lines)
    i = lines.index("50: Applicant")
    assert lines[i + 1 : i + 4] == ["ACME TRADING CO", "1 CONTOH STREET", "59: Beneficiary"]
    assert not any(BANK in line or line.startswith("CABANG") for line in lines)
    assert not any("ADV001" in line for line in lines)
    assert layout.footers_removed == (1, 1)
    assert layout.headers_removed == (2, 2)


def test_cover_letter_is_dropped_and_metadata_goes_to_preamble() -> None:
    layout = parse_layout([page(*COVER, *META, "27: Sequence of Total", "1/1", n=1, total=1)])
    assert layout.preamble == META
    assert layout.declared_type == "MT700"
    (message,) = layout.messages
    assert message.type == "MT700"
    assert message.sequence is None
    assert message.lines == ("27: Sequence of Total", "1/1")


def test_single_message_type_comes_from_message_type_line() -> None:
    meta = ("Message type: MT707", "Reference: X")
    layout = parse_layout([page(*COVER, *meta, "20: Sender's Reference", "AM-1", n=1, total=1)])
    assert [m.type for m in layout.messages] == ["MT707"]


def test_separators_split_messages_and_types_come_from_separators() -> None:
    pages = [
        page(*COVER, *META, "----------SWIFT_MT700------1/2------", "27: Sequence of Total", "1/2",
             "46A: Documents Required", "+SIGNED INVOICE", n=1, total=2),
        page("+PACKING LIST", "----------SWIFT_MT701------2/2------", "27: Sequence of Total", "2/2",
             "47A: Additional Conditions", "+ALL DOCUMENTS IN ENGLISH", n=2, total=2),
    ]
    layout = parse_layout(pages)
    assert [(m.type, m.sequence) for m in layout.messages] == [("MT700", "1/2"), ("MT701", "2/2")]
    assert layout.messages[0].lines == (
        "27: Sequence of Total", "1/2", "46A: Documents Required", "+SIGNED INVOICE", "+PACKING LIST",
    )
    assert layout.messages[1].lines == (
        "27: Sequence of Total", "2/2", "47A: Additional Conditions", "+ALL DOCUMENTS IN ENGLISH",
    )
    assert layout.preamble == META


def test_separator_type_wins_over_message_type_line() -> None:
    meta = ("Message type: MT707",)
    pages = [page(*COVER, *meta, "---SWIFT_MT707---1/2---", "20: Ref", "---SWIFT_MT708---2/2---", "20: Ref", n=1, total=1)]
    assert [m.type for m in split_messages(pages)] == ["MT707", "MT708"]


def test_dashed_content_lines_are_not_separators() -> None:
    lines = ("46A: Documents Required", "+------------ ------------ ------------", "+INVOICE")
    (message,) = split_messages([page(*COVER, *META, *lines, n=1, total=1)])
    assert message.lines == lines


def test_without_cover_marker_all_lines_are_kept() -> None:
    (message,) = split_messages([page(*META, "20: Documentary Credit Number", "SYN-1", n=1, total=1)])
    assert message.lines == ("20: Documentary Credit Number", "SYN-1")


def test_missing_message_type_is_rejected() -> None:
    with pytest.raises(SwiftMessageNotFoundError) as exc:
        parse_layout([page(*COVER, "Received: 26/01/01", "20: Documentary Credit Number", "SYN-1", n=1, total=1)])
    assert exc.value.code == "pesan_swift_tidak_ditemukan"
    assert exc.value.status == 422


def test_text_without_fields_is_rejected() -> None:
    with pytest.raises(SwiftMessageNotFoundError):
        parse_layout([page(*COVER, *META, "just some prose", n=1, total=1)])


def test_repr_does_not_leak_lines() -> None:
    layout = parse_layout([page(*COVER, *META, "50: Applicant", "RAHASIA NASABAH", n=1, total=1)])
    assert "RAHASIA" not in repr(layout)
    assert "RAHASIA" not in repr(layout.messages[0])
