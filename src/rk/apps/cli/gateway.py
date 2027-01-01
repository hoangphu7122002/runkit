"""The CLI's way to the gateway: over HTTP when RK_API is set (the Lambda), else in this process."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid


class ApiError(Exception):
    pass


class Gateway:
    def __init__(self, controller=None):
        self.url, self.key, self.c = os.environ.get("RK_API", "").rstrip("/"), os.environ.get("RK_KEY", ""), controller
        if not self.url and not controller:
            from ..wiring.build import from_env
            self.c = from_env()

    @property
    def remote(self) -> bool:
        return self.c is None

    @staticmethod
    def _id(path: str, body: dict) -> str:
        name = path.split("/")[2] if path.endswith("/rerun") else str((body.get("spec") or {}).get("name", ""))
        if path.endswith("/rerun"):
            name = re.sub(r"-[0-9a-f]{6,10}$", "", name)
        return (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32].strip("-") or "job") + "-" + uuid.uuid4().hex[:6]

    def call(self, method: str, path: str, body: dict | None = None, **query):
        if method == "POST" and path == "/flows" and not (body or {}).get("id"):
            body = {**(body or {}), "id": f"{str((body or {}).get('flow', 'flow'))[:16].strip('-')}-{uuid.uuid4().hex[:6]}"}
        if method == "POST" and (path == "/jobs" or path.endswith("/rerun")) and not (body or {}).get("id"):
            body = {**(body or {}), "id": self._id(path, body or {})}     # so that asking again after a lost answer is safe
        query = {k: str(v) for k, v in query.items() if v not in (None, "")}
        if self.c:
            status, out = self.c.handle(method, path, query, body)
        else:
            req = urllib.request.Request(self.url + path + ("?" + urllib.parse.urlencode(query) if query else ""), method=method,
                                         data=json.dumps(body or {}).encode() if method == "POST" else None,
                                         headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    status, out = r.status, json.load(r)
            except urllib.error.HTTPError as e:
                status, out = e.code, json.loads(e.read() or b"{}")
        if status != 200:
            raise ApiError(out.get("error") or f"HTTP {status}")
        return out
