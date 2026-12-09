"""
Preflight check -- run this right after setting up a fresh instance, and
before trusting it with a long/overnight scrape.

Confirms:
  1. Playwright's Chromium actually launches on this machine.
  2. A real Houzz page loads and returns real listing cards (not a block/
     challenge page and not a 404).
  3. Every category slug currently configured in scraper.py resolves to a
     real Houzz category (delegates to validate_slugs.py).

If step 2 fails or hangs, the instance's outbound network to houzz.com is
the first thing to check (some cloud IP ranges are pre-blocked by anti-bot
services before a single scrape request even goes out).

RUN
---
    python preflight.py
"""

import sys
from playwright.sync_api import sync_playwright


def check_browser_and_site() -> bool:
    print("1. Launching Chromium and loading a live Houzz category page...")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            resp = page.goto("https://www.houzz.com/professionals/general-contractors",
                             wait_until="domcontentloaded", timeout=45000)
            status = resp.status if resp else None
            title = page.title()
            cards = len(page.query_selector_all("a[href*='-pf~']"))
            browser.close()
    except Exception as exc:
        print(f"   FAILED to launch/load: {exc}")
        print("   -> Check that 'playwright install chromium' completed, and "
             "that this machine has outbound internet access.")
        return False

    print(f"   status={status}  title={title!r}  cards_found={cards}")
    if status != 200 or cards == 0:
        print("   FAILED -- not a normal listings page. If this looks like a "
             "challenge/captcha page, this instance's outbound IP may "
             "already be flagged by Houzz's anti-bot service.")
        return False
    print("   OK\n")
    return True


def check_slugs() -> bool:
    print("2. Validating all configured category slugs (validate_slugs.py)...")
    import subprocess
    result = subprocess.run([sys.executable, "validate_slugs.py"],
                            cwd=__file__.rsplit("preflight.py", 1)[0] or ".")
    return result.returncode == 0


def main():
    ok1 = check_browser_and_site()
    if not ok1:
        print("\nPreflight FAILED at step 1 -- fix this before continuing.")
        sys.exit(1)
    check_slugs()  # informational; validate_slugs.py prints its own verdict
    print("\nPreflight finished. Review any BAD slugs above before a real run.")


if __name__ == "__main__":
    main()
