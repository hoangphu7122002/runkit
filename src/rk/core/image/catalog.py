"""One entry per framework. Top-level versions are pinned; `rk image publish` records the full freeze.

A change of an entry needs a new tag: a finished job must stay repeatable.
"""
PY = "3.12"
APT = ["git", "curl", "build-essential"]
COMMON = ["boto3", "huggingface_hub", "hf_transfer", "pyyaml", "numpy"]

IMAGES: dict[str, dict] = {}


def image(name: str, tag: str, pip: list[str], check: str, env: dict | None = None) -> None:
    IMAGES[name] = {"tag": tag, "pip": COMMON + pip, "check": check,
                    "env": {"HF_HUB_ENABLE_HF_TRANSFER": "1", "HF_HOME": "/cache/hf", "PYTHONUNBUFFERED": "1", **(env or {})}}


TORCH_OK = "python -c \"import torch,transformers;assert torch.version.cuda;print(torch.__version__,torch.version.cuda,transformers.__version__)\""

# transformers 4 on purpose: clas-steering needs <5, and embedders with remote code are written for 4
image("train-torch", "v1", ["torch==2.14.0", "transformers>=4.57,<5", "accelerate", "datasets", "safetensors"], TORCH_OK)
image("train-trl", "v1", ["torch==2.14.0", "trl==1.21.0", "transformers==5.27.1", "peft==0.22.0", "accelerate==1.16.0",
                          "datasets==5.2.0", "bitsandbytes==0.51.0"],
      TORCH_OK + " && python -c 'from trl import SFTTrainer, DPOTrainer, GRPOTrainer; import peft, bitsandbytes'")
image("infer-embed", "v1", ["torch==2.14.0", "sentence-transformers>=5.1,<6", "transformers>=4.57,<5", "einops"],
      TORCH_OK + " && python -c 'import sentence_transformers as s; print(s.__version__)'")
image("infer-vllm", "v1", ["vllm==0.36.0"], "python -c 'import vllm; print(vllm.__version__)'")
# the judge of clas-steering: same pin as the official requirements.txt of the task
# transformers 5 removed a tokenizer attribute this vLLM reads: v1 built fine and failed on the first model
image("infer-vllm-0101", "v2", ["vllm==0.10.1", "transformers>=4.55,<5"], "python -c 'import vllm, transformers; assert transformers.__version__[0] == \"4\"; print(vllm.__version__)'")
