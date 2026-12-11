"""Normalisasi sitasi (``UCP 600 art. 18(a)(i); ISBP 745 C2``) menjadi kunci pasal."""

from __future__ import annotations

import re

_UCP = re.compile(r"UCP\s*600[^;]*", re.IGNORECASE)
_UCP_NUM = re.compile(r"(?:art(?:icle|\.)?\s*|,\s*|dan\s+|and\s+)(\d{1,2})\b", re.IGNORECASE)
_ISBP = re.compile(r"ISBP\s*(\d{3})?([^;]*)", re.IGNORECASE)
_ISBP_PARA = re.compile(r"\b([A-Q]{1,2}\d{1,3})\b")


def citation_refs(citation: str | None, isbp_default: str = "745") -> list[str]:
    """Daftar kunci pasal unik, mis. ``["UCP600-18", "ISBP745-C2"]``."""
    if not citation:
        return []
    refs: list[str] = []
    for part in re.split(r";", citation):
        for m in _UCP.finditer(part):
            for num in _UCP_NUM.findall(m.group(0)):
                refs.append(f"UCP600-{int(num)}")
        for m in _ISBP.finditer(part):
            pub = m.group(1) or isbp_default
            for para in _ISBP_PARA.findall(m.group(2)):
                refs.append(f"ISBP{pub}-{para.upper()}")
    seen: set[str] = set()
    return [r for r in refs if not (r in seen or seen.add(r))]
