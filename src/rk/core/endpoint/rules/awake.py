"""How long an endpoint was awake today, from the requests alone: the provider's bill comes later and per account."""
from __future__ import annotations

from datetime import datetime, timezone

TAIL_S = 60         # Modal keeps a container about a minute longer than asked (measured on an earlier project)


def day(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")


def begin(u: dict, now: float, idle_s: float) -> dict:
    """A request arrives. `until` = when the container would fall asleep if nothing else came."""
    u = {"requests": 0, "awake_s": 0.0, "wakes": 0, "tokens_in": 0, "tokens_out": 0, "errors": 0, "until": 0.0, **u}
    tail = idle_s + TAIL_S
    if now >= u["until"]:
        u["wakes"] += 1
        u["awake_s"] += tail
        u["woke"] = now
    else:
        u["awake_s"] += now + tail - u["until"]
    u["until"], u["requests"] = max(u["until"], now + tail), u["requests"] + 1
    return u


KEEP = 100          # newest measurements per day: enough for a median and a 95th percentile, small enough for one record


def cold(u: dict) -> bool:
    """Nobody has got an answer since it woke: a request now measures the start, not the speed."""
    return u.get("answered", 0) < u.get("woke", 0)


def percentile(values: list[float], share: float) -> float | None:
    v = sorted(values)
    return v[min(int(share * len(v)), len(v) - 1)] if v else None


def finish(u: dict, now: float, idle_s: float, ok: bool, tokens_in: int = 0, tokens_out: int = 0, took: dict | None = None) -> dict:
    """The answer is complete: the idle time starts only now."""
    lists = {k: [*u.get(k, []), round(v, 3)][-KEEP:] for k, v in (took or {}).items()} if ok else {}
    more = max(now + idle_s + TAIL_S - u.get("until", 0), 0)
    return {**u, **lists, **({"answered": now} if ok else {}), "until": u.get("until", 0) + more, "awake_s": u.get("awake_s", 0) + more, "errors": u.get("errors", 0) + (not ok),
            "tokens_in": u.get("tokens_in", 0) + tokens_in, "tokens_out": u.get("tokens_out", 0) + tokens_out}
