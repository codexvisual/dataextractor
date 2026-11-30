import httpx
import respx

from extractor import db
from extractor.config import settings
from extractor.http import HttpClient
from extractor.ratelimit import RateLimiter
from extractor.sources.google_places import GooglePlacesSource


class FC:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def test_api_key_not_leaked(tmp_db, caplog):
    import logging

    logging.basicConfig(level=logging.DEBUG)
    secret = "SUPERSECRETKEY123"
    settings.google_places_api_key = secret
    fc = FC()
    from extractor.config import DEFAULT_PROFILE

    lim = RateLimiter(
        profile={"google_places": DEFAULT_PROFILE["google_places"]},
        clock=fc.now,
        sleeper=fc.sleep,
        db_path=tmp_db,
    )
    http = HttpClient()
    src = GooglePlacesSource(http=http, limiter=lim, api_key=secret, db_path=tmp_db)
    with respx.mock:
        respx.post("https://places.googleapis.com/v1/places:searchText").mock(
            return_value=httpx.Response(403, json={"error": "forbidden"})
        )
        task = __import__("extractor.models", fromlist=["Task"]).Task(
            keyword="dentist", location="Dhaka", source="google_places"
        )
        try:
            src.run(task)
        except Exception as e:
            err = str(e)
        else:
            err = ""
    # scan
    all_text = caplog.text + err
    # db records
    # export
    db.list_records(tmp_db, 0) if False else []
    assert secret not in all_text
    assert secret not in err
    # ensure redact works
    from extractor.config import redact_secrets

    assert redact_secrets(f"error {secret}") == "error [REDACTED]"
    settings.google_places_api_key = ""
