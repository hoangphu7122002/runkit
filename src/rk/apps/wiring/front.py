"""Starts the front on AWS: python -m rk.apps.wiring.front (src/rk/apps/front/run.sh)."""
from __future__ import annotations

import json
import os
from http.server import ThreadingHTTPServer


def main() -> None:
    import boto3

    from ...adapters.aws.dynamo_state_store import DynamoStateStore
    from ..front.server import Front, handler_for
    raw = boto3.client("ssm").get_parameter(Name=os.environ["RK_FRONT_PARAM"], WithDecryption=True)["Parameter"]["Value"]
    front = Front(DynamoStateStore(os.environ["RK_TABLE"]), json.loads(raw)["proxy"])
    ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PORT", 8080))), handler_for(front)).serve_forever()


if __name__ == "__main__":
    main()
