"""Calendar months in UTC: the provider bills, and gives new credit, by them."""
from __future__ import annotations

import re
from datetime import datetime, timezone


def bounds(month: str, now: float) -> tuple[str, datetime, datetime]:
    """("2026-12", first moment, first moment of the next month). "" = the month of `now`."""
    month = month or datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")
    if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", month):
        raise ValueError("month must look like 2026-12")
    y, m = map(int, month.split("-"))
    start = datetime(y, m, 1, tzinfo=timezone.utc)
    if start.timestamp() > now:
        raise ValueError(f"{month} has not started")
    return month, start, datetime(y + m // 12, m % 12 + 1, 1, tzinfo=timezone.utc)
