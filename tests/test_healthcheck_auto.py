import sys

from rk.cli import main
from rk.notify import ensure_check


def test_ensure_check_upserts_by_name_with_grace_from_max_hours():
    seen = {}
    def post(url, headers, body):
        seen.update(url=url, headers=headers, body=body)
        return {"ping_url": "https://hc-ping.com/uuid-1"}
    url = ensure_check("KEY", "clas-steering/diffmean", max_hours=6, post=post)
    assert url == "https://hc-ping.com/uuid-1"
    assert seen["url"] == "https://healthchecks.io/api/v3/checks/"
    assert seen["headers"]["X-Api-Key"] == "KEY"
    b = seen["body"]
    assert b["name"] == "clas-steering/diffmean" and b["unique"] == ["name"] and b["channels"] == "*"
    assert b["grace"] == 6 * 3600 and b["timeout"] >= 86400


def test_ensure_check_without_key_or_on_error_returns_none():
    assert ensure_check(None, "x", 1, post=lambda *a: {"ping_url": "u"}) is None
    def boom(*a): raise OSError("down")
    assert ensure_check("KEY", "x", 1, post=boom) is None


def test_cli_creates_check_then_pings_start_and_exit(tmp_path, monkeypatch):
    pings = []
    monkeypatch.setattr("rk.cli.ensure_check", lambda key, name, max_hours, **kw: "https://hc-ping.com/abc" if key == "K" else None)
    monkeypatch.setattr("rk.cli.ping_healthcheck", lambda base, sig, **kw: pings.append((base, sig)))
    monkeypatch.setattr("rk.cli.send_telegram", lambda *a, **kw: True)
    monkeypatch.setenv("HC_API_KEY", "K"); monkeypatch.delenv("HC_PING_URL", raising=False)
    monkeypatch.setenv("RK_RUNS_DIR", str(tmp_path))
    code = main(["run", "--name", "job", "--repo", "r", "--max-hours", "2", "--no-upload", "--", sys.executable, "-c", "import sys; sys.exit(4)"])
    assert code == 4
    assert pings == [("https://hc-ping.com/abc", "start"), ("https://hc-ping.com/abc", 4)]
