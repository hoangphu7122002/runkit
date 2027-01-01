"""Runs a compiled state machine in this process: tests and the demo page walk the same JSON that AWS gets.

`machines` = flow name -> state machine, `handle(op, event)` = the flow Lambda. Nothing moves until step() or an answer."""
from __future__ import annotations

import itertools


class Failed(Exception):
    def __init__(self, error, cause=""):
        super().__init__(error)
        self.error = {"Error": error, "Cause": cause}


def _pick(template, data, context):
    if isinstance(template, dict):
        return {(k[:-2] if k.endswith(".$") else k): _path(v, data, context) if k.endswith(".$") else _pick(v, data, context) for k, v in template.items()}
    return template


def _path(p, data, context):
    src, rest = (context, p[2:]) if p.startswith("$$") else (data, p[1:])
    for k in filter(None, rest.split(".")):
        src = src[k]
    return src


class FakeFlowRunner:
    def __init__(self, machines: dict[str, dict], handle=None):
        self.machines, self.handle = machines, handle
        self.runs: dict[str, dict] = {}
        self.waits: dict[str, list] = {}            # token -> [answer or None]
        self._n = itertools.count(1)
        self.calls: list[str] = []

    def start(self, flow, version, execution, body):
        if execution not in self.runs:
            self.runs[execution] = {"state": "running", "gen": self._machine(self.machines[flow], dict(body), {})}
        return execution, version or 1

    def status(self, handle):
        return self.runs[handle]["state"]

    def stop(self, handle):
        if self.runs[handle]["state"] == "running":
            self.runs[handle]["state"] = "stopped"

    def answer(self, token, body):
        if token not in self.waits:
            return False
        self.waits[token][0] = body
        return True

    def step(self, rounds=50):
        """Every execution goes as far as it can."""
        for r in list(self.runs.values()):
            for _ in range(rounds):
                if r["state"] != "running":
                    break
                try:
                    next(r["gen"])
                except StopIteration:
                    r["state"] = "succeeded"
                except Failed:
                    r["state"] = "failed"

    def _machine(self, m, data, context):
        name = m["StartAt"]
        while name:
            s = m["States"][name]
            self.calls.append(name)
            try:
                if s["Type"] == "Fail":
                    raise Failed(s["Error"], s.get("Cause", ""))
                if s["Type"] == "Choice":
                    c = s["Choices"][0]
                    name = c["Next"] if _path(c["Variable"], data, context) is c["BooleanEquals"] else s["Default"]
                    continue
                out = yield from getattr(self, "_" + s["Type"].lower())(s, data, context)
                if "ResultSelector" in s:
                    out = _pick(s["ResultSelector"], out, context)
                if s.get("ResultPath", "$") == "$":
                    data = out
                elif s["ResultPath"]:
                    data = {**data, s["ResultPath"][2:]: out}
            except Failed as e:
                if s["Type"] == "Fail" or "Catch" not in s:
                    raise
                data = {**data, s["Catch"][0]["ResultPath"][2:]: e.error}
                name = s["Catch"][0]["Next"]
                continue
            name = s.get("Next")
        return data

    def _pass(self, s, data, context):
        return s.get("Result", data)
        yield

    def _task(self, s, data, context):
        token = f"token-{next(self._n)}"
        body = _pick(s["Parameters"]["Payload"], data, {**context, "Task": {"Token": token}})
        waits = s["Resource"].endswith(".waitForTaskToken")
        if waits:
            self.waits[token] = [None]
        try:
            out = self.handle(body["op"], body)
        except Exception as e:
            self.waits.pop(token, None)
            raise Failed(type(e).__name__, f'{{"errorMessage": "{e}", "errorType": "{type(e).__name__}"}}') from None
        if not waits:
            return {"Payload": out}
        while self.waits[token][0] is None:
            yield
        return self.waits.pop(token)[0]

    def _together(self, gens):
        gens, out = dict(enumerate(gens)), {}
        while gens:
            for i, g in list(gens.items()):
                try:
                    next(g)
                except StopIteration as e:
                    out[i] = e.value
                    del gens[i]
            if gens:
                yield
        return [out[i] for i in sorted(out)]

    def _map(self, s, data, context):
        items = _path(s["ItemsPath"], data, context)
        ctx = [{**context, "Map": {"Item": {"Value": v}}} for v in items]
        return (yield from self._together([self._machine(s["ItemProcessor"], _pick(s["ItemSelector"], data, c), c) for c in ctx]))

    def _parallel(self, s, data, context):
        return (yield from self._together([self._machine(b, dict(data), context) for b in s["Branches"]]))


class FakePlaces:
    """Function steps that answer at once (`auto`) or when a test says so."""
    def __init__(self, functions=None, ecs=True):
        self.ecs, self.functions, self.ran, self.files = ecs, functions or {}, [], {}

    def run(self, place, event, memory_gib):
        self.ran.append((place, event))
        f = self.functions.get(event["function"])
        if f:
            try:
                self.files[event["key"]] = {"ok": True, "result": f(event["with"])}
            except Exception as e:
                self.files[event["key"]] = {"ok": False, "error": str(e)}

    def result(self, key):
        return self.files.get(key)
