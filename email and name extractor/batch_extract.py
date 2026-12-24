"""Batch email finder.

Reads a CSV of (company_name, company_url), fetches each site's homepage plus a
few likely contact/about pages, extracts + de-obfuscates emails using the
project's own extract.py, keeps only syntactically valid ones, and writes the
results incrementally to an output CSV so progress survives interruption.

The same pages also give each business's social media profiles (facebook,
instagram, linkedin, twitter, youtube, tiktok columns); no extra requests.

Usage:
    python batch_extract.py INPUT.csv -o OUTPUT.csv [--sites N] [--concurrency N]
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import random
import re
import socket
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from concurrent.futures.process import BrokenProcessPool
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from email_extractor.extract import extract_from_html
from email_extractor.names import pair as pair_names
from email_extractor.socials import SOCIAL_FIELDS, extract_socials, pick_socials
from email_extractor.validate import is_valid_syntax

# Preferred header names (checked first, in order), and a value-sniffing
# fallback so a URL column under any unexpected header still gets processed.
_URL_HEADERS = ("company_url", "website", "url", "domain", "link", "site", "web", "homepage")
_NAME_HEADERS = ("company_name", "name", "business", "company", "title", "business_name")
# Looks like a URL or bare domain (e.g. "acme.com", "www.acme.co.uk", "http://x.io").
_URLISH = re.compile(
    r"^\s*(?:https?://)?(?:www\.)?[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9][a-z0-9\-]*)+", re.I
)


def _looks_urlish(value: str) -> bool:
    v = (value or "").strip()
    if not v or "@" in v or " " in v.strip():
        return False
    return bool(_URLISH.match(v))


def _detect_columns(fieldnames, sample_rows) -> tuple[str | None, str | None]:
    """Pick the (name_col, url_col). Prefer known header names; if none match,
    sniff the column whose values most look like URLs/domains."""
    field_map = {(h or "").strip().lower(): h for h in (fieldnames or [])}
    url_col = next((field_map[c] for c in _URL_HEADERS if c in field_map), None)
    name_col = next((field_map[c] for c in _NAME_HEADERS if c in field_map), None)

    if url_col is None and fieldnames:
        # Content-based detection: score each column by share of url-ish values.
        best, best_score = None, 0.0
        for h in fieldnames:
            vals = [r.get(h, "") for r in sample_rows]
            nonempty = [v for v in vals if (v or "").strip()]
            if not nonempty:
                continue
            score = sum(_looks_urlish(v) for v in nonempty) / len(nonempty)
            if score > best_score:
                best, best_score = h, score
        if best_score >= 0.5:
            url_col = best

    if name_col is None and fieldnames:
        # Among non-URL columns, prefer the most "name-like" one: company names
        # are mostly distinct values, whereas a category/type column repeats a
        # handful of values. Score by distinct-value ratio; skip url-ish columns.
        best, best_score = None, -1.0
        for h in fieldnames:
            if h == url_col:
                continue
            vals = [(r.get(h, "") or "").strip() for r in sample_rows]
            nonempty = [v for v in vals if v]
            if not nonempty:
                continue
            if sum(_looks_urlish(v) for v in nonempty) / len(nonempty) >= 0.5:
                continue  # that's a second URL-ish column, not a name
            uniq_ratio = len(set(nonempty)) / len(nonempty)
            if uniq_ratio > best_score:
                best, best_score = h, uniq_ratio
        name_col = best or next((h for h in fieldnames if h != url_col), None)
    return name_col, url_col

_UA = "EmailExtractorPro/1.0 (+https://example.local/bot; polite crawler)"

# Paths we guess at directly (cheap, high-signal for contact emails). Parallel
# fetching makes a longer list nearly free, so we cast a wide net for coverage.
# /team, /staff, /people carry BOTH extra emails and the person names this tool
# exists to capture, so they are worth guessing.
_GUESS_PATHS = (
    "/contact", "/contact-us", "/contactus", "/contact.html", "/contact-us.html",
    "/about", "/about-us", "/aboutus", "/about.html",
    "/team", "/our-team", "/staff", "/people",
    "/support", "/get-a-quote", "/quote", "/get-in-touch", "/imprint",
)
# Link text / href keywords worth following from the homepage.
_KEYWORDS = (
    "contact", "about", "team", "support", "imprint", "impressum",
    "reach", "touch", "quote", "staff", "people", "enquir", "inquir",
)
_MAX_PAGES_PER_SITE = 10
_MAX_BYTES = 2_000_000


def _normalize_url(raw: str) -> str | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    p = urlparse(raw)
    if not p.netloc:
        return None
    return raw


# --- Anti-bot layer (ported from "gmaps us/scraper_core.py") -----------------
# 1. Browser-like headers + a realistic UA, fixed per site (a site never sees
#    the UA change mid-visit).
# 2. Block detection (status codes + challenge-page markers).
# 3. Backoff + Retry-After on 429/503, per-site request cap and jitter so one
#    host isn't hit with 9 simultaneous requests.
# 4. Blocked homepages are re-fetched through ONE shared Scrapling stealth
#    browser (same StealthBrowser the gmaps scraper uses). Needs `scrapling`;
#    silently disabled if it isn't installed.

_UAS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Safari/605.1.15",
)
_BLOCK_STATUS = {401, 403, 429, 503, 520, 521, 522, 523, 524}
_RETRY_STATUS = {429, 503}
_BLOCK_MARKERS = (
    "incapsula", "_incapsula_resource", "request unsuccessful",
    "pardon our interruption", "unusual traffic", "access denied",
    "just a moment", "attention required", "please enable javascript and cookies",
    "checking your browser", "verify you are human", "cf-chl", "px-captcha",
    "captcha-delivery", "sucuri website firewall",
)
_PER_SITE_CONCURRENCY = 3
_BROWSER_PAGES_PER_SITE = 4


try:
    from httpx._decoders import SUPPORTED_DECODERS as _DEC
    _ACCEPT_ENCODING = ", ".join(e for e in ("gzip", "deflate", "br", "zstd") if e in _DEC)
except Exception:
    _ACCEPT_ENCODING = "gzip, deflate"


def _browser_headers(ua: str) -> dict[str, str]:
    h = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        # Only ask for encodings httpx can actually decode. Advertising "br" without the
        # brotli package installed returned undecoded bytes -> ~2/3 of sites showed no
        # emails (Nov 24 - Dec 4 2026; A/B test: 32% vs 94% on known-good sites).
        "Accept-Encoding": _ACCEPT_ENCODING,
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Connection": "keep-alive",
    }
    if "Chrome/" in ua and "Firefox" not in ua:   # Chromium-only client hints
        h["sec-ch-ua-mobile"] = "?0"
        h["sec-ch-ua-platform"] = '"Windows"' if "Windows" in ua else '"macOS"'
    return h


def _looks_blocked(status: int, text: str) -> bool:
    if status in _BLOCK_STATUS:
        return True
    if status != 200:
        return False
    # challenge stubs are small; don't flag a real page that merely mentions a marker
    if len(text) < 30_000:
        low = text.lower()
        return any(m in low for m in _BLOCK_MARKERS)
    return False


class _Site:
    """Per-site fetch state: fixed UA/headers, request cap, browser mode."""
    def __init__(self) -> None:
        self.headers = _browser_headers(random.choice(_UAS))
        self.sem = asyncio.Semaphore(_PER_SITE_CONCURRENCY)
        self.use_browser = False
        self.browser_budget = _BROWSER_PAGES_PER_SITE
        self.blocked = False          # last direct fetch was a block (not a 404/dead host)


class _BrowserFallback:
    """One shared Scrapling stealth browser, driven from a dedicated thread
    (Playwright's sync API is thread-bound), so fetches are serialized."""
    def __init__(self, headless: bool = True) -> None:
        self.headless = headless
        self._br = None
        self._ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stealth")
        self.available = True

    def _load(self):
        import importlib.util
        core = Path(__file__).resolve().parent.parent / "gmaps us" / "scraper_core.py"
        spec = importlib.util.spec_from_file_location("gmaps_scraper_core", core)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        br = mod.StealthBrowser(headless=self.headless, solve_cloudflare=True,
                                network_idle=False, timeout=30000)
        br.__enter__()
        self._core = mod
        self._br = br

    def _fetch_sync(self, url: str) -> str | None:
        if self._br is None:
            try:
                self._load()
            except Exception as exc:
                print(f"  stealth browser unavailable ({exc.__class__.__name__}: {exc}) "
                      f"-- continuing without it", file=sys.stderr, flush=True)
                self.available = False
                return None
        resp = self._core.fetch_with_retry(self._br, url, retries=2, base_cooldown=8.0)
        self._core.polite_sleep(1.0, 2.5)
        if resp is None or self._core.is_blocked(resp):
            return None
        return resp.html_content

    async def fetch(self, url: str) -> str | None:
        if not self.available:
            return None
        try:
            return await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(self._ex, self._fetch_sync, url),
                timeout=150)
        except Exception:
            return None

    def close(self) -> None:
        def _close():
            try:
                if self._br is not None:
                    self._br.__exit__(None, None, None)
            except Exception:
                pass
        try:
            self._ex.submit(_close).result(timeout=20)
        except Exception:
            pass
        self._ex.shutdown(wait=False, cancel_futures=True)


_BROWSER: _BrowserFallback | None = None   # set by run() when stealth fallback is on


async def _get_once(client: httpx.AsyncClient, url: str, headers: dict[str, str]
                    ) -> tuple[int | None, str | None, float | None]:
    """-> (status, text, retry_after). status None = connection failure."""
    try:
        async with client.stream("GET", url, headers=headers) as resp:
            ctype = resp.headers.get("content-type", "")
            if ctype and "html" not in ctype and "xml" not in ctype:
                return resp.status_code, None, None
            chunks, total = [], 0
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > _MAX_BYTES:
                    break
                chunks.append(chunk)
            text = b"".join(chunks).decode(resp.encoding or "utf-8", "replace")
            ra = resp.headers.get("retry-after", "")
            return resp.status_code, text, (float(ra) if ra.replace(".", "", 1).isdigit() else None)
    except Exception:
        return None, None, None


async def _get(client: httpx.AsyncClient, url: str, site: _Site | None = None) -> str | None:
    """Fetch one page: stealth-browser mode if the site is flagged, otherwise
    plain httpx with backoff on 429/503, escalating to the browser on a block."""
    site = site or _Site()
    if site.use_browser:
        if site.browser_budget <= 0 or _BROWSER is None:
            return None
        site.browser_budget -= 1
        return await _BROWSER.fetch(url)

    async with site.sem:
        status, text = None, None
        for attempt in range(3):
            status, text, retry_after = await _get_once(client, url, site.headers)
            if status is None:
                return None                      # dead host / timeout: not a block
            if status in _RETRY_STATUS and attempt < 2:
                wait = min(retry_after or 3.0 * (2 ** attempt), 20.0)
                await asyncio.sleep(wait + random.uniform(0, 1.5))
                continue
            break
        text = text or ""
        if status == 200 and not _looks_blocked(status, text):
            return text
        site.blocked = _looks_blocked(status, text)

    if site.blocked and _BROWSER is not None and site.browser_budget > 0:
        site.browser_budget -= 1
        return await _BROWSER.fetch(url)
    return None


def _contact_links(markup: str, base_url: str, host: str) -> list[str]:
    soup = BeautifulSoup(markup, "lxml")
    found: list[str] = []
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        text = (a.get_text() or "").lower()
        if any(k in href.lower() or k in text for k in _KEYWORDS):
            absolute = urljoin(base_url, href)
            if urlparse(absolute).netloc.lower().endswith(host):
                found.append(absolute)
    # de-dup preserving order
    seen, out = set(), []
    for u in found:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _harvest(markup: str, names: dict[str, str]) -> None:
    """Extract valid emails from one page and record the best name for each.

    ``names`` maps email -> person name (or "") and is updated in place across
    all of a site's pages; a real name never gets overwritten by a blank one.
    """
    _merge(names, _parse_page(markup)[0])


def _merge(names: dict[str, str], found: dict[str, str]) -> None:
    for email, new in found.items():
        if email not in names or (new and not names[email]):
            names[email] = new


# --- CPU work, runnable in a worker process ---------------------------------
# Parsing pages (BeautifulSoup + email regexes + name pairing) is the
# bottleneck: on one core the event loop can't keep up with 24 parallel
# downloads. These two pure functions run in a process pool (see _cpu) so the
# parsing spreads over several cores while the main process keeps fetching.

def _parse_page(markup: str) -> tuple[dict[str, str], dict[str, list[str]]]:
    """-> ({email: name}, {platform: [profile urls]}) for one page."""
    socials = extract_socials(markup)
    valid = {e for e in extract_from_html(markup) if is_valid_syntax(e)}
    if not valid:
        return {}, socials
    paired = pair_names(markup, valid)
    return {e: paired.get(e, "") for e in valid}, socials


def _parse_home(markup: str, url: str, host: str
                ) -> tuple[dict[str, str], dict[str, list[str]], list[str]]:
    found, socials = _parse_page(markup)
    return found, socials, _contact_links(markup, url, host)


_POOL = None  # set by run() when --parse-workers > 0


async def _cpu(fn, *args):
    """Run fn(*args) in the parse pool; fall back to inline if the pool dies,
    so a broken pool can never silently record sites as 'no emails'."""
    global _POOL
    if _POOL is not None:
        try:
            return await asyncio.get_running_loop().run_in_executor(_POOL, fn, *args)
        except BrokenProcessPool:
            print("  parse pool died -- continuing on one core", file=sys.stderr, flush=True)
            _POOL = None
    return fn(*args)


async def find_for_site(client: httpx.AsyncClient, url: str
                        ) -> tuple[dict[str, str], dict[str, str]]:
    """Return ({email: name}, {platform: profile url}) for a site. A name is ""
    when none was found; a platform is "" when the site links no profile there.

    The homepage is fetched first (it tells us the real contact links); the
    remaining pages (discovered links + guessed paths) are then fetched
    CONCURRENTLY so one slow page no longer serializes the whole site. Name
    pairing per page is order-independent (a real name never gets overwritten
    by a blank), so harvesting the gathered pages in any order is safe.
    """
    host = urlparse(url).netloc.lower().removeprefix("www.")
    base = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
    names: dict[str, str] = {}
    social_pages: list[dict[str, list[str]]] = []   # one entry per page fetched

    # 1. Homepage first — highest signal, and it reveals the real contact links.
    site = _Site()
    home = await _get(client, url, site)
    if home:
        found, socials, candidates = await _cpu(_parse_home, home, url, host)
        _merge(names, found)
        social_pages.append(socials)         # [0] is the homepage
        # homepage only came through the stealth browser -> keep using it
        site.use_browser = site.blocked
    else:
        candidates = []
        social_pages.append({})              # no homepage
        if site.blocked:          # blocked even for the browser: don't hammer the rest
            return names, pick_socials(social_pages, url)

    # 2. Add guessed contact/about/team paths, de-dup, drop the homepage, cap.
    for path in _GUESS_PATHS:
        candidates.append(base + path)
    seen = {url}
    ordered: list[str] = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            ordered.append(c)
    ordered = ordered[: _MAX_PAGES_PER_SITE - 1]

    # 3. Fetch the remaining pages CONCURRENTLY, then harvest each.
    if ordered:
        async def _page(c: str) -> str | None:
            await asyncio.sleep(random.uniform(0.1, 0.8))   # de-synchronise the burst
            return await _get(client, c, site)
        pages = await asyncio.gather(*(_page(c) for c in ordered))
        parsed = await asyncio.gather(*(_cpu(_parse_page, m) for m in pages if m))
        for found, socials in parsed:
            _merge(names, found)
            social_pages.append(socials)

    return names, pick_socials(social_pages, url)


# --- internet-outage guard (added 2026-12-03) -------------------------------
# A dead host is recorded as "no emails". During an internet outage EVERY host looks
# dead, so on Dec 2 ~15,000 Ohio sites were written as empty in minutes. Now an empty
# result is only accepted while the internet is up; if it is down, the worker waits
# for it to come back and re-tries the same site.
_NET_OK_AT = 0.0


def _internet_check() -> bool:
    for h in ("www.google.com", "www.cloudflare.com", "www.microsoft.com"):
        try:
            socket.create_connection((h, 443), timeout=5).close()
            return True
        except OSError:
            pass
    return False


async def _internet_up() -> bool:
    global _NET_OK_AT
    if time.monotonic() - _NET_OK_AT < 5:
        return True
    ok = await asyncio.get_running_loop().run_in_executor(None, _internet_check)
    if ok:
        _NET_OK_AT = time.monotonic()
    return ok


async def _wait_for_internet() -> None:
    waited = False
    while not await _internet_up():
        if not waited:
            print("  INTERNET DOWN -- pausing; sites are NOT being marked done", file=sys.stderr, flush=True)
            waited = True
        await asyncio.sleep(30)
    if waited:
        print("  internet back -- continuing", file=sys.stderr, flush=True)


async def worker(name: str, queue: asyncio.Queue, client: httpx.AsyncClient,
                 writer, out_file, counters: dict, lock: asyncio.Lock,
                 progress_cb=None):
    while True:
        item = await queue.get()
        if item is None:
            queue.task_done()
            return
        company, raw_url = item
        url = _normalize_url(raw_url)
        found: dict[str, str] = {}
        socials = pick_socials([], url) if url else {f: "" for f in SOCIAL_FIELDS}
        if url:
            for _try in range(3):
                try:
                    found, socials = await find_for_site(client, url)
                except Exception:
                    found = {}
                if found or any(socials.values()) or await _internet_up():
                    break                      # real result, or genuinely no emails / dead site
                await _wait_for_internet()     # outage: wait, then re-try this same site
        emails = sorted(found)
        names = [found[e] for e in emails]
        n_named = sum(1 for n in names if n)
        async with lock:
            writer.writerow([company, raw_url, "; ".join(emails),
                             "; ".join(names), len(emails),
                             *(socials.get(f, "") for f in SOCIAL_FIELDS)])
            out_file.flush()
            counters["done"] += 1
            if emails:
                counters["with_email"] += 1
            counters["emails"] += len(emails)
            counters["names"] += n_named
            if any(socials.values()):
                counters["with_social"] += 1
            if progress_cb is not None:
                try:
                    progress_cb(dict(counters))
                except Exception:
                    pass
            if counters["done"] % 50 == 0:
                print(
                    f"  {counters['done']}/{counters['total']} sites "
                    f"| {counters['with_email']} with emails "
                    f"| {counters['emails']} emails total",
                    file=sys.stderr, flush=True,
                )
        queue.task_done()


OUTPUT_FIELDS = ["company_name", "company_url", "emails", "names", "email_count",
                 *SOCIAL_FIELDS]


def _add_social_columns(output_csv: str) -> None:
    """Resuming into a file written before the social columns existed: rewrite
    it with the new header (old rows get blank social cells) so every row
    lines up. Files that already have the columns are left alone."""
    with open(output_csv, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    if not rows or all(c in rows[0] for c in SOCIAL_FIELDS):
        return
    head = rows[0]
    tmp = output_csv + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([*head, *(c for c in SOCIAL_FIELDS if c not in head)])
        width = len(head)
        for r in rows[1:]:
            w.writerow([*r[:width], *[""] * (width - len(r[:width]))] +
                       [""] * sum(c not in head for c in SOCIAL_FIELDS))
    os.replace(tmp, output_csv)


async def run(input_csv: str, output_csv: str, limit: int | None, concurrency: int,
              progress_cb=None, parse_workers: int = 3,
              stealth: bool = True, headed: bool = False,
              progress_file: str | None = None):
    with open(input_csv, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        all_rows = list(reader)

    name_col, url_col = _detect_columns(fieldnames, all_rows[:50])
    if url_col is None:
        raise SystemExit(
            f"Could not find a URL column in {input_csv}. Columns were: {fieldnames}. "
            f"Rename one to 'website' or 'url', or ensure a column holds the site addresses."
        )
    print(f"Using URL column: '{url_col}'"
          + (f", name column: '{name_col}'" if name_col else " (no name column)"),
          file=sys.stderr)

    rows = [((r.get(name_col, "") if name_col else ""), r.get(url_col, ""))
            for r in all_rows]
    if limit:
        rows = rows[:limit]

    # RESUME: if the output already exists with data, skip the company_urls it
    # already holds and append, instead of starting over. (Point -o at the same
    # file to continue an interrupted run.) Rows are written whole + flushed, so
    # the last line is always complete; no partial row to worry about.
    done_urls: set[str] = set()
    resume = False
    try:
        with open(output_csv, newline="", encoding="utf-8") as ef:
            er = csv.DictReader(ef)
            for r in er:
                u = (r.get("company_url") or "").strip()
                if u:
                    done_urls.add(u)
        resume = bool(done_urls)
    except FileNotFoundError:
        pass
    if resume:
        _add_social_columns(output_csv)   # a file started before the social columns

    if resume:
        before = len(rows)
        rows = [row for row in rows if (row[1] or "").strip() not in done_urls]
        print(f"Resuming: {len(done_urls):,} sites already in {output_csv}; "
              f"{before - len(rows):,} skipped, {len(rows):,} left.", file=sys.stderr)

    queue: asyncio.Queue = asyncio.Queue()
    for row in rows:
        queue.put_nowait(row)
    for _ in range(concurrency):
        queue.put_nowait(None)

    counters = {"done": 0, "with_email": 0, "emails": 0, "names": 0, "with_social": 0,
                "total": len(rows), "skipped": len(done_urls)}
    lock = asyncio.Lock()

    if progress_file:
        # Machine-readable progress for the control panel (app/), written at
        # most once a second plus once at the end.
        user_cb, last_write = progress_cb, [0.0]

        def _write_progress(c: dict, force: bool = False) -> None:
            now = time.monotonic()
            if not force and now - last_write[0] < 1.0:
                return
            last_write[0] = now
            tmp = progress_file + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as pf:
                    json.dump(c, pf)
                os.replace(tmp, progress_file)
            except OSError:
                pass

        def progress_cb(c: dict) -> None:   # noqa: F811 - wraps the caller's cb
            _write_progress(c, force=c.get("done") == c.get("total"))
            if user_cb is not None:
                user_cb(c)

        _write_progress(dict(counters), force=True)

    out_file = open(output_csv, "a" if resume else "w", newline="", encoding="utf-8")
    writer = csv.writer(out_file)
    if not resume:
        writer.writerow(OUTPUT_FIELDS)
        out_file.flush()

    # Fail dead hosts faster (connect) while allowing slow pages to finish (read).
    timeout = httpx.Timeout(12.0, connect=5.0)
    # Per-site parallel fetches need a bigger pool: up to _MAX_PAGES_PER_SITE
    # concurrent requests per worker.
    limits = httpx.Limits(max_connections=concurrency * _MAX_PAGES_PER_SITE,
                          max_keepalive_connections=concurrency * 2)
    headers = {}   # per-site browser-like headers are set per request (see _Site)
    global _POOL, _BROWSER
    if stealth:
        _BROWSER = _BrowserFallback(headless=not headed)
        print("Stealth-browser fallback enabled for blocked sites", file=sys.stderr)
    if parse_workers > 0:
        _POOL = ProcessPoolExecutor(max_workers=parse_workers)
        print(f"Parsing pages on {parse_workers} worker processes", file=sys.stderr)
    try:
        async with httpx.AsyncClient(headers=headers, follow_redirects=True,
                                     http2=True, timeout=timeout, limits=limits) as client:
            tasks = [
                asyncio.create_task(
                    worker(f"w{i}", queue, client, writer, out_file, counters, lock,
                           progress_cb)
                )
                for i in range(concurrency)
            ]
            await asyncio.gather(*tasks)
    finally:
        if _BROWSER is not None:
            _BROWSER.close()
            _BROWSER = None
        if _POOL is not None:
            _POOL.shutdown(cancel_futures=True)
            _POOL = None

    out_file.close()
    if progress_file:
        _write_progress(dict(counters), force=True)
    print(
        f"\nDone: {counters['done']} sites processed, "
        f"{counters['with_email']} had emails, "
        f"{counters['emails']} emails total "
        f"({counters['names']} with a name), "
        f"{counters['with_social']} had social media links.\nOutput: {output_csv}",
        file=sys.stderr,
    )
    return counters


def main(argv=None):
    p = argparse.ArgumentParser(description="Batch email finder over a company CSV.")
    p.add_argument("input", help="Input CSV with company_name,company_url")
    p.add_argument("-o", "--output", required=True, help="Output CSV path")
    p.add_argument("--sites", type=int, default=None,
                   help="Only process the first N sites (for testing)")
    p.add_argument("--concurrency", type=int, default=32)
    p.add_argument("--parse-workers", type=int, default=3,
                   help="processes for page parsing (0 = parse in-process, old behaviour)")
    p.add_argument("--no-stealth", action="store_true",
                   help="disable the stealth-browser fallback for anti-bot-blocked sites")
    p.add_argument("--headed", action="store_true",
                   help="show the stealth browser window (better at solving Cloudflare)")
    p.add_argument("--progress-file", default=None,
                   help="also write live progress counters to this JSON file")
    args = p.parse_args(argv)
    asyncio.run(run(args.input, args.output, args.sites, args.concurrency,
                    parse_workers=args.parse_workers,
                    stealth=not args.no_stealth, headed=args.headed,
                    progress_file=args.progress_file))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
