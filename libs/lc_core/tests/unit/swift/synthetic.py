"""Teks pesan SWIFT sintetis (meniru bentuk PDF Copy SWIFT BRI setelah pembersihan layout).

Semua nama, alamat, dan nomor di sini fiktif.
"""

from __future__ import annotations

from collections.abc import Iterable

from lc_core.pdf.layout import SwiftMessage
from lc_core.swift import ParsedMessage, parse_message
from tests.tag_catalog import CATALOG

LC_NUMBER = "SYNLC0001"


def block(tag: str, name: str, *values: str) -> list[str]:
    return [f"{tag}: {name}", *values]


def message(type_: str, blocks: Iterable[list[str]], sequence: str | None = None) -> ParsedMessage:
    lines = [line for b in blocks for line in b]
    return parse_message(SwiftMessage(type=type_, sequence=sequence, lines=tuple(lines)), CATALOG)


def mt700(*extra: list[str], total: int = 1, number: str = LC_NUMBER, issue: str = "260910") -> ParsedMessage:
    blocks = [
        block("27", "Sequence of Total", f"1/{total}"),
        block("40A", "Form of Documentary Credit", "IRREVOCABLE"),
        block("20", "Documentary Credit Number", number),
        block("31C", "Date of Issue", issue),
        block("40E", "Applicable Rules", "UCP LATEST VERSION"),
        block("31D", "Date and Place of Expiry", "261105INDONESIA"),
        block("50", "Applicant", "ACME IMPORT CO LTD", "1 SAMPLE ROAD", "SAMPLE CITY"),
        block("59", "Beneficiary", "PT CONTOH EKSPOR", "ADD SEE 47A"),
        block("32B", "Currency Code, Amount", "USD1000,"),
        *extra,
    ]
    return message("MT700", blocks, sequence=f"1/{total}" if total > 1 else None)


def mt701(seq: int, total: int, *extra: list[str], number: str = LC_NUMBER) -> ParsedMessage:
    blocks = [
        block("27", "Sequence of Total", f"{seq}/{total}"),
        block("20", "Documentary Credit Number", number),
        *extra,
    ]
    return message("MT701", blocks, sequence=f"{seq}/{total}")


def mt707(
    number: int = 1,
    *,
    issuing_ref: str = LC_NUMBER,
    sender_ref: str = "SYNAMD0001",
    receiver_ref: str = "NONREF",
    issue: str | None = "260910",
    total: int = 1,
    extra: Iterable[list[str]] = (),
) -> ParsedMessage:
    blocks = [
        block("27", "Sequence of Total", f"1/{total}"),
        block("20", "Sender's Reference", sender_ref),
        block("21", "Receiver's Reference", receiver_ref),
        block("23", "Issuing Bank's Reference", issuing_ref),
    ]
    if issue is not None:
        blocks.append(block("31C", "Date of Issue", issue))
    blocks += [
        block("26E", "Number of Amendment", str(number)),
        block("30", "Date of Amendment", "261001"),
        block("22A", "Purpose of Message", "ISSU"),
        *extra,
    ]
    return message("MT707", blocks, sequence=f"1/{total}" if total > 1 else None)


def mt708(
    number: int = 1, *, seq: int = 2, total: int = 2, issuing_ref: str = LC_NUMBER, sender_ref: str = "SYNAMD0001"
) -> ParsedMessage:
    blocks = [
        block("27", "Sequence of Total", f"{seq}/{total}"),
        block("20", "Sender's Reference", sender_ref),
        block("21", "Receiver's Reference", "NONREF"),
        block("23", "Issuing Bank's Reference", issuing_ref),
        block("26E", "Number of Amendment", str(number)),
        block("30", "Date of Amendment", "261001"),
        block("47B", "Additional Conditions", "/ADD/+SYNTHETIC CONDITION"),
    ]
    return message("MT708", blocks, sequence=f"{seq}/{total}")
