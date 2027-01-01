"""How long, how much, on which GPU, and does an account have that much."""
from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict
from datetime import datetime, timezone

from ....core.cost.ports.run_files import RunFiles
from ....core.cost.rules.estimate import cheapest, estimate
from ....core.cost.rules.month import bounds
from ....core.job.model.job_spec import FAILED, GPU_USD_H, QUOTA_GPUS, RUNNING, SUCCEEDED, TERMINAL, JobSpec
from ...job.api.job_manager import JobManager
from ...pool.api.pool_manager import PoolManager

MONTH_TTL_S = 300
BASE = JobSpec(name="price", command="true")        # the price of an hour with the default CPU and RAM


def _add(maps) -> dict[str, float]:
    out = defaultdict(float)
    for m in maps:
        for k, v in m.items():
            out[k] += v
    return {k: round(v, 2) for k, v in out.items()}


def _ranked(maps) -> list[dict]:
    return [{"name": k, "usd": v} for k, v in sorted(_add(maps).items(), key=lambda x: -x[1]) if v >= .01]


class DefaultCostManager:
    def __init__(self, jobs: JobManager, pool: PoolManager, files: RunFiles, clock=time.time):
        self.jobs, self.pool, self.files, self.clock = jobs, pool, files, clock
        self._months: dict[str, tuple[float, dict]] = {}

    def measure(self, spec, gpus, seconds=120):
        out = {}
        for g in gpus:                          # "L40S", or "L4:2" for two of them; "" = CPU only
            kind, n = self._kind(spec, g)
            keep = {k: v for k, v in spec.to_dict().items() if k in ("command", "setup", "bundle", "image", "count", "env", "models")}
            key = hashlib.sha256(json.dumps([keep, g, seconds], sort_keys=True).encode()).hexdigest()[:10]
            short = JobSpec.from_dict({**spec.to_dict(), "name": f"measure-{spec.name}"[:40], "gpu": [kind] if kind else [], "count": n, "hours": round((seconds + 1200) / 3600, 2),
                                       "max_attempts": 2, "measure_seconds": seconds, "checkpoint_dir": "", "outputs": [], "partial_outputs": [], "hf_repo": "",
                                       "priority": spec.priority + 1})
            out[g] = self.jobs.submit(short, f"measure-{key}")
            if self.jobs.get(out[g])["state"] == FAILED:
                self.jobs.resume(out[g])
            else:
                self.jobs.step(out[g])
        return out

    def compare(self, spec, measured):
        rows, pending = [], []
        for g, jid in measured.items():
            r = self.jobs.get(jid)
            row = {"gpu": g, "job": jid, "state": r["state"], "usd_per_hour": self.pool.quote(self._with(spec, g, 1))["usd_per_hour"]}
            if r["state"] not in TERMINAL:
                pending.append(g)
            elif r["state"] == SUCCEEDED:
                e = estimate(self._with(spec, g, 1), self.files.result(f"{jid}-{r['attempt']}") or {})
                row |= e
                if e["hours"]:
                    q = self.pool.quote(self._with(spec, g, e["hold_hours"]))
                    row["fits_now"] = not e["over_24h"] and q["fits_now"]
                    if q.get("refused"):        # measured fine, but the whole job cannot run there
                        row["why"] = q["refused"]
            else:
                row["why"] = r["reason"]
            rows.append(row)
        return {"options": rows, "cheapest": cheapest(rows), "pending": pending, "capacity": self.pool.capacity()}

    def _with(self, spec, gpu, hours):
        kind, n = self._kind(spec, gpu)
        return JobSpec.from_dict({**spec.to_dict(), "gpu": [kind] if kind else [], "count": n, "hours": hours})

    @staticmethod
    def _kind(spec, gpu) -> tuple[str, int]:
        kind, _, n = gpu.partition(":")
        return kind, int(n) if n else spec.count

    def month(self, month=""):
        """Where the money of a month went. The provider's own bill, plus our jobs per project."""
        now = self.clock()
        month, start, end = bounds(month, now)
        hit = self._months.get(month)
        if hit and now - hit[0] < MONTH_TTL_S:
            return hit[1]
        bills = self.pool.spending(start, end)
        known = [b for b in bills if b]
        out = {"month": month, "start": start.timestamp(), "end": end.timestamp(), "as_of": now, "current": now < end.timestamp(),
               "used_usd": round(sum(b.used for b in known), 2), "credit_usd": round(sum(b.credit for b in known), 2),
               "free_usd": round(sum(b.free for b in known), 2),
               "accounts": [{"n": i, "used": round(b.used, 2), "credit": b.credit} if b else {"n": i, "used": None, "credit": None}
                            for i, b in enumerate(bills, 1)],
               "days": sorted(_add(b.days for b in known).items()), "parts": _ranked(b.parts for b in known), "apps": _ranked(b.apps for b in known),
               "projects": self._projects(start.timestamp(), end.timestamp())}
        out |= self._prices()
        if len(known) == len(bills):        # never keep a bill with a hole in it
            self._months[month] = (now, out)
        return out

    def project_month(self, project, month=""):
        """One project: from our jobs, because the provider's bill knows accounts and apps, not projects."""
        now = self.clock()
        month, start, end = bounds(month, now)
        a, b = start.timestamp(), end.timestamp()
        days, parts, jobs = defaultdict(float), defaultdict(float), []
        for j in self.jobs.jobs(project, False, True):
            runs = [h for h in j.get("history", []) if a <= h["at"] < b]
            guess = sum(h["usd"] for h in j.get("history", []))
            scale = j["usd"] / guess if guess else 1        # the metered cost of a job, spread over its runs
            usd = sum(h["usd"] for h in runs) * scale
            for h in runs:
                days[datetime.fromtimestamp(h["at"], timezone.utc).strftime("%Y-%m-%d")] += h["usd"] * scale
            if usd:
                parts[" or ".join(j["spec"]["gpu"]) or "CPU only"] += usd
                jobs.append({"id": j["id"], "name": j["spec"]["name"], "state": j["state"], "usd": round(usd, 4), "billed": bool(j.get("billed"))})
        return {"month": month, "project": project, "start": a, "end": b, "as_of": now, "current": now < b, "used_usd": round(sum(x["usd"] for x in jobs), 2),
                "days": sorted(_add([days]).items()), "parts": _ranked([parts]), "jobs": sorted(jobs, key=lambda x: -x["usd"]),
                "running": sum(j["state"] == RUNNING for j in self.jobs.jobs(project, True)), **self._prices()}

    def _prices(self):
        return {"prices": [{"gpu": g, "usd_per_hour": round(self._with(BASE, g, 1).usd_per_hour(), 4)} for g in GPU_USD_H if g not in QUOTA_GPUS],
                "base_usd_per_hour": round(BASE.usd_per_hour(), 4)}        # CPU and RAM, once per machine

    def _projects(self, start, end):
        rows = defaultdict(lambda: {"usd": 0.0, "jobs": 0, "estimated": 0})
        for j in self.jobs.jobs("", False, True):
            if start <= j["created"] < end and j["usd"]:
                row = rows[j["spec"]["project"]]
                row["usd"] += j["usd"]
                row["jobs"] += 1
                row["estimated"] += not j.get("billed")
        return sorted(({"project": p, **r, "usd": round(r["usd"], 2)} for p, r in rows.items()), key=lambda r: -r["usd"])

    def eta(self, run_id):
        return (self.files.heartbeat(run_id) or {}).get("progress")
