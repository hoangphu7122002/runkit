"""The same model on one or several GPUs:  torchrun --standalone --nproc-per-node=$RK_GPUS train_ddp.py [--fsdp]

The number of samples is fixed, so more GPUs mean fewer steps. Checkpoints (torch.distributed.checkpoint) load on
another number of GPUs too.
"""
import argparse
import os
import shutil
import time
from pathlib import Path

import torch
import torch.distributed as dist
import torch.distributed.checkpoint as dcp
from torch.distributed.checkpoint.state_dict import get_state_dict, set_state_dict
from torch.distributed.fsdp import fully_shard
from torch.nn.parallel import DistributedDataParallel
from tqdm import tqdm

p = argparse.ArgumentParser()
p.add_argument("--samples", type=int, default=12800)
p.add_argument("--batch", type=int, default=32, help="per GPU")
p.add_argument("--save-every", type=int, default=3200, help="samples")
p.add_argument("--fsdp", action="store_true", help="split the weights over the GPUs instead of copying them")
a = p.parse_args()
dist.init_process_group("nccl")
rank, world = dist.get_rank(), dist.get_world_size()
torch.cuda.set_device(int(os.environ["LOCAL_RANK"]))
torch.manual_seed(0)
layer = torch.nn.TransformerEncoderLayer(1024, 16, 4096, batch_first=True, dropout=0)
model = torch.nn.TransformerEncoder(layer, 6).cuda()
if a.fsdp:
    for block in model.layers:
        fully_shard(block)
    fully_shard(model)
else:
    model = DistributedDataParallel(model)
opt = torch.optim.AdamW(model.parameters(), 1e-4)

ckpt, seen = Path("ckpt"), torch.tensor(0)
ckpt.mkdir(exist_ok=True)
done = sorted((d for d in ckpt.glob("seen-*") if (d / ".metadata").exists()), key=lambda d: int(d.name[5:]))  # .metadata is written last
if done:
    m, o = get_state_dict(model, opt)
    state = {"model": m, "opt": o, "seen": seen}
    dcp.load(state, checkpoint_id=done[-1])
    set_state_dict(model, opt, model_state_dict=state["model"], optim_state_dict=state["opt"])
    seen = state["seen"]
start = int(seen)
if rank == 0:
    print(f"start at sample {start}, {world} x {torch.cuda.get_device_name()}, {'FSDP' if a.fsdp else 'DDP'}", flush=True)
step, bar = a.batch * world, tqdm(total=a.samples, initial=start, disable=rank > 0)
torch.manual_seed(start + rank)         # every process its own data
t0 = time.time()
for n in range(start, a.samples, step):
    x = torch.randn(a.batch, 256, 1024, device="cuda")
    with torch.autocast("cuda", dtype=torch.bfloat16):
        loss = ((model(x) - x) ** 2).mean()
    loss.backward()
    opt.step()
    opt.zero_grad()
    bar.update(step)
    now = n + step
    if now // a.save_every > n // a.save_every:
        m, o = get_state_dict(model, opt)
        dcp.save({"model": m, "opt": o, "seen": torch.tensor(now)}, checkpoint_id=ckpt / f"seen-{now}")     # every rank writes its part
        if rank == 0:
            for d in sorted(ckpt.glob("seen-*"), key=lambda d: int(d.name[5:]))[:-2]:
                shutil.rmtree(d)
torch.cuda.synchronize()
if rank == 0:
    Path("out").mkdir(exist_ok=True)
    Path("out/metrics.json").write_text('{"loss": %f, "gpus": %d, "seconds": %.1f}' % (loss.item(), world, time.time() - t0))
    print(f"\nspeed {(a.samples - start) / (time.time() - t0):.0f} samples/s on {world} GPU, {torch.cuda.max_memory_allocated() / 1e6:.0f} MB per GPU", flush=True)
dist.destroy_process_group()
