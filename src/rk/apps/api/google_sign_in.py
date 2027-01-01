"""Sign in with Google for the web page. Nothing is stored: the session is a signed cookie, and every request checks
again that its email is on the list. The CLI keeps the API key.

    GET  /auth/login     -> Google (state, nonce and the PKCE secret wait in a signed cookie for 10 minutes)
    GET  /auth/callback  -> code -> Google's token endpoint -> email on the list? -> session cookie -> the page
    GET  /auth/me        -> {google: is it set up, email}
    POST /auth/logout
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

AUTH, TOKEN = "https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token"
SESSION, PENDING = "__Host-rk", "__Host-rk-login"      # __Host-: https only, this host only, set by us only
SESSION_S, PENDING_S = 14 * 86400, 600


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(use: str, body: str) -> str:
    return _b64(hmac.new(os.environ["RK_SESSION_SECRET"].encode(), f"{use}.{body}".encode(), hashlib.sha256).digest())


def seal(use: str, data: dict, seconds: int, now: float) -> str:
    body = _b64(json.dumps({**data, "exp": int(now + seconds)}).encode())
    return f"{body}.{_mac(use, body)}"


def unseal(use: str, text: str, now: float) -> dict | None:
    """`use` keeps a login cookie from being taken for a session."""
    body, _, mac = text.partition(".")
    if not body or not hmac.compare_digest(mac.encode(), _mac(use, body).encode()):
        return None
    data = json.loads(_unb64(body))
    return data if data["exp"] > now else None


def _cookie(name: str, value: str, seconds: int) -> str:
    return f"{name}={value}; Path=/; Max-Age={seconds}; Secure; HttpOnly; SameSite=Lax"


def _people() -> set[str]:
    return {e.strip().lower() for e in os.environ.get("RK_GOOGLE_EMAILS", "").split(",") if e.strip()}


def ready() -> bool:
    return bool(_people()) and all(os.environ.get(k) for k in ("RK_GOOGLE_CLIENT_ID", "RK_GOOGLE_CLIENT_SECRET", "RK_SESSION_SECRET", "RK_WEB_URL"))


def cookies(event) -> dict[str, str]:
    return dict(c.strip().split("=", 1) for c in event.get("cookies") or [] if "=" in c)


def who(event, now: float | None = None) -> str | None:
    """The email of the signed-in person, if it is still on the list."""
    if not ready():
        return None
    s = unseal("session", cookies(event).get(SESSION, ""), now or time.time())
    return s["email"] if s and s.get("email") in _people() else None


def _go(url: str, *set_cookies: str) -> dict:
    return {"statusCode": 302, "headers": {"location": url, "cache-control": "no-store", "referrer-policy": "no-referrer"}, "cookies": list(set_cookies), "body": ""}


def _ask_google(form: dict) -> dict:
    with urlopen(Request(TOKEN, urlencode(form).encode(), {"content-type": "application/x-www-form-urlencoded"}), timeout=10) as r:
        return json.loads(r.read())


def login(now: float | None = None) -> dict:
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    ask = {"client_id": os.environ["RK_GOOGLE_CLIENT_ID"], "redirect_uri": os.environ["RK_WEB_URL"] + "/auth/callback", "response_type": "code", "scope": "openid email",
           "state": state, "nonce": nonce, "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256", "prompt": "select_account"}
    kept = seal("login", {"state": state, "nonce": nonce, "verifier": verifier}, PENDING_S, now or time.time())
    return _go(f"{AUTH}?{urlencode(ask)}", _cookie(PENDING, kept, PENDING_S))


def callback(event, now: float | None = None, ask=_ask_google) -> dict:
    now, q, home = now or time.time(), event.get("queryStringParameters") or {}, os.environ["RK_WEB_URL"]
    done = _cookie(PENDING, "", 0)
    kept = unseal("login", cookies(event).get(PENDING, ""), now)
    if not kept or not q.get("code") or not hmac.compare_digest(q.get("state", "").encode(), kept["state"].encode()):
        return _go(f"{home}/#signin=again", done)
    try:
        t = ask({"code": q["code"], "client_id": os.environ["RK_GOOGLE_CLIENT_ID"], "client_secret": os.environ["RK_GOOGLE_CLIENT_SECRET"],
                 "redirect_uri": home + "/auth/callback", "grant_type": "authorization_code", "code_verifier": kept["verifier"]})
        # it came straight from Google over TLS, so its signature needs no check (OpenID Connect Core 3.1.3.7, point 6)
        c = json.loads(_unb64(t["id_token"].split(".")[1]))
    except (URLError, TimeoutError, KeyError, IndexError, ValueError) as e:
        print("google sign-in failed:", type(e).__name__)
        return _go(f"{home}/#signin=again", done)
    good = c.get("aud") == os.environ["RK_GOOGLE_CLIENT_ID"] and c.get("iss") in ("https://accounts.google.com", "accounts.google.com") and \
        c.get("exp", 0) > now and c.get("nonce") == kept["nonce"] and c.get("email_verified") is True
    email = str(c.get("email", "")).lower()
    if not good or email not in _people():
        return _go(f"{home}/#signin=refused", done)
    return _go(f"{home}/#jobs", done, _cookie(SESSION, seal("session", {"email": email}, SESSION_S, now), SESSION_S))


def handle(method: str, path: str, event) -> dict | None:
    """None: not one of our paths."""
    if (method, path) == ("GET", "/auth/me"):
        return {"json": {"google": ready(), "email": who(event)}}
    if (method, path) == ("POST", "/auth/logout"):
        return {"json": {}, "cookies": [_cookie(SESSION, "", 0)]}
    if not ready():
        return None
    if (method, path) == ("GET", "/auth/login"):
        return login()
    if (method, path) == ("GET", "/auth/callback"):
        return callback(event)
    return None
