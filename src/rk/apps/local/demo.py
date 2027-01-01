"""rk local --demo: small CPU jobs and two flows, so that the page has something to show."""
from __future__ import annotations

import gzip
import io
import tarfile
import uuid

from ..wiring.local import folder_s3

WORK = '''"""Counts to 60, saves a checkpoint and a part of the answer. Kill it: the next try goes on where it stopped."""
import json, os, pathlib, time
shard, shards = int(os.environ.get("RK_SHARD", 0)), int(os.environ.get("RK_SHARDS", 1))
ck, out = pathlib.Path("ckpt/step.txt"), pathlib.Path("out"); ck.parent.mkdir(exist_ok=True); out.mkdir(exist_ok=True)
part = out / f"part-{shard}.jsonl"
done = sum(1 for _ in part.open()) if part.exists() else 0
items = [i for i in range(60) if i % shards == shard]
print("starts at item", done, "of", len(items), flush=True)
with part.open("a") as f:
    for n, i in enumerate(items[done:], done + 1):
        time.sleep(0.5); f.write(json.dumps({"id": i, "square": i * i}) + "\\n"); f.flush(); ck.write_text(str(n))
        print(f"progress {n}/{len(items)}", flush=True)
(out / "metrics.json").write_text(json.dumps({"score": len(items) / 60}))
'''
PACK = "mkdir -p packed && cat out/part-*.jsonl > packed/all.jsonl && wc -l packed/all.jsonl"


def bundle() -> str:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as t:
        i = tarfile.TarInfo("work.py")
        i.size = len(WORK.encode())
        t.addfile(i, io.BytesIO(WORK.encode()))
    key = "pool/code/demo.tgz"
    folder_s3().put_object("local", key, gzip.compress(raw.getvalue(), mtime=0))
    return key


def send(app) -> list[str]:
    """One job, and the flows evaluate and submit. submit waits for your answer on the page."""
    job = {"name": "count", "project": "demo", "command": "python work.py", "bundle": bundle(), "hours": 0.1, "cpu": 0.5, "memory_gib": 1,
           "outputs": ["out"], "partial_outputs": ["out"], "checkpoint_dir": "ckpt"}
    pack = {**job, "name": "pack", "command": PACK, "outputs": ["packed"], "partial_outputs": [], "checkpoint_dir": ""}
    tag, ids = uuid.uuid4().hex[:6], []
    for path, body in (("/jobs", {"id": f"count-{tag}", "spec": job}),
                       ("/flows", {"id": f"evaluate-{tag}", "flow": "evaluate", "project": "demo", "params": {"jobs": [job], "key": "score", "at_least": 0.5}}),
                       ("/flows", {"id": f"submit-{tag}", "flow": "submit", "project": "demo", "params": {"jobs": [job, job], "pack": pack}})):
        with app.lock:
            status, out = app.c.handle("POST", path, {}, body)
        if status != 200:
            raise ValueError(f"demo: {out}")
        ids.append(body["id"])
    return ids
