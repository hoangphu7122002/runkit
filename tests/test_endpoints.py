"""Endpoints: the manager over fakes, and the front as a real web server with a fake model behind it."""
import http.client
import json
import queue
import threading
import time
from http.server import ThreadingHTTPServer

import pytest
from test_jobs import Clock

from rk.adapters.memory.fake_sandbox_provider import FakeSandboxProvider, ListNotifier
from rk.adapters.memory.memory_state_store import MemoryStateStore
from rk.apps.front import server as F
from rk.core.endpoint.model.endpoint_spec import EndpointSpec
from rk.core.endpoint.rules.awake import begin, finish, percentile
from rk.core.pool.model.sandbox import AccountDown
from rk.services.endpoint.impl.default_endpoint_manager import DefaultEndpointManager

M = "Qwen/Qwen3-4B"


class Host:
    def __init__(self): self.up, self.down = {}, set()
    def deploy(self, a, i, spec):
        if a in self.down: raise AccountDown("x")
        self.up[(a, i)] = spec; return f"https://{a}.test"
    def remove(self, a, i): self.up.pop((a, i), None)


class World:
    def __init__(self, **credit):
        self.p, self.store, self.clock, self.notes, self.h = FakeSandboxProvider(credit or {"a": 5, "b": 20}), MemoryStateStore(), Clock(), ListNotifier(), Host()
        self.m = DefaultEndpointManager(self.h, self.p, self.store, self.clock, self.notes)


# --- manager ---
def test_goes_to_the_fullest_account_and_never_names_it():
    w = World(); v = w.m.serve(EndpointSpec(M)); assert list(w.h.up) == [("b", "qwen-qwen3-4b")] and v["state"] == "on" and v["usd_per_hour"] == 1.06
    assert "b.test" not in json.dumps(w.m.listing()) and "account" not in json.dumps(w.m.listing())
    w.m.serve(EndpointSpec(M, gpu="L40S")); assert list(w.h.up.values())[0].gpu == "L40S" and len(w.h.up) == 1
    w.m.stop("qwen-qwen3-4b"); assert w.h.up == {} and w.m.listing() == []
    with pytest.raises(KeyError): w.m.stop("qwen-qwen3-4b")

def test_moves_before_the_credit_ends_and_returns_with_new_credit():
    w = World(); w.m.serve(EndpointSpec(M)); assert w.m.guard() == []
    w.p.credit["b"] = .9; assert w.m.guard() == ["qwen-qwen3-4b"] and list(w.h.up) == [("a", "qwen-qwen3-4b")]
    w.p.credit["a"] = .5; w.m.guard(); assert w.h.up == {} and w.m.listing()[0]["state"] == "waiting" and w.m.guard() == [] and len(w.notes.sent) == 2
    w.p.credit["a"] = 30; w.m.guard(); assert w.m.listing()[0]["state"] == "on"

def test_a_silent_account_is_left_alone_and_a_refusing_one_skipped():
    w = World(); w.m.serve(EndpointSpec(M)); w.p.down = {"b"}; assert w.m.guard() == [] and list(w.h.up) == [("b", "qwen-qwen3-4b")]
    x = World(); x.h.down = {"b"}; x.m.serve(EndpointSpec(M)); assert list(x.h.up) == [("a", "qwen-qwen3-4b")]

@pytest.mark.parametrize("bad", [{"model": "x"}, {"kind": "z"}, {"gpu": "KAGGLE-T4"}, {"idle_minutes": 0}, {"max_usd_day": 99}, {"args": ["--api-key=x"]}, {"args": "--x"}, {"zz": 1}])
def test_spec_refuses(bad):
    with pytest.raises(ValueError): EndpointSpec.from_dict({"model": M, **bad})

def test_awake_time_overlaps_are_counted_once():
    u = finish(begin({}, 0, 300), 10, 300, True, 5, 7); assert (u["awake_s"], u["wakes"], u["tokens_out"]) == (370, 1, 7)
    u = begin(u, 100, 300); assert u["awake_s"] == 460 and u["wakes"] == 1
    assert begin(u, 5000, 300)["wakes"] == 2 and begin(u, 5000, 300)["awake_s"] == 820


def test_a_model_that_does_not_exist_leaves_nothing_behind():
    class Cache:
        def ensure(self, a, m, r): return "model x: not found"
        def have(self, a, m): return 0
    w = World(); w.m.cache = Cache()
    with pytest.raises(ValueError, match="not found"): w.m.serve(EndpointSpec(M))
    assert w.h.up == {} and w.m.listing() == []


# --- front ---
class Up:
    """A model server that follows a script of (delay, item)."""
    script, seen = [], []
    def __init__(self, url, path, body, headers):
        self.q = queue.Queue(); Up.seen.append((url, path, json.loads(body), headers))
        threading.Thread(target=self._play, args=(list(Up.script),), daemon=True).start()
    def _play(self, items):
        for d, i in items: time.sleep(d); self.q.put(i)


@pytest.fixture
def web(monkeypatch):
    for k, v in {"COMMIT_S": .15, "BEAT_S": .1, "HOLD_S": .3}.items(): monkeypatch.setattr(F, k, v)
    w = World(); w.m.serve(EndpointSpec(M)); w.m.serve(EndpointSpec("BAAI/bge-m3", kind="embed")); w.key = w.m.new_key("chatbot", 5)["key"]
    Up.seen, Up.script = [], [(0, ("head", 200, "application/json")), (0, ("data", b'{"usage":{"prompt_tokens":3,"completion_tokens": 4}}')), (0, ("end", ""))]
    s = ThreadingHTTPServer(("127.0.0.1", 0), F.handler_for(F.Front(w.store, {"b": ["id", "sec"]}, w.clock, Up))); threading.Thread(target=s.serve_forever, daemon=True).start()
    def call(path="/v1/chat/completions", key=None, method="POST", **body):
        c = http.client.HTTPConnection("127.0.0.1", s.server_port, timeout=5)
        c.request(method, path, json.dumps(body) if method == "POST" else None, {"Authorization": "Bearer " + (w.key if key is None else key)}); r = c.getresponse()
        return r.status, r.read().decode(), r
    w.call = call; yield w; s.shutdown()


def test_a_plain_answer_is_passed_on_and_counted(web):
    s, b, _ = web.call(model=M, messages=[]); assert s == 200 and "usage" in b
    url, path, body, h = Up.seen[0]; assert (url, path, h["Authorization"]) == ("https://b.test", "/v1/chat/completions", "Bearer id.sec") and web.key not in json.dumps(h)
    time.sleep(.05); t = web.m.listing(); q = next(x for x in t if x["model"] == M); assert q["today"]["tokens_out"] == 4 and q["today"]["requests"] == 1 and q["awake"]
    assert web.m.keys()[0]["requests_today"] == 1 and web.key not in json.dumps(web.m.keys())

def test_who_may_call(web):
    for k in ("", "rks-no", "sk-x"): assert web.call(key=k, model=M)[0] == 401
    assert json.loads(web.call("/v1/models", method="GET")[1])["data"][0]["object"] == "model" and web.call("/v1/models", key="x", method="GET")[0] == 401 and Up.seen == []
    web.m.drop_key(web.m.keys()[0]["id"]); web.clock.t += 20; assert web.call(model=M)[0] == 401

def test_refusals_cost_nothing(web):
    for want, code, kw in ((404, "model_not_found", {"model": "a/b"}), (400, "bad_request", {"model": "x"}), (400, "bad_request", {}), (400, "wrong_endpoint", {"model": "BAAI/bge-m3"})):
        s, b, _ = web.call(**kw); assert s == want and json.loads(b)["error"]["code"] == code
    assert web.call("/v1/nope", model=M)[0] == 404 and Up.seen == []

def test_embeddings_have_their_own_path(web):
    assert web.call("/v1/embeddings", model="BAAI/bge-m3", input=["x"])[0] == 200 and Up.seen[0][1] == "/v1/embeddings"

def test_a_sleeping_model_without_stream_says_come_back(web):
    Up.script = [(1, ("head", 200, "x"))]; s, b, r = web.call(model=M); assert s == 503 and r.getheader("retry-after") == "60" and "waking" in b

def test_a_sleeping_model_with_stream_keeps_the_line_open(web):
    Up.script = [(.45, ("head", 200, "text/event-stream")), (.25, ("data", b"data: {\"a\":1}\n\n")), (0, ("data", b"data: [DONE]\n\n")), (0, ("end", ""))]
    s, b, r = web.call(model=M, stream=True); assert s == 200 and b.startswith(": waking") and b.count("still waking") >= 2 and b.endswith("data: [DONE]\n\n")
    assert Up.seen[0][2]["stream_options"] == {"include_usage": True}

def test_an_error_after_the_line_is_open_is_an_event(web):
    Up.script = [(.3, ("head", 400, "application/json")), (0, ("data", b'{"error":"too long"}')), (0, ("end", ""))]
    b = web.call(model=M, stream=True)[1]; assert '"error": {' in b and "too long" in b
    Up.script = [(0, ("head", 400, "application/json")), (0, ("data", b'{"e":1}')), (0, ("end", ""))]; assert web.call(model=M, stream=True)[:2] == (400, '{"e":1}')

def test_a_broken_answer_is_never_silent(web):
    Up.script = [(0, ("end", "TimeoutError"))]; assert web.call(model=M)[0] == 502 and web.call(model=M, stream=True)[0] == 502
    Up.script = [(0, ("head", 200, "text/event-stream")), (0, ("data", b"data: 1\n\n")), (0, ("end", "X"))]; assert "broke off" in web.call(model=M, stream=True)[1]

def test_daily_limits(web):
    for _ in range(5): assert web.call(model=M)[0] == 200
    s, b, r = web.call(model=M); assert s == 429 and r.getheader("x-should-retry") == "false" and "chatbot" in b
    w2 = web.m.new_key("other", 99)["key"]; d = F.day(web.clock()); r, v = web.store.get(f"usage/{d}/qwen-qwen3-4b"); web.store.put(f"usage/{d}/qwen-qwen3-4b", {**r, "awake_s": 4 * 3600, "until": web.clock() + 200}, v)     # still awake
    assert web.call(key=w2, model=M)[0] == 429 and "$3.00" in web.call(key=w2, model=M)[1]

def test_upstream_follows_modal_to_the_second_address_only_on_the_same_host():
    calls = []
    class Conn:
        plan = []
        def __init__(self, host, timeout): self.host = host
        def request(self, m, p, b, h): calls.append((self.host, m, p, b))
        def getresponse(self):
            st, loc = Conn.plan.pop(0); body = [b"hi", b""]
            return type("R", (), {"status": st, "getheader": lambda s, k, d=None: loc if k == "location" else "t", "read1": lambda s, n: body.pop(0)})()
        def close(self): pass
    Conn.plan = [(303, "https://h.test/r?id=1"), (303, "/r?id=1"), (200, None)]; u = F.Upstream("https://h.test/", "/v1/x", b"B", {}, Conn)
    assert [u.q.get(timeout=1) for _ in range(3)] == [("head", 200, "t"), ("data", b"hi"), ("end", "")] and calls == [("h.test", "POST", "/v1/x", b"B"), *[("h.test", "GET", "/r?id=1", None)] * 2]
    Conn.plan = [(303, "https://evil.test/r")]; assert F.Upstream("https://h.test", "/v1/x", b"B", {}, Conn).q.get(timeout=1) == ("end", "ValueError")


def test_speed_is_measured_awake_and_a_start_apart(web):
    Up.script = [(.2, ("head", 200, "text/event-stream")), (.05, ("data", b"data: 1\n\n")), (.1, ("data", b'{"usage":{"completion_tokens": 21}}')), (0, ("end", ""))]
    speed = lambda: next(e for e in web.m.listing() if e["model"] == M)["speed"]  # noqa: E731
    web.call(model=M, stream=True); time.sleep(.05); s = speed(); assert s["start_s"] >= .2 and s["first_s"]["n"] == 0
    web.clock.t += 1; web.call(model=M, stream=True); time.sleep(.05); s = speed()
    assert s["first_s"]["n"] == 1 and .2 <= s["first_s"]["p50"] < .5 and 100 < s["tokens_s"]["p50"] < 260
    Up.script = [(0, ("head", 500, "x")), (0, ("end", ""))]; web.call(model=M, stream=True); time.sleep(.05); assert speed()["first_s"]["n"] == 1      # a failure is not a speed
    Up.script = [(.05, ("head", 200, "x")), (0, ("end", ""))]; web.call(model=M); time.sleep(.05); assert speed()["whole_s"]["n"] == 1
    assert percentile([1, 2, 3, 4], .5) == 3 and percentile([], .5) is None
