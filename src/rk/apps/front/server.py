"""The address that apps call: OpenAI-compatible, for models that may be asleep. Runs as a plain web server; on AWS the
Lambda Web Adapter puts it behind a function URL with streaming.

    app --key--> here --Modal proxy token--> vLLM

A sleeping model needs minutes. Modal holds the request and after 150 s answers 303 with a second address where the
same answer will appear; we follow it. Meanwhile the app hears from us:
    stream: true    200 at once and a comment line every 10 s, which every client skips; then the answer
    otherwise       503 with Retry-After after 50 s. The OpenAI clients try again by themselves; the model keeps starting
"""
from __future__ import annotations

import hashlib
import http.client
import json
import queue
import re
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

from ...core.endpoint.model.endpoint_spec import EndpointSpec
from ...core.endpoint.rules.awake import begin, cold, day, finish
from ...core.kernel.ports.state_store import Conflict, update

PATHS = {"/v1/chat/completions": "chat", "/v1/completions": "chat", "/v1/responses": "chat", "/v1/embeddings": "embed"}
COMMIT_S, BEAT_S, HOLD_S, RETRY_S = 8, 10, 50, 60       # HOLD_S: CloudFront gives up after 60 s of silence
LONGEST_S, MAX_BODY, FRESH_S = 840, 5_500_000, 15
USAGE = re.compile(rb'"(prompt_tokens|completion_tokens)"\s*:\s*(\d+)')


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str, **headers):
        self.status, self.headers = status, headers
        self.body = {"error": {"message": message, "type": "invalid_request_error" if status < 500 else "server_error", "code": code, "param": None}}


class Upstream(threading.Thread):
    """One request to Modal. Its answer comes as a queue: ("head", status, type), ("data", bytes)..., ("end", error or "")."""
    def __init__(self, url: str, path: str, body: bytes, headers: dict, connect=http.client.HTTPSConnection):
        super().__init__(daemon=True)
        self.url, self.path, self.body, self.headers, self.connect = urlsplit(url), path, body, headers, connect
        self.q: queue.Queue = queue.Queue(maxsize=256)
        self.start()

    def run(self):
        try:
            method, host, path, body = "POST", self.url.netloc, self.url.path.rstrip("/") + self.path, self.body
            for _ in range(8):                      # 8 x 150 s: more than the longest start
                k = self.connect(host, timeout=LONGEST_S)
                k.request(method, path, body, self.headers)
                r = k.getresponse()
                if r.status != 303:
                    break
                to = urlsplit(r.getheader("location", ""))
                if to.netloc and to.netloc != host:
                    raise ValueError("redirect to another host")        # the proxy token goes nowhere else
                k.close()
                method, path, body = "GET", to.path + ("?" + to.query if to.query else ""), None
            self.q.put(("head", r.status, r.getheader("content-type") or "application/json"))
            while chunk := r.read1(65536):
                self.q.put(("data", chunk))
            self.q.put(("end", ""))
        except Exception as e:                      # whatever it is, the client must get an end
            self.q.put(("end", type(e).__name__))


class Front:
    def __init__(self, store, proxy: dict[str, list[str]], clock=time.time, upstream=Upstream):
        self.store, self.proxy, self.clock, self.upstream = store, proxy, clock, upstream
        self._seen: dict[str, tuple[float, dict | None]] = {}

    def _get(self, key: str) -> dict | None:
        """At most FRESH_S old: a stopped endpoint or a dropped key is refused within seconds."""
        hit = self._seen.get(key)
        if not hit or self.clock() - hit[0] > FRESH_S:
            hit = self._seen[key] = self.clock(), self.store.get(key)[0]
            if len(self._seen) > 500:
                self._seen.pop(next(iter(self._seen)))
        return hit[1]

    def who(self, headers) -> dict:
        kind, _, key = (headers.get("authorization") or "").partition(" ")
        rec = self._get("keys/" + hashlib.sha256(key.strip().encode()).hexdigest()) if kind.lower() == "bearer" and key.startswith("rks-") else None
        if not rec:
            raise Refused(401, "invalid_api_key", "Missing or wrong API key. Make one with: rk key new APP")
        return rec

    def models(self, headers) -> dict:
        """From our records: asking what exists wakes nothing."""
        self.who(headers)
        return {"object": "list", "data": [{"id": r["spec"]["model"], "object": "model", "created": int(r["created"]), "owned_by": "rk", "kind": r["spec"]["kind"]}
                                           for r in self.store.scan("endpoints/").values() if r["state"] == "on"]}

    def open(self, path: str, headers, raw: bytes):
        """Checks everything that costs nothing, counts the call, then starts the upstream request."""
        app = self.who(headers)
        try:
            body = json.loads(raw)
            model = body["model"]
            spec = EndpointSpec(model=model)
        except (ValueError, KeyError, TypeError):
            raise Refused(400, "bad_request", "The body must be JSON with a `model` like Qwen/Qwen3-4B") from None
        r = self._get(f"endpoints/{spec.id}")
        if not r or r["spec"]["model"] != model:
            raise Refused(404, "model_not_found", f"{model} is not served here. GET /v1/models lists what is")
        if r["state"] != "on" or r["account"] not in self.proxy:
            raise Refused(503, "no_credit", f"{model} is switched off: no GPU credit is left. It returns with new credit")
        spec = EndpointSpec(**r["spec"])
        if PATHS[path] != spec.kind:
            raise Refused(400, "wrong_endpoint", f"{model} is a model for {'/v1/embeddings' if spec.kind == 'embed' else '/v1/chat/completions'}")
        now = self.clock()
        today, idle = day(now), spec.idle_minutes * 60
        used = self.store.get(f"usage/{today}/{r['id']}")[0] or {}
        if used.get("awake_s", 0) / 3600 * spec.usd_per_hour() >= spec.max_usd_day:      # also while awake: steady calls would keep it awake all day
            raise Refused(429, "daily_limit", f"{model} has used its ${spec.max_usd_day:.2f} of today. It starts again at 00:00 UTC", **{"x-should-retry": "false"})
        n = update(self.store, f"calls/{today}/{app['id']}", lambda c: {"n": c.get("n", 0) + 1, "app": app["app"]})["n"]
        if n > app["requests_day"]:
            raise Refused(429, "daily_limit", f"The key of {app['app']} has used its {app['requests_day']} requests of today", **{"x-should-retry": "false"})
        u = update(self.store, f"usage/{today}/{r['id']}", lambda u: begin(u, now, idle))
        stream = body.get("stream") is True
        if stream and spec.kind == "chat" and path != "/v1/responses":      # so that the tokens can be counted
            raw = json.dumps({**body, "stream_options": {"include_usage": True, **(body.get("stream_options") or {})}}).encode()
        up = self.upstream(r["url"], path, raw, {"Authorization": "Bearer " + ".".join(self.proxy[r["account"]]), "Content-Type": "application/json"})
        return up, stream, (f"usage/{today}/{r['id']}", idle, cold(u))

    def close(self, ticket, ok: bool, tail: bytes, first: float | None, whole: float) -> None:
        """first, whole: seconds from the request to the first piece of the answer (streams only) and to its end."""
        found = {k: int(v) for k, v in USAGE.findall(tail)}
        out = found.get(b"completion_tokens", 0)
        if ticket[2]:
            took = {"start_s": whole if first is None else first}
        elif first is None:
            took = {"whole_s": whole}
        else:
            took = {"first_s": first} | ({"tokens_s": (out - 1) / (whole - first)} if out > 8 and whole > first else {})
        try:
            update(self.store, ticket[0], lambda u: finish(u, self.clock(), ticket[1], ok, found.get(b"prompt_tokens", 0), out, took))
        except Conflict:
            print("usage not written: contended")


def handler_for(front: Front):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _json(self, status: int, body: dict, **headers):
            raw = json.dumps(body).encode()
            self.send_response(status)
            for k, v in {"Content-Type": "application/json", "Content-Length": str(len(raw)), "Cache-Control": "no-store", **headers}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _chunk(self, data: bytes):
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            self.wfile.flush()

        def do_GET(self):
            path = self.path.split("?")[0]
            try:
                if path == "/health":
                    return self._json(200, {"ok": True})
                if path == "/v1/models":
                    return self._json(200, front.models(self.headers))
                raise Refused(404, "not_found", f"No {path} here")
            except Refused as e:
                self._json(e.status, e.body, **e.headers)

        def do_POST(self):
            path, self.t0, self.first = self.path.split("?")[0], time.monotonic(), None
            try:
                size = int(self.headers.get("content-length") or 0)
                if size > MAX_BODY:
                    self.close_connection = True
                    raise Refused(413, "too_large", f"At most {MAX_BODY // 1_000_000} MB per request")
                raw = self.rfile.read(size)
                if path not in PATHS:
                    raise Refused(404, "not_found", f"No {path} here")
                up, stream, ticket = front.open(path, self.headers, raw)
            except Refused as e:
                return self._json(e.status, e.body, **e.headers)
            ok, tail = False, b""
            try:
                ok, tail = self._stream(up) if stream else self._whole(up)
            except (BrokenPipeError, ConnectionResetError):
                pass                                    # the app went away
            finally:
                front.close(ticket, ok, tail, self.first, time.monotonic() - self.t0)

        def _whole(self, up) -> tuple[bool, bytes]:
            data = b""
            try:
                _, *head = up.q.get(timeout=HOLD_S)
            except queue.Empty:
                self._json(503, Refused(503, "model_starting", "The model is waking up, this takes a few minutes. Try again").body, **{"Retry-After": str(RETRY_S)})
                return False, b""
            if len(head) == 1:                          # it ended before it began
                self._json(502, Refused(502, "upstream", "The model server did not answer").body)
                return False, b""
            status, kind = head
            while (item := up.q.get())[0] == "data":
                data += item[1]
            if item[1]:
                self._json(502, Refused(502, "upstream", "The answer broke off").body)
                return False, b""
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return status < 400, data[-2000:]

        def _stream(self, up) -> tuple[bool, bytes]:
            head = None
            try:
                head = up.q.get(timeout=COMMIT_S)       # an awake model answers now, and its status can be passed on
            except queue.Empty:
                pass
            if head and head[0] == "end":
                self._json(502, Refused(502, "upstream", "The model server did not answer").body)
                return False, b""
            self.send_response(head[1] if head else 200)
            for k, v in {"Content-Type": head[2] if head else "text/event-stream", "Transfer-Encoding": "chunked", "Cache-Control": "no-store", "X-Accel-Buffering": "no"}.items():
                self.send_header(k, v)
            self.end_headers()
            status, late, tail = head[1] if head else 0, not head, b""
            if late:
                self._chunk(b": waking the model, this takes a few minutes\n\n")
            while True:
                try:
                    item = up.q.get(timeout=BEAT_S)
                except queue.Empty:
                    if status == 0:                     # only before the answer: never into the middle of an event
                        self._chunk(b": still waking\n\n")
                    continue
                if item[0] == "head":
                    status = item[1]
                    continue
                if item[0] == "end":
                    break
                self.first = self.first or time.monotonic() - self.t0
                tail = (tail + item[1])[-2000:]
                if late and status >= 400:              # 200 is out already: the error travels as an event
                    continue
                self._chunk(item[1])
            if item[1] or (late and status >= 400):
                text = "The answer broke off" if item[1] else tail.decode(errors="replace")[:500]
                self._chunk(b"data: " + json.dumps(Refused(502, "upstream", text).body).encode() + b"\n\n")
            self.wfile.write(b"0\r\n\r\n")
            return not item[1] and status < 400, tail

        def log_message(self, fmt, *args):          # method, path, status: never a body, never a header
            print(fmt % args)
    return Handler
