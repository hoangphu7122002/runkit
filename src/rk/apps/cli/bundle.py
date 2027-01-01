"""Code of a repo as a tarball named by its content: tracked files plus uncommitted and new ones, never secrets."""
from __future__ import annotations

import fnmatch
import gzip
import hashlib
import io
import os
import subprocess
import tarfile
from pathlib import Path

NEVER = [".env", ".env.*", "*.env", "*.pem", "*.key", "id_rsa*", "id_ed25519*", ".netrc", ".modal.toml", "*credentials*", "*.p12",
         "secrets/*", "*/secrets/*", ".git/*"]
MAX_MB = 100


def allowed(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if name in (".env.example", ".env.sample"):
        return True
    return not any(fnmatch.fnmatch(rel.lower(), p) or fnmatch.fnmatch(name.lower(), p) for p in NEVER)


def make(root: Path) -> tuple[str, bytes, list[str]]:
    """(key on S3, bytes, files). The same content gives the same key."""
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root, capture_output=True, check=True).stdout
    files = sorted(f for f in out.decode().split("\0") if f and allowed(f) and (root / f).is_file())
    if not files:
        raise ValueError(f"no files to send in {root}")
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as t:
        for f in files:
            i = t.gettarinfo(str(root / f), f)
            if i is None or not (i.isfile() or i.issym()):
                continue
            i.mtime = i.uid = i.gid = 0
            i.uname = i.gname = ""
            if i.issym():
                t.addfile(i)
            else:
                with open(root / f, "rb") as h:
                    t.addfile(i, h)
    data = gzip.compress(raw.getvalue(), 6, mtime=0)
    if len(data) > MAX_MB * 1e6:
        big = sorted(files, key=lambda f: -(root / f).stat().st_size)[:5]
        raise ValueError(f"the code is {len(data) / 1e6:.0f} MB, over {MAX_MB} MB; largest files: {', '.join(big)}. Add data to .gitignore")
    return f"pool/code/{hashlib.sha256(data).hexdigest()[:20]}.tgz", data, files


def bucket() -> str:
    return "local" if os.environ.get("RK_LOCAL") else os.environ["RK_BUCKET"]


def client():
    """S3, or the folder of `rk local` when RK_LOCAL names it."""
    if os.environ.get("RK_LOCAL"):
        from ..wiring.local import folder_s3
        return folder_s3()
    import boto3
    return boto3.client("s3")


def upload(root: Path, bucket: str, s3=None) -> tuple[str, int, float]:
    key, data, files = make(root)
    s3 = s3 or client()
    if not s3.list_objects_v2(Bucket=bucket, Prefix=key).get("KeyCount"):
        s3.put_object(Bucket=bucket, Key=key, Body=data)
    return key, len(files), len(data) / 1e6
