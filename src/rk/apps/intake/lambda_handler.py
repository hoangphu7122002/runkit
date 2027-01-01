"""SQS -> the job queue, for many jobs at once from another program (switched on in Terraform). A message is {"id", "spec"}.
The id makes a second delivery harmless. Jobs only wait in the queue here: the tick starts them."""
from __future__ import annotations

import json
import traceback

from ...core.job.model.job_spec import JobSpec
from ..tick.lambda_handler import controller


def handler(event, context=None, ctl=None):
    bad = []
    for m in event["Records"]:
        try:
            b = json.loads(m["body"])
            (ctl or controller()).j.submit(JobSpec.from_dict(b["spec"]), b["id"])
        except Exception:
            traceback.print_exc()           # after some deliveries it lands in the queue for failures
            bad.append({"itemIdentifier": m["messageId"]})
    return {"batchItemFailures": bad}
