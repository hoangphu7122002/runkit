"""The web page on this machine: the real GatewayController over fakes, with a few jobs. No Modal, no AWS, no money.

    .venv/bin/python scripts/dev_web.py      then open http://127.0.0.1:8765  (API key: dev; PORT=... for another port)

Only for development: /?autologin stores the key for you. EMPTY=1 starts with no jobs, NO_KAGGLE=1 without the free GPU hours.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rk.adapters.aws.state_machine import compile_flow  # noqa: E402
from rk.adapters.composite.composite_sandbox_provider import CompositeSandboxProvider  # noqa: E402
from rk.adapters.memory.fake_flow_runner import FakeFlowRunner, FakePlaces  # noqa: E402
from rk.adapters.memory.fake_sandbox_provider import FakeHub, FakeSandboxProvider, ListNotifier  # noqa: E402
from rk.adapters.memory.memory_state_store import MemoryStateStore  # noqa: E402
from rk.apps.wiring.build import build_controller  # noqa: E402
from rk.apps.wiring.flows import read  # noqa: E402
from rk.core.flow.model.flow import parse  # noqa: E402
from rk.core.pool.model.sandbox import Quota  # noqa: E402
from rk.core.pool.rules.terms import Terms  # noqa: E402

PAGE = ROOT / "src/rk/apps/api/web/index.html"
KEY, PORT = "dev", int(os.environ.get("PORT", 8765))
# as the real server sends it: a page that breaks under it breaks here first
CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; font-src data:; img-src data:; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
MEASURE_S = 8                                        # a fake measure run ends after this long
SPEED = {"T4": .01, "L4": .02, "A10": .03, "L40S": .1}   # steps/s; other GPUs: 0.2


class Clock:
    shift = 0.0

    def __call__(self):
        return time.time() + self.shift


class FakeKaggle(FakeSandboxProvider):
    """Two free T4 that cost hours of a week, as docs/adr/0008 says."""
    def terms(self, account):
        return Terms(quota=True, gpus=frozenset({"KAGGLE-T4"}), max_hours=11, cpu=4, memory_gib=29, images=frozenset({"train-torch", "train-trl", "infer-embed"}))

    def quota(self, account):
        return Quota(30 - 2.6, 0, 30, time.time() + 2 * 86400)


class Files:
    def __init__(self):
        self.results, self.beats, self.logs, self.out = {}, {}, {}, {}

    def result(self, run): return self.results.get(run)
    def heartbeat(self, run): return self.beats.get(run)
    def log_tail(self, run, n=0): return self.logs.get(run, "")[-n:]
    def outputs(self, job): return self.out.get(job, [])


class FakeHost:
    def deploy(self, account, endpoint_id, spec): return "https://fake.test"
    def remove(self, account, endpoint_id): pass


def seed():
    clock, files = Clock(), Files()
    api = FakeSandboxProvider({"acct-a": 30, "acct-b": 22})
    free = FakeKaggle({"kaggle": 0})
    provider = api if os.environ.get("NO_KAGGLE") else CompositeSandboxProvider([api, free])
    store = MemoryStateStore()
    hub = FakeHub({"Qwen/Qwen3-4B": 8.1, "BAAI/bge-m3": 4.3})
    shared = read(ROOT / "flows")
    two = [[{"job": "$a", "name": "embed"}, {"function": "count", "with": {"items": "x"}}], [{"job": "$b", "name": "keywords"}]]
    shared["par-demo"] = parse({"name": "par-demo", "about": "Only here: branches", "params": {"a": {"type": "job"}, "b": {"type": "jobs"}},
                                "steps": [{"parallel": two}, {"job": "$a", "name": "fuse", "inputs": "$embed.jobs"}]})
    runner = FakeFlowRunner({n: json.loads(json.dumps(compile_flow(f))) for n, f in shared.items()})
    places = FakePlaces({"merge": lambda w: {"rows": 1200}, "metrics": lambda w: {"best": .41, "best_part": w["parts"][0]}})
    g = build_controller(provider, store, hub, ListNotifier(), files, clock, host=FakeHost(), flows={"flows": shared, "runner": runner, "places": places})
    runner.handle = g.fl.handle
    if os.environ.get("EMPTY"):
        return g, (api, free), files

    def submit(jid, **spec):
        status, body = g.handle("POST", "/jobs", {}, {"id": jid, "spec": {"command": "python train.py", **spec}})
        assert status == 200, body

    def end(jid, code=0, why=""):
        api.end(next(i for i, b in api.boxes.items() if b["name"] == f"{jid}-1"), why or ("failed" if code else "exited"), code)
        g.j.tick()

    clock.shift = -20 * 86400                        # older than 14 days: only with ?archived=1
    submit("first-try-0a0b0c", name="first-try", project="law-rag", gpu=["T4"])
    clock.shift += 1800
    end("first-try-0a0b0c")
    clock.shift += 2000
    g.j.tick()

    clock.shift = -5 * 3600
    submit("sft-baseline-1a2b3c", name="sft-baseline", project="clas", gpu=["L4"], hours=2, checkpoint_dir="ckpt", outputs=["out"])
    files.logs["sft-baseline-1a2b3c-1"] = "".join(f"step {i}/600 loss {2 - i / 400:.3f}  lr 2.0e-04\n" for i in range(1, 601)) + \
        "saved out/adapter\n[rk] 2 output files stored\n"
    files.out["sft-baseline-1a2b3c"] = [{"path": "out/adapter.safetensors", "bytes": 48_200_000}, {"path": "out/metrics.json", "bytes": 812}]
    clock.shift += 3000
    end("sft-baseline-1a2b3c")
    clock.shift += 2000
    g.j.tick()                                       # billed now

    clock.shift = -3 * 3600
    submit("eval-vllm-4d5e6f", name="eval-vllm <img src=x onerror=alert(1)>", project="clas", gpu=["L40S"], max_attempts=1,
           command="python eval.py --judge '<script>alert(1)</script>'", image="infer-vllm")
    files.logs["eval-vllm-4d5e6f-1"] = ("loading model\n<script>alert('log')</script> & <b>not bold</b>\n\x1b[31mTraceback\x1b[0m\n"
                                        "  10%|#   \r  40%|####    \rValueError: CUDA out of memory\n")
    end("eval-vllm-4d5e6f", 1)

    clock.shift = -9000                              # a dead process, a guard, and a log that is mostly one progress bar
    submit("ddp-hang-d4e5f6", name="ddp-hang", project="clas", gpu=["L4"], count=2, max_attempts=1, stall_minutes=20,
           command="torchrun --standalone \\\n  --nproc-per-node=$RK_GPUS train_ddp.py \\\n  --steps 60000", setup="pip install -r extra.txt",
           env={"WANDB_API_KEY": "secret-value"}, memory_gib=32)
    files.logs["ddp-hang-d4e5f6-1"] = "start at sample 0, 2 x NVIDIA L4, DDP\n" + "".join(
        f"\r {i // 600:3}%|{'█' * (i // 6000):<10}| {i}/60000 [00:{i % 60:02d}<02:21, 349.28it/s]" for i in range(0, 10817, 16)) + \
        "[rk] no progress for 20 minutes: stopping (stall_minutes)\nW1231 10:44:57 elastic/agent/server/api.py:753] Received 15 death signal\n[rk] exit 75 after 1300 s\n"
    files.results["ddp-hang-d4e5f6-1"] = {"gpu_peak_mb": 7290}
    clock.shift += 1300
    end("ddp-hang-d4e5f6", 75)

    submit("prep-e5f6a7", name="prep", project="law-rag", max_attempts=1, command="python prep.py")
    submit("train-after-f6a7b8", name="train-after", project="law-rag", gpu=["L4"], depends_on=["prep-e5f6a7"])
    files.logs["prep-e5f6a7-1"] = "reading\n[rank0]: FileNotFoundError: data/train.jsonl\n"
    clock.shift += 60
    end("prep-e5f6a7", 1)

    clock.shift = -2 * 3600
    submit("embed-corpus-7a8b9c", name="embed-corpus", project="law-rag", gpu=["A10"], image="infer-embed")
    g.handle("POST", "/jobs/embed-corpus-7a8b9c/stop")

    clock.shift = -1800
    submit("grpo-r3-aa11bb", name="grpo-r3", project="clas", gpu=["L40S", "A100-40GB"], hours=6, checkpoint_dir="ckpt", image="train-trl",
           command="python train_grpo.py --rounds 3", models=[], priority=5)
    files.beats["grpo-r3-aa11bb-1"] = {"started": clock() + 40, "gpu_util": 93, "gpu_peak_mb": 38_900, "progress": {"done": 340, "total": 1200, "rate": .19, "eta_s": 4520}}
    files.logs["grpo-r3-aa11bb-1"] = "".join(f"progress {i}/1200 reward {0.3 + i / 3000:.3f}\n" for i in range(10, 341, 10))

    clock.shift = -5400                              # two machines were lost, the third run goes on
    submit("sft-long-b1c2d3", name="sft-long", project="clas", gpu=["L4"], count=2, hours=3, checkpoint_dir="ckpt", outputs=["out"],
           command="torchrun --standalone --nproc-per-node=$RK_GPUS train_ddp.py")
    for n, why, later in ((1, "preempted", 1500), (2, "lost", 1200)):
        files.logs[f"sft-long-b1c2d3-{n}"] = f"[rk] attempt {n}\nprogress {n * 210}/900 loss {1.9 - n / 5:.2f}\n"
        clock.shift += later
        api.end(next(i for i, b in api.boxes.items() if b["name"] == f"sft-long-b1c2d3-{n}"), why, None)
        g.j.tick()
    files.beats["sft-long-b1c2d3-3"] = {"started": clock() + 30, "gpu_util": 71, "gpu_peak_mb": 14_100,
                                        "progress": {"done": 640, "total": 900, "rate": .16, "eta_s": 1625}}
    files.logs["sft-long-b1c2d3-3"] = ("[rk] checkpoint-420 restored\n[rk] WARNING: no progress for 15 minutes. With several GPUs one dead process leaves "
                                       "the others waiting at 100 % use\n") + "".join(f"progress {i}/900 loss {1.6 - i / 900:.3f}\n" for i in range(420, 641, 20))

    if not os.environ.get("NO_KAGGLE"):
        clock.shift = -1700                          # free hours, a hostile name, a log with every kind of terminal code
        submit("free-a7b8c9", name="Huấn luyện 数据 مرحبا \u202egnp.exe", project="a-project-with-a-very-long-name-that-never-ends", gpu=["KAGGLE-T4", "L4"], hours=3)
        submit("free-b8c9d0", name="tiny-lora", project="clas", gpu=["KAGGLE-T4"], hours=2, checkpoint_dir="ckpt")
        files.beats["free-b8c9d0-1"] = {"started": clock() + 300, "gpu_util": 88, "gpu_peak_mb": 11_800, "progress": {"done": 90, "total": 400, "rate": .1, "eta_s": 3100}}
        files.logs["free-a7b8c9-1"] = "\x1b]8;;http://x.test\x07link\x1b]8;;\x07 \x1b(B\x1b[1mbold\x1b[0m\x1b[2K up\nloss 0.5\x08\x08\x080.4\n"

    clock.shift = -1500
    submit("embed-all-c3d4e5", name="embed-all", project="law-rag", gpu=["L4"], hours=.75, image="infer-embed", command="python embed.py --all")
    files.beats["embed-all-c3d4e5-1"] = {"started": clock() + 20, "gpu_util": 98, "gpu_peak_mb": 9_300,
                                         "progress": {"done": 210_000, "total": 900_000, "rate": 140., "eta_s": 4920}}   # longer than its time limit
    files.logs["embed-all-c3d4e5-1"] = "embedding 210000/900000\n"

    clock.shift = -600
    submit("merge-eval-ee33ff", name="merge-and-eval", project="clas", gpu=["L4"], depends_on=["grpo-r3-aa11bb"])
    clock.shift = 0
    g.j.tick()

    for jid, model in (("grpo-r3-aa11bb", "Qwen/Qwen3-4B"), ("embed-all-c3d4e5", "BAAI/bge-m3"), ("sft-long-b1c2d3", "Qwen/Qwen3-4B")):
        r, v = store.get(f"jobs/{jid}")              # listed afterwards: a fake download would keep the job waiting
        store.put(f"jobs/{jid}", {**r, "spec": {**r["spec"], "models": [model]}}, v)
    for account, models in (("acct-a", {"Qwen/Qwen3-4B": (8.1, ["grpo-r3-aa11bb-1"], True), "BAAI/bge-m3": (4.3, [], False)}),
                            ("acct-b", {"Qwen/Qwen3-4B": (8.1, [], False)})):
        store.put(f"cache/{account}", {"models": {m: {"state": "ready", "gb": gb, "used_by": used, "pinned": pin, "last_used": clock() - 900}
                                                  for m, (gb, used, pin) in models.items()}}, None)
    for model, kind in (("Qwen/Qwen3-4B", "chat"), ("BAAI/bge-m3", "embed")):
        g.handle("POST", "/endpoints", {}, {"spec": {"model": model, "kind": kind}})
    g.handle("POST", "/keys", {}, {"app": "chatbot"})
    today = time.strftime("%Y-%m-%d", time.gmtime())
    store.put(f"usage/{today}/qwen-qwen3-4b", {"requests": 41, "errors": 1, "awake_s": 2400, "until": time.time() + 200, "tokens_out": 18_400, "woke": 5, "answered": 9,
                                                 "first_s": [.31, .28, .4, .35, 1.9], "tokens_s": [38.2, 41.5], "start_s": [150.2]}, None)
    job = {"name": "embed", "command": "python embed.py", "project": "reteco", "image": "infer-embed", "hours": .2, "cpu": .5, "memory_gib": 1}

    def turn(name="", code=0, n=3):
        for box in [i for i, b in api.boxes.items() if name and b["name"].startswith(name) and b["status"].state != "done"]:
            api.end(box, "failed" if code else "exited", code)
        for _ in range(n):
            runner.step()
            g.handle("POST", "/tick")
        runner.step()
    clock.shift = -900
    g.fl.start("evaluate", {"jobs": [job, {**job, "name": "other"}], "key": "ndcg", "at_least": .5}, "eval-low", "reteco"); turn()
    turn("eval-low-run")
    g.fl.start("evaluate", {"jobs": [job] * 12, "key": "ndcg"}, "eval-broken", "clas"); turn()
    turn("eval-broken-run-3-", 1); turn("eval-broken-run")
    g.fl.start("submit", {"jobs": [job] * 3, "pack": job}, "submit-dev", "reteco"); turn()
    turn("submit-dev-tracks"); turn("submit-dev-package")
    g.fl.start("evaluate", {"jobs": [job] * 5, "key": "ndcg"}, "eval-now", "reteco"); turn()
    turn("eval-now-run-0-"); turn("eval-now-run-1-")
    g.fl.start("par-demo", {"a": job, "b": [job] * 4}, "two-branches", "reteco"); turn()
    turn("two-branches-keywords")
    clock.shift = 0
    return g, (api, free), files


G, APIS, FILES = seed()
LOCK = threading.Lock()


def advance():
    """Measure runs finish on their own, so that "Measure cost" ends with a table. On the real service the tick does this."""
    ended = False
    for api, sid, box in [(a, i, b) for a in APIS for i, b in a.boxes.items()]:
        run = box["name"]
        if not run.startswith("measure-") or box["status"].state == "done":
            continue
        born = box.setdefault("born", time.time())
        if time.time() - born >= MEASURE_S:
            spec = json.loads(box["request"].env["RK_SPEC"])
            gpu, n = spec["gpu"][0], spec["count"]
            FILES.results[run] = {"reason": "measured", "exit_code": 0, "gpu_peak_mb": 14200, "gpu_util_avg": 87,
                                  "progress": {"rate": SPEED.get(gpu, .2) * (1 + .8 * (n - 1)), "total": 1000, "before_s": 100}}
            api.end(sid)
            ended = True
    if ended:
        G.j.tick()


class Handler(BaseHTTPRequestHandler):
    def send(self, status, data, kind="application/json"):
        raw = data.encode() if isinstance(data, str) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def route(self, method):
        url = urlsplit(self.path)
        if url.path.startswith("/auth/"):        # GOOGLE=1 shows the button; nobody can sign in here
            return self.send(200, {"google": bool(os.environ.get("GOOGLE")), "email": None})
        query = dict(parse_qsl(url.query, keep_blank_values=True))
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if method == "GET" and url.path == "/":
            page = PAGE.read_text()
            if "autologin" in query:
                page = page.replace("<script>", f"<script>localStorage.setItem('rk_key','{KEY}')</script>\n<script>", 1)
            return self.send(200, page, "text/html")
        if url.path == "/health":
            return self.send(200, {"ok": True})
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self.send(401, {"error": "bad or missing API key"})
        try:
            body = json.loads(raw or "{}")
        except json.JSONDecodeError:
            return self.send(400, {"error": "the body is not JSON"})
        with LOCK:
            advance()
            status, data = G.handle(method, url.path, query, body)
        self.send(status, data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"http://127.0.0.1:{PORT}   API key: {KEY}", flush=True)
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
