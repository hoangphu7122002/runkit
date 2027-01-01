"""A real job on Kaggle through the real JobManager, with its own state (pool/kaggle-test/): start, stop, resume. $0, about 10 minutes of quota.

    python scripts/live_kaggle.py --kaggle-env FILE [--job ID] [--steps 400] [--no-stop]

Safe to interrupt: run it again with --job ID. A Kaggle queue can take hours. Prints no name and no key.
"""
import argparse
import os
import sys
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parents[1] / "src"), str(Path(__file__).parent)]
from put_config import kaggle_env

from rk.cli import load_env_files

p = argparse.ArgumentParser()
p.add_argument("--kaggle-env", type=Path, required=True)
p.add_argument("--kaggle-user", default="")
p.add_argument("--job", default="")
p.add_argument("--steps", type=int, default=400)
p.add_argument("--no-stop", action="store_true")
a = p.parse_args()
load_env_files()
os.environ.update(kaggle_env(a.kaggle_env.expanduser(), a.kaggle_user))
from rk.adapters.aws.s3_run_files import S3RunFiles
from rk.adapters.aws.s3_state_store import S3StateStore
from rk.adapters.memory.fake_sandbox_provider import FakeHub, ListNotifier
from rk.apps.cli.bundle import upload
from rk.apps.wiring.build import build_controller, kaggle_from_env
from rk.core.job.model.job_spec import TERMINAL, JobSpec

bucket = os.environ["RK_BUCKET"]
kaggle, files = kaggle_from_env(bucket, "kaggle-test"), S3RunFiles(bucket)
c = build_controller(kaggle, S3StateStore(bucket, "pool/kaggle-test/"), FakeHub({}), ListNotifier(), files)
print("quota before:", c.p.capacity()["quota"], flush=True)
job = a.job
if not job:
    key, _, _ = upload(Path(__file__).parents[1] / "examples" / "demo", bucket)
    job = c.j.submit(JobSpec(name="kdemo", project="live-check", gpu=["KAGGLE-T4"], hours=0.4, memory_gib=8, image="train-torch:v1",
                             command=f"python train.py --steps {a.steps}", checkpoint_dir="ckpt", outputs=["out"], bundle=key))
print("job", job, flush=True)
t0, last = time.time(), ""


def saved() -> bool:
    return "Contents" in kaggle.access.s3.list_objects_v2(Bucket=bucket, Prefix=f"pool/jobs/{job}/ckpt/latest.json")


while True:
    c.j.tick()
    r = c.j.get(job)
    run = f"{job}-{r['attempt']}"
    seen = (files.heartbeat(run) or {}).get("progress") or {}
    line = f"{r['state']} attempt {r['attempt']} {r['reason']} step {seen.get('done', '-')}"
    if line != last:
        print(f"{time.strftime('%H:%M:%S')} {time.time() - t0:6.0f} s  {line}", flush=True)
        last = line
    if r["state"] in TERMINAL:
        if r["state"] == "cancelled" and not a.no_stop:
            c.j.resume(job)
            continue
        break
    if not a.no_stop and r["attempt"] == 1 and r["state"] == "running" and saved():
        c.j.stop(job)
        print("stopped after the first saved checkpoint", flush=True)
        continue
    time.sleep(10)
print(*[x[:200] for x in files.log_tail(run, 200_000).splitlines() if x.startswith(("start at", "[rk]"))][-12:], sep="\n")
print(r["state"], r["history"], files.outputs(job), "quota after:", c.p.capacity()["quota"], sep="\n")
sys.exit(r["state"] != "succeeded")
