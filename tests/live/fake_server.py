"""A program with the same command line and answers as `crispasr --server`, without a model.

Given `die-while-loading` as its model it exits, and a piece that begins with the loudest sample
makes it crash."""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SCRATCH = os.environ["TMP" if sys.platform == "win32" else "CRISPASR_SCRATCH_DIR"]
"""Where the real server writes each piece on this system."""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self._answer(200 if self.path == "/health" else 404, {"status": "ok"})

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers["Authorization"] != f"Bearer {os.environ['CRISPASR_API_KEYS']}":
            self._answer(401, {"error": "invalid or missing API key"})
            return
        sound = body[body.index(b"RIFF") :]
        (Path(SCRATCH) / "piece.wav").write_bytes(sound)
        if sound[44:46] == b"\xff\x7f":
            os._exit(3)
        model = Path(sys.argv[sys.argv.index("-m") + 1])
        self._answer(200, {"text": f" {model.read_text('utf-8')} {SCRATCH}"})

    def _answer(self, status: int, content: dict[str, str]) -> None:
        data = json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("-m")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    options = parser.parse_args()
    if Path(options.m).stem == "die-while-loading":
        sys.exit("no such model")
    HTTPServer((options.host, options.port), Handler).serve_forever()
