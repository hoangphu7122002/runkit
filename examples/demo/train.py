"""A small real training loop: progress bar, a checkpoint every 50 steps, resumes from the newest one."""
import argparse
import os
from pathlib import Path

import torch
from tqdm import tqdm

p = argparse.ArgumentParser()
p.add_argument("--steps", type=int, default=400)
a = p.parse_args()
torch.manual_seed(0)
layer = torch.nn.TransformerEncoderLayer(1024, 16, 4096, batch_first=True, dropout=0)
model = torch.nn.TransformerEncoder(layer, 6).cuda()
opt = torch.optim.AdamW(model.parameters(), 1e-4)
ckpt, start = Path("ckpt/last.pt"), 0
ckpt.parent.mkdir(exist_ok=True)
if ckpt.exists():
    c = torch.load(ckpt, map_location="cuda")
    model.load_state_dict(c["model"])
    opt.load_state_dict(c["opt"])
    start = c["step"]
print("start at step", start, "on", torch.cuda.get_device_name(), flush=True)
for step in tqdm(range(start, a.steps), initial=start, total=a.steps):
    x = torch.randn(32, 256, 1024, device="cuda")
    with torch.autocast("cuda", dtype=torch.bfloat16):
        loss = ((model(x) - x) ** 2).mean()
    loss.backward()
    opt.step()
    opt.zero_grad()
    if (step + 1) % 50 == 0:
        torch.save({"model": model.state_dict(), "opt": opt.state_dict(), "step": step + 1}, "ckpt/last.pt.tmp")
        os.replace("ckpt/last.pt.tmp", ckpt)  # the temporary file inside ckpt/: that folder may be another disk
Path("out").mkdir(exist_ok=True)
Path("out/metrics.json").write_text('{"loss": %f, "steps": %d}' % (loss.item(), a.steps))
