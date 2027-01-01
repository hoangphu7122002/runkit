"""Values passed between the pool and a sandbox provider."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AccountView:
    name: str
    credit_left: float
    held_usd: float = 0.0
    held_gpus: int = 0
    resting: bool = False       # out of credit until the reset, or not answering
    hours_left: float | None = None     # set: this account costs hours of a weekly GPU quota, not dollars
    held_hours: float = 0.0
    held_runs: int = 0
    holds: tuple[tuple[str, float], ...] = ()     # (run, dollars held)
    down: bool = False          # it did not answer: its money is unknown
    settling_usd: float = 0.0   # finished runs that the bill may not show yet, already taken off credit_left

    @property
    def free_usd(self) -> float:
        return self.credit_left - self.held_usd


@dataclass(frozen=True)
class Quota:
    """The week of an account that costs GPU hours."""
    hours_left: float           # not used yet, running sessions included
    hours_reserved: float       # set aside by the provider for running sessions
    hours_total: float
    resets_at: float            # Unix seconds


@dataclass(frozen=True)
class SandboxRequest:
    name: str
    argv: list[str]
    image: str
    gpu: list[str] = field(default_factory=list)
    count: int = 1
    hours: float = 1.0
    cpu: float = 2.0
    memory_gib: float = 16.0
    env: dict[str, str] = field(default_factory=dict)
    secrets: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SandboxStatus:
    state: str                  # starting | running | done
    reason: str = ""
    exit_code: int | None = None


@dataclass(frozen=True)
class RunStatus:
    """All that callers of the pool ever see."""
    state: str                  # full | starting | warming | running | done
    reason: str = ""
    exit_code: int | None = None
    usd: float = 0.0


class NoCapacity(Exception):
    """Refused for lack of machines or quota: NOT accepted."""


class OutOfCredit(Exception):
    """The account cannot spend more this month: NOT accepted."""


class AccountDown(Exception):
    """Bad token, or the account does not answer a read."""


class UnknownOutcome(Exception):
    """The create call broke: the sandbox may or may not exist."""
