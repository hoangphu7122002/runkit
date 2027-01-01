from __future__ import annotations

import fnmatch
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from ...core.cache.ports.model_hub import ModelHubDown

SKIP = ["*.gguf", "original/*", "*.onnx", "onnx/*", "*.msgpack", "*.h5"]      # same list as the worker's download


class HfModelHub:
    def __init__(self, token: str | None = None):
        self.token = token or os.environ.get("HF_TOKEN")

    def search(self, text, n=8):
        """Names of models, most downloaded first. Nothing found and no answer look the same: these are only suggestions."""
        q = urllib.parse.urlencode({"search": text, "limit": n, "sort": "downloads", "direction": -1})
        req = urllib.request.Request(f"https://huggingface.co/api/models?{q}")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            return [m["id"] for m in json.load(urllib.request.urlopen(req, timeout=5)) if "/" in m.get("id", "")]
        except (OSError, ValueError):
            return []

    def size_gb(self, model):
        req = urllib.request.Request(f"https://huggingface.co/api/models/{model}/tree/main?recursive=true")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            files = json.load(urllib.request.urlopen(req, timeout=20))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                raise KeyError(model) from None
            raise ModelHubDown(f"Hugging Face answered {e.code}") from None
        except OSError as e:
            raise ModelHubDown(f"Hugging Face does not answer: {type(e).__name__}") from None
        return sum(f.get("size", 0) for f in files if not any(fnmatch.fnmatch(f["path"], p) for p in SKIP)) / 1e9
