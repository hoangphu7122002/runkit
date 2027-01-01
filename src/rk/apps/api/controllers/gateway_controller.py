"""One door for the web page, the CLI and agents: (method, path, query, body) -> (status, object). No HTTP server here,
so the Lambda and the CLI on the laptop run the same code. Contract: docs/reference/api.md."""
from __future__ import annotations

import re

from ....core.endpoint.model.endpoint_spec import EndpointSpec
from ....core.image.catalog import IMAGES
from ....core.job.model.job_spec import GPU_USD_H, RUNNING, TERMINAL, JobSpec

ROUTES: list[tuple[str, re.Pattern, str]] = [(m, re.compile(f"^{p}$"), f) for m, p, f in [
    ("GET", "/capacity", "capacity"), ("GET", "/catalog", "catalog"),
    ("GET", "/jobs", "jobs"), ("POST", "/jobs", "submit"), ("GET", "/jobs/([a-z0-9-]+)", "job"),
    ("POST", "/jobs/([a-z0-9-]+)/stop", "stop"), ("POST", "/jobs/([a-z0-9-]+)/resume", "resume"),
    ("POST", "/jobs/([a-z0-9-]+)/rerun", "rerun"), ("GET", "/jobs/([a-z0-9-]+)/log", "log"),
    ("GET", "/jobs/([a-z0-9-]+)/outputs", "outputs"), ("POST", "/quote", "quote"),
    ("POST", "/cost/measure", "measure"), ("POST", "/cost/compare", "compare"), ("GET", "/cost/month", "month"),
    ("GET", "/models", "models"), ("GET", "/models/find", "find_models"), ("GET", "/models/look", "look_model"), ("POST", "/models/pin", "pin"), ("POST", "/tick", "tick"),
    ("GET", "/endpoints", "endpoints"), ("POST", "/endpoints", "serve"), ("POST", "/endpoints/([a-z0-9-]+)/stop", "unserve"),
    ("GET", "/keys", "keys"), ("POST", "/keys", "new_key"), ("POST", "/keys/([0-9a-f]+)/drop", "drop_key"),
    ("GET", "/limits", "limits"), ("POST", "/limits", "set_limit"),
    ("GET", "/flows", "flows"), ("POST", "/flows", "start_flow"), ("GET", "/flows/([a-z0-9-]+)", "flow"), ("POST", "/flows/([a-z0-9-]+)/stop", "stop_flow"),
    ("POST", "/flows/([a-z0-9-]+)/retry", "retry_flow"), ("POST", "/flows/([a-z0-9-]+)/approve", "approve_flow")]]


class GatewayController:
    def __init__(self, jobs, pool, cache, cost, files, endpoints=None, flows=None):
        self.j, self.p, self.m, self.c, self.f, self.e, self.fl = jobs, pool, cache, cost, files, endpoints, flows

    def handle(self, method: str, path: str, query: dict | None = None, body: dict | None = None) -> tuple[int, object]:
        for m, pat, name in ROUTES:
            hit = pat.match(path)
            if m == method and hit:
                try:
                    return 200, getattr(self, "_" + name)(*hit.groups(), q=query or {}, b=body or {})
                except KeyError as e:
                    return 404, {"error": f"not found: {e.args[0] if e.args else ''}"}
                except (ValueError, TypeError) as e:
                    return 400, {"error": str(e)}
        return 404, {"error": f"no route {method} {path}"}

    def _view(self, r: dict, one: bool = False) -> dict:
        """A list reads one heartbeat per running job; `one` = the page of a single job, finished or not."""
        s, running = r["spec"], r["state"] == RUNNING
        out = {k: r.get(k) for k in ("id", "state", "reason", "attempt", "created", "ended", "usd", "billed", "history")}
        out |= {k: s.get(k) for k in ("name", "project", "image", "gpu", "count", "hours", "command", "priority", "depends_on", "models", "outputs", "checkpoint_dir")}
        spec = JobSpec.stored(s)
        out["max_usd"] = spec.max_usd()
        out["max_total_usd"] = round(r["usd"] + (0 if r["state"] in TERMINAL else max(spec.max_attempts - r["tries"], 1) * spec.max_usd()), 2)
        if r["state"] not in TERMINAL:
            out["ended"] = None                  # a resumed job still carries the end of its last run
        if running or one:
            beat = self.f.heartbeat(f"{r['id']}-{r['attempt']}") or {}
            out["started"] = beat.get("started")
            if running:
                out["progress"] = beat.get("progress")
            if one:
                if r["state"] in TERMINAL:
                    beat |= self.f.result(f"{r['id']}-{r['attempt']}") or {}
                out |= {"gpu_util": beat.get("gpu_util") if running else None, "gpu_peak_mb": beat.get("gpu_peak_mb")}
        return out

    def _capacity(self, q, b): return self.p.capacity()

    def _catalog(self, q, b):
        return {"gpus": [{"name": g, "usd_per_hour": v} for g, v in GPU_USD_H.items()],
                "images": [f"{n}:{d['tag']}" for n, d in IMAGES.items()]}

    def _jobs(self, q, b):
        rs, project = self.j.jobs("", q.get("open") == "1", q.get("archived") == "1"), q.get("project", "")
        held = sum(JobSpec.stored(r["spec"]).max_usd() for r in rs if r["state"] == RUNNING)     # of every project
        mine = [r for r in rs[::-1] if project in ("", r["spec"]["project"])]
        return {"jobs": [self._view(r) for r in mine[: min(max(int(q.get("limit", 100)), 1), 500)]], "held_usd": round(held, 2)}

    def _submit(self, q, b):
        jid = self.j.submit(JobSpec.from_dict(b["spec"]) if "spec" in b else _missing("spec"), b.get("id"))
        return self._view(self.j.step(jid))

    def _job(self, jid, q, b): r = self.j.get(jid); return {**self._view(r, one=True), "spec": r["spec"]}
    def _stop(self, jid, q, b): return self._view(self.j.stop(jid))
    def _resume(self, jid, q, b): return self._view(self.j.resume(jid, b.get("hours")))

    def _rerun(self, jid, q, b):
        """The same code and settings as a new job; `change` overrides fields."""
        spec = {**JobSpec.stored(self.j.get(jid)["spec"]).to_dict(), **(b.get("change") or {})}
        return self._view(self.j.step(self.j.submit(JobSpec.from_dict(spec), b.get("id"))))

    def _log(self, jid, q, b):
        r = self.j.get(jid)
        n = int(q.get("attempt", r["attempt"]))
        return {"attempt": n, "text": self.f.log_tail(f"{jid}-{n}", min(max(int(q.get("bytes", 20_000)), 1), 1_000_000)),
                "done": r["state"] in TERMINAL}

    def _outputs(self, jid, q, b): self.j.get(jid); return {"files": self.f.outputs(jid)}

    def _quote(self, q, b):
        spec = JobSpec.from_dict(b.get("spec") or _missing("spec"))
        return {**self.p.quote(spec), "max_total_usd": round(spec.max_usd() * spec.max_attempts, 2), "twin": self._twin(spec)}

    def _twin(self, spec) -> dict | None:
        """The newest job that does the same work and runs, waits or succeeded: to warn before paying twice."""
        def work(d):
            return {k: d.get(k) for k in ("command", "image", "bundle", "setup", "env", "models", "inputs_from")}
        want = work(spec.to_dict())
        same = [r for r in self.j.jobs() if work(JobSpec.stored(r["spec"]).to_dict()) == want and r["state"] not in ("failed", "cancelled")]
        return {"id": same[-1]["id"], "state": same[-1]["state"], "at": same[-1].get("ended") or same[-1]["created"]} if same else None

    def _measure(self, q, b): return {"measured": self.c.measure(JobSpec.from_dict(b["spec"]), b["gpus"], int(b.get("seconds", 120)))}
    def _compare(self, q, b): return self.c.compare(JobSpec.from_dict(b["spec"]), b["measured"])
    def _month(self, q, b): return self.c.project_month(q["project"], q.get("month", "")) if q.get("project") else self.c.month(q.get("month", ""))

    def _models(self, q, b):
        """The cache is shared; `projects` = who asked for a model in a job, `?project=` = only the models of one."""
        by: dict[str, set] = {}
        for r in self.j.jobs("", False, True):
            for m in r["spec"].get("models", []):
                by.setdefault(m, set()).add(r["spec"]["project"])
        rows = [{**m, "projects": sorted(by.get(m["model"], ()))} for m in self.m.listing()]
        return {"models": [m for m in rows if not q.get("project") or q["project"] in m["projects"]]}

    def _find_models(self, q, b): return {"models": self.m.find(q.get("q", ""))}
    def _look_model(self, q, b): return self.m.look(q.get("model", ""))

    def _pin(self, q, b): return {"copies": self.m.pin(b["model"], bool(b.get("on", True)))}
    def _endpoints(self, q, b): return {"endpoints": self.e.listing() if self.e else []}
    def _serve(self, q, b): return self.e.serve(EndpointSpec.from_dict(b.get("spec") or _missing("spec")))
    def _unserve(self, eid, q, b): self.e.stop(eid); return {}
    def _keys(self, q, b): return {"keys": self.e.keys() if self.e else []}
    def _new_key(self, q, b): return self.e.new_key(b.get("app", ""), b.get("requests_day", 2000))
    def _drop_key(self, kid, q, b): self.e.drop_key(kid); return {}

    def _limits(self, q, b): return {"limits": self.j.limits()}
    def _set_limit(self, q, b): return {"limits": self.j.set_limit(b.get("project", ""), b.get("gpus"), b.get("usd_month"))}

    def _need_flows(self):
        if not self.fl:
            raise ValueError("this gateway has no flows")
        return self.fl

    def _flows(self, q, b): return {"catalog": self.fl.catalog(), "flows": self.fl.listing(q.get("project", ""))} if self.fl else {"catalog": [], "flows": []}
    def _flow(self, run, q, b): return self._need_flows().get(run)
    def _stop_flow(self, run, q, b): return self._need_flows().stop(run)
    def _retry_flow(self, run, q, b): return self._need_flows().retry(run)

    def _start_flow(self, q, b):
        return self._need_flows().start(b.get("flow") or _missing("flow"), b.get("params") or {}, b.get("id"), b.get("project", ""), b.get("version"), b.get("max_usd"))

    def _approve_flow(self, run, q, b):
        if not isinstance(b.get("yes"), bool):
            raise ValueError("the body needs `yes`: true or false")
        return self._need_flows().approve(run, b["yes"])

    def busy(self) -> bool:
        return bool(self.j.jobs(open_only=True)) or bool(self.fl and self.fl.open())

    def _tick(self, q, b):
        try:
            out = self.j.tick()
            if self.e:
                self.e.guard()
        finally:                    # a broken job must not keep a flow waiting
            if self.fl:
                self.fl.tick()
        return out


def _missing(name):
    raise ValueError(f"the body needs `{name}`")
