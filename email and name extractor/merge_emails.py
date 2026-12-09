"""Merge a plain email list (e.g. old_email.csv) into the cleaned results.

Produces a combined, deduplicated list with a `source` column:
    found     -> only in the freshly-crawled clean list
    old_list  -> only in the supplied old email list
    both       -> present in both

Emails coming only from the old list have no company attached, so we try to
match them to a company by domain, using the original company CSV.

Usage:
    python merge_emails.py --clean emails_clean_2026-11-02.csv \
        --old old_email.csv --companies send_all_2026-11-02.csv \
        -o emails_combined.csv
"""
from __future__ import annotations

import argparse
import csv
from urllib.parse import urlparse

import tldextract


def _reg_domain(value: str) -> str:
    """Registrable domain for a URL or an email's domain part."""
    if "@" in value:
        value = value.rsplit("@", 1)[1]
    if "://" not in value:
        value = "http://" + value
    host = urlparse(value).netloc or value
    ext = tldextract.extract(host)
    if ext.domain and ext.suffix:
        return f"{ext.domain}.{ext.suffix}".lower()
    return ""


def run(clean_csv: str, old_csv: str, companies_csv: str, output_csv: str) -> None:
    # Map registrable domain -> (company_name, company_url) from the source list.
    domain_to_company: dict[str, tuple[str, str]] = {}
    with open(companies_csv, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            url = (r.get("company_url") or "").strip()
            name = (r.get("company_name") or "").strip()
            dom = _reg_domain(url)
            if dom and dom not in domain_to_company:
                domain_to_company[dom] = (name, url)

    # Clean (found) rows: email -> (company, url)
    found: dict[str, tuple[str, str]] = {}
    with open(clean_csv, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            email = (r.get("email") or "").strip().lower()
            if email:
                found.setdefault(email, (
                    (r.get("company_name") or "").strip(),
                    (r.get("company_url") or "").strip(),
                ))

    # Old list emails.
    old: set[str] = set()
    with open(old_csv, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = next(reader, None)  # skip header row ("Item")
        for row in reader:
            if row:
                e = row[0].strip().lower()
                if "@" in e:
                    old.add(e)

    rows_out = []
    all_emails = set(found) | old
    for email in all_emails:
        in_found = email in found
        in_old = email in old
        source = "both" if (in_found and in_old) else ("found" if in_found else "old_list")
        if in_found:
            company, url = found[email]
        else:
            # Attribute by domain match against the source company list.
            company, url = domain_to_company.get(_reg_domain(email), ("", ""))
        rows_out.append((company, url, email, source))

    rows_out.sort(key=lambda x: (x[0].lower() == "", x[0].lower(), x[2]))

    with open(output_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["company_name", "company_url", "email", "source"])
        w.writerows(rows_out)

    n_both = sum(1 for r in rows_out if r[3] == "both")
    n_found = sum(1 for r in rows_out if r[3] == "found")
    n_old = sum(1 for r in rows_out if r[3] == "old_list")
    n_old_matched = sum(1 for r in rows_out if r[3] == "old_list" and r[0])
    import sys
    print(
        f"Combined unique emails: {len(rows_out)}\n"
        f"  both (found + old):   {n_both}\n"
        f"  found only:           {n_found}\n"
        f"  old_list only:        {n_old}  (of these, {n_old_matched} matched to a company by domain)\n"
        f"Output: {output_csv}",
        file=sys.stderr,
    )


def main(argv=None):
    p = argparse.ArgumentParser(description="Merge an old email list into the clean results.")
    p.add_argument("--clean", required=True)
    p.add_argument("--old", required=True)
    p.add_argument("--companies", required=True)
    p.add_argument("-o", "--output", default="emails_combined.csv")
    args = p.parse_args(argv)
    run(args.clean, args.old, args.companies, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
