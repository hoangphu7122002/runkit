from __future__ import annotations

from datetime import datetime
from typing import Protocol

from ...cost.model.spending import Spending
from ..model.sandbox import Quota, SandboxRequest, SandboxStatus
from ..rules.terms import Terms


class SandboxProvider(Protocol):
    def accounts(self) -> list[str]: ...
    def terms(self, account: str) -> Terms:
        """What it can run and how it charges. Fixed, no IO."""
    def credit_left(self, account: str) -> float: ...
    def quota(self, account: str) -> Quota:
        """Only asked when the terms say `quota`."""
    def month_usd(self) -> float:
        """The most an account ever has: a larger job can never run."""
    def create(self, account: str, request: SandboxRequest) -> str: ...
    def find(self, account: str, name: str) -> str | None:
        """The sandbox with this name, running or finished."""
    def status(self, account: str, sandbox: str) -> SandboxStatus: ...
    def stop(self, account: str, sandbox: str) -> None: ...
    def billed(self, account: str) -> dict[str, float]:
        """What Modal metered in the last two days: sandbox name -> $."""
    def spending(self, account: str, start: datetime, end: datetime) -> Spending:
        """Everything the account used in this month, other apps included."""
    def running(self, account: str) -> dict[str, str]:
        """Our live sandboxes: name -> id."""
