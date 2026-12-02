"""Normalisasi nilai field SWIFT."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from lc_service.swift import (
    FLAG_NORMALISASI_GAGAL,
    Amount,
    Expiry,
    NormalizationError,
    PresentationPeriod,
    SequenceOfTotal,
    SwiftField,
    Tolerance,
    normalize_field,
    parse_amount,
    parse_expiry,
    parse_presentation_period,
    parse_sequence,
    parse_swift_date,
    parse_tolerance,
)


def make(tag: str, *lines: str) -> SwiftField:
    return SwiftField(tag=tag, name="Synthetic", lines=lines, order=0)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("260910", dt.date(2026, 9, 10)), ("261231", dt.date(2026, 12, 31)), ("991231", dt.date(1999, 12, 31))],
)
def test_swift_date(text: str, expected: dt.date) -> None:
    assert parse_swift_date(text) == expected


@pytest.mark.parametrize("text", ["2609", "261340", "260230", "ABCDEF", ""])
def test_invalid_swift_date(text: str) -> None:
    with pytest.raises(NormalizationError):
        parse_swift_date(text)


@pytest.mark.parametrize(
    ("text", "currency", "value"),
    [
        ("USD26117,", "USD", Decimal("26117.00")),
        ("USD70767,62", "USD", Decimal("70767.62")),
        ("CNY2940000,00", "CNY", Decimal("2940000.00")),
        ("EUR10,5", "EUR", Decimal("10.50")),
        ("JPY1000", "JPY", Decimal("1000.00")),
        ("USD 1000,125", "USD", Decimal("1000.125")),
    ],
)
def test_amount_with_comma_decimal(text: str, currency: str, value: Decimal) -> None:
    amount = parse_amount(text)
    assert amount == Amount(currency=currency, value=value)
    assert str(amount.value) == str(value)


@pytest.mark.parametrize("text", ["26117,00", "USD", "USD1.000,00", "US26117,"])
def test_invalid_amount(text: str) -> None:
    with pytest.raises(NormalizationError):
        parse_amount(text)


def test_amount_dot_separator_only_when_configured() -> None:
    with pytest.raises(NormalizationError):
        parse_amount("USD10.50")
    assert parse_amount("USD10.50", decimal_separator=".").value == Decimal("10.50")


@pytest.mark.parametrize(
    ("text", "place"),
    [
        ("261105INDONESIA", "INDONESIA"),
        ("261105 IN YOUR COUNTRY", "IN YOUR COUNTRY"),
        ("261105AT NEGO BANK\nCOUNTER", "AT NEGO BANK COUNTER"),
        ("261105", ""),
    ],
)
def test_expiry_date_and_place(text: str, place: str) -> None:
    assert parse_expiry(text) == Expiry(date=dt.date(2026, 11, 5), place=place)


def test_invalid_expiry() -> None:
    with pytest.raises(NormalizationError):
        parse_expiry("INDONESIA 261105")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("10/10", Tolerance(10, 10)),
        ("02/02", Tolerance(2, 2)),
        ("5/0", Tolerance(5, 0)),
        ("Tolerance 1: 5\nTolerance 2: 3", Tolerance(5, 3)),
    ],
)
def test_tolerance(text: str, expected: Tolerance) -> None:
    assert parse_tolerance(text) == expected


@pytest.mark.parametrize("text", ["10", "ABOUT 10 PCT", "Tolerance 1: 5"])
def test_invalid_tolerance(text: str) -> None:
    with pytest.raises(NormalizationError):
        parse_tolerance(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("21/TRANSPORT DOCUMENTS ISSUANCE DATE", PresentationPeriod(21, "TRANSPORT DOCUMENTS ISSUANCE DATE")),
        ("15", PresentationPeriod(15, None)),
        ("21/DAYS AFTER\nSHIPMENT DATE", PresentationPeriod(21, "DAYS AFTER SHIPMENT DATE")),
        ("21/", PresentationPeriod(21, None)),
    ],
)
def test_presentation_period(text: str, expected: PresentationPeriod) -> None:
    assert parse_presentation_period(text) == expected


def test_sequence() -> None:
    assert parse_sequence("1/2") == SequenceOfTotal(1, 2)
    for bad in ("3/2", "0/1", "1-2"):
        with pytest.raises(NormalizationError):
            parse_sequence(bad)


@pytest.mark.parametrize(
    ("field", "kind", "value"),
    [
        (make("31C", "260910"), "tanggal", dt.date(2026, 9, 10)),
        (make("44C", "261015"), "tanggal", dt.date(2026, 10, 15)),
        (make("30", "261001"), "tanggal", dt.date(2026, 10, 1)),
        (make("32B", "USD26117,"), "jumlah", Amount("USD", Decimal("26117.00"))),
        (make("33B", "USD500,"), "jumlah", Amount("USD", Decimal("500.00"))),
        (make("31D", "261105INDONESIA"), "kedaluwarsa", Expiry(dt.date(2026, 11, 5), "INDONESIA")),
        (make("39A", "10/10"), "toleransi", Tolerance(10, 10)),
        (make("48", "21/TRANSPORT DOCUMENTS ISSUANCE DATE"), "periode_presentasi",
         PresentationPeriod(21, "TRANSPORT DOCUMENTS ISSUANCE DATE")),
        (make("27", "1/2"), "urutan", SequenceOfTotal(1, 2)),
        (make("26E", "3"), "bilangan", 3),
        (make("71D", "ALL CHARGES", "FOR BENEFICIARY"), "teks", "ALL CHARGES\nFOR BENEFICIARY"),
    ],
)
def test_normalize_field_dispatch_keeps_raw(field: SwiftField, kind: str, value: object) -> None:
    normalized = normalize_field(field)
    assert normalized.kind == kind
    assert normalized.value == value
    assert normalized.raw == field.raw
    assert FLAG_NORMALISASI_GAGAL not in normalized.flags


def test_normalize_failure_becomes_flag_not_exception() -> None:
    normalized = normalize_field(make("32B", "ABOUT USD 1000"))
    assert normalized.value is None
    assert normalized.kind == "jumlah"
    assert normalized.raw == "ABOUT USD 1000"
    assert FLAG_NORMALISASI_GAGAL in normalized.flags


def test_normalization_error_does_not_echo_input() -> None:
    with pytest.raises(NormalizationError) as info:
        parse_amount("SECRET-VALUE-123")
    assert "SECRET" not in str(info.value)
