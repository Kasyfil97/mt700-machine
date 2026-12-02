"""Pembangun kontrak sintetis untuk test builder requirement (U11).

Semua teks klausul dan nilai di sini sintetis (bukan teks sampel nasabah).
"""

from __future__ import annotations

from functools import cache

from lc_service.contract import (
    AmountField,
    AmountValue,
    ContractCandidate,
    ContractClause,
    ContractFlag,
    ContractIdentity,
    ContractLink,
    ContractParty,
    DateField,
    EffectiveLcContract,
    PartyData,
    TextField,
    VerificationResult,
)
from lc_service.kb import KBSnapshot, load_kb
from lc_service.llm import FakeClassifier
from lc_service.requirements import RequirementsResult, run_stage2
from tests.unit.amend.fixtures import REPO_KB_DIR
from tests.unit.contract.helpers import INPUT_SHA256, stamps
from tests.unit.mapping.helpers import session

VERIFIED = VerificationResult(status="parser_output", kid="kunci-2026-12")
UNVERIFIED = VerificationResult(status="belum_terverifikasi", reason="tanpa_tanda_tangan")


@cache
def snapshot() -> KBSnapshot:
    return load_kb(REPO_KB_DIR)


def text_field(tag: str, value: str, *, provenance: tuple[str, ...] = ("v0",), flags: tuple[str, ...] = ()) -> TextField:
    return TextField(tag=tag, name=f"Field {tag}", kind="teks", raw=value, value=value, provenance=provenance, flags=flags)


def date_field(tag: str, value: str, *, provenance: tuple[str, ...] = ("v0",)) -> DateField:
    return DateField(tag=tag, name=f"Field {tag}", kind="tanggal", raw=value, value=value, provenance=provenance)


def amount_field(
    currency: str = "USD", value: str = "1000", *, provenance: tuple[str, ...] = ("v0",), flags: tuple[str, ...] = ()
) -> AmountField:
    return AmountField(
        tag="32B",
        name="Currency Code, Amount",
        kind="jumlah",
        raw=f"{currency}{value},",
        value=AmountValue(currency=currency, value=value),
        provenance=provenance,
        flags=flags,
    )


def party(
    role: str, name: str, *, provenance: tuple[str, ...] = ("v0",), flags: tuple[str, ...] = ()
) -> ContractParty:
    return ContractParty(
        party=PartyData(
            role=role,  # type: ignore[arg-type]
            format="lama",
            name=name,
            address_lines=("1 SYNTHETIC ROAD",),
            source_tags=("50",) if role == "applicant" else ("59",),
        ),
        provenance=provenance,
        flags=flags,
    )


def full_candidate(
    *clauses: ContractClause,
    fields: tuple[object, ...] | None = None,
    links: tuple[ContractLink, ...] = (),
    flags: tuple[ContractFlag, ...] = (),
    candidate_id: str = "k0",
) -> ContractCandidate:
    """Kandidat dengan field dan pihak lengkap (tanpa flag review) plus klausul yang diberikan."""
    if fields is None:
        fields = (
            text_field("20", "SYNLC0001"),
            amount_field(),
            text_field("43P", "NOT ALLOWED"),
            text_field("43T", "ALLOWED"),
            text_field("44E", "ANY SYNTHETIC PORT"),
            text_field("44F", "OTHER SYNTHETIC PORT"),
            date_field("44C", "2026-10-20"),
        )
    return ContractCandidate(
        id=candidate_id,
        label="v0",
        pending_applied=0,
        status="aktif",
        fields=fields,  # type: ignore[arg-type]
        applicant=party("applicant", "SYNTHETIC BUYER LTD"),
        beneficiary=party("beneficiary", "PT SINTETIS"),
        clauses=clauses,
        links=links,
        flags=flags,
    )


def contract_of(
    *candidates: ContractCandidate,
    date_of_issue: str | None = "2026-09-10",
    applicable_rules: str | None = "UCP LATEST VERSION",
    flags: tuple[ContractFlag, ...] = (),
) -> EffectiveLcContract:
    return EffectiveLcContract(
        schema_version="effective_lc/1",
        identity=ContractIdentity(
            number="SYNLC0001",
            date_of_issue=date_of_issue,
            date_of_issue_raw=None,
            applicable_rules=applicable_rules,
        ),
        input_sha256=INPUT_SHA256,
        stamps=stamps(),
        flags=flags,
        candidates=candidates,
    )


def build(
    contract: EffectiveLcContract,
    verification: VerificationResult = VERIFIED,
    fake: FakeClassifier | None = None,
) -> RequirementsResult:
    """Tahap 2 dengan classifier palsu (default: selalu ``TIDAK_TAHU``)."""
    return run_stage2(contract, verification, snapshot(), session(fake or FakeClassifier()))
