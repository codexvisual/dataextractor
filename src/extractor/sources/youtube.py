"""YouTube Data API v3 source (Phase 3)."""

from __future__ import annotations

import re
from datetime import UTC

from ..config import settings
from ..db import usage_get, usage_increment
from ..http import HttpClient
from ..models import Record, Task
from ..ratelimit import RateLimiter

URL_RE = re.compile(r"https?://[^\s)<>]+")


class YouTubeSource:
    name = "youtube"

    def __init__(
        self,
        http: HttpClient,
        limiter: RateLimiter,
        api_key: str,
        db_path: str | None = None,
        max_results: int = 25,
        daily_unit_cap: int | None = None,
    ) -> None:
        self.http = http
        self.limiter = limiter
        self.api_key = api_key
        self.db_path = db_path
        self.max_results = max_results
        self.daily_unit_cap = daily_unit_cap or settings.youtube_daily_unit_cap

    def _quota_used(self) -> int:
        from datetime import datetime

        today = datetime.now(UTC).strftime("%Y-%m-%d")
        return usage_get(self.db_path, today, "youtube")

    def _consume(self, units: int) -> None:
        from datetime import datetime

        today = datetime.now(UTC).strftime("%Y-%m-%d")
        used = usage_increment(self.db_path, today, "youtube", units)
        if used > self.daily_unit_cap:
            raise RuntimeError("YouTube daily quota cap exceeded.")

    def run(self, task: Task) -> list[Record]:
        if not self.api_key:
            return []
        # search channels
        self.limiter.acquire("youtube")
        params = {
            "part": "snippet",
            "q": task.keyword,
            "type": "channel",
            "maxResults": min(50, self.max_results),
            "key": self.api_key,
        }
        self._consume(100)
        resp = self.http.get("https://www.googleapis.com/youtube/v3/search", params=params)
        resp.raise_for_status()
        data = resp.json()
        channel_ids = []
        for item in data.get("items", []):
            cid = item.get("id", {}).get("channelId")
            if cid:
                channel_ids.append(cid)

        records: list[Record] = []
        if channel_ids:
            self.limiter.acquire("youtube")
            cparams = {
                "part": "snippet,statistics",
                "id": ",".join(channel_ids),
                "key": self.api_key,
            }
            self._consume(1 * len(channel_ids))
            cresp = self.http.get("https://www.googleapis.com/youtube/v3/channels", params=cparams)
            cresp.raise_for_status()
            cdata = cresp.json()
            for item in cdata.get("items", []):
                snippet = item.get("snippet", {})
                stats = item.get("statistics", {})
                desc = snippet.get("description", "") or ""
                links = URL_RE.findall(desc)
                website = links[0] if links else ""
                # extract social links from description
                socials = _extract_socials(desc)
                record = Record(
                    name=snippet.get("title", ""),
                    category="youtube_channel",
                    address="",
                    city="",
                    country="",
                    email="",
                    website=website,
                    youtube=f"https://www.youtube.com/channel/{item.get('id')}",
                    facebook=socials.get("facebook", ""),
                    instagram=socials.get("instagram", ""),
                    linkedin=socials.get("linkedin", ""),
                    twitter_x=socials.get("twitter_x", ""),
                    tiktok=socials.get("tiktok", ""),
                    whatsapp=socials.get("whatsapp", ""),
                    source="youtube",
                    keyword=task.keyword,
                    location_query=task.location,
                    rating=None,
                    rating_count=int(stats.get("subscriberCount"))
                    if stats.get("subscriberCount")
                    else None,
                    raw={"description": desc, "statistics": stats},
                )
                records.append(record)
        # also search videos? optional; skip for quota.
        return records


def _extract_socials(text: str) -> dict[str, str]:
    text.lower()
    out = {
        "facebook": "",
        "instagram": "",
        "linkedin": "",
        "twitter_x": "",
        "tiktok": "",
        "whatsapp": "",
    }
    for url in URL_RE.findall(text):
        u = url.lower()
        if "facebook.com" in u or "fb.com" in u:
            out["facebook"] = out["facebook"] or url
        elif "instagram.com" in u:
            out["instagram"] = out["instagram"] or url
        elif "linkedin.com" in u:
            out["linkedin"] = out["linkedin"] or url
        elif "twitter.com" in u or "x.com" in u:
            out["twitter_x"] = out["twitter_x"] or url
        elif "tiktok.com" in u:
            out["tiktok"] = out["tiktok"] or url
        elif "wa.me" in u or "whatsapp" in u:
            out["whatsapp"] = out["whatsapp"] or url
    return out
