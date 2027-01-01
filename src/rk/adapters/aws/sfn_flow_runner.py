"""FlowRunner on Step Functions. Machines are named <prefix><flow> and made by Terraform from flows/."""
from __future__ import annotations

import json

from botocore.exceptions import ClientError

STATES = {"RUNNING": "running", "PENDING_REDRIVE": "running", "SUCCEEDED": "succeeded", "ABORTED": "stopped"}
OVER = ("TaskTimedOut", "TaskDoesNotExist", "InvalidToken")


class SfnFlowRunner:
    def __init__(self, prefix_arn: str, client=None):
        if client is None:
            import boto3
            client = boto3.client("stepfunctions")
        self.c, self.prefix = client, prefix_arn         # arn:aws:states:<region>:<account>:stateMachine:rkgw-flow-

    def start(self, flow, version, execution, body):
        arn = self.prefix + flow
        if version is None:         # pinned from the first second: a deploy in the middle changes nothing for this run
            vs = self.c.list_state_machine_versions(stateMachineArn=arn, maxResults=1)["stateMachineVersions"]
            version = int(vs[0]["stateMachineVersionArn"].rsplit(":", 1)[1]) if vs else None
        name = f"{arn}:{version}" if version else arn
        try:
            return self.c.start_execution(stateMachineArn=name, name=execution, input=json.dumps(body))["executionArn"], version
        except ClientError as e:
            if e.response["Error"]["Code"] in ("StateMachineDoesNotExist", "ResourceNotFound"):
                raise ValueError(f"flow {flow} version {version} is not deployed") from None
            raise

    def status(self, handle):
        return STATES.get(self.c.describe_execution(executionArn=handle)["status"], "failed")

    def stop(self, handle):
        try:
            self.c.stop_execution(executionArn=handle, cause="stopped in rk")
        except ClientError as e:
            if e.response["Error"]["Code"] != "ExecutionDoesNotExist":
                raise

    def answer(self, token, body):
        try:
            self.c.send_task_success(taskToken=token, output=json.dumps(body))
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] in OVER:     # answered before, or the execution is gone
                return False
            raise
