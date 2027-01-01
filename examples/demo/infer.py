"""Batch inference in shards: shard i of n takes every n-th question. Interrupted, it goes on after the last answer:
`partial_outputs: [out]` puts the file back, and questions that have an answer are skipped."""
import json
import os
import time
from pathlib import Path

import torch
from tqdm import tqdm
from transformers import AutoModelForCausalLM, AutoTokenizer

i, n = int(os.environ.get("RK_SHARD", 0)), int(os.environ.get("RK_SHARDS", 1))
t = time.time()
name = "Qwen/Qwen3-0.6B"
tok = AutoTokenizer.from_pretrained(name)
model = AutoModelForCausalLM.from_pretrained(name, torch_dtype=torch.bfloat16).cuda()
print(f"model loaded in {time.time() - t:.1f} s", flush=True)
Path("out").mkdir(exist_ok=True)
path = Path(f"out/part-{i}.jsonl")
done = {json.loads(x)["q"] for x in path.read_text().splitlines()} if path.exists() else set()
todo = [f"What is {k} + {k}? Answer:" for k in range(int(os.environ.get("QUESTIONS", 60)))][i::n]
print(f"start: {len(done)} of {len(todo)} answers are there", flush=True)
with open(path, "a", buffering=1) as f:             # one line per answer, written at once
    for q in tqdm([q for q in todo if q not in done], initial=len(done), total=len(todo)):
        ids = tok(q, return_tensors="pt").to("cuda")
        ans = tok.decode(model.generate(**ids, max_new_tokens=16, do_sample=False)[0][ids.input_ids.shape[1]:])
        f.write(json.dumps({"q": q, "a": ans}) + "\n")
