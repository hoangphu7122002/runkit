"""Step Functions -> one step of a flow. An exception is the error the state machine sees: `Conflict` is tried again."""
from __future__ import annotations

from ..tick.lambda_handler import controller


def handler(event, context=None, ctl=None):
    print(event["op"], event["run"], (event.get("step") or {}).get("name", ""), event.get("item", ""))     # never the token
    return (ctl or controller()).fl.handle(event["op"], event)
