from __future__ import annotations

import json


class S3RunFiles:
    def __init__(self, bucket: str, client=None):
        if client is None:
            import boto3
            client = boto3.client("s3")
        self.s3, self.b = client, bucket

    def _get(self, key, **kw):
        from botocore.exceptions import ClientError
        try:
            return self.s3.get_object(Bucket=self.b, Key=key, **kw)["Body"].read()
        except ClientError as e:
            if e.response["Error"]["Code"] in ("NoSuchKey", "404", "InvalidRange"):
                return None
            raise

    @staticmethod
    def _run(run_id):
        job, n = run_id.rsplit("-", 1)
        return f"pool/jobs/{job}/attempt-{n}/"

    def result(self, run_id):
        d = self._get(self._run(run_id) + "result.json")
        return json.loads(d) if d else None

    def heartbeat(self, run_id):
        d = self._get(self._run(run_id) + "heartbeat.json")
        return json.loads(d) if d else None

    def log_tail(self, run_id, n_bytes=20_000):
        return (self._get(self._run(run_id) + "run.log", Range=f"bytes=-{n_bytes}") or b"").decode("utf-8", "replace")

    def output(self, job_id, path):
        return self._get(f"pool/jobs/{job_id}/out/{path}")

    def outputs(self, job_id):
        pre = f"pool/jobs/{job_id}/out/"
        pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.b, Prefix=pre)
        return [{"path": o["Key"][len(pre):], "bytes": o["Size"]} for p in pages for o in p.get("Contents", [])]

    def drop_checkpoints(self, job_id):
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.b, Prefix=f"pool/jobs/{job_id}/ckpt/"):
            keys = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if keys:
                bad = self.s3.delete_objects(Bucket=self.b, Delete={"Objects": keys, "Quiet": True}).get("Errors")
                if bad:
                    raise RuntimeError(f"{len(bad)} checkpoint files not deleted: {bad[0]['Code']}")
