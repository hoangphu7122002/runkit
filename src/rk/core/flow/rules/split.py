"""How many shards, from a measured speed. Pure.

Short shards lose little when a machine dies but load the model again and again; long ones the other way round."""
from __future__ import annotations

import math

MOST = 40           # GPUs of the pool


def shards(hours: float, target_minutes: float, most: int = MOST) -> int:
    """`hours`: the whole work on one machine."""
    if hours <= 0 or target_minutes <= 0:
        raise ValueError("hours and target_minutes must be above 0")
    return max(1, min(math.ceil(hours * 60 / target_minutes - 1e-9), int(most), MOST))


def hold_hours(hours: float, n: int) -> float:
    """What one shard may take: half as much again as its share, plus 15 minutes to start and load a model."""
    return round(min(hours / n * 1.5 + .25, 24), 2)


def too_many_failed(failed: int, total: int, tolerate: float) -> bool:
    return total == 0 or failed / total > tolerate + 1e-9
