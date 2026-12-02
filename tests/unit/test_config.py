from __future__ import annotations

import pytest
from pydantic import ValidationError

from lc_service.config import EPHEMERAL_HMAC_KEY_ID, ConfigError, Settings
from lc_service.main import create_app

KEY_A = "a" * 40
KEY_B = "b" * 40

PROD_ENV = {
    "LC_ENVIRONMENT": "production",
    "LC_HMAC_KEY_ID": "2026-12",
    "LC_HMAC_KEY": KEY_A,
    "LC_ENTRA_TENANT_ID": "00000000-0000-0000-0000-000000000001",
    "LC_ENTRA_AUDIENCE": "api://lc-service",
    "LC_ENTRA_ALLOWED_AZP": "app-1, app-2,,",
}


def test_defaults_and_parsing_from_env() -> None:
    s = Settings.from_env(
        {**PROD_ENV, "LC_MAX_PENDING_AMENDMENTS": "3", "LC_PARSE_TIMEOUT_SECONDS": "12.5", "LC_KB_DIR": "kb"}
    )
    assert s.environment == "production"
    assert not s.is_local
    assert s.auth_disabled is False
    assert s.max_pending_amendments == 3
    assert s.parse_timeout_seconds == 12.5
    assert str(s.kb_dir) == "kb"
    assert s.entra_allowed_azp == ("app-1", "app-2")
    assert s.hmac_current_key is not None and s.hmac_current_key.kid == "2026-12"
    assert s.hmac_current_key.secret.get_secret_value() == KEY_A
    assert [k.kid for k in s.hmac_keys] == ["2026-12"]


def test_secret_not_in_repr() -> None:
    s = Settings.from_env(PROD_ENV)
    assert KEY_A not in repr(s)
    assert KEY_A not in str(s.model_dump())


def test_previous_hmac_key_for_rotation() -> None:
    s = Settings.from_env({**PROD_ENV, "LC_HMAC_PREVIOUS_KEY_ID": "2026-06", "LC_HMAC_PREVIOUS_KEY": KEY_B})
    assert [k.kid for k in s.hmac_keys] == ["2026-12", "2026-06"]


@pytest.mark.parametrize("env", ["production", "staging", "dev", "LOCALX"])
def test_auth_disabled_refused_outside_local(env: str) -> None:
    with pytest.raises(ConfigError, match="LC_AUTH_DISABLED"):
        Settings.from_env({**PROD_ENV, "LC_ENVIRONMENT": env, "LC_AUTH_DISABLED": "true"})


def test_auth_disabled_refused_when_environment_unset() -> None:
    # Default environment adalah production, bukan local.
    with pytest.raises(ConfigError, match="LC_AUTH_DISABLED"):
        Settings.from_env({"LC_AUTH_DISABLED": "1", "LC_HMAC_KEY_ID": "x", "LC_HMAC_KEY": KEY_A})


def test_auth_disabled_refused_on_direct_construction() -> None:
    with pytest.raises(ValidationError):
        Settings(environment="production", auth_disabled=True)


def test_app_refuses_to_start_when_auth_disabled_outside_local(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {**PROD_ENV, "LC_AUTH_DISABLED": "true"}.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ConfigError, match="LC_AUTH_DISABLED"):
        create_app()


def test_auth_disabled_allowed_in_local(local_env: dict[str, str]) -> None:
    s = Settings.from_env(local_env)
    assert s.auth_disabled and s.is_local


def test_environment_is_case_insensitive(local_env: dict[str, str]) -> None:
    assert Settings.from_env({**local_env, "LC_ENVIRONMENT": "LOCAL"}).is_local


@pytest.mark.parametrize("missing", ["LC_ENTRA_TENANT_ID", "LC_ENTRA_AUDIENCE", "LC_ENTRA_ALLOWED_AZP"])
def test_entra_config_required_outside_local(missing: str) -> None:
    env = {k: v for k, v in PROD_ENV.items() if k != missing}
    with pytest.raises(ConfigError, match=missing):
        Settings.from_env(env)


def test_hmac_key_required_outside_local() -> None:
    env = {k: v for k, v in PROD_ENV.items() if not k.startswith("LC_HMAC")}
    with pytest.raises(ConfigError, match="LC_HMAC_KEY"):
        Settings.from_env(env)


def test_local_without_hmac_key_uses_ephemeral_key() -> None:
    s = Settings.from_env({"LC_ENVIRONMENT": "local"})
    assert s.hmac_current_key is not None
    assert s.hmac_current_key.kid == EPHEMERAL_HMAC_KEY_ID
    other = Settings.from_env({"LC_ENVIRONMENT": "local"})
    assert other.hmac_current_key is not None
    assert other.hmac_current_key.secret.get_secret_value() != s.hmac_current_key.secret.get_secret_value()


def test_hmac_kid_without_key_rejected() -> None:
    with pytest.raises(ConfigError, match="harus diisi bersama"):
        Settings.from_env({"LC_ENVIRONMENT": "local", "LC_HMAC_KEY_ID": "x"})


def test_short_hmac_key_rejected_without_leaking_it() -> None:
    with pytest.raises(ConfigError) as info:
        Settings.from_env({**PROD_ENV, "LC_HMAC_KEY": "pendek-rahasia"})
    assert "pendek-rahasia" not in str(info.value)
    assert "minimal" in str(info.value)


def test_same_kid_for_current_and_previous_rejected() -> None:
    with pytest.raises(ConfigError, match="kid"):
        Settings.from_env({**PROD_ENV, "LC_HMAC_PREVIOUS_KEY_ID": "2026-12", "LC_HMAC_PREVIOUS_KEY": KEY_B})


def test_previous_key_without_current_rejected() -> None:
    with pytest.raises(ConfigError, match="LC_HMAC_PREVIOUS_KEY"):
        Settings.from_env(
            {"LC_ENVIRONMENT": "local", "LC_HMAC_PREVIOUS_KEY_ID": "old", "LC_HMAC_PREVIOUS_KEY": KEY_B}
        )


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("LC_AUTH_DISABLED", "maybe"),
        ("LC_MAX_FILES", "banyak"),
        ("LC_MAX_FILES", "0"),
        ("LC_MAX_PENDING_AMENDMENTS", "-1"),
        ("LC_LLM_CONFIDENCE_THRESHOLD", "1.5"),
    ],
)
def test_invalid_values_rejected(var: str, value: str) -> None:
    with pytest.raises(ConfigError):
        Settings.from_env({**PROD_ENV, var: value})


def test_file_limit_cannot_exceed_total_limit() -> None:
    with pytest.raises(ConfigError, match="LC_MAX_FILE_BYTES"):
        Settings.from_env({**PROD_ENV, "LC_MAX_FILE_BYTES": "100", "LC_MAX_TOTAL_BYTES": "10"})


def test_llm_call_timeout_cannot_exceed_budget() -> None:
    with pytest.raises(ConfigError, match="LLM"):
        Settings.from_env({**PROD_ENV, "LC_LLM_CALL_TIMEOUT_SECONDS": "90", "LC_LLM_TOTAL_BUDGET_SECONDS": "60"})


def test_settings_are_frozen() -> None:
    s = Settings.from_env(PROD_ENV)
    with pytest.raises(ValidationError):
        s.max_files = 1  # type: ignore[misc]
