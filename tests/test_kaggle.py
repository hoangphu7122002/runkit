"""Kaggle as a second provider: the real adapter over a fake Kaggle API, a fake S3 behind real presigned links."""
import json
import re
import threading
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_jobs import GRACE, Clock, Died, DyingStore, World, spec

from rk.adapters.aws.s3_run_access import S3RunAccess
from rk.adapters.composite.composite_sandbox_provider import CompositeSandboxProvider
from rk.adapters.kaggle import kernel_main
from rk.adapters.kaggle.kaggle_api import NoAnswer
from rk.adapters.kaggle.kaggle_sandbox_provider import KERNEL, KaggleSandboxProvider, install_line
from rk.adapters.memory.fake_sandbox_provider import FakeSandboxProvider
from rk.adapters.memory.memory_state_store import MemoryStateStore
from rk.apps.wiring.build import WORKER
from rk.core.pool.model.sandbox import AccountDown, NoCapacity

T4 = "KAGGLE-T4"


class FakeKaggle:
    """Answers as the live API did on 2026-12-31."""
    user = "somebody"

    def __init__(self, used_h=0.0):
        self.k, self.used, self.pushes, self.bodies, self.refuse, self.after = {}, used_h, [], [], [], []
        self.down = False

    def live(self): return [s for s, k in self.k.items() if k["v"] and k["status"] in ("QUEUED", "RUNNING")]

    def call(self, method, **b):
        if self.down: raise NoAnswer("cut")
        return getattr(self, method)(b)

    def GetAcceleratorQuotaStatistics(self, b):
        return 200, {"quotaRefreshTime": "2027-01-02T00:00:00Z", "gpuQuota": {"timeUsed": f"{self.used * 3600:.0f}s", "timeReserved": "0s", "totalTimeAllowed": "108000s"}}

    def SaveKernel(self, b):
        slug = b["slug"].split("/")[1]; assert b["newTitle"] == slug and b["isPrivate"] is True and 5 <= len(slug) <= 50
        if self.refuse:
            self.k.setdefault(slug, {"v": None, "status": None}); return 200, {"error": self.refuse.pop(0)}
        k = self.k.setdefault(slug, {"v": None, "status": None})
        k["v"], k["status"] = (k["v"] or 0) + 1, "QUEUED"; self.pushes.append(slug); self.bodies.append(b)
        if self.after: raise self.after.pop(0)
        return 200, {"versionNumber": k["v"], "kernelId": 1}

    def _no(self): return 403, {"error": {"code": 403, "message": "Permission 'kernels.get' was denied"}}
    def GetKernel(self, b):
        k = self.k.get(b["kernelSlug"]); return (200, {"metadata": {"currentVersionNumber": k["v"]} if k["v"] else {}}) if k else self._no()
    def GetKernelSessionStatus(self, b):
        k = self.k.get(b["kernelSlug"])
        if not k: return self._no()
        if not k["v"]: return 404, {"error": {"message": "No runs found for this kernel."}}
        return 200, {} if k["status"] == "QUEUED" else {"status": k["status"]}
    def ListKernels(self, b): return 200, {"kernels": [{"ref": f"{self.user}/{s}"} for s in reversed(self.k)]} if self.k else {}
    def DeleteKernel(self, b): return (200, {}) if self.k.pop(b["kernelSlug"], None) else self._no()


class Access:
    def __init__(self): self.grants, self.tidied, self.s3 = [], [], None
    def grant(self, run, body, reads, folders, seconds): self.grants.append((run, body, reads, folders, seconds)); return "https://bucket/link?sig=1"
    def tidy(self, run): self.tidied.append(run)


class Files:
    def __init__(self): self.r, self.beat = {}, set()
    def result(self, run): return self.r.get(run)
    def heartbeat(self, run): return {"at": 1} if run in self.beat else None


class K(World):
    def __init__(self, credit=None, api=None, clock=None, store=None, kaggle=None, used_h=0.0):
        clock = clock or Clock()
        self.modal = FakeSandboxProvider(credit or {"a": 100}) if api is None else api.by_account["a"]
        if api is None:
            self.kg, self.access, self.files = kaggle or FakeKaggle(used_h), Access(), Files()
            self.kp = KaggleSandboxProvider(self.kg, self.access, self.files, "me", clock)
            api = CompositeSandboxProvider([self.modal, self.kp])
        super().__init__(api=api, clock=clock, store=store)
    def slug(self, run): return self.kp.prefix + run
    def end(self, run, status="COMPLETE", **result):
        if result: self.files.r[run] = result
        self.kg.k[self.slug(run)]["status"] = status; self.jobs.tick()
    def kholds(self): return (self.store.get("accounts/kaggle")[0] or {}).get("holds", {})


# --- choosing ---
def test_only_a_job_that_asks_goes_to_kaggle():
    w = K(); w.go("x"); w.go("y", gpu=[]); assert not w.kg.pushes and w.where("x") == w.where("y") == "a"
    w.go("z", gpu=[T4]); assert w.where("z") == "kaggle" and w.st("z") == "running" and w.kg.pushes == [w.slug("z-1")]
    assert w.kholds()["z-1"]["hours"] == 3 and w.kholds()["z-1"]["usd"] == 0

def test_modal_jobs_do_not_wait_for_a_silent_kaggle():
    w = K(); w.kg.down = True; w.go("x"); assert w.st("x") == "running"
    w.go("y", gpu=[T4]); assert w.st("y") == "queued"
    w.go("z", gpu=[T4, "L4"]); assert w.where("z") == "a" and w.pool.capacity()["quota"]["hours_left"] == 0

def test_the_order_of_the_list_decides():
    w = K(); w.go("x", gpu=["L4", T4]); assert w.where("x") == "a" and w.modal.boxes["sb-1"]["request"].gpu == ["L4"]
    w.go("y", gpu=[T4, "L4"]); assert w.where("y") == "kaggle"
    w.modal.credit["a"] = 0; w.go("z", gpu=["L4", T4]); assert w.where("z") == "kaggle"

@pytest.mark.parametrize("used", [28, 30])
def test_quota_used_up_falls_through(used):
    w = K(used_h=used); w.go("x", gpu=[T4, "L4"]); assert w.where("x") == "a" and not w.kg.pushes
    w.go("y", gpu=[T4]); assert w.st("y") == "queued" and "GPU hours" in w.jobs.get("y")["reason"]
    w.kg.used, w.clock.t = 0, w.clock.t + 61; w.jobs.tick(); assert w.st("y") == "running"

def test_held_hours_and_two_sessions():
    w = K(); w.go("a", gpu=[T4], hours=11); w.go("b", gpu=[T4], hours=11); assert w.pool.capacity()["quota"] == {"gpu": T4, "hours_left": 8, "largest_job_hours": 8, "runs_free": 0}
    w.go("c", gpu=[T4], hours=1); assert w.st("c") == "queued" and len(w.kg.pushes) == 2
    w.end("a-1", exit_code=0); w.jobs.tick(); assert w.st("c") == "running"

def test_kaggle_never_counts_as_dollars():
    w = K({"a": 20}); before = {k: v for k, v in w.pool.capacity().items() if k != "quota"}
    assert before == {k: v for k, v in World({"a": 20}).pool.capacity().items()}
    q = w.pool.quote(spec(gpu=[T4])); assert q == {"max_usd": 0, "usd_per_hour": 0, "fits_now": True, "quota_hours": 3}
    mixed, plain = w.pool.quote(spec(gpu=[T4, "L40S"])), w.pool.quote(spec()); assert mixed["max_usd"] == plain["max_usd"] == 7.97 and "quota_hours" not in plain
    w.go("x", gpu=[T4]); w.clock.t += 3600; w.end("x-1", exit_code=0); assert w.st() == "succeeded" and w.jobs.get("x")["usd"] == 0
    w.clock.t += 2000; w.jobs.tick(); assert w.jobs.get("x")["billed"] and w.jobs.get("x")["usd"] == 0

BAD = [({"models": ["q/x"]}, "model cache"), ({"hours": 12}, "at most 11 hours"), ({"checkpoint_dir": "c", "checkpoint_store": "volume"}, "volume"),
       ({"hf_repo": "u/r"}, "token"), ({"image": "infer-vllm:v1"}, "infer-vllm does not work"), ({"cpu": 8}, "4 CPU"), ({"memory_gib": 64}, "29 GiB"),
       ({"command": "python t.py --bf16"}, "bf16")]
@pytest.mark.parametrize("change,why", BAD)
def test_what_kaggle_cannot_do(change, why):
    w = K()
    with pytest.raises(ValueError, match=why): w.go("x", gpu=[T4], **change)
    assert not w.store.scan("jobs/")
    w.api.by_account["a"].credit["a"] = 1000
    if "models" not in change: w.go("y", gpu=[T4, "L40S"], **change); assert w.where("y") == "a" and not w.kg.pushes
    assert why in w.pool.quote(spec(**{"gpu": [T4, "L40S"], **change}))["refused"]

def test_no_kaggle_account():
    with pytest.raises(ValueError, match="no account offers KAGGLE-T4"): World().go(gpu=[T4])
    w = World(); w.go("y", gpu=[T4, "L40S"]); assert w.st("y") == "running" and "quota" not in w.pool.capacity()

def test_no_caller_sees_the_account():
    w = K(); w.go(gpu=[T4]); seen = repr((w.jobs.jobs(), w.pool.capacity(), w.pool.quote(spec(gpu=[T4])), w.pool.check("x-1"), w.notes.sent, w.store.scan("")))
    assert "somebody" not in seen

# --- launch, crash, twice ---
def test_lost_reply_is_adopted():
    w = K(); w.kg.after = [NoAnswer("cut")]; w.go(gpu=[T4]); w.jobs.tick(); w.jobs.tick()
    assert w.st() == "running" and len(w.kg.pushes) == 1

def test_lost_request_is_retried_under_a_new_name():
    w = K(); real, w.kg.SaveKernel = w.kg.SaveKernel, lambda b: (_ for _ in ()).throw(NoAnswer("cut")); w.go(gpu=[T4]); w.kg.SaveKernel = real
    w.jobs.tick(); assert not w.kg.pushes
    w.clock.t += GRACE; w.jobs.tick(); assert w.kg.pushes == [w.slug("x-2")] and list(w.kholds()) == ["x-2"]

def request(w, run="x-1", **k):
    from rk.core.pool.model.sandbox import SandboxRequest
    return SandboxRequest(run, [*WORKER, "run"], "train-torch:v1", [T4], env={"RK_RUN": run, "RK_SPEC": json.dumps({"command": "true", **k})}, hours=1)

def test_the_same_run_is_never_pushed_twice():
    w = K(); a = w.kp.create("kaggle", request(w)); assert w.kp.create("kaggle", request(w)).split("@")[0] == a.split("@")[0] and len(w.kg.pushes) == 1

def test_two_pushes_at_once_leave_no_session():
    w = K(); w.kp.create("kaggle", request(w)); w.kp._pushed = lambda slug: False
    with pytest.raises(NoCapacity, match="twice"): w.kp.create("kaggle", request(w))
    assert not w.kg.live()

def test_a_refused_push_is_not_a_launch():
    w = K(); w.kg.refuse = ["Maximum batch GPU session count of 2 reached."]; w.go(gpu=[T4])
    assert w.st() == "queued" and "session count" in w.jobs.get("x")["reason"] and not w.kholds() and w.kp.find("kaggle", "x-1") is None
    w.jobs.tick(); assert w.st() == "running" and w.kg.pushes == [w.slug("x-1")]
    w.kg.refuse = ["busy"]; w.go("y", gpu=[T4, "L4"]); assert w.where("y") == "a"

def test_long_job_id_is_refused_clearly():
    w = K(); w.go("j" * 51, gpu=[T4, "L4"]); assert w.st("j" * 51) == "running" and w.store.get(f"runs/{'j' * 51}-1")[0]["account"] == "a"
    w.go("k" * 51, gpu=[T4]); assert "at most" in w.jobs.get("k" * 51)["reason"]

@pytest.mark.parametrize("n", range(1, 20))
def test_death_after_every_write(n):
    kg, real, clock = FakeKaggle(), MemoryStateStore(), Clock()
    K(kaggle=kg, clock=clock, store=real).jobs.submit(spec(gpu=[T4]), "x")
    def drive(w, rounds):
        for _ in range(rounds):
            w.jobs.tick(); assert len(kg.live()) <= 1
            for k in kg.k.values(): k["status"] = "COMPLETE" if k["status"] == "RUNNING" else "RUNNING" if k["status"] == "QUEUED" else k["status"]
    try: drive(K(kaggle=kg, clock=clock, store=DyingStore(real, n)), 6)
    except Died: pass
    for _ in range(4): clock.t += GRACE; drive(K(kaggle=kg, clock=clock, store=real), 4)
    w = K(kaggle=kg, clock=clock, store=real); assert w.st() == "succeeded" and not w.kholds() and len(kg.pushes) == 1

# --- how it ends ---
@pytest.mark.parametrize("status,result,beat,state,why", [
    ("COMPLETE", {"exit_code": 0}, True, "succeeded", ""), ("ERROR", {"exit_code": 3}, True, "failed", "command failed (exit 3)"),
    ("ERROR", {"exit_code": 143, "reason": "terminated"}, True, "failed", "timeout (exit 143)"),
    ("CANCEL_ACKNOWLEDGED", {"exit_code": 143, "reason": "terminated"}, True, "failed", "timeout (exit 143)"),
    ("ERROR", {}, True, "running", "platform_error"), ("ERROR", {}, False, "running", "start_failed"), ("CANCEL_ACKNOWLEDGED", {}, True, "running", "user_terminated")])
def test_endings(status, result, beat, state, why):
    w = K(); w.go(gpu=[T4])
    if beat: w.files.beat.add("x-1")
    w.end("x-1", status, **result); j = w.jobs.get("x"); assert j["state"] == state and w.access.tidied == ["x-1"]
    assert (j["reason"] if state != "running" else j["history"][0]["reason"]) == why and len(w.kg.pushes) == (2 if state == "running" else 1)

def test_stop_deletes_the_kernel_and_resume_uses_a_new_one():
    w = K(); w.go(gpu=[T4]); assert w.jobs.stop("x")["state"] == "cancelled" and not w.kg.k and w.jobs.get("x")["history"][0]["reason"] == "user_terminated"
    assert w.jobs.resume("x")["state"] == "running" and w.kg.pushes == [w.slug("x-1"), w.slug("x-2")]

def test_too_long_in_the_queue_moves_on_without_a_try():
    w = K(); w.go(gpu=[T4, "L4"], max_attempts=1); w.clock.t += 5 * 3600; w.jobs.tick(); assert w.where() == "kaggle" and w.jobs.get("x")["reason"] == "starting"
    w.clock.t += 3601; w.jobs.tick(); assert w.where() == "a" and w.st() == "running" and not w.kg.k and w.jobs.get("x")["history"][0]["reason"] == "queue_timeout"
    w.go("y", gpu=[T4]); assert w.st("y") == "queued"
    w.clock.t += 3601; w.jobs.tick(); assert w.st("y") == "running"

def test_links_outlive_every_run():
    w = K(); w.go("x", gpu=[T4], hours=11); start_by = int(w.store.get("runs/x-1")[0]["sandbox"].split("@")[1])
    assert start_by + 11 * 3600 <= w.clock.t + w.access.grants[0][4] == w.clock.t + 12 * 3600

def test_silence_or_doubt_is_no_death():
    w = K(); w.go(gpu=[T4]); w.kg.down = True; w.jobs.tick(); assert w.st() == "running"
    w.kg.down = False; w.kg.GetKernelSessionStatus = w.kg.GetKernel = lambda b: w.kg._no(); w.jobs.tick(); assert w.st() == "running" and len(w.kg.pushes) == 1

def test_s3_trouble_hits_neither_the_job_nor_the_others():
    w = K(); w.go(gpu=[T4]); w.go("m"); real, w.files.result = w.files.result, lambda run: 1 / 0; w.end("x-1"); assert w.st() == w.st("m") == "running"
    w.files.result = real; w.jobs.tick(); assert w.st() == "succeeded"
    w.access.grant = lambda *a: 1 / 0; w.go("y", gpu=[T4]); assert w.st("y") == "queued" and "links not made" in w.jobs.get("y")["reason"]

def test_orphan_kernel_is_deleted_and_foreign_ones_are_not():
    w = K(); w.kg.k = {"my-notebook": {"v": 1, "status": "RUNNING"}, "rk0000-x-1": {"v": 1, "status": "RUNNING"}, w.slug("ghost-1"): {"v": 1, "status": "RUNNING"}}
    w.jobs.tick(); assert list(w.kg.k) == ["my-notebook", "rk0000-x-1"]

def test_bad_token_is_a_silent_account():
    w = K(); w.kg.call = lambda m, **b: (401, {})
    with pytest.raises(AccountDown, match="token"): w.kp.quota("kaggle")

# --- secrets and packages ---
def test_no_secret_in_the_kernel(monkeypatch):
    for n in ("AWS_SECRET_ACCESS_KEY", "HF_TOKEN", "KAGGLE_API_TOKEN"): monkeypatch.setenv(n, "s3cr3t")
    w = K(); w.go(gpu=[T4], env={"WANDB_API_KEY": "hidden"}, command="python secret_idea.py", bundle="pool/code/b.tgz"); b = w.kg.bodies[0]
    text = json.dumps(b); assert not re.search("s3cr3t|hidden|secret_idea|WANDB", text) and b["isPrivate"] and "https://bucket/link?sig=1" in b["text"]
    assert b["text"].replace("https://bucket/link?sig=1", "@LINK@") == KERNEL.read_text() and b["sessionTimeoutSeconds"] == 3 * 3600 + 300
    run, body, reads, folders, seconds = w.access.grants[0]
    assert body["env"]["WANDB_API_KEY"] == "hidden" and reads == ["pool/code/b.tgz"] and seconds == 12 * 3600 and "s3cr3t" not in json.dumps(body)

def test_packages_come_from_the_lock_and_torch_stays():
    line = install_line("train-trl:v1"); assert "trl==1.21.0" in line and "transformers==5.27.1" in line and not re.search(r" (torch|numpy|boto3)==", line)
    assert "sentence-transformers==5.7.0" in install_line("infer-embed")


# --- the kernel itself, against a small S3 over HTTP ---
class Bucket(BaseHTTPRequestHandler):
    store: dict = {}
    def log_message(self, *a): pass
    def do_GET(self):
        d = self.store.get(self.path[1:].split("?")[0]); self.send_response(200 if d is not None else 404); self.send_header("Content-Length", str(len(d or b""))); self.end_headers(); self.wfile.write(d or b"")
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        m = BytesParser().parsebytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw)
        f = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in m.get_payload()}
        self.store[f["key"].decode()] = f["file"]; self.send_response(204); self.end_headers()


@pytest.fixture
def bucket():
    Bucket.store = {}; s = ThreadingHTTPServer(("127.0.0.1", 0), Bucket); threading.Thread(target=s.serve_forever, daemon=True).start()
    yield Bucket.store, f"http://127.0.0.1:{s.server_port}/"; s.shutdown()


def access(url, keys, spec, seconds=60, run="j-1", **env):
    return {"worker": WORKER[-1], "cards": 1, "seconds": seconds, "prefix": "pool/jobs/j/", "get": {k: url + k for k in keys},
            "post": {"url": url, "fields": {"key": "pool/jobs/j/${filename}", "policy": "p"}}, "env": {"RK_RUN": run, "RK_SPEC": json.dumps(spec), **env}}


def test_the_worker_runs_on_links_only(bucket, tmp_path, capfd):
    import io
    import tarfile
    store, url = bucket; tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w:gz") as t: t.add(Path(__file__).parents[1] / "examples/demo/merge.py", "merge.py")
    store["pool/code/b.tgz"] = tar.getvalue(); store["pool/jobs/dep/out/in.txt"] = b"from dep"
    cmd = "ls merge.py; mkdir -p out ckpt; cp in.txt out/; echo $CUDA_VISIBLE_DEVICES,$RK_GPUS,$SECRET > out/env; echo state > ckpt/last.pt; echo job says hi"
    sp = {"command": cmd, "bundle": "pool/code/b.tgz", "inputs_from": ["dep"], "outputs": ["out"], "checkpoint_dir": "ckpt", "gpu": [T4], "count": 1}
    store["a.json"] = json.dumps(access(url, ["pool/code/b.tgz", "pool/jobs/dep/out/in.txt"], sp, SECRET="S")).encode()
    assert kernel_main.main(url + "a.json", str(tmp_path / "w1")) == 0
    r = json.loads(store["pool/jobs/j/attempt-1/result.json"]); assert r["exit_code"] == 0 and store["pool/jobs/j/out/out/env"] == b"0,1,S\n" and store["pool/jobs/j/out/out/in.txt"] == b"from dep"
    seen = capfd.readouterr().out; assert "job says hi" in store["pool/jobs/j/attempt-1/run.log"].decode() and "says hi" not in seen and url not in seen and "exit 0" in seen and "checkpoint last.pt saved" in seen
    # the next run finds the checkpoint
    latest = json.loads(store["pool/jobs/j/ckpt/latest.json"]); keys = [f"pool/jobs/j/{latest['entries'][0]['prefix']}/last.pt"]
    store["pool/jobs/j/ckpt/latest.json"] = b'{"entries": [{"name": "x", "prefix": "ckpt/a1-late", "files": ["x"]}]}'      # the stopped run was still alive
    store["b.json"] = json.dumps({**access(url, keys, {"command": "cat ckpt/last.pt; exit 7", "checkpoint_dir": "ckpt"}, run="j-2"), "latest": latest}).encode()
    assert kernel_main.main(url + "b.json", str(tmp_path / "w2")) == 7 and b"state" in store["pool/jobs/j/attempt-2/run.log"]


def test_it_ends_itself_before_kaggle_does(bucket, tmp_path):
    import subprocess
    import sys
    store, url = bucket; cmd = "mkdir -p ckpt; echo 1 > ckpt/last.pt; sleep 60"
    store["a.json"] = json.dumps(access(url, [], {"command": cmd, "checkpoint_dir": "ckpt"}, seconds=8)).encode()
    code = f"import sys; from rk.adapters.kaggle.kernel_main import main; sys.exit(main({url + 'a.json'!r}, {str(tmp_path / 'w')!r}))"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=50); assert r.returncode == 143, r.stdout + r.stderr
    assert json.loads(store["pool/jobs/j/attempt-1/result.json"])["reason"] == "terminated" and "pool/jobs/j/ckpt/latest.json" in store


def test_dead_link_says_so_without_the_link(bucket, capfd):
    assert kernel_main.main(bucket[1] + "gone.json?X-Amz-Signature=abc", "/nope") == 1
    out = capfd.readouterr().out; assert "S3 answered 404" in out and "Signature" not in out


# --- links and cleaning on S3 ---
class S3:
    def __init__(self):
        import boto3
        self.real = boto3.client("s3", region_name="ap-southeast-1", aws_access_key_id="AKID", aws_secret_access_key="not-a-real-secret")
        self.exceptions, self.d = self.real.exceptions, {}
        self.generate_presigned_url, self.generate_presigned_post = self.real.generate_presigned_url, self.real.generate_presigned_post
    def get_paginator(self, _): return self
    def paginate(self, Bucket, Prefix): return [{"Contents": [{"Key": k} for k in sorted(self.d) if k.startswith(Prefix)]}]
    def get_object(self, Bucket, Key):
        import io
        if Key not in self.d: raise self.exceptions.NoSuchKey({}, "GetObject")
        return {"Body": io.BytesIO(self.d[Key])}
    def put_object(self, Bucket, Key, Body): self.d[Key] = Body
    def delete_object(self, Bucket, Key): self.d.pop(Key, None)


def test_grant_and_tidy():
    import base64
    s = S3(); a = S3RunAccess("b", s); J = "pool/jobs/x-1/"
    s.d = {f"{J}ckpt/latest.json": json.dumps({"entries": [{"prefix": "ckpt/a1-m-9", "files": ["m"]}]}).encode(), f"{J}ckpt/a1-m-9/m": b"1", f"{J}ckpt/a1-m-5/m": b"0",
           f"{J}ckpt/a3-m-1/m": b"later", "pool/jobs/dep/out/r": b"2"}
    link = a.grant("x-1-2", {"worker": "W"}, ["pool/code/c"], ["pool/jobs/dep/out/"], 600); g = json.loads(s.d[f"{J}attempt-2/access.json"])
    assert f"{J}attempt-2/access.json" in link and "not-a-real-secret" not in link + json.dumps(g) and g["worker"] == "W" and g["prefix"] == J
    assert set(g["get"]) == {"pool/code/c", "pool/jobs/dep/out/r", f"{J}ckpt/a1-m-9/m"} and g["latest"]["entries"][0]["files"] == ["m"]
    cond = json.loads(base64.b64decode(g["post"]["fields"]["policy"]))["conditions"]; assert ["starts-with", "$key", J] in cond
    a.tidy("x-1-2"); assert set(s.d) == {f"{J}ckpt/latest.json", f"{J}ckpt/a1-m-9/m", f"{J}ckpt/a3-m-1/m", "pool/jobs/dep/out/r"}


def test_short_lived_keys_do_not_sign(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "A", "AWS_SECRET_ACCESS_KEY": "B", "AWS_SESSION_TOKEN": "T"}.items(): monkeypatch.setenv(k, v)
    with pytest.raises(NoCapacity, match="signer_key_id"): S3RunAccess("b").grant("x-1", {}, [], [], 60)
    assert S3RunAccess("b", key=("A", "B")).s3 is not None


# --- settings ---
def test_put_config_takes_two_names_only(tmp_path):
    from test_lambda import script
    p, f, toml = script("put_config"), tmp_path / "e", tmp_path / "m.toml"; toml.write_text('[a]\ntoken_id="I"\ntoken_secret="S"\n')
    f.write_text("OTHER=no\nKAGGLE_USERNAME=me-x\nKAGGLE_API_TOKEN_ME_X=KGAT_1\nKAGGLE_BACKUP_ACCOUNTS=b2\nKAGGLE_API_TOKEN_B2=KGAT_2\n")
    e = p.kaggle_env(f); assert e == {"KAGGLE_USERNAME": "me-x", "KAGGLE_API_TOKEN": "KGAT_1"}
    aws = {"AWS_ACCESS_KEY_ID": "AK", "AWS_SECRET_ACCESS_KEY": "SK"}
    c = p.collect({**e, **aws}, toml, tmp_path / "no", {}, {}); assert (c["kaggle_username"], c["signer_key_id"], c["signer_secret"]) == ("me-x", "AK", "SK")
    assert "signer_secret" not in p.collect(aws, toml, tmp_path / "no", {}, {})
    with pytest.raises(SystemExit): p.collect({**e, **aws, "AWS_SESSION_TOKEN": "T"}, toml, tmp_path / "no", {}, {})

def test_wiring_without_kaggle(monkeypatch):
    from rk.apps.wiring.build import kaggle_from_env
    monkeypatch.delenv("KAGGLE_USERNAME", raising=False); assert kaggle_from_env("b", "o") is None
