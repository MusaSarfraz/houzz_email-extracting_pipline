"""
Reusable scraping helpers -- the useful modules factored out of the Bonfire
scraper so any scraper can share them.

  * setup_logging       -- console + file logging
  * StealthBrowser      -- ONE persistent Scrapling stealth session that solves
                           Cloudflare/anti-bot once and is reused for every page
                           (the key lesson from the Bonfire job)
  * write_outputs    
        -- CSV (+ Excel-friendly BOM) and JSON in one call
  * load_done_keys      -- resume support: which rows are already saved
  * polite_sleep        -- randomized throttle between requests
"""

from __future__ import annotations

import csv
import json
import os
import time
import random
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

log = logging.getLogger("scraper")


def setup_logging(log_file: str | Path) -> logging.Logger:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        handlers=[logging.StreamHandler(),
                  logging.FileHandler(str(log_file), encoding="utf-8")],
    )
    return logging.getLogger("scraper") 


class StealthBrowser:
    """A persistent Scrapling stealth session.

    Solve the anti-bot wall ONCE on a warm-up URL, then reuse the same cleared
    context for every page. Use as a context manager:

        with StealthBrowser(warmup_url="https://site/", user_data_dir="./.profile") as br:
            resp = br.fetch("https://site/page")
            html = resp.html_content
    """

    def __init__(self, warmup_url: Optional[str] = None, *, headless: bool = False,
                 solve_cloudflare: bool = True, user_data_dir: Optional[str] = None,
                 timeout: int = 60000, network_idle: bool = True,
                 google_search: bool = False, proxy: Optional[str] = None,
                 real_chrome: bool = False, record_requests: bool = False,
                 disable_resources: bool = False, max_recorded_requests: int = 1000):
        self.opts = dict(headless=headless, solve_cloudflare=solve_cloudflare,
                         network_idle=network_idle, google_search=google_search,
                         timeout=timeout)
        if record_requests:                 # capture XHR/fetch bodies -> session.network
            self.opts["record_requests"] = True
            self.opts["max_recorded_requests"] = max_recorded_requests
        if disable_resources:               # drop images/media/fonts (speed + stops them
            self.opts["disable_resources"] = True   # evicting captured XHR from the recorder)
        if user_data_dir:
            self.opts["user_data_dir"] = user_data_dir
        if proxy:                       # e.g. "http://user:pass@host:port"
            self.opts["proxy"] = proxy
        if real_chrome:
            self.opts["real_chrome"] = True
        self.warmup_url = warmup_url
        self._cm = None
        self.session = None

    def __enter__(self) -> "StealthBrowser":
        from scrapling.fetchers import StealthySession  # imported lazily
        self._cm = StealthySession(**self.opts)
        self.session = self._cm.__enter__()
        if self.warmup_url:
            log.info("Priming browser + solving anti-bot ONCE ...")
            self.session.fetch(self.warmup_url)
        return self

    def fetch(self, url: str, **kwargs):
        """Fetch a URL in the cleared session. Returns a Scrapling Response."""
        return self.session.fetch(url, **kwargs)

    def restart(self) -> None:
        """Tear down and rebuild a fresh session (new context) -- used after repeated blocks."""
        try:
            if self._cm:
                self._cm.__exit__(None, None, None)
        except Exception:
            pass
        from scrapling.fetchers import StealthySession
        self._cm = StealthySession(**self.opts)
        self.session = self._cm.__enter__()
        if self.warmup_url:
            log.info("  re-priming fresh session ...")
            try:
                self.session.fetch(self.warmup_url)
            except Exception as exc:
                log.warning("  warmup after restart failed: %s", exc)

    def __exit__(self, *exc):
        if self._cm:
            return self._cm.__exit__(*exc)
        return False


def write_outputs(rows: List[Dict[str, Any]], csv_path: str | Path,
                  json_path: str | Path, fieldnames: List[str]) -> None:
    # Atomic + retrying: write to <name>.tmp, then os.replace() over the real file.
    # - a power cut mid-write can only ever damage the .tmp, never the real file
    # - if another process (backup copy, Excel, AV scan) has the file open, Windows
    #   refuses the replace with PermissionError -- wait and retry instead of
    #   crashing the whole run (this is what killed the FL run on 2026-11-19 05:46).
    def _atomic(path: Path, dump) -> None:
        tmp = path.with_name(path.name + ".tmp")
        for attempt in range(30):            # up to ~60s total
            try:
                dump(tmp)
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                if attempt == 29:
                    raise
                log.warning("  %s busy (%s) -- retrying save", path.name, exc.__class__.__name__)
                time.sleep(2)

    def _csv(p: Path) -> None:
        with open(p, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
            f.flush()
            os.fsync(f.fileno())   # data on disk BEFORE the rename: a power cut on 2026-12-05
                                   # left a renamed-but-zero-filled JSON without this

    def _json(p: Path) -> None:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())

    _atomic(Path(csv_path), _csv)
    _atomic(Path(json_path), _json)
    log.info("Wrote %d rows -> %s / %s", len(rows), Path(csv_path).name, Path(json_path).name)


def load_done_keys(json_path: str | Path, key: str = "listing_url") -> set:
    p = Path(json_path)
    if p.exists():
        try:
            return {r.get(key) for r in json.loads(p.read_text(encoding="utf-8")) if r.get(key)}
        except Exception:
            return set()
    return set()


def polite_sleep(lo: float = 1.5, hi: float = 4.0) -> None:
    time.sleep(random.uniform(lo, hi))


# --------------------------------------------------------------------------- #
# Block detection + retry/backoff (for aggressive anti-bot like Imperva)
# --------------------------------------------------------------------------- #
BLOCK_STATUS = {403, 429, 500, 502, 503, 520, 521, 522, 523, 524}
BLOCK_MARKERS = (
    "incapsula", "_incapsula_resource", "request unsuccessful",
    "pardon our interruption", "unusual traffic", "access denied",
    "just a moment", "attention required", "please enable javascript and cookies",
    "bad gateway",
)


def is_blocked(resp) -> bool:
    """True if the response looks like an anti-bot block / error page rather than real content."""
    if resp is None:
        return True
    try:
        if getattr(resp, "status", 200) in BLOCK_STATUS:
            return True
        html = (resp.html_content or "").lower()
    except Exception:
        return True
    if len(html) < 500:               # suspiciously empty = usually a block stub
        return True
    return any(m in html for m in BLOCK_MARKERS)


def fetch_with_retry(browser: "StealthBrowser", url: str, *, wait_selector: Optional[str] = None,
                     retries: int = 4, base_cooldown: float = 25.0, restart_after: int = 2):
    """Fetch with exponential backoff on blocks. Rebuilds the session every
    `restart_after` blocks. Returns the last Response (which the caller should
    still check with is_blocked) so partial progress can be saved."""
    resp = None
    for attempt in range(1, retries + 1):
        try:
            kw = {"wait_selector": wait_selector} if wait_selector else {}
            resp = browser.fetch(url, **kw)
        except Exception as exc:
            log.warning("  fetch error (attempt %d/%d): %s", attempt, retries, exc)
            resp = None

        if resp is not None and not is_blocked(resp):
            return resp                       # success

        if attempt == retries:
            break
        cooldown = base_cooldown * (2 ** (attempt - 1)) + random.uniform(0, 8)
        log.warning("  blocked/failed (attempt %d/%d, status %s) -- cooling down %.0fs",
                    attempt, retries, getattr(resp, "status", "?"), cooldown)
        if restart_after and attempt % restart_after == 0:
            log.info("  restarting browser session after repeated blocks ...")
            try:
                browser.restart()
            except Exception as exc:
                log.warning("  restart failed: %s", exc)
        time.sleep(cooldown)
    return resp                               # still blocked; caller decides


# --------------------------------------------------------------------------- #
# ZenRows backend -- a scraping API that supplies residential proxies + anti-bot
# bypass. Exposes the SAME .fetch()/.restart() interface as StealthBrowser, so a
# scraper can swap backends without touching its parsing code.
# --------------------------------------------------------------------------- #
class _SimpleResp:
    """Minimal stand-in for a Scrapling Response: what the parsers/is_blocked use."""
    def __init__(self, status: int, html: str):
        self.status = status
        self._html = html

    @property
    def html_content(self) -> str:
        return self._html


class ZenRowsClient:
    ENDPOINT = "https://api.zenrows.com/v1/"

    def __init__(self, api_key: str, *, js_render: bool = True, premium_proxy: bool = True,
                 proxy_country: str = "au", wait_for: Optional[str] = None,
                 extra_params: Optional[Dict[str, str]] = None, timeout: int = 90):
        import requests
        if not api_key:
            raise ValueError("ZenRows API key is empty.")
        self.timeout = timeout
        self.session = requests.Session()
        self.base: Dict[str, str] = {"apikey": api_key}
        if js_render:
            self.base["js_render"] = "true"
        if premium_proxy:
            self.base["premium_proxy"] = "true"
        if proxy_country:
            self.base["proxy_country"] = proxy_country
        if wait_for:
            self.base["wait_for"] = wait_for
        if extra_params:
            self.base.update(extra_params)

    def __enter__(self) -> "ZenRowsClient":
        return self

    def __exit__(self, *exc):
        return False

    def restart(self) -> None:
        pass                                   # ZenRows rotates per request; nothing to rebuild

    def fetch(self, url: str, **kwargs) -> _SimpleResp:
        params = dict(self.base, url=url)
        try:
            r = self.session.get(self.ENDPOINT, params=params, timeout=self.timeout)
            return _SimpleResp(r.status_code, r.text or "")
        except Exception as exc:
            log.warning("  ZenRows request error: %s", exc)
            return _SimpleResp(0, "")
