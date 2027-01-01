"""rk run: capture a command here.  rk go, cost, ps, ...: jobs on the GPU gateway (apps/cli/commands.py).

rk run --name N [--repo R] [--no-upload] [--no-notify] -- <command...>"""
import argparse
import json
import os
import sys
from pathlib import Path

from .notify import ensure_check, format_message, ping_healthcheck, send_telegram
from .runner import run_command
from .store import upload_run

ENV_FILES = ["~/.config/rk/telegram.env", "~/.config/rk/aws_s3.env", "~/.config/rk/healthchecks.env",
             "~/secrets/telegram.env", "~/secrets/aws_s3.env", "~/secrets/healthchecks.env", "~/.config/rk/gateway.env"]


def load_env_files() -> None:
    """Load KEY=VALUE files without overriding variables that are already set."""
    for f in ENV_FILES:
        p = Path(f).expanduser()
        if p.is_file():
            for line in p.read_text().splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())


def main(argv: list[str] | None = None) -> int:
    load_env_files()
    ap = argparse.ArgumentParser(prog="rk")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a command and capture it")
    r.add_argument("--name", required=True)
    r.add_argument("--repo", default=None)
    r.add_argument("--no-upload", action="store_true")
    r.add_argument("--no-notify", action="store_true")
    r.add_argument("--max-hours", type=float, default=6.0, help="healthchecks grace: alarm if the job runs longer or goes silent")
    r.add_argument("--check", default=None, help="healthchecks check name (default <repo>/<name>)")
    r.add_argument("command", nargs=argparse.REMAINDER)
    try:                                    # `rk run` alone works without the gateway's extra packages
        from .apps.cli import commands
        fn = commands.parser(sub)
    except ImportError:
        fn = {}
    a = ap.parse_args(argv)
    if a.cmd in fn:
        return commands.main(fn, a)
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("missing command after --")

    repo = a.repo or os.environ.get("RK_REPO") or Path.cwd().name
    hc = ensure_check(os.environ.get("HC_API_KEY"), a.check or f"{repo}/{a.name}", a.max_hours) or os.environ.get("HC_PING_URL")
    ping_healthcheck(hc, "start")
    runs_dir = Path(os.environ.get("RK_RUNS_DIR", "~/rk-runs")).expanduser()
    res = run_command(cmd, name=a.name, runs_dir=runs_dir, repo=repo, echo=True)
    manifest = json.loads((res.run_dir / "manifest.json").read_text())

    bucket = os.environ.get("RK_BUCKET")
    where = ""
    if not a.no_upload and bucket:
        prefix = f"{manifest['repo']}/runs/{res.run_id}"
        try:
            upload_run(res.run_dir, bucket, prefix)
            where = f"\ns3://{bucket}/{prefix}/"
        except Exception as e:  # never lose the exit code because of an upload problem
            where = f"\n(upload failed: {type(e).__name__})"
    ping_healthcheck(hc, res.exit_code)
    if not a.no_notify:
        tail = (res.run_dir / "run.log").read_text().splitlines()[-6:]
        msg = format_message(a.name, res.exit_code, res.duration_sec, manifest["host"], tail) + where
        send_telegram(msg, token=os.environ.get("TELEGRAM_BOT_TOKEN"), chat_id=os.environ.get("TELEGRAM_CHAT_ID"))
    return res.exit_code


if __name__ == "__main__":
    sys.exit(main())
