"""Kaggle's HTTP API with a KGAT_ token, stdlib only (the calls of kagglesdk 0.1.40, docs/adr/0008)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

URL = "https://api.kaggle.com/v1/kernels.KernelsApiService/"


class NoAnswer(Exception):
    """Network trouble or a server error: the call may or may not have worked."""


class KaggleApi:
    def __init__(self, user: str, token: str, timeout: float = 20):
        self.user, self._token, self.timeout = user, token, timeout

    def __repr__(self) -> str:
        return "KaggleApi()"

    def call(self, method: str, **body) -> tuple[int, dict]:
        """(HTTP status, answer). A field with its default value is left out of the answer."""
        req = urllib.request.Request(URL + method, json.dumps(body).encode(), {
            "Authorization": f"Bearer {self._token}", "Content-Type": "application/json", "User-Agent": "rk-gateway"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code >= 500:
                raise NoAnswer(f"Kaggle answered {e.code}") from None
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}
        except (OSError, ValueError) as e:
            raise NoAnswer(f"Kaggle not reached: {type(e).__name__}") from None
