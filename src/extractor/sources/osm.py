"""OpenStreetMap (Nominatim + Overpass) source."""

from __future__ import annotations

import hashlib
from typing import Any

from ..cleaning import normalize_phone
from ..config import KEYWORD_TAG_MAP, settings
from ..db import cache_get, cache_set
from ..http import HttpClient
from ..models import Record, Task
from ..ratelimit import RateLimiter


class OSMSource:
    name = "osm"

    def __init__(
        self,
        http: HttpClient,
        limiter: RateLimiter,
        db_path: str | None = None,
        cache_ttl_days: int = 7,
        max_results: int = 100,
        region: str | None = None,
    ) -> None:
        self.http = http
        self.limiter = limiter
        self.db_path = db_path
        self.cache_ttl_days = cache_ttl_days
        self.max_results = max_results
        self.region = region or settings.default_region

    def _geocode(self, location: str) -> dict[str, Any] | None:
        cache_key = "nominatim:" + location.lower()
        cached = cache_get(self.db_path, cache_key, self.cache_ttl_days)
        if cached is not None:
            return cached  # type: ignore[no-any-return]
        self.limiter.acquire("osm_nominatim")
        url = "https://nominatim.openstreetmap.org/search"
        params = {"q": location, "format": "json", "limit": 1, "addressdetails": 1}
        headers = {"User-Agent": f"DataExtractorBot/1.0 (+contact: {settings.user_agent_contact})"}
        try:
            resp = self.http.get(url, params=params, headers=headers)
            resp.raise_for_status()
        except Exception as exc:
            raise RuntimeError(
                "OpenStreetMap geocoder is unavailable or blocked (Nominatim). "
                "Try again later or use Google Places/Website sources."
            ) from exc
        data = resp.json()
        if not data:
            return None
        result: dict[str, Any] = data[0]
        cache_set(self.db_path, cache_key, result)
        self.limiter.record_success("osm_nominatim")
        return result

    def run(self, task: Task) -> list[Record]:
        location = task.location
        geo = self._geocode(location)
        if not geo:
            return []
        bbox = geo.get("boundingbox")
        if bbox and len(bbox) == 4:
            south, north, west, east = bbox[0], bbox[1], bbox[2], bbox[3]
            bbox_str = f"{south},{west},{north},{east}"
        else:
            lat = geo.get("lat")
            lon = geo.get("lon")
            bbox_str = (
                f"{float(lat or 0) - 0.1},{float(lon or 0) - 0.1},{float(lat or 0) + 0.1},{float(lon or 0) + 0.1}"
            )

        tag = KEYWORD_TAG_MAP.get(task.keyword.strip().lower())
        # Build Overpass query
        parts: list[str] = []
        if tag:
            # tag like amenity=dentist
            if "=" in tag:
                k, v = tag.split("=", 1)
                for kind in ("node", "way", "relation"):
                    parts.append(f'{kind}["{k}"="{v}"]({bbox_str});')
        # fallback name regex
        for kind in ("node", "way", "relation"):
            parts.append(f'{kind}["name"~"{_escape_regex(task.keyword)}",i]({bbox_str});')

        query = (
            "[out:json][timeout:25];\n(\n"
            + "\n".join(parts)
            + "\n);\nout center "
            + str(self.max_results)
            + ";"
        )
        cache_key = "overpass:" + hashlib.sha256(query.encode()).hexdigest()
        cached = cache_get(self.db_path, cache_key, self.cache_ttl_days)
        if cached is None:
            self.limiter.acquire("osm_overpass")
            url = "https://overpass-api.de/api/interpreter"
            try:
                resp = self.http.post(url, data={"data": query})
                resp.raise_for_status()
            except Exception as exc:
                raise RuntimeError(
                    "OpenStreetMap Overpass API is unavailable or blocked. "
                    "Try again later or use Google Places/Website sources."
                ) from exc
            data = resp.json()
            cache_set(self.db_path, cache_key, data)
            self.limiter.record_success("osm_overpass")
            cached = data

        elements = cached.get("elements", []) if isinstance(cached, dict) else []
        records: list[Record] = []
        seen_ids: set[tuple[str, int]] = set()
        for el in elements:
            eid = (el.get("type"), el.get("id"))
            if eid in seen_ids:
                continue
            seen_ids.add(eid)
            tags = el.get("tags") or {}
            name = tags.get("name") or ""
            # address
            addr_parts = []
            for key in (
                "addr:street",
                "addr:housenumber",
                "addr:city",
                "addr:postcode",
                "addr:country",
            ):
                if tags.get(key):
                    addr_parts.append(tags[key])
            address = ", ".join(addr_parts)
            city = tags.get("addr:city") or ""
            country = tags.get("addr:country") or ""
            phone_raw = tags.get("phone") or tags.get("contact:phone") or ""
            display_phone, e164 = normalize_phone(phone_raw, self.region)
            website = tags.get("website") or tags.get("contact:website") or ""
            email = tags.get("email") or tags.get("contact:email") or ""
            lat = el.get("lat")
            lon = el.get("lon")
            if lat is None and isinstance(el.get("center"), dict):
                lat = el["center"].get("lat")
                lon = el["center"].get("lon")
            category = (
                tags.get("amenity")
                or tags.get("shop")
                or tags.get("tourism")
                or tags.get("leisure")
                or ""
            )
            record = Record(
                name=name,
                category=category,
                address=address,
                city=city,
                country=country,
                phone=display_phone or phone_raw,
                phone_e164=e164 or "",
                email=email,
                website=website,
                latitude=lat,
                longitude=lon,
                source="osm",
                keyword=task.keyword,
                location_query=task.location,
                raw=tags,
            )
            records.append(record)
            if len(records) >= self.max_results:
                break
        return records


def _escape_regex(value: str) -> str:
    # Overpass regex; escape brackets
    return value.replace('"', '\\"')
