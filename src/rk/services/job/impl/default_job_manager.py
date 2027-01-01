"""The queue: submit, order, retry, chain. Knows runs, never accounts. Record: jobs/<id>.

Two weeks after its end a job moves to archive/<id>: a tick reads every record under jobs/, once a minute."""
from __future__ import annotations

import re
import traceback
import uuid

from ....core.cost.rules.month import bounds
from ....core.job.model.job_spec import CANCELLED, FAILED, QUEUED, RUNNING, SUCCEEDED, TERMINAL, JobSpec
from ....core.job.rules.limits import MARK, over
from ....core.job.rules.next_state import after_run, gate, order
from ....core.kernel.ports.state_store import Conflict, StateStore, update
from ...pool.api.pool_manager import PoolManager

WORKER_ERROR = 70           # the worker itself broke
GUARD = 75                  # exit code of the worker when its idle or stall guard stopped the job
ARCHIVE_S = 14 * 86400
ARCHIVE_PER_TICK = 20
WORDS = {"failed": "command failed", "bad_request": "refused at launch", "lost": "the machine is gone", "never_started": "never started"}
ICON = {SUCCEEDED: "✅", FAILED: "❌", CANCELLED: "⏹"}


class TickFailed(RuntimeError):
    """Raised at the END of a tick in which something broke: everything else was done, and the alarm still hears of it."""


class DefaultJobManager:
    def __init__(self, pool: PoolManager, store: StateStore, clock, notifier, drop_checkpoints=lambda job_id: None):
        self.pool, self.store, self.clock, self.notifier = pool, store, clock, notifier
        self.drop_checkpoints = drop_checkpoints

    def submit(self, spec, job_id=None):
        slug = re.sub(r"[^a-z0-9]+", "-", spec.name.lower()).strip("-")[:32].strip("-") or "job"
        job_id = job_id or f"{slug}-{uuid.uuid4().hex[:6]}"
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,50}", job_id):
            raise ValueError(f"bad job id {job_id!r}: lower case letters, digits and dashes, at most 51")
        spec.depends_on = list(dict.fromkeys([*spec.depends_on, *spec.inputs_from]))
        for d in spec.depends_on:
            self.get(d)
        if self.store.get(f"archive/{job_id}")[0]:
            return job_id
        why = self.pool.refusal(spec) or (not self.store.get(f"jobs/{job_id}")[0] and self.pool.too_dear(spec))
        if why:
            raise ValueError(why)
        try:
            self.store.put(f"jobs/{job_id}", {"id": job_id, "spec": spec.to_dict(), "state": QUEUED, "attempt": 1, "tries": 0,
                                              "created": self.clock(), "history": [], "stop": False, "reason": "", "usd": 0}, None)
        except Conflict:
            pass                    # the same id twice is the same job
        return job_id

    def _find(self, job_id):
        return self.store.get(f"jobs/{job_id}")[0] or self.store.get(f"archive/{job_id}")[0]

    def get(self, job_id):
        r = self._find(job_id)
        if r is None:
            raise KeyError(job_id)
        return r

    def jobs(self, project="", open_only=False, archived=False):
        rs = {**(self.store.scan("archive/") if archived else {}), **self.store.scan("jobs/")}
        rs = {r["id"]: r for r in rs.values()}.values()     # jobs/ last: it wins over an archived copy
        return sorted((r for r in rs if project in ("", r["spec"]["project"]) and not (open_only and r["state"] in TERMINAL)),
                      key=lambda r: r["created"])

    def stop(self, job_id):
        if self.get(job_id)["state"] in TERMINAL:
            return self.get(job_id)
        update(self.store, f"jobs/{job_id}", lambda r: None if r["state"] in TERMINAL else {**r, "stop": True})
        return self.step(job_id)

    def resume(self, job_id, hours=None):
        """A finished job runs again from its last checkpoint."""
        old = self.get(job_id)
        if old["state"] in TERMINAL:
            why = self.pool.too_dear(JobSpec.from_dict({**JobSpec.stored(old["spec"]).to_dict(), **({"hours": hours} if hours is not None else {})}))
            if why:
                raise ValueError(why)

        def f(r):
            r = r or old            # it may be in the archive
            if r["state"] not in TERMINAL:
                return None
            spec = JobSpec.from_dict({**JobSpec.stored(r["spec"]).to_dict(), **({"hours": hours} if hours is not None else {})}).to_dict()
            return {**r, "spec": spec, "state": QUEUED, "tries": 0, "attempt": r["attempt"] + 1, "stop": False, "reason": "", "billed": False}
        update(self.store, f"jobs/{job_id}", f)
        return self.step(job_id)

    def tick(self):
        """One step for every open job: running first (they free money), then the queue in order. While a job waits
        for money, jobs of a LOWER priority do not start; equal ones may use the gap."""
        jobs = self.store.scan("jobs/")
        jobs = {r["id"]: r for r in jobs.values()}
        for d in {d for r in jobs.values() if r["state"] == QUEUED for d in r["spec"].get("depends_on", [])} - set(jobs):
            jobs[d] = self._find(d) or {"id": d, "state": "missing"}
        out, blocked, by, errors = {}, None, "", []
        try:
            self.pool.guard()       # before the steps below: they see what it stopped, and start it again elsewhere
        except Conflict:
            pass
        except Exception as e:
            traceback.print_exc()
            errors.append(type(e).__name__)
        live = [r for r in jobs.values() if r["state"] == RUNNING]
        for r in live:
            out[r["id"]] = jobs[r["id"]] = self._safe(r["id"], jobs, errors)
        for r in order([j for j in jobs.values() if j["state"] == QUEUED]):
            prio = r["spec"].get("priority", 0)
            if blocked is not None and prio < blocked and not r["stop"]:
                self._say(r["id"], f"waits behind {by}, which has a higher priority")
                continue
            new = out[r["id"]] = jobs[r["id"]] = self._safe(r["id"], jobs, errors)
            if new["state"] == QUEUED and new["reason"] and not new["reason"].startswith(MARK) and gate(new, jobs) == "go":
                if blocked is None or prio > blocked:
                    blocked, by = prio, r["id"]
        for part in (lambda: self.pool.sweep(self._wanted), lambda: self._settle(jobs), lambda: self._archive(jobs)):
            try:
                part()
            except Conflict:
                pass                # the next tick does it
            except Exception as e:
                traceback.print_exc()
                errors.append(type(e).__name__)
        if errors:
            raise TickFailed(f"{len(errors)} parts of the tick failed: {', '.join(sorted(set(errors)))}")
        return {k: r["state"] for k, r in out.items()}

    def _archive(self, jobs) -> None:
        limit = self.clock() - ARCHIVE_S
        for job_id in [k for k, r in jobs.items() if r["state"] in TERMINAL and r.get("ended", limit) < limit][:ARCHIVE_PER_TICK]:
            r, v = self.store.get(f"jobs/{job_id}")
            if not r or r["state"] not in TERMINAL:
                continue
            self.drop_checkpoints(job_id)
            update(self.store, f"archive/{job_id}", lambda _, r=r: r)       # the copy first: dying here loses nothing
            try:
                self.store.delete(f"jobs/{job_id}", v)
            except Conflict:        # resumed meanwhile
                pass

    def _settle(self, jobs) -> None:
        """Twice an hour: replace our estimate of a finished job's cost by what Modal metered."""
        m = self.store.get("meta/settle")[0] or {}
        now = self.clock()
        todo = [r for r in jobs.values() if r["state"] in TERMINAL and not r.get("billed") and 900 < now - r.get("ended", now) < 2 * 86400]
        if not todo or now - m.get("at", 0) < 1800:
            return
        update(self.store, "meta/settle", lambda _: {"at": now})
        real = self.pool.billed()
        for r in todo:
            runs = [h["run"] for h in r["history"]]
            if runs and all(x in real for x in runs):
                usd = round(sum(real[x] for x in runs), 4)
                update(self.store, f"jobs/{r['id']}", lambda j, usd=usd: {**j, "usd_estimated": j["usd"], "usd": usd, "billed": True})

    def step(self, job_id):
        return self._safe(job_id)

    def _safe(self, job_id, jobs=None, errors=None):
        """One broken job must not stop the others, and a stored job must not look refused to its sender."""
        try:
            return self._step(job_id, jobs)
        except Conflict:            # another process is on this job
            return self.get(job_id)
        except Exception as e:
            traceback.print_exc()
            if errors is not None:
                errors.append(type(e).__name__)
            self._say(job_id, f"the gateway had a problem with this job ({type(e).__name__}) and tries again")
            return self.get(job_id)

    def _say(self, job_id, reason) -> None:
        try:
            update(self.store, f"jobs/{job_id}", lambda r: None if not r or r["state"] in TERMINAL or r["reason"] == reason else {**r, "reason": reason})
        except Conflict:
            pass

    def _wanted(self, run) -> bool:
        """Does the job of this run still ask for it?"""
        job_id, _, attempt = run.rpartition("-")
        r = self.store.get(f"jobs/{job_id}")[0]
        return bool(r) and r["state"] not in TERMINAL and str(r["attempt"]) == attempt

    def _step(self, job_id, jobs=None):
        r, v = self.store.get(f"jobs/{job_id}")
        if r is None:               # in the archive: over
            return self.get(job_id)
        if r["state"] in TERMINAL:
            return r
        run = f"{job_id}-{r['attempt']}"
        if r["state"] == QUEUED:
            if not r["stop"]:
                deps = r["spec"].get("depends_on", [])
                g = gate(r, jobs or {d: self._find(d) or {} for d in deps})
                if g == "dead":
                    return self._finish(r, v, CANCELLED, "a job it depends on did not succeed")
                if g == "wait":
                    return r
            spec = JobSpec.stored(r["spec"])
            why = "" if r["stop"] else self._over(spec, job_id, jobs)
            if why:
                return r if r["reason"] == why else self._save(r, v, reason=why)
            prev = r["history"][-1]["run"] if spec.checkpoint_store == "volume" and r["history"] else ""
            st = self.pool.check(run) if r["stop"] else self.pool.start(run, spec, prev)
            if st.state == "full":
                if r["stop"]:
                    return self._finish(r, v, CANCELLED, "stopped before it ran")
                return r if r["reason"] == st.reason else self._save(r, v, reason=st.reason)
            try:
                r, v = self._save(r, v, state=RUNNING, reason=st.reason), self._v
            except Conflict:        # changed while we launched; when it was stopped, nobody else knows this run
                if not self._wanted(run):
                    self.pool.stop(run)
                raise
        st = self.pool.stop(run) if r["stop"] else self.pool.check(run)
        if st.state == "full":      # the place was lost while models were loading: queue again, same attempt
            return self._save(r, v, state=QUEUED, reason=st.reason)
        if st.state != "done":
            phase = "" if st.state == "running" else st.state
            why = st.reason or phase
            return r if r["reason"] == why else self._save(r, v, reason=why)
        state, tries = after_run(st.reason, r["tries"], r["spec"]["max_attempts"], r["stop"])
        note = {"run": run, "reason": st.reason, "exit": st.exit_code, "usd": st.usd, "at": self.clock()}
        r = {**r, "history": r["history"] + [note], "usd": round(r["usd"] + st.usd, 4), "tries": tries}
        if state == QUEUED:
            self._save(r, v, state=QUEUED, attempt=r["attempt"] + 1, reason="")
            self.notifier.send(f"🔁 {job_id}: {st.reason}, starts again from the last checkpoint")
            return self._step(job_id, jobs)
        why = "" if state == SUCCEEDED else "stopped by the user" if state == CANCELLED else \
            _words(st)
        return self._finish(r, v, state, why)

    def _over(self, spec, job_id, jobs) -> str:
        """Two launches in the same second may both pass: the limit of a project is soft, the pool's money is not."""
        limit = self.store.get(f"limits/{spec.project}")[0]
        if not limit:
            return ""
        mine = [r for r in (jobs or self.store.scan("jobs/")).values() if r.get("spec", {}).get("project") == spec.project and r["id"] != job_id]
        return over(spec, mine, limit, bounds("", self.clock())[1].timestamp())

    def limits(self):
        return {k.partition("/")[2]: v for k, v in self.store.scan("limits/").items()}

    def set_limit(self, project, gpus=None, usd_month=None):
        if not re.fullmatch(r"[\w.-]{1,60}", project):
            raise ValueError(f"bad project name {project!r}")
        for v in (gpus, usd_month):
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
                raise ValueError("a limit is a number, 0 or more; null = none")
        update(self.store, f"limits/{project}", lambda _: {"gpus": gpus, "usd_month": usd_month})
        return self.limits()

    def _save(self, r, v, **change):
        r = {**r, **change}
        self._v = self.store.put(f"jobs/{r['id']}", r, v)
        return r

    def _finish(self, r, v, state, reason):
        r = self._save(r, v, state=state, reason=reason, ended=self.clock())
        self.notifier.send(f"{ICON[state]} {r['id']} · {state}{' · ' + reason if reason else ''} · about ${r['usd']:.2f}")
        return r


def _words(st) -> str:
    if st.exit_code == GUARD:
        why = "stopped by a guard: GPU idle or no progress, see the end of the log"
    elif st.exit_code == WORKER_ERROR:
        why = "not the command: the worker failed (code, checkpoint or upload), see the end of the log"
    elif st.exit_code == 137:
        why = "killed: usually out of memory, raise memory_gib"
    else:
        why = WORDS.get(st.reason, st.reason)
    return why + (f" (exit {st.exit_code})" if st.exit_code else "")
