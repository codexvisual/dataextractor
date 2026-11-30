# Keyword Data Extractor

Browser-based tool to collect business data from Google Places API, OpenStreetMap, and websites.

## Setup

1. Create a virtual environment:
   ```bash
   python -m venv .venv
   .venv\Scripts\activate
   ```
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
   For development:
   ```bash
   pip install -r requirements-dev.txt
   ```
3. Copy `.env.example` to `.env` and fill in keys:
   ```bash
   copy .env.example .env
   ```
4. Run:
   ```bash
   streamlit run app.py
   ```

## API keys

- Google Places API (New) key: create in Google Cloud Console, enable Places API (New), enable billing.
- YouTube API key (optional, Phase 3): enable YouTube Data API v3.
- OSM requires no key.

## Configuration

All defaults live in `src/extractor/config.py`. Environment variables: `GOOGLE_PLACES_API_KEY`, `YOUTUBE_API_KEY`, `USER_AGENT_CONTACT`, `DEFAULT_REGION`, `SEARXNG_URL`, `DB_PATH`.

## Limits and compliance

- Rate limits, jitter, backoff, circuit breaker, daily caps enforced in `src/extractor/ratelimit.py`.
- Website crawler obeys robots.txt and sends an honest User-Agent.
- No Google Maps HTML scraping; no social media scraping.
- Footer notice in the app reminds users of compliance responsibilities.

## Tests

```bash
pytest
ruff check .
mypy --strict src/
```

## Troubleshooting

- If `streamlit` is not found, ensure the venv is activated.
- If Google returns 403, verify Places API (New) is enabled and billing is on.
- OSM source works without any API key.
- App survives restart mid-job and resumes from SQLite.