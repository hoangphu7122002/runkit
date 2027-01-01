"""Facts about a run: git state, host, environment (allow-listed, no secrets)."""
import os
import platform
import socket
import subprocess
import sys
from pathlib import Path

ENV_ALLOW = ["CUDA_VISIBLE_DEVICES", "HF_HOME", "PYTORCH_CUDA_ALLOC_CONF", "OMP_NUM_THREADS",
             "VIRTUAL_ENV", "CONDA_DEFAULT_ENV", "MODAL_ENVIRONMENT", "RK_REPO"]


def _git(cwd, *args) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=30)
        return r.stdout if r.returncode == 0 else None
    except Exception:
        return None


def git_info(cwd, run_dir: Path) -> dict:
    commit = _git(cwd, "rev-parse", "HEAD")
    if commit is None:
        return {"commit": None, "branch": None, "dirty": None}
    status = _git(cwd, "status", "--porcelain") or ""
    diff = _git(cwd, "diff", "HEAD") or ""
    if diff:
        (run_dir / "git.diff").write_text(diff)
    return {"commit": commit.strip(), "branch": (_git(cwd, "rev-parse", "--abbrev-ref", "HEAD") or "").strip(),
            "dirty": bool(status.strip()), "untracked": [l[3:] for l in status.splitlines() if l.startswith("??")][:50]}


def env_info() -> dict:
    return {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}


def host_info() -> dict:
    return {"host": socket.gethostname(), "platform": platform.platform(), "python": sys.version.split()[0]}


def pip_freeze(run_dir: Path) -> None:
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True, timeout=60)
        if r.returncode == 0 and r.stdout:
            (run_dir / "requirements.freeze.txt").write_text(r.stdout)
    except Exception:
        pass
