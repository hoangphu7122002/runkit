"""Small JSON records with compare-and-swap: the only state of the whole system."""
from __future__ import annotations

from typing import Any, Callable, Protocol


class Conflict(Exception):
    """Somebody else wrote the record first."""


class StateStore(Protocol):
    def get(self, key: str) -> tuple[dict | None, Any]: ...
    def put(self, key: str, obj: dict, version: Any) -> Any:
        """Write only if the record still has `version` (None = must not exist). Returns the new version."""
    def delete(self, key: str, version: Any) -> None:
        """Only if the record still has `version`."""
    def scan(self, prefix: str) -> dict[str, dict]: ...


def update(store: StateStore, key: str, fn: Callable[[dict], dict | None], tries: int = 25) -> dict | None:
    """Read, change with fn(record) -> record | None (None = leave as is), write; again if somebody was faster."""
    for _ in range(tries):
        obj, version = store.get(key)
        new = fn(dict(obj or {}))
        if new is None:
            return obj
        try:
            store.put(key, new, version)
            return new
        except Conflict:
            continue
    raise Conflict(f"{key}: still contended after {tries} tries")
