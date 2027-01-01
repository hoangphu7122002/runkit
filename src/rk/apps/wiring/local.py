"""The gateway on one machine: SQLite for DynamoDB, a folder for S3, processes for sandboxes, an in-process walker for Step Functions."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from ...adapters.aws.s3_run_files import S3RunFiles
from ...adapters.aws.state_machine import compile_flow
from ...adapters.huggingface.hf_model_hub import HfModelHub
from ...adapters.local.folder_s3 import FolderS3
from ...adapters.local.local_sandbox_provider import LocalSandboxProvider
from ...adapters.local.sqlite_state_store import SqliteStateStore
from ...adapters.memory.fake_flow_runner import FakeFlowRunner
from ..light import main as light
from .build import build_controller
from .flows import read

HERE = Path(__file__).resolve()


def home() -> Path:
    return Path(os.environ.get("RK_LOCAL") or "~/.rk-local").expanduser()


def folder_s3() -> FolderS3:
    return FolderS3(home() / "s3")


class Runner(FakeFlowRunner):
    """Waits live in this process. After a restart an open flow counts as stopped; retry keeps its finished parts."""
    def status(self, handle):
        return super().status(handle) if handle in self.runs else "stopped"

    def stop(self, handle):
        if handle in self.runs:
            super().stop(handle)


class Places:
    ecs = False

    def __init__(self, s3):
        self.s3 = s3

    def run(self, place, event, memory_gib):
        light.run(event, light.Files("local", self.s3))

    def result(self, key):
        try:
            return json.loads(self.s3.get_object("local", key)["Body"].read())
        except self.s3.exceptions.NoSuchKey:
            return None


class Say:
    def send(self, text):
        print(f"  {text}", flush=True)


def shared_flows():
    inside = HERE.parents[1] / "flow" / "shared"                # in the installed package; else the repo
    return read(inside if inside.is_dir() else HERE.parents[4] / "flows")


def build_local(at_once: int = 2, notifier=None):
    """(controller, flow runner)"""
    s3, flows = folder_s3(), shared_flows()
    provider = LocalSandboxProvider(home(), lambda mode: [sys.executable, "-u", "-m", "rk.apps.local.box", mode], at_once=at_once)
    runner = Runner({n: json.loads(json.dumps(compile_flow(f))) for n, f in flows.items()})
    c = build_controller(provider, SqliteStateStore(home() / "state.db"), HfModelHub(), notifier or Say(), S3RunFiles("local", s3),
                         flows={"flows": flows, "runner": runner, "places": Places(s3)})
    runner.handle = c.fl.handle
    return c, runner
