"""What the QA of 2026-12-31 broke (research notes: qa_backend.md). Each test failed before its fix."""
import json

import pytest
from test_jobs import GRACE, World, spec

from rk.core.cache.ports.model_hub import ModelHubDown
from rk.core.job.model.job_spec import JobSpec
from rk.core.pool.model.sandbox import OutOfCredit
from rk.services.job.impl.default_job_manager import TickFailed


# C1: stop in the middle of a launch
@pytest.mark.parametrize("call", ["credit_left", "create"])
@pytest.mark.parametrize("dies", [False, True])
def test_stop_while_launching_leaves_no_sandbox(call, dies):
    w = World()
    w.jobs.submit(spec(), "x")
    real, create, done = getattr(w.api, call), w.api.create, []

    def slow(*a):
        if not done:
            done.append(1)
            w.jobs.stop("x")                # the user, at this very moment
        return real(*a)

    def last(*a):
        (slow if call == "create" else create)(*a)
        raise KeyboardInterrupt             # created, and the process is gone
    setattr(w.api, call, slow)
    if dies:
        w.api.create = last
    try:
        w.jobs.step("x")
    except KeyboardInterrupt:
        pass
    w.api.create = create
    for _ in range(3):
        w.clock.t += GRACE
        w.jobs.tick()
    assert w.st() == "cancelled" and not w.api.live() and w.holds() == []


def test_stop_before_the_launch_record_ends_the_sandbox_at_once():
    w = World()
    w.jobs.submit(spec(), "x")
    left, done = w.api.credit_left, []
    w.api.credit_left = lambda a: (done or done.append(w.jobs.stop("x")["state"]), left(a))[1]
    assert w.jobs.step("x")["state"] == "cancelled" and not w.api.live() and w.holds() == []


def test_a_wanted_run_is_never_swept():
    w = World()
    w.go()
    for _ in range(5):
        w.clock.t += 1000
        w.jobs.tick()
    assert w.api.live() == ["x-1"] and w.st() == "running"


# C2: one bad job
@pytest.mark.parametrize("bad", [{"cpu": "4"}, {"memory_gib": "32GB"}, {"priority": None}, {"cpu": float("nan")}, {"hours": float("inf")}, {"cpu": -1000},
                                 {"command": "a\ud800"}, {"env": {"A": 1}}, {"outputs": "out"}, {"count": 1.5}, {"count": True}, {"memory_gib": 0}, {"gpu": [1]},
                                 {"models": [None]}])
def test_wrong_types_never_reach_the_queue(bad):
    with pytest.raises(ValueError):
        spec(**bad)


def test_one_broken_record_does_not_stop_the_others():
    w = World({"a": 100})
    w.jobs.submit(spec(), "bad")
    w.jobs.submit(spec(), "good")
    r, v = w.store.get("jobs/bad")
    w.store.put("jobs/bad", {**r, "spec": {**r["spec"], "hours": "three"}}, v)
    with pytest.raises(TickFailed):
        w.jobs.tick()
    assert w.st("good") == "running" and "had a problem" in w.jobs.get("bad")["reason"]


def test_stop_on_a_silent_account_waits_for_it():
    w = World()
    w.go()
    w.api.down = {w.where()}
    assert w.jobs.stop("x")["state"] == "running"
    w.jobs.tick()
    w.api.down = set()
    w.jobs.tick()
    assert w.st() == "cancelled" and w.holds() == []


def test_hugging_face_down_costs_no_try():
    w = World({"a": 50}, sizes={"o/m": 1})
    size, w.cache.hub.size_gb = w.cache.hub.size_gb, lambda m: (_ for _ in ()).throw(ModelHubDown("503"))
    w.go(models=["o/m"])
    for _ in range(6):
        w.jobs.tick()
    assert w.st() == "running" and w.jobs.get("x")["attempt"] == 1
    w.cache.hub.size_gb = size
    w.jobs.tick()
    assert w.api.live("warm-")


# M1: the month
def test_an_account_rests_one_hour_not_one_month():
    w = World({"a": 30})
    w.api.fail_create["a"] = [OutOfCredit("limit")]
    w.go()
    assert w.st() == "queued"
    w.clock.t += 3601
    w.jobs.tick()
    assert w.st() == "running" and sum("out of credit" in n for n in w.notes.sent) == 1


# M4, M5
def test_an_account_gone_for_good_ends_its_runs():
    w = World()
    w.go(max_attempts=1)
    w.api.down = {w.where()}
    w.jobs.tick()
    w.clock.t += 700
    w.jobs.tick()
    w.jobs.tick()
    assert w.st() == "running" and sum("not answered" in n for n in w.notes.sent) == 1
    w.clock.t += 3 * 3600 + 901
    w.jobs.tick()
    assert w.st() == "failed" and w.holds() == []


def test_a_job_nobody_can_ever_pay_is_refused():
    w = World()
    w.api.month = 30
    with pytest.raises(ValueError, match="no account ever has"):
        w.jobs.submit(spec(gpu=["H200"], count=8, hours=24), "x")


def test_a_job_behind_another_says_so():
    w = World({"a": 9})
    w.jobs.submit(spec(priority=1), "big")
    w.jobs.submit(spec(hours=.1), "small")
    w.api.credit["a"] = 5
    w.jobs.tick()
    assert "waits behind big" in w.jobs.get("small")["reason"]


# M6, M7
def test_checkpoints_go_with_the_archive():
    w = World()
    gone = []
    w.jobs.drop_checkpoints = gone.append
    w.go()
    w.finish("x-1")
    w.clock.t += 15 * 86400
    w.jobs.tick()
    assert gone == ["x"]


def test_a_record_of_another_version_is_read():
    s = JobSpec.stored({"name": "a", "command": "b", "gpu": ["NEW-GPU"], "hours": 2, "new_field": 1})
    assert s.max_usd() > 0 and s.cpu == 2.0


# minor 1, 4, 7, 10
def test_cost_is_kept_when_the_process_dies_before_the_release():
    w = World({"a": 20})
    w.go()
    w.clock.t += 3 * 3600
    w.api.end(w.box("x-1"))
    real, w.pool._release = w.pool._release, lambda *a: (_ for _ in ()).throw(KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        w.jobs.tick()
    w.pool._release = real
    w.jobs.tick()
    assert w.holds() == [] and w.pool.capacity()["usd"] == pytest.approx(20 - 1 - 7.97, abs=.02)


def test_resume_is_not_billed_yet():
    w = World()
    w.go()
    w.finish("x-1")
    r, v = w.store.get("jobs/x")
    w.store.put("jobs/x", {**r, "billed": True}, v)
    assert w.jobs.resume("x")["billed"] is False


def test_a_name_without_latin_letters():
    w = World()
    assert w.jobs.submit(spec(name="日本")).startswith("job-")


# M3: the worker
def test_worker_errors_leave_a_log_and_a_result(tmp_path):
    from test_worker import DirS3, go
    s3 = DirS3(tmp_path / "s3")
    assert go(tmp_path, s3, bundle="pool/code/none.tgz", command="true") == 70
    assert json.loads(s3.get("attempt-1/result.json"))["reason"] == "worker_error" and b"the worker failed" in s3.get("attempt-1/run.log")


def test_outputs_go_to_s3_when_the_hub_refuses(tmp_path, monkeypatch):
    from test_worker import DirS3, go

    from rk.apps.worker import main as w
    monkeypatch.setattr(w, "to_hub", lambda *a: False)
    s3 = DirS3(tmp_path / "s3")
    assert go(tmp_path, s3, command="mkdir out; truncate -s 60000000 out/m", outputs=["out"], hf_repo="o/r") == 0
    assert len(s3.get("out/out/m")) == 60_000_000


def test_our_lines_start_on_a_new_line(tmp_path):
    from test_worker import DirS3, go
    s3 = DirS3(tmp_path / "s3")
    go(tmp_path, s3, command="printf ' 10%%|# | 1/10'")
    assert b"1/10\n[rk] exit 0" in s3.get("attempt-1/run.log") or b"1/10\n[rk] outputs" in s3.get("attempt-1/run.log")


def test_the_client_sends_an_id_so_that_repeating_is_safe():
    from rk.apps.cli.gateway import Gateway
    seen = []

    class C:
        def handle(self, m, p, q, b):
            seen.append((b or {}).get("id"))
            return 200, {}
    g = Gateway(C())
    g.url, g.c = "", C()
    g.call("POST", "/jobs", {"spec": {"name": "My Job"}})
    g.call("POST", "/jobs/my-job-aabbcc/rerun", {})
    g.call("POST", "/jobs", {"spec": {"name": "x"}, "id": "mine"})
    assert seen[0].startswith("my-job-") and seen[1].startswith("my-job-") and seen[1] != "my-job-aabbcc" and seen[2] == "mine"
