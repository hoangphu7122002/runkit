from __future__ import annotations

from typing import Protocol


class RunAccess(Protocol):
    """Lets a machine that may hold no key read and write the files of ONE run."""
    def grant(self, run_id: str, body: dict, reads: list[str], folders: list[str], seconds: int) -> str:
        """Stores `body` plus the links this run needs, and returns one link to it. All of them die after `seconds`.
        reads: keys it may read; folders: prefixes whose present files it may read. NoCapacity when it cannot sign."""
    def tidy(self, run_id: str) -> None:
        """After the end: remove the grant and checkpoint files that no latest.json points at."""
