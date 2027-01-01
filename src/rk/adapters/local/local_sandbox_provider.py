"""This machine as a provider: a run is a process with its own folder. No isolation: it may do all that you may do.

A process holds a file lock as long as it lives. So a restart of the gateway still knows who runs, and a reused process id fools nobody."""
from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import time
from pathlib import Path

from ...core.cost.model.spending import Spending
from ...core.pool.model.sandbox import NoCapacity, SandboxStatus
from ...core.pool.rules.terms import Terms

ACCOUNT = "this-machine"


class LocalSandboxProvider:
    def __init__(self, home, command, budget_usd=30.0, at_once=2, grace_s=10):
        """command(mode) -> argv of the process that runs the worker; mode is run or warm."""
        self.home, self.command, self.budget, self.at_once, self.grace = Path(home) / "boxes", command, budget_usd, at_once, grace_s
        self.home.mkdir(parents=True, exist_ok=True)
        self.children: dict[str, subprocess.Popen] = {}

    def accounts(self):
        return [ACCOUNT]

    def terms(self, account):
        return Terms()

    def quota(self, account):
        raise NotImplementedError

    def month_usd(self):
        return self.budget

    def credit_left(self, account):
        return self.budget                          # a practice budget: nothing here is billed

    def billed(self, account):
        return {p.name: 0.0 for p in self.home.iterdir()}

    def spending(self, account, start, end):
        return Spending(0.0, self.budget)

    def find(self, account, name):
        return name if (self.home / name / "lock").exists() else None

    def create(self, account, request):
        if len(self.running(account)) >= self.at_once:
            raise NoCapacity(f"{self.at_once} jobs run at once on this machine")
        box = self.home / request.name
        box.mkdir(parents=True)
        lock = os.open(box / "lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)        # the child gets this very lock: there is no moment without it
            env = {**os.environ, **request.env, "RK_BOX": str(box), "RK_CKPT_ROOT": str(self.home.parent / "ckpt")}
            env.pop("RK_KEY", None)
            with open(box / "box.log", "ab") as log:
                p = subprocess.Popen(self.command(request.argv[-1]), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     start_new_session=True, pass_fds=[lock])
        finally:
            os.close(lock)
        (box / "pid").write_text(str(p.pid))
        self.children[request.name] = p
        return request.name

    def _alive(self, box: Path) -> bool:
        child = self.children.get(box.name)
        if child:
            child.poll()                            # collect it, else it stays as a zombie
        fd = os.open(box / "lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(fd)

    def status(self, account, sandbox):
        box = self.home / sandbox
        if not (box / "lock").exists():
            return SandboxStatus("done", "lost")
        if self._alive(box):
            return SandboxStatus("running")
        self._sweep(box)
        if (box / "stopped").exists():
            return SandboxStatus("done", "user_terminated", 143)
        if not (box / "exit").exists():
            return SandboxStatus("done", "lost")
        code = int((box / "exit").read_text())
        return SandboxStatus("done", "failed" if code else "exited", code)

    def _sweep(self, box: Path):
        """The worker was killed hard: its command may still run. Only a process that still is the one we noted is ended."""
        f = box / "command.json"
        if not f.exists() or (box / "exit").exists():
            return
        note = json.loads(f.read_text())
        if started(note["pid"]) == note["started"]:
            try:
                os.killpg(note["pid"], signal.SIGKILL)
            except ProcessLookupError:
                pass
        f.unlink(missing_ok=True)

    def stop(self, account, sandbox):
        box = self.home / sandbox
        if not (box / "lock").exists() or not self._alive(box):
            return
        (box / "stopped").touch()
        pid = int((box / "pid").read_text())
        os.kill(pid, signal.SIGTERM)                # the worker saves the last checkpoint and the log
        end = time.time() + self.grace
        while time.time() < end and self._alive(box):
            time.sleep(0.1)
        if self._alive(box):
            os.kill(pid, signal.SIGKILL)

    def running(self, account):
        return {p.name: p.name for p in sorted(self.home.iterdir()) if (p / "lock").exists() and self._alive(p)}


def started(pid: int) -> str:
    return subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
