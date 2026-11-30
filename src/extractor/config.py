"""Application configuration, defaults, and speed presets."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-backed settings (BYOK friendly)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    google_places_api_key: str = ""
    youtube_api_key: str = ""
    user_agent_contact: str = "you@example.com"
    default_region: str = "BD"
    searxng_url: str = ""
    db_path: str = "data_extractor.db"
    enable_playwright: bool = False
    cache_ttl_days: int = 7
    log_level: str = "INFO"
    max_billable_requests_this_run: int = 200
    max_pages_per_domain: int = 5
    max_response_bytes: int = 2 * 1024 * 1024
    page_timeout_seconds: int = 10
    max_redirects: int = 3
    max_workers: int = 3
    youtube_daily_unit_cap: int = 10000
    nominatim_min_gap: float = 1.0
    overpass_min_gap: float = 8.0
    overpass_hard_min_gap: float = 5.0
    cooldown_minutes: int = 15
    circuit_breaker_threshold: int = 3


settings = Settings()


@dataclass
class SourceLimit:
    requests_per_minute: int
    jitter_min: float
    jitter_max: float
    daily_cap: int
    min_gap_seconds: float = 0.0


# Default per-source profiles. Limits are loaded from a named profile so that
# per-user (free/paid) profiles can be added later without refactoring.
DEFAULT_PROFILE: dict[str, SourceLimit] = {
    "google_places": SourceLimit(30, 1.0, 3.0, 1000, 0.0),
    "osm_nominatim": SourceLimit(50, 1.1, 2.0, 2000, 1.0),
    "osm_overpass": SourceLimit(6, 8.0, 12.0, 500, 8.0),
    "website": SourceLimit(12, 2.0, 6.0, 5000, 0.0),
    "web_search": SourceLimit(6, 5.0, 10.0, 300, 0.0),
    "youtube": SourceLimit(60, 0.5, 2.0, 10000, 0.0),
}

PROFILES: dict[str, dict[str, SourceLimit]] = {"default": DEFAULT_PROFILE}

SPEED_PRESETS: dict[str, float] = {"Safe": 0.5, "Normal": 1.0, "Fast": 1.5}

# Hard ceilings that no preset/setting may exceed.
HARD_CEILINGS: dict[str, dict[str, float]] = {
    "osm_nominatim": {"min_gap_seconds": 1.0, "max_rpm": 60.0},
    "osm_overpass": {"min_gap_seconds": 5.0, "max_rpm": 12.0},
}

GOOGLE_FIELD_PROFILES: dict[str, list[str]] = {
    "Basic": [
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.location",
        "places.googleMapsUri",
        "places.types",
        "nextPageToken",
    ],
    "Full": [
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.location",
        "places.googleMapsUri",
        "places.types",
        "places.nationalPhoneNumber",
        "places.internationalPhoneNumber",
        "places.websiteUri",
        "places.rating",
        "places.userRatingCount",
        "nextPageToken",
    ],
}

RECORD_FIELDS: list[str] = [
    "name",
    "category",
    "address",
    "city",
    "country",
    "phone",
    "phone_e164",
    "email",
    "website",
    "google_maps_url",
    "rating",
    "rating_count",
    "latitude",
    "longitude",
    "facebook",
    "instagram",
    "linkedin",
    "twitter_x",
    "youtube",
    "tiktok",
    "whatsapp",
    "source",
    "keyword",
    "location_query",
    "scraped_at",
]

JUNK_EMAIL_DOMAINS = {
    "example.com",
    "example.org",
    "sentry.io",
    "wixpress.com",
}
JUNK_EMAIL_SUBSTRINGS = ("sentry", "wixpress", "@2x.png", ".png", ".jpg", ".jpeg", ".gif", ".svg")

KEYWORD_TAG_MAP: dict[str, str] = {
    "dentist": "amenity=dentist",
    "doctor": "amenity=doctors",
    "restaurant": "amenity=restaurant",
    "cafe": "amenity=cafe",
    "pharmacy": "amenity=pharmacy",
    "hospital": "amenity=hospital",
    "bank": "amenity=bank",
    "school": "amenity=school",
    "hotel": "tourism=hotel",
    "gym": "leisure=fitness_centre",
}

SOCIAL_DOMAINS = {
    "facebook": ["facebook.com", "fb.com"],
    "instagram": ["instagram.com"],
    "linkedin": ["linkedin.com"],
    "twitter_x": ["twitter.com", "x.com"],
    "youtube": ["youtube.com", "youtu.be"],
    "tiktok": ["tiktok.com"],
}


def load_profile(name: str = "default") -> dict[str, SourceLimit]:
    return dict(PROFILES.get(name, DEFAULT_PROFILE))


def apply_preset(profile: dict[str, SourceLimit], preset: str) -> dict[str, SourceLimit]:
    mult = SPEED_PRESETS.get(preset, 1.0)
    out: dict[str, SourceLimit] = {}
    for key, lim in profile.items():
        rpm = lim.requests_per_minute
        # Apply multiplier but respect hard ceilings.
        new_rpm = max(1, int(rpm * mult))
        ceiling = HARD_CEILINGS.get(key, {})
        if "max_rpm" in ceiling:
            new_rpm = min(new_rpm, int(ceiling["max_rpm"]))
        min_gap = lim.min_gap_seconds
        if "min_gap_seconds" in ceiling:
            # Hard ceiling: never faster than ceiling (min gap cannot go below ceiling)
            min_gap = max(min_gap, float(ceiling["min_gap_seconds"]))
            # For fast preset, min_gap may shrink but not below ceiling; for safe, keep
            if mult > 1.0:
                min_gap = max(ceiling["min_gap_seconds"], min_gap / mult)
                min_gap = max(min_gap, float(ceiling["min_gap_seconds"]))
        # jitter scales inversely with speed
        jitter_min = lim.jitter_min / mult if mult > 0 else lim.jitter_min
        jitter_max = lim.jitter_max / mult if mult > 0 else lim.jitter_max
        # ensure min_gap <= jitter? gap = max(min_gap, uniform(...))
        out[key] = SourceLimit(
            requests_per_minute=new_rpm,
            jitter_min=max(0.0, jitter_min),
            jitter_max=max(jitter_min, jitter_max),
            daily_cap=lim.daily_cap,
            min_gap_seconds=min_gap,
        )
    return out


def redact_secrets(text: str) -> str:
    """Best-effort redaction of API keys in arbitrary text."""
    for val in (settings.google_places_api_key, settings.youtube_api_key):
        if val:
            text = text.replace(val, "[REDACTED]")
    return text
