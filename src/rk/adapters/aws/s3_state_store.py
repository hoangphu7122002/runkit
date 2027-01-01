"""Same contract on S3 conditional writes: works from a laptop with nothing deployed."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from botocore.exceptions import ClientError

from ...core.kernel.ports.state_store import Conflict


class S3StateStore:
    def __init__(self, bucket: str, prefix: str = "pool/state/", client=None):
        if client is None:
            import boto3
            client = boto3.client("s3")
        self.s3, self.b, self.p = client, bucket, prefix

    def get(self, key):
        try:
            r = self.s3.get_object(Bucket=self.b, Key=self.p + key)
        except self.s3.exceptions.NoSuchKey:
            return None, None
        return json.loads(r["Body"].read()), r["ETag"]

    def put(self, key, obj, version):
        cond = {"IfNoneMatch": "*"} if version is None else {"IfMatch": version}
        try:
            return self.s3.put_object(Bucket=self.b, Key=self.p + key, Body=json.dumps(obj).encode(),
                                      ContentType="application/json", **cond)["ETag"]
        except ClientError as e:
            if e.response["ResponseMetadata"]["HTTPStatusCode"] in (404, 409, 412):
                raise Conflict(key) from None
            raise

    def delete(self, key, version):
        try:
            self.s3.delete_object(Bucket=self.b, Key=self.p + key, IfMatch=version)
        except ClientError as e:
            if e.response["ResponseMetadata"]["HTTPStatusCode"] in (404, 409, 412):
                raise Conflict(key) from None
            raise

    def scan(self, prefix):
        pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.b, Prefix=self.p + prefix)
        keys = [o["Key"][len(self.p):] for p in pages for o in p.get("Contents", [])]
        with ThreadPoolExecutor(16) as ex:
            return {k: v for k, (v, _) in zip(keys, ex.map(self.get, keys)) if v}
