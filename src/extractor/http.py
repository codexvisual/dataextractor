"""Shared HTTP client."""

from __future__ import annotations

from typing import Any

import httpx

from .config import settings


class HttpClient:
    def __init__(
        self,
        user_agent_contact: str | None = None,
        proxy: str | None = None,
        timeout: int = 10,
        max_redirects: int = 3,
    ) -> None:
        contact = user_agent_contact or settings.user_agent_contact
        ua = f"DataExtractorBot/1.0 (+contact: {contact})"
        proxies = proxy if proxy else None
        self._client = httpx.Client(
            headers={"User-Agent": ua, "Accept": "text/html,application/json"},
            timeout=httpx.Timeout(connect=5.0, read=float(timeout), write=10.0, pool=10.0),
            follow_redirects=True,
            max_redirects=max_redirects,
            proxy=proxies,
        )

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        return self._client.request(method, url, **kwargs)

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
