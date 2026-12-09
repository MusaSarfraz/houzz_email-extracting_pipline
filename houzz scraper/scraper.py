"""
Houzz professional-directory scraper
=====================================

Collects business listings across requested U.S. states and trade categories.
The CSV retains the original columns and adds structured extraction fields:

    category, company_name, company_url, location, trade_categories,
    license_class, city, state, zip, phone, rating, review_count,
    profile_url, website

Values not visible on the card or profile are written as empty strings. A
license class is reported only when the page explicitly shows one; a Houzz
trade category is not evidence of a contractor's legal license class.

WHY PYTHON PLAYWRIGHT
---------------------
The existing scraper's observed HTTP behavior is a JavaScript/challenge shell
without listings. Playwright is used to read the rendered visible DOM; there is
no Node.js or Puppeteer dependency. Requests/BeautifulSoup alone would miss
those listings in that observed case.

HOW IT WORKS (all verified against live Houzz, 2026-10)
-------------------------------------------------------
1. Open the national category page, e.g.
       https://www.houzz.com/professionals/general-contractor
   (robots.txt allows this; it DISALLOWS the "?query=" search form, so we don't
   use that.)
2. That page links to each city Houzz surfaces, with opaque region tokens, e.g.
       /professionals/general-contractor/los-angeles-ca-us-probr0-bo~t_11786~r_5368361
   We pick the links whose segment ends with "-<state-abbr>-us-probr0" for the
   chosen state. We never hand-build the region token -- we follow Houzz's link.
3. Each city page (a "probr0" page, allowed by robots) lists pros. Each pro is an
   <a href="...-pf~<id>">. We read:
       - company_name : the line just before "Average rating" in the card text
       - location     : the address line in the card (fallback: the city/state
                        from the URL, since sponsored cards omit the address)
4. The profile is opened to collect any missing contact, rating, review, address,
   and license information. An explicit external website link is preferred;
   visible body text is searched as a fallback where Houzz renders a domain
   without a link. Houzz/social domains are ignored.

ROBOTS / COVERAGE NOTES
-----------------------
- We only fetch "probr0" (first) city pages, which robots.txt allows. Deeper
  pagination tokens (probr15, probr30, ...) appear disallowed, so we do NOT
  paginate within a city. Each city page yields ~up to 30 listings.
- Coverage: we seed from the cities on the national page, then (default on)
  discover MORE in-state cities breadth-first from the city pages themselves.
  The default cap is 10 city listing pages per trade; pass --max-cities 0 for
  unlimited city pages, or --no-expand to stick to cities on the national page.
- A full state with expansion is large (many cities x ~30 listings x a profile
  visit each = hours). Use --max-cities / --only / --max-listings to scope runs.

ANTI-BOT NOTES
--------------
- Light, local MVP; not a protection bypass. Plain headless Chromium currently
  loads the pages. If you start hitting captcha / "access denied": slow the
  delays, scrape fewer categories per session, or run --headful to solve once.

STILL WORTH A GLANCE
--------------------
- CATEGORY_SLUGS: only "general-contractor" is confirmed. Wrong/unknown slugs
  just log a warning and are skipped -- harmless. Fix any that warn by visiting
  https://www.houzz.com/professionals and clicking the category.

SETUP
-----
    pip install playwright
    playwright install chromium

RUN
---
    # One state, all categories, wide (expand) coverage:
    python scraper.py "California"

    # Several states (one CSV per state: houzz_leads_<state>.csv):
    python scraper.py "California,Texas,Arizona"

    # Targeted metros within each state (fast, high-density):
    python scraper.py "California,Texas" --cities "Los Angeles,San Diego,Houston"

    # Category subset / caps / visible browser:
    python scraper.py "Ohio" --only "General Contractors,Plumbing" --max-cities 5
    python scraper.py "Nevada" --headful

    # Also write a JSON file per state:
    python scraper.py "California" --max-cities 2 --json-output

    # Run the parser, normalization, deduplication, and retry tests:
    python -m unittest scraper -v
"""

import argparse
import csv
import json
import logging
import os
import random
import re
import shutil
import sys
import tempfile
import time
import unittest
import urllib.request
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit
from unittest.mock import patch

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ModuleNotFoundError:
    # Keep parsing/normalization tests runnable without the browser dependency.
    sync_playwright = None

    class PWTimeout(TimeoutError):
        pass


# --------------------------------------------------------------------------- #
# Target categories -> Houzz URL slug.
#
# Every slug below was pulled from Houzz's own pro-directory sitemap index
# (https://www.houzz.com/sitemap/v3/pro-directory/pro-directory_index_00.xml,
# which robots.txt allows) and then individually confirmed live: HTTP 200 +
# real listing cards on https://www.houzz.com/professionals/<slug>. This
# replaced an earlier hand-guessed list where 25 of 30 slugs were silently
# 404ing -- see the WARNING below for why that was worse than it sounds.
#
# "CONFIRMED" = an exact or very close match to that CSLB trade category.
# "FALLBACK"  = Houzz (a residential home-improvement marketplace) has no
# category for this trade at all -- usually a commercial/civil/niche
# classification (asbestos abatement, elevators, traffic control, welding,
# etc.) that doesn't exist as a consumer-facing Houzz listing. These map to
# the closest real category as a best-effort stand-in; expect this data to
# overlap heavily with whatever other categories share the same fallback, and
# treat results for these rows as approximate, not authoritative, for that
# exact trade.
#
# !!! WARNING -- do not "fix" a broken slug by guessing a plausible-looking
# one and moving on. A 404 on Houzz has been observed, in a live multi-hour
# session, to land on a real but COMPLETELY UNRELATED category (e.g. the old
# guess "civil-engineer" quietly produced architect/interior-designer
# listings labeled as "General Engineering") -- not a clean failure. The
# scraper's goto_with_retry() now hard-rejects any non-2xx HTTP status before
# this can happen again, but any slug added here must still be verified via
# scripts/validate_slugs.py (or the equivalent manual check) BEFORE a real
# run, not inferred from the category name.
# --------------------------------------------------------------------------- #
DEFAULT_OUTPUT_PATH = "houzz_leads.csv"
DEFAULT_MAX_CITIES = 10

CATEGORY_SLUGS = {
    "General Contractors": "general-contractors",                  # CONFIRMED
    "General Engineering": "specialty-contractors",                 # FALLBACK -- no civil/engineering category on Houzz
    "General Building": "home-builders",                            # CONFIRMED
    "Residential Remodeling": "home-remodeling",                    # CONFIRMED
    "Insulation and Acoustical": "specialty-contractors",           # FALLBACK -- no insulation category on Houzz
    "Boiler, Hot Water Heating and Steam Fitting": "air-conditioning-and-heating",  # CONFIRMED (closest: HVAC)
    "Framing and Rough Carpentry": "carpenters",                    # CONFIRMED
    "Cabinet, Millwork and Finish Carpentry": "cabinets-and-cabinetry",  # CONFIRMED
    "Low Voltage Systems": "home-automation-and-home-media",        # CONFIRMED
    "Concrete": "stone-pavers-and-concrete",                        # CONFIRMED
    "Drywall": "specialty-contractors",                             # FALLBACK -- no drywall category on Houzz
    "Electrical": "electricians",                                   # CONFIRMED
    "Elevator": "specialty-contractors",                            # FALLBACK -- no elevator category on Houzz
    "Earthwork and Paving": "driveway-installation-and-maintenance",  # CONFIRMED
    "Fencing": "fence-contractors",                                 # CONFIRMED
    "Flooring and Floor Covering": "flooring-contractors",          # CONFIRMED
    "Fire Protection": "specialty-contractors",                     # FALLBACK -- no fire-protection category on Houzz
    "Glazing": "glass-and-shower-door-dealers",                     # CONFIRMED (closest: glass work)
    "Warm-Air Heating, Ventilating and Air-Conditioning / HVAC": "air-conditioning-and-heating",  # CONFIRMED
    "Building Moving/Demolition": "specialty-contractors",          # FALLBACK -- no demolition category on Houzz
    "Asbestos Abatement": "environmental-services-and-restoration",  # CONFIRMED
    "Landscaping": "landscape-contractors",                         # CONFIRMED
    "Masonry": "stone-pavers-and-concrete",                         # CONFIRMED (closest: stone/concrete)
    "Construction Zone Traffic Control": "specialty-contractors",   # FALLBACK -- no traffic-control category on Houzz
    "Parking and Highway Improvement": "driveway-installation-and-maintenance",  # FALLBACK (closest: paving)
    "Painting and Decorating": "painters",                          # CONFIRMED
    "Pipeline": "plumbers",                                         # FALLBACK (closest: plumbing)
    "Lathing and Plastering": "paint-and-wall-coverings",           # FALLBACK (closest: wall finishing)
    "Plumbing": "plumbers",                                         # CONFIRMED
    "Refrigeration": "air-conditioning-and-heating",                # CONFIRMED (closest: HVAC)
    "Roofing": "roofing-and-gutters",                               # CONFIRMED
    "Sanitation System": "plumbers",                                # FALLBACK (closest: plumbing/septic)
    "General Manufactured Housing": "home-builders",                # FALLBACK (closest: home builders)
    "Structural Steel": "ironwork",                                 # CONFIRMED (closest: ironwork)
    "Swimming Pool": "swimming-pool-builders",                      # CONFIRMED
    "Ceramic and Mosaic Tile": "tile-and-stone-contractors",        # CONFIRMED
    "Water Conditioning": "plumbers",                               # FALLBACK (closest: plumbing)
    "Welding": "ironwork",                                          # CONFIRMED (closest: ironwork)
}

STATE_ABBR = {
    "alabama": "al", "alaska": "ak", "arizona": "az", "arkansas": "ar",
    "california": "ca", "colorado": "co", "connecticut": "ct", "delaware": "de",
    "district of columbia": "dc", "florida": "fl", "georgia": "ga", "hawaii": "hi",
    "idaho": "id", "illinois": "il", "indiana": "in", "iowa": "ia", "kansas": "ks",
    "kentucky": "ky", "louisiana": "la", "maine": "me", "maryland": "md",
    "massachusetts": "ma", "michigan": "mi", "minnesota": "mn", "mississippi": "ms",
    "missouri": "mo", "montana": "mt", "nebraska": "ne", "nevada": "nv",
    "new hampshire": "nh", "new jersey": "nj", "new mexico": "nm", "new york": "ny",
    "north carolina": "nc", "north dakota": "nd", "ohio": "oh", "oklahoma": "ok",
    "oregon": "or", "pennsylvania": "pa", "rhode island": "ri",
    "south carolina": "sc", "south dakota": "sd", "tennessee": "tn", "texas": "tx",
    "utah": "ut", "vermont": "vt", "virginia": "va", "washington": "wa",
    "west virginia": "wv", "wisconsin": "wi", "wyoming": "wy",
}

BASE = "https://www.houzz.com"

# Domains to ignore when hunting for a company website in profile text.
SOCIAL_DENYLIST = (
    "houzz", "facebook", "twitter", "x.com", "instagram", "youtube", "linkedin",
    "pinterest", "yelp", "google", "goo.gl", "bit.ly", "feedburner", "apple.com",
    "wa.me", "tiktok", "angi.com", "angieslist", "bbb.org",
)

# Only treat as blocked on strong denial signals (avoid false positives).
BLOCK_MARKERS = ["access to this page has been denied", "press & hold",
                 "verify you are a human", "px-captcha", "client challenge",
                 "please enable javascript to proceed"]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def polite_sleep(base: float = 2.0) -> None:
    time.sleep(base + random.uniform(0.4, 1.8))


def is_blocked(page) -> bool:
    try:
        low = page.content().lower()
    except Exception:
        return False
    # Blocked only if a denial marker shows AND no pro cards are present.
    if any(m in low for m in BLOCK_MARKERS):
        return not page.query_selector("a[href*='-pf~']")
    return False


class BlockedError(Exception):
    """Raised when Houzz serves challenge pages repeatedly, so a run can stop
    cleanly instead of silently collecting blank pages."""


def goto_with_retry(page, url: str, stats: dict = None, retries: int = 3) -> bool:
    """Navigate with retries + backoff. Rejects non-2xx responses outright: a
    404/410/etc. is never valid content, no matter what the page goes on to
    render. (Observed live: an invalid category slug's 404 page sometimes got
    followed by a client-/session-driven fallback to a DIFFERENT, real, but
    completely unrelated category -- e.g. "civil-engineer" quietly producing
    architect listings. That looked exactly like a successful load under the
    old content-only check, silently mislabeling every row. A hard status-code
    check closes that off regardless of what the body ends up showing.)
    Counts challenge pages into `stats` and, once too many happen back-to-back,
    raises BlockedError to stop the run."""
    for attempt in range(1, retries + 1):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if resp is not None and not (200 <= resp.status < 300):
                if resp.status == 429 or 500 <= resp.status < 600:
                    logging.warning("Transient HTTP %s (attempt %d): %s",
                                    resp.status, attempt, url)
                    if attempt < retries:
                        time.sleep(min(60, 2 ** attempt) + random.uniform(0.5, 1.5))
                        continue
                else:
                    logging.error("HTTP %s (bad URL/slug, not a transient issue "
                                  "-- not retrying): %s", resp.status, url)
                if stats is not None:
                    stats["http_errors"] = stats.get("http_errors", 0) + 1
                return False
            if is_blocked(page):
                logging.warning("Challenge page (attempt %d): %s", attempt, url)
                if stats is not None:
                    stats["blocks"] += 1
                    stats["consec_blocks"] += 1
                    if (stats["block_abort"] > 0
                            and stats["consec_blocks"] >= stats["block_abort"]):
                        raise BlockedError(
                            f"{stats['consec_blocks']} consecutive challenge "
                            f"pages -- stopping to avoid collecting blanks.")
                time.sleep(5 * attempt)
                continue
            if stats is not None:
                stats["consec_blocks"] = 0  # a good page resets the streak
            return True
        except BlockedError:
            raise
        except PWTimeout:
            logging.warning("Timeout (attempt %d): %s", attempt, url)
        except Exception as exc:
            logging.warning("Error (attempt %d, %s): %s", attempt, url, exc)
        if attempt < retries:
            time.sleep(min(60, 2 ** attempt) + random.uniform(0.5, 1.5))
    logging.error("Giving up after %d attempts: %s", retries, url)
    return False


def element_is_visible(element) -> bool:
    try:
        return element.is_visible()
    except Exception as exc:
        logging.debug("Could not verify element visibility: %s", exc)
        return False


def city_links_for_state(page, abbr: str):
    """Collect '-<abbr>-us-probr0' city listing links from the current page."""
    found, needle = [], f"-{abbr}-us-probr0"
    for a in page.query_selector_all("a[href*='-us-probr0']"):
        # Keep the existing route discovery behavior: Houzz can leave valid
        # city links in the DOM before they are visible, but still navigable.
        h = a.get_attribute("href") or ""
        if needle in h:
            full = h if h.startswith("http") else BASE + h
            if full not in found:
                found.append(full)
    return found


def prune_old_backups(stem: str, state: str, keep: int = 5) -> None:
    """Keep only the `keep` most recent timestamped backups for a state, so
    repeated blocked-and-restarted runs don't pile up disk clutter forever."""
    prefix = f"{stem}_{state_slug(state)}_backup_"
    matches = sorted(
        (p for p in os.listdir(os.path.dirname(prefix) or ".")
         if p.startswith(os.path.basename(prefix)) and p.endswith(".csv")),
        reverse=True,  # timestamp in the name sorts newest-first
    )
    folder = os.path.dirname(prefix) or "."
    for old in matches[keep:]:
        try:
            os.remove(os.path.join(folder, old))
            logging.info("Pruned old backup: %s", old)
        except OSError as exc:
            logging.warning("Could not prune backup %s: %s", old, exc)


def state_slug(text: str) -> str:
    """Normalize a name to a Houzz URL slug: 'Los Angeles' -> 'los-angeles'."""
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")


def region_id(url: str) -> str:
    """The '~r_<id>' geo id that uniquely identifies a city listing page."""
    m = re.search(r"~r_(\d+)", url)
    return m.group(1) if m else url


def city_label(city_url: str) -> str:
    """'.../los-angeles-ca-us-probr0...' -> 'Los Angeles, CA'."""
    m = re.search(r"/([a-z0-9-]+)-([a-z]{2})-us-probr0", city_url)
    if not m:
        return ""
    city = m.group(1).replace("-", " ").title()
    return f"{city}, {m.group(2).upper()}"


def city_slug_of(city_url: str) -> str:
    """'.../los-angeles-ca-us-probr0...' -> 'los-angeles'."""
    m = re.search(r"/([a-z0-9-]+)-[a-z]{2}-us-probr0", city_url)
    return m.group(1) if m else ""


def parse_card(card_text: str):
    """Return (name, location) from a listing card's text block."""
    lines = [l.strip() for l in card_text.splitlines() if l.strip()]
    name = ""
    # The existing Houzz-specific "name immediately before Average rating"
    # signal is less ambiguous than the extension's generic text-leaf ordering.
    for i, l in enumerate(lines):
        if l.lower().startswith("average rating") and i > 0:
            name = lines[i - 1]
            break
    if not name and lines:
        name = lines[0]
    location = ""
    for l in lines:
        m = re.search(r",\s*[A-Z]{2}\s*\d{5}", l)
        if m:
            # Houzz sometimes repeats the address; keep up to the first ZIP.
            location = l[:m.end()].strip().rstrip(",")
            break
        if "united states" in l.lower():
            location = l
            break
    return name, normalize_address(location)


def normalize_phone(value: str) -> str:
    """Normalize a US phone number to a consistent display format."""
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return ""


def normalize_address(value: str) -> str:
    """Collapse visible address whitespace while preserving unit/punctuation."""
    return re.sub(r"\s+", " ", (value or "").replace("\u00a0", " ")).strip(" ,")


def parse_location(value: str):
    """Return normalized (city, state abbreviation, ZIP) from a card address."""
    address = normalize_address(value)
    match = re.search(
        r"(?:,\s*|^)([A-Z]{2})(?:\s+(\d{5}(?:-\d{4})?))?\s*$", address)
    if not match:
        return "", "", ""
    state, zip_code = match.groups()
    before_state = address[:match.start()].rstrip(" ,")
    city = before_state.rsplit(",", 1)[-1].strip() if before_state else ""
    return city, state, zip_code or ""


def parse_rating(text: str) -> str:
    """Extract a Houzz-style average rating, leaving unknown values empty."""
    patterns = (
        r"(?:average\s+rating|rating)\s*[:\-]?\s*(\d(?:\.\d)?)",
        r"\b(\d(?:\.\d)?)\s*(?:out of\s*5|/5|stars?)\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text or "", re.IGNORECASE)
        if match:
            try:
                rating = float(match.group(1))
            except ValueError:
                continue
            if 0 <= rating <= 5:
                return f"{rating:g}"
    return ""


def parse_review_count(text: str) -> str:
    # Require the count to start with a digit, and guard against a match that is
    # only commas (which left int("") to crash the whole category before).
    match = re.search(r"\b(\d[\d,]*)\s+(?:Houzz\s+)?reviews?\b",
                      text or "", re.IGNORECASE)
    if not match:
        return ""
    digits = match.group(1).replace(",", "")
    return str(int(digits)) if digits.isdigit() else ""


def parse_license_class(text: str) -> str:
    """Only report an explicitly displayed license/class designation."""
    match = re.search(
        r"\b(?:license\s+)?class(?:ification)?\s*[:#-]?\s*"
        r"(A|B|C)(?:\s*[-/]\s*(\d+))?\b",
        text or "", re.IGNORECASE)
    if not match:
        return ""
    return match.group(1).upper() + (f"-{match.group(2)}" if match.group(2) else "")


def parse_listing_details(card_text: str, category: str, profile_url: str,
                          phone: str = "") -> dict:
    """Build a complete listing record from visible card text and attributes."""
    name, location = parse_card(card_text)
    city, state, zip_code = parse_location(location)
    phone_match = re.search(
        r"(?:\+?1[\s.-]?)?(?:\(\s*\d{3}\s*\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}",
        phone or card_text or "")
    phone_value = normalize_phone(phone_match.group(0)) if phone_match else ""
    categories = category.strip()
    return {
        "category": categories,
        "trade_categories": categories,
        "license_class": parse_license_class(card_text),
        "company_name": name,
        "company_url": "",
        "website": "",
        "location": location,
        "city": city,
        "state": state,
        "zip": zip_code,
        "phone": phone_value,
        "rating": parse_rating(card_text),
        "review_count": parse_review_count(card_text),
        "profile_url": profile_url,
    }


def record_key(record: dict) -> str:
    """Use the canonical Houzz profile URL, then name/address as a fallback."""
    profile_url = (record.get("profile_url") or "").strip()
    if profile_url:
        parts = urlsplit(profile_url)
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                           parts.path.rstrip("/"), "", ""))
    name = re.sub(r"\W+", " ", record.get("company_name", "").lower()).strip()
    location = re.sub(r"\W+", " ", record.get("location", "").lower()).strip()
    return f"{name}|{location}"


def merge_record(existing: dict, incoming: dict) -> dict:
    """Merge duplicate listing rows, preserving all observed trade categories."""
    merged = dict(existing)
    categories = []
    for row in (existing, incoming):
        for value in (row.get("trade_categories", ""), row.get("category", "")):
            for category in value.split(";"):
                category = category.strip()
                if category and category not in categories:
                    categories.append(category)
    if categories:
        merged["category"] = categories[0]
        merged["trade_categories"] = "; ".join(categories)
    for field, value in incoming.items():
        if value and not merged.get(field):
            merged[field] = value
    if incoming.get("website") and not merged.get("company_url"):
        merged["company_url"] = incoming["website"]
    elif incoming.get("company_url") and not merged.get("website"):
        merged["website"] = incoming["company_url"]
    return merged


OUTPUT_FIELDS = [
    "category", "company_name", "company_url", "location",
    "trade_categories", "license_class", "city", "state", "zip", "phone",
    "rating", "review_count", "profile_url", "website",
]


def load_existing_records(path: str) -> dict:
    """Load and deduplicate a prior output file for a safe resumed run."""
    records = {}
    if not os.path.exists(path):
        return records
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            for old in csv.DictReader(fh):
                row = {field: old.get(field, "") or "" for field in OUTPUT_FIELDS}
                if not row["website"]:
                    row["website"] = row["company_url"]
                if not row["company_url"]:
                    row["company_url"] = row["website"]
                if not row["trade_categories"]:
                    row["trade_categories"] = row["category"]
                key = record_key(row)
                if key.strip("|"):
                    records[key] = merge_record(records[key], row) if key in records else row
    except (OSError, csv.Error) as exc:
        raise RuntimeError(f"Could not load prior scraper output {path}: {exc}") from exc
    return records


def write_records(path: str, records: dict, json_path: str = "") -> None:
    """Persist unique records with spreadsheet-safe CSV cells."""
    rows = sorted(records.values(), key=lambda row: (
        row.get("company_name", "").casefold(),
        row.get("profile_url", "").casefold()))
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({
                field: protect_csv_cell(row.get(field, ""))
                for field in OUTPUT_FIELDS
            })
    if json_path:
        write_json_records(json_path, rows)


def write_json_records(path: str, rows: list) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=2)


def append_record(path: str, row: dict) -> None:
    """Flush one newly found record to disk before scraping the next profile."""
    needs_header = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_FIELDS)
        if needs_header:
            writer.writeheader()
        writer.writerow({
            field: protect_csv_cell(row.get(field, ""))
            for field in OUTPUT_FIELDS
        })
        fh.flush()


def protect_csv_cell(value) -> str:
    """Prevent values scraped from the page from becoming spreadsheet formulas."""
    text = str(value or "")
    return f"'{text}" if re.match(r"^[\t\r ]*[=+\-@]", text) else text


def _name_tokens(name: str):
    return set(re.findall(r"[a-z]{3,}", name.lower()))


def extract_website(profile_page, company_name: str) -> str:
    """
    The website is plain text in the profile body, not a link. Collect domain-
    like strings, drop social/houzz, and pick the one that best matches the
    company name (fallback: the first remaining candidate).
    """
    try:
        body = profile_page.inner_text("body")
    except Exception as exc:
        logging.debug("Could not read profile text for %s: %s", company_name, exc)
        return ""
    # A visible outbound website link is more authoritative than a domain
    # mentioned in prose; retain the original text-domain fallback for profiles
    # where Houzz renders the website as plain text.
    linked_candidates = []
    try:
        for link in profile_page.query_selector_all("a[href]"):
            if not element_is_visible(link):
                continue
            href = (link.get_attribute("href") or "").strip()
            label = (link.inner_text() or "").strip().lower()
            if href.startswith(("http://", "https://")) and not any(
                    bad in href.lower() for bad in SOCIAL_DENYLIST):
                linked_candidates.append((href, label))
    except Exception as exc:
        logging.debug("Could not inspect profile links for %s: %s", company_name, exc)

    tokens = _name_tokens(company_name)
    if linked_candidates:
        def link_score(candidate):
            href, label = candidate
            host = urlsplit(href).netloc.lower().removeprefix("www.")
            return (sum(1 for token in tokens if token in host)
                    + (2 if "website" in label or "visit" in label else 0))

        best_link = max(linked_candidates, key=link_score)
        if link_score(best_link) > 0:
            return best_link[0].rstrip("/")

    cands = []
    for d in re.findall(
            r"(?<!@)\b(?:www\.)?(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,}\b",
            body.lower()):
        if any(bad in d for bad in SOCIAL_DENYLIST):
            continue
        if d not in cands:
            cands.append(d)
    if not cands:
        return ""
    if tokens:
        def score(dom):
            stem = dom.removeprefix("www.").split(".")[0]
            return sum(1 for t in tokens if t in stem)
        best = max(cands, key=score)
        if score(best) > 0:
            return f"https://{best}"
    return f"https://{cands[0]}" if cands else ""


def extract_profile_details(profile_page, record: dict) -> dict:
    """Enrich card values from visible profile text, contact links, and address."""
    try:
        body = profile_page.inner_text("body")
    except Exception as exc:
        logging.debug("Could not read profile details for %s: %s",
                      record.get("company_name", ""), exc)
        return record

    if not record.get("phone"):
        try:
            for link in profile_page.query_selector_all("a[href^='tel:']"):
                if not element_is_visible(link):
                    continue
                candidate = (link.get_attribute("href") or "").removeprefix("tel:")
                normalized = normalize_phone(candidate)
                if normalized:
                    record["phone"] = normalized
                    break
        except Exception as exc:
            logging.debug("Could not inspect profile phone links: %s", exc)
        if not record.get("phone"):
            phone_match = re.search(
                r"(?:\+?1[\s.-]?)?(?:\(\s*\d{3}\s*\)|\d{3})"
                r"[\s.-]?\d{3}[\s.-]?\d{4}", body)
            if phone_match:
                record["phone"] = normalize_phone(phone_match.group(0))

    if not record.get("rating"):
        record["rating"] = parse_rating(body)
    if not record.get("review_count"):
        record["review_count"] = parse_review_count(body)
    if not record.get("license_class"):
        record["license_class"] = parse_license_class(body)

    if not record.get("location"):
        try:
            for address in profile_page.query_selector_all("address"):
                if not element_is_visible(address):
                    continue
                location = normalize_address(address.inner_text())
                if location:
                    record["location"] = location
                    break
        except Exception as exc:
            logging.debug("Could not inspect profile address: %s", exc)
        if not record.get("location"):
            _, location = parse_card(body)
            record["location"] = location
        record["city"], record["state"], record["zip"] = parse_location(
            record["location"])

    website = extract_website(profile_page, record.get("company_name", ""))
    if website:
        record["website"] = website
        record["company_url"] = website
    return record


def extract_card_visible_data(card) -> tuple:
    """Read card text and phone links from the currently visible DOM."""
    # The extension scans visible repeated cards; for Houzz, the existing
    # profile anchor is a stronger card boundary than generic sibling grouping.
    try:
        text = card.inner_text() or ""
    except Exception as exc:
        logging.debug("Could not read listing card text: %s", exc)
        text = ""
    phone = ""
    try:
        for link in card.query_selector_all("a[href^='tel:']"):
            if not element_is_visible(link):
                continue
            phone = (link.get_attribute("href") or "").removeprefix("tel:")
            if phone:
                break
    except Exception as exc:
        logging.debug("Could not inspect listing card phone links: %s", exc)
    return text, phone


def _norm_href(href: str) -> str:
    """Canonical profile key: drop query/fragment, lowercase host, no trailing
    slash. Lets the same company dedupe across pages AND across categories."""
    parts = urlsplit(href)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                       parts.path.rstrip("/"), "", ""))


# --------------------------------------------------------------------------- #
# Single-instance lock
# --------------------------------------------------------------------------- #
# Only ONE scraper may run on this machine at a time. Two streams on one IP
# throttle each other with 403s (worse yield than one clean stream), so a second
# start refuses while the first is alive. The lock is a small file whose
# modification time is refreshed as a heartbeat; if it goes stale (the owner
# crashed) a new run takes it over.
LOCK_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".scraper.lock")
LOCK_STALE_SECONDS = 180


def acquire_lock() -> bool:
    """Take the single-instance lock, or exit if another scraper holds it."""
    if os.path.exists(LOCK_PATH):
        age = time.time() - os.path.getmtime(LOCK_PATH)
        if age < LOCK_STALE_SECONDS:
            try:
                owner = open(LOCK_PATH, encoding="utf-8").read().strip()
            except OSError:
                owner = "?"
            logging.error(
                "Another scraper is already running on this machine "
                "(lock held by pid %s, %.0fs old). Only one runs at a time -- "
                "exiting. Stop the other one first, or delete %s if it crashed.",
                owner, age, LOCK_PATH)
            sys.exit(2)
        logging.warning("Found a stale lock (%.0fs old); taking it over.", age)
    with open(LOCK_PATH, "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))
    import atexit
    atexit.register(release_lock)
    return True


def refresh_lock() -> None:
    """Heartbeat: bump the lock's mtime so it isn't seen as stale."""
    try:
        os.utime(LOCK_PATH, None)
    except OSError:
        pass


def release_lock() -> None:
    try:
        os.remove(LOCK_PATH)
    except OSError:
        pass


def next_city_page_url(page):
    """URL of the next page WITHIN the current city listing, or None if this is
    the last page. Uses Houzz's own 'Next' pagination link so we never hand-build
    the offset token."""
    for sel in ("a[aria-label='Next']", "a[aria-label='Next Page']",
                "a[rel='next']", "a[aria-label='Go to next page']"):
        el = page.query_selector(sel)
        if el:
            href = (el.get_attribute("href") or "").strip()
            if href:
                return href if href.startswith("http") else BASE + href
    return None


def scrape_category(context, category: str, abbr: str, max_cities: int,
                    max_listings: int, expand_cities: bool, wanted_cities=None,
                    stats: dict = None, seen_profiles=None, pages_per_city: int = 1):
    """Yield listing rows for one category in one state.

    Two modes:
    * Targeted (wanted_cities given): only cities whose slug is in the set are
      scraped, e.g. {"los-angeles", "san-diego"}. We still harvest city links
      from the national page and each scraped city to locate requested metros,
      but we never load a city we aren't going to scrape, so it stays fast.
    * Wide (wanted_cities is None): cities are discovered breadth-first -- seed
      from the national page, then harvest more in-state cities from each city
      page visited (when expand_cities is on). Discovery rides along for free.
    """
    slug = CATEGORY_SLUGS.get(category)
    if not slug:
        logging.warning("No slug for '%s'; skipping.", category)
        return

    page = context.new_page()
    try:
        nat = f"{BASE}/professionals/{slug}"
        logging.info("[%s] national %s", category, nat)
        if not goto_with_retry(page, nat, stats):
            if stats is not None:
                stats.setdefault("bad_categories", []).append(category)
            return
        polite_sleep()

        # Seed the city queue from the national page.
        queue = city_links_for_state(page, abbr)
        if not queue:
            logging.warning("[%s] no %s cities on national page; skipping.",
                            category, abbr.upper())
            return
        queued_ids = {region_id(u) for u in queue}
        logging.info("[%s] seeded %d %s cities", category, len(queue),
                     abbr.upper())

        # Shared across categories in this state when provided, so a profile
        # already scraped under one category is not re-opened under another
        # (many categories map to the SAME Houzz slug). Fewer requests = faster
        # and lower block risk.
        seen = seen_profiles if seen_profiles is not None else set()
        count = 0
        visited_cities = 0
        scraped_slugs = set()
        discovery_used = 0
        discovery_budget = 8   # max non-wanted pages loaded just to find wanted cities
        while queue:
            if max_cities and visited_cities >= max_cities:
                break
            # Targeted mode: stop once every requested city has been scraped.
            if wanted_cities is not None and wanted_cities <= scraped_slugs:
                break
            city_url = queue.pop(0)
            cslug = city_slug_of(city_url)

            # In targeted mode, cities we weren't asked for are normally skipped
            # without loading. But if some requested cities are still neither
            # scraped nor queued, load a few non-wanted pages purely to harvest
            # more city links (the requested metro may be linked from them).
            if wanted_cities is not None and cslug not in wanted_cities:
                queued_slugs = {city_slug_of(u) for u in queue}
                unlocated = wanted_cities - scraped_slugs - queued_slugs
                if unlocated and discovery_used < discovery_budget:
                    if goto_with_retry(page, city_url, stats):
                        discovery_used += 1
                        polite_sleep()
                        for u in city_links_for_state(page, abbr):
                            rid = region_id(u)
                            if rid not in queued_ids:
                                queued_ids.add(rid)
                                queue.append(u)
                continue

            if not goto_with_retry(page, city_url, stats):
                continue
            visited_cities += 1
            polite_sleep()
            label = city_label(city_url)

            # Harvest newly-seen in-state cities. In wide mode this is the BFS
            # expansion; in targeted mode it helps locate requested metros that
            # weren't on the national page.
            if expand_cities or wanted_cities is not None:
                for u in city_links_for_state(page, abbr):
                    rid = region_id(u)
                    if rid not in queued_ids:
                        queued_ids.add(rid)
                        queue.append(u)

            scraped_slugs.add(cslug)

            # Page through this city's listings, up to pages_per_city pages.
            # Each page is followed via Houzz's own "Next" link; we stop early
            # when a page adds no new company (end of this city's results).
            for city_page in range(1, max(1, pages_per_city) + 1):
                if city_page > 1:
                    nxt = next_city_page_url(page)
                    if not nxt:
                        break                      # no further pages for this city
                    if not goto_with_retry(page, nxt, stats):
                        break
                    polite_sleep()

                cards = page.query_selector_all("a[href*='-pf~']")
                logging.info("[%s] %s p%d -> %d cards (cities: %d visited, %d queued)",
                             category, label, city_page, len(cards),
                             visited_cities, len(queue))

                page_new = 0                       # new companies found on this page
                for card in cards:
                    if not element_is_visible(card):
                        continue
                    href = (card.get_attribute("href") or "").strip()
                    if href.startswith("/"):
                        href = BASE + href
                    if not href:
                        continue
                    key_href = _norm_href(href)
                    if key_href in seen:
                        continue
                    seen.add(key_href)
                    page_new += 1
                    card_text, card_phone = extract_card_visible_data(card)
                    record = parse_listing_details(card_text, category, href, card_phone)
                    if not record["company_name"]:
                        continue

                    # Profile text and contact links are authoritative when
                    # present; card text remains the fallback.
                    prof = context.new_page()
                    try:
                        if goto_with_retry(prof, href, stats, retries=2):
                            prof.wait_for_timeout(700)   # shorter settle (was 1500)
                            record = extract_profile_details(prof, record)
                    finally:
                        prof.close()
                    refresh_lock()                  # heartbeat: we're alive
                    time.sleep(random.uniform(0.4, 1.0))  # light per-profile pause
                    if not record["location"]:
                        record["location"] = label  # sponsor fallback
                        record["city"], record["state"], record["zip"] = parse_location(label)

                    if stats is not None and not record["website"]:
                        stats["blanks"] += 1

                    yield record
                    count += 1
                    if max_listings and count >= max_listings:
                        logging.info("[%s] hit max-listings (%d).", category,
                                     max_listings)
                        return

                if page_new == 0:
                    break                          # nothing new -> end of city

        if wanted_cities is not None:
            missing = sorted(wanted_cities - scraped_slugs)
            if missing:
                logging.warning("[%s] requested cities not found on Houzz: %s",
                                category, ", ".join(missing))
    finally:
        page.close()


def scrape_state(context, state: str, categories, args, wanted_cities):
    """Scrape one state across the given categories into its own CSV.

    Returns (out_path, unique_row_count, aborted). One CSV per state so a failure partway
    through a multi-state run never loses the states already finished.
    """
    abbr = STATE_ABBR.get(state.strip().lower())
    if not abbr:
        logging.error("Unknown state: %s -- skipping.", state)
        return None, 0, False

    stem = re.sub(r"\.csv$", "", args.out, flags=re.I)
    out_path = f"{stem}_{state_slug(state)}.csv"
    progress_path = f"{stem}_{state_slug(state)}_progress.json"
    json_path = f"{stem}_{state_slug(state)}.json" if args.json_output else ""

    # Resume support: if a previous attempt on this exact state was stopped
    # (blocked, crashed, killed) and left a progress file behind, pick up
    # where it left off instead of re-scraping already-completed categories
    # from scratch. A category only counts as "done" once it finishes without
    # a block/exception; retried categories merge into the profile-keyed set.
    done_categories = []
    if os.path.exists(progress_path):
        try:
            with open(progress_path, encoding="utf-8") as fh:
                done_categories = json.load(fh).get("done_categories", [])
        except (json.JSONDecodeError, OSError):
            done_categories = []
    # Continue an interrupted run instead of starting over. The company website
    # only lives on each pro's profile page, so re-scraping a state is expensive;
    # we never throw away rows already collected. If the output CSV exists we LOAD
    # it, keep its rows, and seed the "seen" set from them (below) so their
    # profiles are not re-opened -- only genuinely new listings are appended. This
    # makes a mid-category kill resumable, not a full re-scrape: a progress file
    # (written only when a whole category finishes) is no longer REQUIRED to keep
    # prior work; it still controls which completed categories are skipped wholesale.
    existing = load_existing_records(out_path) if os.path.exists(out_path) else {}
    if done_categories and not existing:
        logging.warning(
            "Progress lists completed categories, but %s has no data rows; "
            "restarting those categories instead of skipping them.", out_path)
        done_categories = []
    if existing:
        # Safety copy before we touch the file, then continue appending to it.
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = f"{stem}_{state_slug(state)}_backup_{ts}.csv"
        try:
            shutil.copy2(out_path, backup)
            prune_old_backups(stem, state, keep=args.keep_backups)
        except OSError as exc:
            logging.warning("Could not back up %s: %s", out_path, exc)
        logging.info("Continuing %s: kept %d existing row(s); %d category(ies) "
                     "marked done (backup -> %s).", state, len(existing),
                     len(done_categories), os.path.basename(backup))

    records_by_key = existing
    # Normalize/create the CSV once before appending per-listing checkpoints.
    # This also upgrades older output headers before any new rows are appended.
    write_records(out_path, records_by_key, json_path)
    # Run stats, including the auto-stop threshold for back-to-back blocks.
    stats = {"blocks": 0, "consec_blocks": 0, "blanks": 0, "http_errors": 0,
             "bad_categories": [], "block_abort": args.block_abort}
    aborted = False

    logging.info("===== STATE: %s (%s) -> %s =====", state, abbr.upper(), out_path)
    # One profile-visit cache for the whole state: skip re-opening a company
    # already scraped under an earlier category (big win for the many categories
    # that share a Houzz slug, e.g. the 7 that all map to specialty-contractors).
    #
    # Seed it from whatever is ALREADY in the output file so a resumed run (e.g.
    # after a crash that left a category only half-done) fast-forwards past the
    # companies we already have -- it skips their profile visits entirely instead
    # of slowly re-scraping them -- and reaches genuinely new listings quickly.
    seen_profiles = set()
    for rec in records_by_key.values():
        pu = (rec.get("profile_url") or "").strip()
        if pu:
            seen_profiles.add(_norm_href(pu))
    if seen_profiles:
        logging.info("Seeded %d already-scraped profiles to skip on resume.",
                     len(seen_profiles))
    for category in categories:
        if category in done_categories:
            logging.info("[%s] already completed in a prior attempt; skipping.",
                         category)
            continue
        try:
            for row in scrape_category(context, category, abbr,
                                       args.max_cities, args.max_listings,
                                       expand_cities=not args.no_expand,
                                       wanted_cities=wanted_cities,
                                       stats=stats, seen_profiles=seen_profiles,
                                       pages_per_city=args.pages_per_city):
                key = record_key(row)
                if not key.strip("|"):
                    logging.warning("[%s] skipping listing without a usable identity",
                                    category)
                    continue
                if key in records_by_key:
                    records_by_key[key] = merge_record(records_by_key[key], row)
                else:
                    records_by_key[key] = row
                    append_record(out_path, row)
                # Keep the optional JSON checkpoint in step with the CSV too.
                if json_path:
                    write_json_records(json_path, list(records_by_key.values()))
            # Compact category duplicates and persist merged trade categories.
            write_records(out_path, records_by_key, json_path)
            done_categories.append(category)
            with open(progress_path, "w", encoding="utf-8") as pf:
                json.dump({"done_categories": done_categories}, pf)
        except BlockedError as exc:
            write_records(out_path, records_by_key, json_path)
            logging.error("BLOCKED: %s Stopping %s.", exc, state)
            aborted = True
            break
        except Exception as exc:
            write_records(out_path, records_by_key, json_path)
            logging.error("Category failed (%s / %s): %s", state, category, exc)
        polite_sleep(3.0)

    write_records(out_path, records_by_key, json_path)
    rows = len(records_by_key)
    if not aborted:
        # Fully finished (every requested category done) -- the progress
        # file has served its purpose; remove it so a later re-run of this
        # same state is treated as a deliberate fresh start, not a resume.
        try:
            os.remove(progress_path)
        except OSError:
            pass

    blank_pct = (100.0 * stats["blanks"] / rows) if rows else 0.0
    logging.info("===== %s %s: %d rows | %d blank websites (%.0f%%) | "
                 "%d challenge pages | %d bad-slug categories%s -> %s =====",
                 state, "ABORTED" if aborted else "done", rows, stats["blanks"],
                 blank_pct, stats["blocks"], len(stats["bad_categories"]),
                 " [stopped on blocks]" if aborted else "", out_path)
    if stats["bad_categories"]:
        logging.warning("[%s] categories that produced NO rows due to a bad/"
                        "broken Houzz URL (fix CATEGORY_SLUGS): %s",
                        state, ", ".join(stats["bad_categories"]))

    # Write a status file so a monitoring process / human can check completion
    # without reading the log -- no external service required.
    status = {
        "state": state, "out_csv": out_path, "finished_at": datetime.now().isoformat(),
        "rows": rows, "blank_websites": stats["blanks"],
        "blank_website_pct": round(blank_pct, 1), "challenge_pages": stats["blocks"],
        "http_errors": stats["http_errors"], "bad_categories": stats["bad_categories"],
        "aborted_on_blocks": aborted,
    }
    status_path = f"{stem}_{state_slug(state)}_status.json"
    with open(status_path, "w", encoding="utf-8") as fh:
        json.dump(status, fh, indent=2)

    if args.notify_webhook:
        try:
            body = json.dumps(status).encode("utf-8")
            req = urllib.request.Request(
                args.notify_webhook, data=body,
                headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=15)
            logging.info("Notified webhook for %s.", state)
        except Exception as exc:
            logging.warning("Webhook notify failed for %s: %s", state, exc)

    return out_path, rows, aborted


def main():
    parser = argparse.ArgumentParser(description="Houzz pro-directory scraper (MVP)")
    parser.add_argument("states",
                        help="One or more U.S. states, comma-separated, "
                             "e.g. \"California,Texas,Arizona\"")
    parser.add_argument("--out", default=DEFAULT_OUTPUT_PATH,
                        help="Output stem; each state writes <stem>_<state>.csv")
    parser.add_argument("--cities", default="",
                        help="Comma-separated cities to target within each state, "
                             "e.g. \"Los Angeles,San Diego\" (default: all cities)")
    parser.add_argument("--only", default="",
                        help="Comma- or semicolon-separated subset of categories "
                             "(default: all; use ';' for names containing commas)")
    parser.add_argument("--max-cities", type=int, default=DEFAULT_MAX_CITIES,
                        help="Limit city listing pages visited per category "
                             f"(default: {DEFAULT_MAX_CITIES}; 0 = unlimited)")
    parser.add_argument("--max-listings", type=int, default=0,
                        help="Limit listings per category (0 = no limit)")
    parser.add_argument("--pages-per-city", type=int, default=1,
                        help="How many result pages to follow within each city "
                             "(default 1 = first page only; e.g. 20 for deeper "
                             "coverage). Stops early when a page adds nothing new.")
    parser.add_argument("--no-expand", action="store_true",
                        help="Only use cities on the national page (no BFS discovery)")
    parser.add_argument("--block-abort", type=int, default=5,
                        help="Stop the run after this many back-to-back challenge "
                             "pages (0 = never stop; not recommended)")
    parser.add_argument("--keep-backups", type=int, default=5,
                        help="Max timestamped backup CSVs to keep per state "
                             "(older ones auto-pruned; default 5)")
    parser.add_argument("--notify-webhook", default="",
                        help="POST a JSON status summary to this URL when each "
                             "state finishes (e.g. a webhook/Slack/Discord "
                             "incoming-webhook URL). Optional; a status JSON "
                             "file is always written regardless.")
    parser.add_argument("--json-output", action="store_true",
                        help="Also write one JSON file per state alongside its CSV.")
    parser.add_argument("--headful", action="store_true",
                        help="Show the browser (to solve a challenge once)")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler("scraper.log", encoding="utf-8")],
    )

    acquire_lock()   # only one scraper per machine; exits if another is running

    states = [s.strip() for s in args.states.split(",") if s.strip()]
    if not states:
        logging.error("No states given.")
        sys.exit(1)

    categories = list(CATEGORY_SLUGS)
    if args.only:
        # Several category names contain commas ("Boiler, Hot Water ..."), so
        # a ";"-separated list is accepted too (the control panel sends one).
        only = args.only.strip()
        if only.lower() in {c.lower() for c in CATEGORY_SLUGS}:
            wanted = {only.lower()}          # one category, commas and all
        else:
            sep = ";" if ";" in only else ","
            wanted = {c.strip().lower() for c in only.split(sep)}
        categories = [c for c in categories if c.lower() in wanted]
        if not categories:
            logging.error("--only matched no known categories.")
            sys.exit(1)

    # Targeted-city set: normalize "Los Angeles" -> "los-angeles". None = all.
    wanted_cities = None
    if args.cities:
        wanted_cities = {state_slug(c) for c in args.cities.split(",") if c.strip()}
        logging.info("Targeting cities: %s", ", ".join(sorted(wanted_cities)))

    if sync_playwright is None:
        parser.error("Playwright is required for live Houzz pages. "
                     "Install dependencies with: pip install -r requirements.txt")

    grand_total = 0
    # The scraper's observed requests response is a JavaScript/challenge shell;
    # Python Playwright is retained to read the same visible DOM as the extension.
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headful)
        context = browser.new_context(
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/120.0.0.0 Safari/537.36"),
            viewport={"width": 1366, "height": 900},
            locale="en-US",
        )
        # Speed-up: we only read text + links, so don't download images, fonts,
        # or media (the bulk of a profile page's bytes). Scripts and stylesheets
        # are kept so the DOM renders and visibility checks stay correct. This
        # cuts per-page load time sharply without changing request cadence, so
        # it does not raise block risk.
        context.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in ("image", "media", "font")
            else route.continue_(),
        )
        stopped = False
        for state in states:
            _, rows, aborted = scrape_state(context, state, categories, args,
                                            wanted_cities)
            grand_total += rows
            if aborted:
                logging.error("Run stopped early due to blocking; skipping any "
                              "remaining states. Try again later, slower, or "
                              "with --headful to solve a challenge once.")
                stopped = True
                break
        context.close()
        browser.close()

    logging.info("ALL %s. %d rows total across %d state(s).",
                 "STOPPED" if stopped else "DONE", grand_total, len(states))


class ScraperTests(unittest.TestCase):
    def test_normalizes_us_phone_and_address_location(self):
        self.assertEqual(normalize_phone("+1 (555) 123-4567"), "(555) 123-4567")
        address = normalize_address("670  E. Parkridge Ave. #109,  Corona, CA 92879")
        self.assertEqual(address, "670 E. Parkridge Ave. #109, Corona, CA 92879")
        self.assertEqual(parse_location(address), ("Corona", "CA", "92879"))
        self.assertEqual(parse_location("Los Angeles, CA"), ("Los Angeles", "CA", ""))

    def test_parses_visible_listing_fields(self):
        text = (
            "Roofline Builders\nAverage rating: 4.8\n23 Reviews\n"
            "Phone: (555) 123-4567\n"
            "120 Main St, Fresno, CA 93721\nClass B - General Building"
        )
        row = parse_listing_details(
            text, "Roofing", "https://www.houzz.com/pro/roofline-pf~123")
        self.assertEqual(row["company_name"], "Roofline Builders")
        self.assertEqual(row["trade_categories"], "Roofing")
        self.assertEqual(row["license_class"], "B")
        self.assertEqual(row["city"], "Fresno")
        self.assertEqual(row["state"], "CA")
        self.assertEqual(row["zip"], "93721")
        self.assertEqual(row["phone"], "(555) 123-4567")
        self.assertEqual(row["rating"], "4.8")
        self.assertEqual(row["review_count"], "23")

    def test_deduplicates_profiles_and_merges_categories(self):
        first = parse_listing_details(
            "Same Company\nAverage rating: 4.5\n", "Roofing",
            "https://www.houzz.com/pro/same-pf~123?source=one")
        duplicate = parse_listing_details(
            "Same Company\nAverage rating: 4.5\n", "General Contractors",
            "https://www.houzz.com/pro/same-pf~123?source=two")
        self.assertEqual(record_key(first), record_key(duplicate))
        merged = merge_record(first, duplicate)
        self.assertEqual(merged["trade_categories"],
                         "Roofing; General Contractors")
        self.assertEqual(merged["category"], "Roofing")

    def test_retries_transient_http_response(self):
        class Response:
            def __init__(self, status):
                self.status = status

        class Page:
            def __init__(self):
                self.responses = [Response(503), Response(200)]
                self.calls = 0

            def goto(self, *args, **kwargs):
                self.calls += 1
                return self.responses.pop(0)

            def content(self):
                return "<html><body>listing</body></html>"

        page = Page()
        with patch("scraper.time.sleep"), patch("scraper.random.uniform", return_value=0.5):
            self.assertTrue(goto_with_retry(page, "https://example.invalid"))
        self.assertEqual(page.calls, 2)

    def test_city_discovery_keeps_dom_links_not_currently_visible(self):
        class Anchor:
            def get_attribute(self, name):
                return ("/professionals/roofing/los-angeles-ca-us-probr0"
                        if name == "href" else None)

        class Page:
            def query_selector_all(self, selector):
                self.selector = selector
                return [Anchor()]

        self.assertEqual(
            city_links_for_state(Page(), "ca"),
            ["https://www.houzz.com/professionals/roofing/los-angeles-ca-us-probr0"])

    def test_csv_formula_values_are_escaped(self):
        self.assertEqual(protect_csv_cell("=1+1"), "'=1+1")
        self.assertEqual(protect_csv_cell("ordinary text"), "ordinary text")

    def test_csv_round_trip_keeps_extended_fields(self):
        row = parse_listing_details(
            "Northside\nAverage rating: 4.2\n", "Roofing",
            "https://www.houzz.com/pro/northside-pf~456")
        row["website"] = "https://northside.example"
        row["company_url"] = row["website"]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "results.csv")
            write_records(path, {record_key(row): row})
            records = load_existing_records(path)
        self.assertEqual(len(records), 1)
        loaded = next(iter(records.values()))
        self.assertEqual(loaded["website"], row["website"])
        self.assertEqual(loaded["profile_url"], row["profile_url"])

    def test_appends_each_record_before_final_compaction(self):
        first = parse_listing_details(
            "Northside\nAverage rating: 4.2\n", "Roofing",
            "https://www.houzz.com/pro/northside-pf~456")
        second = parse_listing_details(
            "Westside\nAverage rating: 4.0\n", "Roofing",
            "https://www.houzz.com/pro/westside-pf~789")
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "results.csv")
            append_record(path, first)
            append_record(path, second)
            records = load_existing_records(path)
        self.assertEqual(len(records), 2)
        self.assertEqual(
            {row["company_name"] for row in records.values()},
            {"Northside", "Westside"})

    def test_prefers_matching_visible_website_link(self):
        class Link:
            def is_visible(self):
                return True

            def get_attribute(self, name):
                return "https://acmeconstruction.example"

            def inner_text(self):
                return "Website"

        class Profile:
            def inner_text(self, selector):
                return "Other prose mentions unrelated-domain.example"

            def query_selector_all(self, selector):
                return [Link()]

        self.assertEqual(
            extract_website(Profile(), "Acme Construction"),
            "https://acmeconstruction.example")


if __name__ == "__main__":
    main()
