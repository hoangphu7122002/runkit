"""Which account runs a job. Pure."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..model.sandbox import AccountView

GPU_LIMIT = 10      # Modal Starter: GPUs at the same time per account
KEEP_USD = 1.00     # never plan below this: a provider without a spend limit charges for what is above the credit
CUT_USD = 0.50      # below this, running jobs are stopped and go on elsewhere: something outside the plan is spending
QUOTA_RUNS = 2      # Kaggle: batch GPU sessions at the same time per account


def fits(a: AccountView, usd: float, gpus: int, keep: float = KEEP_USD, hours: float = 0.0) -> bool:
    if a.hours_left is not None:
        return not a.resting and a.hours_left - a.held_hours - hours >= -1e-9 and a.held_runs < QUOTA_RUNS
    return not a.resting and a.free_usd - usd >= keep - 1e-9 and a.held_gpus + gpus <= GPU_LIMIT


def choose(views: list[AccountView], usd: float, gpus: int, exclude=frozenset(), have_models: dict[str, int] | None = None,
           keep: float = KEEP_USD, hours: float = 0.0) -> str | None:
    """Among accounts that fit: most of the job's models cached, then the LEAST free money, so that a full
    account stays free for a large job."""
    ok = [a for a in views if a.name not in exclude and fits(a, usd, gpus, keep, hours)]
    have = have_models or {}
    return min(ok, key=lambda a: (-have.get(a.name, 0), a.free_usd, a.name)).name if ok else None


def month_end(now: float) -> float:
    d = datetime.fromtimestamp(now, timezone.utc)
    return (d.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=5, second=0, microsecond=0).timestamp()
