"""What happens to a job when its run ends, and which queued jobs may start. Pure."""
from __future__ import annotations

from ..model.job_spec import CANCELLED, FAILED, QUEUED, SUCCEEDED

# Modal's own termination reasons plus ours (lost, never_started)
RETRY = {"preempted", "platform_error", "scheduling_timeout", "memory_contention", "start_failed", "user_terminated",
         "lost", "never_started"}
FREE_RETRY = {"spend_limit", "queue_timeout"}     # not the job's fault and another account will take it


def after_run(reason: str, tries: int, max_attempts: int, stop: bool) -> tuple[str, int]:
    """(new state, tries used)."""
    if stop:
        return CANCELLED, tries
    if reason == "exited":
        return SUCCEEDED, tries
    if reason in FREE_RETRY:
        return QUEUED, tries
    tries += 1
    return (QUEUED if reason in RETRY and tries < max_attempts else FAILED), tries


def gate(job: dict, jobs: dict[str, dict]) -> str:
    """'go', 'wait' or 'dead' (something it depends on failed)."""
    states = [jobs.get(d, {}).get("state", "missing") for d in job["spec"].get("depends_on", [])]
    if any(s in (FAILED, CANCELLED, "missing") for s in states):
        return "dead"
    return "go" if all(s == SUCCEEDED for s in states) else "wait"


def order(jobs: list[dict]) -> list[dict]:
    return sorted(jobs, key=lambda j: (-j["spec"].get("priority", 0), j["created"], j["id"]))
