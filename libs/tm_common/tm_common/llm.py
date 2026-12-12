"""Klien LLM bersama di atas ``bedrock_session.py`` (via adapter lc_core).

- ``complete_json``: minta jawaban JSON, toleran terhadap teks tambahan/``<reasoning>``.
- ``complete_json_with_tools``: loop tool-calling (kalkulator) sampai model memberi jawaban.
- Mode ``fake`` (TM_LLM_MODE=fake) untuk test/offline: memanggil ``fake_responder``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from lc_core.llm.bedrock_adapter import BedrockSession, strip_reasoning
from lc_core.llm.classifier import extract_first_json_object

from tm_common import calculator
from tm_common.config import get_settings

logger = logging.getLogger(__name__)

FakeResponder = Callable[[str, str], dict[str, Any] | None]


class LLMError(RuntimeError):
    pass


def _message_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


class LLMClient:
    def __init__(self, fake_responder: FakeResponder | None = None) -> None:
        self.settings = get_settings()
        self.mode = "fake" if fake_responder is not None else self.settings.llm_mode
        self._fake = fake_responder or (lambda system, user: None)
        self._session: BedrockSession | None = None
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, dict[str, Any] | None] = OrderedDict()
        self._sem: asyncio.Semaphore | None = None

    # ---- sesi -----------------------------------------------------------------------
    def _get_session(self) -> BedrockSession:
        with self._lock:
            if self._session is None:
                session = BedrockSession(call_timeout=self.settings.llm_call_timeout_seconds)
                session.setup()
                self._session = session
            return self._session

    def _invoke(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, max_tokens: int) -> dict:
        return self._get_session().invoke(messages, tools=tools, max_tokens=max_tokens, temperature=0.0)

    # ---- sync API ---------------------------------------------------------------------
    def complete_json(self, system: str, user: str, *, max_tokens: int | None = None) -> dict[str, Any] | None:
        key = hashlib.sha256(f"{system}\x00{user}".encode()).hexdigest()
        if key in self._cache:
            return self._cache[key]
        if self.mode == "fake":
            result = self._fake(system, user)
        else:
            result = None
            messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
            for attempt in range(2):
                message = self._invoke(messages, None, max_tokens or self.settings.llm_max_tokens)
                result = extract_first_json_object(strip_reasoning(_message_text(message)))
                if result is not None:
                    break
                messages = messages + [
                    {"role": "assistant", "content": _message_text(message)[:2000]},
                    {"role": "user", "content": "Jawab HANYA dengan satu objek JSON yang valid."},
                ]
        self._remember(key, result)
        return result

    def complete_json_with_tools(self, system: str, user: str, *, max_tokens: int | None = None,
                                 max_rounds: int = 4) -> dict[str, Any] | None:
        """Seperti ``complete_json`` tetapi model boleh memanggil tool ``calculator``."""
        if self.mode == "fake":
            return self.complete_json(system, user, max_tokens=max_tokens)
        key = hashlib.sha256(f"tools\x00{system}\x00{user}".encode()).hexdigest()
        if key in self._cache:
            return self._cache[key]
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        result = None
        for _ in range(max_rounds):
            message = self._invoke(messages, [calculator.TOOL_SPEC], max_tokens or self.settings.llm_max_tokens)
            tool_calls = message.get("tool_calls") or []
            if not tool_calls:
                result = extract_first_json_object(strip_reasoning(_message_text(message)))
                break
            messages.append({"role": "assistant", "content": _message_text(message) or "", "tool_calls": tool_calls})
            for call in tool_calls:
                fn = call.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    output = {"result": calculator.evaluate(str(args.get("expression", "")))}
                except Exception as exc:  # noqa: BLE001 - kesalahan dikembalikan ke model
                    output = {"error": str(exc)}
                messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": json.dumps(output)})
        if result is None:
            result = self.complete_json(system, user, max_tokens=max_tokens)
        self._remember(key, result)
        return result

    def _remember(self, key: str, value: dict[str, Any] | None) -> None:
        self._cache[key] = value
        while len(self._cache) > 2000:
            self._cache.popitem(last=False)

    # ---- async API (dibatasi semaphore) ---------------------------------------------------
    def _semaphore(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.settings.llm_concurrency)
        return self._sem

    async def acomplete_json(self, system: str, user: str, *, tools: bool = False,
                             max_tokens: int | None = None) -> dict[str, Any] | None:
        async with self._semaphore():
            fn = self.complete_json_with_tools if tools else self.complete_json
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(fn, system, user, max_tokens=max_tokens),
                    timeout=self.settings.llm_call_timeout_seconds * 3,
                )
            except Exception as exc:  # noqa: BLE001 - pemanggil memperlakukan None sebagai "tidak tersedia"
                logger.warning("panggilan LLM gagal: %s", type(exc).__name__)
                return None


_default: LLMClient | None = None


def get_llm() -> LLMClient:
    global _default
    if _default is None:
        _default = LLMClient()
    return _default
