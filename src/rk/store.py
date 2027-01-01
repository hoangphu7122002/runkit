"""Upload a finished run directory to S3 (boto3; credentials from the environment)."""
from pathlib import Path


def _s3_put(path: Path, bucket: str, key: str) -> None:
    import boto3
    boto3.client("s3").upload_file(str(path), bucket, key)


def upload_run(run_dir: Path, bucket: str, prefix: str, put=_s3_put) -> list[str]:
    keys = []
    for f in sorted(Path(run_dir).rglob("*")):
        if f.is_file():
            key = f"{prefix.rstrip('/')}/{f.relative_to(run_dir).as_posix()}"
            put(f, bucket, key)
            keys.append(key)
    return keys
