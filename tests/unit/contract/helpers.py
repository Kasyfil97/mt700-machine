"""Pembangun kontrak sintetis dan simulasi koreksi manual untuk test U8."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from lc_service.amend import CandidateSet, build_candidates
from lc_service.config import HmacKey
from lc_service.contract import (
    KOREKSI_MANUAL,
    ContractStamps,
    EffectiveLcContract,
    contract_json,
    from_candidate_set,
    parse_koreksi_path,
    sign_contract,
)
from tests.unit.amend.fixtures import amendment, bundle, repo_knowledge

INPUT_SHA256 = "ab" * 32
CURRENT_KEY = HmacKey(kid="kunci-2026-12", secret="c" * 48)
PREVIOUS_KEY = HmacKey(kid="kunci-2026-06", secret="p" * 48)
OTHER_KEY = HmacKey(kid="kunci-lain", secret="o" * 48)
EDITOR = "analis@bank.example"
TIMESTAMP = "2026-12-02T09:30:00+07:00"


def candidate_set(*names: str, statuses: Mapping[int, str] | None = None) -> CandidateSet:
    """Kandidat dari MT700 sintetis + MT707 ``mt707/<name>.txt`` bernomor 1..n."""
    return build_candidates(
        bundle(*(amendment(name, n) for n, name in enumerate(names, start=1))),
        statuses,
        knowledge=repo_knowledge(),
    )


def stamps() -> ContractStamps:
    return ContractStamps.from_knowledge(repo_knowledge())


def unsigned_contract(*names: str, statuses: Mapping[int, str] | None = None) -> EffectiveLcContract:
    return from_candidate_set(candidate_set(*names, statuses=statuses), stamps=stamps(), input_sha256=INPUT_SHA256)


def signed_json(*names: str, key: HmacKey = CURRENT_KEY, statuses: Mapping[int, str] | None = None) -> dict[str, Any]:
    """Kontrak bertanda tangan dalam bentuk JSON (dict), seperti yang diterima Tahap 2."""
    return contract_json(sign_contract(unsigned_contract(*names, statuses=statuses), key))


def get(data: Any, pointer: tuple[str | int, ...]) -> Any:
    for token in pointer:
        data = data[token]
    return data


def put(data: Any, pointer: tuple[str | int, ...], value: Any) -> None:
    get(data, pointer[:-1])[pointer[-1]] = value


def index_of(data: Mapping[str, Any], candidate: int, collection: str, key: str, value: str) -> int:
    items = data["candidates"][candidate][collection]
    return next(i for i, item in enumerate(items) if item[key] == value)


def correct(
    data: dict[str, Any], path: str, new_value: Any, *, mark_provenance: bool = True, record: bool = True
) -> dict[str, Any]:
    """Koreksi seperti yang dilakukan alat pengedit: catat nilai semula, ganti nilai, tandai
    provenance pemilik dengan ``koreksi_manual``. Mengembalikan salinan baru."""
    data = copy.deepcopy(data)
    owner_pointer, value_pointer = parse_koreksi_path(path)
    original = copy.deepcopy(get(data, value_pointer))
    put(data, value_pointer, new_value)
    owner = get(data, owner_pointer)
    if mark_provenance and KOREKSI_MANUAL not in owner["provenance"]:
        owner["provenance"].append(KOREKSI_MANUAL)
    if record:
        data.setdefault("koreksi_manual", []).append(
            {"path": path, "editor": EDITOR, "timestamp": TIMESTAMP, "original": original}
        )
    return data
