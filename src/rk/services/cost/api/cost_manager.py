from __future__ import annotations

from typing import Protocol

from ....core.job.model.job_spec import JobSpec


class CostManager(Protocol):
    def measure(self, spec: JobSpec, gpus: list[str], seconds: int) -> dict[str, str]:
        """Start one short run per GPU type; GPU -> job id. The same code and command is not measured twice."""
    def compare(self, spec: JobSpec, measured: dict[str, str]) -> dict: ...
    def month(self, month: str = "") -> dict:
        """The bill of a calendar month ("2026-12", "" = now), by day, GPU, app and project."""
    def project_month(self, project: str, month: str = "") -> dict:
        """The same month for one project, from the cost of its runs, by day, GPU and job."""
    def eta(self, run_id: str) -> dict | None: ...
