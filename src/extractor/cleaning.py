"""Normalization, validation, deduplication."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlparse

import phonenumbers
from email_validator import EmailNotValidError, validate_email

from .config import settings
from .models import Record


def clean_text(value: str | None) -> str:
    if value is None:
        return ""
    return unicodedata.normalize("NFC", str(value)).strip()


def normalize_website(url: str | None) -> str:
    if not url:
        return ""
    url = clean_text(url)
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    # drop tracking params
    query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
    ]
    urlencode(query)
    # keep scheme + host only (registrable host)
    return f"{parsed.scheme or 'https'}://{host}" + ("/" if False else "")


def _host_of(url: str) -> str:
    try:
        h = urlparse(url).hostname or ""
    except ValueError:
        h = ""
    if h.startswith("www."):
        h = h[4:]
    return h.lower()


def normalize_phone(raw: str | None, region: str | None = None) -> tuple[str, str]:
    region = region or settings.default_region
    if not raw:
        return "", ""
    raw = clean_text(raw)
    if not raw:
        return "", ""
    try:
        num = phonenumbers.parse(raw, region)
    except phonenumbers.NumberParseException:
        return "", ""
    if not phonenumbers.is_valid_number(num):
        return "", ""
    display = phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.INTERNATIONAL)
    e164 = phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)
    return display, e164


def is_valid_email(email: str, check_mx: bool = False) -> bool:
    email = clean_text(email)
    if not email:
        return False
    try:
        validate_email(email, check_deliverability=check_mx)
        return True
    except EmailNotValidError:
        return False


def deobfuscate_email(text: str) -> str:
    text = text.replace(" [at] ", "@").replace("[at]", "@").replace("(at)", "@")
    text = text.replace(" [dot] ", ".").replace("[dot]", ".").replace("(dot)", ".")
    return text


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def extract_emails_from_text(text: str) -> list[str]:
    text = deobfuscate_email(text)
    found = EMAIL_RE.findall(text)
    out: list[str] = []
    seen: set[str] = set()
    for e in found:
        e = e.strip(".,;:").lower()
        if e in seen:
            continue
        if _is_junk_email(e):
            continue
        seen.add(e)
        out.append(e)
    return out


def _is_junk_email(email: str) -> bool:
    from .config import JUNK_EMAIL_DOMAINS, JUNK_EMAIL_SUBSTRINGS

    low = email.lower()
    domain = low.split("@")[-1]
    if domain in JUNK_EMAIL_DOMAINS:
        return True
    for sub in JUNK_EMAIL_SUBSTRINGS:
        if sub in low:
            return True
    return bool(re.search(r"@\d+x\.", low))


def dedupe_key(record: Record) -> str:
    if record.phone_e164:
        return f"phone:{record.phone_e164}"
    host = _host_of(record.website)
    if host:
        return f"web:{host}"
    name = clean_text(record.name).lower()
    addr = clean_text(record.address).lower()
    return f"nameaddr:{name}|{addr}"


def _filled(record: Record) -> int:
    return record.filled_count()


def merge_records(existing: Record, incoming: Record) -> Record:
    # keep the one with more filled fields as base
    if _filled(incoming) > _filled(existing):
        base, other = incoming, existing
    else:
        base, other = existing, incoming
    result = Record(**{k: getattr(base, k) for k in Record.__dataclass_fields__ if k != "raw"})
    result.raw = dict(base.raw)
    # fill empties from other
    for fld in Record.__dataclass_fields__:
        if fld in ("raw",):
            continue
        cur = getattr(result, fld)
        oth = getattr(other, fld)
        if cur in (None, "", 0) and oth not in (None, "", 0):
            setattr(result, fld, oth)
    # union social/email: if both present and different, keep base (already more filled)
    # merge raw
    result.raw.update(other.raw)
    # recompute dedupe not here
    return result


def normalize_record(record: Record, region: str | None = None) -> Record:
    record.name = clean_text(record.name)
    record.category = clean_text(record.category)
    record.address = clean_text(record.address)
    record.city = clean_text(record.city)
    record.country = clean_text(record.country)
    record.email = clean_text(record.email).lower()
    record.website = normalize_website(record.website)
    if record.phone and not record.phone_e164:
        d, e = normalize_phone(record.phone, region)
        if e:
            record.phone = d or record.phone
            record.phone_e164 = e
    if record.phone_e164 and not record.phone:
        record.phone = record.phone_e164
    if record.scraped_at:
        record.scraped_at = clean_text(record.scraped_at)
    else:
        from .models import now_iso

        record.scraped_at = now_iso()
    # email validation
    if record.email and not is_valid_email(record.email):
        record.email = ""
    return record


def deduplicate(records: list[Record]) -> tuple[list[Record], int]:
    result: list[Record] = []
    index: dict[str, int] = {}
    removed = 0
    for rec in records:
        rec = normalize_record(rec)
        key = dedupe_key(rec)
        if key in index:
            idx = index[key]
            result[idx] = merge_records(result[idx], rec)
            removed += 1
        else:
            index[key] = len(result)
            result.append(rec)
    return result, removed
