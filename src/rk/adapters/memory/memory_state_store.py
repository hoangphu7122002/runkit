from __future__ import annotations

import json
import threading

from ...core.kernel.ports.state_store import Conflict


class MemoryStateStore:
    def __init__(self):
        self.data: dict[str, tuple[str, int]] = {}
        self.n, self.lock = 0, threading.Lock()

    def get(self, key):
        hit = self.data.get(key)
        return (json.loads(hit[0]), hit[1]) if hit else (None, None)

    def put(self, key, obj, version):
        with self.lock:
            if (self.data.get(key) or (None, None))[1] != version:
                raise Conflict(key)
            self.n += 1
            self.data[key] = (json.dumps(obj), self.n)
            return self.n

    def delete(self, key, version):
        with self.lock:
            if (self.data.get(key) or (None, None))[1] != version:
                raise Conflict(key)
            self.data.pop(key, None)

    def scan(self, prefix):
        return {k: json.loads(v[0]) for k, v in sorted(self.data.items()) if k.startswith(prefix)}
