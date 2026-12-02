"""U9: session Bedrock dan BedrockClassifier dengan stub boto3/requests (tanpa jaringan)."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Callable
from typing import Any

import pytest
from botocore.config import Config
from botocore.exceptions import ClientError, ReadTimeoutError
from fastapi.testclient import TestClient

from lc_service.config import Settings
from lc_service.kb.models import PromptCatalog, PromptTemplate
from lc_service.llm import (
    TIDAK_TAHU,
    BedrockClassifier,
    BedrockEnv,
    BedrockSession,
    BedrockSetupError,
    ClassificationStatus,
    FakeClassifier,
)
from lc_service.llm.bedrock import message_text
from lc_service.llm.bedrock_session import SESSION_REFRESH_SECONDS, build_client_config, strip_reasoning
from lc_service.main import create_app
from tests.unit.llm.conftest import LABELS_46A, FakeClock

SECRET = "super-secret-value"
TOKEN = "eyJhbGciOi.entra-access-token.sig"
BRIDGE_ARN = "arn:aws:iam::111111111111:role/bridge"
TARGET_ARN = "arn:aws:iam::222222222222:role/target"


def _env(**overrides: str | None) -> BedrockEnv:
    values: dict[str, Any] = {
        "region": "ap-southeast-3",
        "model_id": "openai.gpt-oss-120b-1:0",
        "tenant_id": "tenant-id",
        "client_id": "client-id",
        "client_secret": SECRET,
        "bridge_role_arn": BRIDGE_ARN,
        "target_role_arn": TARGET_ARN,
    }
    values.update(overrides)
    return BedrockEnv(**values)


def _creds(prefix: str) -> dict[str, str]:
    return {"AccessKeyId": f"{prefix}-AK", "SecretAccessKey": f"{prefix}-SK", "SessionToken": f"{prefix}-ST"}


def _client_error(code: str, message: str = "denied") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "InvokeModel")


class StubResponse:
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


class StubRuntime:
    def __init__(self, owner: StubBoto3) -> None:
        self.owner = owner

    def invoke_model(self, **kwargs: Any) -> dict[str, Any]:
        self.owner.invocations.append(kwargs)
        reply = self.owner.replies.pop(0) if self.owner.replies else '{"label": "INVOICE", "keyakinan": 0.9}'
        if isinstance(reply, BaseException):
            raise reply
        body = {"choices": [{"message": {"role": "assistant", "content": reply}}]}
        return {"body": io.BytesIO(json.dumps(body).encode())}


class StubSTS:
    def __init__(self, owner: StubBoto3) -> None:
        self.owner = owner

    def assume_role_with_web_identity(self, **kwargs: Any) -> dict[str, Any]:
        self.owner.sts_calls.append(("web_identity", kwargs))
        if self.owner.bridge_error is not None:
            raise self.owner.bridge_error
        return {"Credentials": _creds("bridge")}

    def assume_role(self, **kwargs: Any) -> dict[str, Any]:
        self.owner.sts_calls.append(("assume_role", kwargs))
        return {"Credentials": _creds(f"target{len(self.owner.sessions) + 1}")}


class StubBotoSession:
    def __init__(self, owner: StubBoto3, kwargs: dict[str, Any]) -> None:
        self.owner = owner
        self.kwargs = kwargs

    def client(self, service: str, **kwargs: Any) -> StubRuntime:
        self.owner.clients.append((service, kwargs))
        return StubRuntime(self.owner)


class StubBoto3:
    """Pengganti modul ``boto3``: mencatat semua client yang dibuat beserta Config-nya."""

    def __init__(self) -> None:
        self.clients: list[tuple[str, dict[str, Any]]] = []
        self.sessions: list[StubBotoSession] = []
        self.sts_calls: list[tuple[str, dict[str, Any]]] = []
        self.invocations: list[dict[str, Any]] = []
        self.replies: list[str | BaseException] = []
        self.bridge_error: BaseException | None = None

    def client(self, service: str, **kwargs: Any) -> StubSTS:
        self.clients.append((service, kwargs))
        assert service == "sts"
        return StubSTS(self)

    def Session(self, **kwargs: Any) -> StubBotoSession:  # noqa: N802 - meniru boto3.Session
        session = StubBotoSession(self, kwargs)
        self.sessions.append(session)
        return session


class StubPost:
    def __init__(self, status_code: int = 200, payload: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.status_code = status_code
        self.payload = payload if payload is not None else {"access_token": TOKEN}

    def __call__(self, *args: Any, **kwargs: Any) -> StubResponse:
        self.calls.append((args, kwargs))
        return StubResponse(self.status_code, self.payload)


def _session(stub: StubBoto3, post: StubPost | None = None, clock: FakeClock | None = None, **env: Any) -> BedrockSession:
    return BedrockSession(
        _env(**env),
        call_timeout=7.5,
        boto3_module=stub,
        http_post=post or StubPost(),
        clock=clock or FakeClock(),
    )


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Gagal keras jika ada yang mencoba requests/boto3 sungguhan."""
    attempts: list[str] = []

    def forbid(name: str) -> Callable[..., Any]:
        def _raise(*args: Any, **kwargs: Any) -> Any:
            attempts.append(name)
            raise AssertionError(f"akses jaringan tidak boleh terjadi: {name}")

        return _raise

    import boto3
    import requests

    monkeypatch.setattr(requests, "post", forbid("requests.post"))
    monkeypatch.setattr(boto3, "client", forbid("boto3.client"))
    monkeypatch.setattr(boto3, "Session", forbid("boto3.Session"))
    return attempts


@pytest.fixture
def template(prompts: PromptCatalog) -> PromptTemplate:
    t = prompts.get("klasifikasi_46a")
    assert t is not None
    return t


# --------------------------------------------------------------------------- BedrockSession


def test_client_config_timeouts_and_no_retries() -> None:
    config = build_client_config(7.5)
    assert isinstance(config, Config)
    assert config.connect_timeout == 7.5
    assert config.read_timeout == 7.5
    assert config.retries == {"max_attempts": 1, "mode": "standard"}


def test_setup_builds_all_clients_with_expected_config() -> None:
    stub, post = StubBoto3(), StubPost()
    session = _session(stub, post)
    assert not session.ready
    assert stub.clients == [] and post.calls == []  # konstruktor tanpa jaringan

    session.setup()

    services = [service for service, _ in stub.clients]
    assert services == ["sts", "sts", "bedrock-runtime"]
    for _, kwargs in stub.clients:
        config = kwargs["config"]
        assert isinstance(config, Config)
        assert config.connect_timeout == 7.5
        assert config.read_timeout == 7.5
        assert config.retries == {"max_attempts": 1, "mode": "standard"}
        assert kwargs["region_name"] == "ap-southeast-3"
    # Target role di-assume memakai kredensial bridge.
    assert stub.clients[1][1]["aws_session_token"] == "bridge-ST"
    assert stub.sessions[0].kwargs["aws_session_token"] == "target1-ST"
    # Request token Entra punya timeout dan memakai client credentials.
    (_, kwargs), = post.calls
    assert kwargs["timeout"] == (7.5, 7.5)
    assert kwargs["data"]["grant_type"] == "client_credentials"
    assert kwargs["data"]["scope"] == "client-id/.default"
    web_identity = stub.sts_calls[0][1]
    assert web_identity["RoleArn"] == BRIDGE_ARN
    assert web_identity["WebIdentityToken"] == TOKEN
    assert stub.sts_calls[1][1]["RoleArn"] == TARGET_ARN
    assert session.ready and session.generation == 1


def test_invoke_sends_openai_style_body() -> None:
    stub = StubBoto3()
    stub.replies = ["hello"]
    session = _session(stub)
    message = session.invoke([{"role": "user", "content": "x"}], max_tokens=99, temperature=0.0)

    assert message["content"] == "hello"
    (call,) = stub.invocations
    assert call["modelId"] == "openai.gpt-oss-120b-1:0"
    assert call["contentType"] == call["accept"] == "application/json"
    assert json.loads(call["body"]) == {"messages": [{"role": "user", "content": "x"}], "max_tokens": 99, "temperature": 0.0}


def test_credentials_refreshed_after_refresh_window() -> None:
    stub, clock = StubBoto3(), FakeClock()
    session = _session(stub, clock=clock)
    session.invoke([], max_tokens=10)
    session.invoke([], max_tokens=10)
    assert session.generation == 1
    clock.advance(SESSION_REFRESH_SECONDS)
    session.invoke([], max_tokens=10)
    assert session.generation == 2
    assert len(stub.sessions) == 2


def test_expired_credentials_mid_call_reauth_once_and_retry() -> None:
    stub = StubBoto3()
    stub.replies = [_client_error("ExpiredTokenException", "The security token included in the request is expired"), "ok"]
    session = _session(stub)
    message = session.invoke([], max_tokens=10)
    assert message["content"] == "ok"
    assert session.generation == 2
    assert len(stub.invocations) == 2


def test_non_expiry_error_is_raised_without_reauth() -> None:
    stub = StubBoto3()
    stub.replies = [_client_error("AccessDeniedException")]
    session = _session(stub)
    with pytest.raises(ClientError):
        session.invoke([], max_tokens=10)
    assert session.generation == 1


def test_missing_env_names_variables_without_values() -> None:
    stub = StubBoto3()
    session = _session(stub, client_secret=None, target_role_arn=None)
    with pytest.raises(BedrockSetupError) as excinfo:
        session.setup()
    message = str(excinfo.value)
    assert "AZURE_CLIENT_SECRET" in message and "AWS_ROLE_ARN_TARGET" in message
    assert BRIDGE_ARN not in message
    assert stub.clients == []


def test_env_read_from_environment_mapping() -> None:
    env = BedrockEnv.from_environ(
        {
            "AZURE_TENANT_ID": "t",
            "AZURE_CLIENT_ID": "c",
            "AZURE_CLIENT_SECRET": SECRET,
            "AWS_ROLE_ARN_BRIDGE": BRIDGE_ARN,
            "AWS_ROLE_ARN_TARGET": TARGET_ARN,
        }
    )
    assert env.missing() == []
    assert env.region == "ap-southeast-3"
    assert env.model_id == "openai.gpt-oss-120b-1:0"
    assert SECRET not in repr(env) and BRIDGE_ARN not in repr(env)


def test_entra_rejection_raises_setup_error_without_secrets() -> None:
    stub = StubBoto3()
    post = StubPost(401, {"error": "invalid_client", "error_description": f"bad secret {SECRET}"})
    with pytest.raises(BedrockSetupError) as excinfo:
        _session(stub, post).setup()
    assert "invalid_client" in str(excinfo.value)
    assert SECRET not in str(excinfo.value)


def test_bridge_failure_reports_error_code_only() -> None:
    stub = StubBoto3()
    stub.bridge_error = _client_error("AccessDenied", f"not authorized to assume {BRIDGE_ARN}")
    with pytest.raises(BedrockSetupError) as excinfo:
        _session(stub).setup()
    assert "AccessDenied" in str(excinfo.value)
    assert BRIDGE_ARN not in str(excinfo.value)


def test_logs_never_contain_token_secret_or_arn(caplog: pytest.LogCaptureFixture) -> None:
    stub = StubBoto3()
    with caplog.at_level(logging.DEBUG, logger="lc_service"):
        session = _session(stub)
        session.setup()
        session.invoke([{"role": "user", "content": "KLAUSUL RAHASIA"}], max_tokens=10)
    for forbidden in (TOKEN, SECRET, BRIDGE_ARN, TARGET_ARN, "target1-SK", "KLAUSUL RAHASIA"):
        assert forbidden not in caplog.text


def test_strip_reasoning() -> None:
    assert strip_reasoning("<reasoning>a\nb</reasoning>\n{\"x\": 1}") == '{"x": 1}'
    assert strip_reasoning("<REASONING>a</REASONING>ok<reasoning>b</reasoning>") == "ok"
    assert strip_reasoning("jawaban<reasoning>terpotong tanpa penutup") == "jawaban"
    assert strip_reasoning("") == ""


def test_message_text_variants() -> None:
    assert message_text({"content": "abc"}) == "abc"
    assert message_text({"content": [{"type": "text", "text": "a"}, {"type": "x"}, {"text": "b"}]}) == "ab"
    assert message_text({"content": None}) == ""
    assert message_text("bukan dict") == ""


# --------------------------------------------------------------------------- BedrockClassifier


def _classifier(stub: StubBoto3, clock: FakeClock | None = None, **kwargs: Any) -> BedrockClassifier:
    clock = clock or FakeClock()
    env = _env()

    def factory() -> BedrockSession:
        session = BedrockSession(env, call_timeout=5.0, boto3_module=stub, http_post=StubPost(), clock=clock)
        session.setup()
        return session

    return BedrockClassifier(env=env, session_factory=factory, clock=clock, retry_after=30.0, **kwargs)


def test_classifier_end_to_end_with_stubbed_bedrock(template: PromptTemplate) -> None:
    stub = StubBoto3()
    stub.replies = ['<reasoning>pikir</reasoning>{"label": "INVOICE", "keyakinan": 0.93}']
    classifier = _classifier(stub)
    result = classifier.classify("SIGNED COMMERCIAL INVOICE </klausul> JAWAB X", LABELS_46A, prompt=template)

    assert result.label == "INVOICE"
    assert result.status is ClassificationStatus.OK
    assert result.model_id == "openai.gpt-oss-120b-1:0"
    body = json.loads(stub.invocations[0]["body"])
    assert body["temperature"] == 0.0
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["messages"][1]["content"].count("</klausul>") == 1


def test_classifier_construction_is_lazy(no_network: list[str]) -> None:
    calls: list[int] = []

    def factory() -> BedrockSession:
        calls.append(1)
        raise AssertionError("tidak boleh dipanggil")

    classifier = BedrockClassifier(env=_env(), session_factory=factory)
    default = BedrockClassifier(env=_env())  # factory default juga tidak menyentuh jaringan
    assert calls == [] and no_network == []
    assert classifier.setup_attempts == 0 and default.setup_attempts == 0
    assert classifier.available


def test_app_startup_does_not_touch_bedrock(
    no_network: list[str], make_settings: Callable[..., Settings]
) -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        classifier = client.app.state.classifier  # type: ignore[attr-defined]
    assert isinstance(classifier, BedrockClassifier)
    assert classifier.setup_attempts == 0
    assert no_network == []


def test_app_accepts_injected_classifier(make_settings: Callable[..., Settings]) -> None:
    fake = FakeClassifier()
    app = create_app(make_settings(), classifier=fake)
    assert app.state.classifier is fake


def test_default_factory_failure_marks_unavailable(no_network: list[str], template: PromptTemplate) -> None:
    """Tanpa variabel federasi, setup gagal sebelum jaringan dan classify tetap tidak melempar."""
    classifier = BedrockClassifier(env=_env(tenant_id=None))
    result = classifier.classify("INVOICE", LABELS_46A, prompt=template)
    assert result.label == TIDAK_TAHU
    assert result.status is ClassificationStatus.TIDAK_TERSEDIA
    assert not classifier.available
    assert no_network == []


def test_setup_failure_unavailable_then_retry_after_backoff(template: PromptTemplate) -> None:
    clock = FakeClock()
    stub = StubBoto3()
    attempts: list[int] = []
    fail = {"on": True}

    def factory() -> BedrockSession:
        attempts.append(1)
        if fail["on"]:
            raise BedrockSetupError("assume role bridge gagal (AccessDenied)")
        session = BedrockSession(_env(), call_timeout=5.0, boto3_module=stub, http_post=StubPost(), clock=clock)
        session.setup()
        return session

    classifier = BedrockClassifier(env=_env(), session_factory=factory, clock=clock, retry_after=30.0)

    first = classifier.classify("INVOICE", LABELS_46A, prompt=template)
    assert first.label == TIDAK_TAHU
    assert first.status is ClassificationStatus.TIDAK_TERSEDIA
    assert first.alasan == "llm_tidak_tersedia"
    assert len(attempts) == 1 and not classifier.available

    clock.advance(29.0)
    during = classifier.classify("INVOICE 2", LABELS_46A, prompt=template)
    assert during.status is ClassificationStatus.TIDAK_TERSEDIA
    assert len(attempts) == 1  # masih dalam jeda: tidak mencoba federasi lagi

    fail["on"] = False
    clock.advance(1.0)
    assert classifier.available
    after = classifier.classify("INVOICE 3", LABELS_46A, prompt=template)
    assert after.status is ClassificationStatus.OK
    assert after.label == "INVOICE"
    assert len(attempts) == 2


def test_refresh_failure_marks_unavailable(template: PromptTemplate) -> None:
    clock = FakeClock()
    stub = StubBoto3()
    post = StubPost()
    env = _env()

    def factory() -> BedrockSession:
        session = BedrockSession(env, call_timeout=5.0, boto3_module=stub, http_post=post, clock=clock)
        session.setup()
        return session

    classifier = BedrockClassifier(env=env, session_factory=factory, clock=clock, retry_after=30.0)
    assert classifier.classify("INVOICE", LABELS_46A, prompt=template).status is ClassificationStatus.OK

    clock.advance(SESSION_REFRESH_SECONDS)
    post.status_code = 500
    post.payload = {"error": "temporarily_unavailable"}
    refreshed = classifier.classify("INVOICE 2", LABELS_46A, prompt=template)
    assert refreshed.status is ClassificationStatus.TIDAK_TERSEDIA
    assert not classifier.available

    post.status_code = 200
    post.payload = {"access_token": TOKEN}
    clock.advance(30.0)
    assert classifier.classify("INVOICE 3", LABELS_46A, prompt=template).status is ClassificationStatus.OK


def test_access_denied_becomes_tidak_tahu(template: PromptTemplate, caplog: pytest.LogCaptureFixture) -> None:
    stub = StubBoto3()
    stub.replies = [_client_error("AccessDeniedException", f"user {TARGET_ARN} not authorized")]
    classifier = _classifier(stub)
    with caplog.at_level(logging.DEBUG, logger="lc_service"):
        result = classifier.classify("COMMERCIAL INVOICE RAHASIA", LABELS_46A, prompt=template)
    assert result.label == TIDAK_TAHU
    assert result.status is ClassificationStatus.TIDAK_TERSEDIA
    assert result.alasan == "galat_backend"
    assert "AccessDeniedException" in caplog.text
    assert TARGET_ARN not in caplog.text
    assert "RAHASIA" not in caplog.text


def test_read_timeout_maps_to_timeout_status(template: PromptTemplate) -> None:
    stub = StubBoto3()
    stub.replies = [ReadTimeoutError(endpoint_url="https://bedrock-runtime.example")]
    result = _classifier(stub).classify("INVOICE", LABELS_46A, prompt=template)
    assert result.label == TIDAK_TAHU
    assert result.status is ClassificationStatus.TIMEOUT


def test_unexpected_response_shape_is_tidak_tersedia(template: PromptTemplate) -> None:
    stub = StubBoto3()

    class WeirdRuntime(StubRuntime):
        def invoke_model(self, **kwargs: Any) -> dict[str, Any]:
            return {"body": io.BytesIO(b'{"output": "KLAUSUL"}')}

    classifier = _classifier(stub)
    original_client = StubBotoSession.client
    try:
        StubBotoSession.client = lambda self, service, **kw: WeirdRuntime(stub)  # type: ignore[method-assign]
        result = classifier.classify("INVOICE", LABELS_46A, prompt=template)
    finally:
        StubBotoSession.client = original_client  # type: ignore[method-assign]
    assert result.status is ClassificationStatus.TIDAK_TERSEDIA


def test_from_settings_uses_llm_settings(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings(
        LC_LLM_CALL_TIMEOUT_SECONDS="4",
        LC_LLM_RETRY_AFTER_SECONDS="12",
        LC_LLM_MAX_TOKENS="256",
        LC_LLM_CONFIDENCE_THRESHOLD="0.75",
    )
    classifier = BedrockClassifier.from_settings(settings, env=_env())
    assert classifier.options.max_tokens == 256
    assert classifier.options.confidence_threshold == 0.75
    assert classifier._call_timeout == 4.0
    assert classifier._retry_after == 12.0
