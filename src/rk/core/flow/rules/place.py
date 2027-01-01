"""Where a function step runs. Pure. A Lambda stops at 30 minutes; 20 leaves room for a wrong guess."""
from __future__ import annotations

LAMBDA_MINUTES, LAMBDA_GIB = 20, 2
ECS_MONTH_USD = 1.0
SIZES = [(1, 2), (1, 4), (2, 8), (4, 16), (8, 32)]                 # vCPU, GiB
ECS_VCPU_USD_H, ECS_GIB_USD_H, IPV4_USD_H = .04045, .00442, .005    # Singapore, Arm, on demand: Spot is cheaper


def size(memory_gib: float) -> tuple[int, int]:
    for s in SIZES:
        if s[1] >= memory_gib:
            return s
    raise ValueError(f"a function step has at most {SIZES[-1][1]} GiB: make it a job")


def ecs_usd(minutes: float, memory_gib: float) -> float:
    cpu, gib = size(memory_gib)
    return round((minutes + 1) / 60 * (cpu * ECS_VCPU_USD_H + gib * ECS_GIB_USD_H + IPV4_USD_H), 4)


def choose(place: str, minutes: float, memory_gib: float, ecs: bool, spent: float) -> str:
    if place not in ("auto", "lambda", "ecs"):
        raise ValueError(f"place must be auto, lambda or ecs, not {place!r}")
    light = minutes <= LAMBDA_MINUTES and memory_gib <= LAMBDA_GIB
    if place == "lambda" or place == "auto" and light:
        if not light:
            raise ValueError(f"{minutes:g} min and {memory_gib:g} GiB are too much for a Lambda ({LAMBDA_MINUTES} min, {LAMBDA_GIB} GiB)")
        return "lambda"
    if not ecs:
        raise ValueError("this step needs ECS, which is switched off: make it a job, or set enable_ecs")
    if spent + ecs_usd(minutes, memory_gib) > ECS_MONTH_USD:
        raise ValueError(f"ECS has used ${spent:.2f} of its ${ECS_MONTH_USD:.2f} this month: make it a job")
    return "ecs"
