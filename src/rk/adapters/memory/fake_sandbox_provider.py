"""A Modal that costs nothing, for tests and `RK_FAKE=1`."""
from __future__ import annotations

from ...core.cost.model.spending import Spending
from ...core.pool.model.sandbox import AccountDown, SandboxStatus
from ...core.pool.rules.terms import Terms


class FakeSandboxProvider:
    def __init__(self, credit: dict[str, float]):
        self.credit = dict(credit)
        self.boxes: dict[str, dict] = {}
        self.fail_create: dict[str, list] = {}   # account -> exceptions; ("after", exc) = created, then the reply is lost
        self.down: set[str] = set()
        self.month = 1e9

    def _up(self, account):
        if account in self.down:
            raise AccountDown("account does not answer")

    def accounts(self):
        return list(self.credit)

    def terms(self, account):
        return Terms()

    def month_usd(self):
        return self.month

    def credit_left(self, account):
        self._up(account)
        return self.credit[account]

    def create(self, account, request):
        plan = self.fail_create.get(account) or []
        todo = plan.pop(0) if plan else None
        if isinstance(todo, Exception):
            raise todo
        if any(b["name"] == request.name and b["account"] == account for b in self.boxes.values()):
            raise AssertionError(f"{request.name} created twice")
        sid = f"sb-{len(self.boxes) + 1}"
        self.boxes[sid] = {"account": account, "name": request.name, "status": SandboxStatus("running"), "request": request}
        if todo:
            raise todo[1]
        return sid

    def find(self, account, name):
        self._up(account)
        return next((i for i, b in self.boxes.items() if b["account"] == account and b["name"] == name), None)

    def status(self, account, sandbox):
        self._up(account)
        b = self.boxes.get(sandbox)
        return b["status"] if b else SandboxStatus("done", "lost")

    def stop(self, account, sandbox):
        self._up(account)
        self.end(sandbox, "user_terminated", 143)

    def running(self, account):
        self._up(account)
        return {b["name"]: i for i, b in self.boxes.items() if b["account"] == account and b["status"].state != "done"}

    def spending(self, account, start, end):
        self._up(account)
        used = round(30 - min(self.credit[account], 30), 2)
        return Spending(used, 30.0, 1.5, {start.strftime("%Y-%m-01"): used}, {"L4": used}, {"rk-pool": used})

    def billed(self, account):
        return {b["name"]: 0.5 for b in self.boxes.values() if b["account"] == account}

    def end(self, sandbox, reason="exited", code=0):
        if self.boxes[sandbox]["status"].state != "done":
            self.boxes[sandbox]["status"] = SandboxStatus("done", reason, code)

    def live(self, prefix=""):
        return [b["name"] for b in self.boxes.values() if b["status"].state != "done" and b["name"].startswith(prefix)]


class FakeHub:
    def __init__(self, sizes):
        self.sizes = sizes

    def size_gb(self, model):
        return self.sizes[model]

    def search(self, text, n=8):
        return [m for m in self.sizes if text.lower() in m.lower()][:n]


class ListNotifier:
    def __init__(self):
        self.sent: list[str] = []

    def send(self, text):
        self.sent.append(text)
