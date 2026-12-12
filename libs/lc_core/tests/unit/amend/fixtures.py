"""Pemuat fixture teks MT700/MT707 sintetis (``tests/fixtures/synthetic/``).

Teks dilewatkan ke pembersih layout dan parser SWIFT yang sama dengan jalur PDF, tanpa PDF.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

from lc_core.kb import ExtractionKnowledge, load_kb
from lc_core.pdf import parse_layout
from lc_core.swift import MessageBundle, ParsedMessage, parse_messages, validate_message_set
from tests.tag_catalog import CATALOG

SYNTHETIC_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "synthetic"
REPO_KB_DIR = Path(__file__).resolve().parents[5] / "knowledge_base"
BASE_MT700 = "mt700/base.txt"

_NUMBER_RE = re.compile(r"(^26E: Number of Amendment\n)\d+$", re.MULTILINE)


def load_text(name: str, *, number: int | None = None) -> str:
    text = (SYNTHETIC_DIR / name).read_text(encoding="utf-8")
    if number is not None:
        text = _NUMBER_RE.sub(rf"\g<1>{number}", text)
    return text


def load_messages(name: str, *, number: int | None = None) -> tuple[ParsedMessage, ...]:
    return parse_messages(parse_layout([load_text(name, number=number)]).messages, CATALOG)


def amendment(name: str, number: int = 1) -> tuple[ParsedMessage, ...]:
    """Pesan MT707 (+MT708) dari ``mt707/<name>.txt`` dengan 26E = ``number``."""
    return load_messages(f"mt707/{name}.txt", number=number)


def bundle(*amendments: tuple[ParsedMessage, ...], mt700: str = BASE_MT700) -> MessageBundle:
    messages = [*load_messages(mt700)]
    for messages_of_amendment in amendments:
        messages.extend(messages_of_amendment)
    return validate_message_set(messages)


@cache
def repo_knowledge() -> ExtractionKnowledge:
    return load_kb(REPO_KB_DIR).extraction
