"""What an account can run. The pool asks this before it looks at money or hours. Pure."""
from __future__ import annotations

import re
from dataclasses import dataclass

from ...job.model.job_spec import QUOTA_GPUS, JobSpec

NO_BF16 = re.compile(r"bf16|bfloat16|flash_attention_2", re.I)


@dataclass(frozen=True)
class Terms:
    """The defaults are a dollar account: every priced GPU, CPU jobs, volumes, the model cache, stored secrets."""
    quota: bool = False                         # costs hours of a weekly quota; everything below is only read then
    gpus: frozenset[str] = frozenset()
    max_hours: float = 24
    cpu: float = 0
    memory_gib: float = 0
    images: frozenset[str] = frozenset()        # names of the catalog whose packages can be installed there


def offer(terms: Terms, spec: JobSpec) -> tuple[JobSpec | None, str]:
    """(the job as this account would run it, "") or (None, why not). No reason: the job did not ask for its GPUs."""
    gpu = [g for g in spec.gpu if (g in terms.gpus if terms.quota else g not in QUOTA_GPUS)]
    if not gpu and (spec.gpu or terms.quota):
        return None, ""
    if not terms.quota:
        return (spec if gpu == spec.gpu else JobSpec.stored({**spec.to_dict(), "gpu": gpu})), ""
    image = spec.image.split(":")[0]
    for bad, why in (
        (spec.hours > terms.max_hours, f"at most {terms.max_hours:g} hours, the job asks for {spec.hours:g}"),
        (spec.models, "no model cache there: leave `models` empty and download public models in the command"),
        (spec.checkpoint_dir and spec.checkpoint_store == "volume", "no volume there: use checkpoint_store: s3"),
        (spec.partial_outputs, "partial_outputs do not work there: use checkpoint_dir"),
        (spec.secrets, "Modal secrets do not exist there"),
        (spec.hf_repo, "hf_repo needs a Hugging Face token, and no lasting key goes there"),
        (image not in terms.images, f"image {image} does not work there; possible: {', '.join(sorted(terms.images))}"),
        (spec.cpu > terms.cpu, f"the machine has {terms.cpu:g} CPU cores, the job asks for {spec.cpu:g}"),
        (spec.memory_gib > terms.memory_gib, f"the machine has {terms.memory_gib:g} GiB RAM, the job asks for {spec.memory_gib:g}"),
        (NO_BF16.search(f"{spec.setup}\n{spec.command}"), "the T4 has no bf16 and no FlashAttention 2: use fp16"),
    ):
        if bad:
            return None, f"{gpu[0]}: {why}"
    return JobSpec.stored({**spec.to_dict(), "gpu": gpu}), ""


def quota_first(spec: JobSpec) -> bool:
    return bool(spec.gpu) and spec.gpu[0] in QUOTA_GPUS
