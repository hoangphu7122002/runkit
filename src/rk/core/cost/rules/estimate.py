"""From a short measured run to hours and dollars. Pure."""
from __future__ import annotations

from ...job.model.job_spec import QUOTA_GPUS, JobSpec

MARGIN = 1.25       # the hold: speed varies between machines, and checkpoints and evaluation take time too


def full_seconds(result: dict) -> float | None:
    """Seconds the whole job needs, from the worker's result.json; None when it showed no progress."""
    p = result.get("progress") or {}
    if p.get("rate") and p.get("total"):
        return p["before_s"] + p["total"] / p["rate"]
    if result.get("exit_code") == 0 and result.get("reason") != "measured":
        return float(result["seconds"])         # it simply finished
    return None


def estimate(spec: JobSpec, result: dict) -> dict:
    sec = full_seconds(result)
    if sec is None:
        return {"hours": None, "why": "no progress seen: print a tqdm bar or lines like 'progress 30/600'"}
    hours = max(sec / 3600, 1 / 60)
    hold = min(max(round(hours * MARGIN + 0.05, 2), 0.1), 24)
    s = JobSpec.from_dict({**spec.to_dict(), "hours": hold})
    quota = {"quota_hours": hold} if QUOTA_GPUS.intersection(s.gpu) else {}
    return {**quota, "hours": round(hours, 3), "usd": round(hours * s.usd_per_hour(), 2), "hold_hours": hold, "hold_usd": round(s.max_usd(), 2),
            "over_24h": hours * MARGIN > 24, "gpu_peak_mb": result.get("gpu_peak_mb"), "gpu_util": result.get("gpu_util_avg")}


def cheapest(options: list[dict]) -> str:
    ok = [o for o in options if o.get("usd") is not None and not o.get("over_24h") and not o.get("why")]
    return min(ok, key=lambda o: o["usd"])["gpu"] if ok else ""
