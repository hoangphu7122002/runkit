"""Which cached models leave when a new one needs room. Pure."""
from __future__ import annotations

LIMIT_GB = 700      # of the free 1 TiB per workspace; old project volumes and four billed days after a delete need the rest
TARGET_GB = 550


class DoesNotFit(Exception):
    pass


def to_evict(models: dict[str, dict], need_gb: float, limit: float = LIMIT_GB, target: float = TARGET_GB) -> list[str]:
    """Least recently used first, down to `target`, never one that is in use, pinned or being downloaded."""
    total = sum(m["gb"] for m in models.values())
    if total + need_gb <= limit:
        return []
    out = []
    free = sorted((k for k, m in models.items() if m["state"] == "ready" and not m.get("used_by") and not m.get("pinned")),
                  key=lambda k: models[k]["last_used"])
    for k in free:
        if total + need_gb <= target:
            break
        out.append(k)
        total -= models[k]["gb"]
    if total + need_gb > limit:
        raise DoesNotFit(f"{need_gb:.0f} GB needed, {limit - total:.0f} GB can be freed")
    return out
