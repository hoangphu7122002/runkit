"""gpu.yaml (once per repo) + experiment files -> job specs. Pure except for reading the two files."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from ...core.image.catalog import IMAGES
from ...core.job.model.job_spec import JobSpec

OURS = {"profile", "shards", "trial", "score", "measure"}


def load_profiles(root: Path) -> dict:
    f = root / "gpu.yaml"
    if not f.exists():
        raise ValueError(f"no gpu.yaml in {root}: run `rk init` first")
    d = yaml.safe_load(f.read_text()) or {}
    if not d:
        raise ValueError("gpu.yaml has no profile")
    return d


def plan(root: Path, config: str, profile: str = "", over: dict | None = None, bundle: str = "") -> dict:
    """{'spec': JobSpec, 'shards': n, 'score': command, 'measure': [gpus]}. {config} and {name} are filled in."""
    profiles = load_profiles(root)
    exp = {}
    if config:
        p = root / config
        if not p.exists():
            raise ValueError(f"{config} does not exist")
        exp = (yaml.safe_load(p.read_text()) or {}).get("gpu_job") or {}
    profile = profile or exp.get("profile") or next(iter(profiles))
    if profile not in profiles:
        raise ValueError(f"no profile {profile!r} in gpu.yaml; there are: {', '.join(profiles)}")
    d = {**profiles[profile], **exp, **{k: v for k, v in (over or {}).items() if v is not None}}
    name = Path(config).stem if config else profile
    ours = {k: d.pop(k) for k in list(d) if k in OURS}
    d.setdefault("name", name)
    d.setdefault("project", root.name)
    if "max_hours" in d:
        d["hours"] = (over or {}).get("hours") or d["max_hours"]
        del d["max_hours"]
    d["command"] = re.sub(r"\{(config|name)\}", lambda m: {"config": config, "name": name}[m[1]], d.get("command", ""))
    img = d.get("image", "train-torch")
    if ":" not in img:
        if img not in IMAGES:
            raise ValueError(f"unknown image {img!r}; there are: {', '.join(IMAGES)}")
        d["image"] = f"{img}:{IMAGES[img]['tag']}"
    d["bundle"] = bundle
    n = int(ours.get("shards", 1))
    if not 1 <= n <= 40:
        raise ValueError("shards must be 1..40")
    return {"spec": JobSpec.from_dict(d), "shards": n, "score": ours.get("score", ""), "measure": ours.get("measure") or d.get("gpu") or []}


TEMPLATE = """# GPU profiles of this repo. `rk go <experiment.yaml>` uses the first one, or the one named by --profile,
# or by `gpu_job: {profile: ...}` inside the experiment file. Fields: runkit src/rk/core/job/model/job_spec.py
train:
  image: train-torch            # train-torch | train-trl | infer-embed | infer-vllm | infer-vllm-0101
  gpu: [L40S, A100-40GB]        # in order of preference
  max_hours: 4                  # hard stop, and the money that is reserved
  command: python -m src.train --config {config}
  checkpoint_dir: ckpt          # load the newest one at start: the job may be interrupted
  outputs: [out]
  # partial_outputs: [out]      # long inference: saved every minute; the command skips what is already in there
  models: []                    # e.g. [Qwen/Qwen3-4B]: downloaded before the GPU starts, then kept
"""
