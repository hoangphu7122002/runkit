"""Values of a run: `$param` and `$step.key` become what they stand for."""
from __future__ import annotations

import operator

from ..model.flow import REF, Flow, FlowError, kind_of, needed

OPS = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt, "==": operator.eq}


def resolve(value, params: dict, results: dict):
    if isinstance(value, str):
        m = REF.fullmatch(value)
        if not m:
            return value
        name, key = m[1], m[2]
        if name in results:
            if key and key not in results[name]:
                raise FlowError(f"{value}: step {name} gave {', '.join(results[name]) or 'nothing'}")
            return results[name][key] if key else results[name]
        if name in params and not key:
            return params[name]
        raise FlowError(f"{value} has no value")
    if isinstance(value, dict):
        return {k: resolve(v, params, results) for k, v in value.items()}
    return [resolve(v, params, results) for v in value] if isinstance(value, list) else value


def passes(step: dict, params: dict, results: dict) -> tuple[bool, float]:
    a, b = (resolve(step[k], params, results) for k in ("left", "right"))
    try:
        return OPS[step["op"]](float(a), float(b)), float(a)
    except (TypeError, ValueError):
        raise FlowError(f"{step['check']}: {a!r} and {b!r} are not both numbers") from None


def fill(flow: Flow, given: dict) -> dict:
    """Parameters of one run: given ones over defaults."""
    extra = set(given) - set(flow.params)
    if extra:
        raise FlowError(f"{flow.name} has no parameter {', '.join(sorted(extra))}; it has {', '.join(flow.params) or 'none'}")
    need = [k for k, v in flow.params.items() if needed(v) and k not in given]
    if need:
        raise FlowError(f"{flow.name} needs {', '.join(need)}")
    out = {**{k: v["default"] if isinstance(v, dict) else v for k, v in flow.params.items() if not needed(v)}, **given}
    for k, v in flow.params.items():
        kind, x = kind_of(v), out[k]
        if kind == "number" and (isinstance(x, bool) or not isinstance(x, (int, float))):
            raise FlowError(f"{k} must be a number, not {x!r}")
        if kind == "job" and not isinstance(x, dict) or kind == "jobs" and not (isinstance(x, list) and x and all(isinstance(j, dict) for j in x)):
            raise FlowError(f"{k} must be {'a job' if kind == 'job' else 'a list of jobs'}")
    return out
