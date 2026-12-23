"""Ask a chat endpoint for one JSON value, and stop at once when the person cancels."""

from __future__ import annotations

import http.client
import json
import socket
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypedDict, TypeVar

from backend.core.ports import Cancelled

T = TypeVar("T")

SEED = 20261222
REQUEST_TIMEOUT_S = 900.0
"""Long enough for one block on a computer without a graphics card."""
_CANCEL_POLL_S = 0.1


class Message(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


class LlmError(Exception):
    """The server gave no answer. Asking again cannot help."""


class ReplyError(ValueError):
    """The model answered, but the answer is not usable. Asking again may help."""


class Chat(Protocol):
    def __call__(
        self,
        messages: Sequence[Message],
        *,
        schema: Mapping[str, Any],
        max_tokens: int,
        temperature: float,
    ) -> str: ...


@dataclass(slots=True)
class Usage:
    calls: int = 0
    prompt_tokens: int = 0
    reply_tokens: int = 0
    largest_request: int = 0


class LlamaClient:
    """A `Chat` for the llama-server on this computer.

    The request runs on a thread of its own, because a read that waits for the model cannot be
    interrupted any other way than by closing its socket. llama-server stops generating when the
    connection goes away."""

    def __init__(self, host: str, port: int, api_key: str, cancel: threading.Event) -> None:
        self._host, self._port, self._api_key, self._cancel = host, port, api_key, cancel
        self.usage = Usage()
        self.options: dict[str, Any] = {}
        """Fields that replace those of every request."""

    def __call__(
        self,
        messages: Sequence[Message],
        *,
        schema: Mapping[str, Any],
        max_tokens: int,
        temperature: float,
    ) -> str:
        body = {
            "messages": list(messages),
            "temperature": temperature,
            "seed": SEED,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_schema", "json_schema": {"schema": schema}},
            "chat_template_kwargs": {"enable_thinking": False},
            **self.options,
        }
        status, raw = self._send(json.dumps(body, ensure_ascii=False).encode())
        if status != 200:
            raise LlmError(f"HTTP {status}: {raw[:300].decode('utf-8', 'replace')}")
        try:
            reply = json.loads(raw)
            choice = reply["choices"][0]
            content, finish = choice["message"]["content"], choice["finish_reason"]
            used = reply["usage"]
            self.usage.calls += 1
            self.usage.prompt_tokens += used["prompt_tokens"]
            self.usage.reply_tokens += used["completion_tokens"]
            self.usage.largest_request = max(self.usage.largest_request, used["total_tokens"])
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LlmError(f"the server's answer has an unknown form: {exc!r}") from exc
        if finish == "length":
            raise ReplyError(f"回覆超過 {max_tokens} 個 token，被截斷了，請寫得精簡一點")
        return str(content)

    def _send(self, body: bytes) -> tuple[int, bytes]:
        if self._cancel.is_set():
            raise Cancelled
        connection = http.client.HTTPConnection(self._host, self._port, timeout=REQUEST_TIMEOUT_S)
        try:
            connection.connect()
        except OSError as exc:
            raise LlmError(f"cannot reach the server: {exc}") from exc
        answer: list[tuple[int, bytes]] = []
        failure: list[Exception] = []

        def exchange() -> None:
            try:
                headers = {
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self._api_key}",
                }
                connection.request("POST", "/v1/chat/completions", body, headers)
                response = connection.getresponse()
                answer.append((response.status, response.read()))
            except (OSError, http.client.HTTPException, AttributeError) as exc:
                # http.client raises AttributeError when its socket is closed under it.
                failure.append(exc)

        worker = threading.Thread(target=exchange, name="llm-request", daemon=True)
        sock = connection.sock
        worker.start()
        try:
            while worker.is_alive():
                if self._cancel.is_set():
                    raise Cancelled
                worker.join(_CANCEL_POLL_S)
        finally:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            worker.join()
            connection.close()
        if failure:
            raise LlmError(f"the server broke off: {failure[0]!r}") from failure[0]
        return answer[0]


def ask(
    chat: Chat,
    messages: Sequence[Message],
    parse: Callable[[str], T],
    *,
    schema: Mapping[str, Any],
    max_tokens: int,
    attempts: int = 3,
) -> T:
    """The first reply `parse` accepts. The last `ReplyError` is raised when none is.

    A refused reply is not sent back: it would fill the context, and at temperature 0 the model
    tends to repeat it. The reason is."""
    sent = list(messages)
    for attempt in range(1, attempts + 1):
        try:
            return parse(
                chat(
                    sent,
                    schema=schema,
                    max_tokens=max_tokens,
                    temperature=0.0 if attempt == 1 else 0.4,
                )
            )
        except ReplyError as exc:
            if attempt == attempts:
                raise
            reason = Message(role="user", content=f"上一次的回覆不能用：{exc}。請重新回覆。")
            sent = [*messages, reason]
    raise ValueError("attempts must be at least 1")
