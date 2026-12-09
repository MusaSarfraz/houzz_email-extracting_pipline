"""
clean.py -- merge a state's scrape into master_leads.csv (the dedup brain)
==========================================================================

This is now purely the MERGE step. It does NOT produce send lists -- daily.py
does that (per state, new-only, dated).

What it does
------------
1. Reads a scraper CSV (houzz_leads_<state>.csv, rich format).
2. Drops rows with no company_url (no website = nothing to send to).
3. De-duplicates by normalized company_url, then by company name.
4. Stamps every row with source_state -- taken from --state, or inferred from
   the  houzz_leads_<state>.csv  filename. This guarantees a reliable state tag
   even for the ~43% of listings where Houzz shows no address (so daily.py can
   always bucket them by state).
5. Rewrites master_leads.csv: adds new companies, and for companies already in
   the master it fills blank fields and back-fills source_state.

Run
---
    python clean.py houzz_leads_new-jersey.csv           # state = New Jersey (from filename)
    python clean.py houzz_leads_ohio.csv --state Ohio     # explicit override
"""

import argparse
import csv
import os
import re
import sys


# Master schema = the scraper's 14 columns + our source_state tag.
BASE_FIELDS = [
    "category", "company_name", "company_url", "location", "trade_categories",
    "license_class", "city", "state", "zip", "phone", "rating", "review_count",
    "profile_url", "website",
]
MASTER_FIELDS = BASE_FIELDS + ["source_state"]


def normalize_url(url: str) -> str:
    if not url:
        return ""
    u = url.strip().lower()
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    return u.rstrip("/")


def normalize_name(name: str) -> str:
    if not name:
        return ""
    n = re.sub(r"[^\w\s]", "", name.strip().lower())
    return re.sub(r"\s+", " ", n).strip()


def get_url(row: dict) -> str:
    """The website -- rich files use company_url; houzz_scraper_pro uses url."""
    return (row.get("company_url") or row.get("website") or row.get("url") or "").strip()


def get_name(row: dict) -> str:
    return (row.get("company_name") or row.get("name") or "").strip()


def key_of(row: dict) -> str:
    u = normalize_url(get_url(row))
    if u:
        return "u:" + u
    return "n:" + normalize_name(get_name(row))


def state_from_filename(path: str) -> str:
    """houzz_leads_new-jersey.csv -> 'New Jersey'."""
    base = os.path.basename(path)
    m = re.match(r"houzz_leads_(.+?)\.csv$", base, re.I)
    if not m:
        return ""
    return m.group(1).replace("-", " ").replace("_", " ").strip().title()


def read_rows(path: str):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return [r for r in csv.DictReader(fh)
                if any((v or "").strip() for v in r.values())]


def load_master(path: str) -> dict:
    master = {}
    for r in read_rows(path):
        row = {f: (r.get(f) or "").strip() for f in MASTER_FIELDS}
        if not row["company_url"] and row["website"]:
            row["company_url"] = row["website"]
        if not row["website"] and row["company_url"]:
            row["website"] = row["company_url"]
        master[key_of(row)] = row
    return master


def write_master(path: str, master: dict) -> None:
    rows = sorted(master.values(), key=lambda r: get_name(r).casefold())
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=MASTER_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({f: protect(r.get(f, "")) for f in MASTER_FIELDS})


def protect(v) -> str:
    t = str(v or "")
    return f"'{t}" if re.match(r"^[\t\r ]*[=+\-@]", t) else t


def main():
    ap = argparse.ArgumentParser(description="Merge a state's scrape into master_leads.csv")
    ap.add_argument("infile", help="Scraper CSV (houzz_leads_<state>.csv)")
    ap.add_argument("--master", default="master_leads.csv")
    ap.add_argument("--state", default="", help="State tag (default: inferred from filename)")
    args = ap.parse_args()

    rows = read_rows(args.infile)
    if not rows:
        print(f"No data rows in {args.infile}")
        sys.exit(0 if os.path.exists(args.infile) else 1)

    source_state = args.state.strip() or state_from_filename(args.infile)
    if not source_state:
        print("Could not determine the state. Pass --state \"New Jersey\".", file=sys.stderr)
        sys.exit(1)

    master = load_master(args.master)
    before = len(master)

    # drop no-website rows, dedup the input against itself
    seen_in_file = set()
    kept = []
    no_url = dupes = 0
    for r in rows:
        if get_name(r).strip().lower() in ("company_name", "name"):
            continue   # embedded header row from concatenated scrape files
        if not get_url(r):
            no_url += 1
            continue
        k = key_of(r)
        if k in seen_in_file:
            dupes += 1
            continue
        seen_in_file.add(k)
        kept.append(r)

    new = updated = 0
    for r in kept:
        k = key_of(r)
        incoming = {f: (r.get(f) or "").strip() for f in BASE_FIELDS}
        if not incoming["website"] and incoming["company_url"]:
            incoming["website"] = incoming["company_url"]
        if k in master:
            m = master[k]
            for f in BASE_FIELDS:                 # fill only blanks; never clobber
                if not m.get(f) and incoming.get(f):
                    m[f] = incoming[f]
            if not m.get("source_state"):
                m["source_state"] = source_state
            updated += 1
        else:
            incoming["source_state"] = source_state
            master[k] = incoming
            new += 1

    write_master(args.master, master)

    print(f"Input rows:        {len(rows)}")
    print(f"No website:        {no_url} dropped")
    print(f"In-file dupes:     {dupes} dropped")
    print(f"State tag:         {source_state}")
    print(f"New companies:     {new}")
    print(f"Already in master: {updated} (fields/source_state back-filled)")
    print(f"Master: {before} -> {len(master)}  ({args.master})")


if __name__ == "__main__":
    main()
