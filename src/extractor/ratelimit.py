"""Rate limiting, backoff, circuit breaker, daily caps."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from typing import Any

from .config import settings
from .db import usage_get, usage_increment


class RateLimitExceeded(Exception):
    pass


class DailyCapExceeded(Exception):
    pass


class CircuitOpen(Exception):
    pass


BACKOFF_WAITS = [5.0, 15.0, 45.0]


class RateLimiter:
    def __init__(
        self,
        profile: dict[str, Any],
        clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], None] = time.sleep,
        db_path: str | None = None,
        cooldown_seconds: int | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.profile = profile
        self.clock = clock
        self.sleeper = sleeper
        self.db_path = db_path
        self.cooldown_seconds = (
            cooldown_seconds if cooldown_seconds is not None else settings.cooldown_minutes * 60
        )
        self.rng = rng or random.Random()
        self._lock = threading.RLock()
        self._tokens: dict[str, float] = {}
        self._last_refill: dict[str, float] = {}
        self._last_request: dict[str, float] = {}
        self._circuit: dict[str, dict[str, Any]] = {}
        self._init_keys()

    def _base_source(self, source: str) -> str:
        if source.startswith("website:"):
            return "website"
        return source

    def _limit(self, source: str) -> Any:
        base = self._base_source(source)
        lim = self.profile.get(base)
        if lim is None:
            lim = self.profile.get(source)
        if lim is None:
            raise KeyError(f"unknown source {source}")
        return lim

    def _init_keys(self) -> None:
        for src in list(self.profile.keys()):
            self._tokens.setdefault(src, float(self.profile[src].requests_per_minute))
            self._last_refill.setdefault(src, self.clock())
            self._last_request.setdefault(src, 0.0)
            self._circuit.setdefault(src, {"failures": 0, "open_until": 0.0, "state": "closed"})

    def _ensure_key(self, source: str) -> None:
        if source not in self._tokens:
            self._base_source(source)
            rpm = self._limit(source).requests_per_minute
            self._tokens[source] = float(rpm)
            self._last_refill[source] = self.clock()
            self._last_request[source] = 0.0
            self._circuit[source] = {"failures": 0, "open_until": 0.0, "state": "closed"}

    def _refill(self, source: str) -> None:
        lim = self._limit(source)
        now = self.clock()
        rate = lim.requests_per_minute / 60.0 if lim.requests_per_minute > 0 else 1.0
        if rate <= 0:
            rate = 1.0
        elapsed = now - self._last_refill[source]
        if elapsed < 0:
            elapsed = 0.0
        self._tokens[source] = min(
            float(lim.requests_per_minute), self._tokens[source] + elapsed * rate
        )
        self._last_refill[source] = now

    def _check_daily(self, source: str) -> None:
        base = self._base_source(source)
        lim = self._limit(source)
        today = time.strftime("%Y-%m-%d", time.gmtime(self.clock()))
        # Use local date? Use UTC date for consistency.
        today = _date_str(self.clock())
        count = usage_get(self.db_path, today, base)
        if count >= lim.daily_cap:
            raise DailyCapExceeded(f"daily cap reached for {base}")

    def acquire(self, source: str) -> None:
        """Block until a request slot is available, then consume daily cap."""
        self._ensure_key(source)
        while True:
            with self._lock:
                now = self.clock()
                # circuit breaker state
                cb = self._circuit[source]
                if cb["state"] == "open":
                    if now < cb["open_until"]:
                        raise CircuitOpen(f"{source} cooling down until {cb['open_until']}")
                    cb["state"] = "closed"
                    cb["failures"] = 0
                self._refill(source)
                lim = self._limit(source)
                last = self._last_request[source]
                jitter = self.rng.uniform(lim.jitter_min, lim.jitter_max)
                gap = max(lim.min_gap_seconds, jitter)
                tokens_ok = self._tokens[source] >= 1.0
                gap_ok = (now - last) >= gap
                if tokens_ok and gap_ok:
                    self._tokens[source] -= 1.0
                    self._last_request[source] = now
                    # daily cap check + increment
                    self._check_daily(source)
                    base = self._base_source(source)
                    usage_increment(self.db_path, _date_str(now), base, 1)
                    return
                # compute wait
                rate = lim.requests_per_minute / 60.0 if lim.requests_per_minute > 0 else 1.0
                wait_token = 0.0 if tokens_ok else (1.0 - self._tokens[source]) / rate
                wait_gap = 0.0 if gap_ok else (last + gap) - now
                wait = max(wait_token, wait_gap)
                if wait <= 0:
                    wait = 0.01
            self.sleeper(wait)

    def acquire_domain(self, domain: str) -> None:
        self.acquire(f"website:{domain}")

    def record_success(self, source: str) -> None:
        with self._lock:
            self._ensure_key(source)
            cb = self._circuit[source]
            cb["failures"] = 0
            cb["state"] = "closed"

    def record_failure(
        self,
        source: str,
        status_code: int | None = None,
        retry_after: float | None = None,
        captcha: bool = False,
        attempt: int = 0,
    ) -> bool:
        """Record a failure. Returns True if the caller should retry."""
        with self._lock:
            self._ensure_key(source)
            cb = self._circuit[source]
            retriable_status = status_code in (429, 403, 503, 500, 502, 504) or status_code is None
            was_open = cb.get("state") == "open"
            # circuit breaker counts 429/403/captcha/503
            if status_code in (429, 403, 503) or captcha:
                cb["failures"] = cb.get("failures", 0) + 1
                if cb["failures"] >= settings.circuit_breaker_threshold:
                    cb["state"] = "open"
                    cb["open_until"] = self.clock() + self.cooldown_seconds
            if not retriable_status:
                return False
            if attempt >= len(BACKOFF_WAITS):
                return False
            if was_open:
                return False
            wait = BACKOFF_WAITS[attempt]
            if retry_after is not None:
                wait = max(wait, float(retry_after))
            self.sleeper(wait)
            return True

    def is_cooling_down(self, source: str) -> bool:
        with self._lock:
            self._ensure_key(source)
            cb = self._circuit[source]
            if cb["state"] == "open" and self.clock() < cb["open_until"]:
                return True
            if cb["state"] == "open" and self.clock() >= cb["open_until"]:
                cb["state"] = "closed"
                cb["failures"] = 0
            return False

    def cooldown_remaining(self, source: str) -> float:
        with self._lock:
            self._ensure_key(source)
            cb = self._circuit[source]
            return max(0.0, float(cb["open_until"]) - self.clock())

    def status(self, source: str) -> str:
        if self.is_cooling_down(source):
            return "cooling_down"
        return "running"


def _date_str(ts: float) -> str:
    import datetime as _dt

    return _dt.datetime.fromtimestamp(ts, tz=_dt.UTC).strftime("%Y-%m-%d")
