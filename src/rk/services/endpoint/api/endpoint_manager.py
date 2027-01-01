from __future__ import annotations

from typing import Protocol

from ....core.endpoint.model.endpoint_spec import EndpointSpec


class EndpointManager(Protocol):
    def serve(self, spec: EndpointSpec) -> dict:
        """Put a model up, or change it. Nothing runs, and nothing costs, before the first request."""
    def stop(self, endpoint_id: str) -> None: ...
    def listing(self) -> list[dict]:
        """With today's use. Never names an account."""
    def guard(self) -> list[str]:
        """Move endpoints away from an account whose credit is almost gone, or switch them off until some returns."""
    def new_key(self, app: str, requests_day: int) -> dict:
        """The key itself is in this answer and nowhere else: we keep only its hash."""
    def keys(self) -> list[dict]: ...
    def drop_key(self, key_id: str) -> None: ...
