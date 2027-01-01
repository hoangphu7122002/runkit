"""A model that answers requests: it starts when somebody calls and sleeps when nobody does."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields

from ...job.model.job_spec import GPU_USD_H, QUOTA_GPUS

CHAT, EMBED = "chat", "embed"
CPU, MEMORY_GIB = 4, 16
FUNCTION_CPU_USD_H, FUNCTION_GIB_USD_H = 0.0473, 0.008      # a web function; a sandbox costs three times this
MODEL = re.compile(r"[A-Za-z0-9][\w.-]*/[\w.-]+")


@dataclass(frozen=True)
class EndpointSpec:
    model: str                              # Hugging Face name, also the name clients send
    kind: str = CHAT
    gpu: str = "L4"
    idle_minutes: float = 5                 # how long it stays awake after the last request
    max_usd_day: float = 3.0                # over this it refuses until the next day (UTC)
    args: list[str] = field(default_factory=list)       # more flags for `vllm serve`

    def __post_init__(self):
        if not MODEL.fullmatch(self.model):
            raise ValueError("model must look like Qwen/Qwen3-4B")
        if self.kind not in (CHAT, EMBED):
            raise ValueError("kind must be chat or embed")
        if self.gpu not in GPU_USD_H or self.gpu in QUOTA_GPUS:
            raise ValueError(f"unknown GPU {self.gpu}")
        if not 1 <= self.idle_minutes <= 60:
            raise ValueError("idle_minutes must be 1 to 60")
        if not 0 < self.max_usd_day <= 50:
            raise ValueError("max_usd_day must be above 0 and at most 50")
        if not isinstance(self.args, list) or not all(isinstance(a, str) for a in self.args) or any(a.split("=")[0] in OURS for a in self.args):
            raise ValueError(f"args must be a list of vllm flags, without {', '.join(sorted(OURS))}")

    @classmethod
    def from_dict(cls, d: dict) -> EndpointSpec:
        bad = set(d) - {f.name for f in fields(cls)}
        if bad:
            raise ValueError(f"unknown fields {sorted(bad)}")
        return cls(**d)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def id(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.model.lower()).strip("-")[:40].strip("-")

    def usd_per_hour(self) -> float:
        return GPU_USD_H[self.gpu] + CPU * FUNCTION_CPU_USD_H + MEMORY_GIB * FUNCTION_GIB_USD_H


OURS = {"--model", "--served-model-name", "--host", "--port", "--api-key", "--root-path"}
