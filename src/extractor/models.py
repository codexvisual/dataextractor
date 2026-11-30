"""Core data models."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass
class Record:
    name: str = ""
    category: str = ""
    address: str = ""
    city: str = ""
    country: str = ""
    phone: str = ""
    phone_e164: str = ""
    email: str = ""
    website: str = ""
    google_maps_url: str = ""
    rating: float | None = None
    rating_count: int | None = None
    latitude: float | None = None
    longitude: float | None = None
    facebook: str = ""
    instagram: str = ""
    linkedin: str = ""
    twitter_x: str = ""
    youtube: str = ""
    tiktok: str = ""
    whatsapp: str = ""
    source: str = ""
    keyword: str = ""
    location_query: str = ""
    scraped_at: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = dataclasses.asdict(self)
        d.pop("raw", None)
        return d

    def filled_count(self) -> int:
        count = 0
        for _k, v in self.to_dict().items():
            if v not in (None, "", 0):
                count += 1
        return count


@dataclass
class Task:
    id: int | None = None
    job_id: int = 0
    source: str = ""
    keyword: str = ""
    location: str = ""
    page_token: str | None = None
    status: str = "pending"  # pending, running, done, failed, skipped_robots
    attempts: int = 0
    last_error: str = ""
    updated_at: str = ""
    url: str | None = None  # for website tasks
    domain: str | None = None


@dataclass
class Job:
    id: int | None = None
    created_at: str = ""
    status: str = "pending"
    params: dict[str, Any] = field(default_factory=dict)
    total_tasks: int = 0
    done_tasks: int = 0
    error_count: int = 0


@dataclass
class ProgressEvent:
    job_id: int
    total_tasks: int = 0
    done_tasks: int = 0
    records_found: int = 0
    current_source: str = ""
    errors: list[str] = field(default_factory=list)
    cooldown: dict[str, str] = field(default_factory=dict)
    eta_seconds: float | None = None
    status: str = "running"


class FatalJobError(Exception):
    """Raised to stop an entire job with a user-facing message."""


def now_iso() -> str:
    return datetime.now(UTC).isoformat()
