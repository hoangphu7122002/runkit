"""What keeps the order of steps and waits. AWS: Step Functions."""
from __future__ import annotations

from typing import Protocol


class FlowRunner(Protocol):
    def start(self, flow: str, version: int | None, execution: str, body: dict) -> tuple[str, int | None]:
        """(handle, version). The same execution name twice is the same execution."""
    def status(self, handle: str) -> str:
        """running | succeeded | failed | stopped"""
    def stop(self, handle: str) -> None: ...
    def answer(self, token: str, body: dict) -> bool:
        """False: nobody waits for this token any more."""


class Places(Protocol):
    """Where function steps run. They only read and write files: no state, no tokens."""
    ecs: bool
    def run(self, place: str, event: dict, memory_gib: float) -> None: ...
    def result(self, key: str) -> dict | None: ...
