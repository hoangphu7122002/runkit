from __future__ import annotations

from typing import Protocol


class ModelHubDown(Exception):
    """No answer now; says nothing about the model."""


class ModelHub(Protocol):
    def size_gb(self, model: str) -> float:
        """Raises KeyError when the model does not exist or the token may not read it, ModelHubDown when there is no answer."""
    def search(self, text: str, n: int = 8) -> list[str]:
        """Names that match, best known first; [] also when there is no answer."""
