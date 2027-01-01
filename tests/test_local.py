"""rk local with real processes: no fakes, no network."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from rk.adapters.local.folder_s3 import FolderS3
from rk.adapters.local.sqlite_state_store import SqliteStateStore
from rk.apps.local import demo
from rk.apps.local.server import Local
from rk.core.kernel.ports.state_store import Conflict

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs bash and file locks")


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("RK_LOCAL", str(tmp_path))
    monkeypatch.setattr(demo, "WORK", demo.WORK.replace("sleep(0.5)", "sleep(0.1)"))
    monkeypatch.setenv("RK_LOCAL_TICK", "0.1")

    class Quiet:
        def send(self, text): pass
    a = Local(at_once=3, notifier=Quiet())
    yield a
    for name in a.c.p.p.running("this-machine"):
        a.c.p.p.stop("this-machine", name)


def until(app, check, seconds=40):
    end = time.time() + seconds
    while time.time() < end:
        app.tick()
        got = check()
        if got:
            return got
        time.sleep(0.1)
    raise AssertionError("took too long")


def call(app, method, path, body=None):
    status, out = app.c.handle(method, path, {}, body)
    assert status == 200, out
    return out


def job(**kw):
    return {"name": "count", "project": "demo", "command": "python work.py", "bundle": demo.bundle(), "hours": .1, "outputs": ["out"],
            "partial_outputs": ["out"], **kw}


def ended(app, jid):
    r = call(app, "GET", f"/jobs/{jid}")
    return r if r["state"] in ("succeeded", "failed", "cancelled") else None


def test_a_killed_job_goes_on_where_it_stopped(app):
    call(app, "POST", "/jobs", {"id": "a", "spec": job()})
    rows = "pool/jobs/a/ckpt/partial/out/part-0.jsonl"
    s3 = FolderS3(app.c.p.p.home.parent / "s3")
    until(app, lambda: (s3.root / rows).exists() and len((s3.root / rows).read_text().splitlines()) >= 5)
    os.kill(int((app.c.p.p.home / "a-1" / "pid").read_text()), signal.SIGKILL)
    r = until(app, lambda: ended(app, "a"))
    assert r["state"] == "succeeded" and r["attempt"] == 2 and r["usd"] < 0.01
    got = [json.loads(x)["id"] for x in (s3.root / "pool/jobs/a/out/out/part-0.jsonl").read_text().splitlines()]
    assert got == list(range(60))
    assert "starts at item 0" not in app.c.f.log_tail("a-2")


def test_a_failing_job_says_so_and_stop_ends_the_command(app):
    call(app, "POST", "/jobs", {"id": "bad", "spec": job(command="echo no; exit 3")})
    assert until(app, lambda: ended(app, "bad"))["state"] == "failed"
    call(app, "POST", "/jobs", {"id": "long", "spec": job(command="sleep 321")})
    until(app, lambda: (app.c.p.p.home / "long-1" / "command.json").exists())
    pid = json.loads((app.c.p.p.home / "long-1" / "command.json").read_text())["pid"]
    call(app, "POST", "/jobs/long/stop")
    until(app, lambda: ended(app, "long"))
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_flows_run_to_the_end_and_wait_for_a_person(app):
    _, ev, sub = demo.send(app)
    assert until(app, lambda: (f := call(app, "GET", f"/flows/{ev}"))["state"] != "running" and f)["state"] == "succeeded"
    until(app, lambda: any(s["name"] == "review" and s["state"] in ("waiting", "running") for s in call(app, "GET", f"/flows/{sub}")["steps"]))
    call(app, "POST", f"/flows/{sub}/approve", {"yes": True})
    assert until(app, lambda: (f := call(app, "GET", f"/flows/{sub}"))["state"] not in ("running", "waiting") and f)["state"] == "succeeded"


def test_page_only_for_this_machine(app):
    web = app.server(0)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{web.server_port}"

    def get(path, **h):
        try:
            with urllib.request.urlopen(urllib.request.Request(url + path, headers=h)) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()
    assert app.key in get("/")[1]
    assert get("/", Host="evil.example") == (403, '{"error": "only http://127.0.0.1 or http://localhost"}')
    assert get("/jobs")[0] == 401 and get("/jobs", Authorization=f"Bearer {app.key}")[0] == 200
    web.shutdown()


def test_state_survives_and_never_overwrites(tmp_path):
    a = SqliteStateStore(tmp_path / "s.db")
    v = a.put("jobs/x", {"n": 1}, None)
    with pytest.raises(Conflict):
        a.put("jobs/x", {"n": 2}, None)
    b = SqliteStateStore(tmp_path / "s.db")
    w = b.put("jobs/x", {"n": 2}, v)
    with pytest.raises(Conflict):
        a.put("jobs/x", {"n": 3}, v)
    assert a.get("jobs/x") == ({"n": 2}, w) and a.scan("jobs/") == {"jobs/x": {"n": 2}} and a.scan("job_") == {}
    a.delete("jobs/x", w)
    assert b.get("jobs/x") == (None, None) and a.put("jobs/x", {}, None) > w


def test_folder_keeps_to_itself(tmp_path):
    s = FolderS3(tmp_path / "s")
    with pytest.raises(ValueError):
        s.put_object("b", "../out", b"x")
    s.put_object("b", "a/one", b"12345")
    assert s.get_object("b", "a/one", Range="bytes=-2")["Body"].read() == b"45"
    with pytest.raises(s.exceptions.NoSuchKey):
        s.get_object("b", "a/none")
    assert [o["Key"] for o in s.list_objects_v2("b", "a/o")["Contents"]] == ["a/one"]


def test_the_command_line_finds_it():
    out = subprocess.run([sys.executable, "-m", "rk.cli", "local", "--help"], capture_output=True, text=True)
    assert "--demo" in out.stdout
