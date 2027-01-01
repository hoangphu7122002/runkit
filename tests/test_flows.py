"""Flows over fakes. The fake runner walks the same state machine JSON that AWS gets."""
import io
import json
from pathlib import Path

import pytest
import yaml
from test_jobs import World, spec

from rk.adapters.aws.state_machine import compile_flow
from rk.adapters.memory.fake_flow_runner import FakeFlowRunner, FakePlaces
from rk.apps.light.functions import FUNCTIONS
from rk.apps.light.main import _Reader, run
from rk.apps.wiring.build import build_controller
from rk.apps.wiring.flows import read
from rk.core.flow.model.flow import FlowError, parse
from rk.core.flow.rules.place import choose
from rk.core.flow.rules.split import hold_hours, shards

ROOT = Path(__file__).parents[1]
SHARED = read(ROOT / "flows")
JOB = {"name": "j", "command": "x", "gpu": ["L4"], "hours": 1, "project": "p"}


class Files:
    def __init__(self): self.results = {}
    def result(self, run): return self.results.get(run)
    def heartbeat(self, run): return None


class Flows(World):
    def __init__(self, *texts, functions=None, ecs=True, credit=None, **k):
        super().__init__(credit or {"a": 30, "b": 30, "c": 30}, **k)
        flows = {f.name: f for f in (parse(yaml.safe_load(t)) for t in texts)} or SHARED
        self.runner = FakeFlowRunner({n: json.loads(json.dumps(compile_flow(f))) for n, f in flows.items()})
        self.places, self.files = FakePlaces(functions, ecs), Files()
        self.ctl = build_controller(self.api, self.store, None, self.notes, self.files, self.clock,
                                    flows={"flows": flows, "runner": self.runner, "places": self.places, "web_url": "https://w"})
        self.fl, self.jobs = self.ctl.fl, self.ctl.j
        self.runner.handle = lambda op, e: self.fl.handle(op, e)

    def go(self, flow, _run="r", **params):
        k = {x: params.pop(x) for x in ("max_usd", "project") if x in params}
        self.fl.start(flow, params, _run, **k); self.turn(); return self.fl.get(_run)

    def turn(self, n=3):
        for _ in range(n):
            self.runner.step(); self.clock.t += 60; self.ctl.handle("POST", "/tick")
        self.runner.step()

    def end(self, name, reason="exited", code=0): self.api.end(self.box(name), reason, code); self.turn()
    def state(self, run="r"): return self.fl.get(run)["state"]
    def step(self, name, run="r"): return next(s for s in self.fl.get(run)["steps"] if s["name"] == name)


ONE = "{name: one, params: {job: {type: job}}, steps: [{job: $job}]}"
MANY = "{name: many, params: {jobs: {type: jobs}, tolerate: 0}, steps: [{job: $jobs, tolerate: $tolerate}, {function: merge, with: {parts: $run.outputs}}]}"


# --- the file ---
@pytest.mark.parametrize(("text", "why"), [
    ("{name: x, steps: []}", "at least one step"), ("{name: x, steps: [{jobb: 1}]}", "one of job"), ("{name: X, steps: [{job: a}]}", "bad name"),
    ("{name: x, steps: [{job: $nope}]}", "neither a parameter"), ("{name: x, steps: [{function: f}, {function: f}]}", "used twice"),
    ("{name: x, steps: [{function: f, hours: 3}]}", "unknown hours"), ("{name: x, steps: [{check: a is b}]}", "write it as"),
    ("{name: x, steps: [{function: f, place: modal}]}", "place must be"), ("{name: x, max_usd: 500, steps: [{function: f}]}", "max_usd"),
    ("{name: x, steps: [{parallel: [[{function: a}], [{function: b, with: {q: $a.x}}]]}]}", "neither a parameter"),
    ("{name: x, steps: [{parallel: [[{function: a}], [{function: a}]]}]}", "the same name"),
])
def test_a_wrong_file_says_where(text, why):
    with pytest.raises(FlowError, match=why): parse(yaml.safe_load(text))

def test_the_built_machines_are_up_to_date():
    for n, f in SHARED.items():
        built = ROOT / f"terraform/modules/gateway/flows/{n}.json"
        assert built.exists() and json.loads(built.read_text()) == compile_flow(f), "run: rk flow build"
    assert {p.stem for p in (ROOT / "terraform/modules/gateway/flows").glob("*.json")} == set(SHARED)

def test_every_next_exists_and_no_state_is_lost():
    def walk(m):
        names, seen = set(m["States"]), {m["StartAt"]}
        for s in m["States"].values():
            seen |= {s.get("Next"), s.get("Default"), *(c["Next"] for c in s.get("Choices", [])), *(c["Next"] for c in s.get("Catch", []))} - {None}
            for sub in [*s.get("Branches", []), *([s["ItemProcessor"]] if "ItemProcessor" in s else [])]: walk(sub)
        assert seen == names
    for f in SHARED.values(): walk(compile_flow(f))


# --- a run ---
def test_one_job():
    w = Flows(ONE); w.go("one", job=JOB); assert w.state() == "running" and w.step("run")["state"] == "running"
    w.end("r-run-0-0"); f = w.fl.get("r")
    assert f["state"] == "succeeded" and f["results"]["run"]["outputs"] == ["pool/jobs/r-run-0-0/out/"] and not w.fl.open() and "✅ flow r" in w.notes.sent[-1]

def test_a_run_keeps_its_steps_and_their_times():
    w = Flows(ONE); w.go("one", job=JOB); assert w.fl.get("r")["chart"][0]["job"] == "$job" and w.step("run")["ended"] is None
    w.end("r-run-0-0"); s = w.step("run"); assert s["ended"] > s["started"] and w.fl.catalog()[0]["chart"] == w.fl.get("r")["chart"]

def test_a_failed_job_fails_the_flow_and_says_why():
    w = Flows(ONE); w.go("one", job=JOB); w.end("r-run-0-0", "failed", 1)
    f = w.fl.get("r"); assert f["state"] == "failed" and "command failed" in f["reason"] and w.runner.status("r-r1") == "failed"

def test_tolerate_goes_on_and_counts():
    w = Flows(MANY, functions={"merge": lambda x: {"n": len(x["parts"])}}); w.go("many", jobs=[JOB] * 3, tolerate=.34)
    w.end("r-run-1-0", "failed", 1); w.end("r-run-0-0"); w.end("r-run-2-0"); f = w.fl.get("r")
    assert f["state"] == "succeeded" and f["results"]["merge"] == {"n": 2} and (w.step("run")["done"], w.step("run")["failed"]) == (2, 1)

def test_retry_keeps_what_is_done():
    w = Flows(MANY, functions={"merge": lambda x: {"n": len(x["parts"])}}); w.go("many", jobs=[JOB] * 3)
    w.end("r-run-1-0", "failed", 1); w.end("r-run-0-0"); w.end("r-run-2-0"); assert w.state() == "failed"
    w.fl.retry("r"); w.turn(); assert [b for b in w.api.live()] == ["r-run-1-0-2"]
    w.end("r-run-1-0-2"); f = w.fl.get("r"); assert f["state"] == "succeeded" and f["results"]["merge"] == {"n": 3} and f["round"] == 2
    with pytest.raises(FlowError, match="nothing to run"): w.fl.retry("r")

def test_stop_stops_the_machines():
    w = Flows(MANY); w.go("many", jobs=[JOB] * 2); assert len(w.api.live()) == 2
    w.fl.stop("r"); w.turn(); assert w.state() == "stopped" and not w.api.live() and w.runner.status("r-r1") == "stopped"

def test_stopped_in_the_aws_console_stops_the_machines():
    w = Flows(MANY); w.go("many", jobs=[JOB] * 2); w.runner.stop("r-r1"); w.turn(); assert w.state() == "stopped" and not w.api.live()

def test_the_same_id_is_the_same_flow():
    w = Flows(ONE); w.go("one", job=JOB); w.go("one", job=JOB); assert len(w.fl.listing()) == 1 and len(w.api.live()) == 1

def test_a_lambda_called_twice_opens_one_job():
    w = Flows(ONE); real = w.runner.handle
    w.runner.handle = lambda op, e: (real(op, e), real(op, e))[1] if op == "start" else real(op, e)
    w.go("one", job=JOB); assert len(w.api.boxes) == 1; w.end("r-run-0-0"); assert w.state() == "succeeded"

def test_an_answer_that_got_lost_is_given_again():
    w = Flows(ONE); w.go("one", job=JOB); real = w.runner.answer
    def broken(*a): raise OSError("net")
    w.runner.answer = broken
    w.api.end(w.box("r-run-0-0"), "exited", 0); w.jobs.tick()
    with pytest.raises(RuntimeError): w.fl.tick()
    w.runner.answer = real; w.turn(); assert w.state() == "succeeded"

def test_preempted_job_goes_on_inside_the_flow():
    w = Flows(ONE); w.go("one", job=JOB); w.end("r-run-0-0", "preempted", 137); assert w.state() == "running" and w.api.live() == ["r-run-0-0-2"]
    w.end("r-run-0-0-2"); assert w.state() == "succeeded"



def test_a_job_id_stands_for_its_code_and_settings():
    w = Flows(MANY); w.jobs.submit(spec(name="old", gpu=["L4"], hours=1, project="reteco", bundle="pool/code/x.tgz", env={"RK_SHARD": "3", "SEED": "1"}), "old")
    w.go("many", jobs=["old", JOB]); s = w.jobs.get("r-run-0-0")["spec"]
    assert s["bundle"] == "pool/code/x.tgz" and s["env"] == {"SEED": "1"} and w.fl.get("r")["project"] == "reteco"
    with pytest.raises(FlowError, match="no job gone"): w.fl.start("many", {"jobs": ["gone"]}, "r2")


# --- money ---
def test_too_dear_is_refused_before_the_start():
    w = Flows(MANY)
    with pytest.raises(FlowError, match="max_usd"): w.fl.start("many", {"jobs": [{**JOB, "hours": 10}] * 5}, "r", max_usd=3)
    assert not w.fl.listing() and not w.api.boxes

def test_limit_of_a_project_does_not_hold_up_another():
    w = Flows(MANY); w.jobs.set_limit("p", gpus=1); w.go("many", jobs=[{**JOB, "priority": 5}] * 3); assert len(w.api.live()) == 1
    assert "limit of the project" in w.jobs.get("r-run-2-0")["reason"]
    w.jobs.submit(spec(name="o", project="other"), "other"); w.jobs.tick(); assert w.jobs.get("other")["state"] == "running"
    w.end("r-run-0-0"); assert len(w.api.live("r-run")) == 1

def test_limit_in_dollars():
    w = World({"a": 30}); w.jobs.set_limit("default", usd_month=9); w.go("x"); w.go("y"); assert (w.st("x"), w.st("y")) == ("running", "queued")
    w.jobs.set_limit("default"); w.jobs.tick(); assert w.st("y") == "running"


# --- split ---
def test_numbers_of_a_split():
    assert shards(3, 15) == 12 and shards(.1, 15) == 1 and shards(100, 15, 20) == 20 and shards(100, 1, 900) == 40 and hold_hours(3, 12) == .62

def trial(w, hours):
    run = w.step("infer")["items"][0]["job"]
    w.files.results[f"{run}-1"] = {"progress": {"done": 10, "total": int(hours * 3600), "rate": 1, "before_s": 0}, "seconds": 20, "reason": "measured"}
    w.end(run)

def test_split_by_measured_speed_then_one_shard_dies():
    w = Flows(functions={"merge": lambda x: {"rows": 100, "parts": len(x["parts"])}}); w.go("batch-infer", job=JOB, target_minutes=15)
    trial(w, 1); s = w.step("infer"); assert s["total"] >= 4, s
    names = [b["request"].env for b in w.api.boxes.values() if b["name"].startswith("r-infer")]; assert names
    n = s["total"]; w.end("r-infer-0-1", "preempted", 137)
    for _ in range(60):
        if w.state() != "running": break
        for b in list(w.api.live("r-infer")): w.api.end(w.box(b), "exited", 0)
        w.turn(1)
    f = w.fl.get("r"); assert f["state"] == "succeeded" and f["results"]["merge"]["parts"] == n
    specs = [w.jobs.get(f"r-infer-0-{i}")["spec"]["env"] for i in range(n)]
    assert [e["RK_SHARD"] for e in specs] == [str(i) for i in range(n)] and {e["RK_SHARDS"] for e in specs} == {str(n)}

def test_two_flows_share_a_trial_and_one_may_stop():
    w = Flows(functions={"merge": lambda x: {"rows": 1}}); w.go("batch-infer", job=JOB); w.go("batch-infer", _run="s", job=JOB); assert len(w.api.live()) == 1
    w.fl.stop("r"); w.turn(); assert len(w.api.live()) == 1; run = w.step("infer", "s")["items"][0]["job"]
    w.files.results[f"{run}-1"] = {"progress": {"done": 9, "total": 60, "rate": 1, "before_s": 0}, "reason": "measured"}; w.end(run); w.end("s-infer-0-0")
    assert w.state("s") == "succeeded" and w.state() == "stopped"

def test_split_works_without_a_gpu():
    w = Flows(functions={"merge": lambda x: {"rows": 1}}); w.go("batch-infer", job={**JOB, "gpu": []}, target_minutes=15); trial(w, 1)
    assert w.step("infer")["total"] == 4 and w.jobs.get("r-infer-0-0")["spec"]["gpu"] == []

def test_split_over_the_limit_stops_after_the_trial():
    w = Flows(); w.go("batch-infer", job=JOB, max_usd=1); trial(w, 10); f = w.fl.get("r"); assert f["state"] == "failed" and "max_usd" in f["reason"]


# --- approve, check, functions ---
ASK = "{name: ask, steps: [{approve: look, hours: 2}]}"

def test_approve():
    w = Flows(ASK); w.go("ask"); assert w.fl.listing()[0]["needs_you"] and "https://w/#flow=r" in w.notes.sent[-1]
    assert w.ctl.handle("POST", "/flows/r/approve", {}, {"yes": "no"})[0] == 400
    w.fl.approve("r", True); w.turn(); assert w.state() == "succeeded"

def test_no_answer_is_a_no_and_retry_asks_again():
    w = Flows(ASK); w.go("ask"); w.clock.t += 3 * 3600; w.turn(); f = w.fl.get("r"); assert f["state"] == "failed" and "nobody answered" in f["reason"]
    w.fl.retry("r"); w.turn(); w.fl.approve("r", False); w.turn(); assert "rejected" in w.fl.get("r")["reason"]

def test_check_both_ways():
    low = {"metrics": lambda x: {"best": .4, "best_part": x["parts"][0]}}
    for least, want in ((.3, "succeeded"), (.5, "failed")):
        w = Flows(functions=low); w.go("evaluate", jobs=[JOB], key="ndcg", at_least=least); w.end("r-run-0-0"); f = w.fl.get("r")
        assert f["state"] == want and (want == "succeeded" or "0.4" in f["reason"])

def test_sweep_runs_only_the_best():
    w = Flows(functions={"metrics": lambda x: {"best": 1, "best_part": x["parts"][1]}}); w.go("sweep", jobs=[JOB, JOB, JOB], key="k")
    for i in range(3): w.end(f"r-try-{i}-0")
    assert w.api.live() == ["r-full-1-0-1"] and w.jobs.get("r-full-1-0")["spec"]["env"]["RK_FRACTION"] == "1" and w.jobs.get("r-try-0-0")["spec"]["env"]["RK_FRACTION"] == "0.05"

def test_submit_hands_all_outputs_to_pack():
    w = Flows(); w.go("submit", jobs=[JOB, JOB], pack={**JOB, "gpu": []}); w.end("r-tracks-0-0"); w.end("r-tracks-1-0")
    assert w.jobs.get("r-package-0-0")["spec"]["inputs_from"] == ["r-tracks-0-0", "r-tracks-1-0"]
    w.end("r-package-0-0"); w.fl.approve("r", True); w.turn(); assert w.state() == "succeeded"

def test_parallel():
    w = Flows("{name: par, params: {job: {type: job}}, steps: [{parallel: [[{job: $job, name: a}], [{job: $job, name: b}, {function: f}]]}, {function: g, with: {x: $a.jobs, y: $b.jobs}}]}",
              functions={"f": lambda x: {}, "g": lambda x: x})
    w.go("par", job=JOB); assert len(w.api.live()) == 2; w.end("r-a-0-0"); w.end("r-b-0-0"); f = w.fl.get("r")
    assert f["state"] == "succeeded" and f["results"]["g"] == {"x": ["r-a-0-0"], "y": ["r-b-0-0"]}

def test_a_function_without_an_answer_ends():
    w = Flows("{name: fn, steps: [{function: nothing}]}"); w.go("fn"); w.clock.t += 3600; w.turn(); assert "no answer from lambda" in w.fl.get("r")["reason"]

def test_places():
    assert choose("auto", 5, 1, False, 0) == "lambda" and choose("auto", 40, 1, True, 0) == "ecs" and choose("ecs", 1, 1, True, 0) == "ecs"
    for bad in (("auto", 40, 1, False, 0), ("lambda", 40, 1, True, 0), ("ecs", 10, 1, True, .999), ("auto", 5, 99, True, 0)):
        with pytest.raises(ValueError): choose(*bad)


# --- the functions themselves ---
class Disk(dict):
    def list(self, p): return [k for k in self if k.startswith(p)]
    def lines(self, k): return self[k].splitlines()
    def write(self, k, chunks): self[k] = b"".join(chunks)

def test_merge():
    d = Disk({"pool/a/1.jsonl": b'{"q":1}\n{"q":2}', "pool/b/1.jsonl": b'{"q":3}\n\n'}); e = {"function": "merge", "key": "pool/f/result.json"}
    run({**e, "with": {"parts": ["pool/a/", "pool/b/"], "key": "q", "expect": 3}}, d)
    assert json.loads(d["pool/f/result.json"])["result"]["rows"] == 3 and d["pool/f/merged.jsonl"].count(b"\n") == 3
    for w, why in (({"expect": 4}, "expected 4"), ({"key": "z"}, "KeyError")):
        run({**e, "with": {"parts": ["pool/a/", "pool/b/"], **w}}, d); assert why in json.loads(d["pool/f/result.json"])["error"]
    d["pool/b/1.jsonl"] = b'{"q":1}'; run({**e, "with": {"parts": ["pool/a/", "pool/b/"], "key": "q"}}, d); assert "twice" in json.loads(d["pool/f/result.json"])["error"]

def test_metrics_and_unknown():
    d = Disk({"pool/a/m.json": b'{"k": 1}', "pool/b/m.json": b'{"k": 2}'})
    assert FUNCTIONS["metrics"]({"parts": ["pool/a/", "pool/b/"], "file": "m.json", "key": "k"}, d, "")["best_part"] == "pool/b/"
    run({"function": "nope", "key": "pool/r.json"}, d); assert "no function" in json.loads(d["pool/r.json"])["error"]

def test_reader_gives_every_byte():
    r, out = _Reader(iter([b"abc", b"", b"defg", b"h"])), io.BytesIO()
    while (c := r.read(3)): out.write(c)
    assert out.getvalue() == b"abcdefgh"


# --- the option SQS ---
def test_intake_takes_each_job_once_and_hands_back_bad_ones():
    from rk.apps.intake.lambda_handler import handler
    def m(i, b): return {"messageId": i, "body": json.dumps(b)}
    w = Flows()
    good = m("1", {"id": "q-1", "spec": JOB})
    assert handler({"Records": [good, good, m("3", {"id": "q-2", "spec": {"name": "x"}}), m("4", {})]}, ctl=w.ctl) == {"batchItemFailures": [{"itemIdentifier": "3"}, {"itemIdentifier": "4"}]}
    assert [j["id"] for j in w.jobs.jobs()] == ["q-1"] and w.jobs.get("q-1")["state"] == "queued" and not w.api.boxes
