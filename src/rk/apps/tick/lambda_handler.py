"""Every minute (EventBridge), and when a run writes its result (S3): one step for all open jobs, never two at once."""
from __future__ import annotations

import os
import re
import time
import uuid

from ...core.job.model.job_spec import TERMINAL
from ...core.kernel.ports.state_store import Conflict, update
from ...notify import ping_healthcheck
from . import settings

KEY = "meta/tick"
LOCK_S = 120            # longer than the timeout of both Lambdas (110 s): a lock only expires when its owner is dead
FULL_EVERY_S = 600      # with no open job the orphan sweep still runs this often
RESULT = re.compile(r"pool/jobs/[^/]+/attempt-\d+/result\.json|pool/flows/.+/result\.json")
WAKE = "meta/wake"       # an event that met a busy tick: look once more
EXIT_S = 5              # the worker writes result.json just before it exits; Modal still says "running" at that moment
_controller = None


def controller():
    global _controller
    if _controller is None:
        settings.load()
        from ..wiring.build import from_env
        _controller = from_env()
    return _controller


def locked_tick(ctl, clock=time.time, force=False) -> tuple[str, dict]:
    """(what happened: busy | idle | done, {job id: state}). Raises when the tick itself went wrong."""
    store, now = ctl.j.store, clock()
    m, v = store.get(KEY)
    m = m or {}
    if m.get("until", 0) > now:
        return "busy", {}
    # `open` from the last full tick saves reading all jobs twice while something runs
    if not force and now - m.get("full_at", 0) < FULL_EVERY_S and not m.get("open") and not ctl.busy():
        return "idle", {}
    try:
        v = store.put(KEY, {**m, "until": now + LOCK_S, "owner": uuid.uuid4().hex}, v)
    except Conflict:
        return "busy", {}
    after = {**m, "until": 0}
    try:
        status, out = ctl.handle("POST", "/tick")
        if status != 200:       # the controller turns a KeyError or ValueError into an answer; here it is a failure
            raise RuntimeError(f"tick answered {status}: {out}")
        after |= {"full_at": now, "open": any(s not in TERMINAL for s in out.values()) or bool(ctl.fl and ctl.fl.open())}
        return "done", out
    finally:
        try:
            store.put(KEY, after, v)
        except Conflict:        # expired and taken over: not ours to free
            pass


def handler(event, context=None, ctl=None, sleep=time.sleep):
    records = (event or {}).get("Records")
    if records is not None:
        if not any(RESULT.fullmatch(r.get("s3", {}).get("object", {}).get("key", "")) for r in records):
            return {"tick": "ignored"}
        if any("/attempt-" in r.get("s3", {}).get("object", {}).get("key", "") for r in records):
            sleep(EXIT_S)
    try:
        ctl = ctl or controller()
        began = time.time()
        what, out = locked_tick(ctl)
        if what == "busy" and records is not None:
            update(ctl.j.store, WAKE, lambda _: {"at": time.time()})
        elif what != "busy" and (ctl.j.store.get(WAKE)[0] or {}).get("at", 0) > began and time.time() - began < 50:
            what, out = locked_tick(ctl, force=True)
    except Exception:
        ping_healthcheck(os.environ.get("HC_TICK_URL"), "fail")
        raise                   # counts as a Lambda error: the alarm watches those
    if what != "busy":
        ping_healthcheck(os.environ.get("HC_TICK_URL"), 0)
    print(f"tick {what}: {len(out)} jobs")
    return {"tick": what, "jobs": len(out)}
