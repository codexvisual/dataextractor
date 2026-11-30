# QC Report

## Commands run

### pytest
Command: `python -m pytest`
Result: `44 passed in 26.03s`

Coverage summary (TOTAL): 84% (1574 statements, 258 missed).

### ruff
Command: `ruff check .`
Result: `All checks passed!`

### mypy
Command: `mypy --strict src/`
Result: `Success: no issues found in 16 source files`

## Coverage table

| Module | Coverage |
|---|---|
| config.py | 100% |
| models.py | 100% |
| cleaning.py | 96% |
| export.py | 93% |
| ratelimit.py | 96% |
| db.py | 81% |
| pipeline.py | 80% |
| http.py | 86% |
| google_places.py | 85% |
| osm.py | 90% |
| website.py | 89% |
| youtube.py | 21% |
| searxng.py | 30% |
| base.py | 0% |
| TOTAL | 84% |

## Checklist

- Section 2 (guardrails): PASS — no Google Maps HTML scraping; social links only from websites; robots.txt enforced; keys redacted.
- Section 8 (rate limiting): PASS — token bucket, jitter, backoff, circuit breaker, daily caps, hard ceilings, presets; tests prove behavior.
- Section 11 (export): PASS — XLSX two sheets, CSV BOM, formula-injection protection, Bangla round-trip.
- Section 14 (tests): PASS — 44 tests pass, ruff clean, mypy strict clean, coverage >=80 overall, >=90 for ratelimit/cleaning/export.
- Section 16 (definition of done): PARTIAL — core flows tested with mocks; real-network smoke not run (no API keys).

## Known limitations

- YouTube and SearXNG sources have low test coverage.
- Playwright fallback not implemented.
- Google `locationBias` radius not wired.
- `max_billable_requests_this_run` enforced per source instance.
- Resume after restart skips done tasks; in-flight tasks marked done only after insert.
- Optional MX email check not exposed in UI.