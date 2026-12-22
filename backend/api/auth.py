"""The trust boundary of the local service.

Every request passes `Guard` before any route sees it, including the routers of other parts, so
no route can forget to check. `Host` must be one the service listens on, which stops DNS
rebinding. `Origin`, when a browser sends one, must be an app origin, so a web page cannot make
the user's browser call the service. The token must match, which stops every other program on the
machine.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import parse_qs

from starlette.types import ASGIApp, Message, Receive, Scope, Send

_WINDOW_ORIGINS = frozenset(
    {"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"}
)
_DEV_SERVER_ORIGINS = frozenset({"http://localhost:1420", "http://127.0.0.1:1420"})
_TOKEN_IN_QUERY = re.compile(r"/api/(jobs/[^/]+/events|live/[^/]+/events|meetings/[^/]+/audio)")
"""`<audio>` and `EventSource` cannot send a header."""
_CORS = [
    (b"access-control-allow-methods", b"GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS"),
    (b"access-control-allow-headers", b"authorization, content-type, last-event-id, range"),
    (b"access-control-max-age", b"600"),
]


def app_origins(*, frozen: bool | None = None) -> frozenset[str]:
    """The pages that may call the service. A packaged service does not trust the port of the dev
    server, which any program on the machine can take."""
    if getattr(sys, "frozen", False) if frozen is None else frozen:
        return _WINDOW_ORIGINS
    return _WINDOW_ORIGINS | _DEV_SERVER_ORIGINS


def new_token() -> str:
    return secrets.token_urlsafe(32)


@dataclass(frozen=True, slots=True)
class GuardConfig:
    token: str
    hosts: frozenset[str]
    origins: frozenset[str] = field(default_factory=app_origins)


def local_hosts(port: int) -> frozenset[str]:
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


class Guard:
    def __init__(self, app: ASGIApp, config: GuardConfig) -> None:
        self.app, self.config = app, config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        origin = headers.get("origin")
        if (
            scope["type"] != "http"
            or headers.get("host") not in self.config.hosts
            or (origin is not None and origin not in self.config.origins)
        ):
            await _answer(send, 403, "forbidden", "這個來源不能使用這項服務。")
            return
        allowed: list[tuple[bytes, bytes]] = []
        if origin is not None:
            allowed = [
                (b"access-control-allow-origin", origin.encode("latin-1")),
                (b"access-control-expose-headers", b"content-disposition"),
                (b"vary", b"origin"),
            ]

        async def with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *allowed]
            await send(message)

        if scope["method"] == "OPTIONS" and "access-control-request-method" in headers:
            await with_cors({"type": "http.response.start", "status": 204, "headers": _CORS})
            await send({"type": "http.response.body", "body": b""})
        elif not self._token_ok(scope, headers):
            await _answer(with_cors, 401, "unauthorized", "沒有通過驗證，請重新啟動程式。")
        else:
            await self.app(scope, receive, with_cors)

    def _token_ok(self, scope: Scope, headers: Mapping[str, str]) -> bool:
        scheme, _, given = headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            return self._same(given.strip())
        if scope["method"] in ("GET", "HEAD") and _TOKEN_IN_QUERY.fullmatch(scope["path"]):
            query = parse_qs(scope["query_string"].decode("latin-1"))
            return any(self._same(given) for given in query.get("token", ()))
        return False

    def _same(self, given: str) -> bool:
        return hmac.compare_digest(given.encode(), self.config.token.encode())


async def _answer(send: Send, status: int, code: str, message: str) -> None:
    body = json.dumps({"error": {"code": code, "message": message}}, ensure_ascii=False)
    headers = [(b"content-type", b"application/json"), (b"cache-control", b"no-store")]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body.encode()})
