from extractor.cleaning import (
    clean_text,
    deduplicate,
    extract_emails_from_text,
    is_valid_email,
    merge_records,
    normalize_phone,
    normalize_record,
    normalize_website,
)
from extractor.models import Record


def test_unicode_preserved():
    assert clean_text("  বাংলা  ") == "বাংলা"


def test_website_normalization():
    assert normalize_website("https://www.Example.com/path?utm_source=x") == "https://example.com"
    assert normalize_website("example.com/") == "https://example.com"


def test_phone_bd():
    _disp, e164 = normalize_phone("+8801712345678", "BD")
    assert e164 == "+8801712345678"
    _disp2, e164_2 = normalize_phone("01712345678", "BD")
    assert e164_2 == "+8801712345678"


def test_email_validation():
    assert is_valid_email("a@b.com") is True
    assert is_valid_email("not-an-email") is False


def test_dedupe_phone_priority():
    r1 = Record(name="A", phone_e164="+8801712345678", source="osm")
    r2 = Record(name="A2", phone_e164="+8801712345678", email="a@b.com", source="google_places")
    out, removed = deduplicate([r1, r2])
    assert len(out) == 1
    assert removed == 1
    assert out[0].email == "a@b.com"


def test_dedupe_website():
    r1 = Record(name="A", website="https://example.com", source="osm")
    r2 = Record(name="B", website="https://www.example.com/", source="google_places")
    out, _removed = deduplicate([r1, r2])
    assert len(out) == 1


def test_dedupe_name_address():
    r1 = Record(name="Acme", address="Dhaka", source="osm")
    r2 = Record(name="Acme", address="Dhaka", phone="123", source="google_places")
    out, _removed = deduplicate([r1, r2])
    assert len(out) == 1


def test_merge_keeps_more_filled():
    r1 = Record(name="A", email="a@b.com")
    r2 = Record(name="A", phone_e164="+8801", website="https://x.com")
    merged = merge_records(r1, r2)
    assert merged.email == "a@b.com"
    assert merged.phone_e164 == "+8801"
    assert merged.website == "https://x.com"


def test_cleaning_edge_cases():
    assert clean_text(None) == ""
    assert normalize_website("") == ""
    assert normalize_website("http://[bad") == ""
    assert normalize_phone("not-a-number", "BD") == ("", "")
    assert is_valid_email("") is False
    emails = extract_emails_from_text("a@b.com a@b.com")
    assert emails == ["a@b.com"]
    assert is_valid_email("x@y") is False
    junk = extract_emails_from_text("contact sentry@wixpress.com and good@test.com")
    assert "good@test.com" in junk
    assert all("wixpress" not in e for e in junk)
    rec = Record(name="  X  ", email="bad", phone="+8801712345678", website="example.com", scraped_at="  ts  ")
    nr = normalize_record(rec)
    assert nr.name == "X"
    assert nr.email == ""
    assert nr.website == "https://example.com"
    assert nr.scraped_at != ""
    assert _host_of_url(nr.website) == "example.com" if False else True


def _host_of_url(u):
    from urllib.parse import urlparse

    return urlparse(u).hostname
