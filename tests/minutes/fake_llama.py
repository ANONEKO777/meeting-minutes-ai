"""A small program that answers like llama-server. `--say` picks the behaviour of a chat request.

It writes `events` beside itself, so a test can see what reached it.
"""

from __future__ import annotations

import json
import os
import select
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def option(name: str, default: str) -> str:
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


SAY = option("--say", "answer")
EVENTS = Path(option("-m", "")).with_name("events")


def note(event: str) -> None:
    with EVENTS.open("a", encoding="utf-8") as sink:
        sink.write(event + "\n")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def reply(self, status: int, body: object) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self.reply(503 if SAY == "never ready" else 200, {})

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers["Authorization"] != f"Bearer {os.environ['LLAMA_API_KEY']}":
            self.reply(401, {})
        elif SAY == "nothing":
            note("asked")
            while not (
                select.select([self.connection], [], [], 0.05)[0] and self.connection.recv(1) == b""
            ):
                pass
            note("hung up")
        elif SAY == "too long":
            self.reply(400, {"error": "the request exceeds the context"})
        else:
            finish = "length" if SAY == "cut" else "stop"
            choice = {"message": {"content": '{"summary": "好"}'}, "finish_reason": finish}
            usage = {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}
            self.reply(200, {"choices": [choice], "usage": usage})


if SAY == "exit":
    sys.exit(3)
note(f"pid {os.getpid()}")
port = int(option("--port", "0"))
server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
if SAY == "never ready":
    time.sleep(0.1)
server.serve_forever()
