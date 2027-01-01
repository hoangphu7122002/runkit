"""The few S3 calls this project uses, on a folder. The worker, the run files and the light functions cannot tell the difference."""
from __future__ import annotations

import io
import os
import shutil
import tempfile
from pathlib import Path

from botocore.exceptions import ClientError


class NoSuchKey(ClientError):
    def __init__(self, key):
        super().__init__({"Error": {"Code": "NoSuchKey", "Message": key}}, "GetObject")


class _Body(io.BytesIO):
    def iter_lines(self):
        for line in self:
            yield line.rstrip(b"\r\n")


class _Exceptions:
    NoSuchKey = NoSuchKey


class FolderS3:
    exceptions = _Exceptions

    def __init__(self, root):
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise ValueError(f"{key} is outside the store")
        return p

    def _write(self, key, fill):
        """A reader sees the old file or the new one, never half of it."""
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                fill(f)
            os.replace(tmp, p)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def put_object(self, Bucket, Key, Body):
        self._write(Key, lambda f: f.write(Body if isinstance(Body, bytes) else Body.encode()))

    def get_object(self, Bucket, Key, Range=None):
        try:
            data = self._path(Key).read_bytes()
        except (FileNotFoundError, IsADirectoryError):
            raise NoSuchKey(Key) from None
        return {"Body": _Body(data[-int(Range.removeprefix("bytes=-")):] if Range else data)}

    def upload_file(self, Filename, Bucket, Key):
        with open(Filename, "rb") as src:
            self._write(Key, lambda f: shutil.copyfileobj(src, f))

    def upload_fileobj(self, Fileobj, Bucket, Key):
        self._write(Key, lambda f: [f.write(c) for c in iter(lambda: Fileobj.read(1 << 20), b"")])

    def download_file(self, Bucket, Key, Filename):
        try:
            shutil.copyfile(self._path(Key), Filename)
        except FileNotFoundError:
            raise NoSuchKey(Key) from None

    def _list(self, prefix):
        base = self.root / prefix.rpartition("/")[0]
        found = (p for p in base.rglob("*") if p.is_file() and not p.name.startswith(".tmp-")) if base.is_dir() else ()
        keys = ((p.relative_to(self.root).as_posix(), p) for p in found)
        return [{"Key": k, "Size": p.stat().st_size} for k, p in sorted(keys) if k.startswith(prefix)]

    def list_objects_v2(self, Bucket, Prefix=""):
        rows = self._list(Prefix)
        return {"KeyCount": len(rows), "Contents": rows}

    def get_paginator(self, name):
        s3 = self

        class Pages:
            def paginate(self, Bucket, Prefix=""):
                yield s3.list_objects_v2(Bucket, Prefix)
        return Pages()

    def delete_object(self, Bucket, Key):
        self._path(Key).unlink(missing_ok=True)

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.delete_object(Bucket, o["Key"])
        return {}
