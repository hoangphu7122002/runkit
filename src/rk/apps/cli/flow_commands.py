"""rk flow ...   and   rk limits"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from .bundle import upload
from .experiments import plan

MARK = {"succeeded": "✓", "done": "✓", "running": "▶", "waiting": "?", "pending": "·", "failed": "✗", "rejected": "✗", "stopped": "■"}
BUILT = "terraform/modules/gateway/flows"


def _value(v: str):
    """--set words: numbers and lists look like themselves."""
    if v.startswith("[") and v.endswith("]"):
        return [_value(x.strip()) for x in v[1:-1].split(",") if x.strip()]
    try:
        return json.loads(v) if v[:1] in "-0123456789" else v
    except ValueError:
        return v


def _job(root: Path, v, where: str) -> dict:
    """`profile`, or `profile:experiment.yaml`"""
    if not isinstance(v, str):
        raise ValueError(f"{where}: name a profile of gpu.yaml, or profile:experiment.yaml")
    profile, _, config = v.partition(":")
    return plan(root, config, profile)["spec"]


def read_run(root: Path, name: str) -> tuple[str, int | None, dict, float | None]:
    """(flow, version, parameters, max_usd). A file flows/<name>.yml with `use:` in the repo of the project gives the parameters."""
    import yaml
    f = root / "flows" / f"{name.removesuffix('.yml')}.yml"
    d = yaml.safe_load(f.read_text()) if f.exists() else {}
    if "use" not in d:
        d = {"use": name}
    if set(d) - {"use", "with", "max_usd"}:
        raise ValueError(f"{f.name} knows use, with, max_usd")
    flow, _, version = str(d["use"]).partition("@")
    return flow, int(version) if version else None, d.get("with") or {}, d.get("max_usd")


def show(f: dict) -> None:
    when = datetime.fromtimestamp(f["created"]).strftime("%d %b %H:%M")
    print(f"{MARK[f['state']]} {f['id']}  {f['flow']}@{f['version'] or '?'}  {f['state']}  round {f['round']}  ${f['usd'] or 0:.2f} of at most ${f['max_usd']:.2f}  {when}")
    if f["reason"]:
        print(f"  {f['reason']}")
    for s in f["steps"]:
        n = f"{s['done']}/{s['total']}" + (f", {s['failed']} failed" if s["failed"] else "") if s["total"] else ""
        print(f"  {MARK[s['state']]} {s['name']:<18} {s['state']:<9} {n:<16} {'$%.2f' % s['usd'] if s['usd'] else ''}")
        for i in s["items"]:
            if i["state"] in ("failed", "rejected") or i["state"] == "waiting" and s["total"] <= 4:
                print(f"      {i['item']:<6} {i['state']:<9} {i['job'] or i['place'] or ''}  {i['reason'] or i.get('text') or ''}")


def cmd_flow(a, g):
    from .commands import ask, root_dir
    what, name = a.what or "ls", a.name
    if what in ("check", "build"):
        from ...adapters.aws.state_machine import compile_flow
        from ..wiring.flows import read
        root = root_dir()
        flows = read(root / "flows")
        for n, f in flows.items():
            text = json.dumps(compile_flow(f), indent=1) + "\n"
            dest = root / BUILT / f"{n}.json"
            old = dest.read_text() if dest.exists() else ""
            if what == "build":
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(text)
            print(f"{n:<16} {len(f.outline())} steps  {'same' if old == text else 'written' if what == 'build' else 'CHANGED: rk flow build'}")
        for gone in {p.stem for p in (root / BUILT).glob("*.json")} - set(flows):
            print(f"{gone}: its file in flows/ is gone; remove {BUILT}/{gone}.json by hand")
        return 0
    if what == "ls":
        for f in g.call("GET", "/flows", project=a.project)["flows"][: a.n]:
            print(f"{MARK[f['state']]} {f['state']:<9} {f['id']:<24} {f['flow']:<14} {f['project']:<16} ${f['usd'] or 0:>6.2f}  "
                  f"{'answer needed' if f.get('needs_you') else f['reason'] or ''}")
        return 0
    if what == "catalog":
        for f in g.call("GET", "/flows")["catalog"]:
            need = [k for k, v in f["params"].items() if isinstance(v, dict) and "default" not in v]
            print(f"{f['name']:<14} needs {', '.join(need) or 'nothing'}; at most ${f['max_usd']:g}\n    {f['about']}\n    {' > '.join(s['name'] for s in f['steps'])}")
        return 0
    if not name:
        raise ValueError(f"rk flow {what} needs a name")
    if what == "show":
        show(g.call("GET", f"/flows/{name}"))
    elif what in ("stop", "retry"):
        show(g.call("POST", f"/flows/{name}/{what}"))
    elif what in ("approve", "reject"):
        show(g.call("POST", f"/flows/{name}/approve", {"yes": what == "approve"}))
    elif what == "run":
        root = root_dir()
        flow, version, params, usd = read_run(root, name)
        cat = {f["name"]: f for f in g.call("GET", "/flows")["catalog"]}
        if flow not in cat:
            raise ValueError(f"no flow {flow!r}; there are: {', '.join(cat) or 'none'}")
        for s in a.set:
            k, eq, v = s.partition("=")
            if not eq:
                raise ValueError(f"--set {s}: write name=value")
            params[k] = _value(v)
        specs = []
        for k, v in cat[flow]["params"].items():
            kind = v.get("type") if isinstance(v, dict) else ""
            if kind in ("job", "jobs") and k in params:
                given = params[k] if isinstance(params[k], list) else [params[k]]
                mine = [_job(root, x, k) for x in given]
                specs += mine
                params[k] = mine if kind == "jobs" else mine[0]
        if specs:
            key, n, mb = upload(root, os.environ["RK_BUCKET"])
            print(f"code: {n} files, {mb:.1f} MB")
            for s in specs:
                s.bundle = key
            params = {k: [x.to_dict() for x in v] if isinstance(v, list) and v and v[0] in specs else v.to_dict() if v in specs else v for k, v in params.items()}
        usd = a.max_usd or usd or cat[flow]["max_usd"]
        if not ask(f"start {flow}: {' > '.join(s['name'] for s in cat[flow]['steps'])}, at most ${usd:.2f}?", a.yes):
            return 1
        show(g.call("POST", "/flows", {"flow": flow, "version": version, "params": params, "max_usd": usd, "project": a.project or root.name}))
    return 0


def cmd_limits(a, g):
    if a.project:
        g.call("POST", "/limits", {"project": a.project, "gpus": a.gpus, "usd_month": a.usd_month})
    for p, v in g.call("GET", "/limits")["limits"].items():
        print(f"{p:<20} GPUs {v['gpus'] if v['gpus'] is not None else 'no limit':<9} dollars a month {v['usd_month'] if v['usd_month'] is not None else 'no limit'}")
    return 0
