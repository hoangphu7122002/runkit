"""rk go | cost | ps | log | stop | resume | rerun | results | pull | shell | models | capacity | spend | serve | key | flow | limits | watch | images | init | local"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from ...core.job.model.job_spec import TERMINAL
from .bundle import bucket, client, upload
from .experiments import TEMPLATE, plan
from .flow_commands import cmd_flow, cmd_limits
from .gateway import ApiError, Gateway

MARK = {"queued": "…", "running": "▶", "succeeded": "✓", "failed": "✗", "cancelled": "■"}


def dur(sec) -> str:
    sec = int(sec or 0)
    return f"{sec // 3600}h{sec % 3600 // 60:02d}" if sec >= 3600 else f"{sec // 60}m{sec % 60:02d}"


def row(j) -> str:
    p = j.get("progress") or {}
    prog = f"{100 * p['done'] // p['total']}%" + (f" left {dur(p['eta_s'])}" if p.get("eta_s") is not None else "") if p.get("total") else ""
    money = f"${j['usd'] or 0:.2f}{'' if j.get('billed') else '~'}" if j["state"] in TERMINAL else f"≤${j['max_usd']:.2f}"
    gpu = f"{j['count']}x{'/'.join(j['gpu'])}" if j["gpu"] else "cpu"
    return f"{MARK[j['state']]} {j['state']:<9} {j['id']:<42} {gpu:<16} {money:>8}  {prog or j['reason'] or ''}"


def ask(q: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        print(f"{q} -> not a terminal: pass -y to accept")
        return False
    return input(f"{q} [y/N] ").strip().lower() in ("y", "yes")


def root_dir() -> Path:
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if r.returncode:
        raise ValueError("not inside a git repo")
    return Path(r.stdout.strip())


def wait(g: Gateway, ids: list[str], every=10) -> dict[str, dict]:
    """Follow jobs to the end. Without a deployed gateway this process also plays the scheduler."""
    last, left, out = {}, list(ids), {}
    while left:
        if not g.remote:
            g.call("POST", "/tick")
        for i in list(left):
            j = g.call("GET", f"/jobs/{i}")
            line = row(j)
            if line != last.get(i):
                print(line, flush=True)
                last[i] = line
            if j["state"] in TERMINAL:
                left.remove(i)
                out[i] = j
        if left:
            time.sleep(every)
    return out


def measure(g, spec, gpus, seconds):
    m = g.call("POST", "/cost/measure", {"spec": spec.to_dict(), "gpus": gpus, "seconds": seconds})["measured"]
    print(f"measuring {seconds} s on: {', '.join(gpus)}")
    wait(g, list(m.values()))
    return g.call("POST", "/cost/compare", {"spec": spec.to_dict(), "measured": m})


def show_costs(r, shards=1):
    print(f"\n{'GPU':<14}{'time':>8}{'total $':>10}{'reserve $':>11}{'GPU use':>9}{'VRAM GB':>9}  fits an account")
    for o in r["options"]:
        if o.get("hours"):
            star = "  <- cheapest" if o["gpu"] == r["cheapest"] else ""
            use = f"{o['gpu_util']}%" if o.get("gpu_util") is not None else "?"
            print(f"{o['gpu']:<14}{dur(o['hours'] * 3600):>8}{o['usd']:>10.2f}{o['hold_usd']:>11.2f}{use:>9}{(o['gpu_peak_mb'] or 0) / 1024:>9.1f}  "
                  f"{'yes' if o.get('fits_now') else 'NO: ' + o['why'] if o.get('why') else 'NO, over 24 h: needs checkpoints and resume' if o.get('over_24h') else 'NO'}{star}")
        else:
            print(f"{o['gpu']:<14}  {o['state']}: {o.get('why', '')}")
    if shards > 1:
        print(f"each number is for the command as measured; {shards} shards run side by side")
    c = r["capacity"]
    print(f"left: ${c['usd']:.2f} in all, ${c['largest_job_usd']:.2f} for one job{hours_left(c)}")


def hours_left(c) -> str:
    q = c.get("quota")
    return f" · {q['gpu']}: {q['hours_left']:.1f} free hours this week, {q['largest_job_hours']:.1f} for one job, {q['runs_free']} sessions" if q else ""


def cmd_go(a, g):
    root = root_dir()
    configs = [c for p in a.configs for c in (sorted(glob.glob(p, root_dir=root)) or [p])] or [""]
    over = {"gpu": a.gpu.split(",") if a.gpu else None, "hours": a.hours, "priority": a.priority}
    plans = [plan(root, c, a.profile, over) for c in configs]
    if not a.no_check:
        checks = subprocess.run(["make", "-n", "smoke"], cwd=root, capture_output=True).returncode == 0
        if checks:
            print("checking: make smoke")
            r = subprocess.run(["make", "smoke"], cwd=root, capture_output=True, text=True)
            if r.returncode:
                print((r.stdout + r.stderr)[-2000:])
                raise ValueError("make smoke failed: nothing was started (--no-check skips it)")
    key, n, mb = upload(root, bucket())
    print(f"code: {n} files, {mb:.1f} MB")
    for p in plans:
        p["spec"].bundle = key
    first = plans[0]
    runs = sum(p["shards"] for p in plans)
    if not a.no_trial and first["spec"].gpu:
        t = first["spec"]
        t = type(t).from_dict({**t.to_dict(), "env": {**t.env, **({"RK_SHARD": "0", "RK_SHARDS": str(first["shards"])} if first["shards"] > 1 else {})}})
        r = measure(g, t, t.gpu[:1], a.seconds)
        show_costs(r, first["shards"])
        o = r["options"][0]
        if o["state"] != "succeeded":
            print(g.call("GET", f"/jobs/{o['job']}/log", bytes=3000)["text"])
            raise ValueError("the trial failed: nothing else was started")
        if o.get("hours") and not a.hours:
            for p in plans:
                p["spec"].hours = o["hold_hours"]
    most = sum(p["spec"].max_usd() * p["shards"] for p in plans)
    if not ask(f"start {runs} run(s), at most ${most:.2f}?", a.yes):
        return 1
    ids = []
    for p in plans:
        mine = []
        for s in range(p["shards"]):
            sp = p["spec"].to_dict()
            if p["shards"] > 1:
                sp |= {"name": f"{sp['name']}-s{s}", "env": {**sp["env"], "RK_SHARD": str(s), "RK_SHARDS": str(p["shards"])}}
            mine.append(g.call("POST", "/jobs", {"spec": sp})["id"])
        ids += mine
        if p["score"]:
            ids.append(g.call("POST", "/jobs", {"spec": {"name": f"{p['spec'].name}-score", "project": p["spec"].project, "image": p["spec"].image,
                                                         "command": p["score"], "bundle": key, "inputs_from": mine, "outputs": p["spec"].outputs,
                                                         "hours": 1}})["id"])
    print("\n".join(ids))
    if a.wait or not g.remote:
        if not g.remote:
            print("no gateway is deployed: this terminal does the scheduling (Ctrl-C leaves running jobs alive; `rk watch` continues)")
        done = wait(g, ids)
        return int(any(j["state"] != "succeeded" for j in done.values()))
    return 0


def cmd_cost(a, g):
    root = root_dir()
    p = plan(root, a.config, a.profile)
    p["spec"].bundle, _, _ = upload(root, bucket())
    gpus = a.gpu.split(",") if a.gpu else p["measure"]
    show_costs(measure(g, p["spec"], gpus, a.seconds), p["shards"])


def cmd_ps(a, g):
    for j in g.call("GET", "/jobs", project=a.project, open="" if a.all else 1, limit=a.n)["jobs"]:
        print(row(j))
    cmd_capacity(a, g)


def cmd_serve(a, g):
    if a.model and a.stop:
        e = next((e for e in g.call("GET", "/endpoints")["endpoints"] if a.model in (e["id"], e["model"])), None)
        if not e:
            raise ValueError(f"{a.model} is not served")
        g.call("POST", f"/endpoints/{e['id']}/stop")
        print(f"{e['model']} removed")
        return
    if a.model:
        g.call("POST", "/endpoints", {"spec": {"model": a.model, "gpu": a.gpu, "kind": "embed" if a.embed else "chat", "idle_minutes": a.idle, "max_usd_day": a.max_usd_day, "args": a.arg}})
    for e in g.call("GET", "/endpoints")["endpoints"]:
        t, how = e["today"], "waits for credit" if e["state"] != "on" else "waking" if e["waking"] else "awake" if e["awake"] else "asleep" if e["downloaded"] else "downloading"
        print(f"{e['model']:<40}{e['kind']:<7}{e['gpu']:<6}{how:<18}{t['requests']:>6} calls today  ${t['usd']:.2f} of ${e['max_usd_day']:.2f}   ${e['usd_per_hour']:.2f}/h awake"
              + (f"   first token {s['first_s']['p50']} s, p95 {s['first_s']['p95']} s" if (s := e["speed"])["first_s"]["n"] else ""))
    print("address: https://rk.example.com/v1")


def cmd_key(a, g):
    if a.what and not a.name:
        raise ValueError(f"rk key {a.what} needs a name")
    if a.what == "new":
        k = g.call("POST", "/keys", {"app": a.name, "requests_day": a.requests_day})
        print(f"{k['key']}\nShown only now. {k['app']}: {k['requests_day']} requests a day")
        return
    if a.what == "drop":
        g.call("POST", f"/keys/{a.name}/drop")
    for k in g.call("GET", "/keys")["keys"]:
        print(f"{k['id']}  {k['app']:<24}{k['requests_today']:>6} of {k['requests_day']} requests today")


def cmd_spend(a, g):
    m = g.call("GET", "/cost/month", month=a.month)
    print(f"{m['month']}: ${m['used_usd']:.2f} used of ${m['credit_usd']:.2f} credit")
    for x in m["accounts"]:
        print(f"  account {x['n']}: " + ("no answer" if x["used"] is None else f"${x['used']:.2f} of ${x['credit']:.2f}"))
    for title, rows in (("day (UTC)", m["days"]), ("part", [(p["name"], p["usd"]) for p in m["parts"]]), ("project", [(p["project"], p["usd"]) for p in m["projects"]])):
        print(title)
        for name, usd in rows:
            print(f"  {name:<24}{'$%.2f' % usd:>9}")


def cmd_capacity(a, g):
    c = g.call("GET", "/capacity")
    print(f"money left: ${c['credit_usd']:.2f}{hours_left(c)}")
    for name, usd in (("held by running jobs", c["held_usd"]), ("finished, bill on its way", c["settling_usd"]), ("kept in reserve", c["reserve_usd"])):
        print(f"  {name:<28}{'-$%.2f' % usd:>9}")
    print(f"  {'free for new jobs':<28}{'$%.2f' % c['usd']:>9}   ${c['largest_job_usd']:.2f} for one job · {c['gpus']} GPUs")


def cmd_log(a, g):
    seen = ""
    while True:
        r = g.call("GET", f"/jobs/{a.job}/log", bytes=a.bytes, attempt=a.attempt)
        new = r["text"]
        i = new.find(seen[-200:]) if seen else -1
        sys.stdout.write(new[i + len(seen[-200:]):] if i >= 0 else new)
        sys.stdout.flush()
        seen = new or seen
        if not a.follow or r["done"]:
            return
        time.sleep(10)


def cmd_stop(a, g):
    for j in a.jobs:
        print(row(g.call("POST", f"/jobs/{j}/stop")))


def cmd_resume(a, g): print(row(g.call("POST", f"/jobs/{a.job}/resume", {"hours": a.hours})))
def cmd_rerun(a, g): print(row(g.call("POST", f"/jobs/{a.job}/rerun", {})))


def cmd_results(a, g):
    for j in g.call("GET", "/jobs", project=a.project, limit=a.n, archived=1)["jobs"]:
        if j["state"] in TERMINAL and not j["id"].startswith("measure-"):
            when = datetime.fromtimestamp(j["ended"]).strftime("%m-%d %H:%M")
            print(f"{when}  {row(j)}")


def _s3():
    return client(), bucket()


def cmd_local(a, g):
    """Page, API and scheduler on this machine: no cloud account, nothing billed."""
    from ..local.server import serve
    return serve(a.port, a.at_once, a.demo)


def cmd_pull(a, g):
    files = [f for f in g.call("GET", f"/jobs/{a.job}/outputs")["files"] if f["path"].startswith(a.path)]
    size = sum(f["bytes"] for f in files) / 1e6
    if not files or not ask(f"{len(files)} files, {size:.1f} MB into {a.to}/{a.job}?", a.yes or size < 20):
        print("nothing pulled")
        return 1
    s3, b = _s3()
    for f in files:
        dst = Path(a.to) / a.job / f["path"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        s3.download_file(b, f"pool/jobs/{a.job}/out/{f['path']}", str(dst))
    print(f"pulled into {Path(a.to) / a.job}")


def cmd_shell(a, g):
    """A shell inside the running sandbox. Needs the Modal tokens, so it works from the laptop only."""
    from ..wiring.build import from_env
    c = from_env()
    r = c.j.get(a.job)
    acc, sb = c.p.locate(f"{a.job}-{r['attempt']}")
    if r["state"] != "running" or not sb:
        raise ValueError(f"{a.job} is {r['state']}: there is nothing to open")
    t = c.p.p.acc.get(acc)
    if t is None:
        raise ValueError(f"{a.job} runs where no shell can be opened: read `rk log`")
    env = {**os.environ, "MODAL_TOKEN_ID": t.token_id, "MODAL_TOKEN_SECRET": t.token_secret}
    env.pop("MODAL_PROFILE", None)
    return subprocess.run([sys.executable, "-m", "modal", "shell", sb], env=env).returncode


def cmd_models(a, g):
    if a.pin or a.unpin:
        print(g.call("POST", "/models/pin", {"model": a.pin or a.unpin, "on": bool(a.pin)})["copies"], "copies")
    for m in g.call("GET", "/models")["models"]:
        print(f"{m['model']:<48}{m['gb']:>7.1f} GB  copies {m['copies']}  in use {m['in_use']}  {'pinned' if m['pinned'] else ''}")


def cmd_watch(a, g):
    """Play the scheduler from this terminal, for as long as something is open."""
    while True:
        r = g.call("POST", "/tick")
        print(datetime.now().strftime("%H:%M:%S"), json.dumps(r), flush=True)
        if a.once or not g.call("GET", "/jobs", open=1)["jobs"]:
            return
        time.sleep(30)


def cmd_images(a, g=None):
    if not a.names and not a.all:           # looks like a listing, so it is one
        from ...core.image.catalog import IMAGES
        for name, d in IMAGES.items():
            print(f"{name}:{d['tag']}")
        print("build and publish: rk images <name ...>, or rk images --all")
        return 0
    from .publish_images import main
    return main(a.names)


def cmd_init(a, g=None):
    f = root_dir() / "gpu.yaml"
    if f.exists():
        raise ValueError("gpu.yaml exists already")
    f.write_text(TEMPLATE)
    print(f"wrote {f}: edit the command, then `rk go <experiment.yaml>`")


def parser(sub) -> dict:
    p, fn = {}, {}

    def add(name, f, help, *args):
        p[name] = q = sub.add_parser(name, help=help)
        for names, kw in args:
            q.add_argument(*names, **kw)
        fn[name] = f
    o = lambda *n, **k: (n, k)  # noqa: E731
    flag = dict(action="store_true")
    add("go", cmd_go, "check, trial, price, run", o("configs", nargs="*"), o("--profile", default=""), o("--gpu", help="L4,L40S"),
        o("--hours", type=float), o("--priority", type=int), o("--seconds", type=int, default=90, help="length of the trial"),
        o("--no-check", **flag), o("--no-trial", **flag), o("-y", "--yes", **flag), o("--wait", **flag))
    add("cost", cmd_cost, "measure one experiment on several GPUs: hours, dollars, fits?", o("config", nargs="?", default=""),
        o("--profile", default=""), o("--gpu", help="L4,L40S,H100"), o("--seconds", type=int, default=90))
    add("ps", cmd_ps, "open jobs and money left", o("-a", "--all", **flag), o("--project", default=""), o("-n", type=int, default=50))
    add("log", cmd_log, "log of a job", o("job"), o("-f", "--follow", **flag), o("--bytes", type=int, default=20000), o("--attempt", type=int))
    add("stop", cmd_stop, "stop jobs", o("jobs", nargs="+"))
    add("resume", cmd_resume, "run on from the last checkpoint", o("job"), o("--hours", type=float))
    add("rerun", cmd_rerun, "same code and settings, new job", o("job"))
    add("results", cmd_results, "finished jobs and what they cost", o("--project", default=""), o("-n", type=int, default=100))
    add("pull", cmd_pull, "outputs to this machine", o("job"), o("path", nargs="?", default=""), o("--to", default="rk-out"), o("-y", "--yes", **flag))
    add("shell", cmd_shell, "open a shell in the running job", o("job"))
    add("models", cmd_models, "cached models", o("--pin"), o("--unpin"))
    add("serve", cmd_serve, "models that answer requests: MODEL to add one, alone to list, --stop to remove", o("model", nargs="?"), o("--gpu", default="L4"),
        o("--embed", action="store_true", help="an embedding model"), o("--idle", type=float, default=5, help="minutes awake after a request"),
        o("--max-usd-day", type=float, default=3), o("--stop", **flag), o("--arg", action="append", default=[], help="a flag for vllm serve, like --arg=--max-model-len=8192"))
    add("key", cmd_key, "keys of apps that call the models: new APP, drop ID, alone to list", o("what", nargs="?", choices=["new", "drop"]), o("name", nargs="?"),
        o("--requests-day", type=int, default=2000))
    add("flow", cmd_flow, "many steps in order: ls, catalog, run NAME, show, stop, retry, approve, reject ID; check and build the files of flows/",
        o("what", nargs="?", choices=["ls", "catalog", "run", "show", "stop", "retry", "approve", "reject", "check", "build"]), o("name", nargs="?"),
        o("--set", action="append", default=[], help="a parameter: target_minutes=10, job=embed, jobs=[a,b]"), o("--max-usd", type=float),
        o("--project", default=""), o("-n", type=int, default=30), o("-y", "--yes", **flag))
    add("limits", cmd_limits, "limits of a project; without numbers it has none", o("project", nargs="?"), o("--gpus", type=int), o("--usd-month", type=float))
    add("capacity", cmd_capacity, "money and GPUs left")
    add("spend", cmd_spend, "what a month cost, by day, GPU and project", o("--month", default="", help="like 2026-12"))
    add("watch", cmd_watch, "schedule from this terminal", o("--once", **flag))
    add("images", cmd_images, "list the containers; with names or --all, build and publish them", o("names", nargs="*"), o("--all", action="store_true"))
    add("init", cmd_init, "write gpu.yaml")
    add("local", cmd_local, "the whole gateway on this machine, without a cloud account", o("--port", type=int, default=8765),
        o("--at-once", type=int, default=2, help="jobs that run side by side"), o("--demo", **flag))
    return fn


def main(fn, a) -> int:
    try:
        g = None if a.cmd in ("images", "init", "shell", "local") or a.cmd == "flow" and a.what in ("check", "build") else Gateway()
        return fn[a.cmd](a, g) or 0
    except (ApiError, ValueError, KeyError) as e:
        print(f"rk {a.cmd}: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


__all__ = ["argparse", "main", "parser"]
