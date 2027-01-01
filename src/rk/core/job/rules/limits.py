"""Limits of a project: GPUs at the same time and dollars a month. Pure. Without a record there is no limit."""
from __future__ import annotations

from ..model.job_spec import RUNNING, JobSpec

MARK = "limit of the project: "      # a job that waits for this must not hold up other projects


def over(spec: JobSpec, mine: list[dict], limit: dict | None, month_start: float) -> str:
    """`mine`: the other jobs of the project. '' = may start."""
    if not limit:
        return ""
    running = [r for r in mine if r["state"] == RUNNING]
    gpus = sum(JobSpec.stored(r["spec"]).gpus for r in running)
    if limit.get("gpus") is not None and spec.gpus and gpus + spec.gpus > limit["gpus"]:
        return f"{MARK}{gpus} of {limit['gpus']} GPUs in use"
    if limit.get("usd_month") is not None:
        used = sum(h["usd"] for r in mine for h in r.get("history", []) if h["at"] >= month_start)
        held = sum(JobSpec.stored(r["spec"]).max_usd() for r in running)
        if used + held + spec.max_usd() > limit["usd_month"]:
            return f"{MARK}${used:.2f} used and ${held:.2f} held of ${limit['usd_month']:.2f} this month"
    return ""
