"""Run one command, capture everything into runs/<id>/, return the exit code."""
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .gpu import GpuSampler
from .manifest import env_info, git_info, host_info, pip_freeze


@dataclass
class RunResult:
    run_id: str
    run_dir: Path
    exit_code: int
    duration_sec: float


def _tee(stream, log, echo) -> None:
    for line in iter(stream.readline, b""):
        text = line.decode("utf-8", "replace")
        log.write(text); log.flush()
        if echo:
            sys.stdout.write(text); sys.stdout.flush()


def run_command(cmd: list[str], name: str, runs_dir: Path, cwd: Path | None = None,
                gpu_interval: float = 10.0, echo: bool = False, repo: str | None = None) -> RunResult:
    cwd = Path(cwd or os.getcwd())
    run_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{name}"
    run_dir = Path(runs_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"id": run_id, "name": name, "repo": repo or os.environ.get("RK_REPO") or cwd.name,
                "cmd": cmd, "cwd": str(cwd), **host_info(), "env": env_info(),
                "git": git_info(cwd, run_dir), "start": datetime.now().isoformat(timespec="seconds")}
    pip_freeze(run_dir)
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))

    sampler = GpuSampler(run_dir / "gpu.csv", gpu_interval)
    sampler.start()
    t0 = time.time()
    try:
        with open(run_dir / "run.log", "w") as log:
            p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            th = threading.Thread(target=_tee, args=(p.stdout, log, echo), daemon=True); th.start()
            code = p.wait(); th.join()
    except FileNotFoundError as e:
        (run_dir / "run.log").write_text(f"{e}\n"); code = 127
    except KeyboardInterrupt:
        p.terminate(); code = 130
    finally:
        sampler.stop()
    duration = time.time() - t0
    manifest.update({"end": datetime.now().isoformat(timespec="seconds"), "duration_sec": round(duration, 1),
                     "exit_code": code, "gpu_peak_mem_mb": sampler.peak_mem_mb})
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return RunResult(run_id, run_dir, code, duration)
