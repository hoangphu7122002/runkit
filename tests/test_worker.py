import json
import tarfile
import threading
import time
from pathlib import Path

import pytest

from rk.apps.worker import main as w


class DirS3(w.S3):
    def __init__(self, root, prefix="pool/jobs/j/"): self.r, self.p, self.fail = Path(root), prefix, 0
    def _f(self, k): return self.r / (self.p + k)
    def put(self, k, d): f = self._f(k); f.parent.mkdir(parents=True, exist_ok=True); f.write_bytes(d if isinstance(d, bytes) else json.dumps(d).encode())
    def get(self, k): f = self._f(k); return f.read_bytes() if f.exists() else None
    def up(self, path, k):
        if self.fail: self.fail -= 1; raise OSError("net")
        self.put(k, Path(path).read_bytes())
    def down(self, k, path, absolute=False):
        Path(path).parent.mkdir(parents=True, exist_ok=True); Path(path).write_bytes((self.r / k if absolute else self._f(k)).read_bytes())
    def ls(self, prefix): return [str(f.relative_to(self.r / prefix)) for f in (self.r / prefix).rglob('*') if f.is_file()]
    def rm(self, prefix):
        import shutil; shutil.rmtree(self._f(prefix), ignore_errors=True)  # noqa: I001


def go(tmp, s3, attempt=1, **spec):
    import os
    env = {**os.environ, "RK_RUN": f"j-{attempt}", "RK_SPEC": json.dumps(spec), "RK_CKPT_ROOT": str(tmp / "vol")}
    return w.run(env, s3, tmp / f"w{attempt}", tick=.2)


def test_result_log_outputs(tmp_path):
    s3 = DirS3(tmp_path / "s3")
    assert go(tmp_path, s3, command="echo hello; mkdir out; echo 7 > out/score.txt", outputs=["out", "nothing"]) == 0
    r = json.loads(s3.get("attempt-1/result.json"))
    assert (r["exit_code"], r["outputs"]["files"]) == (0, 1) and b"hello" in s3.get("attempt-1/run.log") and s3.get("out/out/score.txt") == b"7\n"


def test_exit_code_is_kept_and_bundle_runs(tmp_path):
    s3 = DirS3(tmp_path / "s3"); (tmp_path / "m.py").write_text("import sys; print('code', sys.argv); sys.exit(3)")
    f = tmp_path / "s3/pool/code/x.tgz"; f.parent.mkdir(parents=True)
    with tarfile.open(f, "w:gz") as t: t.add(tmp_path / "m.py", "m.py")
    assert go(tmp_path, s3, bundle="pool/code/x.tgz", setup="export A=1", command="python3 m.py $A") == 3
    assert b"code ['m.py', '1']" in s3.get("attempt-1/run.log")


TRAIN = """
import os, pathlib, time
d = pathlib.Path('ckpt'); d.mkdir(exist_ok=True)
have = sorted(int(p.name[5:]) for p in d.glob('step-*'))
i = have[-1] if have else 0
print('START', i, flush=True)
while i < 6:
    i += 1; q = d / f'step-{i}'; q.mkdir(exist_ok=True); (q / 'a').write_text(str(i)); (q / 'b').write_text('x' * 1000)
    time.sleep(float(os.environ.get('SLEEP', '.5')))
    if i == 4 and os.environ['RK_ATTEMPT'] == '1': os._exit(9)
print('END', flush=True)
"""


@pytest.mark.parametrize("where", ["s3", "volume"])
def test_resume_after_death(tmp_path, where, monkeypatch):
    monkeypatch.setattr(w, "SMALL", 1)
    s3 = DirS3(tmp_path / "s3"); (tmp_path / "t.py").write_text(TRAIN)
    k = dict(command=f"python3 {tmp_path}/t.py", checkpoint_dir="ckpt", checkpoint_store=where)
    assert go(tmp_path, s3, 1, **k) == 9
    assert go(tmp_path, s3, 2, **k) == 0
    start = int(s3.get("attempt-2/run.log").split(b"START ")[1][:1])
    assert start == 4 if where == "volume" else start in (2, 3, 4)  # S3 copies only what stopped changing
    if where == "s3":
        e = json.loads(s3.get("ckpt/latest.json"))["entries"]
        assert [x["name"] for x in e] == ["step-5", "step-6"]        # the last two, old ones gone
        assert len(list((tmp_path / "s3/pool/jobs/j/ckpt").glob("a*"))) == 2


def test_half_written_or_failed_upload_is_never_latest(tmp_path):
    s3 = DirS3(tmp_path / "s3"); d = tmp_path / "ckpt"; d.mkdir(); c = w.Checkpoints(s3, d, "1")
    (d / "last.pt").write_text("1"); c.sync(); assert not s3.get("ckpt/latest.json")
    c.sync(); one = s3.get("ckpt/latest.json"); assert one
    (d / "last.pt").write_text("22"); c.sync(); assert s3.get("ckpt/latest.json") == one
    s3.fail = 1
    with pytest.raises(OSError): c.sync()
    assert s3.get("ckpt/latest.json") == one
    c.sync(); e = json.loads(s3.get("ckpt/latest.json"))["entries"]; assert len(e) == 1 and e[0]["bytes"] == 2


def test_idle_gpu_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "gpu_now", lambda: (0.0, 100.0, [0.0])); s3 = DirS3(tmp_path / "s3"); t = time.time()
    assert go(tmp_path, s3, command="sleep 60", gpu=["L4"], idle_minutes=.03) == 75 and time.time() - t < 20
    assert json.loads(s3.get("attempt-1/result.json"))["reason"] == "idle_gpu"


def test_children_die_with_the_job(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "gpu_now", lambda: (0.0, 1.0, [0.0])); s3 = DirS3(tmp_path / "s3"); n = threading.active_count()
    go(tmp_path, s3, command=f"(sleep 5; touch {tmp_path}/alive) & sleep 60", gpu=["L4"], idle_minutes=.02); time.sleep(4)
    assert not (tmp_path / "alive").exists() and threading.active_count() <= n + 1


def test_inputs_from_another_job(tmp_path):
    a = DirS3(tmp_path / "s3", "pool/jobs/a/"); go(tmp_path, a, command="mkdir -p out/x; echo 5 > out/x/n", outputs=["out"])
    b = DirS3(tmp_path / "s3", "pool/jobs/b/"); assert go(tmp_path, b, 2, command="grep 5 out/x/n", inputs_from=["a"]) == 0


def test_checkpoint_overwritten_faster_than_it_uploads(tmp_path):
    s3 = DirS3(tmp_path / "s3"); up = s3.up; s3.up = lambda *a: (time.sleep(1.5), up(*a))
    code = "import os,time\nfor i in range(8):\n open('t','w').write('v%d'%i); os.makedirs('c',exist_ok=True); os.replace('t','c/last.pt'); time.sleep(.8)\nos._exit(1)"
    (tmp_path / "o.py").write_text(code); go(tmp_path, s3, command=f"python3 {tmp_path}/o.py", checkpoint_dir="c")
    e = json.loads(s3.get("ckpt/latest.json"))["entries"]; assert len(e) == 1 and s3.get(e[0]["prefix"] + "/last.pt")[:1] == b"v"


def test_measure_stops_early_and_gives_speed(tmp_path):
    s3 = DirS3(tmp_path / "s3"); t = time.time()
    c = "import time\nfor i in range(1,601): print(f'progress {i}/600',flush=True); time.sleep(.05)"
    (tmp_path / "p.py").write_text(c)
    assert go(tmp_path, s3, command=f"python3 {tmp_path}/p.py", measure_seconds=2, outputs=["x"]) == 0 and time.time() - t < 12
    r = json.loads(s3.get("attempt-1/result.json"))
    from rk.core.cost.rules.estimate import full_seconds
    assert r["reason"] == "measured" and 27 < full_seconds(r) < 36


def test_progress_reads_the_biggest_bar():
    p = w.Progress()
    for i in range(1, 5): p.feed(b"\rshards: 50%|##   | 1/2 [00:01"); p.feed(b"\r 10%%|#    | %d/400 [00:0" % i); time.sleep(.02)
    assert (p.view()["done"], p.view()["total"]) == (4, 400)


def ck(tmp_path, attempt=1):
    s3 = DirS3(tmp_path / "s3")
    c = w.Checkpoints(s3, tmp_path / "c", attempt)
    c.dir.mkdir(exist_ok=True)
    return s3, c


def names(s3): return [e["name"] for e in json.loads(s3.get("ckpt/latest.json") or b'{"entries": []}')["entries"]]


@pytest.mark.parametrize("folder, part, last", [("checkpoint-10", "model.safetensors", "trainer_state.json"), ("seen-10", "__0_0.distcp", ".metadata")])
def test_a_checkpoint_without_its_last_file_is_not_uploaded(tmp_path, folder, part, last):
    s3, c = ck(tmp_path); d = c.dir / folder; d.mkdir(); (d / part).write_text("w")
    c.sync(); c.sync(); assert names(s3) == []
    (d / last).write_text("{}"); c.sync(); c.sync(); assert names(s3) == [folder]
    assert {"/" + part, "/" + last} <= {"/" + f.rsplit("/", 1)[-1] for f in json.loads(s3.get("ckpt/latest.json"))["entries"][0]["files"]}


def test_small_files_push_no_checkpoint_out(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "SMALL", 100); s3, c = ck(tmp_path)
    for i in (1, 2, 3):
        (c.dir / f"step{i}").mkdir(); (c.dir / f"step{i}" / "m").write_text("x" * 200); (c.dir / "latest").write_text(f"step{i}"); (c.dir / f"note{i}").write_text("n")
        c.sync(); c.sync(); time.sleep(.01)
    assert {"step2", "step3", "latest"} <= set(names(s3)) and "step1" not in names(s3)


def test_several_gpus_count_in_env_and_unused_cards_are_named(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "gpu_now", lambda: (90.0, 1.0, [90.0, 0.0])); s3 = DirS3(tmp_path / "s3")
    assert go(tmp_path, s3, command="echo n=$RK_GPUS; sleep 12", gpu=["L4"], count=2) == 0
    log = s3.get("attempt-1/run.log"); assert b"n=2" in log and b"WARNING: GPU [1] of 2 did nothing" in log


def test_stall_minutes(tmp_path):
    s3 = DirS3(tmp_path / "s3"); t = time.time()
    assert go(tmp_path, s3, command="echo progress 1/9; echo progress 2/9; sleep 60", stall_minutes=.03) == 75 and time.time() - t < 20
    assert json.loads(s3.get("attempt-1/result.json"))["reason"] == "stalled"


INFER = """
import json, os, pathlib, time
p = pathlib.Path('out/a.jsonl'); p.parent.mkdir(exist_ok=True)
have = len(p.read_text().splitlines()) if p.exists() else 0
print('HAVE', have, flush=True)
f = open(p, 'a', buffering=1)
for i in range(have, 40):
    f.write(json.dumps({'i': i}) + '\\n'); time.sleep(.1)
    if i == 25 and os.environ['RK_ATTEMPT'] == '1': f.write('{"i": 2'); f.flush(); HOW
"""


@pytest.mark.parametrize("how", ["os._exit(9)", "time.sleep(30)"])
def test_inference_goes_on_after_the_last_answer(tmp_path, monkeypatch, how):
    (tmp_path / "i.py").write_text(INFER.replace("HOW", how)); s3 = DirS3(tmp_path / "s3")
    k = dict(command=f"python3 {tmp_path}/i.py", partial_outputs=["out"], outputs=["out"])
    if "sleep" in how:                      # the machine is gone without a word: only what was saved on the way counts
        monkeypatch.setattr(w.Partial, "sync", lambda self, final=False, real=w.Partial.sync: None if final else real(self))
        go(tmp_path, s3, **k, stall_minutes=0, setup="(sleep 6; kill -9 -$$) &")
    else:
        assert go(tmp_path, s3, **k) == 9
    monkeypatch.undo(); assert go(tmp_path, s3, 2, **k) == 0
    have = int(s3.get("attempt-2/run.log").split(b"HAVE ")[1].split()[0]); assert 5 <= have <= 26
    assert [json.loads(x)["i"] for x in s3.get("out/out/a.jsonl").splitlines()] == list(range(40))


def test_partial_binary_files_only_when_complete(tmp_path):
    s3 = DirS3(tmp_path / "s3"); (tmp_path / "e").mkdir(); p = w.Partial(s3, tmp_path, ["e"])
    (tmp_path / "e/b1.npy").write_bytes(b"1"); (tmp_path / "e/b2.npy.tmp").write_bytes(b"2")
    p.sync(); assert s3.get("ckpt/partial/e/b1.npy") is None
    p.sync(); assert s3.get("ckpt/partial/e/b1.npy") == b"1" and s3.get("ckpt/partial/e/b2.npy.tmp") is None
