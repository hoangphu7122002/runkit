"""The only use case that knows there are several accounts.

Records: runs/<run_id> (where a run lives) and accounts/<name> (holds of money and GPUs).
Order of writes, each step safe to die after:
  1. runs/<id>: account, state=launching      says where to look
  2. accounts/<name>: hold, atomic            never two launches on the same dollar
  3. models cached, then create(name=<id>)    the provider never makes a second sandbox with this name
  4. runs/<id>: state=running, sandbox id
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from ....core.job.model.job_spec import JobSpec
from ....core.kernel.ports.state_store import Conflict, StateStore, update
from ....core.pool.model.sandbox import AccountDown, AccountView, NoCapacity, OutOfCredit, Quota, RunStatus, SandboxRequest, UnknownOutcome
from ....core.pool.ports.sandbox_provider import SandboxProvider
from ....core.pool.rules.choose import CUT_USD, GPU_LIMIT, KEEP_USD, QUOTA_RUNS, choose, fits, month_end
from ....core.pool.rules.terms import offer, quota_first
from ...cache.api.model_cache_manager import ModelCacheManager

GRACE_S = 120               # another process may still be inside create()
SETTLE_S = 3600             # billing lags: count a finished run ourselves meanwhile. 3 h counted $50 twice on 2026-12-31
OVERTIME_S = 900            # a sandbox cannot outlive its hours: after them and this, no answer means gone
SILENT_S = 600              # an account that long without an answer: tell the user
QUEUE_REST_S = 3600         # after a run waited too long in a provider's queue: the next choice gets its turn
TO_WORKER = {"command", "setup", "bundle", "checkpoint_dir", "checkpoint_store", "outputs", "partial_outputs", "hf_repo", "idle_minutes", "gpu", "inputs_from",
             "measure_seconds", "stall_minutes", "count"}
LIVE = ("launching", "warming", "running")
FULL = RunStatus("full", "no account has the money or the GPUs free")
FULL_QUOTA = "no GPU hours of the weekly quota left, or all its sessions are busy"


class DefaultPoolManager:
    def __init__(self, provider: SandboxProvider, store: StateStore, cache: ModelCacheManager, clock, notifier,
                 worker_argv: list[str], keep: float = KEEP_USD):
        self.p, self.store, self.cache, self.clock, self.notifier = provider, store, cache, clock, notifier
        self.argv, self.keep = worker_argv, keep

    # ---- one run -----------------------------------------------------------------------------------------

    def start(self, run_id, spec, same_place_as=""):
        r, v = self.store.get(f"runs/{run_id}")
        if r and r["state"] != "none":
            return self.check(run_id)
        offers, refused = self._offers(spec)
        tried, last = set(), ""
        only = (self.store.get(f"runs/{same_place_as}")[0] or {}).get("account") if same_place_as else None
        if only not in self.p.accounts():    # that account was removed: better from the start than never
            only = None
        have = {a: self.cache.have(a, spec.models) for a in offers} if spec.models else {}
        while True:
            views = [x for x in self._views(offers) if only in (None, x.name)]
            name = self._pick(views, offers, tried, have, quota_first(spec))
            if name is None:
                if r and r["state"] != "none":
                    self.store.put(f"runs/{run_id}", {**r, "state": "none"}, v)
                only_quota = all(self.p.terms(a).quota for a in offers) and offers
                why = last or (FULL_QUOTA if only_quota else FULL.reason)
                return RunStatus("full", "; ".join([why, *refused]))
            tried.add(name)
            mine = offers[name]
            r = {"id": run_id, "spec": mine.to_dict(), "state": "launching", "account": name, "at": self.clock(), "sandbox": ""}
            v = self.store.put(f"runs/{run_id}", r, v)
            if not self._hold(name, run_id, mine):
                continue
            out = self._launch(r, v, mine)
            if isinstance(out, RunStatus):
                return out
            last = out                       # refused here: the next account may take it
            r, v = self.store.get(f"runs/{run_id}")

    def _offers(self, spec: JobSpec) -> tuple[dict[str, JobSpec], list[str]]:
        """(account -> the job as it would run there, why the other accounts cannot take it)."""
        asked = {a: offer(self.p.terms(a), spec) for a in self.p.accounts()}
        return {a: s for a, (s, _) in asked.items() if s}, sorted({why for _, why in asked.values() if why})

    def refusal(self, spec):
        offers, refused = self._offers(spec)
        most = self.p.month_usd() - self.keep
        if offers and spec.max_usd() > most and not any(self.p.terms(a).quota for a in offers):
            return f"one attempt costs up to ${spec.max_usd():.2f}; no account ever has more than ${most:.2f}: fewer hours or GPUs"
        return "" if offers or not self.p.accounts() else "; ".join(refused) or f"no account offers {'/'.join(spec.gpu)}"

    def too_dear(self, spec):
        offers, _ = self._offers(spec)
        return self._too_dear(spec, offers, self._views(offers))

    def _too_dear(self, spec, offers, views) -> str:
        if not offers or any(a.down or a.hours_left is not None for a in views):
            return ""                       # free hours could take it, or an account did not say what it has
        most = max(max(a.credit_left + a.settling_usd for a in views) - self.keep, 0)
        return "" if spec.max_usd() <= most else (f"one attempt costs up to ${spec.max_usd():.2f}, but one job can get at most ${most:.2f} "
                                                  "of this month's credit, even when nothing else runs: fewer hours or a smaller GPU")

    def _pick(self, views: list[AccountView], offers, tried, have, quota_before_money: bool) -> str | None:
        """Free hours and dollars do not compare: the order of the job's GPU list says which comes first."""
        for quota in ((True, False) if quota_before_money else (False, True)):
            lane = [x for x in views if (x.hours_left is not None) is quota]
            if lane:
                s = offers[lane[0].name]        # the same terms, so the same job, in the whole lane
                name = choose(lane, s.max_usd(), s.gpus, tried, have, self.keep, s.hours)
                if name:
                    return name
        return None

    def _launch(self, r: dict, v, spec: JobSpec) -> RunStatus | str:
        """A status, or a string: why this account refused."""
        rid, acc = r["id"], r["account"]
        if spec.models:
            try:
                why = self.cache.ensure(acc, spec.models, rid)
            except AccountDown as e:
                self._release(acc, rid, 0)
                return str(e)
            if why == "warming":
                if r["state"] != "warming":
                    self.store.put(f"runs/{rid}", {**r, "state": "warming"}, v)
                return RunStatus("warming", "downloading models on a CPU machine")
            if why:
                return self._end(r, v, "bad_request", None, 0, why)
        if r["state"] != "launching":        # from now on a crash must look for a sandbox, not for a download
            r = {**r, "state": "launching", "at": self.clock()}
            v = self.store.put(f"runs/{rid}", r, v)
        env = {**spec.env, "RK_RUN": rid, "RK_SPEC": json.dumps({k: v for k, v in r["spec"].items() if k in TO_WORKER})}
        try:
            sid = self.p.create(acc, SandboxRequest(rid, self.argv, spec.image, spec.gpu, spec.count, spec.hours, spec.cpu,
                                                    spec.memory_gib, env, list(spec.secrets)))
        except NoCapacity as e:
            self._release(acc, rid, 0)
            return f"no capacity: {e}"
        except OutOfCredit:
            self._release(acc, rid, 0)
            self._rest(acc)
            return "out of credit"
        except UnknownOutcome as e:
            return RunStatus("starting", f"no answer to the launch, will look for it: {e}")
        except AccountDown as e:
            self._release(acc, rid, 0)
            return str(e)
        except Exception as e:               # our own mistake (bad image name): another account would not help
            return self._end(r, v, "bad_request", None, 0, f"{type(e).__name__}: {str(e)[:300]}")
        self.store.put(f"runs/{rid}", {**r, "state": "running", "sandbox": sid, "started": self.clock()}, v)
        return RunStatus("running")

    def check(self, run_id):
        r, v = self.store.get(f"runs/{run_id}")
        if r is None or r["state"] == "none":
            return RunStatus("full")
        if r["state"] == "done":
            return RunStatus("done", r["reason"], r["exit_code"], r["usd"])
        acc, spec = r["account"], JobSpec.stored(r["spec"])
        if acc not in self.p.accounts():     # removed from the settings: nobody can ask about this run any more
            return self._end(r, v, "lost", None, 0)
        try:
            if r["state"] == "warming":
                out = self._launch(r, v, spec)
                return self._again(run_id) if isinstance(out, str) else out
            if r["state"] == "launching":
                sid = self.p.find(acc, run_id)
                if not sid:
                    if self.clock() - r["at"] < GRACE_S:
                        return RunStatus("starting")
                    return self._end(r, v, "never_started", None, 0)
                r = {**r, "state": "running", "sandbox": sid, "started": r["at"]}
                v = self.store.put(f"runs/{run_id}", r, v)
            st = self.p.status(acc, r["sandbox"])
        except AccountDown as e:             # not proof that the run died, until its hours are over
            if self.clock() - r.get("started", r["at"]) > spec.hours * 3600 + OVERTIME_S:
                return self._end(r, v, "lost", None, spec.max_usd())
            return RunStatus("running", str(e))
        if st.state != "done":
            return RunStatus("running" if st.state == "running" else "starting")
        if r.get("cut") and st.reason != "exited":
            st = replace(st, reason="spend_limit")
        if st.reason == "spend_limit":
            self._rest(acc)
        if st.reason == "queue_timeout":
            update(self.store, f"accounts/{acc}", lambda a: {**a, "rest_until": self.clock() + QUEUE_REST_S})
        cost = min(spec.usd_per_hour() * (self.clock() - r["started"]) / 3600, spec.max_usd())
        return self._end(r, v, st.reason, st.exit_code, cost)

    def _again(self, run_id) -> RunStatus:
        r, v = self.store.get(f"runs/{run_id}")
        self.cache.release(r["account"], run_id)
        self.store.put(f"runs/{run_id}", {**r, "state": "none"}, v)
        return RunStatus("full")

    def _end(self, r, v, reason, code, usd, detail="") -> RunStatus:
        usd = round(usd, 4)
        self.store.put(f"runs/{r['id']}", {**r, "state": "done", "reason": detail or reason, "exit_code": code, "usd": usd,
                                           "ended": self.clock()}, v)
        self._release(r["account"], r["id"], usd)
        self.cache.release(r["account"], r["id"])
        return RunStatus("done", detail or reason, code, usd)

    def stop(self, run_id):
        r, v = self.store.get(f"runs/{run_id}")
        if r and r["state"] == "warming":
            return self._end(r, v, "user_terminated", None, 0)
        if r and r["state"] == "launching":
            self.check(run_id)
            r, v = self.store.get(f"runs/{run_id}")
        if r and r["state"] == "running" and r["account"] in self.p.accounts():
            try:
                self.p.stop(r["account"], r["sandbox"])
            except AccountDown as e:
                return RunStatus("running", f"to be stopped, but {e}")
        return self.check(run_id)

    def locate(self, run_id) -> tuple[str, str]:
        """For the shell and log commands of the wiring only."""
        r = self.store.get(f"runs/{run_id}")[0] or {}
        return r.get("account", ""), r.get("sandbox", "")

    # ---- money and GPUs ----------------------------------------------------------------------------------

    def quote(self, spec):
        offers, refused = self._offers(spec)
        views = self._views(offers)
        refused = refused if not offers else [w for w in (*refused, self._too_dear(spec, offers, views)) if w]
        out = {"max_usd": round(spec.max_usd(), 2), "usd_per_hour": round(spec.usd_per_hour(), 2),
               "fits_now": self._pick(views, offers, set(), {}, quota_first(spec)) is not None}
        if any(self.p.terms(a).quota for a in offers):
            out["quota_hours"] = spec.hours
        return out | ({"refused": "; ".join(refused)} if refused else {})

    def capacity(self):
        views = self._views()
        up = [a for a in views if not a.resting]
        paid, free_hours = [a for a in up if a.hours_left is None], [a for a in up if a.hours_left is not None]
        free = [max(a.free_usd - self.keep, 0) for a in paid]
        out = {"usd": round(sum(free), 2), "largest_job_usd": round(max(free, default=0), 2),
               "gpus": sum(max(GPU_LIMIT - a.held_gpus, 0) for a in paid)}
        every = [a for a in views if a.hours_left is None]
        credit, held, settling = (round(sum(f(a) for a in every), 2) for f in (
            lambda a: a.credit_left + a.settling_usd, lambda a: a.held_usd, lambda a: a.settling_usd))
        out |= {"credit_usd": credit, "held_usd": held, "settling_usd": settling,
                "holds": [{"job": run.rsplit("-", 1)[0], "usd": round(usd, 2)} for a in every for run, usd in sorted(a.holds, key=lambda h: -h[1])],
                "reserve_usd": round(credit - held - settling - out["usd"], 2)}
        quotas = [a for a in self.p.accounts() if self.p.terms(a).quota]
        if quotas:                              # hours, never mixed into the dollars
            left = [max(a.hours_left - a.held_hours, 0) for a in free_hours]
            out["quota"] = {"gpu": "/".join(sorted({g for a in quotas for g in self.p.terms(a).gpus})), "hours_left": round(sum(left), 2),
                            "largest_job_hours": round(min(max(left, default=0), max(self.p.terms(a).max_hours for a in quotas)), 2),
                            "runs_free": sum(max(QUOTA_RUNS - a.held_runs, 0) for a in free_hours)}
        return out

    def _view(self, name: str, a: dict, left: float | Quota) -> AccountView:
        now, holds = self.clock(), a.get("holds", {})
        if isinstance(left, Quota):
            held = max(sum(h.get("hours", 0) for h in holds.values()), left.hours_reserved)     # sessions by hand count too
            return AccountView(name, 0.0, resting=now < a.get("rest_until", 0), hours_left=left.hours_left, held_hours=held, held_runs=len(holds))
        recent = sum(s["usd"] for s in a.get("settled", []) if now - s["at"] < SETTLE_S)
        return AccountView(name, left - recent, sum(h["usd"] for h in holds.values()), sum(h["gpus"] for h in holds.values()),
                           now < a.get("rest_until", 0), settling_usd=recent, holds=tuple((run, h["usd"]) for run, h in holds.items()))

    def _views(self, names=None) -> list[AccountView]:
        """names: only the accounts that can take the job, so that one provider's silence never delays another's jobs."""
        out = []
        for name, left in self._ask(self._left, names).items():
            out.append(AccountView(name, 0.0, resting=True, down=True, hours_left=0.0 if self.p.terms(name).quota else None) if left is None else
                       self._view(name, self.store.get(f"accounts/{name}")[0] or {}, left))
        return out

    def _left(self, account: str) -> float | Quota:
        return self.p.quota(account) if self.p.terms(account).quota else self.p.credit_left(account)

    def _ask(self, question, names=None) -> dict:
        """The same read from every account at once; None from one that does not answer."""
        def one(a):
            try:
                return question(a)
            except AccountDown:
                return None
        names = list(self.p.accounts() if names is None else names)
        with ThreadPoolExecutor(8) as ex:
            return dict(zip(names, ex.map(one, names)))

    def _hold(self, account, run_id, spec: JobSpec) -> bool:
        usd, gpus = spec.max_usd(), spec.gpus
        try:
            left = self._left(account)
        except AccountDown:
            return False

        def f(a):
            if run_id in a.get("holds", {}) or not fits(self._view(account, a, left), usd, gpus, self.keep, spec.hours):
                return None
            a.setdefault("holds", {})[run_id] = {"usd": usd, "gpus": gpus, "at": self.clock(), **({"hours": spec.hours} if isinstance(left, Quota) else {})}
            return a
        return run_id in ((update(self.store, f"accounts/{account}", f) or {}).get("holds") or {})

    def _release(self, account, run_id, usd) -> None:
        def f(a):
            if run_id not in a.get("holds", {}):
                return None
            now = self.clock()
            del a["holds"][run_id]
            a["settled"] = [s for s in a.get("settled", []) if now - s["at"] < SETTLE_S] + ([{"usd": usd, "at": now}] if usd else [])
            return a
        update(self.store, f"accounts/{account}", f)

    def _rest(self, account) -> None:
        """An hour at a time: the limit may belong to a month that just ended, and an empty account fails the credit
        check anyway."""
        now, told = self.clock(), []

        def f(a):
            told[:] = [now - a.get("rest_told", 0) < 86400]
            return {**a, "rest_until": min(month_end(now), now + 3600), "rest_told": a["rest_told"] if told[0] else now}
        update(self.store, f"accounts/{account}", f)
        if not told[0]:
            self.notifier.send("💤 one account is out of credit; its jobs go elsewhere or wait for the monthly reset")

    def spending(self, start, end):
        """One entry per paid account, in a fixed order and without its name; None = it does not answer."""
        paid = [a for a in self.p.accounts() if not self.p.terms(a).quota]
        return list(self._ask(lambda a: self.p.spending(a, start, end), paid).values())

    def billed(self):
        out: dict[str, float] = {}
        for bill in self._ask(self.p.billed).values():
            out.update(bill or {})
        return out

    def guard(self) -> list[str]:
        """Every hold covers the most a run can cost, so the credit should never run out. It still can when somebody
        spends outside the gateway. Then stop our runs before the provider charges a card; each goes on from its
        checkpoint on another account, without losing an attempt."""
        cut = []
        for acc in self.p.accounts():
            runs = (self.store.get(f"accounts/{acc}")[0] or {}).get("holds", {})
            if self.p.terms(acc).quota or not runs:
                continue
            try:
                if self.p.credit_left(acc) >= CUT_USD:
                    continue
                for rid in runs:
                    r = update(self.store, f"runs/{rid}", lambda x: {**x, "cut": True} if x.get("state") == "running" else None)
                    if r and r.get("cut"):          # written first: whoever sees the end knows why
                        self.p.stop(acc, r["sandbox"])
                        cut.append(rid)
            except AccountDown:
                continue
        if cut:
            self.notifier.send(f"🛑 credit of one account is almost gone: {len(cut)} run(s) stopped there, they go on elsewhere")
        return cut

    # ---- things a dead process can leave behind ----------------------------------------------------------

    def sweep(self, wanted=None):
        """Free holds and models of runs that moved on; stop what nobody wants. A record is always written before its
        sandbox, so a sandbox without a live record is an orphan. `wanted(run id)`: does its job still ask for it? A
        job stopped in the middle of a launch leaves a live record that nobody asks for."""
        done = []
        boxes = self._ask(self.p.running)       # before the records: a record is always older than its sandbox
        for acc in self.p.accounts():
            self._silent(acc, boxes[acc] is None)
            try:
                done += self._sweep_one(acc, boxes[acc] or {}, wanted or (lambda rid: True))
                self.cache.follow_all(acc)
            except AccountDown:
                continue
        return done

    def _sweep_one(self, acc, boxes, wanted) -> list[str]:
        done, seen = [], {}

        def state(rid) -> str:
            """live | unwanted | over"""
            if rid not in seen:
                r = self.store.get(f"runs/{rid}")[0]
                seen[rid] = "over" if not r or r["account"] != acc or r["state"] not in LIVE else \
                    "live" if self.clock() - r["at"] <= GRACE_S or wanted(rid) else "unwanted"
            return seen[rid]
        a = self.store.get(f"accounts/{acc}")[0] or {}
        used = {u for m in (self.store.get(f"cache/{acc}")[0] or {}).get("models", {}).values() for u in m.get("used_by", [])}
        for rid in {*a.get("holds", {}), *boxes}:
            if state(rid) == "unwanted":
                self.stop(rid)                  # ends the record and frees the hold too
                done.append(f"unwanted {rid}")
        for rid, h in a.get("holds", {}).items():
            if self.clock() - h["at"] > GRACE_S and state(rid) == "over":
                r = self.store.get(f"runs/{rid}")[0] or {}
                self._release(acc, rid, r.get("usd", 0) if r.get("account") == acc and r.get("state") == "done" else 0)
                done.append(f"hold {rid}")
        for rid in used:
            if state(rid) == "over":
                self.cache.release(acc, rid)
        for name, sid in boxes.items():
            if state(name) == "over" and not self.cache.owns(acc, name):
                self.p.stop(acc, sid)
                done.append(f"sandbox {name}")
        return done

    def _silent(self, acc: str, silent: bool) -> None:
        since = (self.store.get(f"accounts/{acc}")[0] or {}).get("silent_since", 0)
        now = self.clock()
        if silent and not since:
            update(self.store, f"accounts/{acc}", lambda a: {**a, "silent_since": now})
        elif silent and 0 < since < now - SILENT_S:
            update(self.store, f"accounts/{acc}", lambda a: {**a, "silent_since": -1})      # told once
            self.notifier.send("⚠️ one account has not answered for 10 minutes; its jobs go on, their state is unknown")
        elif not silent and since:
            update(self.store, f"accounts/{acc}", lambda a: {**a, "silent_since": 0})


__all__ = ["Conflict", "DefaultPoolManager"]
