import sys

from rk.cli import main
from rk.notify import format_message, ping_healthcheck, send_telegram
from rk.store import upload_run


def test_message_success_and_failure_and_oom():
    ok = format_message("clas-diffmean", 0, 3725.2, "box", ["done"])
    assert "✅" in ok and "clas-diffmean" in ok and "1h02m" in ok
    bad = format_message("x", 1, 5, "box", ["Traceback", "ValueError: nope"])
    assert "❌" in bad and "ValueError: nope" in bad
    assert "OOM" in format_message("x", 137, 5, "box", [])


def test_send_telegram_posts_without_leaking_token_in_message():
    calls = []
    send_telegram("hi", token="T0K", chat_id="42", post=lambda url, data: calls.append((url, data)))
    url, data = calls[0]
    assert url == "https://api.telegram.org/botT0K/sendMessage"
    assert data["chat_id"] == "42" and data["text"] == "hi" and "T0K" not in data["text"]


def test_send_telegram_without_credentials_is_a_noop():
    calls = []
    assert send_telegram("hi", token=None, chat_id=None, post=lambda *a: calls.append(a)) is False
    assert not calls


def test_ping_healthcheck_builds_urls():
    calls = []
    ping_healthcheck("https://hc-ping.com/abc", "start", get=calls.append)
    ping_healthcheck("https://hc-ping.com/abc", 3, get=calls.append)
    assert calls == ["https://hc-ping.com/abc/start", "https://hc-ping.com/abc/3"]


def test_upload_run_puts_every_file_under_prefix(tmp_path):
    d = tmp_path / "r1"; d.mkdir()
    (d / "manifest.json").write_text("{}"); (d / "run.log").write_text("x")
    sub = d / "out"; sub.mkdir(); (sub / "a.txt").write_text("a")
    put = []
    keys = upload_run(d, bucket="b", prefix="repo/runs/r1", put=lambda f, b, k: put.append((b, k)))
    assert sorted(k for _, k in put) == ["repo/runs/r1/manifest.json", "repo/runs/r1/out/a.txt", "repo/runs/r1/run.log"]
    assert all(b == "b" for b, _ in put) and len(keys) == 3


def test_cli_run_returns_command_exit_code_and_notifies(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr("rk.cli.send_telegram", lambda text, **kw: sent.append(text) or True)
    monkeypatch.setenv("RK_RUNS_DIR", str(tmp_path))
    code = main(["run", "--name", "demo", "--no-upload", "--", sys.executable, "-c", "import sys; sys.exit(2)"])
    assert code == 2
    assert sent and "❌" in sent[-1] and "demo" in sent[-1]
