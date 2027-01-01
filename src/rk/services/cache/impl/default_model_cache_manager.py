"""One shared model volume per account, least recently used out. The index is ours: record cache/<account>."""
from __future__ import annotations

import json
import re

from ....core.cache.ports.model_hub import ModelHub, ModelHubDown
from ....core.cache.rules.lru import LIMIT_GB, TARGET_GB, DoesNotFit, to_evict
from ....core.kernel.ports.state_store import StateStore, update
from ....core.pool.model.sandbox import NoCapacity, OutOfCredit, SandboxRequest, UnknownOutcome
from ....core.pool.ports.sandbox_provider import SandboxProvider

WARM_HOURS, WARM_TRIES, GRACE_S = 1.5, 3, 120


class DefaultModelCacheManager:
    def __init__(self, provider: SandboxProvider, store: StateStore, hub: ModelHub, clock, warm_argv: list[str],
                 warm_image: str = "infer-embed", limit_gb: float = LIMIT_GB, target_gb: float = TARGET_GB):
        self.p, self.store, self.hub, self.clock = provider, store, hub, clock
        self.argv, self.image, self.limit, self.target = warm_argv, warm_image, limit_gb, target_gb

    def _models(self, account: str) -> dict:
        return (self.store.get(f"cache/{account}")[0] or {}).get("models", {})

    def have(self, account, models):
        m = self._models(account)
        return sum(m.get(x, {}).get("state") == "ready" for x in models)

    def owns(self, account, sandbox_name):
        return any(m["state"] == "downloading" and m["sandbox_name"] == sandbox_name for m in self._models(account).values())

    def ensure(self, account, models, run_id):
        waiting = False
        for model in dict.fromkeys(models):
            state = self._one(account, model, run_id)
            if state not in ("ready", "downloading"):
                return state
            waiting |= state == "downloading"
        return "warming" if waiting else ""

    def _one(self, account: str, model: str, run_id: str) -> str:
        m = self._models(account).get(model)
        if m and m["state"] == "ready":
            def use(r):
                x = r.get("models", {}).get(model)
                if not x or x["state"] != "ready":
                    return None
                x["last_used"], x["used_by"] = self.clock(), sorted({*x.get("used_by", []), run_id})
                return r
            r = update(self.store, f"cache/{account}", use)
            return "ready" if run_id in r["models"].get(model, {}).get("used_by", []) else self._one(account, model, run_id)
        if m and m["state"] == "downloading":
            return self._follow(account, model, m)
        if m and m["tries"] >= WARM_TRIES:
            if self.clock() - m["at"] < 3600:
                return f"model {model}: download failed {m['tries']} times"
            m = {**m, "tries": 0}
        return self._download(account, model, (m or {}).get("tries", 0) + 1)

    def _download(self, account: str, model: str, attempt: int) -> str:
        try:
            gb = self.hub.size_gb(model)
        except KeyError:
            return f"model {model}: not found, or the token may not read it"
        except ModelHubDown:
            return "downloading"            # nothing claimed: the next tick asks again
        name = "warm-" + re.sub(r"[^a-z0-9]+", "-", model.lower())[:40] + f"-{int(self.clock())}"
        gone: list[str] = []

        def claim(r):
            ms = r.setdefault("models", {})
            if ms.get(model, {}).get("state") in ("ready", "downloading"):
                return None
            ms.pop(model, None)
            gone[:] = to_evict(ms, gb, self.limit, self.target)
            for k in gone:
                ms.pop(k)
            r["to_delete"] = sorted({*r.get("to_delete", []), *gone} - {model})
            ms[model] = {"state": "downloading", "gb": gb, "last_used": self.clock(), "sandbox_name": name, "sandbox": "",
                         "at": self.clock(), "tries": attempt}
            return r
        try:
            r = update(self.store, f"cache/{account}", claim)
        except DoesNotFit as e:
            return f"model {model}: {e}"
        if r["models"][model]["sandbox_name"] != name:
            return "downloading" if r["models"][model]["state"] == "downloading" else self._one(account, model, "")
        env = {"RK_WARM": json.dumps({"get": model, "delete": r.get("to_delete", [])})}
        try:
            sid = self.p.create(account, SandboxRequest(name, self.argv, self.image, hours=WARM_HOURS, cpu=4, memory_gib=8, env=env))
        except UnknownOutcome:
            return "downloading"
        except (NoCapacity, OutOfCredit):
            self._set(account, model, name, state="failed")
            return "downloading"
        self._set(account, model, name, sandbox=sid)
        return "downloading"

    def _follow(self, account: str, model: str, m: dict) -> str:
        sid = m["sandbox"] or self.p.find(account, m["sandbox_name"])
        if not sid:
            if self.clock() - m["at"] > GRACE_S:
                self._set(account, model, m["sandbox_name"], state="failed")
            return "downloading"
        st = self.p.status(account, sid)
        if st.state != "done":
            return "downloading"
        ok = st.reason == "exited"
        self._set(account, model, m["sandbox_name"], state="ready" if ok else "failed", sandbox=sid, clear=ok)
        return "downloading"            # the next look marks it in use

    def follow_all(self, account):
        """Downloads whose job was stopped end here; else the entry says `downloading` for ever and is never evicted."""
        for model, m in self._models(account).items():
            if m["state"] == "downloading" and self.clock() - m["at"] > GRACE_S:
                self._follow(account, model, m)

    def _set(self, account, model, name, clear=False, **change) -> None:
        def f(r):
            m = r.get("models", {}).get(model)
            if not m or m.get("sandbox_name") != name:
                return None
            m.update(change, at=self.clock())
            if clear:
                r["to_delete"] = []
            return r
        update(self.store, f"cache/{account}", f)

    def release(self, account, run_id):
        def f(r):
            hit = [m for m in r.get("models", {}).values() if run_id in m.get("used_by", [])]
            for m in hit:
                m["used_by"].remove(run_id)
                m["last_used"] = self.clock()
            return r if hit else None
        update(self.store, f"cache/{account}", f)

    def pin(self, model, on):
        n = 0
        for a in self.p.accounts():
            def f(r):
                if model not in r.get("models", {}):
                    return None
                r["models"][model]["pinned"] = on
                return r
            n += model in (update(self.store, f"cache/{a}", f) or {}).get("models", {})
        return n

    def find(self, text):
        return self.hub.search(text.strip()[:80]) if len(text.strip()) >= 3 else []

    def look(self, model):
        if not re.fullmatch(r"\w[\w.-]*/\w[\w.-]*", model):
            raise ValueError("a model looks like Qwen/Qwen3-4B")
        mine = next((m for m in self.listing() if m["model"] == model), None)
        if mine and mine["copies"]:
            return {"model": model, "exists": True, "gb": mine["gb"], "ready": True}
        try:
            return {"model": model, "exists": True, "gb": round(self.hub.size_gb(model), 1), "ready": False}
        except KeyError:
            return {"model": model, "exists": False, "gb": None, "ready": False}
        except ModelHubDown:
            return {"model": model, "exists": None, "gb": None, "ready": False}

    def listing(self):
        """Merged over the accounts: the caller only learns how many copies there are."""
        out: dict[str, dict] = {}
        for a in self.p.accounts():
            for k, m in self._models(a).items():
                o = out.setdefault(k, {"model": k, "gb": m["gb"], "copies": 0, "in_use": 0, "last_used": 0, "pinned": False})
                o["copies"] += m["state"] == "ready"
                o["in_use"] += len(m.get("used_by", []))
                o["last_used"], o["pinned"] = max(o["last_used"], m["last_used"]), o["pinned"] or bool(m.get("pinned"))
        return sorted(out.values(), key=lambda o: -o["last_used"])
