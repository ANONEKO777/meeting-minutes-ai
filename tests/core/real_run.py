"""A run with the real programs and models, killed in the middle and taken up again. Windows only.

    python -m tests.core.real_run <engines.json> <sound file> <new data folder>

`engines.json` is what `backend.main.read_engines` reads. The service runs inside
`scripts/model_slot.py`. The file should hold one voice, because no diarizer is needed for it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).parents[2]
SLOT = [sys.executable, "scripts/model_slot.py", "--need-gb", "3", "--"]


def engines_running() -> list[tuple[int, int]]:
    """Process and parent ids of the speech programs."""
    query = (
        "Get-CimInstance Win32_Process -Filter \"Name='crispasr.exe' or Name='whisper-cli.exe'\""
        ' | ForEach-Object { "$($_.ProcessId) $($_.ParentProcessId)" }'
    )
    command = ["powershell.exe", "-NoProfile", "-Command", query]
    text = subprocess.run(command, capture_output=True, text=True, check=True).stdout
    return [(int(a), int(b)) for a, b in (line.split() for line in text.splitlines() if line)]


class Service:
    def __init__(self, data: Path) -> None:
        command = [*SLOT, sys.executable, "-m", "backend.main", "--user-data", str(data)]
        self.process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, text=True)
        assert self.process.stdout is not None
        ready = re.fullmatch(r"READY port=(\d+) token=(\S+)\n", self.process.stdout.readline())
        assert ready is not None, "the service did not start"
        headers = {"authorization": f"Bearer {ready[2]}"}
        self.http: Any = httpx.Client(
            base_url=f"http://127.0.0.1:{ready[1]}/api", headers=headers, timeout=600
        )

    def call(self, method: str, path: str, body: Any = None) -> Any:
        answer = self.http.request(method, path, json=body)
        answer.raise_for_status()
        return answer.json()

    def follow(self, job: str) -> tuple[str, str]:
        text = self.http.get(f"/jobs/{job}/events").text.strip()
        kind, data = text.split("\n\n")[-1].split("\n")[1:]
        return kind, data


def main() -> int:
    engines, sound, data = Path(sys.argv[1]), Path(sys.argv[2]).absolute(), Path(sys.argv[3])
    data.mkdir(parents=True)
    shutil.copyfile(engines, data / "engines.json")
    others = {pid for pid, _ in engines_running()}

    service = Service(data)
    body = {"path": str(sound), "speaker_count": 1}
    meeting = service.call("POST", "/meetings/import", body)["id"]
    print("imported", json.dumps(service.call("GET", f"/meetings/{meeting}")["meeting"]))
    service.call("POST", f"/meetings/{meeting}/process")
    while not (ours := [p for p in engines_running() if p[0] not in others]):
        time.sleep(0.1)
    (engine, backend), *_ = ours
    print(f"killing backend {backend} while engine {engine} runs")
    subprocess.run(["taskkill", "/F", "/PID", str(backend)], check=True, capture_output=True)
    service.process.wait(timeout=30)
    left = [pid for pid, _ in engines_running() if pid == engine]
    print("engines left after the kill:", left)
    cache = data / "meetings" / meeting / "cache"
    before = {file.name: file.stat().st_mtime_ns for file in cache.iterdir()}
    print("finished before the kill:", sorted(before))

    service = Service(data)
    state = service.call("GET", f"/meetings/{meeting}")["meeting"]["state"]
    started = time.monotonic()
    job = service.call("POST", f"/meetings/{meeting}/process")["job_id"]
    print(f"state after restart: {state};", *service.follow(job))
    print(f"second run took {time.monotonic() - started:.1f} s")
    same = [n for n, at in before.items() if (cache / n).stat().st_mtime_ns == at]
    print("not made again:", sorted(same))
    for said in service.call("GET", f"/meetings/{meeting}")["transcript"]["utterances"]:
        print(f"  {said['start_ms']:>6}-{said['end_ms']:<6} {said['text']}")
    ranged = service.http.get(f"/meetings/{meeting}/audio", headers={"range": "bytes=0-1"})
    print("audio:", ranged.status_code, ranged.headers["content-range"])

    settings = json.loads(engines.read_text("utf-8"))
    settings["crispasr"] = None
    (data / "engines.json").write_text(json.dumps(settings), "utf-8")
    job = service.call("POST", f"/meetings/{meeting}/process")["job_id"]
    print("whisper.cpp:", *service.follow(job))
    for said in service.call("GET", f"/meetings/{meeting}")["transcript"]["utterances"]:
        print(f"  {said['start_ms']:>6}-{said['end_ms']:<6} {said['text']}")
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(service.process.pid)], check=False)
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
