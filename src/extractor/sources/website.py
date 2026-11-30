"""Website crawler source."""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import phonenumbers
from bs4 import BeautifulSoup

from ..cleaning import extract_emails_from_text, is_valid_email, normalize_phone
from ..config import settings
from ..http import HttpClient
from ..models import Record, Task
from ..ratelimit import RateLimiter

SOCIAL_KEYS = {
    "facebook": ["facebook.com", "fb.com"],
    "instagram": ["instagram.com"],
    "linkedin": ["linkedin.com"],
    "twitter_x": ["twitter.com", "x.com"],
    "youtube": ["youtube.com", "youtu.be"],
    "tiktok": ["tiktok.com"],
}
SHARE_HINTS = ("sharer", "intent", "share", "dialog")


class WebsiteSource:
    name = "website"

    def __init__(
        self,
        http: HttpClient,
        limiter: RateLimiter,
        db_path: str | None = None,
        max_pages_per_domain: int = 5,
        region: str | None = None,
        user_agent_contact: str | None = None,
    ) -> None:
        self.http = http
        self.limiter = limiter
        self.db_path = db_path
        self.max_pages_per_domain = max_pages_per_domain
        self.region = region or settings.default_region
        self.user_agent_contact = user_agent_contact or settings.user_agent_contact
        self.user_agent = f"DataExtractorBot/1.0 (+contact: {self.user_agent_contact})"
        self._robots_cache: dict[str, RobotFileParser] = {}

    def _domain(self, url: str) -> str:
        return (urlparse(url).hostname or "").lower()

    def _robots(self, domain: str, base_url: str) -> RobotFileParser:
        if domain in self._robots_cache:
            return self._robots_cache[domain]
        rp = RobotFileParser()
        robots_url = f"{urlparse(base_url).scheme or 'https'}://{domain}/robots.txt"
        try:
            self.limiter.acquire(f"website:{domain}")
            resp = self.http.get(robots_url)
            if resp.status_code == 200:
                rp.parse(resp.text.splitlines())
            else:
                rp.parse([])
        except Exception:
            rp.parse([])
        self._robots_cache[domain] = rp
        return rp

    def _allowed(self, domain: str, url: str, base_url: str) -> bool:
        rp = self._robots(domain, base_url)
        try:
            return rp.can_fetch(self.user_agent, url)
        except Exception:
            return True

    def _fetch(self, url: str, domain: str) -> str | None:
        self.limiter.acquire(f"website:{domain}")
        try:
            resp = self.http.get(url)
        except Exception:
            return None
        if resp.status_code >= 400:
            return None
        ctype = resp.headers.get("content-type", "")
        if "text/html" not in ctype:
            return None
        content = resp.content
        if len(content) > settings.max_response_bytes:
            return None
        # redirect count handled by client
        try:
            text = content.decode(resp.encoding or "utf-8", errors="replace")
        except Exception:
            text = content.decode("utf-8", errors="replace")
        return text

    def run(self, task: Task) -> list[Record]:
        url = task.url or task.keyword
        if not url or not url.startswith("http"):
            if url and "." in url:
                url = "https://" + url
            else:
                return []
        domain = self._domain(url)
        if not domain:
            return []

        aggregated: dict[str, Any] = {
            "emails": set(),
            "phones": [],
            "socials": dict.fromkeys([*list(SOCIAL_KEYS), "whatsapp"], ""),
            "title": "",
            "meta_desc": "",
        }
        skipped_robots = False
        fetched_pages = 0
        urls_to_fetch = [url]
        # likely paths
        base = f"{urlparse(url).scheme or 'https'}://{domain}"
        for path in ("/contact", "/contact-us", "/about", "/about-us"):
            urls_to_fetch.append(base + path)

        visited: set[str] = set()
        # First homepage to discover links
        homepage_html = None
        if self._allowed(domain, url, url):
            homepage_html = self._fetch(url, domain)
            if homepage_html is not None:
                fetched_pages += 1
                visited.add(url)
                self._extract_page(homepage_html, url, aggregated)
                # discover contact/about links
                soup = BeautifulSoup(homepage_html, "lxml")
                for a in soup.find_all("a", href=True):
                    href = str(a.get("href", ""))
                    text = (a.get_text() or "").lower()
                    if any(w in (href + " " + text).lower() for w in ("contact", "about")):
                        full = urljoin(url, href)
                        if self._domain(full) == domain and full not in visited:
                            urls_to_fetch.append(full)
        else:
            skipped_robots = True

        # Fetch remaining up to cap
        for candidate in urls_to_fetch:
            if fetched_pages >= self.max_pages_per_domain:
                break
            if candidate in visited:
                continue
            if self._domain(candidate) != domain:
                continue
            if not self._allowed(domain, candidate, url):
                skipped_robots = True
                continue
            html = self._fetch(candidate, domain)
            if html is None:
                continue
            fetched_pages += 1
            visited.add(candidate)
            self._extract_page(html, candidate, aggregated)

        # Build record
        phone_display = ""
        phone_e164 = ""
        if aggregated["phones"]:
            phone_display, phone_e164 = aggregated["phones"][0]
        email = ""
        if aggregated["emails"]:
            email = sorted(aggregated["emails"])[0]

        record = Record(
            name=aggregated["title"] or domain,
            category="",
            address="",
            city="",
            country="",
            phone=phone_display,
            phone_e164=phone_e164,
            email=email,
            website=f"https://{domain}"
            if not url.startswith("http")
            else f"{urlparse(url).scheme}://{domain}",
            facebook=aggregated["socials"]["facebook"],
            instagram=aggregated["socials"]["instagram"],
            linkedin=aggregated["socials"]["linkedin"],
            twitter_x=aggregated["socials"]["twitter_x"],
            youtube=aggregated["socials"]["youtube"],
            tiktok=aggregated["socials"]["tiktok"],
            whatsapp=aggregated["socials"]["whatsapp"]
            or ("https://wa.me/" + phone_e164.lstrip("+") if phone_e164 else ""),
            source="website",
            keyword=task.keyword or "",
            location_query=task.location or "",
            raw={
                "title": aggregated["title"],
                "meta_description": aggregated["meta_desc"],
                "pages": fetched_pages,
                "skipped_robots": skipped_robots,
            },
        )
        # normalize website
        from ..cleaning import normalize_website

        record.website = normalize_website(record.website)
        if skipped_robots:
            task.status = "skipped_robots"  # may be overwritten by pipeline
        return [record]

    def _extract_page(self, html: str, base_url: str, agg: dict[str, Any]) -> None:
        soup = BeautifulSoup(html, "lxml")
        # title
        if not agg["title"] and soup.title and soup.title.string:
            agg["title"] = str(soup.title.string).strip()
        # meta description
        if not agg["meta_desc"]:
            meta = soup.find("meta", attrs={"name": "description"})
            if meta and meta.get("content"):
                agg["meta_desc"] = str(meta.get("content")).strip()
        # emails: mailto first
        for a in soup.find_all("a", href=True):
            href = str(a.get("href", ""))
            if href.lower().startswith("mailto:"):
                em = href[7:].split("?")[0].strip()
                if is_valid_email(em):
                    agg["emails"].add(em.lower())
        # emails from text
        text = soup.get_text(" ", strip=True)
        for em in extract_emails_from_text(text):
            if is_valid_email(em):
                agg["emails"].add(em.lower())
        # phones: tel links
        for a in soup.find_all("a", href=True):
            href = str(a.get("href", ""))
            if href.lower().startswith("tel:"):
                raw = href[4:].strip()
                disp, e164 = normalize_phone(raw, self.region)
                if e164:
                    agg["phones"].append((disp, e164))
        # phones from text via phonenumbers
        try:
            for match in phonenumbers.PhoneNumberMatcher(text, self.region):
                num = match.number
                if phonenumbers.is_valid_number(num):
                    disp = phonenumbers.format_number(
                        num, phonenumbers.PhoneNumberFormat.INTERNATIONAL
                    )
                    e164 = phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)
                    agg["phones"].append((disp, e164))
        except Exception:
            pass
        # dedupe phones
        seen = set()
        uniq = []
        for p in agg["phones"]:
            if p[1] in seen:
                continue
            seen.add(p[1])
            uniq.append(p)
        agg["phones"] = uniq

        # social links
        for a in soup.find_all("a", href=True):
            href = str(a.get("href", "")).strip()
            full = urljoin(base_url, href)
            low = full.lower()
            if any(h in low for h in SHARE_HINTS):
                continue
            for key, domains in SOCIAL_KEYS.items():
                if any(d in low for d in domains) and not agg["socials"][key]:
                    agg["socials"][key] = self._normalize_social(full)
            # whatsapp via wa.me
            if ("wa.me" in low or "whatsapp" in low) and not agg["socials"]["whatsapp"]:
                agg["socials"]["whatsapp"] = self._normalize_social(full)

    def _normalize_social(self, url: str) -> str:
        parsed = urlparse(url)
        # strip tracking params
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", "")).rstrip("/")
