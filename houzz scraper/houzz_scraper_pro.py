r"""
Houzz category scraper (pro edition) -- company NAME + company WEBSITE
======================================================================

Scrapes a single Houzz category / professionals listing page and collects, for
every listing, the company name + the company's own WEBSITE, across ALL pages,
into a CSV with two columns: name, url (url = the company website).

IMPORTANT -- why this opens each profile (and is therefore slower)
------------------------------------------------------------------
The company's website is NOT shown on the listing page; it only appears on each
company's individual profile page. So for every listing we open its profile and
read the website off it. Both fields are required: a listing is saved only when
a name AND a website are found -- companies with no website on Houzz are skipped
(counted in the log as "no-site"). If you only want name + the Houzz listing
link (fast, no profile visits), that was the previous behavior in git history.

This is a MERGE of two scrapers:

  * Anti-bot / reliability core is taken verbatim in spirit from the existing
    state-crawler (scraper.py) and NOT weakened:
      - goto_with_retry(): retries with exponential backoff, hard-rejects any
        non-2xx response (so a 404 can never silently fall back to a different,
        unrelated category), counts consecutive challenge pages and raises
        BlockedError to stop a run cleanly instead of collecting blank pages.
      - is_blocked(): flags a block only on strong denial markers AND when no
        listing anchors are present -- avoids false positives.
      - polite_sleep(): jittered delays. Headless by default; --headful lets you
        solve a challenge once in a visible window. There is NO manual
        "press Enter to solve" pause.

  * Extraction + pagination + persistence are the stronger pieces merged in
    from the pro script:
      - from_jsonld(): JSON-LD structured-data path (primary).
      - from_dom(): DOM anchor scan (fallback). On conflict we keep the
        non-empty, longer company name.
      - set_page_param(): ?fi=<offset> URL pagination fallback when clicking
        "Next" fails.
      - Incremental saving: every page is flushed to CSV immediately, so a crash
        or a block never loses what was already collected.
      - Resume: re-running appends to the same CSV and skips URLs already saved.
      - Dedupe by URL.

LISTING URL PATTERN (verified against live data in houzz_leads_california.csv)
------------------------------------------------------------------------------
Real Houzz pro-profile URLs look like:
    https://www.houzz.com/professionals/general-contractors/126-builders-inc-pfvwus-pf~29498647
i.e. the path is /professionals/<category>/<slug> and the slug carries the
marker "pfvwus-pf~<digits>". We match a URL as a listing when its path contains
/professionals/ or /pro/ AND it contains "pfvwus" or "pf~<digits>". (An earlier
pro-script regex -- p-f-v-w, backslash-w-star, u-s-question, backslash-d-plus --
matched ZERO real URLs because the digits sit after "-pf~", which is not a word
char; that is why the pattern below is used instead.)

Usage (PowerShell), from this folder:

    .\.venv\Scripts\python.exe houzz_scraper_pro.py "https://www.houzz.com/professionals/general-contractors" --max-pages 20

Output: houzz_listings.csv  (columns: name, url -- where url = company website)

Honesty / terms:
  Houzz's ToS prohibit automated scraping and the site is bot-protected. Use
  this only for data you are authorized to collect, at a gentle rate.
"""

import argparse
import csv
import json
import logging
import random
import re
import sys
import time
from pathlib import Path
from urllib.parse import (urljoin, urlparse, urlsplit, urlunsplit,
                          parse_qs, urlencode)

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ModuleNotFoundError:
    sync_playwright = None

    class PWTimeout(TimeoutError):
        pass


HERE = Path(__file__).resolve().parent
DEFAULT_CSV = HERE / "houzz_listings.csv"

# ---- listing match pattern (see module docstring) -------------------------
# Path must look like a pro directory/profile path...
LISTING_HREF_RE = re.compile(r"/(professionals|pro)/", re.I)
# ...and the URL must carry Houzz's pro-profile id marker. Real slugs end in
# "-pfvwus-pf~<digits>", so we accept either the "pfvwus" tag or a "pf~<digits>"
# id. This matches live URLs; the old `pfvw\w*us?\d+` did not.
PROFILE_ID_RE = re.compile(r"pfvwus|pf~\d+", re.I)
# DOM selector for a quick "are there any listing cards at all?" check.
LISTING_SELECTOR = "a[href*='pf~'], a[href*='pfvwus']"

# Only treat as blocked on strong denial signals (avoid false positives) --
# taken from the working scraper's anti-bot core.
BLOCK_MARKERS = [
    "access to this page has been denied",
    "press & hold",
    "verify you are a human",
    "verify you are human",
    "px-captcha",
]

# Domains to ignore when hunting for a company's own website on its profile.
SOCIAL_DENYLIST = (
    "houzz", "facebook", "twitter", "x.com", "instagram", "youtube", "linkedin",
    "pinterest", "yelp", "google", "goo.gl", "bit.ly", "feedburner", "apple.com",
    "wa.me", "tiktok", "angi.com", "angieslist", "bbb.org",
)


def clean(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


# Markers that mark the END of a company name inside a listing card's text.
# The company name is whatever precedes the first of these (Houzz renders the
# name immediately before the rating / card metadata).
_NAME_END_MARKERS = re.compile(
    r"\bAverage rating\b|\bNo Reviews\b|\bVerified License\b|\bBest of Houzz\b"
    r"|\b\d[\d.,]*\s*Reviews?\b|\bHires on Houzz\b|\bVerified Hires\b"
    r"|\bSend Message\b|\bContact\b|\byears? in business\b",
    re.I,
)
# Leading project-carousel boilerplate on a card ("...Item 1 of 7 ").
_CARD_PREFIX = re.compile(r"^.*?Item\s+\d+\s+of\s+\d+\s+", re.I | re.S)


def card_name(raw: str) -> str:
    """Reduce a listing card's text (or aria/title) to just the company name.

    A card's flattened text looks like:
        "View All Projects Previous Next Item 1 of 7 Goldenline Remodeling
         Average rating: 5 ... Reviews ..."
    so we drop the carousel prefix and keep whatever precedes the first card-
    metadata marker. If the input is already a clean short label (e.g. an
    aria-label), it passes through essentially unchanged.
    """
    t = clean(raw)
    if not t:
        return ""
    t = _CARD_PREFIX.sub("", t, count=1)
    m = _NAME_END_MARKERS.search(t)
    if m:
        t = t[:m.start()]
    t = t.strip(" ,-|–—")
    if len(t) > 120:  # never let a whole paragraph through as a "name"
        t = t[:120].rsplit(" ", 1)[0]
    return t


# --------------------------- anti-bot / navigation -------------------------
# (kept faithful to the existing working scraper -- do not weaken)

class BlockedError(Exception):
    """Raised when Houzz serves challenge pages repeatedly, so a run can stop
    cleanly instead of silently collecting blank pages."""


def polite_sleep(base: float = 2.0) -> None:
    time.sleep(base + random.uniform(0.4, 1.8))


def is_blocked(page) -> bool:
    """Blocked only if a denial marker shows AND no listing cards are present."""
    try:
        low = page.content().lower()
    except Exception:
        return False
    if any(m in low for m in BLOCK_MARKERS):
        return not page.query_selector(LISTING_SELECTOR)
    return False


def goto_with_retry(page, url: str, stats: dict = None, retries: int = 3) -> bool:
    """Navigate with retries + backoff. Rejects non-2xx responses outright (a
    404/410 is never valid content, no matter what the page then renders).
    Counts challenge pages into `stats` and, once too many happen back-to-back,
    raises BlockedError to stop the run."""
    for attempt in range(1, retries + 1):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
            if resp is not None and not (200 <= resp.status < 300):
                if resp.status == 429 or 500 <= resp.status < 600:
                    logging.warning("Transient HTTP %s (attempt %d): %s",
                                    resp.status, attempt, url)
                    if attempt < retries:
                        time.sleep(min(60, 2 ** attempt) + random.uniform(0.5, 1.5))
                        continue
                else:
                    logging.error("HTTP %s (bad URL -- not retrying): %s",
                                  resp.status, url)
                if stats is not None:
                    stats["http_errors"] = stats.get("http_errors", 0) + 1
                return False
            if is_blocked(page):
                logging.warning("Challenge page (attempt %d): %s", attempt, url)
                if stats is not None:
                    stats["blocks"] = stats.get("blocks", 0) + 1
                    stats["consec_blocks"] = stats.get("consec_blocks", 0) + 1
                    if (stats.get("block_abort", 0) > 0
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


def set_page_param(url, page_num, per_page=15):
    """Houzz paginates with ?fi=<offset>. Build the URL for a given page."""
    parts = urlsplit(url)
    q = parse_qs(parts.query)
    q["fi"] = [str((page_num - 1) * per_page)]
    new_q = urlencode({k: v[0] for k, v in q.items()})
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_q, parts.fragment))


def click_next(page):
    for sel in ("a[aria-label='Next']", "a[aria-label='Next Page']",
                "a[rel='next']", "button[aria-label='Next']"):
        el = page.query_selector(sel)
        if el and el.is_enabled():
            try:
                el.click()
                page.wait_for_load_state("domcontentloaded", timeout=30000)
                return True
            except PWTimeout:
                return False
    return False


def auto_scroll(page, rounds=8, pause=0.7):
    for _ in range(rounds):
        try:
            page.mouse.wheel(0, 20000)
        except Exception:
            break
        time.sleep(pause)


# ------------------------------- extraction --------------------------------

def _is_listing(full_url: str) -> bool:
    if "houzz." not in urlparse(full_url).netloc:
        return False
    return bool(LISTING_HREF_RE.search(full_url) and PROFILE_ID_RE.search(full_url))


def from_jsonld(page, base_url):
    """Pull (url -> name) pairs out of application/ld+json blocks.

    Houzz embeds ItemList / LocalBusiness / Organization objects. We walk the
    JSON recursively and collect anything with a name + a Houzz profile url.
    """
    blocks = page.eval_on_selector_all(
        "script[type='application/ld+json']",
        "els => els.map(e => e.textContent)",
    )
    out = {}

    def visit(node):
        if isinstance(node, dict):
            name = node.get("name") or node.get("legalName")
            url = node.get("url") or node.get("@id")
            if isinstance(url, str) and isinstance(name, str):
                full = urljoin(base_url, url)
                if _is_listing(full):
                    cand = clean(name)
                    # keep the longer/non-empty name if we see a url twice
                    if full not in out or len(cand) > len(out[full]):
                        out[full] = cand
            for v in node.values():
                visit(v)
        elif isinstance(node, list):
            for v in node:
                visit(v)

    for raw in blocks:
        if not raw:
            continue
        try:
            visit(json.loads(raw))
        except (ValueError, TypeError):
            continue
    return out


def from_dom(page, base_url):
    """Fallback: scan every anchor for Houzz pro-profile links."""
    anchors = page.eval_on_selector_all(
        "a[href]",
        """els => els.map(a => ({
            href: a.getAttribute('href'),
            text: (a.innerText || '').trim(),
            aria: a.getAttribute('aria-label') || '',
            title: a.getAttribute('title') || ''
        }))""",
    )
    out = {}
    for a in anchors:
        href = a["href"] or ""
        if not href:
            continue
        full = urljoin(base_url, href)
        if not _is_listing(full):
            continue
        # aria-label / title are usually the clean company name; the anchor's
        # innerText is the whole card blob, so run everything through card_name.
        name = card_name(a["aria"] or a["title"] or a["text"])
        if full not in out or len(name) > len(out[full]):
            out[full] = name
    return out


def extract(page, base_url):
    """Two-path extraction. Prefer the non-empty, longer company name when the
    JSON-LD and DOM paths disagree for the same URL."""
    merged = dict(from_jsonld(page, base_url))
    for url, name in from_dom(page, base_url).items():
        if url not in merged:
            merged[url] = name
        elif len(name) > len(merged[url]):
            merged[url] = name
    return merged


# --------------------- company website (per-profile) -----------------------
# The company's own website is NOT on the listing page -- it only appears on
# the company's profile page -- so we open each profile to read it. Ported from
# the rich scraper (scraper.py) so behavior matches what already works there.

def _name_tokens(name: str):
    return set(re.findall(r"[a-z]{3,}", (name or "").lower()))


def _visible(element) -> bool:
    try:
        return element.is_visible()
    except Exception:
        return False


def extract_website(profile_page, company_name: str) -> str:
    """Return the company's own website from its profile, or "" if none.

    A visible outbound link that isn't a social/houzz domain is preferred; if
    the site is rendered as plain text instead, fall back to a domain-like
    string in the body. The candidate whose host best matches the company name
    wins.
    """
    try:
        body = profile_page.inner_text("body")
    except Exception:
        body = ""

    linked = []
    try:
        for link in profile_page.query_selector_all("a[href]"):
            if not _visible(link):
                continue
            href = (link.get_attribute("href") or "").strip()
            label = (link.inner_text() or "").strip().lower()
            if href.startswith(("http://", "https://")) and not any(
                    bad in href.lower() for bad in SOCIAL_DENYLIST):
                linked.append((href, label))
    except Exception:
        pass

    tokens = _name_tokens(company_name)
    if linked:
        def link_score(cand):
            href, label = cand
            host = urlsplit(href).netloc.lower().removeprefix("www.")
            return (sum(1 for t in tokens if t in host)
                    + (2 if ("website" in label or "visit" in label) else 0))
        best = max(linked, key=link_score)
        if link_score(best) > 0:
            return best[0].rstrip("/")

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
    return f"https://{cands[0]}"


# -------------------------------- storage ----------------------------------

def load_seen(csv_path):
    seen = set()
    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row.get("url"):
                    seen.add(row["url"])
    return seen


def open_writer(csv_path, fresh):
    new_file = fresh or not csv_path.exists() or csv_path.stat().st_size == 0
    cf = csv_path.open("w" if fresh else "a", encoding="utf-8-sig", newline="")
    writer = csv.writer(cf)
    if new_file:
        writer.writerow(["name", "url"])
        cf.flush()
    return cf, writer


# --------------------------------- main ------------------------------------

def main():
    ap = argparse.ArgumentParser(
        description="Scrape company name + company website from a Houzz category page.")
    ap.add_argument("url", help="Houzz category / professionals listing URL")
    ap.add_argument("--max-pages", type=int, default=10,
                    help="Max pages to follow (default 10)")
    ap.add_argument("--start-page", type=int, default=1,
                    help="Page to start from (default 1)")
    ap.add_argument("--csv", default=str(DEFAULT_CSV), help="Output CSV path")
    ap.add_argument("--delay", type=float, default=2.0,
                    help="Base seconds between pages (default 2.0)")
    ap.add_argument("--fresh", action="store_true",
                    help="Overwrite output instead of resume/append")
    ap.add_argument("--headful", action="store_true",
                    help="Show the browser window (to solve a challenge once)")
    ap.add_argument("--block-abort", type=int, default=5,
                    help="Stop after this many back-to-back challenge pages "
                         "(0 = never stop)")
    ap.add_argument("--debug", action="store_true",
                    help="Always dump the first page's HTML to debug_page.html")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler("houzz_scraper_pro.log", encoding="utf-8")],
    )

    if sync_playwright is None:
        ap.error("Playwright is required. Install with: pip install -r requirements.txt")

    csv_path = Path(args.csv)
    seen = set() if args.fresh else load_seen(csv_path)
    if seen:
        logging.info("Resuming: %d URLs already in %s will be skipped.",
                     len(seen), csv_path.name)

    cf, writer = open_writer(csv_path, args.fresh)
    stats = {"blocks": 0, "consec_blocks": 0, "http_errors": 0,
             "block_abort": args.block_abort}
    total_new = 0
    visited_profiles = set()   # Houzz profile links opened this run (dedupe visits)
    no_site = 0                # listings whose profile had no usable website
    dup_site = 0               # websites already saved (same company, two profiles)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headful)
        context = browser.new_context(
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/140.0.0.0 Safari/537.36"),
            viewport={"width": 1366, "height": 900},
            locale="en-US",
        )
        page = context.new_page()

        start_url = (set_page_param(args.url, args.start_page)
                     if args.start_page > 1 else args.url)
        logging.info("Opening %s", start_url)

        try:
            if not goto_with_retry(page, start_url, stats):
                logging.error("Could not load the start page. Exiting.")
                context.close(); browser.close(); cf.close(); sys.exit(1)

            last_page = args.start_page + args.max_pages - 1
            for page_num in range(args.start_page, last_page + 1):
                auto_scroll(page)

                if (args.debug or page_num == args.start_page):
                    # Keep the first page's HTML around if we might need to
                    # debug a 0-result run (written unconditionally in --debug).
                    first_html = page.content()

                found = extract(page, page.url)

                # If page 1 yields nothing, the match pattern is the usual
                # suspect -- dump the HTML so it can be fixed against real links.
                if not found and page_num == args.start_page:
                    (HERE / "debug_page.html").write_text(first_html, encoding="utf-8")
                    logging.warning("0 listings on the first page -- wrote "
                                    "debug_page.html. If this persists the page "
                                    "may be a challenge, or the URL pattern needs "
                                    "adjusting against the real links in that file.")
                elif args.debug and page_num == args.start_page:
                    (HERE / "debug_page.html").write_text(first_html, encoding="utf-8")
                    logging.info("wrote debug_page.html")

                # For each listing, open its profile to read the company's own
                # website (not on the listing page). Only rows that have BOTH a
                # name and a website are saved -- the website is required.
                page_new_profiles = 0
                new_rows = 0
                for prof_url, name in found.items():
                    if prof_url in visited_profiles:
                        continue
                    visited_profiles.add(prof_url)
                    page_new_profiles += 1

                    website = ""
                    prof = context.new_page()
                    try:
                        if goto_with_retry(prof, prof_url, stats, retries=2):
                            prof.wait_for_timeout(1200)
                            website = extract_website(prof, name)
                    finally:
                        prof.close()
                    polite_sleep(1.0)

                    if not website:
                        no_site += 1
                        continue
                    if website in seen:
                        dup_site += 1
                        continue
                    seen.add(website)
                    writer.writerow([name, website])
                    cf.flush()
                    new_rows += 1

                total_new += new_rows
                logging.info("Page %d: %d listings, %d new profiles, %d saved "
                             "with a website (%d total; no-site %d, dup %d)",
                             page_num, len(found), page_new_profiles, new_rows,
                             len(seen), no_site, dup_site)

                # End of results = a page surfaced no listings we hadn't already
                # visited (a page can save 0 rows yet still have new listings if
                # none of them published a website, so key off new profiles).
                if page_new_profiles == 0 and page_num > args.start_page:
                    logging.info("No new listings on this page -- assuming end "
                                 "of results.")
                    break

                if page_num < last_page:
                    time.sleep(args.delay + random.uniform(0, args.delay))
                    if not click_next(page):
                        nxt = set_page_param(args.url, page_num + 1)
                        if not goto_with_retry(page, nxt, stats):
                            logging.info("Could not advance to next page -- stopping.")
                            break
                    polite_sleep(1.0)
        except BlockedError as exc:
            logging.error("BLOCKED: %s", exc)
        finally:
            context.close()
            browser.close()

    cf.close()
    logging.info("Done. %d companies with a website saved this run; %d total in "
                 "%s. (%d profiles had no usable website, %d duplicate websites "
                 "skipped.)", total_new, len(seen), csv_path, no_site, dup_site)
    if len(visited_profiles) == 0:
        logging.warning("0 listings found: the page loaded but nothing matched "
                        "the pro-profile pattern. Inspect debug_page.html and "
                        "adjust PROFILE_ID_RE / LISTING_HREF_RE against the real "
                        "links.")


if __name__ == "__main__":
    main()
