"""Build and publish images to every account, in parallel.   rk images <name ...> | --all"""
import concurrent.futures as cf
import json
import time
from pathlib import Path

import modal

from ...adapters.modal.modal_sandbox_provider import load_accounts
from ...core.image import catalog
from ...core.image.catalog import APT, IMAGES, PY

LOCKS = Path(catalog.__file__).parent / "locks"


def lock_file(name: str) -> Path:
    return LOCKS / f"{name}-{IMAGES[name]['tag']}.txt"


def define(name: str) -> modal.Image:
    d, lock = IMAGES[name], lock_file(name)
    pip = [ln for ln in lock.read_text().splitlines() if ln and not ln.startswith("#")] if lock.exists() else d["pip"]
    return (modal.Image.debian_slim(python_version=PY).apt_install(*APT)
            .uv_pip_install(*pip).env(d["env"]).run_commands(d["check"], "mkdir -p /work /cache"))


def publish(acc, name: str) -> dict:
    t = time.time()
    r = {"account": acc.name, "image": f"rk-{name}:{IMAGES[name]['tag']}"}
    try:
        c = modal.Client.from_credentials(acc.token_id, acc.token_secret)
        app = modal.App.lookup("rk-images", client=c, create_if_missing=True)
        img = define(name).build(app)
        img.publish(r["image"], client=c)
        r["ok"] = True
        if not lock_file(name).exists() and acc.name == load_accounts()[0].name:
            sb = modal.Sandbox.create("sh", "-c", "uv pip freeze --system 2>/dev/null || python -m pip freeze", app=app, image=img, timeout=120, client=c)
            sb.wait()
            txt = sb.stdout.read()
            if "==" in txt:
                LOCKS.mkdir(exist_ok=True)
                lock_file(name).write_text(txt)
    except Exception as e:
        r |= {"ok": False, "error": f"{type(e).__name__}: {str(e)[-900:]}"}
    return r | {"sec": round(time.time() - t)}


def main(names: list[str]) -> int:
    names = names or list(IMAGES)
    unknown = set(names) - set(IMAGES)
    if unknown:
        print(f"unknown images: {unknown}; known: {', '.join(IMAGES)}")
        return 2
    accs, bad = load_accounts(), 0
    for name in names:                      # the first account alone: it writes the lock the others install from
        first = publish(accs[0], name)
        print(json.dumps({**first, "account": 1}), flush=True)
        if not first["ok"]:
            bad += 1
            continue
        with cf.ThreadPoolExecutor(8) as ex:
            for i, r in enumerate(ex.map(lambda a, name=name: publish(a, name), accs[1:]), 2):
                bad += not r["ok"]
                print(json.dumps({**r, "account": i}), flush=True)
    return int(bool(bad))
