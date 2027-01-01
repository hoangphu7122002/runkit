"""The whole source of a Kaggle kernel. One file, stdlib only, no import of rk. It holds one secret-like thing: a link
that reads one S3 object and dies within 12 hours. That object carries the worker, its settings and the links of the run.

It then runs the same worker as every other place, with S3 calls replaced by those links."""
import json
import os
import signal
import sys
import threading
import time
import types
import urllib.error
import urllib.request
import uuid
from pathlib import Path

LINK = "@LINK@"
ROOT = "/tmp/rk"                # not /kaggle/working: what lies there is stored at Kaggle as the kernel's output
CHUNK = 1 << 20


def send(req, use, tries=5):
    """use(response). Again after a network or server error; never prints a link."""
    for i in range(tries):
        try:
            with urllib.request.urlopen(req(), timeout=120) as r:
                return use(r)
        except urllib.error.HTTPError as e:
            code = e.code
            if code < 500 and code != 429 or i == tries - 1:
                raise OSError(f"S3 answered {code}") from None
        except (OSError, urllib.error.URLError) as e:
            if i == tries - 1:
                raise OSError(f"S3 not reached: {type(e).__name__}") from None
        time.sleep(2 ** i)


class Links:
    """What the worker calls `s3`, on presigned links."""

    def __init__(self, access):
        self.links, self.form, self.p, self.latest = access["get"], access["post"], access["prefix"], access.get("latest")
        self.bad = 0

    def _post(self, key, size, opened):
        mark = uuid.uuid4().hex
        fields = {**self.form["fields"], "key": self.p + key}
        head = "".join(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in fields.items())
        head = (head + f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="f"\r\n'
                       "Content-Type: application/octet-stream\r\n\r\n").encode()
        end = f"\r\n--{mark}--\r\n".encode()

        def body():
            yield head
            with opened() as f:
                yield from iter(lambda: f.read(CHUNK), b"")
            yield end

        def req():
            return urllib.request.Request(self.form["url"], data=body(), method="POST", headers={
                "Content-Type": f"multipart/form-data; boundary={mark}", "Content-Length": str(len(head) + size + len(end))})
        try:
            send(req, lambda r: r.read())
        except OSError:
            self.bad += 1
            raise

    def put(self, key, data):
        import io
        data = data if isinstance(data, bytes) else json.dumps(data).encode()
        self._post(key, len(data), lambda: io.BytesIO(data))

    def up(self, path, key):
        self._post(key, os.path.getsize(path), lambda: open(path, "rb"))

    def get(self, key):
        if key == "ckpt/latest.json":       # as it was at the launch: the links match that state
            return json.dumps(self.latest).encode() if self.latest else None
        link = self.links.get(self.p + key)
        return send(lambda: link, lambda r: r.read()) if link else None

    def down(self, key, path, absolute=False):
        link = self.links.get(key if absolute else self.p + key)
        if not link:
            raise FileNotFoundError(key)
        Path(path).parent.mkdir(parents=True, exist_ok=True)

        def save(r):
            with open(path, "wb") as f:
                for part in iter(lambda: r.read(CHUNK), b""):
                    f.write(part)
        send(lambda: link, save)

    def ls(self, prefix):
        return [k[len(prefix):] for k in self.links if k.startswith(prefix)]

    def rm(self, prefix):
        """A link cannot delete by prefix: the gateway does it after the run."""


class NoJobOutput:
    """The worker writes the job's output to `.buffer`: that goes to S3 only, not into Kaggle's log. Its own notes
    (a checkpoint saved, an upload that failed) are printed, and pass."""

    def __init__(self, out):
        self.out, self.buffer = out, open(os.devnull, "wb")

    def write(self, text): return self.out.write(text)
    def flush(self): self.out.flush()


def main(link=LINK, root=ROOT):
    print("[rk] log, heartbeat and results of this run are on the owner's S3", flush=True)
    try:
        access = send(lambda: link, lambda r: json.loads(r.read()))
        worker = types.ModuleType("rk_worker")
        exec(compile(access["worker"], "rk_worker.py", "exec"), worker.__dict__)
        cards = int(access["cards"])
        env = {**os.environ, **access["env"], "CUDA_VISIBLE_DEVICES": ",".join(map(str, range(cards)))}
        look = worker.gpu_now

        def only_mine():                # nvidia-smi also lists a card the job did not ask for
            g = look()
            return (max(g[2][:cards]), g[1], g[2][:cards]) if g else None
        worker.gpu_now = only_mine
        # end it ourselves shortly before Kaggle does: the last checkpoint, the log and the result still get out
        clock = threading.Timer(access["seconds"], lambda: os.kill(os.getpid(), signal.SIGTERM))
        clock.daemon = True
        clock.start()
        s3, out = Links(access), sys.stdout
        sys.stdout = NoJobOutput(out)
        try:
            code = worker.run(env, s3, root)
        finally:
            sys.stdout = out
    except Exception as e:
        print(f"[rk] {type(e).__name__}: {str(e)[:200]}", flush=True)
        return 1
    print(f"[rk] exit {code}" + (f", {s3.bad} uploads failed" if s3.bad else ""), flush=True)
    return code


if __name__ == "__main__":
    ended = main()
    if ended:                   # Kaggle runs a script as a notebook: there even sys.exit(0) would be an error
        sys.exit(ended)
