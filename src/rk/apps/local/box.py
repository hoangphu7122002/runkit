"""One run on this machine: the same worker as in a sandbox, with a folder instead of S3.   python -m rk.apps.local.box run|warm"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from ..wiring.local import folder_s3
from ..worker import main as worker


def note_command(box: Path):
    """Write down the command that the worker starts, so that it can be ended when this process is killed hard."""
    for _ in range(600):
        rows = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid="], capture_output=True, text=True).stdout.splitlines()
        for pid, ppid, pgid in (map(int, r.split()) for r in rows if len(r.split()) == 3):
            if ppid == os.getpid() and pid == pgid:
                at = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
                (box / "command.json").write_text(json.dumps({"pid": pid, "started": at}))
                return
        time.sleep(0.2)


def main(mode: str) -> int:
    box = Path(os.environ["RK_BOX"])
    here = str(Path(sys.executable).parent)         # your own python comes first; ours is there when you have none
    os.environ["PATH"] = ":".join([p for p in os.environ.get("PATH", "").split(":") if p != here] + [here])
    code = 0
    if mode == "run":                               # warm: Hugging Face downloads into your own cache at first use
        threading.Thread(target=note_command, args=(box,), daemon=True).start()
        job = os.environ["RK_RUN"].rsplit("-", 1)[0]
        code = worker.run(s3=worker.S3("local", f"pool/jobs/{job}/", folder_s3()), root=str(box / "work"), tick=float(os.environ.get("RK_LOCAL_TICK") or 0.5))
    (box / "exit").write_text(str(code))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
