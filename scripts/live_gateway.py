"""The deployed gateway alone: submit, kill the sandbox, watch it come back. This process never schedules. (about $0.15)

    python scripts/live_gateway.py [--steps 600]
"""
import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from rk.cli import load_env_files

load_env_files()
from rk.adapters.aws.dynamo_state_store import DynamoStateStore
from rk.adapters.modal.modal_sandbox_provider import ModalSandboxProvider, load_accounts
from rk.apps.cli.bundle import upload
from rk.apps.cli.gateway import Gateway

p = argparse.ArgumentParser()
p.add_argument("--steps", type=int, default=600)
p.add_argument("--infer", action="store_true", help="batch inference with partial_outputs instead of training")
p.add_argument("--profile", default="my-aws-profile")
a = p.parse_args()
if not os.environ.get("RK_API"):
    raise SystemExit("RK_API is empty: no deployed gateway")
import boto3

table = boto3.Session(profile_name=a.profile, region_name="ap-southeast-1").resource("dynamodb")
store, modal = DynamoStateStore("rkgw-state", table), ModalSandboxProvider(load_accounts())
key, _, _ = upload(Path(__file__).parents[1] / "examples" / "demo", os.environ["RK_BUCKET"])
g, t0 = Gateway(), time.time()
INFER = {"image": "infer-embed:v1", "command": "QUESTIONS=1500 python infer.py", "models": ["Qwen/Qwen3-0.6B"], "partial_outputs": ["out"],
         "checkpoint_dir": "", "name": "gateway-check-infer"}
job = g.call("POST", "/jobs", {"spec": {"name": "gateway-check", "project": "live-check", "image": "train-torch:v1", "gpu": ["L4", "A10"], "hours": 0.4,
                                        "command": f"python train.py --steps {a.steps}", "checkpoint_dir": "ckpt", "outputs": ["out"], "bundle": key, **(INFER if a.infer else {})}})["id"]
print(job, flush=True)
last, killed = "", False
while True:
    j = g.call("GET", f"/jobs/{job}")
    line = f"{j['state']} attempt {j['attempt']} {j['reason']}"
    if line != last:
        print(f"{time.time() - t0:5.0f} s  {line}", flush=True)
        last = line
    done = (j.get("progress") or {}).get("done") or 0
    if not killed and j["state"] == "running" and done > (400 if a.infer else 120):
        r = store.get(f"runs/{job}-{j['attempt']}")[0]
        modal.stop(r["account"], r["sandbox"])
        killed = True
        print(f"{time.time() - t0:5.0f} s  killed at step {done}", flush=True)
    if j["state"] in ("succeeded", "failed", "cancelled"):
        break
    time.sleep(5)
log = g.call("GET", f"/jobs/{job}/log", bytes=60000)["text"]
print(*[x[:200] for x in log.splitlines() if x.startswith(("start", "[rk]"))], sep="\n")
print(f"{j['state']}, about ${j['usd']:.3f}")
sys.exit(j["state"] != "succeeded" or not killed)
