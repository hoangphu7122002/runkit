"""Write the settings of the gateway to SSM (/rkgw/config, SecureString). Prints names, never values.

    python scripts/put_config.py [--dry-run] [--kaggle-env FILE] [--google FILE --google-emails a@x,b@y]

Run it before `terraform apply`, and once more after it (then RK_API can be filled in).
Sources: ~/.modal.toml (every profile), the env files of rk.cli, HF_TOKEN or the Hugging Face login.
Kaggle (optional): KAGGLE_USERNAME and KAGGLE_API_TOKEN, from the environment or from FILE; nothing else of FILE is used.
With Kaggle the AWS key of the bucket user (the env files of rk.cli) is stored too: links signed by a Lambda's own
role would die early (docs/adr/0008). It stays in SSM and in the Lambdas; no kernel ever gets it.
Google sign-in (optional): FILE is the JSON of a "Web application" OAuth client from the Google console; only these emails get in.
A value missing here keeps what SSM already has; the Modal accounts are always replaced as a whole.
The API key: ~/.config/rk/gateway.env, else SSM, else a new one. A running Lambda sees a change only after a cold start.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from rk.apps.tick.settings import PARAM  # noqa: E402
from rk.cli import load_env_files  # noqa: E402

ACCOUNT, REGION, PROFILE = "123456789012", "ap-southeast-1", "my-aws-profile"
GATEWAY_ENV = "~/.config/rk/gateway.env"
FRONT = "/rkgw/front"
LIMIT = 4096                # bytes of a free (standard) parameter
OPTIONAL = {"hf_token": "HF_TOKEN", "telegram_bot_token": "TELEGRAM_BOT_TOKEN", "telegram_chat_id": "TELEGRAM_CHAT_ID",
            "hc_tick_url": "HC_TICK_URL", "kaggle_username": "KAGGLE_USERNAME", "kaggle_api_token": "KAGGLE_API_TOKEN"}
SIGNER = {"signer_key_id": "AWS_ACCESS_KEY_ID", "signer_secret": "AWS_SECRET_ACCESS_KEY"}


def read_env(path: Path) -> dict[str, str]:
    lines = path.read_text().splitlines() if path.is_file() else []
    return {k.strip(): v.strip() for k, _, v in (ln.partition("=") for ln in lines if "=" in ln and not ln.lstrip().startswith("#"))}


def kaggle_env(path: Path, user: str = "") -> dict[str, str]:
    """The user and the token of one account (`user`, else KAGGLE_USERNAME), nothing else of the file. The token may carry the user name in its name."""
    e = {k.removeprefix("export ").strip(): v.strip("'\"") for k, v in read_env(path).items()}
    main = e.get("KAGGLE_USERNAME", "")
    user = user or main
    token = e.get("KAGGLE_API_TOKEN_" + re.sub(r"[^A-Za-z0-9]", "_", user).upper()) or (e.get("KAGGLE_API_TOKEN") if user == main else "")
    if not user or not token:
        raise SystemExit(f"{path} has no KAGGLE_USERNAME with a KAGGLE_API_TOKEN")
    return {"KAGGLE_USERNAME": user, "KAGGLE_API_TOKEN": token}


def google_client(path: Path) -> dict[str, str]:
    w = json.loads(path.read_text()).get("web") or {}
    if not w.get("client_id") or not w.get("client_secret"):
        raise SystemExit(f"{path} is not the JSON of a Web application client")
    return {"google_client_id": w["client_id"], "google_client_secret": w["client_secret"]}


def write_env(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    os.fchmod(fd, 0o600)    # before the secret goes in, also for a file that was there already
    with os.fdopen(fd, "w") as f:
        f.truncate(0)
        f.write("".join(f"{k}={v}\n" for k, v in values.items()))


def collect(env: dict, modal_toml: Path, hf_login: Path, local: dict, current: dict) -> dict:
    accounts = {n: [p["token_id"], p["token_secret"]] for n, p in tomllib.loads(modal_toml.read_text()).items() if p.get("token_id")}
    if not accounts:
        raise SystemExit("no Modal profile found")
    out = {**current, "modal_accounts": accounts}
    for k, name in OPTIONAL.items():
        if env.get(name):
            out[k] = env[name]
    if out.get("kaggle_username") and out.get("kaggle_api_token") and all(env.get(n) for n in SIGNER.values()):
        if env.get("AWS_SESSION_TOKEN"):
            raise SystemExit("the AWS key here is a temporary one: it cannot sign links for Kaggle")
        out |= {k: env[n] for k, n in SIGNER.items()}
    if not out.get("hf_token") and hf_login.is_file():
        out["hf_token"] = hf_login.read_text().strip()
    out["api_key"] = local.get("RK_KEY") or current.get("api_key") or secrets.token_urlsafe(32)
    return out


def front_config(ssm, dry: bool) -> int:
    """The front gets only what it needs: tokens that open endpoints, never the tokens of the accounts themselves."""
    from rk.adapters.modal.modal_endpoint_host import ModalEndpointHost
    from rk.adapters.modal.modal_sandbox_provider import ModalSandboxProvider
    try:
        now = json.loads(ssm.get_parameter(Name=FRONT, WithDecryption=True)["Parameter"]["Value"])["proxy"]
    except ssm.exceptions.ParameterNotFound:
        now = {}
    p = ModalSandboxProvider()
    missing = [x for x in p.accounts() if x not in now]
    print(f"{FRONT}: {len(now)} tokens there, {len(missing)} to make")
    if dry or not missing:
        return 0
    host, new = ModalEndpointHost(p), {k: v for k, v in now.items() if k in p.accounts()}
    try:
        for x in missing:
            new[x] = list(host.proxy_token(x))
    finally:            # also after a failure: a secret is shown once, so what was made is kept
        ssm.put_parameter(Name=FRONT, Value=json.dumps({"proxy": new}), Type="SecureString", Tier="Standard", Overwrite=True)
    print("written")
    return 0


def current_config(ssm) -> dict:
    try:
        return json.loads(ssm.get_parameter(Name=PARAM, WithDecryption=True)["Parameter"]["Value"])
    except ssm.exceptions.ParameterNotFound:
        return {}


def api_url(lam) -> str:
    try:
        return lam.get_function_url_config(FunctionName="rkgw-api")["FunctionUrl"].rstrip("/")
    except lam.exceptions.ResourceNotFoundException:
        return ""


def save(ssm, lam, config: dict, env_file: Path, is_new: bool) -> None:
    value = json.dumps(config, separators=(",", ":"))
    if len(value.encode()) > LIMIT:
        raise SystemExit(f"the settings are {len(value.encode())} bytes; a free parameter holds {LIMIT}")
    local = read_env(env_file)
    # the key first on disk: if SSM fails, the next run reuses it
    write_env(env_file, {**local, "RK_API": api_url(lam) or local.get("RK_API", ""), "RK_KEY": config["api_key"]})
    kw = {"Tags": [{"Key": "project", "Value": "rkgw"}]} if is_new else {"Overwrite": True}
    ssm.put_parameter(Name=PARAM, Value=value, Type="SecureString", Tier="Standard", **kw)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default=PROFILE)
    ap.add_argument("--dry-run", action="store_true", help="say what would be written, write nothing")
    ap.add_argument("--kaggle-env", type=Path, help="env file with KAGGLE_USERNAME and KAGGLE_API_TOKEN")
    ap.add_argument("--kaggle-user", default="", help="the one account to use, when it is not KAGGLE_USERNAME")
    ap.add_argument("--front", action="store_true", help="write /rkgw/front: one Modal proxy token per account, for the model endpoints")
    ap.add_argument("--google", type=Path, help="JSON of the Google OAuth client (Web application)")
    ap.add_argument("--google-emails", default="", help="who may sign in, comma between; replaces the list")
    a = ap.parse_args(argv)
    import boto3
    load_env_files()            # also sets AWS keys of the bucket user; an explicit profile wins over those
    s = boto3.Session(profile_name=a.profile, region_name=REGION)
    if s.client("sts").get_caller_identity()["Account"] != ACCOUNT:
        raise SystemExit("wrong AWS account")
    ssm, lam, env_file = s.client("ssm"), s.client("lambda"), Path(GATEWAY_ENV).expanduser()
    if a.front:
        return front_config(ssm, a.dry_run)
    now = current_config(ssm)
    env = {**os.environ, **(kaggle_env(a.kaggle_env.expanduser(), a.kaggle_user) if a.kaggle_env else {})}
    c = collect(env, Path("~/.modal.toml").expanduser(), Path("~/.cache/huggingface/token").expanduser(), read_env(env_file), now)
    if a.google:
        c |= google_client(a.google.expanduser())
        c.setdefault("session_secret", secrets.token_urlsafe(32))
    if a.google_emails:
        c["google_emails"] = a.google_emails.replace(" ", "").lower()
    print("Google sign-in:", f"{len(c['google_emails'].split(','))} email(s)" if c.get("google_client_id") and c.get("google_emails") else "off")
    print("Kaggle user:", c.get("kaggle_username") or "none")
    print(f"{PARAM}: {len(c['modal_accounts'])} Modal accounts, api_key, " + ", ".join(k for k in (*OPTIONAL, *SIGNER) if c.get(k)))
    if c.get("kaggle_api_token") and not c.get("signer_secret"):
        print("Kaggle stays unusable: no AWS key of the bucket user found to sign links with")
    missing = [k for k in OPTIONAL if not c.get(k)]
    if missing:
        print("not set (that feature stays off):", ", ".join(missing))
    if a.dry_run:
        return 0
    save(ssm, lam, c, env_file, not now)
    print(f"written; key in {GATEWAY_ENV}" + ("" if read_env(env_file)["RK_API"] else "; RK_API is empty: run me again after terraform apply"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
