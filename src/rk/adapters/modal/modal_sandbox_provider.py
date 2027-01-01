"""The only file that talks to Modal at run time (needs modal >= 1.7 for Sandbox.status)."""
from __future__ import annotations

import json
import os
import time
import tomllib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import modal
from modal import exception as mx

from ...core.cost.model.spending import Spending
from ...core.image.catalog import IMAGES
from ...core.pool.model.sandbox import AccountDown, NoCapacity, OutOfCredit, SandboxRequest, SandboxStatus, UnknownOutcome
from ...core.pool.rules.terms import Terms

APP = "rk-pool"
CREDIT_USD = 30.0           # included compute of the Starter plan, per month and workspace
ALLOWANCES = ("Free Storage", "Network Egress Allowance")
FREE_PARTS = {"Network Egress", "Volumes"}
CREDIT_WORDS = ("spend limit", "spending limit", "budget", "credit", "billing", "payment")


@dataclass(frozen=True)
class Account:
    name: str
    token_id: str = field(repr=False)
    token_secret: str = field(repr=False)


def load_accounts() -> list[Account]:
    """RK_MODAL_ACCOUNTS (JSON: name -> [id, secret], used on AWS), else every profile of ~/.modal.toml."""
    raw = os.environ.get("RK_MODAL_ACCOUNTS")
    if raw:
        return [Account(n, *v) for n, v in json.loads(raw).items()]
    prof = tomllib.loads((Path.home() / ".modal.toml").read_text())
    return [Account(n, p["token_id"], p["token_secret"]) for n, p in prof.items() if p.get("token_id")]


def _used(summary) -> float:
    """What counts against the credit: storage and network inside the free allowance do not."""
    return float(summary.metered_cost + sum(summary.adjustments.get(k, 0) for k in ALLOWANCES))


class ModalSandboxProvider:
    def __init__(self, accounts: list[Account] | None = None, credit_ttl: float = 60, owner: str = "test"):
        # Two gateways with separate state must never take each other's sandboxes for orphans
        self.owner = owner
        self.acc = {a.name: a for a in (accounts or load_accounts())}
        self._clients, self._apps, self._credit, self.ttl = {}, {}, {}, credit_ttl

    def _c(self, account: str):
        if account not in self._clients:
            a = self.acc[account]
            try:
                self._clients[account] = modal.Client.from_credentials(a.token_id, a.token_secret)
            except mx.Error as e:
                raise AccountDown(f"cannot reach the account: {type(e).__name__}") from None
        return self._clients[account]

    def _app(self, account: str):
        if account not in self._apps:
            c = self._c(account)
            try:
                self._apps[account] = modal.App.lookup(APP, client=c, create_if_missing=True)
            except mx.Error as e:
                raise AccountDown(f"cannot reach the account: {type(e).__name__}") from None
        return self._apps[account]

    def accounts(self):
        return list(self.acc)

    def terms(self, account):
        return Terms()

    def month_usd(self):
        return CREDIT_USD

    def credit_left(self, account):
        """What the credit still covers. metered_cost alone also counts storage that the free tier refunds."""
        hit = self._credit.get(account)
        if hit and time.time() - hit[0] < self.ttl:
            return hit[1]
        c = self._c(account)
        try:
            s = modal.Workspace.from_context(client=c).billing.summary()
        except mx.Error as e:
            raise AccountDown(f"no billing answer: {type(e).__name__}") from None
        left = CREDIT_USD - _used(s)
        self._credit[account] = (time.time(), left)
        return left

    def create(self, account, request: SandboxRequest):
        c, app = self._c(account), self._app(account)
        image = request.image if ":" in request.image else f"{request.image}:{IMAGES.get(request.image, {}).get('tag', 'v1')}"
        gpus = [f"{g}:{request.count}" if request.count > 1 else g for g in request.gpu]
        kw = {"gpu": gpus if len(gpus) > 1 else gpus[0]} if gpus else {}
        try:
            sb = modal.Sandbox.create(
                *request.argv, app=app, name=request.name, client=c, tags={"rk": self.owner, "run": request.name},
                image=modal.Image.from_name(f"rk-{image}", client=c),
                secrets=[modal.Secret.from_name("rk-keys", client=c), modal.Secret.from_name("hf", client=c),
                         *(modal.Secret.from_name(s, client=c) for s in request.secrets)],
                env=request.env, timeout=int(request.hours * 3600), # request = limit: Modal bills use above the request (16 cores by default), and the hold would not cover it
                cpu=(request.cpu, request.cpu), memory=(int(request.memory_gib * 1024),) * 2,
                volumes={"/cache": modal.Volume.from_name("rk-models", create_if_missing=True, version=2, client=c),
                         "/ckpt": modal.Volume.from_name("rk-ckpt", create_if_missing=True, version=2, client=c)}, **kw)
            return sb.object_id
        except mx.AlreadyExistsError:
            found = self.find(account, request.name)
            if found:
                return found
            raise UnknownOutcome("the name is taken but not found") from None
        except (mx.ResourceExhaustedError, mx.PermissionDeniedError) as e:
            text = str(e).lower()
            raise (OutOfCredit(str(e)) if any(w in text for w in CREDIT_WORDS) else NoCapacity(str(e)[:200])) from None
        except mx.AuthError as e:
            raise AccountDown(str(e)[:200]) from None
        except (mx.ConnectionError, mx.TimeoutError, mx.InternalError, mx.InternalFailure, mx.ServiceError) as e:
            raise UnknownOutcome(f"{type(e).__name__}: {str(e)[:200]}") from None
        except (mx.InvalidError, mx.NotFoundError, ValueError, TypeError):
            raise                           # the request itself is wrong
        except Exception as e:              # a broken connection has many names: look for the sandbox before anything else
            raise UnknownOutcome(f"{type(e).__name__}: {str(e)[:200]}") from None

    def find(self, account, name):
        c = self._c(account)
        self._app(account)
        try:
            return modal.Sandbox.from_name(APP, name, include_terminated=True, client=c).object_id
        except mx.NotFoundError:
            return None
        except mx.Error as e:
            raise AccountDown(f"{type(e).__name__}: {str(e)[:120]}") from None

    def status(self, account, sandbox):
        try:
            s = modal.Sandbox.from_id(sandbox, client=self._c(account)).status()
        except mx.NotFoundError:
            return SandboxStatus("done", "lost")
        except mx.Error as e:
            raise AccountDown(f"{type(e).__name__}: {str(e)[:120]}") from None
        if s.state_name == "terminated":
            return SandboxStatus("done", s.termination_reason_name or "lost", s.exit_code)
        return SandboxStatus("running" if s.is_running else "starting")

    def stop(self, account, sandbox):
        try:
            modal.Sandbox.from_id(sandbox, client=self._c(account)).terminate(wait=True)
        except mx.NotFoundError:
            pass
        except mx.Error as e:
            raise AccountDown(f"{type(e).__name__}: {str(e)[:120]}") from None

    def billed(self, account):
        since = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(days=2)
        try:
            groups = self._app(account).sandboxes.stats(since=since, group_by_tags=["run"])
            return {g.tags["run"]: float(g.cost) for g in groups if g.tags.get("run")}
        except mx.Error as e:
            raise AccountDown(f"{type(e).__name__}: {str(e)[:120]}") from None

    def spending(self, account, start, end):
        """The summary is exact; the report says where it went. Whole days come by day, the last ones by hour (a report
        by day leaves out the running day; one by hour spans 7 days at most)."""
        now = datetime.now(timezone.utc)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            b = modal.Workspace.from_context(client=self._c(account)).billing
            s = b.summary(start.strftime("%Y-%m"))
            rows = b.report(start=start, end=min(end, today), resolution="d") if start < today else []
            if today < end:
                rows = [*rows, *b.report(start=today, end=min(end, now + timedelta(hours=1)), resolution="h")]
        except mx.Error as e:
            raise AccountDown(f"no billing answer: {type(e).__name__}") from None
        days, parts, apps = defaultdict(float), defaultdict(float), defaultdict(float)
        for r in rows:
            for name, usd in r.cost_by_resource.items():
                if name in FREE_PARTS:
                    continue
                days[r.interval_start.strftime("%Y-%m-%d")] += float(usd)
                parts[name] += float(usd)
                apps[r.description] += float(usd)
        free = -sum(float(s.adjustments.get(k, 0)) for k in ALLOWANCES)
        return Spending(_used(s), CREDIT_USD, free, dict(days), dict(parts), dict(apps))

    def running(self, account):
        c, app = self._c(account), self._app(account)
        try:
            boxes = list(modal.Sandbox.list(app_id=app.app_id, tags={"rk": self.owner}, client=c))
            with ThreadPoolExecutor(8) as ex:
                tags = list(ex.map(lambda s: s.get_tags(), boxes))
            return {t["run"]: s.object_id for s, t in zip(boxes, tags) if t.get("run")}
        except mx.Error as e:
            raise AccountDown(f"{type(e).__name__}: {str(e)[:120]}") from None

