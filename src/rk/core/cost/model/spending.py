"""What one account used in one month, as the provider metered it."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Spending:
    used: float                     # what counts against the credit
    credit: float                   # what the month includes
    free: float = 0.0               # metered, but covered by a free allowance: storage, network
    days: dict[str, float] = field(default_factory=dict)        # "2026-12-31" (UTC) -> $
    parts: dict[str, float] = field(default_factory=dict)       # "H100", "CPU", "Memory" -> $
    apps: dict[str, float] = field(default_factory=dict)        # deployed app -> $
