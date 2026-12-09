"""Command-line interface.

Usage examples::

    python -m email_extractor https://example.com
    python -m email_extractor https://example.com --max-pages 300 --check-mx -o out.csv
    python -m email_extractor https://example.com --format json
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys

from .crawler import CrawlConfig, crawl_site


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="email_extractor",
        description="Crawl a website and extract email addresses.",
    )
    p.add_argument("url", help="Seed URL, e.g. https://example.com")
    p.add_argument("-o", "--output", help="Output file (default: stdout)")
    p.add_argument(
        "-f", "--format", choices=("txt", "csv", "json"), default="txt",
        help="Output format (default: txt)",
    )
    p.add_argument("--max-pages", type=int, default=100)
    p.add_argument("--max-depth", type=int, default=3)
    p.add_argument("--concurrency", type=int, default=10)
    p.add_argument("--delay", type=float, default=0.0,
                   help="Per-host delay in seconds (politeness)")
    p.add_argument("--check-mx", action="store_true",
                   help="Verify each domain publishes MX/A records (needs dnspython)")
    p.add_argument("--no-robots", action="store_true",
                   help="Ignore robots.txt (use responsibly)")
    p.add_argument("--no-subdomains", action="store_true",
                   help="Restrict crawl to the exact seed host")
    p.add_argument("-q", "--quiet", action="store_true")
    return p


def _write(rows: list[dict], fmt: str, output: str | None) -> None:
    stream = open(output, "w", encoding="utf-8", newline="") if output else sys.stdout
    try:
        if fmt == "txt":
            for r in rows:
                stream.write(r["email"] + "\n")
        elif fmt == "csv":
            w = csv.writer(stream)
            w.writerow(["email", "count", "sources"])
            for r in rows:
                w.writerow([r["email"], r["count"], " | ".join(r["sources"])])
        else:  # json
            json.dump(rows, stream, indent=2)
            stream.write("\n")
    finally:
        if output:
            stream.close()


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    cfg = CrawlConfig(
        max_pages=args.max_pages,
        max_depth=args.max_depth,
        concurrency=args.concurrency,
        per_host_delay=args.delay,
        check_mx=args.check_mx,
        respect_robots=not args.no_robots,
        allow_subdomains=not args.no_subdomains,
    )
    if not args.quiet:
        print(f"Crawling {args.url} (<= {cfg.max_pages} pages, depth {cfg.max_depth}) ...",
              file=sys.stderr)

    result = asyncio.run(crawl_site(args.url, cfg))
    rows = result.as_rows()

    if not args.quiet:
        print(
            f"Done: {result.pages_crawled} pages crawled, "
            f"{result.pages_failed} failed, {len(rows)} unique emails.",
            file=sys.stderr,
        )
    _write(rows, args.format, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
