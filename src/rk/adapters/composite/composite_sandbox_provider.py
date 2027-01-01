"""Several providers as one: each call goes to the provider that has the account."""
from __future__ import annotations

from ...core.pool.ports.sandbox_provider import SandboxProvider


class CompositeSandboxProvider:
    def __init__(self, providers: list[SandboxProvider]):
        self.by_account = {a: p for p in providers for a in p.accounts()}
        if len(self.by_account) != sum(len(p.accounts()) for p in providers):
            raise ValueError("two providers have an account of the same name")

    def accounts(self): return list(self.by_account)
    def terms(self, account): return self.by_account[account].terms(account)
    def credit_left(self, account): return self.by_account[account].credit_left(account)
    def quota(self, account): return self.by_account[account].quota(account)
    def month_usd(self): return max(p.month_usd() for p in set(self.by_account.values()))
    def create(self, account, request): return self.by_account[account].create(account, request)
    def find(self, account, name): return self.by_account[account].find(account, name)
    def status(self, account, sandbox): return self.by_account[account].status(account, sandbox)
    def stop(self, account, sandbox): return self.by_account[account].stop(account, sandbox)
    def billed(self, account): return self.by_account[account].billed(account)
    def spending(self, account, start, end): return self.by_account[account].spending(account, start, end)
    def running(self, account): return self.by_account[account].running(account)

    @property
    def acc(self):
        """`rk shell` reads the Modal tokens here."""
        return {k: v for p in self.by_account.values() for k, v in getattr(p, "acc", {}).items()}
