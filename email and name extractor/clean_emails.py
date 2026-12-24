"""Clean the batch extractor output into a tidy email list.

Takes the wide output of batch_extract.py (one row per company, emails packed
into a single ``emails`` cell, names in a parallel ``names`` cell) and produces
a clean long list: one row per email, with its company and contact name.

Cleaning steps:
* split the packed ``emails``/``names`` cells back into aligned pairs
* drop rows with no email
* lowercase + strip
* drop addresses whose domain has no valid public suffix (kills humanization
  false positives like ``feel@peace.from``) using tldextract's suffix list
* globally de-duplicate: each email is assigned to exactly ONE company (the one
  whose domain matches the email's domain, else the first seen) so no address
  ever appears for two companies — but a company may own many emails

Usage:
    python clean_emails.py emails_found_2026-11-02.csv -o emails_clean.csv
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from urllib.parse import urlparse

import tldextract

from email_extractor.extract import repair as _repair
from email_extractor.names import clean_name as _validate_name
from email_extractor.names import name_from_local as _name_from_local
from email_extractor.socials import SOCIAL_FIELDS

# Local-part patterns that are almost always generated noise, not real inboxes.
_JUNK_LOCALS = {"email", "youremail", "yourname", "example", "test"}

# Words dropped when comparing a guessed name to the company name: legal forms,
# connectors and generic descriptors that carry no identifying signal.
_BIZ_STOPWORDS = {
    "pty", "ltd", "limited", "llc", "inc", "co", "company", "group", "the",
    "and", "of", "for", "your", "local", "australia", "australian", "nsw",
    "qld", "vic", "sa", "wa", "tas", "act", "au",
}
# Trade / industry words: if a name token is (or contains) one of these it is
# almost certainly the business, not a person ("Revamp Roofing", "...Metalroofing").
_TRADE_WORDS = {
    "roofing", "roof", "roofs", "reroof", "plumbing", "plumber", "plumbers",
    "metal", "guttering", "gutter", "gutters", "construction", "constructions",
    "building", "builders", "build", "cladding", "restoration", "restorations",
    "maintenance", "painting", "painters", "painter", "electrical", "electric",
    "carpentry", "waterproofing", "sheetmetal", "contracting", "contractors",
    "tiling", "tiles", "insulation", "renovations", "exteriors", "exterior",
    "cleaning", "pressure", "fabrication", "steel", "homes", "projects",
    "property", "services", "service", "solutions", "repairs", "repair",
    "guard", "skylights", "patios", "sheds", "supplies",
}


def _company_tokens(company: str) -> set[str]:
    toks = re.split(r"[^a-z0-9]+", company.lower())
    return {t for t in toks if t and t not in _BIZ_STOPWORDS}


def _is_trade_word(token: str) -> bool:
    # Exact match, or a concatenation like "metalroofing" that contains one.
    return token in _TRADE_WORDS or any(w in token for w in _TRADE_WORDS)


def _corroborated(name: str, email: str) -> bool:
    """True if the name is backed up by the email's local-part — a name token
    appears in the local-part (``carl@`` <-> "Carl Lott", ``j.doe@`` <-> "Doe").

    This is the precision gate for names scraped from page text (team pages,
    headings): a real contact's name is almost always echoed in their address,
    whereas nav/CTA/suburb text ("To Main Content", "Port Stephens") is not.
    """
    local = email.split("@", 1)[0].lower()
    local_tokens = {t for t in re.split(r"[._\-+0-9]+", local) if t}
    for tok in (t.lower() for t in name.split()):
        if tok in local_tokens:
            return True
        if len(tok) >= 4 and tok in local:
            return True
        if any(len(lt) >= 4 and (lt in tok or tok in lt) for lt in local_tokens):
            return True
    return False


def _looks_like_business(name: str, company: str) -> bool:
    """True if a guessed ``name`` is really the company/trade, not a person.

    Keeps only the tokens that are neither part of the company name nor a trade
    word; if fewer than two such "person-ish" tokens remain, it is not a
    believable First-Last person name.
    """
    if not name:
        return False
    company_words = _company_tokens(company)
    person_tokens = [
        t for t in (tok.lower() for tok in name.split())
        if t not in company_words and not _is_trade_word(t)
    ]
    return len(person_tokens) < 2


def _valid_domain(email: str) -> bool:
    try:
        domain = email.rsplit("@", 1)[1]
    except IndexError:
        return False
    ext = tldextract.extract(domain)
    # A real registrable domain has both a name and a known public suffix.
    return bool(ext.domain and ext.suffix)


def _reg_domain(value: str) -> str:
    """Registrable domain for an email address or a URL/bare host, or ""."""
    if not value:
        return ""
    if "@" in value:
        value = value.rsplit("@", 1)[1]
    if "://" not in value:
        value = "http://" + value
    host = urlparse(value).netloc or value
    ext = tldextract.extract(host)
    return f"{ext.domain}.{ext.suffix}".lower() if ext.domain and ext.suffix else ""


def _split_emails(cell: str) -> list[str]:
    if not cell:
        return []
    parts = cell.replace(",", ";").split(";")
    return [p.strip().lower() for p in parts if p.strip()]


def _split_names(cell: str) -> list[str]:
    """Split the parallel ``names`` cell (semicolon-separated, order-aligned
    with the ``emails`` cell). Names may legitimately be empty strings."""
    if not cell:
        return []
    return [p.strip() for p in cell.split(";")]


def run(input_csv: str, output_csv: str) -> None:
    # Each email is assigned to exactly ONE company (no email shows up for two
    # companies), but a company may own many emails. When the same address is
    # found for several companies we keep the one whose domain matches the
    # email's domain (e.g. john@acme.com -> Acme); otherwise the first seen.
    chosen: dict[str, dict] = {}   # email -> {company, url, name, matched}
    collapsed = 0                  # duplicate (email, other-company) rows dropped

    with open(input_csv, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        # Social columns are carried along (per company) when the raw file has them.
        socials_in = [c for c in SOCIAL_FIELDS if c in (reader.fieldnames or [])]
        for r in reader:
            company = (r.get("company_name") or "").strip()
            url = (r.get("company_url") or "").strip()
            social = [(r.get(c) or "").strip() for c in socials_in]
            company_dom = _reg_domain(url)
            emails = _split_emails(r.get("emails", ""))
            names = _split_names(r.get("names", ""))
            for i, raw_email in enumerate(emails):
                # Same fixes the extractor applies now, so re-cleaning older
                # results repairs them too ("%20info@", "x@acme.com.call", phones).
                email = _repair(raw_email)
                if not email:
                    continue
                local = email.split("@", 1)[0]
                if local in _JUNK_LOCALS:
                    continue
                if not _valid_domain(email):
                    continue
                # Decide the contact name with precision as the priority:
                #  1. a name derived from the email local-part (most reliable);
                #  2. else a stored (page-scraped) name, but only if it is
                #     re-validated, not the business/trade name, AND corroborated
                #     by the email's local-part.
                local_name = _name_from_local(email)
                if local_name and _looks_like_business(local_name, company):
                    local_name = ""
                if local_name:
                    name = local_name
                else:
                    stored = names[i] if i < len(names) else ""
                    stored = _validate_name(stored) if stored else ""
                    if (stored and not _looks_like_business(stored, company)
                            and _corroborated(stored, email)):
                        name = stored
                    else:
                        name = ""
                matched = bool(company_dom and company_dom == _reg_domain(email))
                cur = chosen.get(email)
                if cur is None:
                    chosen[email] = {"company": company, "url": url,
                                     "name": name, "matched": matched, "social": social}
                    continue
                # Already claimed by a company -> this is a cross-company dup.
                collapsed += 1
                # A domain match beats a non-matching earlier claim. (We do NOT
                # copy a name across companies: the name was validated against
                # its own company, so it may not hold for this owner.)
                if matched and not cur["matched"]:
                    chosen[email] = {"company": company, "url": url,
                                     "name": name, "matched": matched, "social": social}

    rows_out = [(v["company"], v["url"], email, v["name"], *v["social"])
                for email, v in chosen.items()]
    rows_out.sort(key=lambda x: (x[0].lower(), x[2]))

    with open(output_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["company_name", "company_url", "email", "name", *socials_in])
        w.writerows(rows_out)

    companies_with = {r[0] for r in rows_out if r[0]}
    named = sum(1 for r in rows_out if r[3])
    print(
        f"Clean list: {len(rows_out)} unique emails "
        f"across {len(companies_with)} companies.\n"
        f"Rows with a person name: {named}.\n"
        f"Cross-company duplicate emails collapsed: {collapsed}.\n"
        f"Output: {output_csv}",
        file=sys.stderr,
    )


def main(argv=None):
    p = argparse.ArgumentParser(description="Clean batch extractor output into a tidy email list.")
    p.add_argument("input", help="batch_extract.py output CSV")
    p.add_argument("-o", "--output", default="emails_clean.csv")
    args = p.parse_args(argv)
    run(args.input, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
