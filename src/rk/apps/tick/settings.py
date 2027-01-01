"""Cold start of both Lambdas: one SSM SecureString -> the environment variables the adapters already read."""
from __future__ import annotations

import json
import os

PARAM = "/rkgw/config"
ENV = {"api_key": "RK_API_KEY", "hf_token": "HF_TOKEN", "telegram_bot_token": "TELEGRAM_BOT_TOKEN",
       "telegram_chat_id": "TELEGRAM_CHAT_ID", "hc_tick_url": "HC_TICK_URL",
       "kaggle_username": "KAGGLE_USERNAME", "kaggle_api_token": "KAGGLE_API_TOKEN",
       "signer_key_id": "RK_SIGNER_KEY_ID", "signer_secret": "RK_SIGNER_SECRET",
       "google_client_id": "RK_GOOGLE_CLIENT_ID", "google_client_secret": "RK_GOOGLE_CLIENT_SECRET",
       "google_emails": "RK_GOOGLE_EMAILS", "session_secret": "RK_SESSION_SECRET"}
_done = False


def load(ssm=None) -> None:
    """Once per container: after a change of the parameter only new containers see it."""
    global _done
    if _done:
        return
    if ssm is None:
        import boto3
        ssm = boto3.client("ssm")
    c = json.loads(ssm.get_parameter(Name=os.environ.get("RK_CONFIG_PARAM", PARAM), WithDecryption=True)["Parameter"]["Value"])
    os.environ["RK_MODAL_ACCOUNTS"] = json.dumps(c["modal_accounts"])
    for k, name in ENV.items():
        if c.get(k):
            os.environ[name] = str(c[k])
    _done = True
