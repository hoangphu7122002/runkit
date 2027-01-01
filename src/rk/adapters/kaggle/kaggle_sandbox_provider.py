"""One run = one private Kaggle script kernel with a T4 x2, named after the run (docs/adr/0008).

What Kaggle does that Modal does not (all seen on the live API, 2026-12-31):
- pushing the same name again starts a second session: look first, and take both down if it still happens
- a refused push leaves a kernel without a version; "queued" is an empty answer
- there is no way to stop a session but to delete its kernel
- a kernel can wait in the queue for hours: after `wait_hours` it is taken out and the job tries its next choice
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from ...core.cost.model.spending import Spending
from ...core.cost.ports.run_files import RunFiles
from ...core.image import catalog
from ...core.pool.model.sandbox import AccountDown, NoCapacity, Quota, SandboxRequest, SandboxStatus, UnknownOutcome
from ...core.pool.ports.run_access import RunAccess
from ...core.pool.rules.terms import Terms
from .kaggle_api import KaggleApi, NoAnswer

NAME = "kaggle"                 # of the account in our records: never the user name
SESSION_H = 12.0                # Kaggle ends a GPU session here; our links live exactly as long
MARGIN_S = 300                  # between our own stop and Kaggle's
KERNEL = Path(__file__).with_name("kernel_main.py")
LOCKS = Path(catalog.__file__).with_name("locks")
KEEP = ("torch", "torchvision", "torchaudio", "numpy")      # Kaggle's own build: replacing it costs minutes and breaks its CUDA
SKIP = {*KEEP, "boto3", "hf_transfer"}
TERMS = Terms(quota=True, gpus=frozenset({"KAGGLE-T4"}), max_hours=SESSION_H - 1, cpu=4, memory_gib=29,
              images=frozenset({"train-torch", "train-trl", "infer-embed"}))
RECENT = 8                      # at most 2 sessions run at once: an orphan is among our newest kernels


def packages(image: str) -> list[str]:
    """The top-level packages of a catalog image at the versions of its lock, without what Kaggle must keep."""
    name, _, tag = image.partition(":")
    norm = lambda s: re.split(r"[=<>\[ ]", s)[0].lower().replace("_", "-")  # noqa: E731
    lock = {norm(ln): ln.strip() for ln in (LOCKS / f"{name}-{tag or 'v1'}.txt").read_text().splitlines() if "==" in ln}
    skip = {norm(s) for s in SKIP}
    return [lock[n] for n in map(norm, catalog.IMAGES[name]["pip"]) if n not in skip]


def install_line(image: str) -> str:
    keep = "/tmp/rk/keep.txt"
    return (f"pip list --format=freeze 2>/dev/null | grep -E '^({'|'.join(KEEP)})==' > {keep}\n"
            f"pip install -q --no-input --disable-pip-version-check -c {keep} {' '.join(packages(image))}\n"
            "python -c 'import torch; print(\"[rk] Kaggle image: torch\", torch.__version__, \"cuda\", torch.version.cuda, torch.cuda.device_count(), \"GPU\")'")


class KaggleSandboxProvider:
    def __init__(self, api: KaggleApi, access: RunAccess, files: RunFiles, owner: str = "test", clock=time.time,
                 wait_hours: float = 6.0, quota_ttl: float = 60):
        self.api, self.access, self.files, self.clock, self.wait_h, self.ttl = api, access, files, clock, wait_hours, quota_ttl
        self.prefix = f"rk{hashlib.sha256(owner.encode()).hexdigest()[:4]}-"    # which gateway made it
        self._quota: tuple[float, Quota] | None = None
        self._stopped: set[str] = set()

    # ---- the account ---------------------------------------------------------------------------------------

    def accounts(self): return [NAME]
    def terms(self, account): return TERMS
    def month_usd(self): return 0.0
    def credit_left(self, account): return 0.0

    def _read(self, method: str, **body) -> tuple[int, dict]:
        try:
            code, r = self.api.call(method, **body)
        except NoAnswer as e:
            raise AccountDown(str(e)) from None
        if code in (401, 429):
            raise AccountDown("Kaggle refuses the token" if code == 401 else "Kaggle: too many requests")
        if not isinstance(r, dict):
            raise AccountDown("Kaggle gave a strange answer")
        return code, r

    def quota(self, account):
        if self._quota and self.clock() - self._quota[0] < self.ttl:
            return self._quota[1]
        code, r = self._read("GetAcceleratorQuotaStatistics")
        g = r.get("gpuQuota")
        if code != 200 or not g:
            raise AccountDown(f"no quota answer: {code}")
        used, kept, total = (float(g.get(k, "0s").rstrip("s")) / 3600 for k in ("timeUsed", "timeReserved", "totalTimeAllowed"))
        reset = datetime.fromisoformat(r["quotaRefreshTime"]).timestamp() if r.get("quotaRefreshTime") else 0.0
        q = Quota(max(total - used, 0.0), kept, total, reset)
        self._quota = (self.clock(), q)
        return q

    # ---- one run -------------------------------------------------------------------------------------------

    def _slug(self, name: str) -> str:
        slug = self.prefix + name
        if len(slug) > 50 or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", slug):      # the title makes the slug: they must be equal
            raise NoCapacity(f"a Kaggle kernel needs a run id of at most {50 - len(self.prefix)} letters, digits and single dashes")
        return slug

    def _me(self, slug: str) -> dict:
        return {"userName": self.api.user, "kernelSlug": slug}

    def _list(self) -> list[str]:
        """Our kernels, newest run first. Unlike a look at one kernel, this says for sure that a kernel is not there."""
        code, r = self._read("ListKernels", user=self.api.user, group="PROFILE", sortBy="DATE_RUN", pageSize=100, page=1)
        if code != 200:
            raise AccountDown(f"no kernel list: {code}")
        slugs = [k.get("ref", "").rsplit("/", 1)[-1] for k in r.get("kernels", [])]
        return [s for s in slugs if s.startswith(self.prefix)]

    def _id(self, slug: str, hours: float) -> str:
        """The id carries the moment after which it must not start any more: Kaggle's own times are not usable."""
        return f"{slug}@{int(self.clock() + min(self.wait_h, SESSION_H - hours) * 3600)}"

    def _pushed(self, slug: str) -> bool:
        code, r = self._read("GetKernel", **self._me(slug))
        if code == 200:
            return bool(r.get("metadata", {}).get("currentVersionNumber"))      # none after a refused push
        if code in (403, 404):          # 403 is also what Kaggle says about a kernel that does not exist
            if slug in self._list():
                raise AccountDown("Kaggle hides a kernel it lists")
            return False
        raise AccountDown(f"Kaggle answered {code}")

    def find(self, account, name):
        try:
            slug = self._slug(name)
        except NoCapacity:
            return None
        return self._id(slug, TERMS.max_hours) if self._pushed(slug) else None

    def create(self, account, request: SandboxRequest):
        slug = self._slug(request.name)
        if self._pushed(slug):
            return self._id(slug, request.hours)
        spec = json.loads(request.env["RK_SPEC"])
        spec["setup"] = install_line(request.image) + ("\n" + spec["setup"] if spec.get("setup") else "")
        body = {"worker": request.argv[-2], "cards": request.count, "seconds": int(request.hours * 3600),
                "env": {"PYTHONUNBUFFERED": "1", "HF_HOME": "/tmp/rk/hf", **request.env, "RK_SPEC": json.dumps(spec)}}
        try:
            link = self.access.grant(request.name, body, [spec["bundle"]] if spec.get("bundle") else [],
                                     [f"pool/jobs/{d}/out/" for d in spec.get("inputs_from") or []], int(SESSION_H * 3600))
        except NoCapacity:
            raise
        except Exception as e:          # S3 trouble is no fault of the job
            raise NoCapacity(f"links not made: {type(e).__name__}") from None
        none = {k: [] for k in ("datasetDataSources", "kernelDataSources", "competitionDataSources", "categoryIds", "modelDataSources")}
        try:
            code, r = self.api.call(
                "SaveKernel", slug=f"{self.api.user}/{slug}", newTitle=slug, text=KERNEL.read_text().replace("@LINK@", link), language="python",
                kernelType="script", isPrivate=True, enableInternet=True, enableGpu=True, machineShape="NvidiaTeslaT4",
                kernelExecutionType="SAVE_AND_RUN_ALL", sessionTimeoutSeconds=int(request.hours * 3600) + MARGIN_S, **none)
        except NoAnswer as e:
            raise UnknownOutcome(str(e)) from None
        self._quota = None
        if code == 401:
            raise AccountDown("Kaggle refuses the token")
        error = r.get("error")
        if code != 200 or error:
            raise NoCapacity(f"Kaggle: {error.get('message') if isinstance(error, dict) else error or code}"[:200])
        if not r.get("versionNumber"):
            raise UnknownOutcome("Kaggle gave no version")
        if r["versionNumber"] > 1:      # somebody pushed between our look and our push: two sessions run now
            self._delete(slug)
            raise NoCapacity("this run was pushed twice: both were taken down")
        return self._id(slug, request.hours)

    def status(self, account, sandbox):
        slug, _, start_by = sandbox.partition("@")
        code, r = self._read("GetKernelSessionStatus", **self._me(slug))
        if code in (403, 404):
            if self._pushed(slug):
                raise AccountDown("Kaggle has the kernel but no session of it")
            return SandboxStatus("done", "user_terminated" if slug in self._stopped else "lost")
        if code != 200:
            raise AccountDown(f"Kaggle answered {code}")
        state = r.get("status", "QUEUED")
        if state in ("COMPLETE", "ERROR", "CANCEL_ACKNOWLEDGED"):
            return self._ended(slug[len(self.prefix):], state)
        if state == "QUEUED":
            if self.clock() <= float(start_by or 0):
                return SandboxStatus("starting")
            self._delete(slug)
            return SandboxStatus("done", "queue_timeout")
        return SandboxStatus("running")

    def _ended(self, run: str, state: str) -> SandboxStatus:
        """Kaggle only says good or bad; the worker's result.json says what happened."""
        try:
            r, beat = self.files.result(run), self.files.heartbeat(run)
        except Exception as e:          # ask again later, and do not take the other jobs of this tick down
            raise AccountDown(f"S3 does not answer: {type(e).__name__}") from None
        if r:
            code = r.get("exit_code") or 0
            out = SandboxStatus("done", "timeout" if r.get("reason") == "terminated" else "failed" if code else "exited", code)
        elif state == "COMPLETE":
            out = SandboxStatus("done", "exited", 0)
        elif state == "CANCEL_ACKNOWLEDGED":
            out = SandboxStatus("done", "user_terminated")
        else:
            out = SandboxStatus("done", "platform_error" if beat else "start_failed", 1)
        self._tidy(run)
        return out

    def _tidy(self, run: str) -> None:
        try:
            self.access.tidy(run)
        except Exception as e:          # rubbish on S3 must not keep a finished job open
            print(f"tidy {run}: {type(e).__name__}")

    def _delete(self, slug: str) -> None:
        code, _ = self._read("DeleteKernel", **self._me(slug))
        if code not in (200, 403, 404):
            raise AccountDown(f"Kaggle did not delete the kernel: {code}")
        self._stopped.add(slug)

    def stop(self, account, sandbox):
        """The last uploaded checkpoint stays. No tidy: the dying session may still be writing; the next run's end does it."""
        self._delete(sandbox.partition("@")[0])

    # ---- the sweep and the bill ----------------------------------------------------------------------------

    def running(self, account):
        def live(slug):
            code, r = self._read("GetKernelSessionStatus", **self._me(slug))
            return code == 200 and r.get("status", "QUEUED") in ("QUEUED", "RUNNING")
        slugs = self._list()[:RECENT]
        with ThreadPoolExecutor(4) as ex:
            return {s[len(self.prefix):]: s for s, on in zip(slugs, ex.map(live, slugs)) if on}

    def spending(self, account, start, end): return Spending(0.0, 0.0)     # hours of a quota, never dollars

    def billed(self, account):
        return {s[len(self.prefix):]: 0.0 for s in self._list()}
