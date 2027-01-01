"""Runs one function step: in a Lambda (handler) or in a container (RK_EVENT). Reads and writes S3, knows nothing else.
The answer is a file: {"ok", "result" | "error"}. The tick finds it; S3 wakes the tick."""
from __future__ import annotations

import io
import json
import os
import signal
import traceback

from .functions import FUNCTIONS


class Files:
    """Only below pool/: a step cannot reach anything else of the bucket."""
    def __init__(self, bucket, client=None):
        if client is None:
            import boto3
            client = boto3.client("s3")
        self.s3, self.b = client, bucket

    @staticmethod
    def _ok(key):
        if not key.startswith("pool/") or ".." in key:
            raise ValueError(f"{key} is outside pool/")
        return key

    def list(self, prefix):
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.b, Prefix=self._ok(prefix)):
            yield from (o["Key"] for o in page.get("Contents", []))

    def lines(self, key):
        return self.s3.get_object(Bucket=self.b, Key=self._ok(key))["Body"].iter_lines()

    def write(self, key, chunks):
        """In parts while it reads: the size of the file does not matter."""
        self.s3.upload_fileobj(_Reader(chunks), self.b, self._ok(key))


class _Reader(io.RawIOBase):
    def __init__(self, chunks):
        self.it, self.buf = iter(chunks), b""

    def readable(self):
        return True

    def read(self, n=-1):
        parts, size = [self.buf], len(self.buf)
        while n < 0 or size < n:
            c = next(self.it, None)
            if c is None:
                break
            parts.append(c)
            size += len(c)
        data = b"".join(parts)
        cut = len(data) if n < 0 else n
        self.buf = data[cut:]
        return data[:cut]


def run(event, files):
    key = event["key"]
    try:
        f = FUNCTIONS.get(event["function"])
        if f is None:
            raise ValueError(f"no function {event['function']!r}; there are: {', '.join(FUNCTIONS)}")
        out = {"ok": True, "result": f(event.get("with") or {}, files, key.rsplit("/", 1)[0] + "/")}
    except Exception as e:
        traceback.print_exc()
        out = {"ok": False, "error": f"{e}"[:500] if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"[:500]}
    files.write(key, [json.dumps(out).encode()])
    print(json.dumps({"function": event["function"], "ok": out["ok"]}))
    return {"ok": out["ok"]}


def handler(event, context=None, files=None):
    return run(event, files or Files(os.environ["RK_BUCKET"]))


def main():
    event, files = json.loads(os.environ["RK_EVENT"]), Files(os.environ["RK_BUCKET"])

    def leave(*_):          # Spot takes the machine back
        files.write(event["key"], [json.dumps({"ok": False, "error": "the machine was taken back: retry the flow"}).encode()])
        os._exit(1)
    signal.signal(signal.SIGTERM, leave)
    run(event, files)


if __name__ == "__main__":
    main()
