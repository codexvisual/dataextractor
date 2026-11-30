"""SearXNG discovery source (optional)."""

from __future__ import annotations

from ..http import HttpClient
from ..models import Record, Task
from ..ratelimit import RateLimiter


class SearXNGSource:
    name = "web_search"

    def __init__(
        self, http: HttpClient, limiter: RateLimiter, base_url: str, db_path: str | None = None
    ) -> None:
        self.http = http
        self.limiter = limiter
        self.base_url = base_url.rstrip("/")
        self.db_path = db_path

    def run(self, task: Task) -> list[Record]:
        if not self.base_url:
            return []
        self.limiter.acquire("web_search")
        params = {"q": f"{task.keyword} {task.location}".strip(), "format": "json"}
        resp = self.http.get(f"{self.base_url}/search", params=params)
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results", []) if isinstance(data, dict) else []
        records: list[Record] = []
        for r in results:
            url = r.get("url")
            if not url:
                continue
            records.append(
                Record(
                    name=r.get("title", ""),
                    website=url,
                    source="web_search",
                    keyword=task.keyword,
                    location_query=task.location,
                    raw=r,
                )
            )
        return records
