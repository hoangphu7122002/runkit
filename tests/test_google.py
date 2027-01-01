import base64
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from test_lambda import Ctl

from rk.apps.api import google_sign_in as g
from rk.apps.api import lambda_handler as api

NOW, CID = 1_800_000_000, "cid"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for k, v in {"RK_GOOGLE_CLIENT_ID": CID, "RK_GOOGLE_CLIENT_SECRET": "cs", "RK_GOOGLE_EMAILS": "me@x.com, Two@x.com", "RK_SESSION_SECRET": "s" * 40,
                 "RK_WEB_URL": "https://rk.example.com", "RK_API_KEY": "k"}.items(): monkeypatch.setenv(k, v)
    monkeypatch.setattr(api.settings, "load", lambda: None)


def jar(out): return [c.split(";")[0] for c in out["cookies"] if "Max-Age=0" not in c]
def id_token(**c): return "h." + base64.urlsafe_b64encode(json.dumps(c).encode()).decode().rstrip("=") + ".sig"


def go(claims=None, state=None, now=NOW, **q):
    first = g.login(NOW); ask = {k: v[0] for k, v in parse_qs(urlsplit(first["headers"]["location"]).query).items()}
    c = {"aud": CID, "iss": "https://accounts.google.com", "exp": NOW + 100, "nonce": ask["nonce"], "email_verified": True, "email": "Me@x.com", **(claims or {})}
    seen = []
    out = g.callback({"cookies": jar(first), "queryStringParameters": {"code": "c", "state": state or ask["state"], **q}}, now, lambda f: seen.append(f) or {"id_token": id_token(**c)})
    return ask, seen, out


def test_the_whole_way_in():
    ask, seen, out = go()
    assert ask["redirect_uri"] == "https://rk.example.com/auth/callback" and ask["code_challenge_method"] == "S256" and "cs" not in json.dumps(ask)
    assert out["headers"]["location"].endswith("/#jobs") and seen[0]["code_verifier"] and g.who({"cookies": jar(out)}, NOW + 5) == "me@x.com"
    assert all(w in out["cookies"][1] for w in ("HttpOnly", "Secure", "SameSite=Lax", "__Host-")) and g.who({"cookies": jar(out)}, NOW + g.SESSION_S + 1) is None


@pytest.mark.parametrize("bad", [{"email": "other@x.com"}, {"email_verified": False}, {"aud": "else"}, {"iss": "https://evil"}, {"nonce": "old"}, {"exp": NOW - 1}])
def test_refused(bad):
    out = go(bad)[2]; assert out["headers"]["location"].endswith("#signin=refused") and jar(out) == []


def test_a_callback_nobody_asked_for():
    assert go(state="x")[2]["headers"]["location"].endswith("again") and go(now=NOW + 601)[2]["headers"]["location"].endswith("again")
    out = g.callback({"queryStringParameters": {"code": "c", "state": "s"}}, NOW, lambda f: 1 / 0); assert jar(out) == []


def test_removed_from_the_list_or_forged_or_the_wrong_cookie(monkeypatch):
    c = jar(go()[2]); assert g.who({"cookies": c}, NOW)
    assert g.who({"cookies": [c[0][:-2] + "xx"]}, NOW) is None
    assert g.who({"cookies": [g.SESSION + "=" + g.seal("login", {"email": "me@x.com"}, 99, NOW)]}, NOW) is None
    monkeypatch.setenv("RK_GOOGLE_EMAILS", "two@x.com"); assert g.who({"cookies": c}, NOW) is None


def call(path, method="GET", headers=None, cookies=()):
    return api.handler({"requestContext": {"http": {"method": method}}, "rawPath": path, "headers": headers or {}, "cookies": list(cookies)}, ctl=Ctl())


def test_the_api_takes_a_session_only_with_our_header(monkeypatch):
    monkeypatch.setattr(g.time, "time", lambda: NOW); c = jar(go()[2])
    assert call("/capacity", cookies=c)["statusCode"] == 401 and call("/capacity", headers={"x-rk": "1"}, cookies=c)["statusCode"] == 200
    assert call("/capacity", headers={"x-rk": "1"})["statusCode"] == 401 and call("/capacity", headers={"authorization": "Bearer k"})["statusCode"] == 200
    assert json.loads(call("/auth/me", cookies=c)["body"]) == {"google": True, "email": "me@x.com"} and "Max-Age=0" in call("/auth/logout", "POST")["cookies"][0]


def test_off_until_set_up(monkeypatch):
    monkeypatch.delenv("RK_GOOGLE_CLIENT_SECRET")
    assert json.loads(call("/auth/me")["body"]) == {"google": False, "email": None} and call("/auth/login")["statusCode"] == 401
