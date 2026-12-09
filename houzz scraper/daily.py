"""
daily.py -- build the daily send list of NEW leads (company name + website)
===========================================================================

WHAT THIS DOES (plain English)
------------------------------
Every lead we have ever scraped lives in master_leads.csv. This script hands you
the ones you have NOT already sent, as a simple 2-column file (company_name,
company_url) ready to email. After it writes that file it records those leads in
sent.csv, so the NEXT time you run it you only get the newly-scraped leads -- you
never send the same company twice.

TWO MODES
---------
1. Combined (the current deliverable) -- no --state flag:
       python daily.py
   -> writes send_all_<date>.csv with EVERY unsent lead, all states mixed into
      one file. This is what the client wants now: one file, name + website.

2. Single state (kept for when you want to work one state at a time):
       python daily.py --state "Ohio"
   -> writes send_ohio_<date>.csv with only that state's unsent leads.

Optional:
   --limit N    cap the file at N leads (0 = no cap, the default)
   --dry-run    just print how many would go out; write nothing, mark nothing

HOW A LEAD'S STATE IS DECIDED (only matters in single-state mode)
-----------------------------------------------------------------
Each lead's state = the address state Houzz showed, or, if that was blank, the
source_state that clean.py stamped from the scrape's filename. So a lead always
has a real state even when Houzz hid the address.

OUTPUT
------
   send_all_<YYYY-MM-DD>.csv        (combined mode)
   send_<state>_<YYYY-MM-DD>.csv    (single-state mode)
Ledger: sent.csv  (url, state, sent_date)  -- the memory of what's gone out.
"""

import argparse
import csv
import os
import re
from datetime import date

# Full-name -> 2-letter abbreviation. Used to match --state against the data,
# whichever form the data holds (address state is "OH", source_state is "Ohio").
STATE_ABBR = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
    "district of columbia": "DC", "florida": "FL", "georgia": "GA", "hawaii": "HI",
    "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS",
    "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI",
    "south carolina": "SC", "south dakota": "SD", "tennessee": "TN", "texas": "TX",
    "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA",
    "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
}


def to_abbr(value: str) -> str:
    """Accept either 'Ohio' or 'OH' and always return the 2-letter code ('OH').
    Returns '' if we don't recognise it."""
    v = (value or "").strip()
    if len(v) == 2 and v.upper() in STATE_ABBR.values():
        return v.upper()
    return STATE_ABBR.get(v.lower(), "")


def normalize_url(url: str) -> str:
    """Turn a URL into a canonical key so the same site always matches itself:
    lowercase, drop http(s):// and a leading www., drop any trailing slash.
    This is how we tell whether a lead has already been sent."""
    if not url:
        return ""
    u = url.strip().lower()
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    return u.rstrip("/")


def row_url(r: dict) -> str:
    """The company website, whatever column it lives in."""
    return (r.get("company_url") or r.get("website") or r.get("url") or "").strip()


def row_name(r: dict) -> str:
    return (r.get("company_name") or r.get("name") or "").strip()


def effective_abbr(r: dict) -> str:
    """A lead's state as a 2-letter code: the address state if Houzz showed one,
    otherwise the source_state clean.py stamped. '' if we truly can't tell."""
    st = (r.get("state") or "").strip()
    if st:
        return to_abbr(st)
    return to_abbr(r.get("source_state") or "")


def load_sent(path: str) -> set:
    """Read sent.csv into a set of normalized URLs we've already mailed."""
    sent = set()
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                if r.get("url"):
                    sent.add(normalize_url(r["url"]))
    return sent


def append_sent(path: str, rows, today: str) -> None:
    """Record the leads we just handed out, so they never go out again.
    `rows` is a list of (name, url, state_abbr)."""
    new_file = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new_file:
            w.writerow(["url", "state", "sent_date"])
        for name, url, st in rows:
            w.writerow([url, st, today])


def main():
    ap = argparse.ArgumentParser(
        description="Daily send list of new leads (name + website).")
    # --state is now OPTIONAL. Leave it off for the combined one-file deliverable.
    ap.add_argument("--state", default="",
                    help='Optional: one state only, e.g. "Ohio". Omit for one '
                         'combined file of all states.')
    ap.add_argument("--master", default="master_leads.csv")
    ap.add_argument("--from", dest="from_file", default="",
                    help="Build today's list from THIS scrape file (e.g. "
                         "houzz_leads_ohio.csv) instead of the whole master, so "
                         "the file is just today's fresh leads, not the backlog.")
    ap.add_argument("--sent", default="sent.csv")
    ap.add_argument("--limit", type=int, default=0, help="Max leads (0 = no cap)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Show the count only; write nothing, mark nothing sent")
    args = ap.parse_args()

    # If a state was given, resolve it to a 2-letter code up front.
    target = ""
    if args.state:
        target = to_abbr(args.state)
        if not target:
            ap.error(f"Unknown state: {args.state!r}")

    # Source = today's scrape file if --from was given, else the whole master.
    source_path = args.from_file or args.master
    if not os.path.exists(source_path):
        ap.error(f"Source not found: {source_path}")
    with open(source_path, newline="", encoding="utf-8-sig") as fh:
        master = list(csv.DictReader(fh))

    sent = load_sent(args.sent)          # URLs already mailed (skip these)

    picked = []                          # (name, url, state) we will send now
    seen_now = set()                     # guard against dupes within this run
    for r in master:
        url = row_url(r)
        name = row_name(r)
        if not url or not name:          # a lead needs both to be usable
            continue
        st = effective_abbr(r)
        # Single-state mode: skip anything that isn't the requested state.
        # Combined mode (target == ''): keep every state.
        if target and st != target:
            continue
        k = normalize_url(url)
        if k in sent or k in seen_now:   # already sent, or already in this batch
            continue
        seen_now.add(k)
        picked.append((name, url, st))
        if args.limit and len(picked) >= args.limit:
            break

    today = date.today().isoformat()
    # File name: combined -> send_all_<date>.csv ; single -> send_<state>_<date>.csv
    label = re.sub(r"[^a-z0-9]+", "-", args.state.lower()).strip("-") if args.state else "all"
    out_path = f"send_{label}_{today}.csv"

    if args.dry_run:
        who = target or "ALL states"
        print(f"[dry-run] {who}: {len(picked)} new leads ready "
              f"(would write {out_path}). Nothing marked sent.")
        return

    if not picked:
        print("No new leads to send. Nothing written.")
        return

    # Write the 2-column send file: exactly what the client receives.
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["company_name", "company_url"])
        for name, url, _ in picked:
            w.writerow([name, url])

    # Remember them so tomorrow's run excludes them.
    append_sent(args.sent, picked, today)

    who = target or "ALL states"
    print(f"{who}: {len(picked)} new leads -> {out_path}")
    print(f"Logged {len(picked)} as sent in {args.sent} ({today}).")


if __name__ == "__main__":
    main()
