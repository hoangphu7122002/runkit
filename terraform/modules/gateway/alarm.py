"""SNS -> Telegram. Standard library and boto3 only."""
import json
import os
import urllib.parse
import urllib.request

import boto3


def handler(event, context=None):
    p = boto3.client("ssm").get_parameter(Name=os.environ["RK_CONFIG_PARAM"], WithDecryption=True)
    c = json.loads(p["Parameter"]["Value"])
    for r in event["Records"]:
        raw = r["Sns"]["Message"]
        try:
            m = json.loads(raw)
            icon = "✅" if m["NewStateValue"] == "OK" else "🚨"
            text = f"{icon} {m['AlarmName']}: {m['NewStateValue']}\n{m.get('AlarmDescription') or ''}"
        except (ValueError, KeyError, TypeError):
            text = f"🚨 {r['Sns'].get('Subject') or 'AWS'}\n{raw[:1500]}"
        body = urllib.parse.urlencode({"chat_id": c["telegram_chat_id"], "text": text}).encode()
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{c['telegram_bot_token']}/sendMessage", body, timeout=15).close()
        except OSError as e:            # the address holds the token: never let it reach the log
            raise RuntimeError(f"Telegram: {type(e).__name__} {getattr(e, 'code', '')}") from None
