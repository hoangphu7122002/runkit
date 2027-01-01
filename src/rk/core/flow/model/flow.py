"""A flow file, checked once. Steps run top to bottom; what a step needs from an earlier one is written `$step.key`."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

KINDS = ("job", "function", "check", "approve", "parallel")
COMMON = {"name"}
FIELDS = {"job": {"job", "split", "tolerate", "inputs", "env", "only"}, "function": {"function", "with", "place", "minutes", "memory_gib"},
          "check": {"check"}, "approve": {"approve", "hours"}, "parallel": {"parallel"}}
TYPES = ("job", "jobs", "text", "number")
PLACES = ("auto", "lambda", "ecs")
NAME = re.compile(r"[a-z][a-z0-9-]{0,17}")      # 18: a job id is <flow run>-<step>-<item>, at most 51 characters
REF = re.compile(r"\$([a-z][a-z0-9_-]*)(?:\.([A-Za-z0-9_]+))?")
CHECK = re.compile(r"(\$[a-z][a-z0-9_.-]*[A-Za-z0-9_]*)\s*(>=|<=|>|<|==)\s*(\$?[A-Za-z0-9_.-]+)")


class FlowError(ValueError):
    """The flow file is wrong; the text says where."""


@dataclass
class Flow:
    name: str
    steps: list[dict]
    params: dict = field(default_factory=dict)       # name -> a default value, or {type, default?, help?}; without a default it must be given
    max_usd: float = 10.0
    about: str = ""

    def outline(self) -> list[dict]:
        return [{"name": s["name"], "kind": s["kind"], **({"split": True} if s.get("split") else {})} for s in walk(self.steps)]

    def to_dict(self) -> dict:
        return {"name": self.name, "steps": self.steps, "params": self.params, "max_usd": self.max_usd, "about": self.about}


def kind_of(p) -> str:
    return p["type"] if isinstance(p, dict) else "number" if isinstance(p, (int, float)) and not isinstance(p, bool) else "text"


def needed(p) -> bool:
    return isinstance(p, dict) and "default" not in p


def walk(steps):
    for s in steps:
        if s["kind"] == "parallel":
            for branch in s["branches"]:
                yield from walk(branch)
        else:
            yield s


def refs(value) -> list[tuple[str, str]]:
    if isinstance(value, str):
        m = REF.fullmatch(value)
        return [(m[1], m[2] or "")] if m else []
    if isinstance(value, dict):
        value = list(value.values())
    return [r for v in value for r in refs(v)] if isinstance(value, list) else []


def parse(d: dict, file: str = "") -> Flow:
    at = f"{file}: " if file else ""
    if not isinstance(d, dict) or set(d) - {"name", "steps", "params", "max_usd", "about"}:
        raise FlowError(f"{at}a flow has name, about, params, max_usd and steps")
    name = str(d.get("name", ""))
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", name):
        raise FlowError(f"{at}bad name {name!r}: lower case letters, digits, dashes")
    params = d.get("params") or {}
    for k, v in params.items():
        if isinstance(v, dict) and (v.get("type") not in TYPES or set(v) - {"type", "default", "help"}):
            raise FlowError(f"{at}parameter {k}: type must be one of {', '.join(TYPES)}; default and help may follow")
    usd = d.get("max_usd", 10)
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not 0 < usd <= 120:
        raise FlowError(f"{at}max_usd must be a number, above 0 and at most 120")
    steps = _steps(d.get("steps"), at, set(params), set())
    return Flow(name, steps, params, float(usd), str(d.get("about", "")))


def _steps(raw, at, params, seen) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise FlowError(f"{at}steps must be a list with at least one step")
    out = []
    for i, s in enumerate(raw):
        kind = next((k for k in KINDS if isinstance(s, dict) and k in s), None)
        if kind is None:
            raise FlowError(f"{at}step {i + 1}: one of {', '.join(KINDS)} is needed")
        if kind == "parallel":
            branches = s["parallel"]
            if set(s) - {"parallel", "name"} or not isinstance(branches, list) or len(branches) < 2:
                raise FlowError(f"{at}step {i + 1}: parallel is a list of at least two branches, each a list of steps")
            before, done = set(seen), []
            for b in branches:          # a branch cannot use the results of another one
                mine = set(before)
                done.append(_steps(b, at, params, mine))
                if (mine - before) & (seen - before):
                    raise FlowError(f"{at}two steps have the same name: {', '.join(sorted((mine - before) & (seen - before)))}")
                seen |= mine
            out.append({"kind": "parallel", "name": str(s.get("name") or f"parallel-{i + 1}"), "branches": done})
            continue
        name = str(s.get("name") or (s["function"] if kind == "function" else "run" if kind == "job" else kind))
        where = f"{at}step {name}: "
        if not NAME.fullmatch(name):
            raise FlowError(f"{where}a name has at most 18 lower case letters, digits, dashes")
        if name in seen or name in params:
            raise FlowError(f"{where}the name is used twice")
        extra = set(s) - FIELDS[kind] - COMMON
        if extra:
            raise FlowError(f"{where}unknown {', '.join(sorted(extra))}; {kind} knows {', '.join(sorted(FIELDS[kind]))}")
        step = {**s, "kind": kind, "name": name}
        if kind == "check":
            m = CHECK.fullmatch(str(s["check"]))
            if not m:
                raise FlowError(f"{where}write it as `$step.key >= 0.5`")
            step |= {"left": m[1], "op": m[2], "right": m[3] if m[3].startswith("$") else float(m[3])}
        if kind == "function" and s.get("place", "auto") not in PLACES and not refs(s["place"]):
            raise FlowError(f"{where}place must be one of {', '.join(PLACES)}; work that needs Modal is a job")
        if kind == "job" and "split" in s and not isinstance(s["split"], dict):
            raise FlowError(f"{where}split is a map: target_minutes, max_shards")
        for r, _ in refs({k: v for k, v in step.items() if k not in ("check",)}):
            if r not in params and r not in seen:
                raise FlowError(f"{where}${r} is neither a parameter nor an earlier step")
        seen.add(name)
        out.append(step)
    return out
