"""Real GPU check of every image, the checkpoint volume and a kill: python scripts/live_checks.py  (about $0.5)."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from rk.cli import load_env_files  # noqa: E402

load_env_files()
from rk.apps.cli.bundle import upload  # noqa: E402
from rk.apps.wiring.build import from_env  # noqa: E402
from rk.core.job.model.job_spec import TERMINAL, JobSpec  # noqa: E402

VLLM = '''python - <<'P'
from vllm import LLM, SamplingParams
if __name__ == "__main__":
    m = LLM("Qwen/Qwen3-0.6B", gpu_memory_utilization=0.6, max_model_len=2048)
    o = m.generate(["The capital of France is"] * 8, SamplingParams(max_tokens=8, temperature=0))
    print("ANSWER", o[0].outputs[0].text); assert "Paris" in o[0].outputs[0].text
P'''
TRL = '''python - <<'P'
from datasets import Dataset
from trl import SFTConfig, SFTTrainer
from peft import LoraConfig
d = Dataset.from_list([{"text": f"{i} plus {i} is {2*i}."} for i in range(64)])
t = SFTTrainer("Qwen/Qwen3-0.6B", train_dataset=d, peft_config=LoraConfig(r=8), args=SFTConfig("o", max_steps=8, per_device_train_batch_size=4, report_to=[], logging_steps=2))
t.train(); print("LOSS", t.state.log_history[0]["loss"])
P'''
EMB = '''python - <<'P'
from sentence_transformers import SentenceTransformer
m = SentenceTransformer("Qwen/Qwen3-Embedding-0.6B", device="cuda", model_kwargs={"torch_dtype": "bfloat16"})
e = m.encode(["a cat", "a kitten", "tax law"], normalize_embeddings=True); print("SIM", e @ e.T); assert e[0] @ e[1] > e[0] @ e[2]
P'''
stamp = time.strftime("%H%M%S")
c = from_env()
key, _, _ = upload(Path(__file__).parents[1] / "examples" / "demo", __import__("os").environ["RK_BUCKET"])
base = dict(gpu=["L4", "A10"], hours=0.4, project="live-check")
specs = {
    "vllm": dict(image="infer-vllm:v1", command=VLLM, models=["Qwen/Qwen3-0.6B"]),
    "vllm0101": dict(image="infer-vllm-0101:v2", command=VLLM, models=["Qwen/Qwen3-0.6B"]),
    "trl": dict(image="train-trl:v1", command=TRL, models=["Qwen/Qwen3-0.6B"]),
    "embed": dict(image="infer-embed:v1", command=EMB, models=["Qwen/Qwen3-Embedding-0.6B"]),
    "volume": dict(image="train-torch:v1", command="python train.py --steps 700", checkpoint_dir="ckpt", checkpoint_store="volume", outputs=["out"], bundle=key),
}
want = sys.argv[1:] or list(specs)
ids = {k: c.j.submit(JobSpec(name=f"check-{k}", **{**base, **specs[k]}), f"check-{k}-{stamp}") for k in want}
killed, last, t0 = False, {}, time.time()
while True:
    c.j.tick()
    rs = {k: c.j.get(i) for k, i in ids.items()}
    for k, r in rs.items():
        line = f"{r['state']} attempt {r['attempt']} {r['reason']}"
        if last.get(k) != line:
            print(f"{time.time() - t0:5.0f} s  {k:<9} {line}", flush=True)
            last[k] = line
    v = rs.get("volume")
    if v and not killed and v["state"] == "running":
        run = f"{v['id']}-{v['attempt']}"
        p = (c.f.heartbeat(run) or {}).get("progress") or {}
        if (p.get("done") or 0) > 60:
            print(f"      killing {run} at step {p['done']}", flush=True)
            c.p.p.stop(*c.p.locate(run))
            killed = True
    if all(r["state"] in TERMINAL for r in rs.values()):
        break
    time.sleep(5)
for k, r in rs.items():
    log = c.f.log_tail(f"{r['id']}-{r['attempt']}", 30000)
    hits = [x for x in log.splitlines() if x.startswith(("ANSWER", "LOSS", "SIM", "start at", "[rk]"))]
    print(f"\n== {k}: {r['state']} ${r['usd']:.3f}", *(hits if r["state"] == "succeeded" else log.splitlines()[-25:]), sep="\n   ")
sys.exit(any(r["state"] != "succeeded" for r in rs.values()))
