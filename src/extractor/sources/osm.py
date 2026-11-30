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
        cache_key = "geocode:" + location.lower()
        cached = cache_get(self.db_path, cache_key, self.cache_ttl_days)
        if cached is not None:
            return cached  # type: ignore[no-any-return]

        headers = {"User-Agent": f"DataExtractorBot/1.0 (+contact: {settings.user_agent_contact})"}
        # Nominatim first; Photon (also OSM-based, free, key-less) as fallback.
        for backend in ("nominatim", "photon"):
            for _ in range(2):  # transient network retries
                try:
                    self.limiter.acquire("osm_nominatim")
                    if backend == "nominatim":
                        resp = self.http.get(
                            "https://nominatim.openstreetmap.org/search",
                            params={"q": location, "format": "json", "limit": 1, "addressdetails": 1},
                            headers=headers,
                        )
                        resp.raise_for_status()
                        data = resp.json()
                        if not data:
                            break
                        result: dict[str, Any] = data[0]
                    else:
                        resp = self.http.get(
                            "https://photon.komoot.io/api/",
                            params={"q": location, "limit": 5},
                            headers=headers,
                        )
                        resp.raise_for_status()
                        features = resp.json().get("features", [])
                        if not features:
                            break
                        # prefer the feature with the largest extent (city/region, not a POI)
                        def _span(f: dict[str, Any]) -> float:
                            e = (f.get("properties") or {}).get("extent")
                            if e and len(e) == 4:
                                return abs(float(e[2]) - float(e[0])) * abs(float(e[1]) - float(e[3]))
                            return 0.0

                        feat = max(features, key=_span)
                        props = feat.get("properties") or {}
                        lon, lat = feat.get("geometry", {}).get("coordinates", [0.0, 0.0])
                        extent = props.get("extent")
                        if extent and len(extent) == 4:
                            bbox = [extent[3], extent[1], extent[0], extent[2]]
                        else:
                            bbox = [
                                float(lat) - 0.1,
                                float(lat) + 0.1,
                                float(lon) - 0.1,
                                float(lon) + 0.1,
                            ]
                        result = {
                            "lat": str(lat),
                            "lon": str(lon),
                            "display_name": props.get("name") or location,
                            "boundingbox": bbox,
                            "osm_type": props.get("osm_type"),
                            "osm_id": props.get("osm_id"),
                        }
                    cache_set(self.db_path, cache_key, result)
                    self.limiter.record_success("osm_nominatim")
                    return result
                except Exception:
                    continue
        return None

    def _photon_elements(self, task: Task) -> list[dict[str, Any]]:
        """POI fallback via Photon when Overpass has no area data."""
        q = f"{task.keyword} {task.location}".strip()
        cache_key = "photon_poi:" + q.lower()
        cached = cache_get(self.db_path, cache_key, self.cache_ttl_days)
        if cached is not None:
            return cached  # type: ignore[no-any-return]
        for _ in range(2):
            try:
                self.limiter.acquire("osm_nominatim")
                resp = self.http.get(
                    "https://photon.komoot.io/api/",
                    params={"q": q, "limit": min(50, self.max_results)},
                    headers={"User-Agent": f"DataExtractorBot/1.0 (+contact: {settings.user_agent_contact})"},
                )
                resp.raise_for_status()
                features = resp.json().get("features", [])
                elements: list[dict[str, Any]] = []
                for idx, feat in enumerate(features):
                    props = feat.get("properties") or {}
                    lon, lat = feat.get("geometry", {}).get("coordinates", [0.0, 0.0])
                    tags = {
                        "name": props.get("name") or "",
                        "amenity": props.get("osm_value") if props.get("osm_key") == "amenity" else "",
                        "addr:street": props.get("street") or "",
                        "addr:city": props.get("city") or "",
                        "addr:country": props.get("country") or "",
                    }
                    elements.append(
                        {
                            "type": "node",
                            "id": props.get("osm_id") or idx,
                            "lat": lat,
                            "lon": lon,
                            "tags": tags,
                        }
                    )
                cache_set(self.db_path, cache_key, elements)
                self.limiter.record_success("osm_nominatim")
                return elements
            except Exception:
                continue
        return []

    def run(self, task: Task) -> list[Record]:
        location = task.location
        geo = self._geocode(location)
        if not geo:
            return []
        bbox = geo.get("boundingbox")
        if bbox and len(bbox) == 4:
            south, north, west, east = (float(x) for x in bbox)
        else:
            lat = float(geo.get("lat") or 0)
            lon = float(geo.get("lon") or 0)
            south, north, west, east = lat - 0.1, lat + 0.1, lon - 0.1, lon + 0.1
        # Clamp large areas so Overpass queries stay fast and reliable.
        clat, clon = (south + north) / 2, (west + east) / 2
        south, north = max(south, clat - 0.5), min(north, clat + 0.5)
        west, east = max(west, clon - 0.5), min(east, clon + 0.5)
        bbox_str = f"{south},{west},{north},{east}"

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
            endpoints = (
                "https://overpass.osm.ch/api/interpreter",
                "https://overpass-api.de/api/interpreter",
                "https://overpass.kumi.systems/api/interpreter",
            )
            for url in endpoints:
                for _ in range(2):  # transient network retries
                    try:
                        self.limiter.acquire("osm_overpass")
                        resp = self.http.post(url, data={"data": query})
                        resp.raise_for_status()
                        data = resp.json()
                        cache_set(self.db_path, cache_key, data)
                        self.limiter.record_success("osm_overpass")
                        cached = data
                        break
                    except Exception:
                        continue
                if cached is not None:
                    break
            if cached is None:
                raise RuntimeError(
                    "OpenStreetMap Overpass API is unavailable or blocked. "
                    "Try again later or use Google Places/Website sources."
                )

        elements = cached.get("elements", []) if isinstance(cached, dict) else []
        if not elements:
            # Overpass mirrors may have no data for this area; fall back to
            # Photon POI search (also OSM-based, free and key-less).
            elements = self._photon_elements(task)

        records: list[Record] = []
        seen_ids: set[tuple[Any, Any]] = set()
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
            plat: float | None = el.get("lat")
            plon: float | None = el.get("lon")
            if plat is None and isinstance(el.get("center"), dict):
                plat = el["center"].get("lat")
                plon = el["center"].get("lon")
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
                latitude=plat,
                longitude=plon,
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
