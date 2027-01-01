"""Old jobs leave jobs/ (what a tick reads) but nothing about them is lost. And: an account that was removed."""
import pytest
from test_jobs import World, spec

from rk.core.kernel.ports.state_store import Conflict

DAY = 86400


def old(**k):
    w = World()
    w.go(**k)
    w.finish("x-1")
    w.clock.t += 15 * DAY
    w.jobs.tick()
    return w


def test_moves_after_two_weeks_only():
    w = World()
    w.go()
    w.finish("x-1")
    w.clock.t += 13 * DAY
    w.jobs.tick()
    assert "jobs/x" in w.store.data
    w.clock.t += 2 * DAY
    w.jobs.tick()
    assert "jobs/x" not in w.store.data and w.st() == "succeeded"
    assert w.jobs.jobs() == [] and [j["id"] for j in w.jobs.jobs(archived=True)] == ["x"]


def test_an_open_job_never_moves():
    w = World({"a": 9})
    w.jobs.submit(spec(), "x"); w.api.credit["a"] = 1
    w.clock.t += 60 * DAY
    w.jobs.tick()
    assert w.st() == "queued" and "jobs/x" in w.store.data


def test_same_id_is_still_the_same_job():
    w = old()
    w.go()
    assert len(w.api.boxes) == 1


def test_stop_and_resume_from_the_archive():
    w = old()
    assert w.jobs.stop("x")["state"] == "succeeded"
    assert w.jobs.resume("x")["state"] == "running" and w.jobs.get("x")["attempt"] == 2
    assert len(w.jobs.jobs(archived=True)) == 1
    w.finish("x-2")
    w.clock.t += 15 * DAY
    w.jobs.tick()
    assert "jobs/x" not in w.store.data and len(w.jobs.get("x")["history"]) == 2


def test_a_new_job_may_depend_on_an_archived_one():
    w = old()
    w.jobs.submit(spec(depends_on=["x"]), "y")
    w.jobs.tick()
    assert w.st("y") == "running"


def test_dying_between_copy_and_delete_loses_nothing():
    w = World()
    w.go()
    w.finish("x-1")
    w.clock.t += 15 * DAY
    real, w.store.delete = w.store.delete, lambda k, v: (_ for _ in ()).throw(Conflict(k))
    w.jobs.tick()
    assert w.st() == "succeeded" and len(w.jobs.jobs(archived=True)) == 1
    w.store.delete = real
    w.jobs.tick()
    assert "jobs/x" not in w.store.data


def test_delete_needs_the_current_version():
    s = World().store
    v = s.put("k/1", {"a": 1}, None)
    s.put("k/1", {"a": 2}, v)
    with pytest.raises(Conflict):
        s.delete("k/1", v)


@pytest.mark.parametrize("extra", [{}, {"checkpoint_dir": "ckpt", "checkpoint_store": "volume"}])
def test_a_removed_account_does_not_block_its_jobs(extra):
    w = World()
    w.go(**extra)
    gone = w.where()
    keep = [a for a in w.api.accounts() if a != gone]
    w.api.accounts = lambda: keep
    w.jobs.tick()
    assert w.st() == "running" and w.where() != gone
