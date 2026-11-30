# MASTER PROMPT: Keyword Data Extractor (Web Tool)

You are a senior Python engineer. Build the project described below from scratch, to production-quality standards. Read this whole document before writing any code.

---

## 0. Working rules (for you, the coding agent)

1. Work in the phases listed in section 15, in order. After each phase: run the full test suite and linter, fix failures, make a git commit (`phase-N: <summary>`), then continue.
2. Do not stop to ask questions. When something is ambiguous, pick the most reasonable option, and record it in `ASSUMPTIONS.md` (one line per assumption).
3. Never invent API behavior. If you are unsure about an external API's request/response shape or pricing, say so in `ASSUMPTIONS.md` and write the code so it is easy to correct (isolated in one module, covered by a mocked test).
4. No placeholder code, no `TODO` left in delivered code, no fake data in production paths. Sample data is allowed only in `tests/fixtures/`.
5. Every external call must go through the shared HTTP client and rate limiter (section 8). Direct `requests.get` calls elsewhere are a defect.
6. Keep functions small, typed (full type hints), and documented with short docstrings. Target Python 3.11+.
7. At the end, produce `QC_REPORT.md` (section 17). I will run a final QC on your output, so be honest about anything that is incomplete or untested.

---

## 1. Product summary

A browser-based tool, run locally first and later hostable, that lets a user:

- Enter **one or many keywords** (one per line) plus a **location** (city or country, optional radius).
- Choose **sources** (checkboxes): Google Places API, OpenStreetMap, Website Crawler, and (optional, Phase 3) YouTube.
- Set **limits** (requests per minute, random delay, max results per keyword, daily cap, parallel workers, speed preset).
- Click **Start**, watch live progress, **pause / resume / cancel**.
- Preview results in a table, with duplicates removed.
- **Download Excel (.xlsx) or CSV**, choosing which columns to include.

Primary use is personal (single user). Design the code so that it can later be sold as access to other users, but **do not build billing or multi-user auth now**. Only keep the structure ready (section 5, BYOK; section 8, per-profile limits).

Target fields per result record:
`name, category, address, city, country, phone, phone_e164, email, website, google_maps_url, rating, rating_count, latitude, longitude, facebook, instagram, linkedin, twitter_x, youtube, tiktok, whatsapp, source, keyword, location_query, scraped_at`

---

## 2. Non-goals and compliance guardrails (hard rules)

These are requirements, not suggestions. Do  implement any of the following, even as an option or hidden flag:

 scraping of Google Maps / Google Search HTML. Google data comes **only** from the official Places API (New) using the user's own API key.
-scraping of Facebook, Instagram, LinkedIn, or X/Twitter pages or private endpoints. Social links are extracted only when they appear on a business's own public website.
- No CAPTCHA solving, no stealth/fingerprint spoofing, no proxy rotation designed to evade bans. (An optional single user-supplied proxy setting for the website crawler is acceptable.)
- The website crawler must obey `robots.txt` (use `urllib.robotparser`), send an honest `User-Agent` (configurable, default `DataExtractorBot/1.0 (+contact: <configurable>)`), and never crawl more than the configured page cap per domain.
- Never write API keys to logs, exports, the database, or error messages. Redact them.
- Show a short notice in the UI footer: the user is responsible for complying with source terms and applicable privacy laws when collecting phone numbers and emails.

---

## 3. Tech stack

- Python 3.11+
- UI: **Streamlit**
- HTTP: `httpx` (sync is fine) or `requests`, wrapped in one shared client
- Parsing: `beautifulsoup4` + `lxml`
- Data: `pandas`, `openpyxl`
- Phones: `phonenumbers`
- Emails: `email-validator` (`check_deliverability=False` by default)
- Storage: SQLite via the standard `sqlite3` module or SQLAlchemy (your choice, document it)
- Config: `pydantic-settings` + `.env`
- Tests: `pytest`, `pytest-cov`, `respx` or `requests-mock` (match the HTTP library), `freezegun` or an injectable clock
- Lint/format/type: `ruff`, `mypy` (strict on `src/`)
- Optional (off by default, behind a feature flag): `playwright` for JS-heavy websites

Pin versions in `requirements.txt`. Provide `requirements-dev.txt`.

---

## 4. Repository layout

```
data-extractor/
  app.py                      # Streamlit entry point (UI only, no business logic)
  src/extractor/
    __init__.py
    config.py                 # settings, defaults, speed presets
    models.py                 # dataclasses/pydantic: Task, Record, JobState
    db.py                     # SQLite schema + repository functions
    ratelimit.py              # token bucket + jitter + backoff + circuit breaker + daily cap
    http.py                   # shared HTTP client (UA, timeout, retries via ratelimit)
    pipeline.py               # job runner: tasks, pause/resume/cancel, progress events
    cleaning.py               # normalization + dedupe + validation
    export.py                 # xlsx/csv writer
    sources/
      base.py                 # Source interface
      google_places.py
      osm.py
      website.py
      youtube.py              # Phase 3
  tests/
    fixtures/                 # recorded/sample JSON + HTML
    test_*.py
  .env.example
  .gitignore
  README.md
  ASSUMPTIONS.md
  QC_REPORT.md
  pyproject.toml              # ruff + mypy + pytest config
  requirements.txt
  requirements-dev.txt
```

`app.py` may import from `src/extractor` only through `pipeline`, `config`, `db`, `export`.

---

## 5. Configuration and secrets

- Secrets come from `.env` or from a password input in the UI (kept in `st.session_state` only, never persisted). This is the **BYOK** (bring your own key) model.
- `.env.example` lists: `GOOGLE_PLACES_API_KEY`, `YOUTUBE_API_KEY`, `USER_AGENT_CONTACT`, `DEFAULT_REGION` (default `BD`), `SEARXNG_URL` (optional), `DB_PATH`.
- `.gitignore` must exclude `.env`, `*.db`, `exports/`, `__pycache__`, `.venv`.
- All defaults live in `config.py`. No magic numbers elsewhere.

---

## 6. Data model (SQLite)

Tables:

- `jobs(id, created_at, status, params_json, total_tasks, done_tasks, error_count)`
- `tasks(id, job_id, source, keyword, location, page_token, status, attempts, last_error, updated_at)`: the unit of resumable work
- `records(id, job_id, dedupe_key, ... all fields from section 1 ..., raw_json)`
- `cache(key, response_json, fetched_at)` with a TTL (default 7 days; configurable)
- `usage(date, source, request_count)`: persisted daily counters for caps

Job status values: `pending, running, paused, cancelled, completed, failed, cooling_down`.

Resume rule: when a job is resumed (even after app restart), skip tasks already `done`.

---

## 7. Source specifications

All sources implement `Source.run(task) -> list[Record]` and declare their own rate-limit profile and hard ceilings.

### 7.1 Google Places API (New)

- Endpoint: Text Search (New), `POST https://places.googleapis.com/v1/places:searchText`.
- Auth header: `X-Goog-Api-Key`. Field selection header: `X-Goog-FieldMask`. Body includes `textQuery` (keyword + location), `pageSize` (max 20), optional `pageToken`, optional `locationBias` for radius.
- Include `nextPageToken` in the field mask so pagination works. Follow pages until `max_results_per_keyword` is reached or no token remains.
- **Cost safety is mandatory:**
  - Two field profiles, selectable in UI: **Basic** (id, displayName, formattedAddress, location, googleMapsUri, types) and **Full** (Basic plus phone numbers, websiteUri, rating, userRatingCount).
  - Field mask must contain only the fields needed for the selected profile.
  - Before a run starts, show an **estimated request count** and a warning that the Full profile can use higher-priced billing SKUs with smaller free monthly caps. Do **not** hardcode prices; link to Google's current pricing page and add a `max_billable_requests_this_run` setting that hard-stops the job.
  - Persist daily Google request counts in `usage` and enforce the daily cap.
- Map the response to `Record`. Handle missing optional fields gracefully.
- Handle HTTP 400/401/403/429/5xx distinctly: 400/401/403 = stop the job with a clear user-facing message (bad key, API not enabled, billing); 429/5xx = backoff and retry (section 8).

### 7.2 OpenStreetMap (free fallback)

- Geocode the location with **Nominatim**: max 1 request/second (hard ceiling, never exceeded even in "Fast" preset), descriptive User-Agent required, cache every geocode result.
- Query POIs with **Overpass API** using the resolved area and a keyword-to-tag mapping (small, extensible dictionary, e.g. `dentist -> amenity=dentist`, `restaurant -> amenity=restaurant`) plus a fallback name-regex search `["name"~"keyword",i]`.
- Minimum gap between Overpass queries: 8 seconds by default. Set a query `[timeout:25]` and a result cap.
- Extract `phone`, `website`, `email`, `addr:*`, `opening_hours` if present. Many records will lack contact data; that is expected.

### 7.3 Website crawler

- Input: websites found by other sources, plus an optional user-pasted list of URLs.
- Per domain: fetch the homepage, then up to `max_pages_per_domain` (default 5) of likely pages: `/contact`, `/contact-us`, `/about`, `/about-us`, plus links on the homepage whose text or href matches those words.
- Extract:
  - Emails: `mailto:` links first, then regex over visible text; basic de-obfuscation (`[at]`, `(at)`, `[dot]`); reject junk (image-like suffixes such as `@2x.png`, `example.com`, `sentry`, `wixpress`, etc.).
  - Phones: parse with `phonenumbers` using `DEFAULT_REGION`; store both the display form and E.164. Reject invalid numbers.
  - Social links: facebook, instagram, linkedin, twitter/x, youtube, tiktok, wa.me/whatsapp. Normalize and strip tracking params. Ignore generic share/intent links (e.g. `sharer.php`).
  - Page title and meta description.
- Respect `robots.txt` (cache per domain). Skip disallowed URLs and record `skipped_robots` in task status.
- Limit response size (e.g. 2 MB), total timeout per page (default 10 s), follow at most 3 redirects, only `text/html`.
- Playwright fallback exists only if `ENABLE_PLAYWRIGHT=true`; default is off. If Playwright is not installed, the app must still run.

### 7.4 Optional: SearXNG keyword-to-website discovery

- If `SEARXNG_URL` is set, allow a "Web search" source that queries that instance's JSON API (`format=json`) and yields website URLs for the crawler. Default 6 queries/minute. If unset, the source is hidden in the UI.

### 7.5 Phase 3: YouTube Data API v3

- Search channels/videos by keyword; return channel name, URL, subscriber count (when public), description, and links found in the description (feed these to social-link extraction).
- Track daily quota units in `usage` and enforce a configurable daily unit cap. Do not assume a quota number; make it a setting.

---

## 8. Rate limiting and block-avoidance (core requirement)

Implement in `ratelimit.py` and use it everywhere:

1. **Token bucket per source** with configurable `requests_per_minute`.
2. **Random jitter** between requests (default 2-6 s; per-source override). Gap = `max(min_gap, uniform(jitter_min, jitter_max))`.
3. **Per-domain limiter** for the website crawler: default 12 pages/minute per domain, global concurrency limit (default 3 workers).
4. **Exponential backoff** on 429/403/503 and network errors: waits of 5 s, 15 s, 45 s, then give up on that task (mark `failed`, keep the job going). Honor a `Retry-After` header when present.
5. **Circuit breaker:** after 3 consecutive 429/403/CAPTCHA-looking responses from one source, set that source to `cooling_down` for a configurable time (default 15 min) and notify the UI. Other sources continue.
6. **Daily cap** per source, persisted in SQLite, surviving restarts.
7. **Hard ceilings** that no setting or preset can exceed: Nominatim 1 req/s; Overpass 1 query per 5 s minimum.
8. **Speed presets:** Safe (0.5x of default rate, default selected), Normal (1x), Fast (1.5x, still capped by hard ceilings).
9. **Auto-pause** on repeated failures, with a visible reason.
10. The limiter must be thread-safe and use an **injectable clock/sleep** so tests do not really wait.

Default per-source profiles (all editable in UI, within hard ceilings):

| Source | Requests/min | Jitter | Daily cap |
|---|---|---|---|
| google_places | 30 | 1-3 s | 1000 |
| osm_nominatim | 50 (never faster than 1/s) | 1.1-2 s | 2000 |
| osm_overpass | 6 | 8-12 s | 500 |
| website (per domain) | 12 | 2-6 s | 5000 |
| web_search (SearXNG) | 6 | 5-10 s | 300 |
| youtube | per quota | 0.5-2 s | quota-unit based |

**Profile support (future selling):** limits are loaded from a named profile object (`default`, later `free`, `paid`) so per-user limits can be added without refactoring.

---

## 9. Pipeline

- `pipeline.py` expands a job (keywords x locations x sources) into tasks, stores them, and processes them with a worker pool.
- Control signals via `threading.Event`: pause, resume, cancel. Cancel must stop within one request cycle. Pause must not lose in-flight results.
- Emit progress events (tasks done/total, records found, current source, errors, cooldown status, ETA) that the UI polls.
- Chain: Google/OSM results with a `website` automatically create website-crawl tasks (if the website source is enabled).
- Check the cache before any network call; write to the cache after success.
- One failing task never crashes the job. Errors are stored in `tasks.last_error` with secrets redacted.

---

## 10. Cleaning and deduplication

- Trim whitespace, normalize Unicode (NFC), keep Bangla and other non-Latin text intact.
- Normalize website to scheme + registrable host (strip `www.`, tracking params, trailing slash).
- Dedupe key priority: E.164 phone, else website host, else normalized `name + address`. When merging duplicates, keep the record with more filled fields and union the social/email fields.
- Email validation: syntax check; optional MX check behind a toggle (off by default).
- Provide a "Remove records without phone/email/website" optional filter.

---

## 11. Export

- Columns selectable in UI; order preserved.
- **XLSX:** sheet `Results` (bold header, freeze top row, autofilter, sensible column widths, clickable hyperlinks for website/map/social columns) and sheet `Summary` (job params, counts per keyword and source, run date, number of duplicates removed).
- **CSV:** UTF-8 **with BOM** so Excel on Windows displays Bangla correctly.
- **Formula-injection protection:** any cell value starting with `=`, `+`, `-`, `@` must be prefixed with `'` (or otherwise neutralized) in both XLSX and CSV.
- Export runs from the stored records, so it works after restart and for paused/cancelled jobs.

---

## 12. UI (Streamlit)

Sidebar:
- API key inputs (password type), shown only for selected sources; "key stored in memory for this session only" note.
- Limits panel: requests/min per source, random delay min/max, max results per keyword, daily cap, workers, speed preset (Safe/Normal/Fast), Google field profile (Basic/Full), `max_billable_requests_this_run`.

Main:
- Keyword text area (one per line), location input, optional radius (km).
- Source checkboxes.
- Pre-run summary: tasks count, estimated Google requests, estimated time at current limits, warnings.
- Buttons: Start, Pause, Resume, Cancel.
- Live progress bar, per-source status chips (running / cooling down / capped), error list.
- Results table (sortable, filterable), duplicates-removed counter.
- Export panel: column checklist, Download XLSX, Download CSV.
- History tab: past jobs with status, counts, re-open, re-export, delete.
- Footer compliance notice (section 2).

UI must remain responsive while a job runs (background thread; do not block the Streamlit script).

---

## 13. Logging and error handling

- Structured logging to console and `logs/app.log` (rotating). Include job id, task id, source. Redact keys and tokens.
- User-facing errors are plain-language (e.g. "Google rejected the API key. Check that Places API (New) is enabled and billing is on.").
- Network timeouts everywhere (connect and read). No unbounded loops.

---

## 14. Tests (required)

Use mocked HTTP only. No test may hit the real network or need real API keys.

Minimum coverage areas, with at least these cases:

- **ratelimit:** enforces gap with a fake clock; jitter within bounds; backoff sequence 5/15/45; honors `Retry-After`; circuit breaker opens after 3 failures and closes after cooldown; daily cap persists across a new limiter instance; hard ceilings cannot be overridden by presets.
- **google_places:** correct URL, headers, body; field mask differs between Basic and Full and always contains `nextPageToken`; pagination follows tokens up to max results; missing fields do not crash; 403 stops the job with a clear message; 429 triggers backoff then success.
- **osm:** geocode cached (second call makes no request); Overpass query built correctly for mapped and unmapped keywords; records with no contact data handled.
- **website:** extracts mailto and obfuscated emails; rejects junk emails; parses BD numbers (`+8801...`, `01...`) into E.164; extracts and normalizes social links; ignores share links; respects robots.txt disallow; honors page cap; skips non-HTML and oversize responses.
- **cleaning:** each dedupe-key priority; merge behavior; Unicode (Bangla) preserved; website normalization.
- **export:** XLSX opens with openpyxl, has both sheets, header formatting, chosen columns only; CSV has BOM; formula-injection strings are neutralized; Bangla text round-trips.
- **pipeline:** pause/resume/cancel behave correctly; resume after simulated restart skips done tasks; one failing task does not fail the job; website tasks are auto-created from results with a website; cache prevents repeat calls.
- **security:** API key never appears in logs, DB, exports, or error text (assert by scanning captured output).

Targets: all tests pass, `ruff check` clean, `mypy --strict src/` clean, coverage >= 80% overall and >= 90% for `ratelimit.py`, `cleaning.py`, `export.py`.

---

## 15. Phases

**Phase 1: Foundation + Google Places + Export**
Repo scaffold, config, db, ratelimit, http client, Google Places source, cleaning (dedupe), export (xlsx/csv), minimal Streamlit UI (keywords, location, limits, start/cancel, table, download). Tests for all of the above.

**Phase 2: OSM + Website crawler + Pipeline controls**
OSM source, website crawler with robots.txt, auto-chaining, pause/resume/cancel, cache, circuit breaker, history tab, cost estimate and billable cap.

**Phase 3: Optional sources**
SearXNG discovery (if URL set), YouTube source with quota tracking, optional Playwright fallback behind a flag.

**Phase 4: Hardening**
README (install, API key setup steps, run commands, limits explained, troubleshooting), `.env.example`, full QC pass, `QC_REPORT.md`, final cleanup.

---

## 16. Definition of done

- `pip install -r requirements.txt && streamlit run app.py` works on a clean machine.
- With a valid Google key, a keyword + location returns real records, deduped, exportable to XLSX and CSV.
- Without any API key, the OSM source alone still works.
- Rate limits, daily caps, cooldown, and cost cap demonstrably work (tests prove it).
- App survives restart mid-job and resumes.
- All items in section 2 (guardrails) hold; no forbidden scraping code exists anywhere in the repo.
- All checks in section 14 pass.

---

## 17. Deliverables for final QC

Produce these at the end:

1. The full repository (clean git history, one commit per phase).
2. `README.md` with exact setup and run steps.
3. `ASSUMPTIONS.md`.
4. `QC_REPORT.md` containing:
   - the exact commands you ran (`pytest`, `ruff`, `mypy`) with their real final output
   - coverage table
   - checklist of sections 2, 8, 11, 14, 16 with PASS / PARTIAL / FAIL and a one-line evidence note each
   - known limitations and anything not implemented
5. A small `tests/fixtures/` set (sample Google response, Overpass response, sample HTML pages) used by the tests.
