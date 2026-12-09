"""
Slug validator -- run this before any real/overnight scrape, and whenever a
category starts logging "no cities on national page" or produces suspiciously
labeled data.

Checks every DISTINCT Houzz category slug currently used in scraper.py's
CATEGORY_SLUGS by loading https://www.houzz.com/professionals/<slug> and
confirming: HTTP 200, a real title, and at least one listing card present.

Why this matters: a bad slug doesn't always fail loudly. It has been observed
to land on a real but totally unrelated category instead of a clean 404,
which would silently mislabel every row scraped under that category. Treat
any "BAD" result here as something to fix in scraper.py's CATEGORY_SLUGS
before trusting that category's data -- never guess a replacement slug
without re-running this check against it.

RUN
---
    python validate_slugs.py
"""

import time
import importlib.util
import os

spec = importlib.util.spec_from_file_location(
    "scraper", os.path.join(os.path.dirname(__file__), "scraper.py"))
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)

from playwright.sync_api import sync_playwright


def main():
    slugs = sorted(set(sc.CATEGORY_SLUGS.values()))
    print(f"Validating {len(slugs)} distinct slug(s) used across "
          f"{len(sc.CATEGORY_SLUGS)} categories...\n")

    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/120.0.0.0 Safari/537.36"),
            viewport={"width": 1366, "height": 900}, locale="en-US",
        )
        page = context.new_page()
        for slug in slugs:
            url = f"{sc.BASE}/professionals/{slug}"
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
                status = resp.status if resp else None
            except Exception as exc:
                results[slug] = ("ERROR", str(exc)[:70])
                print(f"  {slug:40s} ERROR  {exc}")
                continue
            title = page.title()
            cards = len(page.query_selector_all("a[href*='-pf~']"))
            ok = status == 200 and "not found" not in title.lower() and cards > 0
            results[slug] = ("OK" if ok else "BAD", title)
            print(f"  {slug:40s} status={status} cards={cards:3d}  "
                 f"{'OK ' if ok else 'BAD'}  {title}")
            time.sleep(1.3)
        browser.close()

    bad = [s for s, (st, _) in results.items() if st != "OK"]
    print(f"\n{len(slugs) - len(bad)}/{len(slugs)} OK.")
    if bad:
        print(f"{len(bad)} BAD -- categories using these slugs will produce "
             f"ZERO rows (the scraper now hard-rejects non-2xx, so this fails "
             f"loud, not silently):")
        for slug in bad:
            cats = [c for c, s in sc.CATEGORY_SLUGS.items() if s == slug]
            print(f"  {slug}  (used by: {', '.join(cats)})")
        return 1
    print("All good -- safe to run a real scrape.")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
