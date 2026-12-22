"""Recognise chunk files with whisper-server and write whisper-cli's JSON beside them.

whisper-cli b5454 reads its arguments in the system code page, so on a Chinese or Western Windows
a Chinese `--prompt` reaches the model as garbage, without an error. The server takes the prompt
in the request body, as UTF-8. Runs in the folder of the chunks:

    python served.py <port> <prompt or empty> <name>...
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from uuid import uuid4

from engines import WHISPER, WHISPER_TURBO


def body(fields: dict[str, str], wav: Path) -> tuple[bytes, str]:
    mark = uuid4().hex
    parts = [
        f'--{mark}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields.items()
    ]
    head = f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
    parts += [head.encode(), b"Content-Type: audio/wav\r\n\r\n", wav.read_bytes(), b"\r\n"]
    return b"".join([*parts, f"--{mark}--\r\n".encode()]), f"multipart/form-data; boundary={mark}"


def ask(address: str, prompt: str, wav: Path) -> dict[str, Any]:
    fields = {"response_format": "verbose_json", "temperature": "0.0"}
    if prompt:
        fields |= {"prompt": prompt, "carry_initial_prompt": "true"}
    data, kind = body(fields, wav)
    request = urllib.request.Request(f"{address}/inference", data, {"Content-Type": kind})
    with urllib.request.urlopen(request, timeout=300) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def wait_ready(address: str, server: subprocess.Popen[bytes]) -> None:
    for _ in range(600):
        if server.poll() is not None:
            raise RuntimeError(f"whisper-server exited with {server.returncode}")
        try:
            with urllib.request.urlopen(f"{address}/health", timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.2)
    raise RuntimeError("whisper-server did not get ready in two minutes")


def main() -> int:
    port, prompt, *names = sys.argv[1:]
    line = [str(WHISPER.with_name("whisper-server.exe")), "-m", str(WHISPER_TURBO), "-l", "zh"]
    line += ["-bs", "5", "-bo", "5", "--host", "127.0.0.1", "--port", port]
    server = subprocess.Popen(line, stdout=subprocess.DEVNULL)
    try:
        address = f"http://127.0.0.1:{port}"
        wait_ready(address, server)
        for name in names:
            said = ask(address, prompt, Path(f"{name}.wav"))
            items = [
                {
                    "text": s["text"],
                    "offsets": {"from": round(s["start"] * 1000), "to": round(s["end"] * 1000)},
                }
                for s in said["segments"]
            ]
            Path(f"{name}.json").write_text(json.dumps({"transcription": items}), "utf-8")
    finally:
        server.kill()
        server.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
