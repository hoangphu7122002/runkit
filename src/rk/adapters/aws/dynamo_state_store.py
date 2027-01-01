"""One table: pk = kind (jobs, runs, accounts, cache), sk = id, body = JSON, ver = version for compare-and-swap."""
from __future__ import annotations

import json
from decimal import Decimal

from botocore.exceptions import ClientError

from ...core.kernel.ports.state_store import Conflict


class DynamoStateStore:
    def __init__(self, table: str, resource=None):
        if resource is None:
            import boto3
            resource = boto3.resource("dynamodb")
        self.t = resource.Table(table)

    @staticmethod
    def _k(key: str) -> dict:
        kind, _, rest = key.partition("/")
        return {"pk": kind, "sk": rest}

    def get(self, key):
        i = self.t.get_item(Key=self._k(key), ConsistentRead=True).get("Item")
        return (json.loads(i["body"]), int(i["ver"])) if i else (None, None)

    def put(self, key, obj, version):
        new = (version or 0) + 1
        cond = {"ConditionExpression": "attribute_not_exists(pk)"} if version is None else \
            {"ConditionExpression": "ver = :v", "ExpressionAttributeValues": {":v": Decimal(version)}}
        try:
            self.t.put_item(Item={**self._k(key), "ver": Decimal(new), "body": json.dumps(obj)}, **cond)
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise Conflict(key) from None
            raise
        return new

    def delete(self, key, version):
        try:
            self.t.delete_item(Key=self._k(key), ConditionExpression="ver = :v", ExpressionAttributeValues={":v": Decimal(version)})
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise Conflict(key) from None
            raise

    def scan(self, prefix):
        from boto3.dynamodb.conditions import Key
        kind, _, rest = prefix.partition("/")
        cond = Key("pk").eq(kind) & Key("sk").begins_with(rest) if rest else Key("pk").eq(kind)
        kw, out = {"KeyConditionExpression": cond, "ConsistentRead": True}, {}
        while True:
            r = self.t.query(**kw)
            out.update({f"{kind}/{i['sk']}": json.loads(i["body"]) for i in r["Items"]})
            if "LastEvaluatedKey" not in r:
                return out
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]
