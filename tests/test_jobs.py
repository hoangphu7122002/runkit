import threading

import pytest

from rk.adapters.memory.fake_sandbox_provider import FakeHub, FakeSandboxProvider, ListNotifier
from rk.adapters.memory.memory_state_store import MemoryStateStore
from rk.apps.wiring.build import build
from rk.core.cache.rules.lru import DoesNotFit, to_evict
from rk.core.job.model.job_spec import JobSpec
from rk.core.pool.model.sandbox import AccountView, NoCapacity, OutOfCredit, UnknownOutcome
from rk.core.pool.rules.choose import choose, month_end

GRACE = 121


class Clock:
    t = 1_798_700_000.0
    def __call__(self): return self.t


class World:
    def __init__(self, credit=None, sizes=None, store=None, api=None, clock=None, **cache):
        self.api = api or FakeSandboxProvider(credit or {"a": 5, "b": 12, "c": 30})
        self.store, self.clock, self.notes = store or MemoryStateStore(), clock or Clock(), ListNotifier()
        self.jobs, self.pool, self.cache = build(self.api, self.store, FakeHub(sizes or {}), self.notes, self.clock, **cache)
    def go(self, id="x", **k):
        j = self.jobs.submit(spec(**k), id); self.jobs.step(j); return j
    def st(self, j="x"): return self.jobs.get(j)["state"]
    def where(self, j="x"): return self.store.get(f"runs/{j}-{self.jobs.get(j)['attempt']}")[0]["account"]
    def holds(self): return sum((list((self.store.get(f"accounts/{a}")[0] or {}).get("holds", {})) for a in self.api.accounts()), [])
    def box(self, name): return next(i for i, b in self.api.boxes.items() if b["name"].startswith(name) and b["status"].state != "done")
    def finish(self, name, reason="exited", code=0): self.api.end(self.box(name), reason, code); self.jobs.tick()


def spec(**k): return JobSpec(**{"name": "t", "command": "python x.py", "gpu": ["L40S"], "hours": 3, **k})   # at most about $7.97


# --- choosing and money ---
def test_least_money_that_still_fits():
    w = World(); w.go(); assert w.st() == "running" and w.where() == "b"

def test_gpu_limit():
    v = [AccountView("a", 30, held_gpus=9), AccountView("b", 30)]
    assert choose(v, 1, 2) == "b" and choose(v, 1, 1) == "a" and choose(v, 1, 2, {"b"}) is None

@pytest.mark.parametrize("bad", [{"gpu": ["H900"]}, {"hours": 25}, {"hours": 0}, {"command": ""}, {"count": 9}, {"gpu": ["L4", "A10"], "count": 5}, {"models": ["qwen"]}])
def test_bad_spec(bad):
    with pytest.raises(ValueError): spec(**bad)

def test_no_caller_ever_sees_an_account():
    w = World({"secret-account": 100}); w.go()
    assert "secret-account" not in repr((w.jobs.jobs(), w.pool.capacity(), w.pool.quote(spec()), w.pool.check("x-1"), w.notes.sent))

def test_waits_for_money_then_runs():
    w = World({"a": 9}); w.jobs.submit(spec(), "x"); w.api.credit["a"] = 5; w.jobs.tick(); assert w.st() == "queued" and not w.api.boxes
    w.api.credit["a"] = 30; w.jobs.tick(); assert w.st() == "running"

def test_held_money_is_not_free():
    w = World({"a": 12}); w.go("x"); w.go("y"); assert w.st("y") == "queued" and len(w.api.live()) == 1

def test_cost_counts_before_modal_reports_it():
    w = World({"a": 16.6}); w.go(); w.clock.t += 3 * 3600; w.finish("x-1")
    assert w.st() == "succeeded" and w.pool.capacity()["usd"] == pytest.approx(16.6 - 7.97 - 1, abs=.02) and w.jobs.get("x")["usd"] == pytest.approx(7.97, abs=.01)

def test_parallel_launches_never_overspend():
    w = World({"a": 20, "b": 20}); ws = [World(store=w.store, api=w.api, clock=w.clock) for _ in range(12)]
    ts = [threading.Thread(target=q.go, args=(f"j{i}",)) for i, q in enumerate(ws)]
    [t.start() for t in ts]; [t.join() for t in ts]
    for a in "ab": assert len([b for b in w.api.boxes.values() if b["account"] == a]) * 7.97 + 1 <= 20
    w.jobs.tick(); assert len(w.api.live()) == 4

# --- failures ---
def test_no_capacity_next_account():
    w = World(); w.api.fail_create["b"] = [NoCapacity("full")]; w.go(); assert w.where() == "c" and w.holds() == ["x-1"]

def test_refused_everywhere_waits():
    w = World({"a": 30}); w.api.fail_create["a"] = [NoCapacity("full")]; w.go()
    assert w.st() == "queued" and "no capacity" in w.jobs.get("x")["reason"] and not w.holds()
    w.jobs.tick(); assert w.st() == "running"

def test_out_of_credit_rests_until_reset():
    w = World(); w.api.fail_create["b"] = [OutOfCredit()]; w.go("x"); w.go("y", hours=1); assert (w.where("x"), w.where("y")) == ("c", "a")
    w.clock.t = month_end(w.clock.t) + 1; w.go("z"); assert w.where("z") == "b"

def test_lost_reply_is_adopted():
    w = World(); w.api.fail_create["b"] = [("after", UnknownOutcome("cut"))]; w.go(); w.jobs.tick(); w.jobs.tick()
    assert w.st() == "running" and len(w.api.boxes) == 1

def test_lost_request_retried_after_checking():
    w = World(); w.api.fail_create["b"] = [UnknownOutcome("cut")]; w.go(); w.jobs.tick(); assert not w.api.boxes
    w.clock.t += GRACE; w.jobs.tick(); assert w.st() == "running" and len(w.api.boxes) == 1 and w.holds() == ["x-2"]

def test_silent_account_is_not_a_dead_job():
    w = World(); w.go(); w.api.down = {"b"}; w.clock.t += 7200; w.jobs.tick(); assert w.st() == "running" and len(w.api.boxes) == 1

def test_preempted_runs_again():
    w = World(); w.go(); w.finish("x-1", "preempted", 137); assert w.st() == "running" and w.api.live() == ["x-2"]

def test_gives_up():
    w = World({"a": 1000}); w.go(max_attempts=2); w.finish("x-1", "preempted"); w.finish("x-2", "preempted")
    assert w.st() == "failed" and not w.holds() and w.notes.sent[-1].startswith("❌")

@pytest.mark.parametrize("why", ["failed", "timeout", "memory_limit"])
def test_own_failures_not_retried(why):
    w = World(); w.go(); w.finish("x-1", why, 1); assert w.st() == "failed" and why in w.jobs.get("x")["reason"] and len(w.api.boxes) == 1

def test_money_spent_outside_stops_our_runs_and_moves_them():
    w = World(); w.go(max_attempts=1); assert w.where() == "b"
    w.api.credit["b"] = .6; w.jobs.tick(); assert w.where() == "b"            # low, but not at the edge
    w.api.credit["b"] = .4; w.jobs.tick(); assert w.st() == "running" and w.where() == "c"
    assert [b["account"] for b in w.api.boxes.values() if b["status"].state != "done"] == ["c"] and sum("almost gone" in n for n in map(str, w.notes.sent)) == 1
    w.jobs.tick(); assert w.where() == "c"

def test_cut_that_dies_before_the_stop_is_finished_by_the_next_tick():
    w = World(); w.go(max_attempts=1); w.api.credit["b"] = .4; stop = w.api.stop
    def dead(*a): raise RuntimeError("process killed")
    w.api.stop = dead
    with pytest.raises(Exception): w.jobs.tick()
    w.api.stop = stop; w.jobs.tick(); assert w.where() == "c"

def test_a_run_that_ended_well_before_the_cut_stays_a_success():
    w = World(); w.go(); w.api.credit["b"] = .4; w.api.end(w.box("x-1")); w.jobs.tick(); assert w.st() == "succeeded"

def test_spend_limit_moves_without_a_try():
    w = World(); w.go(max_attempts=1); w.finish("x-1", "spend_limit"); assert w.st() == "running" and w.where() == "c"

def test_stop_and_resume():
    w = World({"a": 12}); w.go("x"); w.go("y")
    assert w.jobs.stop("y")["state"] == "cancelled" and w.jobs.stop("x")["state"] == "cancelled" and not w.api.live() and not w.holds()
    w.api.credit["a"] = 40; assert w.jobs.resume("x", 1)["state"] == "running" and w.api.live() == ["x-2"]

def test_volume_checkpoint_stays_in_place():
    w = World({"a": 9, "b": 50}); w.go(checkpoint_store="volume"); assert w.where() == "a"
    w.api.credit["b"] = 8.6; w.finish("x-1", "preempted"); assert w.where() == "a"      # b would be the cheaper fit

def test_orphan_sandbox_is_stopped():
    from rk.core.pool.model.sandbox import SandboxRequest
    w = World(); w.go(); w.api.create("c", SandboxRequest("ghost-1", [], "i")); w.jobs.tick(); assert w.api.live() == ["x-1"]

# --- chains and priority ---
def test_chain():
    w = World({"a": 100}); w.go("e"); w.go("r", depends_on=["e"]); w.go("s", depends_on=["r"]); w.jobs.tick(); assert w.api.live() == ["e-1"]
    w.finish("e-1"); w.jobs.tick(); assert w.api.live() == ["r-1"]
    w.finish("r-1", "failed", 1); w.jobs.tick(); assert w.st("s") == "cancelled"
    with pytest.raises(KeyError): w.go("q", depends_on=["nope"])

def test_priority_first_and_not_starved_by_small_jobs():
    w = World({"a": 9}); w.go("run"); w.jobs.submit(spec(hours=.1), "small"); w.jobs.submit(spec(priority=5), "urgent"); w.jobs.tick()
    assert w.st("small") == "queued"
    w.finish("run-1"); w.api.credit["a"] = 9; w.clock.t += 4 * 3600; w.jobs.tick(); assert w.st("urgent") == "running"

# --- model cache ---
M, N = "q/big", "q/small"
def test_cpu_downloads_before_the_gpu_starts():
    w = World({"a": 100}, {M: 60}); w.go(models=[M]); assert w.api.live() == [w.api.boxes["sb-1"]["name"]] and w.api.live("warm-")
    assert w.api.boxes["sb-1"]["request"].gpu == []
    w.finish("warm-"); w.jobs.tick(); assert w.api.live() == ["x-1"] and w.cache.listing()[0]["in_use"] == 1
    w.finish("x-1"); assert w.cache.listing()[0]["in_use"] == 0

def test_two_jobs_share_one_download():
    w = World({"a": 100}, {M: 60}); w.go("x", models=[M]); w.go("y", models=[M]); assert len(w.api.live("warm-")) == 1
    w.finish("warm-"); w.jobs.tick(); assert sorted(w.api.live()) == ["x-1", "y-1"]

def test_prefers_the_account_that_has_the_model():
    w = World({"a": 20, "b": 90}, {M: 60}); w.api.credit["a"] = 0; w.go(models=[M]); w.finish("warm-"); w.jobs.tick(); w.finish("x-1")
    w.api.credit["a"] = 20; w.go("y", models=[M]); assert w.where("y") == "b" and w.api.live() == ["y-1"]

def test_lru_eviction_keeps_used_and_pinned():
    ms = {k: {"gb": 200, "state": "ready", "last_used": i, "used_by": []} for i, k in enumerate("abc")}
    assert to_evict(ms, 50) == [] and to_evict(ms, 150) == ["a"]
    ms["a"]["pinned"] = True; assert to_evict(ms, 150) == ["b"]
    ms["b"]["used_by"] = ["r"]; ms["c"]["used_by"] = ["r"]
    with pytest.raises(DoesNotFit): to_evict(ms, 150)

def test_eviction_reaches_the_download_job():
    w = World({"a": 100}, {M: 60, N: 50}, limit_gb=100, target_gb=80); w.go("x", models=[M]); w.finish("warm-"); w.jobs.tick(); w.finish("x-1")
    w.go("y", models=[N]); assert f'"delete": ["{M}"]' in w.api.boxes[w.box("warm-")]["request"].env["RK_WARM"]

def test_unknown_model_fails_clearly():
    w = World({"a": 100}); w.go(models=["no/such"]); assert w.st() == "failed" and "not found" in w.jobs.get("x")["reason"] and not w.holds() and not w.api.boxes

def test_failed_download_tried_three_times():
    w = World({"a": 100}, {M: 60}); w.go(models=[M])
    for _ in range(3): w.clock.t += 5; w.finish("warm-", "failed", 1); w.jobs.tick(); w.jobs.tick()
    assert w.st() == "failed" and "3 times" in w.jobs.get("x")["reason"] and not w.holds()

# --- stateless: die after ANY single write; a new process finishes the job ---
class Died(BaseException): pass
class DyingStore:
    def __init__(self, inner, left): self.i, self.left = inner, left
    def get(self, k): return self.i.get(k)
    def scan(self, p): return self.i.scan(p)
    def put(self, k, o, v):
        r = self.i.put(k, o, v); self.left -= 1
        if self.left == 0: raise Died
        return r

@pytest.mark.parametrize("ending", ["exited", "preempted"])
@pytest.mark.parametrize("models", [[], [M]])
@pytest.mark.parametrize("n", range(1, 26))
def test_death_after_every_write(n, models, ending):
    api, real, clock = FakeSandboxProvider({"a": 100, "b": 100}), MemoryStateStore(), Clock()
    kw = dict(api=api, clock=clock, sizes={M: 60})
    World(store=real, **kw).jobs.submit(spec(models=models), "x")
    def drive(w, rounds):
        for _ in range(rounds):
            w.jobs.tick()
            assert len(api.live("x-")) <= 1 and len(api.live("warm-")) <= 1
            for i, b in list(api.boxes.items()):
                if b["status"].state != "done": api.end(i, ending if b["name"] == "x-1" else "exited", 0)
    try: drive(World(store=DyingStore(real, n), **kw), 5)
    except Died: pass
    for _ in range(4): clock.t += GRACE; drive(World(store=real, **kw), 4)
    w = World(store=real, **kw)
    assert w.st() == "succeeded" and not w.holds() and not api.live()
    assert len([b for b in api.boxes.values() if b["name"].startswith("x-")]) <= (2 if ending == "preempted" else 1)
    assert all(not m["in_use"] for m in w.cache.listing())


def test_a_guard_says_why():
    w = World(); w.go(); w.finish("x-1", "failed", 75)
    assert "no progress" in w.jobs.get("x")["reason"] and "exit 75" in w.jobs.get("x")["reason"]


def test_secrets_travel_by_name_only():
    w = World(); w.go(secrets=["giulia"]); assert next(iter(w.api.boxes.values()))["request"].secrets == ["giulia"]
    with pytest.raises(ValueError): spec(secrets=["KEY=abc"])


def test_the_parts_of_the_money_add_up():
    w = World({"a": 20, "b": 10}); w.go(); c = w.pool.capacity()
    assert c["held_usd"] > 0 and c["reserve_usd"] == 2 and c["holds"] == [{"job": "x", "usd": c["held_usd"]}]
    assert c["credit_usd"] == 30 == pytest.approx(c["held_usd"] + c["settling_usd"] + c["reserve_usd"] + c["usd"], abs=.02)


def test_a_job_above_the_money_left_is_refused():
    w = World({"a": 5, "b": 8.5})                       # one attempt: about $7.97, and $1 stays
    with pytest.raises(ValueError, match=r"at most \$7.50"): w.go()
    assert "at most $7.50" in w.pool.quote(spec())["refused"] and w.jobs.jobs() == [] and not w.api.boxes
    w.go("small", hours=1); assert w.st("small") == "running"
    w.api.credit["b"] = 9; w.go("x"); assert w.st() == "running"

def test_money_that_is_only_held_makes_a_job_wait():
    w = World({"a": 12}); w.go("x"); w.go("y"); assert w.st("y") == "queued" and "refused" not in w.pool.quote(spec())

def test_the_same_job_sent_again_is_not_refused_and_a_silent_account_refuses_nothing():
    w = World({"a": 9}); w.go(); w.api.credit["a"] = 1; assert w.jobs.submit(spec(), "x") == "x"
    w.finish("x-1", "exited", 1)
    with pytest.raises(ValueError, match="at most"): w.jobs.resume("x")
    v = World({"a": 1}); v.api.down = {"a"}; v.jobs.submit(spec(), "z"); assert v.st("z") == "queued"
