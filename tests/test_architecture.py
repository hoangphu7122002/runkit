"""The import contracts of importlinter.toml hold, cover every package, and catch a violation."""
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

pytest.importorskip("importlinter")

ROOT = Path(__file__).parents[1]
CONFIG = ROOT / "importlinter.toml"
LINT = Path(sys.executable).parent / "lint-imports"


def lint(src: Path) -> subprocess.CompletedProcess:
    return subprocess.run([str(LINT), "--config", str(CONFIG), "--no-cache"], cwd=src, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(src)}, check=False)


def contract(name: str) -> dict:
    return next(c for c in tomllib.loads(CONFIG.read_text())["tool"]["importlinter"]["contracts"] if c["name"] == name)


def parts(folder: Path) -> set[str]:
    return {p.stem for p in folder.iterdir() if p.stem != "__init__" and (p.suffix == ".py" or (p / "__init__.py").is_file())}


def test_the_repo_keeps_the_contracts():
    r = lint(ROOT / "src")
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_new_package_cannot_stay_outside_the_contracts():
    rk = ROOT / "src/rk"
    forbidden = {m.removeprefix("rk.") for m in contract("core is pure")["forbidden_modules"] if m.startswith("rk.")}
    assert parts(rk) - {"core"} == forbidden
    adapters = set(contract("adapter technologies are independent")["modules"])
    assert {f"rk.adapters.{p}" for p in parts(rk / "adapters")} == adapters
    impls = set(contract("only wiring builds a Manager")["protected_modules"])
    assert {f"rk.services.{p}.impl" for p in parts(rk / "services")} == impls


@pytest.mark.parametrize(("file", "line", "broken"), [
    ("core/job/rules/next_state.py", "import urllib.request", "core is pure"),
    ("core/pool/rules/choose.py", "from ....services.job.api import job_manager", "core is pure"),
    ("services/pool/impl/default_pool_manager.py", "import modal", "services reach IO through ports"),
    ("adapters/aws/s3_run_files.py", "from ..modal import modal_sandbox_provider", "adapter technologies are independent"),
    ("apps/api/controllers/gateway_controller.py", "from ....adapters.memory import memory_state_store",
     "only wiring and the CLI import adapters"),
])
def test_a_violation_is_caught(tmp_path, file, line, broken):
    shutil.copytree(ROOT / "src/rk", tmp_path / "rk", ignore=shutil.ignore_patterns("__pycache__"))
    with (tmp_path / "rk" / file).open("a") as f:
        f.write(f"\n{line}\n")
    r = lint(tmp_path)
    assert r.returncode != 0 and f"{broken} BROKEN" in r.stdout, r.stdout + r.stderr
