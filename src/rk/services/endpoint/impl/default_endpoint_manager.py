"""Endpoints and the keys of the apps that call them. Records: endpoints/<id>, keys/<hash>, usage/<day>/<endpoint id>,
calls/<day>/<key id>. The front reads them on every request, so a change here works within seconds."""
from __future__ import annotations

import hashlib
import re
import secrets

from ....core.endpoint.model.endpoint_spec import EndpointSpec
from ....core.endpoint.ports.endpoint_host import EndpointHost
from ....core.endpoint.rules.awake import day, percentile
from ....core.kernel.ports.state_store import StateStore, update
from ....core.pool.model.sandbox import AccountDown
from ....core.pool.ports.sandbox_provider import SandboxProvider

ON, WAITING = "on", "waiting"       # waiting: no account has credit; comes back by itself
LEAVE_USD, ENTER_USD = 1.0, 2.0     # leave an account under the first, enter one only above the second
KEY_PREFIX = "rks-"


def hashed(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class DefaultEndpointManager:
    def __init__(self, host: EndpointHost, provider: SandboxProvider, store: StateStore, clock, notifier, cache=None):
        self.h, self.p, self.store, self.clock, self.notifier, self.cache = host, provider, store, clock, notifier, cache

    # ---- endpoints ---------------------------------------------------------------------------------------

    def _credit(self) -> dict[str, float]:
        out = {}
        for a in self.p.accounts():
            if self.p.terms(a).quota:
                continue
            try:
                out[a] = self.p.credit_left(a)
            except AccountDown:
                continue
        return out

    def _place(self, spec: EndpointSpec, without: str = "") -> tuple[str, str] | None:
        """The account with the most credit that takes it: an endpoint has no known end, so it goes where there is room."""
        for _, a in sorted(((v, a) for a, v in self._credit().items() if a != without and v >= ENTER_USD), reverse=True):
            try:
                return a, self.h.deploy(a, spec.id, spec)
            except AccountDown:
                continue
        return None

    def serve(self, spec):
        old = self.store.get(f"endpoints/{spec.id}")[0]
        if old and old["spec"]["model"] != spec.model:
            raise ValueError(f"{old['spec']['model']} already has the name {spec.id}: stop it first")
        if old and old["state"] == ON:              # the same place, so the address stays and only the settings change
            place = old["account"], self.h.deploy(old["account"], spec.id, spec)
        else:
            place = self._place(spec)
        rec = {"id": spec.id, "spec": spec.to_dict(), "created": (old or {}).get("created") or self.clock(), "state": ON if place else WAITING,
               "account": place[0] if place else "", "url": place[1] if place else ""}
        try:
            self._fetch(rec)
        except ValueError:                  # no such model, or too big: leave nothing behind
            if not old and place:
                self.h.remove(place[0], spec.id)
            raise
        update(self.store, f"endpoints/{spec.id}", lambda _: rec)
        return self._view(rec)

    def _fetch(self, r) -> None:
        """The weights come on a cheap CPU machine now, not on the GPU at the first request."""
        if self.cache and r["account"]:
            why = self.cache.ensure(r["account"], [r["spec"]["model"]], f"serve-{r['id']}")
            if why not in ("", "warming"):
                raise ValueError(why)

    def stop(self, endpoint_id):
        r, v = self.store.get(f"endpoints/{endpoint_id}")
        if not r:
            raise KeyError(endpoint_id)
        if r["account"]:
            self.h.remove(r["account"], endpoint_id)       # first the thing that costs money, then the record of it
        self.store.delete(f"endpoints/{endpoint_id}", v)

    def _view(self, r) -> dict:
        spec, now = EndpointSpec(**r["spec"]), self.clock()
        u = self.store.get(f"usage/{day(now)}/{r['id']}")[0] or {}
        return {"id": r["id"], **r["spec"], "state": r["state"], "downloaded": bool(self.cache and r["account"] and self.cache.have(r["account"], [spec.model])), "created": r["created"], "awake": u.get("until", 0) > now, "waking": u.get("until", 0) > now and u.get("answered", 0) < u.get("woke", 0), "usd_per_hour": round(spec.usd_per_hour(), 2),
                "today": {k: u.get(k, 0) for k in ("requests", "errors", "wakes", "tokens_in", "tokens_out")} | {
                    "usd": round(max(u.get("awake_s", 0) - max(u.get("until", 0) - now, 0), 0) / 3600 * spec.usd_per_hour(), 3)},
                "speed": self._speed(u)}

    @staticmethod
    def _speed(u) -> dict:
        """Of today, awake requests only; `start_s` = the last wait for a sleeping model. first_s: streams, whole_s: the others."""
        r = lambda x: None if x is None else round(x, 2)  # noqa: E731
        return {k: {"p50": r(percentile(u.get(k, []), .5)), "p95": r(percentile(u.get(k, []), .95)), "n": len(u.get(k, []))} for k in ("first_s", "whole_s", "tokens_s")} | {
            "start_s": r((u.get("start_s") or [None])[-1])}

    def listing(self):
        return [self._view(r) for _, r in sorted(self.store.scan("endpoints/").items())]

    def guard(self):
        rows = self.store.scan("endpoints/")
        if not rows:
            return []
        credit, done = self._credit(), []
        for r in rows.values():
            here = r["account"]
            if r["state"] == ON and (here not in credit or credit[here] >= LEAVE_USD):      # silent: nothing known, nothing done
                continue
            spec = EndpointSpec(**r["spec"])
            place = self._place(spec, without=here)
            if r["state"] == WAITING and not place:
                continue
            new = {**r, "state": ON if place else WAITING, "account": place[0] if place else "", "url": place[1] if place else ""}
            update(self.store, f"endpoints/{r['id']}", lambda x, new=new: {**x, **new} if x else None)
            if here:
                self.h.remove(here, r["id"])
            if place:
                self._fetch(new)
            done.append(r["id"])
            self.notifier.send(f"🔀 {spec.model} moved: its credit was almost gone" if place and here else f"✅ {spec.model} answers again" if place else
                               f"💤 {spec.model} is off: no account has ${ENTER_USD:.0f} of credit. It returns with new credit")
        return done

    # ---- keys of apps ------------------------------------------------------------------------------------

    def new_key(self, app, requests_day=2000):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", app or ""):
            raise ValueError("app must be a short name of a-z, 0-9 and -")
        if not 1 <= int(requests_day) <= 100_000:
            raise ValueError("requests_day must be 1 to 100000")
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        h = hashed(key)
        self.store.put(f"keys/{h}", {"id": h[:12], "app": app, "created": self.clock(), "requests_day": int(requests_day)}, None)
        return {"id": h[:12], "app": app, "key": key, "requests_day": int(requests_day)}

    def keys(self):
        today = day(self.clock())
        rows = sorted(self.store.scan("keys/").values(), key=lambda r: r["created"])
        return [{**r, "requests_today": (self.store.get(f"calls/{today}/{r['id']}")[0] or {}).get("n", 0)} for r in rows]

    def drop_key(self, key_id):
        for k, r in self.store.scan("keys/").items():
            if r["id"] == key_id:
                return self.store.delete(k, self.store.get(k)[1])
        raise KeyError(key_id)
