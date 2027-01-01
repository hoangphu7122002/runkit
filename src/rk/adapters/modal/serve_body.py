"""What runs inside the Modal container of an endpoint. Imported there by name, so: standard library only, and the
function stays at the top of the module. Its settings arrive as one environment variable."""
from __future__ import annotations

import json
import os
import subprocess

PORT = 8000


def serve() -> None:
    """Starts vLLM and returns; Modal sends requests on once the port answers."""
    s = json.loads(os.environ["RK_ENDPOINT"])
    cmd = ["vllm", "serve", s["model"], "--served-model-name", s["model"], "--host", "0.0.0.0", "--port", str(PORT), *s["args"]]
    print("rk:", " ".join(cmd), flush=True)
    subprocess.Popen(cmd)
