"""Base source interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..models import Record, Task
from ..ratelimit import RateLimiter


class Source(ABC):
    name: str = ""

    def __init__(
        self, http: Any, limiter: RateLimiter, config: dict[str, Any] | None = None
    ) -> None:
        self.http = http
        self.limiter = limiter
        self.config = config or {}

    @abstractmethod
    def run(self, task: Task) -> list[Record]:
        raise NotImplementedError

    def rate_limit_source(self) -> str:
        return self.name
