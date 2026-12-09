# Email Extractor Pro

A fast, polite, open-source website email harvester — a clean-room
reimplementation of the idea behind commercial tools like *Email Extractor 7*,
built to be faster and smarter where those tools are weakest.

This project was written from scratch. It contains **no code from any
commercial product** — only your own implementation of a well-understood task.

## Why it's better

| Capability | Typical GUI extractors | Email Extractor Pro |
|---|---|---|
| Crawling | one page at a time | **async, HTTP/2, concurrent** |
| Obfuscated emails | plain + `mailto:` only | **+ HTML entities, `[at]`/`[dot]`, Cloudflare `data-cfemail`** |
| Person names | email only | **pairs a name to each email: schema.org, `mailto:` context, local-part, proximity** |
| Validation | regex only | **regex + optional live MX/DNS check (cached)** |
| Provenance | just the address | **every email tagged with its source page(s)** |
| Politeness | often ignores robots.txt | **robots.txt + per-host rate limiting** |
| Noise | lots of `logo@2x.png` junk | **asset/placeholder filtering** |
| Output | fixed | **txt / csv / json**, scriptable |

## Install

```bash
cd email-extractor-pro
python -m venv .venv && .venv\Scripts\activate   # Windows
pip install -r requirements.txt
```

## Use

```bash
# Simplest: crawl a site, print found emails
python -m email_extractor https://example.com

# Deeper crawl, verify domains are real, save as CSV with sources
python -m email_extractor https://example.com --max-pages 300 --check-mx -f csv -o leads.csv

# Be extra polite: 1s between requests, stay on the exact host
python -m email_extractor https://example.com --delay 1 --no-subdomains
```

Key options: `--max-pages`, `--max-depth`, `--concurrency`, `--delay`,
`--check-mx`, `--no-robots`, `--no-subdomains`, `-f {txt,csv,json}`, `-o FILE`.

## As a library

```python
import asyncio
from email_extractor import crawl_site, CrawlConfig

result = asyncio.run(crawl_site("https://example.com", CrawlConfig(max_pages=50)))
for row in result.as_rows():
    print(row["email"], "->", row["sources"])
```

## Project layout

```
email_extractor/
  extract.py    # find + de-obfuscate emails from HTML/text (pure, tested)
  names.py      # pair a person's name to each email (pure, tested)
  validate.py   # syntax + optional MX validation (cached)
  crawler.py    # async, polite, scoped crawler with provenance
  cli.py        # command-line interface
tests/
  test_extract.py
```

## Names

The batch pipeline (`batch_extract.py` -> `clean_emails.py`, and the web UI)
attaches a person's name to each email where one can be found, grounded in the
page — it never invents one. Strategies, in order of confidence:

1. **schema.org `Person`** in JSON-LD or microdata (explicit name + email).
2. **`mailto:` context** — the link text, or a nearby heading / name.
3. **Email local-part** — `john.smith@acme.com` -> "John Smith". Role mailboxes
   (`info@`, `sales@`, `support@`, …) are left nameless.
4. **Visible-text proximity** — a "First Last" immediately before the address.

The cleaned CSV gains a `name` column (empty when no name was found); the raw
batch CSV carries a `names` cell aligned with its `emails` cell.

## Test

```bash
pip install pytest
pytest -q
```

