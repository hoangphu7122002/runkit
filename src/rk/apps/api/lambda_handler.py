"""Lambda Function URL (payload v2) -> GatewayController. Contract: docs/reference/api.md."""
from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import os
import traceback
from pathlib import Path

from ..tick import settings
from ..tick.lambda_handler import controller, locked_tick
from . import google_sign_in

PAGE = Path(__file__).parent / "web" / "index.html"
SAFE = {"x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
        "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; font-src data:; img-src data:; "
                                   "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"}
_zipped = None


def _answer(status: int, body, kind: str = "application/json") -> dict:
    return {"statusCode": status, "body": body if isinstance(body, str) else json.dumps(body, ensure_ascii=False),
            "headers": {"content-type": f"{kind}; charset=utf-8", "cache-control": "no-store", **SAFE}}


def _page(headers: dict) -> dict:
    """Compressed, and only once per browser: the page is public, so its traffic is the only cost a stranger can cause."""
    global _zipped
    if not PAGE.is_file():
        return _answer(404, {"error": "no page here yet"})
    if _zipped is None:
        raw = PAGE.read_bytes()
        _zipped = '"' + hashlib.sha256(raw).hexdigest()[:20] + '"', base64.b64encode(gzip.compress(raw, 9, mtime=0)).decode()
    tag, body = _zipped
    head = {"content-type": "text/html; charset=utf-8", "cache-control": "no-cache", "etag": tag, "vary": "accept-encoding", **SAFE}
    if tag in headers.get("if-none-match", ""):
        return {"statusCode": 304, "headers": head, "body": ""}
    if "gzip" not in headers.get("accept-encoding", ""):
        return {"statusCode": 200, "headers": head, "body": PAGE.read_text()}
    return {"statusCode": 200, "headers": {**head, "content-encoding": "gzip"}, "body": body, "isBase64Encoded": True}


def _allowed(headers: dict) -> bool:
    key = os.environ.get("RK_API_KEY", "")
    kind, _, given = headers.get("authorization", "").partition(" ")
    return bool(key) and kind.lower() == "bearer" and hmac.compare_digest(given.strip().encode(), key.encode())


def _body(event) -> dict:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw)
    body = json.loads(raw) if raw else {}
    if not isinstance(body, dict):
        raise ValueError("not an object")
    return body


def handler(event, context=None, ctl=None):
    method = event["requestContext"]["http"]["method"]
    path = "/" + event.get("rawPath", "/").strip("/")
    if (method, path) == ("GET", "/health"):
        return _answer(200, {"ok": True})
    if (method, path) == ("GET", "/"):
        return _page({k.lower(): v for k, v in (event.get("headers") or {}).items()})
    try:
        settings.load()
        headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        out = google_sign_in.handle(method, path, event)
        if out:
            return out if "statusCode" in out else {**_answer(200, out["json"]), "cookies": out.get("cookies", [])}
        # a cookie travels by itself, so a page of somebody else could use it: ours adds a header that no other site may add
        if not _allowed(headers) and not (headers.get("x-rk") == "1" and google_sign_in.who(event)):
            return _answer(401, {"error": "missing or wrong key"})
        try:
            body = _body(event)
        except (ValueError, RecursionError):
            return _answer(400, {"error": "the body must be a JSON object"})
        ctl = ctl or controller()
        if (method, path) == ("POST", "/tick"):     # the same lock as the schedule; {} = one is running right now
            return _answer(200, locked_tick(ctl, force=True)[1])
        return _answer(*ctl.handle(method, path, event.get("queryStringParameters") or {}, body))
    except Exception as e:      # details only in the log: they may name an account
        traceback.print_exc()
        return _answer(500, {"error": f"internal error ({type(e).__name__})"})
