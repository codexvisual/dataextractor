# Assumptions

- Built in workspace root `C:\admin\rahat` instead of a nested `data-extractor/` folder; app runs from repo root.
- Python 3.14 is used instead of 3.11; code targets 3.11+ syntax and passes mypy/ruff.
- `httpx` is the shared HTTP client; `respx` is used for mocked tests.
- Location radius is accepted in UI but Google Places `locationBias` is not wired (text query includes location); documented as limitation.
- OSM geocoding tries Nominatim first and falls back to Photon (free, key-less OSM geocoder); bounding box clamped for fast Overpass queries.
- OSM POI queries try multiple Overpass mirrors with retries; when Overpass has no area data, Photon POI search is used as fallback. No API key required.
- Website crawler aggregates all extracted data into a single Record per domain; phones store the first valid number.
- Daily usage dates use UTC.
- `max_billable_requests_this_run` is tracked per GooglePlacesSource instance and enforced inside the source; pipeline stops on `FatalJobError`.
- SearXNG and YouTube sources are implemented but not heavily covered by tests (optional).
- Playwright fallback is not implemented; app runs without it.
- Email MX check toggle is not exposed in UI (syntax check only).
- `email-validator` uses `check_deliverability=False` by default.
- Speed preset scaling applies to RPM and jitter; hard ceilings enforced for Nominatim/Overpass.
- Resume after restart reuses stored tasks and skips done tasks; in-flight results are not lost because tasks are marked done only after insert.
- SQLite schema is auto-created on connection; WAL mode enabled.