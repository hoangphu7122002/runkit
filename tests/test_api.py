import json

import pytest
from test_jobs import Clock, spec

from rk.adapters.memory.fake_sandbox_provider import FakeHub, FakeSandboxProvider, ListNotifier
from rk.adapters.memory.memory_state_store import MemoryStateStore
from rk.apps.wiring.build import build_controller


class Files:
    def __init__(self): self.r = {}
    def result(self, run): return self.r.get(run)
    def heartbeat(self, run): return {"progress": {"done": 1, "total": 2, "eta_s": 9}}
    def log_tail(self, run, n=0): return f"log of {run}"
    def outputs(self, j): return [{"path": "out/a", "bytes": 1}]


@pytest.fixture
def g():
    api, files, clock = FakeSandboxProvider({"acct-a": 30, "acct-b": 30}), Files(), Clock()
    c = build_controller(api, MemoryStateStore(), FakeHub({}), ListNotifier(), files, clock); c.api, c.files, c.clock = api, files, clock
    return c


def S(**k): return spec(**k).to_dict()

def test_job_life(g):
    s, j = g.handle("POST", "/jobs", {}, {"spec": S(), "id": "x"}); assert s == 200 and j["state"] == "running" and j["progress"]["eta_s"] == 9
    assert g.handle("GET", "/jobs/x/log")[1]["text"] == "log of x-1" and g.handle("GET", "/jobs", {"open": "1"})[1]["jobs"][0]["id"] == "x"
    assert g.handle("POST", "/jobs/x/stop")[1]["state"] == "cancelled" and g.handle("GET", "/jobs", {"open": "1"})[1]["jobs"] == []
    n = g.handle("POST", "/jobs/x/rerun", {}, {"change": {"hours": 1}})[1]; assert n["id"] != "x" and n["hours"] == 1

def test_the_page_of_one_job_shows_start_and_gpu_use(g):
    g.files.heartbeat = lambda run: {"started": 100.0, "gpu_util": 87, "gpu_peak_mb": 14200, "progress": None} if run == "x-1" else None
    g.handle("POST", "/jobs", {}, {"spec": S(), "id": "x"}); j = g.handle("GET", "/jobs/x")[1]
    assert (j["started"], j["gpu_util"], j["gpu_peak_mb"], j["ended"]) == (100.0, 87, 14200, None)
    row = g.handle("GET", "/jobs")[1]["jobs"][0]; assert row["started"] == 100.0 and "gpu_util" not in row
    g.handle("POST", "/jobs/x/stop"); j = g.handle("GET", "/jobs/x")[1]
    assert j["ended"] and j["gpu_util"] is None and j["gpu_peak_mb"] == 14200 and "progress" not in j
    g.handle("POST", "/jobs/x/resume"); j = g.handle("GET", "/jobs/x")[1]
    assert j["state"] == "running" and j["ended"] is None and j["started"] is None     # run 2 has not spoken yet

def test_money_on_hold_is_that_of_all_projects_and_only_running_jobs(g):
    a = g.handle("POST", "/jobs", {}, {"spec": S(project="p"), "id": "a"})[1]
    g.handle("POST", "/jobs", {}, {"spec": S(project="q", depends_on=["a"]), "id": "b"})      # queued behind a
    for q in ({}, {"project": "q"}, {"open": "1"}): assert g.handle("GET", "/jobs", q)[1]["held_usd"] == round(a["max_usd"], 2)
    assert [j["id"] for j in g.handle("GET", "/jobs", {"project": "q"})[1]["jobs"]] == ["b"]
    g.handle("POST", "/jobs/a/stop"); assert g.handle("GET", "/jobs")[1]["held_usd"] == 0

def test_errors(g):
    for a, code in ((("GET", "/jobs/nope"), 404), (("GET", "/x"), 404), (("POST", "/jobs", {}, {}), 400), (("POST", "/jobs", {}, {"spec": {"nmae": 1}}), 400),
                    (("POST", "/jobs", {}, {"spec": S(), "id": "BAD ID"}), 400)):
        s, b = g.handle(*a); assert s == code and b["error"]

def test_no_account_name_anywhere(g):
    g.handle("POST", "/jobs", {}, {"spec": S(), "id": "x"})
    for p in ("/capacity", "/catalog", "/jobs", "/jobs/x", "/models", "/jobs/x/log"): assert "acct-" not in json.dumps(g.handle("GET", p)[1])

def test_cost_compare_finds_the_cheapest_gpu(g):
    m = g.handle("POST", "/cost/measure", {}, {"spec": S(checkpoint_dir="c"), "gpus": ["L4", "L40S", "H100"]})[1]["measured"]
    assert g.handle("POST", "/cost/measure", {}, {"spec": S(checkpoint_dir="c"), "gpus": ["L4"]})[1]["measured"]["L4"] == m["L4"]      # not twice
    for gpu, rate in (("L4", .02), ("L40S", .1)):
        g.files.r[f"{m[gpu]}-1"] = {"reason": "measured", "exit_code": 0, "progress": {"rate": rate, "total": 1000, "before_s": 100}}
        g.api.end(next(i for i, b in g.api.boxes.items() if b["name"] == f"{m[gpu]}-1"))
    g.j.tick(); c = g.handle("POST", "/cost/compare", {}, {"spec": S(), "measured": m})[1]
    o = {x["gpu"]: x for x in c["options"]}
    assert c["cheapest"] == "L40S" and c["pending"] == ["H100"] and o["L4"]["hours"] == pytest.approx(13.92, abs=.01) and o["L40S"]["hours"] == pytest.approx(2.81, abs=.01)
    assert o["L4"]["usd"] > o["L40S"]["usd"] and o["L40S"]["fits_now"]

def test_real_cost_replaces_the_estimate(g):
    g.handle("POST", "/jobs", {}, {"spec": S(), "id": "x"}); g.clock.t += 3600; g.api.end("sb-1"); g.j.tick()
    assert not g.handle("GET", "/jobs/x")[1]["billed"]
    g.clock.t += 2000; g.j.tick(); j = g.handle("GET", "/jobs/x")[1]; assert j["billed"] and j["usd"] == .5


def test_cost_of_two_small_gpus_against_one_big(g):
    m = g.handle("POST", "/cost/measure", {}, {"spec": S(), "gpus": ["L4:2", "L40S"]})[1]["measured"]
    assert {b["name"]: b for b in g.api.boxes.values()}.keys() == {f"{x}-1" for x in m.values()} and g.j.get(m["L4:2"])["spec"]["count"] == 2
    for gpu, rate in (("L4:2", .1), ("L40S", .1)):
        g.files.r[f"{m[gpu]}-1"] = {"reason": "measured", "exit_code": 0, "progress": {"rate": rate, "total": 1000, "before_s": 100}}
        g.api.end(next(i for i, b in g.api.boxes.items() if b["name"] == f"{m[gpu]}-1"))
    g.j.tick()
    c = g.handle("POST", "/cost/compare", {}, {"spec": S(), "measured": m})[1]
    assert c["cheapest"] == "L4:2" and c["options"][0]["usd_per_hour"] == pytest.approx(2 * .74 + .67, abs=.01)


def test_help_for_the_form():
    from rk.adapters.memory.fake_sandbox_provider import FakeHub, FakeSandboxProvider, ListNotifier
    from rk.adapters.memory.memory_state_store import MemoryStateStore
    from rk.apps.wiring.build import build_controller
    c = build_controller(FakeSandboxProvider({"a": 30}), MemoryStateStore(), FakeHub({"Qwen/Qwen3-4B": 8.14}), ListNotifier(), None)
    assert c.handle("GET", "/models/find", {"q": "qwen3"}) == (200, {"models": ["Qwen/Qwen3-4B"]}) and c.handle("GET", "/models/find", {"q": "q"})[1] == {"models": []}
    assert c.handle("GET", "/models/look", {"model": "Qwen/Qwen3-4B"})[1] == {"model": "Qwen/Qwen3-4B", "exists": True, "gb": 8.1, "ready": False}
    assert c.handle("GET", "/models/look", {"model": "no/such"})[1]["exists"] is False and c.handle("GET", "/models/look", {"model": "../x"})[0] == 400
    s = {"name": "a", "command": "python x.py", "gpu": ["L4"]}
    twin = lambda **k: c.handle("POST", "/quote", {}, {"spec": {**s, **k}})[1]["twin"]  # noqa: E731
    assert twin() is None
    c.j.submit(__import__("rk.core.job.model.job_spec", fromlist=["JobSpec"]).JobSpec(**s), "a-1")
    assert twin(name="other", hours=2)["id"] == "a-1" and twin(command="python y.py") is None and twin(env={"SEED": "2"}) is None
    c.j.stop("a-1"); assert twin() is None
