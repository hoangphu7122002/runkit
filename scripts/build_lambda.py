"""Zip for both Lambdas (python3.12, arm64) -> dist/lambda/rkgw.zip. Needs uv. Uploads nothing.

    python scripts/build_lambda.py

boto3 is left out: the runtime has it. Fixed timestamps: the same input gives the same hash, so Terraform sees no change.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist" / "lambda"
LOCK = ROOT / "scripts" / "lambda.lock"       # new versions: uv pip compile, see the first line of the file
LIMIT_ZIP_MB, LIMIT_MB = 50, 250        # of a direct upload, and unzipped


def files(stage: Path, src: Path):
    """(path on disk, name in the zip)"""
    for f in sorted(stage.rglob("*")):
        rel = f.relative_to(stage)
        if f.is_file() and rel.parts[0] != "bin" and "__pycache__" not in rel.parts and f.name != ".lock":
            yield f, rel.as_posix()
    for f in sorted((src / "rk").rglob("*")):
        rel = f.relative_to(src)
        if f.is_file() and "__pycache__" not in rel.parts and rel.parts[:3] != ("rk", "apps", "cli") and f.name != ".DS_Store":
            yield f, rel.as_posix()


def write_zip(dest: Path, pairs) -> tuple[float, float]:
    """MB zipped, MB unzipped."""
    size = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f, name in pairs:
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, (0o755 if name.endswith(".sh") else 0o644) << 16
            data = f.read_bytes()
            size += len(data)
            z.writestr(info, data)
    return dest.stat().st_size / 1e6, size / 1e6


def main() -> int:
    stage = OUT / "deps"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    subprocess.run(["uv", "pip", "install", "--quiet", "--target", str(stage), "--python-platform", "aarch64-manylinux2014",
                    "--python-version", "3.12", "--only-binary", ":all:", "--require-hashes", "-r", str(LOCK)], check=True)
    sys.path.insert(0, str(ROOT / "src"))
    from rk.apps.wiring.flows import read
    packed = OUT / "flows.json"
    packed.write_text(json.dumps([f.to_dict() for f in read(ROOT / "flows").values()], indent=1))
    zipped, unzipped = write_zip(OUT / "rkgw.zip", [*files(stage, ROOT / "src"), (packed, "rk/apps/flow/flows.json")])
    print(f"{OUT / 'rkgw.zip'}: {zipped:.1f} MB zipped (limit {LIMIT_ZIP_MB}), {unzipped:.1f} MB unzipped (limit {LIMIT_MB})")
    return int(zipped > LIMIT_ZIP_MB or unzipped > LIMIT_MB)


if __name__ == "__main__":
    sys.exit(main())
