"""A flow -> Amazon States Language. Every state calls one Lambda; the data stays in our records, only the run id travels.

job       plan (how many items) -> Map, one wait per item -> done (too many failed?)
function  wait -> done        approve   wait -> done        check   ask -> Choice        parallel  Parallel"""
from __future__ import annotations

from ...core.flow.model.flow import Flow

LAMBDA = "arn:aws:states:::lambda:invoke"
FN = "${flow_lambda}"                # filled in by Terraform
WAIT_S = 14 * 86400                  # a wait has no end by default; ours ends earlier, by the tick
RETRY = [{"ErrorEquals": ["Lambda.ServiceException", "Lambda.AWSLambdaException", "Lambda.SdkClientException", "Lambda.TooManyRequestsException",
                          "Conflict"], "IntervalSeconds": 3, "MaxAttempts": 5, "BackoffRate": 2, "JitterStrategy": "FULL"}]
CATCH = [{"ErrorEquals": ["States.ALL"], "ResultPath": "$.error", "Next": "failed"}]


def _ask(op: str, step: dict | None = None, **more) -> dict:
    return {"Type": "Task", "Resource": LAMBDA, "Retry": RETRY, "ResultPath": None, **more,
            "Parameters": {"FunctionName": FN, "Payload": {"op": op, "run.$": "$.run", **({"step": step} if step else {})}}}


def _wait(step: dict, item=None) -> dict:
    s = _ask("start", step)
    s |= {"Resource": LAMBDA + ".waitForTaskToken", "TimeoutSeconds": WAIT_S}
    s["Parameters"]["Payload"] |= {"token.$": "$$.Task.Token", **({"item.$": "$.item"} if item is None else {"item": item})}
    return s


def _chain(steps: list[dict]) -> list[tuple[str, dict]]:
    out = []
    for s in steps:
        n, kind = s["name"], s["kind"]
        if kind == "parallel":
            out.append((n, {"Type": "Parallel", "ResultPath": None, "Branches": [_machine(b) for b in s["branches"]]}))
        elif kind == "job":
            if s.get("split"):
                out.append((f"{n}: trial", _wait(s, "trial")))
            plan = _ask("plan", s, ResultPath="$.plan")
            plan["ResultSelector"] = {"items.$": "$.Payload.items"}
            one = {**_wait(s), "End": True}
            out += [(f"{n}: plan", plan),
                    (n, {"Type": "Map", "ItemsPath": "$.plan.items", "MaxConcurrency": 40, "ResultPath": None,
                         "ItemSelector": {"run.$": "$.run", "item.$": "$$.Map.Item.Value"},
                         "ItemProcessor": {"ProcessorConfig": {"Mode": "INLINE"}, "StartAt": f"{n}: one", "States": {f"{n}: one": one}}}),
                    (f"{n}: done", _ask("done", s))]
        elif kind == "check":
            ask = _ask("check", s, ResultPath="$.check")
            ask["ResultSelector"] = {"ok.$": "$.Payload.ok"}
            out += [(n, ask), (f"{n}?", {"Type": "Choice", "Choices": [{"Variable": "$.check.ok", "BooleanEquals": True, "Next": ""}],
                                         "Default": f"{n}: no"})]
        else:
            out += [(n, _wait(s, "0")), (f"{n}: done", _ask("done", s))]
    return out


def _machine(steps: list[dict], top: bool = False) -> dict:
    chain = _chain(steps)
    if top:
        chain.append(("finish", _ask("finish")))
    elif chain[-1][1]["Type"] == "Choice":
        chain.append((f"{chain[-1][0]} yes", {"Type": "Pass"}))
    states = {}
    for i, (name, s) in enumerate(chain):
        nxt = chain[i + 1][0] if i + 1 < len(chain) else None
        if s["Type"] == "Choice":
            s["Choices"][0]["Next"] = nxt
            states[s["Default"]] = {"Type": "Fail", "Error": "CheckFailed", "Cause": name.rstrip("?")} if not top else \
                {"Type": "Pass", "Result": {"Error": "CheckFailed", "Cause": name.rstrip("?")}, "ResultPath": "$.error", "Next": "failed"}
        else:
            s |= {"Next": nxt} if nxt else {"End": True}
            if top and s["Type"] != "Pass":
                s["Catch"] = CATCH
        states[name] = s
    if top:
        fail = _ask("fail")
        fail["Parameters"]["Payload"]["error.$"] = "$.error"
        states |= {"failed": {**fail, "Next": "stop"}, "stop": {"Type": "Fail", "Error": "FlowFailed", "Cause": "see the flow in rk"}}
    return {"StartAt": chain[0][0], "States": states}


def compile_flow(flow: Flow) -> dict:
    return {"Comment": f"{flow.name}: made from flows/ by `rk flow build`, do not edit", **_machine(flow.steps, top=True)}
