"""Pendukung test API (U12): PDF sintetis, token Entra ID v2 tiruan, JWKS stub, dan pembuat app.

Semua teks dan identitas di sini sintetis. Token ditandatangani kunci RSA test dan meniru klaim
access token Entra ID v2 untuk grant client credentials (issuer
``login.microsoftonline.com/{tid}/v2.0``, ``azp``, ``idtyp=app``, ``roles``).
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from jwt.exceptions import PyJWKClientConnectionError, PyJWKClientError

from lc_service.amend import build_candidates
from lc_service.config import Settings
from lc_service.contract import (
    ContractStamps,
    EffectiveLcContract,
    contract_json,
    from_candidate_set,
    sign_with_settings,
)
from lc_service.kb import KBRegistry, KBSnapshot
from lc_service.llm import ClauseClassifier, FakeClassifier
from lc_service.main import create_app
from lc_service.pdf import PdfWorkerPool
from lc_service.security import EntraTokenValidator
from lc_service.swift import parse_messages, validate_message_set
from tests.unit.amend.fixtures import REPO_KB_DIR, load_text
from tests.unit.pdf.pdf_factory import text_pdf

TENANT_ID = "00000000-0000-4000-8000-0000000000aa"
AUDIENCE = "00000000-0000-4000-8000-0000000000bb"
CLIENT_AZP = "00000000-0000-4000-8000-0000000000cc"
OTHER_AZP = "00000000-0000-4000-8000-0000000000dd"
KID = "kunci-test-1"
HMAC_KEY = "h" * 40

BASE_MT700 = "mt700/base.txt"
#: Potongan teks klausul sintetis yang tidak boleh muncul di log.
CLAUSE_SNIPPETS = (
    "SIGNED COMMERCIAL INVOICE",
    "CLEAN ON BOARD OCEAN BILLS",
    "JALAN CONTOH",
    "SYNTHETIC GOODS",
    "ACME IMPORT",
    "PT CONTOH EKSPOR",
)


# --- PDF sintetis -------------------------------------------------------------------


def text_to_pdf(text: str) -> bytes:
    lines = text.splitlines()
    pages = [lines[i : i + 50] for i in range(0, len(lines), 50)]
    return text_pdf(pages)


def mt700_text(*, replace: Mapping[str, str] | None = None) -> str:
    text = load_text(BASE_MT700)
    for old, new in (replace or {}).items():
        assert old in text
        text = text.replace(old, new)
    return text


def mt700_pdf(**kwargs: Any) -> bytes:
    return text_to_pdf(mt700_text(**kwargs))


def mt707_text(name: str = "increase_32b", *, number: int = 1, replace: Mapping[str, str] | None = None) -> str:
    text = load_text(f"mt707/{name}.txt", number=number)
    for old, new in (replace or {}).items():
        assert old in text
        text = text.replace(old, new)
    return text


def mt707_pdf(name: str = "increase_32b", **kwargs: Any) -> bytes:
    return text_to_pdf(mt707_text(name, **kwargs))


def multipart_files(*pdfs: bytes) -> list[tuple[str, tuple[str, bytes, str]]]:
    return [("files", (f"swift-{i}.pdf", data, "application/pdf")) for i, data in enumerate(pdfs)]


def signed_contract(settings: Settings, snapshot: KBSnapshot, *texts: str) -> EffectiveLcContract:
    """Kontrak bertanda tangan langsung dari teks sintetis (tanpa PDF, untuk test Tahap 2)."""
    from lc_service.pdf import parse_layout

    messages = [m for text in (texts or (mt700_text(),)) for m in parse_messages(parse_layout([text]).messages)]
    knowledge = snapshot.extraction
    contract = from_candidate_set(
        build_candidates(validate_message_set(messages), knowledge=knowledge),
        stamps=ContractStamps.from_knowledge(knowledge),
        input_sha256="a" * 64,
    )
    return sign_with_settings(contract, settings)


def signed_contract_json(settings: Settings, snapshot: KBSnapshot, *texts: str) -> dict[str, Any]:
    return contract_json(signed_contract(settings, snapshot, *texts))


# --- token dan JWKS -----------------------------------------------------------------


@cache
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@cache
def other_rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def v2_claims(roles: Sequence[str], **overrides: Any) -> dict[str, Any]:
    """Klaim access token Entra ID v2 (client credentials) persis seperti yang dikeluarkan Entra."""
    now = int(time.time())
    claims: dict[str, Any] = {
        "aud": AUDIENCE,
        "iss": f"https://login.microsoftonline.com/{TENANT_ID}/v2.0",
        "iat": now - 10,
        "nbf": now - 10,
        "exp": now + 3600,
        "aio": "E2ZgYSynthetic==",
        "azp": CLIENT_AZP,
        "azpacr": "1",
        "idtyp": "app",
        "oid": "00000000-0000-4000-8000-0000000000ee",
        "rh": "0.Synthetic.",
        "roles": list(roles),
        "sub": "00000000-0000-4000-8000-0000000000ee",
        "tid": TENANT_ID,
        "uti": uuid.uuid4().hex[:22],
        "ver": "2.0",
    }
    for key, value in overrides.items():
        if value is None:
            claims.pop(key, None)
        else:
            claims[key] = value
    return claims


def v1_claims(roles: Sequence[str]) -> dict[str, Any]:
    """Bentuk access token v1: issuer sts.windows.net, ``appid``, tanpa ``azp``/``idtyp``."""
    now = int(time.time())
    return {
        "aud": f"api://{AUDIENCE}",
        "iss": f"https://sts.windows.net/{TENANT_ID}/",
        "iat": now - 10,
        "nbf": now - 10,
        "exp": now + 3600,
        "appid": CLIENT_AZP,
        "appidacr": "1",
        "idp": f"https://sts.windows.net/{TENANT_ID}/",
        "oid": "00000000-0000-4000-8000-0000000000ee",
        "roles": list(roles),
        "sub": "00000000-0000-4000-8000-0000000000ee",
        "tid": TENANT_ID,
        "ver": "1.0",
    }


def make_token(
    claims: Mapping[str, Any], *, key: rsa.RSAPrivateKey | None = None, kid: str = KID, alg: str = "RS256"
) -> str:
    signing_key: Any = key or rsa_key()
    if alg.startswith("HS"):
        signing_key = "s" * 64
    return jwt.encode(dict(claims), signing_key, algorithm=alg, headers={"kid": kid, "typ": "JWT"})


def bearer(roles: Sequence[str] | str, **overrides: Any) -> dict[str, str]:
    roles = [roles] if isinstance(roles, str) else list(roles)
    return {"Authorization": f"Bearer {make_token(v2_claims(roles, **overrides))}"}


@dataclass
class _SigningKey:
    key: Any


@dataclass
class StubJwks:
    """Pengganti ``PyJWKClient``: kunci per ``kid``, mode tidak tersedia, dan pencatat thread."""

    keys: dict[str, Any] = field(default_factory=lambda: {KID: rsa_key().public_key()})
    unavailable: bool = False
    calls: int = 0
    ran_in_event_loop: list[bool] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def get_signing_key_from_jwt(self, token: str) -> _SigningKey:
        with self._lock:
            self.calls += 1
        try:
            asyncio.get_running_loop()
            self.ran_in_event_loop.append(True)
        except RuntimeError:
            self.ran_in_event_loop.append(False)
        if self.unavailable:
            raise PyJWKClientConnectionError("Fail to fetch data from the url")
        kid = jwt.get_unverified_header(token).get("kid")
        if kid not in self.keys:
            raise PyJWKClientError("Unable to find a signing key that matches")
        return _SigningKey(self.keys[kid])


# --- settings dan app ---------------------------------------------------------------


def auth_env(**overrides: str) -> dict[str, str]:
    env = {
        "LC_ENVIRONMENT": "test",
        "LC_KB_DIR": str(REPO_KB_DIR),
        "LC_HMAC_KEY_ID": "test-1",
        "LC_HMAC_KEY": HMAC_KEY,
        "LC_ENTRA_TENANT_ID": TENANT_ID,
        "LC_ENTRA_AUDIENCE": AUDIENCE,
        "LC_ENTRA_ALLOWED_AZP": CLIENT_AZP,
        "LC_PARSE_TIMEOUT_SECONDS": "60",
    }
    env.update(overrides)
    return env


def local_env(**overrides: str) -> dict[str, str]:
    env = {
        "LC_ENVIRONMENT": "local",
        "LC_AUTH_DISABLED": "true",
        "LC_KB_DIR": str(REPO_KB_DIR),
        "LC_HMAC_KEY_ID": "test-1",
        "LC_HMAC_KEY": HMAC_KEY,
        "LC_PARSE_TIMEOUT_SECONDS": "60",
    }
    env.update(overrides)
    return env


@dataclass
class ApiFactory:
    """Pembuat app untuk test: registry dan pool bersama, JWKS stub, classifier palsu."""

    pool: PdfWorkerPool
    registry: KBRegistry
    jwks: StubJwks = field(default_factory=StubJwks)

    def __call__(
        self,
        env: Mapping[str, str] | None = None,
        *,
        classifier: ClauseClassifier | None = None,
        registry: KBRegistry | None = None,
        jwks: StubJwks | None = None,
    ) -> FastAPI:
        settings = Settings.from_env(dict(env or auth_env()))
        validator = None
        if not settings.auth_disabled and settings.entra_tenant_id:
            validator = EntraTokenValidator(settings, jwks_client=jwks or self.jwks)
        return create_app(
            settings,
            kb_registry=registry or self.registry,
            classifier=classifier or FakeClassifier(),
            pdf_pool=self.pool,
            token_validator=validator,
        )


MakeApp = Callable[..., FastAPI]


def repo_kb_dir() -> Path:
    return REPO_KB_DIR
