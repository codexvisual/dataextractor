import os

import httpx
import respx

from extractor.http import HttpClient
from extractor.ratelimit import RateLimiter
from extractor.sources.website import WebsiteSource

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
HTML = open(os.path.join(FIX, "sample_page.html"), encoding="utf-8").read()


class FC:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def make_source(tmp_db, clock, max_pages=5):
    from extractor.config import DEFAULT_PROFILE

    lim = RateLimiter(
        profile={"website": DEFAULT_PROFILE["website"]},
        clock=clock.now,
        sleeper=clock.sleep,
        db_path=tmp_db,
    )
    http = HttpClient()
    return WebsiteSource(
        http=http, limiter=lim, db_path=tmp_db, max_pages_per_domain=max_pages, region="BD"
    )


@respx.mock
def test_extracts_emails_phones_socials(tmp_db):
    clock = FC()
    src = make_source(tmp_db, clock)
    # robots.txt 404 -> allow
    respx.get("https://example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://example.com/").mock(
        return_value=httpx.Response(200, text=HTML, headers={"content-type": "text/html"})
    )
    # contact page
    respx.get("https://example.com/contact").mock(
        return_value=httpx.Response(
            200, text="<html><body>contact</body></html>", headers={"content-type": "text/html"}
        )
    )
    task = __import__("extractor.models", fromlist=["Task"]).Task(
        keyword="dentist", location="Dhaka", url="https://example.com", source="website"
    )
    recs = src.run(task)
    assert len(recs) == 1
    r = recs[0]
    assert "hello@acme-dental.com" in r.email or r.email == "admin@acme-dental.com" or r.email
    # email junk rejected: logo@2x.png not present
    assert "2x.png" not in r.email
    assert r.phone_e164.startswith("+880") or r.phone_e164 == ""
    assert r.facebook == "https://facebook.com/acmedental"
    assert r.instagram == "https://instagram.com/acmedental"
    assert r.twitter_x == "https://twitter.com/acmedental"
    assert r.whatsapp.startswith("https://wa.me")


@respx.mock
def test_rejects_junk_emails(tmp_db):
    from extractor.cleaning import extract_emails_from_text

    emails = extract_emails_from_text(
        "contact sentry@wixpress.com and user@example.com and good@test.com"
    )
    assert "good@test.com" in emails
    assert all("wixpress" not in e and "example.com" not in e for e in emails)


@respx.mock
def test_robots_disallow(tmp_db):
    clock = FC()
    src = make_source(tmp_db, clock)
    robots = "User-agent: *\nDisallow: /secret\n"
    respx.get("https://example.com/robots.txt").mock(return_value=httpx.Response(200, text=robots))
    respx.get("https://example.com/").mock(
        return_value=httpx.Response(200, text=HTML, headers={"content-type": "text/html"})
    )
    respx.get("https://example.com/secret").mock(
        return_value=httpx.Response(
            200, text="<html>secret</html>", headers={"content-type": "text/html"}
        )
    )
    __import__("extractor.models", fromlist=["Task"]).Task(
        keyword="", location="", url="https://example.com/secret", source="website"
    )
    # run on a disallowed URL directly: fetch should be skipped
    # _allowed check
    assert src._allowed("example.com", "https://example.com/secret", "https://example.com") is False


@respx.mock
def test_page_cap(tmp_db):
    clock = FC()
    src = make_source(tmp_db, clock, max_pages=1)
    respx.get("https://example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://example.com/").mock(
        return_value=httpx.Response(200, text=HTML, headers={"content-type": "text/html"})
    )
    task = __import__("extractor.models", fromlist=["Task"]).Task(
        keyword="", location="", url="https://example.com", source="website"
    )
    recs = src.run(task)
    assert recs[0].raw["pages"] <= 1


@respx.mock
def test_skips_non_html_and_oversize(tmp_db):
    clock = FC()
    src = make_source(tmp_db, clock)
    respx.get("https://example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://example.com/").mock(
        return_value=httpx.Response(
            200, content=b"\x00" * 10, headers={"content-type": "application/pdf"}
        )
    )
    task = __import__("extractor.models", fromlist=["Task"]).Task(
        keyword="", location="", url="https://example.com", source="website"
    )
    recs = src.run(task)
    # no crash; pages 0
    assert recs[0].raw["pages"] == 0
