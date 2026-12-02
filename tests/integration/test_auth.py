"""Autentikasi Entra ID v2 dan otorisasi app role per alur (U12, origin R39)."""

from __future__ import annotations

import json
import logging
import time

import pytest
from fastapi.testclient import TestClient

from lc_service.audit import AUDIT_LOGGER_NAME
from lc_service.config import ConfigError, Settings
from lc_service.security import (
    ROLE_ADMIN,
    ROLE_GABUNGAN,
    ROLE_TAHAP1,
    ROLE_TAHAP2,
    EntraTokenValidator,
)
from lc_service.security import auth as auth_module
from tests.integration.api_support import (
    AUDIENCE,
    CLIENT_AZP,
    OTHER_AZP,
    TENANT_ID,
    StubJwks,
    auth_env,
    bearer,
    local_env,
    make_token,
    other_rsa_key,
    v1_claims,
    v2_claims,
)

RELOAD = "/v1/admin/kb/reload"


def _audit_records(caplog: pytest.LogCaptureFixture) -> list[dict]:
    out = []
    for record in caplog.records:
        if record.name == AUDIT_LOGGER_NAME:
            message = record.getMessage()
            assert message.startswith("audit ")
            out.append(json.loads(message[len("audit ") :]))
    return out


def _problem(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["code"] == code
    assert body["trace_id"] == resp.headers["X-Trace-ID"]
    return body


@pytest.fixture
def client(make_app):
    with TestClient(make_app()) as c:
        yield c


def test_valid_v2_token_with_role_is_accepted(client: TestClient, make_app) -> None:
    resp = client.post(RELOAD, headers=bearer(ROLE_ADMIN))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "dimuat_ulang"


def test_jwks_fetch_runs_outside_the_event_loop(make_app) -> None:
    jwks = StubJwks()
    with TestClient(make_app(jwks=jwks)) as c:
        assert c.post(RELOAD, headers=bearer(ROLE_ADMIN)).status_code == 200
    assert jwks.calls == 1 and jwks.ran_in_event_loop == [False]


def test_missing_token_is_401(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=AUDIT_LOGGER_NAME)
    resp = client.post(RELOAD)
    _problem(resp, 401, "token_tidak_ada")
    assert resp.headers["WWW-Authenticate"] == "Bearer"
    (record,) = _audit_records(caplog)
    assert record["event"] == "autentikasi_gagal" and record["alasan"] == "token_tidak_ada"


def test_garbage_token_is_401(client: TestClient) -> None:
    resp = client.post(RELOAD, headers={"Authorization": "Bearer bukan.sebuah.jwt"})
    _problem(resp, 401, "token_tidak_valid")
    assert resp.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


@pytest.mark.parametrize(
    ("path", "granted"),
    [
        ("/v1/tahap1", ROLE_TAHAP2),
        ("/v1/tahap2", ROLE_TAHAP1),
        ("/v1/gabungan", ROLE_TAHAP1),
        (RELOAD, ROLE_GABUNGAN),
    ],
)
def test_wrong_role_is_403_and_audited(
    client: TestClient, caplog: pytest.LogCaptureFixture, path: str, granted: str
) -> None:
    caplog.set_level(logging.INFO, logger=AUDIT_LOGGER_NAME)
    headers = bearer(granted)
    resp = client.post(path, headers=headers)
    _problem(resp, 403, "peran_tidak_dimiliki")
    (record,) = _audit_records(caplog)
    assert record["event"] == "otorisasi_gagal"
    assert record["alasan"] == "peran_tidak_dimiliki"
    assert record["azp"] == CLIENT_AZP and record["roles"] == [granted]
    assert record["path"] == path and record["trace_id"] == resp.headers["X-Trace-ID"]
    token = headers["Authorization"].split()[1]
    assert all(token not in r.getMessage() for r in caplog.records)


def test_tahap1_and_tahap2_roles_do_not_grant_gabungan(client: TestClient) -> None:
    resp = client.post("/v1/gabungan", headers=bearer([ROLE_TAHAP1, ROLE_TAHAP2]))
    _problem(resp, 403, "peran_tidak_dimiliki")


def test_caller_not_in_allowlist_is_403(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=AUDIT_LOGGER_NAME)
    resp = client.post(RELOAD, headers=bearer(ROLE_ADMIN, azp=OTHER_AZP))
    _problem(resp, 403, "pemanggil_tidak_diizinkan")
    (record,) = _audit_records(caplog)
    assert record["azp"] == OTHER_AZP


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"aud": "api://aplikasi-lain"}, "audience_tidak_valid"),
        ({"iss": "https://login.microsoftonline.com/11111111-1111-4111-8111-111111111111/v2.0"}, "issuer_tidak_valid"),
        ({"tid": "11111111-1111-4111-8111-111111111111"}, "issuer_tidak_valid"),
        ({"exp": int(time.time()) - 3600}, "token_kedaluwarsa"),
        ({"nbf": int(time.time()) + 3600}, "token_belum_berlaku"),
        ({"nbf": None}, "klaim_wajib_tidak_ada"),
        ({"iat": None}, "klaim_wajib_tidak_ada"),
        ({"idtyp": None}, "bukan_token_aplikasi"),
        ({"idtyp": "user"}, "bukan_token_aplikasi"),
    ],
)
def test_invalid_claims_are_401(client: TestClient, caplog: pytest.LogCaptureFixture, overrides, code) -> None:
    caplog.set_level(logging.INFO, logger=AUDIT_LOGGER_NAME)
    resp = client.post(RELOAD, headers=bearer(ROLE_ADMIN, **overrides))
    _problem(resp, 401, code)
    (record,) = _audit_records(caplog)
    assert record["alasan"] == code and record["azp"] == CLIENT_AZP and record["klaim_terverifikasi"] is False


def test_v1_token_is_rejected_with_clear_code(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=AUDIT_LOGGER_NAME)
    resp = client.post(RELOAD, headers={"Authorization": f"Bearer {make_token(v1_claims([ROLE_ADMIN]))}"})
    body = _problem(resp, 401, "token_v1_tidak_didukung")
    assert "v2" in body["detail"]
    (record,) = _audit_records(caplog)
    assert record["appid"] == CLIENT_AZP and record["azp"] is None


def test_token_signed_by_unknown_key_is_rejected(client: TestClient) -> None:
    token = make_token(v2_claims([ROLE_ADMIN]), key=other_rsa_key())
    _problem(client.post(RELOAD, headers={"Authorization": f"Bearer {token}"}), 401, "token_tidak_valid")


def test_unknown_kid_is_rejected(client: TestClient) -> None:
    token = make_token(v2_claims([ROLE_ADMIN]), kid="kid-lain")
    _problem(client.post(RELOAD, headers={"Authorization": f"Bearer {token}"}), 401, "kunci_tanda_tangan_tidak_dikenal")


def test_symmetric_algorithm_is_rejected(client: TestClient) -> None:
    token = make_token(v2_claims([ROLE_ADMIN]), alg="HS256")
    _problem(client.post(RELOAD, headers={"Authorization": f"Bearer {token}"}), 401, "token_tidak_valid")


def test_jwks_unavailable_fails_closed(make_app) -> None:
    jwks = StubJwks(unavailable=True)
    with TestClient(make_app(jwks=jwks)) as c:
        resp = c.post(RELOAD, headers=bearer(ROLE_ADMIN))
    _problem(resp, 401, "jwks_tidak_tersedia")


def test_default_validator_uses_cached_v2_jwks_of_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    created: dict = {}
    stub = StubJwks()

    def fake_client(uri: str, **kwargs):
        created.update(uri=uri, **kwargs)
        return stub

    monkeypatch.setattr(auth_module, "PyJWKClient", fake_client)
    validator = EntraTokenValidator.from_settings(Settings.from_env(auth_env()))
    assert validator is not None and validator.jwks_client is stub
    assert created["uri"] == f"https://login.microsoftonline.com/{TENANT_ID}/discovery/v2.0/keys"
    assert created["cache_keys"] is True and created["cache_jwk_set"] is True
    assert validator.issuer == f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"
    assert validator.audience == AUDIENCE


def test_auth_disabled_uses_local_principal(make_app) -> None:
    with TestClient(make_app(local_env())) as c:
        resp = c.post(RELOAD)
    assert resp.status_code == 200


def test_auth_disabled_is_refused_outside_local() -> None:
    with pytest.raises(ConfigError):
        Settings.from_env(auth_env(LC_AUTH_DISABLED="true"))


def test_local_without_entra_config_fails_closed(make_app) -> None:
    env = local_env(LC_AUTH_DISABLED="false")
    with TestClient(make_app(env)) as c:
        resp = c.post(RELOAD, headers=bearer(ROLE_ADMIN))
    _problem(resp, 503, "autentikasi_tidak_dikonfigurasi")
