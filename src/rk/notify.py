"""Telegram alert + healthchecks.io pings (stdlib only)."""
import json
import urllib.parse
import urllib.request


def _fmt_duration(sec: float) -> str:
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else (f"{m}m{s:02d}s" if m else f"{s}s")


def format_message(name: str, exit_code: int, duration_sec: float, host: str, log_tail: list[str]) -> str:
    icon = "✅" if exit_code == 0 else "❌"
    head = f"{icon} {name} · {_fmt_duration(duration_sec)} · exit {exit_code} · {host}"
    if exit_code == 137:
        head += " (likely OOM-killed)"
    tail = "\n".join(l.rstrip()[:300] for l in log_tail[-6:])
    return head + (f"\n\n{tail}" if tail else "")


def _http_post(url: str, data: dict) -> None:
    urllib.request.urlopen(urllib.request.Request(url, urllib.parse.urlencode(data).encode()), timeout=15).read()


def send_telegram(text: str, token: str | None, chat_id: str | None, post=_http_post) -> bool:
    if not token or not chat_id:
        return False
    try:
        post(f"https://api.telegram.org/bot{token}/sendMessage", {"chat_id": chat_id, "text": text[:4000]})
        return True
    except Exception:
        return False


def _http_get(url: str) -> None:
    urllib.request.urlopen(url, timeout=10).read()


def ping_healthcheck(base_url: str | None, signal, get=_http_get) -> None:
    if not base_url:
        return
    try:
        get(f"{base_url.rstrip('/')}/{signal}")
    except Exception:
        pass


def _http_post_json(url: str, headers: dict, body: dict) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode(), {**headers, "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=15).read())


def ensure_check(api_key: str | None, name: str, max_hours: float, post=_http_post_json) -> str | None:
    """Create (or reuse, matched by name) a healthchecks.io check and return its ping URL.

    The check only alarms after a /start ping that is not followed by a success/fail ping within
    `max_hours` (grace); the long `timeout` means a job that never started does not alarm.
    """
    if not api_key:
        return None
    try:
        r = post("https://healthchecks.io/api/v3/checks/", {"X-Api-Key": api_key},
                 {"name": name, "unique": ["name"], "timeout": 7 * 86400, "grace": int(max_hours * 3600),
                  "tags": "rk", "channels": "*", "desc": "created by rk run"})
        return r.get("ping_url")
    except Exception:
        return None
