"""Runs inside a sandbox. One file, stdlib + boto3 only: it is passed as `python -c`.

run : code from S3 -> latest checkpoint -> command -> checkpoints, log, heartbeat, result back to S3
warm: delete evicted models, then download one, on a CPU machine
Everything it must not lose is on S3 (or on the checkpoint volume); the disk is scratch.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
import traceback
from pathlib import Path

BIG = 5 * 1024**3
KEEP = 2
SMALL = 1_000_000            # bytes; smaller entries are always kept


def now():
    return round(time.time(), 1)


class S3:
    def __init__(self, bucket, prefix, client=None):
        if client is None:
            import boto3
            client = boto3.client("s3")
        self.c, self.b, self.p = client, bucket, prefix

    def _again(self, fn):
        """A finished run is worth more than one try."""
        for wait in (2, 8, 20):
            try:
                return fn()
            except Exception as e:
                print(f"[rk] S3: {type(e).__name__}, again in {wait} s", flush=True)
                time.sleep(wait)
        return fn()

    def put(self, key, data):
        self.c.put_object(Bucket=self.b, Key=self.p + key, Body=data if isinstance(data, bytes) else json.dumps(data).encode())

    def get(self, key):
        try:
            return self.c.get_object(Bucket=self.b, Key=self.p + key)["Body"].read()
        except self.c.exceptions.NoSuchKey:
            return None

    def up(self, path, key):
        self._again(lambda: self.c.upload_file(str(path), self.b, self.p + key))

    def down(self, key, path, absolute=False):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.c.download_file(self.b, key if absolute else self.p + key, str(path))

    def ls(self, prefix):
        """Keys under an absolute prefix, relative to it."""
        pages = self.c.get_paginator("list_objects_v2").paginate(Bucket=self.b, Prefix=prefix)
        return [o["Key"][len(prefix):] for page in pages for o in page.get("Contents", [])]

    def rm(self, prefix):
        for page in self.c.get_paginator("list_objects_v2").paginate(Bucket=self.b, Prefix=self.p + prefix):
            for o in page.get("Contents", []):
                self.c.delete_object(Bucket=self.b, Key=o["Key"])


def files_of(path):
    return [path] if path.is_file() else sorted(f for f in path.rglob("*") if f.is_file())


def signature(path):
    out = []
    for f in files_of(path):
        try:
            s = f.stat()
        except FileNotFoundError:
            return None
        out.append((str(f.relative_to(path.parent)), s.st_size, s.st_mtime_ns))
    return tuple(out)


def complete(p: Path) -> bool:
    """Folders of known writers carry a file that is written last: Hugging Face Trainer and torch.distributed.checkpoint.
    With several ranks a save can pause long enough to look finished."""
    if p.is_dir() and re.fullmatch(r"checkpoint-\d+", p.name):
        return (p / "trainer_state.json").exists()
    if p.is_dir() and next(p.rglob("*.distcp"), None):
        return next(p.rglob(".metadata"), None) is not None
    return True


class Checkpoints:
    """Every entry of the folder (a file or a sub-folder) that stopped changing is uploaded under a new prefix;
    `ckpt/latest.json` moves only after all of its files are there. A half-written checkpoint is never visible."""

    def __init__(self, s3, folder, attempt):
        self.s3, self.dir, self.attempt = s3, Path(folder), attempt
        self.seen, self.done, self.lock = {}, {}, threading.Lock()
        self.latest = json.loads(s3.get("ckpt/latest.json") or b'{"entries": []}')

    def restore(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        for e in self.latest["entries"]:
            for f in e["files"]:
                self.s3.down(f"{e['prefix']}/{f}", self.dir / f)
            p = self.dir / e["name"]
            if p.exists():
                self.done[e["name"]] = signature(p)
        return [e["name"] for e in self.latest["entries"]]

    def sync(self, final=False):
        with self.lock:
            for p in sorted(self.dir.iterdir(), key=lambda p: p.stat().st_mtime) if self.dir.exists() else []:
                if p.name.startswith((".", "tmp")) or p.name.endswith((".tmp", ".part")):
                    continue
                if not complete(p):
                    continue
                sig = signature(p)
                if not sig or sig == self.done.get(p.name):
                    continue
                if not final and self.seen.get(p.name) != sig:
                    self.seen[p.name] = sig         # look again next time: still being written?
                    continue
                self._upload(p, sig)

    def _upload(self, p, sig):
        size = sum(s for _, s, _ in sig)
        if size > BIG:
            print(f"[rk] checkpoint {p.name} is {size / 1e9:.1f} GB, over the S3 limit: NOT saved. "
                  "Set checkpoint_store: volume", flush=True)
            self.done[p.name] = sig
            return
        # Copy first: a checkpoint that is overwritten more often than it uploads would never get through
        stage = self.dir.parent / f".rk-stage-{self.dir.name}"
        shutil.rmtree(stage, ignore_errors=True)
        for rel, _, _ in sig:
            (stage / rel).parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copyfile(self.dir / rel, stage / rel)
            except FileNotFoundError:
                return
        if signature(p) != sig:                     # changed while copying: not a consistent copy
            return
        prefix = f"ckpt/a{self.attempt}-{p.name}-{int(time.time() * 1000)}"
        for rel, _, _ in sig:
            self.s3.up(stage / rel, f"{prefix}/{rel}")
        shutil.rmtree(stage, ignore_errors=True)
        entry = {"name": p.name, "prefix": prefix, "files": [r for r, _, _ in sig], "bytes": size, "at": now()}
        old = self.latest["entries"]
        rest = [e for e in old if e["name"] != p.name]
        big = [e["name"] for e in rest if e["bytes"] >= SMALL]      # a pointer file or a log folder pushes no checkpoint out
        drop = set(big[:max(len(big) - (KEEP - 1), 0)]) if size >= SMALL else set()
        small = [e["name"] for e in rest if e["bytes"] < SMALL]
        drop |= set(small[:max(len(small) - 20, 0)])
        keep = [e for e in rest if e["name"] not in drop] + [entry]
        self.latest = {"attempt": self.attempt, "entries": keep}
        self.s3.put("ckpt/latest.json", self.latest)
        self.done[p.name] = sig
        for e in old:
            if e["prefix"] not in {k["prefix"] for k in keep}:
                self.s3.rm(e["prefix"] + "/")
        print(f"[rk] checkpoint {p.name} saved ({size / 1e6:.1f} MB)", flush=True)


LINES = {".jsonl", ".csv", ".tsv", ".txt"}


class Partial:
    """Results of long inference, saved while they grow and put back at the next start. The command skips what is there."""

    def __init__(self, s3, code, paths):
        self.s3, self.code, self.paths, self.seen, self.done = s3, Path(code), paths, {}, {}

    def restore(self):
        pre = self.s3.p + "ckpt/partial/"
        names = self.s3.ls(pre)
        for f in names:
            self.s3.down(pre + f, self.code / f, absolute=True)
        return len(names)

    def sync(self, final=False):
        for f in (f for p in self.paths if (self.code / p).exists() for f in files_of(self.code / p)):
            if f.name.startswith(".") or f.suffix in (".tmp", ".part"):
                continue
            rel, sig = f.relative_to(self.code).as_posix(), signature(f)
            if not sig or sig == self.done.get(rel):
                continue
            if f.suffix in LINES:                   # still growing: whole lines only
                data = f.read_bytes()
                if b"\n" in data:
                    self.s3.put(f"ckpt/partial/{rel}", data[:data.rfind(b"\n") + 1])
            elif final or self.seen.get(rel) == sig:
                self.s3.up(f, f"ckpt/partial/{rel}")
            else:
                self.seen[rel] = sig                # maybe half written: look again
                continue
            self.done[rel] = sig


def gpu_now():
    """(max use %, total used MB, use % of each card) or None without a GPU."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout
        rows = [[float(x) for x in ln.split(",")] for ln in out.strip().splitlines()]
        return (max(r[0] for r in rows), sum(r[1] for r in rows), [r[0] for r in rows]) if rows else None
    except Exception:
        return None


BAR = re.compile(rb"(?:progress|step|\|)\s*(\d+)/(\d+)")


class Progress:
    """Speed of the biggest progress bar in the output (tqdm, HF Trainer, vLLM) or of lines `progress 30/600`."""

    def __init__(self):
        self.t0, self.total, self.first, self.last, self.tail = time.time(), 0, None, None, b""

    def feed(self, chunk):
        data, now_ = self.tail + chunk, time.time()
        for m in BAR.finditer(data):
            done, total = int(m[1]), int(m[2])
            if total < 2 or done > total or total < self.total:
                continue
            if total > self.total or self.last and done < self.last[1]:
                self.total, self.first, self.last = total, None, None
            if self.first is None and done > 0:
                self.first = (now_, done)               # the first step also compiles and warms up: not in the speed
            self.last = (now_, done)
        self.tail = data[-40:] if not data.endswith(b"\n") else b""

    def seconds(self):
        return self.last[0] - self.first[0] if self.first and self.last else 0.0

    def view(self):
        if not self.first or self.last[1] <= self.first[1] or not self.seconds():
            return {"done": self.last[1], "total": self.total} if self.last else None
        rate = (self.last[1] - self.first[1]) / self.seconds()
        return {"done": self.last[1], "total": self.total, "rate": round(rate, 5),
                "before_s": round(max(self.first[0] - self.t0 - self.first[1] / rate, 0), 1),
                "eta_s": round((self.total - self.last[1]) / rate)}


def run(env=os.environ, s3=None, root="/work", tick=5.0):
    """An error of ours (code bundle missing, upload refused) must still leave a log and a result."""
    rid = env["RK_RUN"]
    s3 = s3 or S3(env["RK_BUCKET"], f"pool/jobs/{rid.rsplit('-', 1)[0]}/")
    try:
        return _run(env, s3, root, tick)
    except Exception as e:
        text = f"\n[rk] the worker failed: {type(e).__name__}: {str(e)[:500]}\n"
        print(text + traceback.format_exc(), flush=True)
        log, attempt = Path(root) / "run.log", rid.rsplit("-", 1)[1]
        s3.put(f"attempt-{attempt}/run.log", (log.read_bytes()[-20_000_000:] if log.exists() else b"") + text.encode())
        s3.put(f"attempt-{attempt}/result.json", {"run": rid, "phase": "done", "exit_code": 70, "reason": "worker_error", "at": now()})
        return 70


def _run(env, s3, root, tick):
    spec, rid = json.loads(env["RK_SPEC"]), env["RK_RUN"]
    job, attempt = rid.rsplit("-", 1)
    code = Path(root) / "code"
    code.mkdir(parents=True, exist_ok=True)
    t0, log_path = time.time(), Path(root) / "run.log"
    state = {"run": rid, "started": now(), "phase": "code", "gpu_peak_mb": 0}
    log, fresh = open(log_path, "ab", buffering=0), [True]

    def say(text):
        line = f"[rk] {text}\n".encode()
        if not fresh[0]:            # a progress bar is waiting at the end of the line
            line = b"\n" + line
        fresh[0] = True
        log.write(line)
        sys.stdout.buffer.write(line)
        sys.stdout.flush()

    def beat():
        state["progress"] = bar.view()
        s3.put(f"attempt-{attempt}/heartbeat.json", {**state, "at": now()})

    def push_log():
        data = log_path.read_bytes()
        s3.put(f"attempt-{attempt}/run.log", data if len(data) < 20_000_000 else b"[rk] log cut to the last 20 MB\n" + data[-20_000_000:])

    bar = Progress()
    beat()
    if spec.get("bundle"):
        s3.down(spec["bundle"], Path(root) / "code.tgz", absolute=True)
        with tarfile.open(Path(root) / "code.tgz") as t:
            t.extractall(code, filter="data")
    for dep in spec.get("inputs_from") or []:
        src = f"pool/jobs/{dep}/out/"
        got = s3.ls(src)
        for f in got:
            s3.down(src + f, code / f, absolute=True)
        say(f"{len(got)} input files from {dep}")
    ck, cdir = None, spec.get("checkpoint_dir")
    if cdir and spec.get("checkpoint_store") == "volume":
        keep, link = Path(env.get("RK_CKPT_ROOT", "/ckpt")) / job, code / cdir
        keep.mkdir(parents=True, exist_ok=True)
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_dir() and not link.is_symlink():
            shutil.rmtree(link)
        if not link.is_symlink():
            link.symlink_to(keep, target_is_directory=True)
        say(f"checkpoints on the volume: {sorted(p.name for p in keep.iterdir()) or 'none yet'}")
    elif cdir:
        ck = Checkpoints(s3, code / cdir, attempt)
        got = ck.restore()
        say(f"restored checkpoints: {got}" if got else "no checkpoint yet, starts from zero")

    part = Partial(s3, code, spec["partial_outputs"]) if spec.get("partial_outputs") else None
    if part:
        say(f"partial outputs: {part.restore()} files put back")

    child_env = {**env, "RK_JOB": job, "RK_ATTEMPT": attempt, "RK_GPUS": str(int(spec.get("count") or 1) if spec.get("gpu") else 0), "PYTHONPATH": f"{code}:{env.get('PYTHONPATH', '')}"}
    state["phase"] = "running"
    line = "set -eo pipefail; " + (spec["setup"] + "\n" if spec.get("setup") else "") + spec["command"]
    p = subprocess.Popen(["bash", "-c", line], cwd=code, env=child_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         start_new_session=True)
    why = {}

    def kill(reason, wait=8):
        why.setdefault("reason", reason)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(p.pid, sig)
                p.wait(wait)
                return
            except ProcessLookupError:
                return
            except subprocess.TimeoutExpired:
                continue

    if threading.current_thread() is threading.main_thread():
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda *_: threading.Thread(target=kill, args=("terminated",), daemon=True).start())

    def tee():
        for chunk in iter(lambda: p.stdout.read1(65536), b""):
            log.write(chunk)
            fresh[0] = chunk.endswith(b"\n")
            bar.feed(chunk)
            sys.stdout.buffer.write(chunk)
            sys.stdout.flush()

    stop, idle_since, uses, cards, warned = threading.Event(), [time.time()], [], {}, set()
    measure = float(spec.get("measure_seconds") or 0)

    def side():
        last = {"log": 0.0, "beat": 0.0, "ckpt": 0.0, "gpu": 0.0}

        def due(k, every):
            if time.time() - last[k] >= every * tick / 5:
                last[k] = time.time()
                return True
        while not stop.wait(tick / 5):
            try:
                if spec.get("gpu") and due("gpu", 10):
                    g = gpu_now()
                    if g:
                        state["gpu_util"], state["gpu_peak_mb"] = g[0], max(state["gpu_peak_mb"], g[1])
                        uses.append(g[0])
                        for i, u in enumerate(g[2]):
                            cards[i] = max(cards.get(i, 0), u)
                        unused = [i for i, u in cards.items() if u == 0]
                        if unused and len(cards) > 1 and max(cards.values()) > 0 and len(uses) >= 18 and "cards" not in warned:
                            warned.add("cards")
                            say(f"WARNING: GPU {unused} of {len(cards)} did nothing for 3 minutes and you pay for all of them. "
                                "Start one process per GPU: torchrun --standalone --nproc-per-node=$RK_GPUS train.py")
                        if g[0] > 0:
                            idle_since[0] = time.time()
                        limit = float(spec.get("idle_minutes") or 0) * 60
                        if limit and time.time() - idle_since[0] > limit:
                            say(f"the GPU was idle for {limit / 60:.0f} minutes: stopping (idle_minutes: 0 turns this off)")
                            kill("idle_gpu")
                if measure and "reason" not in why:
                    v = bar.view() or {}
                    if v.get("rate") and bar.seconds() >= measure and bar.last[1] - bar.first[1] >= 3:
                        kill("measured")
                    elif time.time() - bar.t0 > measure + 900:
                        kill("no_progress")
                still = (time.time() - bar.last[0]) / 60 if bar.last and bar.last[1] < bar.total else 0
                stall = float(spec.get("stall_minutes") or 0)
                if stall and still > stall:
                    say(f"no progress for {stall:.0f} minutes: stopping (stall_minutes)")
                    kill("stalled")
                elif still > 15 and "stall" not in warned:
                    warned.add("stall")
                    say("WARNING: no progress for 15 minutes. With several GPUs one dead process leaves the others waiting at 100 % use")
                if due("log", 15):
                    push_log()
                if due("beat", 60):
                    beat()
            except Exception as e:          # S3 hiccup: the job matters more; try again next round
                print(f"[rk] side task: {type(e).__name__}: {str(e)[:200]}", flush=True)

    def save_partial():
        while part and not stop.wait(tick * 12):
            try:
                part.sync()
            except Exception as e:
                print(f"[rk] partial outputs: {type(e).__name__}: {str(e)[:200]}", flush=True)

    def save():                             # its own thread: a long upload must not silence the log and the heartbeat
        while ck and not stop.wait(tick):
            try:
                ck.sync()
            except Exception as e:
                print(f"[rk] checkpoint upload: {type(e).__name__}: {str(e)[:200]}", flush=True)

    threads = [threading.Thread(target=f, daemon=True) for f in (tee, side, save, save_partial)]
    [t.start() for t in threads]
    exit_code = p.wait()
    threads[0].join(10)
    stop.set()
    threads[1].join(60)
    threads[2].join(600)
    threads[3].join(120)
    if part:                                # also after a failure: what is done stays done
        try:
            part.sync(final=True)
        except Exception as e:
            say(f"WARNING: the last partial outputs were not saved: {type(e).__name__}: {str(e)[:200]}")
    if exit_code < 0:
        exit_code = 128 - exit_code
    if why.get("reason") in ("idle_gpu", "stalled"):
        exit_code = 75
    if why.get("reason") in ("measured", "no_progress"):
        exit_code = 0
    state["gpu_util_avg"] = round(sum(uses) / len(uses)) if uses else None
    if len(cards) > 1:
        state["gpu_util_cards"] = [cards[i] for i in sorted(cards)]
    state["progress"] = bar.view()
    if ck and (exit_code == 0 or why.get("reason") == "terminated"):
        try:
            ck.sync(final=exit_code == 0)
        except Exception as e:      # the outputs still matter
            say(f"WARNING: the last checkpoint was not saved: {type(e).__name__}: {str(e)[:200]}")
    if exit_code == 0 and not measure:
        state["outputs"] = push_outputs(s3, code, spec, say)
    result = {**state, "phase": "done", "exit_code": exit_code, "reason": why.get("reason", ""), "seconds": round(time.time() - t0)}
    say(f"exit {exit_code} after {result['seconds']} s, GPU memory peak {result['gpu_peak_mb']:.0f} MB")
    push_log()
    s3.put(f"attempt-{attempt}/result.json", {**result, "at": now()})
    return exit_code


def push_outputs(s3, code, spec, say):
    n = size = 0
    for o in spec.get("outputs") or []:
        base = code / o
        if not base.exists():
            say(f"output {o} was not written")
            continue
        pushed = bool(spec.get("hf_repo")) and to_hub(spec["hf_repo"], base, o, say)
        for f in files_of(base):
            if not pushed or f.stat().st_size < 50_000_000:
                s3.up(f, f"out/{f.relative_to(code).as_posix()}")
            n, size = n + 1, size + f.stat().st_size
    say(f"outputs: {n} files, {size / 1e6:.1f} MB")
    return {"files": n, "bytes": size}


def to_hub(repo, base, name, say):
    """False: it did not work, the files go to S3 whatever their size."""
    for wait in (5, 30, 0):
        try:
            from huggingface_hub import HfApi
            api = HfApi()
            api.create_repo(repo, private=True, exist_ok=True)
            (api.upload_folder if base.is_dir() else api.upload_file)(
                repo_id=repo, path_in_repo=name.strip("/"), **({"folder_path": base} if base.is_dir() else {"path_or_fileobj": base}))
            say(f"{name} pushed to Hugging Face {repo}")
            return True
        except Exception as e:
            say(f"WARNING: no push to Hugging Face {repo}: {type(e).__name__}: {str(e)[:200]}")
            time.sleep(wait)
    return False


def warm(env=os.environ):
    todo = json.loads(env["RK_WARM"])
    from huggingface_hub import snapshot_download
    hub = Path(env.get("HF_HOME", "/cache/hf")) / "hub"
    for m in todo["delete"]:
        shutil.rmtree(hub / ("models--" + m.replace("/", "--")), ignore_errors=True)
        print("[rk] evicted", m, flush=True)
    t = time.time()
    path = snapshot_download(todo["get"], ignore_patterns=["*.gguf", "original/*", "*.onnx", "onnx/*", "*.msgpack", "*.h5"], max_workers=16)
    size = sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file())
    os.sync()
    print(f"[rk] {todo['get']}: {size / 1e9:.2f} GB in {time.time() - t:.0f} s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(warm() if sys.argv[-1] == "warm" else run())
