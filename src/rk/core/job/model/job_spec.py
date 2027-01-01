"""What a user asks for. Validated here, once."""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field, fields

# $/hour, https://modal.com/pricing (read 2026-12-31)
GPU_USD_H = {"T4": 0.54, "L4": 0.74, "A10": 0.99, "L40S": 1.99, "A100-40GB": 2.19, "A100-80GB": 2.69,
             "RTX-PRO-6000": 3.39, "H100": 4.29, "H200": 4.99, "KAGGLE-T4": 0.0}
QUOTA_GPUS = frozenset({"KAGGLE-T4"})        # cost hours of a weekly quota, not dollars (docs/adr/0008)
GPU_MAX_COUNT = {"A10": 4, "KAGGLE-T4": 2}   # of one machine; 8 for the others, https://modal.com/docs/guide/gpu
SANDBOX_CPU_USD_H = 0.1419   # per core
SANDBOX_GIB_USD_H = 0.024    # per GiB

QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED = "queued", "running", "succeeded", "failed", "cancelled"
TERMINAL = {SUCCEEDED, FAILED, CANCELLED}


@dataclass
class JobSpec:
    name: str
    command: str
    image: str = "train-torch"
    gpu: list[str] = field(default_factory=list)     # in order of preference; [] = CPU only
    count: int = 1
    hours: float = 1.0
    cpu: float = 2.0
    memory_gib: float = 16.0
    stall_minutes: float = 0                         # no progress in the log this long = stuck, stop; 0 = only a warning after 15
    max_attempts: int = 3
    priority: int = 0                                # higher first
    depends_on: list[str] = field(default_factory=list)
    project: str = "default"
    bundle: str = ""                                 # S3 key of the code tarball
    inputs_from: list[str] = field(default_factory=list)   # job ids whose outputs are put in the code folder first
    models: list[str] = field(default_factory=list)  # Hugging Face ids, cached before the GPU starts
    checkpoint_dir: str = ""
    checkpoint_store: str = "s3"                     # s3: up to 5 GB, resumes anywhere | volume: any size, same place only
    outputs: list[str] = field(default_factory=list)  # paths in the code folder, uploaded at the end
    partial_outputs: list[str] = field(default_factory=list)  # saved every minute while the job runs, put back when it starts again
    hf_repo: str = ""                                # also push the outputs to this private Hugging Face repo
    setup: str = ""                                  # shell line before the command, e.g. pip install -r x.txt
    idle_minutes: float = 15                         # GPU at 0 % this long = stuck, stop; 0 = off
    measure_seconds: float = 0                       # > 0: stop once the speed has been measured this long
    secrets: list[str] = field(default_factory=list)  # names of Modal secrets (one per account), become environment variables
    env: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if isinstance(self.gpu, str):
            self.gpu = [self.gpu]
        self._types()
        bad = [g for g in self.gpu if g not in GPU_USD_H]
        if bad:
            raise ValueError(f"unknown GPU {bad}; known: {', '.join(GPU_USD_H)}")
        if not self.name or not self.command:
            raise ValueError("name and command are required")
        if not 0 < self.hours <= 24:
            raise ValueError("hours must be in (0, 24]: Modal stops a sandbox at 24 h")
        if not 1 <= self.count <= 8 or self.max_attempts < 1:
            raise ValueError("count must be 1..8 and max_attempts at least 1")
        if self.checkpoint_store not in ("s3", "volume"):
            raise ValueError("checkpoint_store must be s3 or volume")
        if any(not re.fullmatch(r"[\w.-]{1,60}", s) for s in self.secrets):
            raise ValueError("secrets are NAMES of Modal secrets, never values")
        if any(not re.fullmatch(r"[\w.-]+/[\w.-]+", m) for m in self.models):
            raise ValueError(f"models must be Hugging Face ids like Qwen/Qwen3-4B: {self.models}")

        few = [g for g in self.gpu if self.count > GPU_MAX_COUNT.get(g, 8)]
        if few:
            raise ValueError(f"at most {GPU_MAX_COUNT[few[0]]} {few[0]} in one machine")

    def _types(self) -> None:
        """JSON brings text for numbers, null, NaN: one such job must never reach the queue."""
        for f in fields(self):
            v, kind = getattr(self, f.name), str(f.type)
            if kind in ("int", "float"):
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or (kind == "int" and v != int(v)):
                    raise ValueError(f"{f.name} must be a {'whole ' if kind == 'int' else ''}number, not {v!r}")
                if v < 0 and f.name != "priority" or abs(v) > 1e6:
                    raise ValueError(f"{f.name} is out of range: {v}")
                setattr(self, f.name, int(v) if kind == "int" else v)
            texts = [v] if kind == "str" else v if kind == "list[str]" and isinstance(v, list) else \
                [*v, *v.values()] if kind == "dict[str, str]" and isinstance(v, dict) else None if kind not in ("int", "float") else []
            if texts is None or not all(isinstance(x, str) for x in texts):
                raise ValueError(f"{f.name} must be {'text' if kind == 'str' else 'a list of texts' if kind == 'list[str]' else 'texts by name'}")
            try:
                "".join(texts).encode()
            except UnicodeEncodeError:
                raise ValueError(f"{f.name} holds a broken character") from None
        if not 0.125 <= self.cpu <= 64 or not 0.125 <= self.memory_gib <= 336:
            raise ValueError("cpu must be 0.125 to 64 cores and memory_gib 0.125 to 336")

    @classmethod
    def stored(cls, d: dict) -> JobSpec:
        """A record of ours, maybe from a newer or older version: unknown fields are dropped, nothing is checked again."""
        spec = object.__new__(cls)
        new = cls(name="x", command="x")
        for f in fields(cls):
            setattr(spec, f.name, d.get(f.name, getattr(new, f.name)))
        return spec

    @classmethod
    def from_dict(cls, d: dict) -> "JobSpec":
        unknown = set(d) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"unknown fields: {', '.join(sorted(unknown))}")
        return cls(**d)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def gpus(self) -> int:
        return self.count if self.gpu else 0

    def usd_per_hour(self) -> float:
        """Dearest GPU of the list plus the CPU and RAM request. Use above the request is billed on top."""
        if self.gpu and QUOTA_GPUS.issuperset(self.gpu):
            return 0.0
        gpu = max((GPU_USD_H.get(g, max(GPU_USD_H.values())) for g in self.gpu), default=0.0) * self.gpus
        return gpu + self.cpu * SANDBOX_CPU_USD_H + self.memory_gib * SANDBOX_GIB_USD_H

    def max_usd(self) -> float:
        return round(self.usd_per_hour() * self.hours, 4)
