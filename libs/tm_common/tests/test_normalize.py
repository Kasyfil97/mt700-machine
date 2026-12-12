from datetime import date
from decimal import Decimal

import pytest

from tm_common.calculator import evaluate
from tm_common.kb.refs import citation_refs
from tm_common.normalize import parse_date, parse_number, party_similar, port_info, tolerance_from_39a

MD = {
    "company_suffix": {"CO LTD": {"variants": ["CO.,LTD"]}},
    "port_alias": {"SHANGHAI": {"country": "CN", "aliases": ["SHANGHAI PORT"]},
                   "TANJUNG EMAS SEMARANG": {"country": "ID", "aliases": ["TANJUNG EMAS", "SEMARANG"]}},
    "country_alias": {"ID": {"aliases": ["INDONESIA", "INDONESIAN"]}},
}


@pytest.mark.parametrize(("text", "expected"), [
    ("USD26,117.00", "26117.00"), ("26.117,00", "26117.00"), ("13,0", "13.0"), ("1,234,567", "1234567"),
    ("4560PCS", "4560"), ("176.466M3", "176.466"), ("USD 1.234.567,89", "1234567.89"), ("tanpa angka", None),
])
def test_parse_number(text, expected):
    assert parse_number(text) == (Decimal(expected) if expected else None)


@pytest.mark.parametrize("text", ["SEPTEMBER 17, 2026", "17-Sep-2026", "260917", "2026-09-17", "17/09/2026", "SEP. 17TH, 2026", "SEP.17.2026", "Sep-17-2026"])
def test_parse_date(text):
    assert parse_date(text) == date(2026, 9, 17)


def test_party_similarity_ignores_legal_form():
    assert party_similar("PT. FORTUNE FOREST", "FORTUNE FOREST, PT", MD) == 1.0
    assert party_similar("JIASHAN NEW TIANMA WOOD CO.,LTD", "JIASHAN NEW TIANMA WOOD", MD) == 1.0
    assert party_similar("ABC TRADING", "XYZ LOGISTICS", MD) < 0.6


def test_port_info():
    assert port_info("TANJUNG EMAS, SEMARANG, INDONESIA", MD) == ("TANJUNG EMAS SEMARANG", "ID")
    assert port_info("ANY INDONESIAN PORT", MD) == (None, "ID")
    assert port_info("SHANGHAI PORT,CHINA", MD)[0] == "SHANGHAI"


def test_tolerance_and_refs():
    assert tolerance_from_39a("10/10") == (Decimal("0.10"), Decimal("0.10"))
    assert tolerance_from_39a(None) is None
    assert citation_refs("UCP 600 art. 18(a)(i); ISBP 745 C2") == ["UCP600-18", "ISBP745-C2"]


def test_calculator_is_safe():
    assert evaluate("26117 * 1.1") == pytest.approx(28728.7)
    assert evaluate("round(176.466 * 148, 2)") == pytest.approx(26116.97)
    with pytest.raises(ValueError):
        evaluate("__import__('os').system('x')")
