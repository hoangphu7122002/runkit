from __future__ import annotations

from typing import Protocol

from ..model.endpoint_spec import EndpointSpec


class EndpointHost(Protocol):
    def deploy(self, account: str, endpoint_id: str, spec: EndpointSpec) -> str:
        """Put the endpoint up, asleep. Again with the same id = replace it. Returns its address. AccountDown when it cannot."""
    def remove(self, account: str, endpoint_id: str) -> None:
        """Gone or never there is fine."""
