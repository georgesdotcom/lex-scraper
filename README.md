# EUR-Lex PDF scraper

Downloads the PDFs of the ECB legal acts that were released on one date from EUR-Lex. You give a date, it finds the documents of that date, downloads their PDFs, and never downloads the same document twice.

## Setup (Windows, PowerShell)

```
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install httpx beautifulsoup4 lxml pyyaml pytest
```

Put the full EUR-Lex start URL in `config/eurlex_ecb.yaml` (key `start_url`). The URL must list the newest documents first.

## Run

```
.\.venv\Scripts\python.exe -m lexscraper.run --date 2026-09-18
.\.venv\Scripts\python.exe -m lexscraper.run --date 2026-09-18 --dry-run
```

- `--date` is required and must be `YYYY-MM-DD`.
- `--dry-run` lists what would be downloaded and saves nothing.
- `--config` points to another YAML file (default `config/eurlex_ecb.yaml`).
- Output: `downloads/<date>/<date>_<document-id>.pdf` and `downloads/manifest.json`.
- Exit code 0 = fine, 1 = some documents failed, 2 = wrong date or config.
- Every run ends with a summary line: pages, scanned, on that date, downloaded, already had, other dates, date unknown, failed.

## Files

| File | Role |
|---|---|
| config/eurlex_ecb.yaml | Everything about the site: URL, labels, words, limits |
| lexscraper/config.py | Loads and checks the YAML, clear errors for missing keys |
| lexscraper/dates.py | Reads `--date`, finds dates in text (day first) |
| lexscraper/fetch.py | Polite downloader: robots.txt, delay, retries |
| lexscraper/discover.py | Finds results, dates, next page and PDF links |
| lexscraper/manifest.py | Record of downloaded documents (id and SHA-256) |
| lexscraper/run.py | Connects everything, command line |
| tests/test_scraper.py | 27 offline tests on a pretend website |

## Design decisions

- **No hard-coded selectors.** A document is found by its id in the link (the regex `document_id_regex` in the config), the date by a label such as "Date of document", the next page by `rel="next"` or the words in `next_page_words`, the PDF by "pdf" in the link. A different site needs a new YAML, not new code.
- **The date belongs to its document.** The date is read from the smallest block of the page that contains only one document. If no date is next to a result, the document page is opened and read. If the date is still unknown, the document is skipped and never guessed.
- **Only the target date.** A document is downloaded only when its date equals `--date`.
- **No duplicates.** The manifest stores the document id and the SHA-256 of the file. A second run with the same date downloads nothing. The same file under another id is stored once. The manifest is saved after every document and written through a temporary file, so a crash never leaves it half written. A damaged manifest stops the run with a message and is not overwritten.
- **Early stop.** The start URL lists the newest first. After `stop_after_older` (10) documents in a row that are older than the target date, the run stops.
- **Polite.** It reads robots.txt once per site and refuses blocked addresses. It waits `delay_seconds` (1.5) between requests, sends a clear User-Agent with a contact address, retries 429/500/502/503/504 and network errors with growing waits (3, 6, 12, 24 seconds), respects `Retry-After`, and does not retry 404.
- **Failures never crash the run.** A failed document is logged and counted, and the run continues. It is not written to the manifest, so the next run tries it again. A file is written as `.part` and renamed only when complete, and a download that is not a PDF is rejected.

## Tests

```
.\.venv\Scripts\python.exe -m pytest -q
```

27 tests, all offline on a pretend website: only the target date, no duplicates on a second run, early stop, robots.txt, retries, a failed document, a file that is not a PDF, a date read from the document page, an unknown date, dry run.

## Status and limits

- Offline tests: 27 passed.
- Live run on EUR-Lex: pending, the start URL has not been received yet. The page structure of EUR-Lex has not been checked against `discover.py` yet.
- `render_js: true` is built and tested live: a real browser (Edge, Chrome or Playwright Chromium) gets past the EUR-Lex bot check (empty 202 page). It needs `pip install playwright`. Live runs on 2026-12-08, 2026-12-04 and 2026-12-01 downloaded 3, 1 and 2 PDFs, 0 failed.
- The early stop assumes the start URL is sorted newest first.

## Licences (open source only)

| Package | Licence |
|---|---|
| httpx | BSD-3-Clause |
| beautifulsoup4 | MIT |
| lxml | BSD-3-Clause |
| PyYAML | MIT |
| pytest | MIT |

This project: MIT.