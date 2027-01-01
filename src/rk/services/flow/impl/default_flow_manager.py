"""Flows: many steps in order. The runner (Step Functions) keeps the order and waits; what happened is in our records.

flows/<run>                     an open flow; flowsdone/<run> after its end
flowitems/<run>.<step>.<item>   one thing that runs or waits: a job, a function, an approval; holds the token to answer

Safe to die after every write: an item is stored before its job is sent, job ids are fixed by run, step and item, and the tick
answers every ended item until the runner has taken the answer."""
from __future__ import annotations

import re
import traceback
import uuid
from datetime import datetime, timezone

from ....core.flow.model.flow import Flow, FlowError, kind_of, walk
from ....core.flow.rules.place import choose, ecs_usd
from ....core.flow.rules.resolve import fill, passes, resolve
from ....core.flow.rules.split import hold_hours, shards, too_many_failed
from ....core.job.model.job_spec import SUCCEEDED, TERMINAL, JobSpec
from ....core.kernel.ports.state_store import Conflict, update

WAITING, RUNNING, FAILED, STOPPED, REJECTED = "waiting", "running", "failed", "stopped", "rejected"
FEW = 3                     # up to this many jobs of a step start at once, more wait for the tick: they would fight for the same records
TRIAL_S = 90
LOST_S = 300                # a flow without a handle this long after its start never started
ICON = {SUCCEEDED: "✅", FAILED: "❌", STOPPED: "⏹"}


class StepFailed(RuntimeError):
    pass


class FlowOver(RuntimeError):
    """The state machine asks for a flow that has ended."""


class DefaultFlowManager:
    def __init__(self, flows: dict[str, Flow], jobs, pool, cost, runner, places, store, clock, notifier, web_url=""):
        self.flows, self.jobs, self.pool, self.cost = flows, jobs, pool, cost
        self.runner, self.places, self.store, self.clock, self.notifier, self.web = runner, places, store, clock, notifier, web_url.rstrip("/")

    # ---- what people ask for

    def catalog(self):
        return [{"name": f.name, "about": f.about, "params": f.params, "max_usd": f.max_usd, "steps": f.outline(), "chart": f.steps} for f in self.flows.values()]

    def start(self, flow, params, run=None, project="", version=None, max_usd=None):
        f = self.flows.get(flow)
        if f is None:
            raise FlowError(f"no flow {flow!r}; there are: {', '.join(self.flows) or 'none'}")
        params = {k: self._from_job(k, v) if kind_of(f.params.get(k)) in ("job", "jobs") else v for k, v in params.items()}
        params = fill(f, params)
        specs = {}
        for k, v in f.params.items():
            kind = kind_of(v)
            if kind in ("job", "jobs"):
                specs[k] = [JobSpec.from_dict(d) for d in (params[k] if kind == "jobs" else [params[k]])]
                params[k] = [s.to_dict() for s in specs[k]] if kind == "jobs" else specs[k][0].to_dict()
        limit = f.max_usd if max_usd is None else float(max_usd)
        if not 0 < limit <= 120:
            raise FlowError("max_usd must be above 0 and at most 120")
        split = {s["job"].lstrip("$") for s in walk(f.steps) if s["kind"] == "job" and s.get("split")}
        least = sum(s.max_usd() for k, v in specs.items() if k not in split for s in v)
        if least > limit:
            raise FlowError(f"its jobs may cost ${least:.2f}, more than max_usd ${limit:.2f}")
        for s in (s for v in specs.values() for s in v):
            why = self.pool.refusal(s) or self.pool.too_dear(s)
            if why:
                raise FlowError(f"{s.name}: {why}")
        project = project or next((s.project for v in specs.values() for s in v), "default")
        run = run or f"{flow[:16].strip('-')}-{uuid.uuid4().hex[:6]}"
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,22}", run):
            raise FlowError(f"bad flow run id {run!r}: at most 23 lower case letters, digits, dashes")
        if self._find(run)[0]:
            return self.get(run)            # the same id twice is the same flow
        rec = {"id": run, "flow": flow, "project": project, "version": version, "params": params, "max_usd": limit, "steps": f.outline(), "chart": f.steps,
               "state": RUNNING, "round": 1, "created": self.clock(), "ended": None, "reason": "", "handle": "", "results": {}, "plans": {}}
        self.store.put(f"flows/{run}", rec, None)
        self._launch(run)
        return self.get(run)

    def _from_job(self, name, v):
        """A job id stands for the code and settings of that job: the page has no repo to send."""
        if isinstance(v, list):
            return [self._from_job(name, x) for x in v]
        if not isinstance(v, str):
            return v
        d = JobSpec.stored(self._job(v).get("spec") or self._no_job(name, v)).to_dict()
        env = {k: x for k, x in d["env"].items() if k not in ("RK_SHARD", "RK_SHARDS", "RK_FRACTION")}
        return {**d, "env": env, "depends_on": [], "inputs_from": [], "measure_seconds": 0}

    @staticmethod
    def _no_job(name, v):
        raise FlowError(f"{name}: there is no job {v}")

    def _launch(self, run):
        r = self.store.get(f"flows/{run}")[0]
        try:
            handle, version = self.runner.start(r["flow"], r["version"], f"{run}-r{r['round']}", {"run": run})
        except Exception as e:
            self._close(run, FAILED, f"did not start ({type(e).__name__})")
            raise
        update(self.store, f"flows/{run}", lambda x: {**x, "handle": handle, "version": version} if x else None)

    def _find(self, run):
        r, _ = self.store.get(f"flows/{run}")
        return (r, True) if r else (self.store.get(f"flowsdone/{run}")[0], False)

    def _items(self, run):
        return sorted(self.store.scan(f"flowitems/{run}.").values(), key=lambda i: (i["step"], _order(i["item"])))

    def get(self, run):
        r, _ = self._find(run)
        if r is None:
            raise KeyError(run)
        items = self._items(run)
        return {**_head(r, items), "params": r["params"], "results": r["results"], "chart": r.get("chart"),
                "steps": [self._step_view(r, s, [i for i in items if i["step"] == s["name"]]) for s in r["steps"]]}

    def _step_view(self, r, s, items):
        real = [i for i in items if i["item"] != "trial"]
        total = len(r["plans"].get(s["name"], {}).get("items", [])) or len(real)
        states = [i["state"] for i in real]
        if s["name"] in r["results"]:
            state = "done" if r["results"][s["name"]].get("ok", True) else FAILED
        elif FAILED in states and WAITING not in states or REJECTED in states:
            state = FAILED
        elif items and r["state"] == RUNNING:
            state = WAITING if s["kind"] == "approve" else RUNNING
        else:
            state = "stopped" if items else "pending"
        ends = [i.get("ended") for i in items]
        return {**s, "state": state, "started": min((i["at"] for i in items), default=None), "ended": max(ends) if ends and all(ends) else None, "total": total, "done": states.count(SUCCEEDED), "failed": states.count(FAILED) + states.count(REJECTED),
                "usd": round(sum(i.get("usd", 0) for i in items), 4), "hours": r["plans"].get(s["name"], {}).get("hours"),
                "items": [{k: i.get(k) for k in ("item", "state", "job", "place", "reason", "usd", "text", "until")} for i in items]}

    def listing(self, project=""):
        rs = {**self.store.scan("flowsdone/"), **self.store.scan("flows/")}
        rs = {r["id"]: r for r in rs.values() if project in ("", r["project"])}.values()
        return [_head(r, self._items(r["id"]) if r["state"] == RUNNING else ()) for r in sorted(rs, key=lambda r: -r["created"])]

    def open(self):
        return bool(self.store.scan("flows/"))

    def stop(self, run):
        r, is_open = self._find(run)
        if r is None:
            raise KeyError(run)
        if is_open:
            if r["handle"]:
                self.runner.stop(r["handle"])
            self._close(run, STOPPED, "stopped by the user")
        return self.get(run)

    def retry(self, run):
        r, is_open = self._find(run)
        if r is None:
            raise KeyError(run)
        if is_open:
            raise FlowError("it still runs")
        if r["state"] == SUCCEEDED:
            raise FlowError("it succeeded: nothing to run again")
        again = {**r, "state": RUNNING, "round": r["round"] + 1, "ended": None, "reason": "", "handle": "", "relaunched": self.clock()}
        try:
            self.store.put(f"flows/{run}", again, None)
        except Conflict:
            return self.get(run)            # somebody else did
        self._launch(run)
        return self.get(run)

    def approve(self, run, yes, who=""):
        for i in self._items(run):
            if i["kind"] == "approve" and i["state"] == WAITING:
                self._end(i, SUCCEEDED if yes else REJECTED, "" if yes else f"rejected{' by ' + who if who else ''}")
                return self.get(run)
        self.get(run)
        raise FlowError("nothing waits for an answer")

    # ---- what the state machine asks for

    def handle(self, op, event):
        run = event["run"]
        r, is_open = self._find(run)
        if r is None:
            raise KeyError(run)
        if op == "fail":
            e = event.get("error") or {}
            self._close(run, FAILED, self._why(run, e))
            return {}
        if not is_open:
            raise FlowOver(run)
        step = event.get("step") or {}
        if op == "start":
            self._start(r, step, str(event["item"]), event["token"])
            return {}
        if op == "plan":
            return {"items": self._plan(r, step)}
        if op == "done":
            self._done(r, step)
            return {}
        if op == "check":
            ok, value = passes(step, r["params"], r["results"])
            self._result(run, step["name"], {"ok": ok, "value": value})
            return {"ok": ok}
        if op == "finish":
            self._close(run, SUCCEEDED, "")
            return {}
        raise ValueError(f"unknown op {op}")

    def _start(self, r, step, item, token):
        key = f"flowitems/{r['id']}.{step['name']}.{item}"
        old = self.store.get(key)[0]
        if old and old["state"] == SUCCEEDED:       # kept from an earlier round
            rec = update(self.store, key, lambda i: {**i, "token": token, "answered": False})
            self._answer(rec)
            return
        twice = old and old["state"] == WAITING and old["token"] == token      # asked again: sending again is safe
        n = (old or {}).get("n", 0) + (not twice)
        rec = {"id": f"{step['name']}.{item}", "run": r["id"], "step": step["name"], "item": item, "kind": step["kind"], "state": WAITING, "n": n,
               "token": token, "answered": False, "at": self.clock(), "until": None, "job": "", "place": "", "reason": "", "usd": 0, "result": {}}
        try:
            send = getattr(self, f"_send_{step['kind']}")(r, step, rec, old)
        except (ValueError, KeyError) as e:         # refused: the step fails, the gateway does not
            update(self.store, key, lambda _: rec)
            self._end(rec, FAILED, str(e))
            return
        update(self.store, key, lambda _: rec)
        try:
            send()
        except (ValueError, KeyError) as e:
            self._end(rec, FAILED, str(e))

    def _spec(self, r, step, item) -> JobSpec:
        specs = resolve(step["job"], r["params"], r["results"])
        specs = specs if isinstance(specs, list) else [specs]
        k, s = (0, 0) if item == "trial" else map(int, item.split("-"))
        d = dict(specs[k])
        plan = r["plans"].get(step["name"], {})
        env = {**d["env"], **{a: str(b) for a, b in resolve(step.get("env") or {}, r["params"], r["results"]).items()}}
        if step.get("split"):
            n = 1 if item == "trial" else plan["shards"]
            env |= {"RK_SHARD": str(s), "RK_SHARDS": str(n)}
            if item != "trial":
                d["hours"] = plan["hold_hours"]
        more = resolve(step.get("inputs") or [], r["params"], r["results"])
        return JobSpec.from_dict({**d, "env": env, "project": r["project"], "inputs_from": [*d["inputs_from"], *more], "name": f"{d['name']}"[:40]})

    def _send_job(self, r, step, rec, old):
        spec = self._spec(r, step, rec["item"])
        if rec["item"] == "trial":
            rec["job"] = next(iter(self.cost.measure(spec, spec.gpu[:1] or [""], TRIAL_S).values()))     # its id comes from the content: an old one is reused
            return lambda: None
        rec["job"] = f"{r['id']}-{step['name']}-{rec['item']}"

        def send():
            if old and old["job"] and self._job(rec["job"]).get("state") in TERMINAL - {SUCCEEDED}:
                self.jobs.resume(rec["job"])
                return
            self.jobs.submit(spec, rec["job"])
            if len(r["plans"].get(step["name"], {}).get("items", [])) <= FEW:
                self.jobs.step(rec["job"])
        return send

    def _send_function(self, r, step, rec, old):
        where = resolve({"place": step.get("place", "auto"), "minutes": step.get("minutes", 5), "gib": step.get("memory_gib", 1)}, r["params"], r["results"])
        minutes, gib = float(where["minutes"]), float(where["gib"])
        month = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m")
        spent = (self.store.get("meta/ecs")[0] or {}).get(month, 0)
        rec["place"] = choose(where["place"], minutes, gib, self.places.ecs, spent)
        rec["key"] = f"pool/flows/{r['id']}/{step['name']}/{rec['n']}/result.json"
        rec["until"] = self.clock() + minutes * 60 + 600
        event = {"function": step["function"], "with": resolve(step.get("with") or {}, r["params"], r["results"]), "key": rec["key"]}
        if rec["place"] == "ecs":
            rec["usd_aws"] = ecs_usd(minutes, gib)
            update(self.store, "meta/ecs", lambda m: {month: round((m or {}).get(month, 0) + rec["usd_aws"], 4)})
        return lambda: self.places.run(rec["place"], event, gib)

    def _send_approve(self, r, step, rec, old):
        hours = float(resolve(step.get("hours", 48), r["params"], r["results"]))
        rec |= {"until": self.clock() + hours * 3600, "text": str(resolve(step["approve"], r["params"], r["results"]))}
        return lambda: self.notifier.send(f"🙋 {r['id']}: {rec['text']} · answer within {hours:g} h: {self.web}/#flow={r['id']}")

    def _plan(self, r, step):
        """Written once: a second round must not split again."""
        old = r["plans"].get(step["name"])
        if old:
            return old["items"]
        specs = resolve(step["job"], r["params"], r["results"])
        n_specs = len(specs) if isinstance(specs, list) else 1
        picked = range(n_specs)
        if step.get("only") is not None:
            picked = [_index(resolve(step["only"], r["params"], r["results"]))]
        if step.get("split"):
            if n_specs != 1:
                raise FlowError(f"{step['name']}: split works on one job")
            how = resolve(step["split"], r["params"], r["results"])
            trial = self.store.get(f"flowitems/{r['id']}.{step['name']}.trial")[0]
            if trial["state"] != SUCCEEDED:
                raise StepFailed(f"{step['name']}: the trial failed: {trial['reason']}")
            spec = self._spec(r, step, "trial")
            row = self.cost.compare(spec, {(spec.gpu or [""])[0]: trial["job"]})["options"][0]
            if not row.get("hours"):
                raise StepFailed(f"{step['name']}: the trial showed no progress; print `30/600` or use tqdm")
            n = shards(row["hours"], float(how.get("target_minutes", 15)), int(how.get("max_shards", 40)))
            plan = {"items": [f"0-{i}" for i in range(n)], "shards": n, "hours": row["hours"], "hold_hours": hold_hours(row["hours"], n)}
            most = n * JobSpec.from_dict({**spec.to_dict(), "hours": plan["hold_hours"]}).max_usd()
        else:
            plan = {"items": [f"{k}-0" for k in picked]}
            most = sum(JobSpec.stored((specs if isinstance(specs, list) else [specs])[k]).max_usd() for k in picked)
        spent = sum(i.get("usd", 0) for i in self._items(r["id"]))
        if spent + most > r["max_usd"]:
            raise StepFailed(f"{step['name']}: may cost ${most:.2f} on top of ${spent:.2f}, max_usd is ${r['max_usd']:.2f}")
        update(self.store, f"flows/{r['id']}", lambda x: {**x, "plans": {**x["plans"], step["name"]: plan}} if x and step["name"] not in x["plans"] else None)
        return self.store.get(f"flows/{r['id']}")[0]["plans"][step["name"]]["items"]

    def _done(self, r, step):
        items = [i for i in self._items(r["id"]) if i["step"] == step["name"] and i["item"] != "trial"]
        good, bad = [i for i in items if i["state"] == SUCCEEDED], [i for i in items if i["state"] != SUCCEEDED]
        tolerate = float(resolve(step.get("tolerate", 0), r["params"], r["results"]))
        if too_many_failed(len(bad), len(items), tolerate):
            what = f"{len(bad)} of {len(items)} failed: " if len(items) > 1 else ""
            raise StepFailed(f"{step['name']}: {what}{bad[0]['reason'] if bad else 'nothing ran'}")
        if step["kind"] == "job":
            out = {"jobs": [i["job"] for i in good], "outputs": [f"pool/jobs/{i['job']}/out/" for i in good], "count": len(good), "failed": len(bad)}
        else:
            out = good[0]["result"] or {}
        self._result(r["id"], step["name"], out)

    def _result(self, run, name, out):
        update(self.store, f"flows/{run}", lambda x: {**x, "results": {**x["results"], name: out}} if x else None)

    def _why(self, run, error):
        """Step Functions gives the Lambda's error as JSON inside a string."""
        cause = str(error.get("Cause", ""))
        m = re.search(r'"errorMessage"\s*:\s*"((?:[^"\\]|\\.)*)"', cause)
        if error.get("Error") == "CheckFailed":
            v = (self.store.get(f"flows/{run}")[0] or {}).get("results", {}).get(cause, {}).get("value")
            return f"{cause}: the check did not pass (value {v})"
        return (m[1].replace('\\"', '"') if m else cause or str(error.get("Error", "failed")))[:400]

    # ---- the clock

    def tick(self):
        errors = []
        for r in self.store.scan("flows/").values():
            try:
                self._tick_one(r)
            except Conflict:
                pass
            except Exception as e:          # one broken flow must not stop the others
                traceback.print_exc()
                errors.append(type(e).__name__)
        if errors:
            raise RuntimeError(f"{len(errors)} flows failed in the tick: {', '.join(sorted(set(errors)))}")

    def _tick_one(self, r):
        now = self.clock()
        if not r["handle"]:
            if now - r.get("relaunched", r["created"]) > LOST_S:
                self._close(r["id"], FAILED, "did not start")
            return
        for i in self._items(r["id"]):
            if i["state"] == WAITING:
                self._look(i, now)
            elif not i["answered"]:
                self._answer(i)
        state = self.runner.status(r["handle"])
        if state != RUNNING and self.store.get(f"flows/{r['id']}")[0]:      # stopped in the console, or its last call never came
            self._close(r["id"], state, "" if state == SUCCEEDED else "the state machine ended without telling us")

    def _job(self, job_id) -> dict:
        try:
            return self.jobs.get(job_id)
        except KeyError:
            return {}

    def _look(self, i, now):
        if i["kind"] == "job":
            j = self._job(i["job"])
            if j.get("state") in TERMINAL:
                self._end(i, SUCCEEDED if j["state"] == SUCCEEDED else FAILED, j["reason"], usd=j["usd"])
            elif not j and now - i["at"] > LOST_S:
                self._end(i, FAILED, "the job was never stored")
        elif i["kind"] == "function":
            out = self.places.result(i["key"])
            if out is not None:
                self._end(i, SUCCEEDED if out.get("ok") else FAILED, out.get("error", ""), result=out.get("result") or {})
            elif now > i["until"]:
                self._end(i, FAILED, f"no answer from {i['place']} in time")
        elif now > i["until"]:
            self._end(i, REJECTED, "nobody answered in time")

    def _end(self, i, state, reason="", **more):
        key = f"flowitems/{i['run']}.{i['step']}.{i['item']}"
        rec = update(self.store, key, lambda x: {**x, "state": state, "reason": reason, "ended": self.clock(), **more} if x["state"] == WAITING else None)
        self._answer(rec)

    def _answer(self, i):
        """Always as a success of the wait: `done` then decides how many failures are too many."""
        if i["token"] and not i["answered"]:
            self.runner.answer(i["token"], {"state": i["state"]})
            key, token = f"flowitems/{i['run']}.{i['step']}.{i['item']}", i["token"]
            update(self.store, key, lambda x: {**x, "answered": True} if x["token"] == token else None)

    def _close(self, run, state, reason):
        """Jobs first: a flow that ended must not leave a machine running. Then the copy, then the delete."""
        r, v = self.store.get(f"flows/{run}")
        if r is None:
            return
        items = self._items(run)
        for i in items:
            # a trial is short, and another flow with the same job may wait for the same one
            if i["kind"] == "job" and i["item"] != "trial" and self._job(i["job"]).get("state", SUCCEEDED) not in TERMINAL:
                self.jobs.stop(i["job"])
            if i["state"] == WAITING:
                update(self.store, f"flowitems/{run}.{i['step']}.{i['item']}",
                       lambda x: {**x, "state": FAILED, "reason": "the flow ended", "ended": self.clock(), "answered": True} if x["state"] == WAITING else None)
        usd = round(sum(self._job(i["job"]).get("usd", 0) for i in items if i["job"]), 4)
        r = {**r, "state": state, "reason": reason, "ended": self.clock(), "usd": usd}
        update(self.store, f"flowsdone/{run}", lambda _: r)
        try:
            self.store.delete(f"flows/{run}", v)
        except Conflict:                    # changed meanwhile: the next tick closes it
            return
        self.notifier.send(f"{ICON[state]} flow {run} · {state}{' · ' + reason if reason else ''} · about ${usd:.2f}")


def _order(item: str):
    return [int(x) if x.isdigit() else -1 for x in item.split("-")]


def _index(v) -> int:
    """An index, or the output folder of a job of this flow: .../<run>-<step>-<index>-<shard>/out/"""
    m = re.search(r"-(\d+)-\d+/out/?$", str(v))
    return int(m[1]) if m else int(v)


def _head(r, items=()):
    out = {k: r.get(k) for k in ("id", "flow", "project", "version", "state", "reason", "created", "ended", "round", "max_usd", "usd")}
    if r["state"] == RUNNING:
        out["usd"] = round(sum(i.get("usd", 0) for i in items), 4)
        out["needs_you"] = any(i["kind"] == "approve" and i["state"] == WAITING for i in items)
    return out
