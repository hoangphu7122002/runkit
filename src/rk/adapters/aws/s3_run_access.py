"""Links for one run on a machine that may hold no key: GET links for the files it needs and one POST form that writes
only under pool/jobs/<job>/. All of it lies in access.json on our bucket; the machine gets a single GET link to that file.

A link dies with the credentials that signed it, so temporary ones (the role of a Lambda) are refused."""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor

from ...core.pool.model.sandbox import NoCapacity

MAX_OBJECT = 5 * 1024**3        # S3: one upload
MAX_READS = 5000


class S3RunAccess:
    def __init__(self, bucket: str, client=None, key: tuple[str, str] | None = None, region: str = "ap-southeast-1"):
        self.b = bucket
        if client is None:
            import boto3
            from botocore.config import Config
            kw = {"aws_access_key_id": key[0], "aws_secret_access_key": key[1]} if key else {}
            s = boto3.Session(region_name=region, **kw)
            got = s.get_credentials()
            # the regional address: a link to the global one is redirected, and a redirected POST is lost
            client = None if got is None or got.token else s.client(
                "s3", endpoint_url=f"https://s3.{region}.amazonaws.com",
                config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
        self.s3 = client

    def _keys(self, prefix: str) -> list[str]:
        pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.b, Prefix=prefix)
        return [o["Key"] for p in pages for o in p.get("Contents", [])]

    def _get(self, key: str, seconds: int) -> str:
        return self.s3.generate_presigned_url("get_object", Params={"Bucket": self.b, "Key": key}, ExpiresIn=seconds)

    def _latest(self, home: str) -> dict:
        try:
            return json.loads(self.s3.get_object(Bucket=self.b, Key=home + "ckpt/latest.json")["Body"].read())
        except self.s3.exceptions.NoSuchKey:
            return {"entries": []}

    @staticmethod
    def _home(run_id: str) -> tuple[str, int]:
        job, n = run_id.rsplit("-", 1)
        return f"pool/jobs/{job}/", int(n)

    def grant(self, run_id, body, reads, folders, seconds):
        if self.s3 is None:
            raise NoCapacity("no lasting AWS key to sign links with (signer_key_id and signer_secret in the settings)")
        home, n = self._home(run_id)
        latest = self._latest(home)
        entries = latest["entries"]
        keys = [*reads, *(k for f in folders for k in self._keys(f)), *(f"{home}{e['prefix']}/{f}" for e in entries for f in e["files"])]
        if len(keys) > MAX_READS:
            raise NoCapacity(f"{len(keys)} input files, more than {MAX_READS}")
        post = self.s3.generate_presigned_post(self.b, home + "${filename}", ExpiresIn=seconds,
                                               Conditions=[["content-length-range", 0, MAX_OBJECT]])
        # latest.json as it is now, not a link: a run that was just stopped can still move it for some seconds, and then
        # it would name files this run has no link for (seen live)
        access = {**body, "prefix": home, "latest": latest if entries else None, "get": {k: self._get(k, seconds) for k in keys}, "post": post}
        key = f"{home}attempt-{n}/access.json"
        self.s3.put_object(Bucket=self.b, Key=key, Body=json.dumps(access).encode())
        return self._get(key, seconds)

    def tidy(self, run_id):
        """The run could not delete anything. Uploads of a later attempt are left alone."""
        home, n = self._home(run_id)
        used = {e["prefix"] for e in self._latest(home)["entries"]}
        old = [f"{home}attempt-{n}/access.json"]
        for k in self._keys(home + "ckpt/a"):
            m = re.match(r"ckpt/a(\d+)-[^/]*", k[len(home):])
            if m and int(m[1]) <= n and m[0] not in used:
                old.append(k)
        with ThreadPoolExecutor(8) as ex:
            list(ex.map(lambda k: self.s3.delete_object(Bucket=self.b, Key=k), old))
