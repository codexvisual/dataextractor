"""Google Places API (New) source."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import httpx

from ..cleaning import normalize_phone
from ..config import GOOGLE_FIELD_PROFILES, settings
from ..db import cache_get, cache_set
from ..http import HttpClient
from ..models import FatalJobError, Record, Task
from ..ratelimit import RateLimiter


class GooglePlacesSource:
    name = "google_places"

    def __init__(
        self,
        http: HttpClient,
        limiter: RateLimiter,
        api_key: str,
        field_profile: str = "Basic",
        max_results_per_keyword: int = 60,
        db_path: str | None = None,
        cache_ttl_days: int = 7,
        max_billable_requests: int = 200,
    ) -> None:
        self.http = http
        self.limiter = limiter
        self.api_key = api_key
        self.field_profile = field_profile if field_profile in GOOGLE_FIELD_PROFILES else "Basic"
        self.max_results_per_keyword = max_results_per_keyword
        self.db_path = db_path
        self.cache_ttl_days = cache_ttl_days
        self.max_billable_requests = max_billable_requests
        self._requests_this_run = 0

    def _field_mask(self) -> str:
        return ",".join(GOOGLE_FIELD_PROFILES[self.field_profile])

    def run(self, task: Task) -> list[Record]:
        if not self.api_key:
            # Google Places is optional; skip gracefully when no key is provided.
            return []
        records: list[Record] = []
        page_token: str | None = task.page_token
        while len(records) < self.max_results_per_keyword:
            body: dict[str, Any] = {
                "textQuery": f"{task.keyword} {task.location}".strip(),
                "pageSize": 20,
            }
            if page_token:
                body["pageToken"] = page_token
            # cache
            cache_key = (
                "gp:" + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
            )
            cached = cache_get(self.db_path, cache_key, self.cache_ttl_days)
            if cached is None:
                self._requests_this_run += 1
                if self._requests_this_run > self.max_billable_requests:
                    raise FatalJobError("max_billable_requests_this_run exceeded.")
                self.limiter.acquire("google_places")
                headers = {
                    "X-Goog-Api-Key": self.api_key,
                    "X-Goog-FieldMask": self._field_mask(),
                    "Content-Type": "application/json",
                }
                resp = None
                for attempt in range(3):
                    try:
                        resp = self.http.post(
                            "https://places.googleapis.com/v1/places:searchText",
                            json=body,
                            headers=headers,
                        )
                    except httpx.HTTPError as exc:
                        retry = self.limiter.record_failure("google_places", None, attempt=attempt)
                        if not retry:
                            raise RuntimeError(f"Google request failed: {exc}") from exc
                        continue
                    if resp.status_code in (429, 500, 502, 503, 504):
                        retry_after = None
                        try:
                            retry_after = float(resp.headers.get("Retry-After"))
                        except (TypeError, ValueError):
                            retry_after = None
                        retry = self.limiter.record_failure(
                            "google_places",
                            resp.status_code,
                            retry_after=retry_after,
                            attempt=attempt,
                        )
                        if not retry:
                            raise RuntimeError("Google request failed after retries.")
                        continue
                    if resp.status_code in (400, 401, 403):
                        msg = "Google rejected the API key. Check that Places API (New) is enabled and billing is on."
                        if resp.status_code == 400:
                            msg = "Google rejected the request. Check your query and parameters."
                        raise FatalJobError(msg)
                    resp.raise_for_status()
                    self.limiter.record_success("google_places")
                    data = resp.json()
                    cache_set(self.db_path, cache_key, data)
                    cached = data
                    break
                if cached is None:
                    raise RuntimeError("Google request failed after retries.")
            data = cached
            places = data.get("places", []) if isinstance(data, dict) else []
            for place in places:
                if len(records) >= self.max_results_per_keyword:
                    break
                records.append(self._map(place, task))
            page_token = data.get("nextPageToken") if isinstance(data, dict) else None
            if not page_token or not places:
                break
            if len(records) >= self.max_results_per_keyword:
                break
        return records[: self.max_results_per_keyword]

    def _map(self, place: dict[str, Any], task: Task) -> Record:
        loc = place.get("location") or {}
        display_name = place.get("displayName") or {}
        name = display_name.get("text") if isinstance(display_name, dict) else str(display_name)
        phone_intl = place.get("internationalPhoneNumber") or ""
        phone_nat = place.get("nationalPhoneNumber") or ""
        display_phone, e164 = normalize_phone(phone_intl or phone_nat, settings.default_region)
        if not e164 and phone_intl:
            e164 = phone_intl
        website = place.get("websiteUri") or ""
        record = Record(
            name=name or "",
            category=", ".join(place.get("types") or []),
            address=place.get("formattedAddress") or "",
            city="",
            country="",
            phone=display_phone or phone_nat or phone_intl or "",
            phone_e164=e164 or phone_intl or "",
            email="",
            website=website,
            google_maps_url=place.get("googleMapsUri") or "",
            rating=place.get("rating"),
            rating_count=place.get("userRatingCount"),
            latitude=loc.get("latitude"),
            longitude=loc.get("longitude"),
            source="google_places",
            keyword=task.keyword,
            location_query=task.location,
            raw=place,
        )
        return record
