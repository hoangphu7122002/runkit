"""Places for function steps: a Lambda, and (switched on in Terraform) a Fargate task that runs the same code."""
from __future__ import annotations

import json

from ...core.flow.rules.place import size

# the public Python image, our zip from S3, one dependency; no image of our own to build and store
BOOT = ("pip install -q --no-cache-dir --root-user-action=ignore boto3 && python -c \"import boto3,os,zipfile;"
        "boto3.client('s3').download_file(os.environ['RK_BUCKET'],os.environ['RK_CODE_KEY'],'/tmp/c.zip');"
        "zipfile.ZipFile('/tmp/c.zip').extractall('/tmp/c')\" && cd /tmp/c && python -m rk.apps.light.main")


class AwsPlaces:
    def __init__(self, bucket: str, light: str, ecs: dict | None = None, clients=None):
        """ecs: cluster, task, subnets, security_group, code_key"""
        self._c, self.b, self.light, self.cfg = clients or {}, bucket, light, ecs

    def _client(self, name):
        if name not in self._c:
            import boto3
            self._c[name] = boto3.client(name)
        return self._c[name]

    @property
    def ecs(self) -> bool:
        return bool(self.cfg)

    def run(self, place, event, memory_gib):
        if place == "lambda":
            self._client("lambda").invoke(FunctionName=self.light, InvocationType="Event", Payload=json.dumps(event))
            return
        cpu, gib = size(memory_gib)
        env = [{"name": "RK_EVENT", "value": json.dumps(event)}, {"name": "RK_BUCKET", "value": self.b},
               {"name": "RK_CODE_KEY", "value": self.cfg["code_key"]}]
        r = self._client("ecs").run_task(
            cluster=self.cfg["cluster"], taskDefinition=self.cfg["task"], count=1, clientToken=event["key"].replace("/", "-")[-64:],
            capacityProviderStrategy=[{"capacityProvider": "FARGATE_SPOT", "weight": 1}], startedBy="rk-flow",
            networkConfiguration={"awsvpcConfiguration": {"subnets": self.cfg["subnets"], "securityGroups": [self.cfg["security_group"]],
                                                          "assignPublicIp": "ENABLED"}},
            overrides={"cpu": str(cpu * 1024), "memory": str(gib * 1024),
                       "containerOverrides": [{"name": "light", "command": ["sh", "-c", BOOT], "environment": env}]})
        if r.get("failures"):
            raise ValueError(f"ECS did not take the step: {r['failures'][0].get('reason')}")

    def result(self, key):
        from botocore.exceptions import ClientError
        try:
            return json.loads(self._client("s3").get_object(Bucket=self.b, Key=key)["Body"].read())
        except ClientError as e:
            if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise
