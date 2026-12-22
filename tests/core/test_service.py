"""`python -m backend.main` as the desktop shell starts it."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).parents[2]


def start(data: Path) -> subprocess.Popen[str]:
    command = [sys.executable, "-m", "backend.main", "--user-data", str(data)]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    pipe = subprocess.PIPE
    return subprocess.Popen(
        command, cwd=ROOT, env=env, stdout=pipe, stderr=pipe, text=True, encoding="utf-8"
    )


def test_it_says_ready_answers_and_keeps_others_out(tmp_path: Path) -> None:
    data = tmp_path / "資料"
    service = start(data)
    try:
        assert service.stdout is not None
        ready = re.fullmatch(r"READY port=(\d+) token=(\S+)\n", service.stdout.readline())
        assert ready is not None
        headers = {"authorization": f"Bearer {ready[2]}"}
        with httpx.Client(base_url=f"http://127.0.0.1:{ready[1]}/api", headers=headers) as api:
            assert api.get("/health").json() == {"ok": True, "version": "0.1.0"}
            assert api.get("/meetings").json() == {"meetings": []}
        second = start(data)
        said, why = second.communicate(timeout=30)
        assert (second.returncode, said) == (2, "")
        assert "data_folder_in_use" in why
    finally:
        service.kill()
        service.communicate()
