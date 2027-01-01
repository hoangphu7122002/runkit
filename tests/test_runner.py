import json
import sys

from rk.runner import run_command


def test_success_writes_manifest_and_log(tmp_path):
    res = run_command(["python", "-c", "print('hello')"], name="t1", runs_dir=tmp_path, gpu_interval=0)
    assert res.exit_code == 0
    m = json.loads((res.run_dir / "manifest.json").read_text())
    assert m["name"] == "t1" and m["exit_code"] == 0 and m["cmd"][0] == "python"
    assert m["duration_sec"] >= 0 and m["host"]
    assert "hello" in (res.run_dir / "run.log").read_text()


def test_failure_exit_code_is_propagated(tmp_path):
    res = run_command([sys.executable, "-c", "import sys; sys.exit(3)"], name="bad", runs_dir=tmp_path, gpu_interval=0)
    assert res.exit_code == 3
    assert json.loads((res.run_dir / "manifest.json").read_text())["exit_code"] == 3


def test_stderr_is_captured_in_log(tmp_path):
    res = run_command([sys.executable, "-c", "import sys; sys.stderr.write('boom\\n')"], name="e", runs_dir=tmp_path, gpu_interval=0)
    assert "boom" in (res.run_dir / "run.log").read_text()


def test_git_commit_and_dirty_diff_are_recorded(tmp_path):
    import subprocess
    repo = tmp_path / "repo"; repo.mkdir()
    sh = lambda *a: subprocess.run(a, cwd=repo, check=True, capture_output=True)  # noqa: E731
    sh("git", "init", "-q"); sh("git", "config", "user.email", "a@b.c"); sh("git", "config", "user.name", "x")
    (repo / "f.txt").write_text("one\n"); sh("git", "add", "."); sh("git", "commit", "-qm", "c")
    (repo / "f.txt").write_text("two\n")
    res = run_command([sys.executable, "-c", "pass"], name="g", runs_dir=tmp_path / "runs", cwd=repo, gpu_interval=0)
    m = json.loads((res.run_dir / "manifest.json").read_text())
    assert len(m["git"]["commit"]) == 40 and m["git"]["dirty"] is True
    assert "+two" in (res.run_dir / "git.diff").read_text()


def test_secret_env_values_are_not_recorded(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:SECRETSECRETSECRETSECRETSECRETSEC")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    res = run_command([sys.executable, "-c", "pass"], name="s", runs_dir=tmp_path, gpu_interval=0)
    text = (res.run_dir / "manifest.json").read_text()
    assert "SECRETSECRET" not in text and "TELEGRAM_BOT_TOKEN" not in text
    assert json.loads(text)["env"]["CUDA_VISIBLE_DEVICES"] == "0"
