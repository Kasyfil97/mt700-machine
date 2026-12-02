"""Integrasi U8 pada sampel asli (dilewati jika ``documents/`` tidak ada).

Setiap sampel menghasilkan kontrak yang lolos skema, bertanda tangan, dan terverifikasi sebagai
output parser setelah melewati JSON. Tidak ada teks sampel yang ditulis ke file.
"""

from __future__ import annotations

import hashlib

import pytest

from lc_service.amend import build_candidates
from lc_service.config import HmacKey
from lc_service.contract import (
    STATUS_PARSER_OUTPUT,
    ContractStamps,
    contract_bytes,
    from_candidate_set,
    load_contract,
    sign_contract,
    verify_contract,
)
from lc_service.swift import validate_message_set
from tests.integration.conftest import SAMPLE_PDFS, requires_samples
from tests.unit.amend.fixtures import repo_knowledge

pytestmark = requires_samples

SAMPLE_IDS = sorted(SAMPLE_PDFS) or ["--"]
KEY = HmacKey(kid="integrasi", secret="i" * 48)


@pytest.mark.parametrize("sample_id", SAMPLE_IDS)
def test_sample_contract_signs_and_verifies_as_parser_output(sample_messages, sample_id: str) -> None:
    knowledge = repo_knowledge()
    candidate_set = build_candidates(validate_message_set(sample_messages[sample_id]), knowledge=knowledge)
    digest = hashlib.sha256(SAMPLE_PDFS[sample_id].read_bytes()).hexdigest()
    contract = from_candidate_set(candidate_set, stamps=ContractStamps.from_knowledge(knowledge), input_sha256=digest)
    data = contract_bytes(sign_contract(contract, KEY))

    received = load_contract(data)
    result = verify_contract(received, (KEY,))
    assert result.status == STATUS_PARSER_OUTPUT
    assert contract_bytes(received) == data

    (original,) = candidate_set.candidates
    rebuilt = received.domain_candidate("k0")
    assert rebuilt is not None
    assert rebuilt.fields == original.fields
    assert rebuilt.clauses == original.clauses
    assert (rebuilt.applicant, rebuilt.beneficiary) == (original.applicant, original.beneficiary)
    assert rebuilt.links == original.links
    assert set(rebuilt.flags) == set(original.flags)
