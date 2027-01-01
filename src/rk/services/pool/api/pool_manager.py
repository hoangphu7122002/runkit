from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from ....core.job.model.job_spec import JobSpec
from ....core.pool.model.sandbox import RunStatus


class PoolManager(Protocol):
    """Several accounts behind one door. No method takes or returns an account."""
    def start(self, run_id: str, spec: JobSpec, same_place_as: str = "") -> RunStatus:
        """Idempotent: the same run_id is the same run."""
    def check(self, run_id: str) -> RunStatus: ...
    def stop(self, run_id: str) -> RunStatus: ...
    def refusal(self, spec: JobSpec) -> str:
        """Why no account can ever run this job; "" when one could."""
    def too_dear(self, spec: JobSpec) -> str:
        """Why the credit left this month can never pay one attempt; "" when it can, or when it is not known."""
    def quote(self, spec: JobSpec) -> dict: ...
    def capacity(self) -> dict: ...
    def billed(self) -> dict[str, float]: ...
    def sweep(self, wanted: Callable[[str], bool] | None = None) -> list[str]: ...
