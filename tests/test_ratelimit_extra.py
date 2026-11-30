from src.extractor.ratelimit import CircuitOpen, RateLimiter


class FC:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def test_acquire_domain_and_status(tmp_db):
    from src.extractor.config import DEFAULT_PROFILE

    fc = FC()
    lim = RateLimiter(profile={"website": DEFAULT_PROFILE["website"]}, clock=fc.now, sleeper=fc.sleep, db_path=tmp_db)
    lim.acquire_domain("example.com")
    assert lim.status("website:example.com") in ("running", "cooling_down")
    assert lim.cooldown_remaining("website:example.com") >= 0


def test_non_retriable_and_attempt_limit(tmp_db):
    from src.extractor.config import DEFAULT_PROFILE

    fc = FC()
    lim = RateLimiter(profile={"google_places": DEFAULT_PROFILE["google_places"]}, clock=fc.now, sleeper=fc.sleep, db_path=tmp_db)
    # non-retriable status
    assert lim.record_failure("google_places", 404, attempt=0) is False
    # attempt >= len(backoff)
    assert lim.record_failure("google_places", 429, attempt=5) is False


def test_was_open_returns_false(tmp_db):
    from src.extractor.config import DEFAULT_PROFILE

    fc = FC()
    lim = RateLimiter(profile={"google_places": DEFAULT_PROFILE["google_places"]}, clock=fc.now, sleeper=fc.sleep, db_path=tmp_db, cooldown_seconds=10)
    # open circuit
    for _ in range(3):
        lim.record_failure("google_places", 429, attempt=0)
    # now was_open True -> returns False
    assert lim.record_failure("google_places", 429, attempt=0) is False


def test_circuit_open_acquire_raises(tmp_db):
    from src.extractor.config import DEFAULT_PROFILE

    fc = FC()
    lim = RateLimiter(profile={"google_places": DEFAULT_PROFILE["google_places"]}, clock=fc.now, sleeper=fc.sleep, db_path=tmp_db, cooldown_seconds=10)
    for _ in range(3):
        lim.record_failure("google_places", 429, attempt=0)
    try:
        lim.acquire("google_places")
        raised = False
    except CircuitOpen:
        raised = True
    assert raised
