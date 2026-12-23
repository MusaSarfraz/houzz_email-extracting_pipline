"""Consolidate several email files into one send-ready list.

Feed it any mix of:
  * our own results  (*_clean.csv / *_final.csv / raw *_emails_*.csv)
  * another extractor's / a bought list  (.txt one email per line, or a .csv /
    .xlsx with an email column; extra columns like name/company are used)
  * company lists with no emails at all  (Houzz leads, send lists, master list)
    -- these only lend company names to bare emails, matched by domain

Steps:
  1. read every file, pull out email (+ name / company / website when present)
  2. attach a company to bare emails whose domain matches a known website
  3. merge duplicates across files: one row per address, best details kept,
     `sources` lists every file it came from
  4. run clean_leads' rules (placeholders, fake domains, third-party, news
     sites, spam, non-US, duplicates, bad names, scraping slips) and check
     that each domain can receive email (DNS; --no-dns to skip)
  5. optionally drop addresses already in a "do not send" file
  6. write <output> + <output stem>_rejected.csv

    python consolidate.py ours_clean.csv bought.txt -o send_ready.csv
    python consolidate.py ours_final.csv bought.xlsx --leads houzz_leads_alabama.csv \
        --exclude already_sent.csv --max-per-company 3
"""
from __future__ import annotations

import argparse
import csv
import io
import re
import sys
from pathlib import Path

import clean_leads
from clean_leads import BASE_FIELDS, normalize_email, reg_domain

EMAIL_HEADERS = ("email", "emails", "e-mail", "email address", "email_address", "mail", "item")
NAME_HEADERS = ("name", "names", "contact", "contact name", "contact_name", "full name",
                "full_name", "person")
COMPANY_HEADERS = ("company_name", "company", "business", "business name", "business_name",
                   "organization", "organisation")
URL_HEADERS = ("company_url", "website", "url", "site", "domain", "web", "homepage")
FIND_EMAIL_RE = re.compile(r"[A-Za-z0-9%._+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


# --------------------------------------------------------------------------- #
# Reading
def _read_table(path: Path) -> list[list[str]]:
    """Return the file as a list of rows (first row = header if it has one)."""
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        try:
            import openpyxl
        except ImportError:
            raise SystemExit("Reading .xlsx needs openpyxl (pip install openpyxl), "
                             "or save the sheet as CSV.")
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        rows = []
        for ws in wb.worksheets:
            for r in ws.iter_rows(values_only=True):
                rows.append(["" if v is None else str(v).strip() for v in r])
        return rows
    text = path.read_bytes().decode("utf-8-sig", errors="replace")
    sample = text[:20000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), dialect)]


def _find_col(header: list[str], names: tuple[str, ...]) -> int | None:
    low = [h.strip().lower() for h in header]
    for n in names:
        if n in low:
            return low.index(n)
    return None


def read_file(path: str) -> tuple[list[dict], list[dict]]:
    """Return (email_rows, company_rows) found in one file.

    email_rows:   dicts with BASE_FIELDS
    company_rows: {company_name, company_url} with no email (for domain lookup)
    """
    p = Path(path)
    table = [r for r in _read_table(p) if any(c for c in r)]
    if not table:
        return [], []
    header = table[0]
    e_col = _find_col(header, EMAIL_HEADERS)
    n_col = _find_col(header, NAME_HEADERS)
    c_col = _find_col(header, COMPANY_HEADERS)
    u_col = _find_col(header, URL_HEADERS)
    has_header = any(x is not None for x in (e_col, n_col, c_col, u_col))
    body = table[1:] if has_header else table
    if e_col is None and body:
        # Unrecognised header name ("Contact Email 1"): use the column that
        # mostly holds addresses.
        width = max(len(r) for r in body)
        counts = [sum(1 for r in body[:500] if i < len(r) and "@" in r[i]) for i in range(width)]
        if counts and max(counts) >= 0.3 * min(len(body), 500):
            e_col = counts.index(max(counts))
    if e_col is None and not (c_col is not None or u_col is not None):
        # No recognised header: a bare list. Take every email-looking cell.
        e_col = -1

    def cell(row, i):
        return row[i].strip() if i is not None and 0 <= i < len(row) else ""

    emails, companies = [], []
    for row in body:
        company, url = cell(row, c_col), cell(row, u_col)
        if e_col == -1:
            raw = " ".join(row)
        else:
            raw = cell(row, e_col)
        if e_col is None:
            if url:
                companies.append({"company_name": company, "company_url": url})
            continue
        # Raw batch output packs "a@x.com; b@x.com" with names "A; B" in parallel.
        found = FIND_EMAIL_RE.findall(raw)
        names = [n.strip() for n in cell(row, n_col).split(";")] if len(found) > 1 else [cell(row, n_col)]
        if not found and (company or url):
            companies.append({"company_name": company, "company_url": url})
        for i, e in enumerate(found):
            emails.append({"company_name": company, "company_url": url, "email": e,
                           "name": names[i] if i < len(names) else ""})
    return emails, companies


# --------------------------------------------------------------------------- #
def consolidate(inputs: list[str], output: str, leads: list[str] = (),
                exclude: list[str] = (), max_per_company: int | None = None,
                allow_foreign: bool = False, check_mail_servers: bool = True) -> dict:
    # 1. read
    per_file: list[tuple[str, list[dict]]] = []
    domain_map: dict[str, dict] = {}
    for path in [*inputs, *leads]:
        emails, companies = read_file(path)
        label = Path(path).name
        if path in inputs:
            per_file.append((label, emails))
        for c in [*companies, *emails]:
            d = reg_domain(c["company_url"])
            if d and c["company_name"] and d not in domain_map:
                domain_map[d] = {"company_name": c["company_name"], "company_url": c["company_url"]}
        print(f"Read {label}: {len(emails)} emails"
              + (f", {len(companies)} companies" if companies else ""), file=sys.stderr)

    # 2 + 3. attach companies by domain, then merge per address
    merged: dict[str, dict] = {}
    total = 0
    for label, rows in per_file:
        for r in rows:
            total += 1
            key = normalize_email(r["email"])
            if not r["company_url"]:
                hit = domain_map.get(reg_domain(key))
                if hit:
                    r = {**r, **hit}
            cur = merged.get(key)
            if cur is None:
                merged[key] = {**r, "email": key, "sources": [label]}
                continue
            if label not in cur["sources"]:
                cur["sources"].append(label)
            for f in ("company_name", "company_url", "name"):
                if not cur[f] and r[f]:
                    cur[f] = r[f]
    rows = [{**m, "sources": "; ".join(m["sources"])} for m in merged.values()]
    dup_across = total - len(rows)

    # 4. clean
    kept, rejected = clean_leads.clean_rows(rows, max_per_company, allow_foreign,
                                            check_mail_servers)

    # 5. do-not-send list
    if exclude:
        blocked = set()
        for path in exclude:
            e, _ = read_file(path)
            blocked |= {normalize_email(x["email"]) for x in e}
        still = []
        for k in kept:
            if k["email"] in blocked:
                rejected.append({**k, "reason": "on the exclude list"})
            else:
                still.append(k)
        kept = still

    # 6. write
    stats = clean_leads.write_outputs(kept, rejected, output, total)
    from_each = {label: sum(1 for k in kept if label in k["sources"].split("; "))
                 for label, _ in per_file}
    print(f"Merged {dup_across} duplicate rows across files.", file=sys.stderr)
    for label, n in from_each.items():
        print(f"  {n:>6} final emails came from {label}", file=sys.stderr)
    stats.update(duplicates_merged=dup_across, from_each=from_each)
    return stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Merge + clean several email files into one send list.")
    ap.add_argument("inputs", nargs="+", help="email files (.csv, .txt, .xlsx)")
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--leads", nargs="*", default=[],
                    help="company lists (no emails needed) used to name bare emails by domain")
    ap.add_argument("--exclude", nargs="*", default=[],
                    help="files of addresses never to include (already sent, unsubscribed)")
    ap.add_argument("--max-per-company", type=int, default=None)
    ap.add_argument("--allow-foreign", action="store_true")
    ap.add_argument("--no-dns", action="store_true",
                    help="skip checking that each domain can receive email")
    a = ap.parse_args(argv)
    consolidate(a.inputs, a.output, a.leads, a.exclude, a.max_per_company, a.allow_foreign,
                not a.no_dns)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
