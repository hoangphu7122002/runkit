import importlib.util
import io
import json
import stat
import zipfile
from pathlib import Path

import pytest

from rk.adapters.memory.memory_state_store import MemoryStateStore
from rk.apps.api import lambda_handler as api
from rk.apps.tick import lambda_handler as tick
from rk.apps.tick import settings

ROOT = Path(__file__).parents[1]


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Jobs:
    def __init__(self): self.store, self.open, self.scans = MemoryStateStore(), [], 0
    def jobs(self, project="", open_only=False): self.scans += 1; return self.open


class Ctl:
    def __init__(self, answer=(200, {})): self.j, self.fl, self.answer, self.calls, self.during = Jobs(), None, answer, [], None

    def busy(self): return bool(self.j.jobs(open_only=True))

    def handle(self, *a):
        self.calls.append(a)
        if self.during:
            self.during()
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Ssm:
    class exceptions:
        class ParameterNotFound(Exception): pass

    def __init__(self, value=None): self.value, self.puts, self.gets = value, [], 0

    def get_parameter(self, Name, WithDecryption):
        self.gets += 1
        if self.value is None:
            raise self.exceptions.ParameterNotFound
        return {"Parameter": {"Value": self.value}}

    def put_parameter(self, **kw): self.puts.append(kw)


class Lam:
    class exceptions:
        class ResourceNotFoundException(Exception): pass

    def __init__(self, url=""): self.url = url

    def get_function_url_config(self, FunctionName):
        if not self.url:
            raise self.exceptions.ResourceNotFoundException
        return {"FunctionUrl": self.url}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(settings, "_done", True)
    monkeypatch.setenv("RK_API_KEY", "k1")
    monkeypatch.delenv("HC_TICK_URL", raising=False)


def req(method, path, body=None, key="k1", **kw):
    return {"requestContext": {"http": {"method": method}}, "rawPath": path, "body": body,
            "headers": {"authorization": f"Bearer {key}"} if key is not None else {}, **kw}


# ---- API -------------------------------------------------------------------------------------------------

def test_health_and_page_are_open(monkeypatch, tmp_path):
    monkeypatch.setattr(api.settings, "load", lambda: pytest.fail("no settings needed"))
    assert api.handler(req("GET", "/health", key=None))["statusCode"] == 200
    monkeypatch.setattr(api, "PAGE", tmp_path / "index.html")
    assert api.handler(req("GET", "/", key=None))["statusCode"] == 404
    api.PAGE.write_text("<p>é")
    r = api.handler(req("GET", "/", key=None))
    assert r["body"] == "<p>é" and r["headers"]["content-type"].startswith("text/html")


@pytest.mark.parametrize("key", [None, "", "k2", "k1x", "é"])
def test_wrong_key_never_reaches_the_controller(key):
    c = Ctl()
    assert api.handler(req("GET", "/jobs", key=key), ctl=c)["statusCode"] == 401 and not c.calls


def test_no_key_configured_locks_everybody_out(monkeypatch):
    monkeypatch.delenv("RK_API_KEY")
    assert api.handler(req("GET", "/jobs", key=""), ctl=Ctl())["statusCode"] == 401


def test_call_is_passed_on():
    c = Ctl((200, {"id": "a"}))
    r = api.handler(req("POST", "/jobs/", "eyJzcGVjIjoxfQ==", isBase64Encoded=True, queryStringParameters={"a": "b"}), ctl=c)
    assert (r["statusCode"], json.loads(r["body"])) == (200, {"id": "a"})
    assert c.calls == [("POST", "/jobs", {"a": "b"}, {"spec": 1})]


@pytest.mark.parametrize("body", ["{", "[1]"])
def test_bad_body(body):
    assert api.handler(req("POST", "/jobs", body), ctl=Ctl())["statusCode"] == 400


def test_a_crash_does_not_leak_details(capsys):
    r = api.handler(req("GET", "/capacity"), ctl=Ctl(RuntimeError("account bob")))
    assert r["statusCode"] == 500 and "bob" not in r["body"] and "bob" in capsys.readouterr().err


def test_tick_over_http_uses_the_lock():
    c = Ctl((200, {"a": "running"}))
    assert json.loads(api.handler(req("POST", "/tick"), ctl=c)["body"]) == {"a": "running"}
    c.j.store.put(tick.KEY, {"until": 9e12}, c.j.store.get(tick.KEY)[1])
    assert json.loads(api.handler(req("POST", "/tick"), ctl=c)["body"]) == {} and len(c.calls) == 1


# ---- tick ------------------------------------------------------------------------------------------------

def test_idle_is_cheap_but_the_sweep_still_runs():
    c, t = Ctl(), [1000.0]
    go = lambda: tick.locked_tick(c, lambda: t[0])[0]  # noqa: E731
    assert go() == "done"
    n = c.j.store.n
    t[0] += 599
    assert go() == "idle" and c.j.store.n == n and len(c.calls) == 1
    t[0] += 1
    assert go() == "done" and len(c.calls) == 2


def test_a_new_job_wakes_it_and_a_known_one_needs_no_scan():
    c, t = Ctl(), [1000.0]
    tick.locked_tick(c, lambda: t[0])
    c.j.open, c.answer = [{"id": "a"}], (200, {"a": "running"})
    assert tick.locked_tick(c, lambda: t[0] + 60)[0] == "done"
    scans = c.j.scans
    assert tick.locked_tick(c, lambda: t[0] + 120)[0] == "done" and c.j.scans == scans


def test_two_never_overlap():
    c, seen = Ctl(), []
    c.during = lambda: seen.append(tick.locked_tick(c, lambda: 1119.0, force=True)[0])
    assert tick.locked_tick(c, lambda: 1000.0)[0] == "done" and seen == ["busy"] and len(c.calls) == 1


def test_a_dead_owner_is_replaced_and_cannot_free_the_new_lock():
    c = Ctl()

    def takeover():
        c.during = None
        s = c.j.store
        s.put(tick.KEY, {"until": 5000, "owner": "new"}, s.get(tick.KEY)[1])
    c.during = takeover
    tick.locked_tick(c, lambda: 1000.0)
    assert c.j.store.get(tick.KEY)[0]["owner"] == "new"
    assert tick.locked_tick(c, lambda: 5001.0)[0] == "done"


@pytest.mark.parametrize("answer", [(400, {"error": "x"}), OSError("net")])
def test_a_failed_tick_raises_frees_the_lock_and_is_not_counted(answer, monkeypatch):
    pings = []
    monkeypatch.setenv("HC_TICK_URL", "u")
    monkeypatch.setattr(tick, "ping_healthcheck", lambda u, s: pings.append((u, s)))
    c = Ctl(answer)
    with pytest.raises(Exception):
        tick.handler({}, ctl=c)
    m = c.j.store.get(tick.KEY)[0]
    assert m["until"] == 0 and "full_at" not in m and pings == [("u", "fail")]
    c.answer = (200, {})
    assert tick.handler({}, ctl=c)["tick"] == "done" and pings[-1] == ("u", 0)


def test_s3_events():
    ev = lambda k: {"Records": [{"s3": {"object": {"key": k}}}]}  # noqa: E731
    c, slept = Ctl(), []
    assert tick.handler(ev("pool/jobs/a/out/result.json"), ctl=c, sleep=slept.append)["tick"] == "ignored" and not slept
    assert tick.handler(ev("pool/jobs/a-1/attempt-2/result.json"), ctl=c, sleep=slept.append)["tick"] == "done" and slept == [5]


# ---- settings and scripts --------------------------------------------------------------------------------

def test_settings_are_read_once(monkeypatch):
    monkeypatch.setattr(settings, "_done", False)
    for n in ("RK_MODAL_ACCOUNTS", *settings.ENV.values()):
        monkeypatch.setenv(n, "old")
    ssm = Ssm(json.dumps({"modal_accounts": {"a": ["i", "s"]}, "api_key": "new", "telegram_chat_id": 7}))
    settings.load(ssm)
    settings.load(ssm)
    import os
    assert ssm.gets == 1 and json.loads(os.environ["RK_MODAL_ACCOUNTS"]) == {"a": ["i", "s"]}
    assert (os.environ["RK_API_KEY"], os.environ["TELEGRAM_CHAT_ID"], os.environ["HF_TOKEN"]) == ("new", "7", "old")


def test_put_config(tmp_path, capsys):
    p = script("put_config")
    toml, env_file = tmp_path / "m.toml", tmp_path / "c" / "gateway.env"
    toml.write_text('[a]\ntoken_id="ID1"\ntoken_secret="SEC1"\nactive=true\n[empty]\n')
    c = p.collect({"HF_TOKEN": "HF1"}, toml, tmp_path / "no", {}, {})
    assert c["modal_accounts"] == {"a": ["ID1", "SEC1"]} and c["hf_token"] == "HF1" and len(c["api_key"]) >= 40
    ssm = Ssm()
    p.save(ssm, Lam(), c, env_file, True)
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600 and p.read_env(env_file) == {"RK_API": "", "RK_KEY": c["api_key"]}
    assert ssm.puts[0]["Type"] == "SecureString" and "Overwrite" not in ssm.puts[0]
    # again after the deploy: the same key, the URL is known, a value missing here is kept
    env_file.chmod(0o644)
    c2 = p.collect({}, toml, tmp_path / "no", p.read_env(env_file), c)
    p.save(ssm, Lam("https://x/"), c2, env_file, False)
    assert c2 == c and p.read_env(env_file)["RK_API"] == "https://x" and stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert p.collect({}, toml, tmp_path / "no", {}, {"api_key": "K"})["api_key"] == "K"
    with pytest.raises(SystemExit):
        p.save(ssm, Lam(), {**c, "hf_token": "x" * 5000}, env_file, False)
    assert capsys.readouterr().out == ""


def test_zip_content(tmp_path):
    b = script("build_lambda")
    for f in ("bin/modal", "modal/__init__.py", "modal/__pycache__/x.pyc"):
        (tmp_path / "deps" / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "deps" / f).write_text("x")
    b.write_zip(tmp_path / "1.zip", b.files(tmp_path / "deps", ROOT / "src"))
    b.write_zip(tmp_path / "2.zip", b.files(tmp_path / "deps", ROOT / "src"))
    data = (tmp_path / "1.zip").read_bytes()
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert data == (tmp_path / "2.zip").read_bytes()
    assert {"modal/__init__.py", "rk/apps/worker/main.py", "rk/apps/tick/lambda_handler.py"} <= set(names)
    assert not [n for n in names if n.startswith(("bin/", "rk/apps/cli")) or "__pycache__" in n or "test" in n.split("/")[0]]
