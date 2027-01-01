"""rk local: page, API and scheduler in one process, for this machine only."""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from ..wiring.local import build_local, home

PAGE = Path(__file__).resolve().parents[1] / "api" / "web" / "index.html"
CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; font-src data:; img-src data:; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def own_key() -> str:
    f = home() / "key"
    if not f.exists():
        home().mkdir(parents=True, exist_ok=True)
        with open(os.open(f, os.O_CREAT | os.O_WRONLY, 0o600), "w") as h:
            h.write("local-" + secrets.token_urlsafe(24))
    return f.read_text()


class Local:
    def __init__(self, at_once=2, notifier=None):
        self.c, self.runner = build_local(at_once, notifier)
        self.key, self.lock = own_key(), threading.Lock()

    def tick(self):
        with self.lock:
            self.runner.step()
            status, out = self.c.handle("POST", "/tick")
            self.runner.step()
        if status != 200:
            raise RuntimeError(out)
        return out

    def forever(self, every=2.0):
        while True:
            try:
                self.tick()
            except Exception:
                traceback.print_exc()
            time.sleep(every)

    def server(self, port=8765) -> ThreadingHTTPServer:
        app = self

        class Handler(BaseHTTPRequestHandler):
            def send(self, status, data, kind="application/json"):
                raw = data.encode() if isinstance(data, str) else json.dumps(data).encode()
                self.send_response(status)
                for k, v in (("Content-Type", f"{kind}; charset=utf-8"), ("Content-Length", str(len(raw))), ("Cache-Control", "no-store"),
                             ("Content-Security-Policy", CSP)):
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self.route("GET")

            def do_POST(self):
                self.route("POST")

            def route(self, method):
                # the page carries the key: only for a browser that really asked for this machine, not for a foreign name pointing here
                if (self.headers.get("Host") or "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
                    return self.send(403, {"error": "only http://127.0.0.1 or http://localhost"})
                url = urlsplit(self.path)
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if method == "GET" and url.path == "/":
                    page = PAGE.read_text().replace("<script>", f"<script>localStorage.setItem('rk_key','{app.key}')</script>\n<script>", 1)
                    return self.send(200, page, "text/html")
                if url.path == "/health":
                    return self.send(200, {"ok": True})
                if url.path.startswith("/auth/"):
                    return self.send(200, {"google": False, "email": None})
                if not secrets.compare_digest((self.headers.get("Authorization") or "").encode(), f"Bearer {app.key}".encode()):
                    return self.send(401, {"error": "bad or missing API key"})
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    return self.send(400, {"error": "the body is not JSON"})
                with app.lock:
                    status, data = app.c.handle(method, url.path, dict(parse_qsl(url.query, keep_blank_values=True)), body)
                self.send(status, data)

            def log_message(self, *args):
                pass
        return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(port: int, at_once: int, demo: bool) -> int:
    app = Local(at_once)
    try:
        web = app.server(port)
    except OSError:
        raise ValueError(f"port {port} is taken: try --port {port + 1}") from None
    url = f"http://127.0.0.1:{port}"
    print(f"Page:   {url}\nFiles:  {home()}\nJobs run on this machine as you, {at_once} at once. Nothing is billed: the money is a practice budget.\n\n"
          f"rk in another terminal:\n  export RK_API={url} RK_KEY=$(cat {home() / 'key'}) RK_LOCAL={home()}\n", flush=True)
    threading.Thread(target=app.forever, daemon=True).start()
    if demo:
        from .demo import send
        send(app)
    try:
        web.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped. Running jobs go on; start rk local again to follow them")
    return 0
