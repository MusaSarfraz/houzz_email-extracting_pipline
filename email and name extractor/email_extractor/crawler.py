"""Asynchronous, polite website crawler that harvests email addresses.

Design goals (the places EE7-style tools tend to fall short):

* **Fast** - async HTTP with HTTP/2 and bounded concurrency, not one-page-at-a-time.
* **Polite** - optional robots.txt compliance and a per-host delay.
* **Scoped** - stays on the seed's registered domain by default; subdomains optional.
* **Provenance** - every email is tagged with the page(s) it was found on.
* **Bounded** - hard limits on pages, depth, response size, and content type.
"""
from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import urldefrag, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
import tldextract
from bs4 import BeautifulSoup

from .extract import extract_from_html
from .validate import validate

_DEFAULT_UA = (
    "EmailExtractorPro/1.0 (+https://example.local/bot; polite crawler)"
)
_SKIP_SUFFIXES = (
    ".pdf", ".zip", ".rar", ".7z", ".gz", ".tar", ".exe", ".dmg", ".msi",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".mp4", ".mp3",
    ".avi", ".mov", ".css", ".js", ".woff", ".woff2", ".ttf", ".eot",
)


@dataclass
class CrawlConfig:
    max_pages: int = 100
    max_depth: int = 3
    concurrency: int = 10
    per_host_delay: float = 0.0          # seconds between requests to a host
    timeout: float = 15.0
    max_bytes: int = 3_000_000           # skip huge responses
    allow_subdomains: bool = True
    respect_robots: bool = True
    check_mx: bool = False
    user_agent: str = _DEFAULT_UA


@dataclass
class CrawlResult:
    # email -> sorted list of source page URLs
    emails: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    pages_crawled: int = 0
    pages_failed: int = 0

    def as_rows(self) -> list[dict]:
        rows = []
        for email in sorted(self.emails):
            sources = sorted(self.emails[email])
            rows.append(
                {"email": email, "sources": sources, "count": len(sources)}
            )
        return rows


def _registered_domain(url: str) -> str:
    ext = tldextract.extract(url)
    return f"{ext.domain}.{ext.suffix}".lower()


class Crawler:
    def __init__(self, config: CrawlConfig | None = None):
        self.cfg = config or CrawlConfig()
        self._robots: dict[str, RobotFileParser | None] = {}
        self._last_hit: dict[str, float] = {}
        self._seen: set[str] = set()
        self._host_lock = defaultdict(asyncio.Lock)

    # ---- scope -----------------------------------------------------------
    def _in_scope(self, url: str, seed_domain: str, seed_netloc: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        if url.lower().endswith(_SKIP_SUFFIXES):
            return False
        if self.cfg.allow_subdomains:
            return _registered_domain(url) == seed_domain
        # Strict host match (www.-prefix treated as equivalent to the bare host).
        host = parsed.netloc.lower()
        return host == seed_netloc or host == "www." + seed_netloc.removeprefix("www.")

    # ---- robots ----------------------------------------------------------
    async def _allowed_by_robots(self, client: httpx.AsyncClient, url: str) -> bool:
        if not self.cfg.respect_robots:
            return True
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        if base not in self._robots:
            rp: RobotFileParser | None = RobotFileParser()
            try:
                resp = await client.get(f"{base}/robots.txt", timeout=self.cfg.timeout)
                if resp.status_code == 200:
                    rp.parse(resp.text.splitlines())
                else:
                    rp = None  # no robots -> allow all
            except httpx.HTTPError:
                rp = None
            self._robots[base] = rp
        rp = self._robots[base]
        return True if rp is None else rp.can_fetch(self.cfg.user_agent, url)

    # ---- politeness ------------------------------------------------------
    async def _throttle(self, host: str) -> None:
        if self.cfg.per_host_delay <= 0:
            return
        async with self._host_lock[host]:
            last = self._last_hit.get(host, 0.0)
            wait = self.cfg.per_host_delay - (time.monotonic() - last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_hit[host] = time.monotonic()

    # ---- fetch -----------------------------------------------------------
    async def _fetch(self, client: httpx.AsyncClient, url: str) -> str | None:
        host = urlparse(url).netloc
        await self._throttle(host)
        try:
            async with client.stream("GET", url, timeout=self.cfg.timeout) as resp:
                ctype = resp.headers.get("content-type", "")
                if "html" not in ctype and "xml" not in ctype and ctype:
                    return None
                chunks, total = [], 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > self.cfg.max_bytes:
                        break
                    chunks.append(chunk)
                if resp.status_code != 200:
                    return None
                return b"".join(chunks).decode(resp.encoding or "utf-8", "replace")
        except httpx.HTTPError:
            return None

    @staticmethod
    def _links(markup: str, base_url: str) -> set[str]:
        soup = BeautifulSoup(markup, "lxml")
        out = set()
        for a in soup.select("a[href]"):
            href = a.get("href", "").strip()
            if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
                continue
            absolute, _ = urldefrag(urljoin(base_url, href))
            out.add(absolute)
        return out

    # ---- public API ------------------------------------------------------
    async def crawl(self, seed_url: str) -> CrawlResult:
        seed_domain = _registered_domain(seed_url)
        seed_netloc = urlparse(seed_url).netloc.lower()
        result = CrawlResult()
        # frontier holds (url, depth); a bounded queue keeps memory predictable.
        frontier: asyncio.Queue = asyncio.Queue()
        start, _ = urldefrag(seed_url)
        frontier.put_nowait((start, 0))
        self._seen.add(start)
        sem = asyncio.Semaphore(self.cfg.concurrency)
        in_flight = 0
        done = asyncio.Event()
        lock = asyncio.Lock()

        headers = {"User-Agent": self.cfg.user_agent}
        limits = httpx.Limits(max_connections=self.cfg.concurrency * 2)
        async with httpx.AsyncClient(
            headers=headers, follow_redirects=True, http2=True, limits=limits
        ) as client:

            async def worker():
                nonlocal in_flight
                while True:
                    try:
                        url, depth = await asyncio.wait_for(frontier.get(), timeout=0.5)
                    except asyncio.TimeoutError:
                        if in_flight == 0 and frontier.empty():
                            done.set()
                            return
                        continue
                    async with lock:
                        in_flight += 1
                    try:
                        if result.pages_crawled >= self.cfg.max_pages:
                            return
                        if not await self._allowed_by_robots(client, url):
                            continue
                        async with sem:
                            markup = await self._fetch(client, url)
                        if markup is None:
                            result.pages_failed += 1
                            continue
                        result.pages_crawled += 1
                        for email in extract_from_html(markup):
                            if validate(email, check_mx=self.cfg.check_mx):
                                result.emails[email].add(url)
                        if depth < self.cfg.max_depth:
                            for link in self._links(markup, url):
                                if (
                                    link not in self._seen
                                    and self._in_scope(link, seed_domain, seed_netloc)
                                    and len(self._seen) < self.cfg.max_pages * 5
                                ):
                                    self._seen.add(link)
                                    frontier.put_nowait((link, depth + 1))
                    finally:
                        async with lock:
                            in_flight -= 1
                        frontier.task_done()

            workers = [asyncio.create_task(worker()) for _ in range(self.cfg.concurrency)]
            await done.wait()
            for w in workers:
                w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

        return result


async def crawl_site(seed_url: str, config: CrawlConfig | None = None) -> CrawlResult:
    return await Crawler(config).crawl(seed_url)
