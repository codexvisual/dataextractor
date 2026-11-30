from extractor.config import apply_preset, load_profile
from extractor.db import init_db, usage_increment
from extractor.ratelimit import DailyCapExceeded, RateLimiter


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def test_backoff_sequence(tmp_db):
    fc = FakeClock()
    lim = RateLimiter(profile=load_profile(), clock=fc.now, sleeper=fc.sleep, db_path=tmp_db)
    # attempt 0,1,2
    for i, expected in enumerate([5.0, 15.0, 45.0]):
        fc.sleeps.clear()
        retried = lim.record_failure("google_places", 429, attempt=i)
        assert retried is True
        assert fc.sleeps and fc.sleeps[-1] == expected


def test_retry_after_honored(tmp_db):
    fc = FakeClock()
    lim = RateLimiter(profile=load_profile(), clock=fc.now, sleeper=fc.sleep, db_path=tmp_db)
    fc.sleeps.clear()
    lim.record_failure("google_places", 429, retry_after=30.0, attempt=0)
    assert fc.sleeps[-1] == 30.0


def test_circuit_breaker_opens(tmp_db):
    fc = FakeClock()
    lim = RateLimiter(
        profile=load_profile(), clock=fc.now, sleeper=fc.sleep, db_path=tmp_db, cooldown_seconds=10
    )
    for _ in range(3):
        lim.record_failure("google_places", 429, attempt=0)
    assert lim.is_cooling_down("google_places") is True
    # after cooldown
    fc.t += 11
    assert lim.is_cooling_down("google_places") is False


def test_daily_cap_persists(tmp_db):
    init_db(tmp_db)
    usage_increment(tmp_db, "2026-01-01", "google_places", 1000)
    # fake clock date? usage date uses UTC now; set clock to a fixed date by monkey?
    # Instead test by direct cap check using today's date from clock
    fc = FakeClock()
    # make clock return a timestamp for 2026-01-01? Hard. Use real date alignment:
    import datetime as dt

    # set fake clock to noon UTC on 2026-01-01
    ts = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.UTC).timestamp()
    fc.t = ts
    lim = RateLimiter(profile=load_profile(), clock=fc.now, sleeper=fc.sleep, db_path=tmp_db)
    # increment to cap for that date already 1000; acquire should raise

    try:
        lim.acquire("google_places")
        raised = False
    except DailyCapExceeded:
        raised = True
    assert raised


def test_hard_ceilings_not_overridden():
    prof = load_profile()
    fast = apply_preset(prof, "Fast")
    assert fast["osm_nominatim"].min_gap_seconds >= 1.0
    assert fast["osm_overpass"].min_gap_seconds >= 5.0


def test_acquire_consumes_and_sleeps(tmp_db):
    fc = FakeClock()
    lim = RateLimiter(profile=load_profile(), clock=fc.now, sleeper=fc.sleep, db_path=tmp_db)
    lim.acquire("website")
    # second acquire should sleep > 0
    before = len(fc.sleeps)
    lim.acquire("website")
    assert len(fc.sleeps) > before
