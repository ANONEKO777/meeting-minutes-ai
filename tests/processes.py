from __future__ import annotations

import subprocess
import sys


def runs(pid: int) -> bool:
    if sys.platform == "win32":
        listed = subprocess.check_output(["tasklist", "/FI", f"PID eq {pid}", "/NH"])
        return str(pid).encode() in listed
    return subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode == 0
