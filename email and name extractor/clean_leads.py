"""Final cleaning pass for a ``*_clean.csv`` email list (company_name,
company_url, email, name) before it goes to outreach.

clean_emails.py only removes empties, invalid domains and duplicates. This
pass removes the junk that still gets through, and records a reason for every
row it drops so you can audit it:

  1. normalize   strip "%20", "mailto:", stray punctuation; lowercase
  2. typo fix    gmail.gmail / gmial.com / yahoo.co ... -> the real provider
  3. syntax      must look like local@domain.tld
  4. placeholder template / filler addresses (john@company.com, filler@godaddy.com,
                 noreply@..., example.com ...)
  5. fake TLD    domains built from page text (collection@u.s.news, done@home.here)
                 unless the domain is the company's own site
  6. noisy site  a company whose "website" produced a pile of addresses but whose
                 domain has nothing to do with its name is a news/directory page
                 (abqjournal.com for "Ruben B Dennis") -> all its rows dropped
  7. relevance   keep  company  email domain == website domain
                 keep  brand    email domain clearly carries the company name
                 keep  freemail gmail/yahoo/aol/... (small businesses use them)
                 drop  third-party (font credits, vendors, other companies)
  8. dedupe      once per address (the "%20" variants collapse here)
  9. names       drop obvious non-names ("Calcval Sandy Carlson" -> "Sandy Carlson",
                 "Bookwebsite Main" -> "")

Writes two files next to the output:
  <output>                 company_name, company_url, email, name, confidence, email_type
  <output stem>_rejected.csv   the dropped rows with a `reason` column

    python clean_leads.py houzz_leads_alabama_emails_..._clean.csv
    python clean_leads.py in.csv -o final.csv --max-per-company 5
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import unquote, urlparse

import tldextract

from email_extractor.extract import repair
from email_extractor.socials import SOCIAL_FIELDS
from email_extractor.mailcheck import DEFAULT_CACHE, junk_reason, mail_servers, slip_pairs

# Offline: use the bundled public-suffix snapshot, never hit the network.
_extract = tldextract.TLDExtract(suffix_list_urls=())

EMAIL_RE = re.compile(r"^[a-z0-9][a-z0-9._%+'-]*@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9-]+)+$")

FREEMAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "rocketmail.com",
    "aol.com", "hotmail.com", "outlook.com", "live.com", "msn.com", "icloud.com",
    "me.com", "mac.com", "comcast.net", "bellsouth.net", "att.net", "sbcglobal.net",
    "centurytel.net", "centurylink.net", "charter.net", "verizon.net", "cox.net",
    "earthlink.net", "frontier.com", "windstream.net", "mchsi.com", "protonmail.com",
    "proton.me", "gmx.com", "mail.com", "zoho.com", "aim.com", "juno.com",
    "netzero.net", "roadrunner.com", "rr.com", "twc.com", "optonline.net",
}

TYPO_DOMAINS = {
    "gmail.gmail": "gmail.com", "gmail.co": "gmail.com", "gmial.com": "gmail.com",
    "gmai.com": "gmail.com", "gamil.com": "gmail.com", "gmail.con": "gmail.com",
    "gmail.cm": "gmail.com", "gmail.om": "gmail.com", "gnail.com": "gmail.com",
    "yahoo.co": "yahoo.com", "yaho.com": "yahoo.com", "yahoo.con": "yahoo.com",
    "hotmail.co": "hotmail.com", "hotmial.com": "hotmail.com", "hotmail.con": "hotmail.com",
    "aol.co": "aol.com", "aol.con": "aol.com", "outlook.co": "outlook.com",
    "icloud.co": "icloud.com", "bellsouth.com": "bellsouth.net",
    "gmaill.com": "gmail.com", "gmal.com": "gmail.com", "gmali.com": "gmail.com",
    "yahooo.com": "yahoo.com", "hotmal.com": "hotmail.com", "hotmai.com": "hotmail.com",
    "htmail.com": "hotmail.com", "outlok.com": "outlook.com", "att.ne": "att.net",
    "comcast.ne": "comcast.net", "sbcglobal.ne": "sbcglobal.net",
}

# Template, filler and platform addresses: never a real lead.
PLACEHOLDER_DOMAINS = {
    "example.com", "example.org", "example.net", "domain.com", "yourdomain.com",
    "company.com", "yourcompany.com", "demosite.com", "mystore.com", "mysite.com",
    "website.com", "yoursite.com", "email.com", "test.com", "sample.com",
    "godaddy.com", "wix.com", "wixpress.com", "sentry.io", "sentry-next.wixpress.com",
    "squarespace.com", "weebly.com", "houzz.com", "mailchimp.com", "sentry.wixpress.com",
    "design.com", "address.com", "site.com", "emailaddress.com", "name.com",
}
PLACEHOLDER_LOCALS = {
    "filler", "email", "youremail", "yourname", "name", "user", "username",
    "example", "test", "sample", "someone", "john.doe", "johndoe", "jane.doe",
    "janedoe", "first.last", "firstname.lastname", "firstname", "noreply",
    "no-reply", "donotreply", "do-not-reply", "mailer-daemon", "postmaster",
    "abuse", "anything", "your", "you", "me",
}
# Common real TLDs. Anything else is only accepted when it is the company's own
# domain; the junk ones (.news, .here, .bank, .in from "all.in") come from text
# like "U.S. News" or "home.here" being read as an address.
COMMON_TLDS = {
    "com", "net", "org", "us", "biz", "info", "co", "io", "me", "pro", "tv", "cc",
    "ws", "edu", "gov", "mil", "llc", "inc", "online", "site", "store", "shop",
    "design", "studio", "build", "builders", "construction", "contractors",
    "homes", "house", "home", "realty", "properties", "solutions", "services",
    "company", "group", "agency", "net.co", "com.co", "ai", "app", "dev", "tech",
    "global", "works", "llp", "law", "plumbing", "roofing", "kitchen", "repair",
    "garden", "land", "estate", "architect", "studio", "art", "photography",
    "photo", "interiors", "furniture", "lighting", "flooring", "glass", "tools",
    "ca", "uk", "co.uk",
}
GENERIC_STOP = {
    "the", "and", "of", "for", "llc", "inc", "co", "company", "corp", "group",
    "ltd", "pllc", "pc", "of", "al", "alabama", "by", "a", "an", "at", "in",
    "services", "service", "design", "designs", "home", "homes", "construction",
}
JUNK_COMPANY_RE = re.compile(r"^(item \d+ of \d+|page \d+( of \d+)?|untitled|home|n/?a)$", re.I)
# Prefixes some sites glue onto every address (calcval-ben.hines@...).
LOCAL_PREFIX_RE = re.compile(r"^(calcval-|mailto:|e-?mail:)")
NAME_JUNK_TOKENS = {
    "calcval", "bookwebsite", "website", "book", "main", "info", "office", "admin",
    "sales", "contact", "hello", "support", "team", "mail", "email", "web",
    "service", "services", "llc", "inc", "co",
}
# Inboxes that never lead to a sale: legal, hiring, press, system mail.
NON_SALES_LOCALS = {
    "privacy", "legal", "dmca", "copyright", "abuse", "unsubscribe", "optout",
    "opt-out", "webmaster", "hostmaster", "careers", "career", "jobs", "job",
    "recruiting", "recruitment", "hiring", "hr", "humanresources", "press",
    "media", "pr", "investors", "investor", "ir", "compliance", "accessibility",
    "ada", "ap", "accountspayable", "accounts.payable", "payroll", "vendorhelp",
    "security", "bounce", "bounces", "notifications", "notification", "alerts",
    "newsletter", "news", "feedback", "employment", "resume", "resumes",
}
# Platforms, directories and big vendors: never the lead themselves.
PLATFORM_DOMAINS = {
    "facebook.com", "google.com", "apple.com", "microsoft.com", "amazon.com",
    "yelp.com", "angi.com", "angieslist.com", "homeadvisor.com", "thumbtack.com",
    "bbb.org", "nextdoor.com", "wordpress.com", "wordpress.org", "shopify.com",
    "constantcontact.com", "hubspot.com", "zendesk.com", "intuit.com",
    "paypal.com", "stripe.com", "linkedin.com", "twitter.com", "x.com",
    "instagram.com", "pinterest.com", "youtube.com", "tiktok.com", "porch.com",
    "buildzoom.com", "networx.com", "bark.com", "wisetack.com", "hearth.com",
    "servicetitan.com", "jobber.com", "housecallpro.com", "godaddysites.com",
}
NOISY_THRESHOLD = 15   # more emails than this from one site = suspicious

# Trade words never count as "the company's name" when matching a domain:
# "Above Roofing" is not capstoneroofingco.com.
TRADE_WORDS = {
    "roofing", "roof", "plumbing", "plumber", "electric", "electrical", "hvac",
    "heating", "cooling", "air", "cabinets", "cabinetry", "cabinet", "kitchen",
    "kitchens", "bath", "baths", "landscape", "landscaping", "lawn", "builders",
    "building", "build", "remodeling", "remodel", "restoration", "contractors",
    "contracting", "contractor", "painting", "painters", "fire", "water", "mold",
    "pools", "pool", "fence", "fencing", "concrete", "flooring", "floors", "tile",
    "interiors", "interior", "architects", "architecture", "realty", "properties",
    "property", "solutions", "systems", "supply", "rentals", "cleaning", "repair",
    "doors", "windows", "glass", "stone", "custom", "pro", "pros", "best", "quality",
    "premier", "elite", "southern", "american", "united", "general", "sons", "brothers",
}
# Gambling / spam listings that slip onto Houzz.
SPAM_RE = re.compile(r"\d+bet|bet\d+|bety\b|betiran|casino|slots?\d|satta|gacor|togel|jackpot|\d+kiss|five88|hitclub|zoom555|warung\d*", re.I)
# Two-letter TLDs that are used as generic domains, not as a country.
GENERIC_CCTLDS = {"us", "co", "io", "me", "tv", "cc", "ai", "ws", "fm", "ly", "to"}
# Tokens that make a "name" a place, department or business, not a person.
NAME_BAD_TOKENS = {
    "alabama", "birmingham", "hoover", "huntsville", "mobile", "montgomery",
    "auburn", "tuscaloosa", "purchasing", "business", "marketing", "mkt",
    "accounting", "frames", "capital", "group", "atl", "dabc", "eqcapital",
    "estimating", "billing", "careers", "jobs", "hr", "orders", "dispatch",
    "pre", "sale", "sales", "homeone",
}


# ---------------------------------------------------------------------------
def reg_domain(value: str) -> str:
    if not value:
        return ""
    if "@" in value:
        value = value.rsplit("@", 1)[1]
    if "://" not in value:
        value = "http://" + value
    host = urlparse(value).netloc or value
    ext = _extract(host)
    return f"{ext.domain}.{ext.suffix}".lower() if ext.domain and ext.suffix else ""


def company_tokens(company: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", company.lower()) if t and t not in GENERIC_STOP]


def brand_tokens(company: str) -> list[str]:
    return [t for t in company_tokens(company) if t not in TRADE_WORDS]


def is_concat_of(token: str, parts: set[str]) -> bool:
    """True if ``token`` is entirely made of ``parts`` glued together
    ("hcrcabinets" from {"hcr", "cabinets"}); "hightower" from {"tower"} is not."""
    parts = {p for p in parts if p}
    ok = [True] + [False] * len(token)
    for i in range(1, len(token) + 1):
        ok[i] = any(ok[i - len(p)] and token[i - len(p):i] == p
                    for p in parts if len(p) <= i)
    return ok[-1]


def brand_like(label: str, company: str, loose: bool = False) -> bool:
    """Does a domain label / local part carry the company's name?"""
    label = re.sub(r"[^a-z0-9]", "", label.lower())
    if not label:
        return False
    toks = brand_tokens(company)
    if any(len(t) >= 4 and t in label for t in toks):
        return True
    joined = "".join(toks)
    if len(label) >= 5 and label in joined:
        return True
    if loose:
        if len(label) >= 4 and any(t.startswith(label) for t in company_tokens(company)):
            return True
        all_toks = [t for t in re.split(r"[^a-z0-9]+", company.lower()) if t]
        initials = "".join(t[0] for t in all_toks)
        if len(initials) >= 2 and label.startswith(initials[:2]):
            return True
        if any(len(t) >= 3 and t in label for t in toks):
            return True
    return False


def normalize_email(raw: str) -> str:
    e = unquote((raw or "").strip()).strip().lower()
    e = re.sub(r"\s+", "", e)
    e = re.sub(r"^(u003[ce]|x3[ce]|u0022|&gt;|&lt;)+", "", e)
    e = LOCAL_PREFIX_RE.sub("", e)
    e = e.strip(".,;:'\"<>()[]")
    if "@" in e:
        local, dom = e.rsplit("@", 1)
        dom = dom.strip(".")
        dom = TYPO_DOMAINS.get(dom, dom)
        # Text glued after a real address: "x@vulcanpainters.com.you" -> ".com"
        m = re.match(r"^(.+?\.(?:com|net|org))\.([a-z]+)$", dom)
        if m and m.group(2) not in {"au", "uk", "br", "mx", "tr", "tw", "sg", "co", "ar", "cn", "my", "vn", "pk", "ng"}:
            dom = m.group(1)
        e = f"{local}@{dom}"
    return e


def clean_name(name: str, company: str) -> str:
    if not name:
        return ""
    comp_all = {t for t in re.split(r"[^a-z0-9]+", company.lower()) if t}
    parts = comp_all | TRADE_WORDS | {"al", "llc", "inc", "co"}
    out = []
    for tok in name.split():
        t = tok.lower()
        if t in NAME_JUNK_TOKENS:
            continue
        if t in NAME_BAD_TOKENS:
            return ""
        if not t.isalpha() or len(t) < 3 or len(t) > 14:
            return ""
        if not re.search(r"[aeiouy]", t):        # "Dmh"
            return ""
        if t in comp_all - {"and"} and t not in {"sons"}:  # the company itself
            return ""
        if is_concat_of(t, parts):               # "Hcrcabinets", "Bigrockponds"
            return ""
        out.append(tok[:1].upper() + tok[1:])
    return " ".join(out) if len(out) >= 2 else ""


def tidy_company(company: str, url: str) -> str:
    company = (company or "").strip()
    if company and not JUNK_COMPANY_RE.match(company):
        return company
    label = _extract(urlparse(url if "://" in url else "http://" + url).netloc).domain
    return label.replace("-", " ").title() if label else company


# ---------------------------------------------------------------------------
BASE_FIELDS = ("company_name", "company_url", "email", "name")


def run(input_csv: str, output_csv: str, max_per_company: int | None = None,
        allow_foreign: bool = False, check_mail_servers: bool = True) -> dict:
    with open(input_csv, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        # Social media columns from the email finder ride along untouched.
        cols = [*BASE_FIELDS, *(c for c in SOCIAL_FIELDS if c in (reader.fieldnames or []))]
        rows = [{k: (r.get(k) or "").strip() for k in cols} for r in reader]
    kept, rejected = clean_rows(rows, max_per_company, allow_foreign, check_mail_servers)
    return write_outputs(kept, rejected, output_csv, len(rows))


def clean_rows(rows: list[dict], max_per_company: int | None = None,
               allow_foreign: bool = False, check_mail_servers: bool = False,
               dns_cache=DEFAULT_CACHE, lookup=None) -> tuple[list[dict], list[dict]]:
    """Apply every cleaning rule to ``rows`` (dicts with BASE_FIELDS, plus any
    extra keys such as ``sources``, which are carried through untouched).

    Rows with no company / website (a bare bought email list) get every check
    that doesn't need one; their relevance can't be verified, so they are kept
    as ``unverified`` (low confidence) unless they are freemail.

    ``check_mail_servers`` asks DNS whether each email's domain can receive
    email; ``lookup`` replaces the DNS call (tests).
    """
    kept, rejected = [], []
    extra_keys = list(dict.fromkeys(k for r in rows for k in r if k not in BASE_FIELDS))

    def reject(r, reason):
        rejected.append({**{k: r.get(k, "") for k in (*BASE_FIELDS, *extra_keys)}, "reason": reason})

    # Pass 1: per-row checks.
    staged = []
    for r in rows:
        r = {**{k: "" for k in BASE_FIELDS}, **r}
        if not r["email"]:
            if r["company_name"] or r["company_url"]:
                reject(r, "no email")
            continue
        email = normalize_email(r["email"])
        email = repair(email) or email     # fixes glued endings / front junk
        if not EMAIL_RE.match(email):
            reject(r, "invalid syntax"); continue
        local, dom = email.split("@", 1)
        rd = reg_domain(email)
        site = reg_domain(r["company_url"])
        if dom in PLACEHOLDER_DOMAINS or rd in PLACEHOLDER_DOMAINS or local in PLACEHOLDER_LOCALS:
            reject(r, "placeholder address"); continue
        if rd in PLATFORM_DOMAINS and rd != site:
            reject(r, "platform/vendor address"); continue
        if local in NON_SALES_LOCALS or local.split("-")[0] in NON_SALES_LOCALS:
            reject(r, "non-sales inbox (legal/hiring/press/system)"); continue
        if repair(email) is None:
            reject(r, "not a real inbox (phone number, text gateway, id)"); continue
        why = junk_reason(email)
        if why:
            reject(r, why); continue
        ext = _extract(dom)
        if not (ext.domain and ext.suffix):
            reject(r, "fake domain"); continue
        if ext.suffix not in COMMON_TLDS and rd != site:
            reject(r, "fake/unusual TLD"); continue
        site_ext = _extract(site) if site else None
        # No website to judge by: judge a bare email by its own domain.
        if not site and not allow_foreign and rd not in FREEMAIL:
            last = ext.suffix.split(".")[-1]
            if len(last) == 2 and last not in GENERIC_CCTLDS:
                reject(r, "non-US email domain"); continue
        if SPAM_RE.search(site or "") or SPAM_RE.search(r["company_name"]):
            reject(r, "spam listing (gambling/betting)"); continue
        if (not allow_foreign and site_ext and site_ext.suffix
                and len(site_ext.suffix.split(".")[-1]) == 2
                and site_ext.suffix.split(".")[-1] not in GENERIC_CCTLDS):
            reject(r, "non-US company site"); continue
        staged.append({**r, "email": email, "_rd": rd, "_site": site})

    # Pass 2: a site that yielded lots of addresses but isn't the company's own
    # (news / directory / aggregator page) contaminates everything it produced.
    per_company = Counter(s["company_name"] for s in staged if s["company_name"])
    all_emails = {s["email"] for s in staged}
    noisy = set()
    for s in staged:
        c = s["company_name"]
        if not c or c in noisy or per_company[c] <= NOISY_THRESHOLD:
            continue
        site_label = _extract(s["_site"]).domain if s["_site"] else ""
        if JUNK_COMPANY_RE.match(c) or not brand_like(site_label, c, loose=True):
            noisy.add(c)

    # Pass 3: relevance + dedupe.
    seen = set()
    for s in staged:
        r = s
        c = s["company_name"]
        local, dom = s["email"].split("@", 1)
        # "20info@x.com" next to "info@x.com" is the same address with a
        # stripped "%20" left behind.
        if re.match(r"^20[a-z]", local) and f"{local[2:]}@{dom}" in all_emails:
            reject(r, "duplicate"); continue
        if c and c in noisy:
            reject(r, "news/directory site (many unrelated emails)"); continue
        local = s["email"].split("@", 1)[0]
        rd, site = s["_rd"], s["_site"]
        if not site:
            # Bare email with no company to check it against.
            if rd in FREEMAIL:
                etype, conf = "freemail", "medium"
            else:
                etype, conf = "unverified", "low"
        elif rd == site:
            etype, conf = "company", "high"
        elif rd in FREEMAIL:
            etype = "freemail"
            conf = "high" if brand_like(local, c) else "medium"
            # A big staff list on the company's own domain plus random gmails
            # usually means the gmails came from testimonials/listings.
            if per_company.get(c, 0) > NOISY_THRESHOLD:
                reject(r, "freemail on a high-volume page"); continue
        elif brand_like(_extract(rd).domain, c):
            etype, conf = "brand", "medium"
        else:
            reject(r, "third-party domain"); continue
        if s["email"] in seen:
            reject(r, "duplicate"); continue
        seen.add(s["email"])
        kept.append({
            "company_name": tidy_company(c, s["company_url"]) if c or s["company_url"] else "",
            "company_url": s["company_url"],
            "email": s["email"],
            "name": clean_name(s["name"], c),
            "confidence": conf,
            "email_type": etype,
            **{k: s.get(k, "") for k in extra_keys},
            "notes": "",
        })

    # Scraping slips between addresses on one domain ("nfo@" next to "info@",
    # "tinfo@" next to "info@"), and look-alike typo pairs (flagged, kept).
    removed, notes = slip_pairs([k["email"] for k in kept])
    still = []
    for k in kept:
        if k["email"] in removed:
            reject(k, removed[k["email"]]); continue
        k["notes"] = "; ".join(notes.get(k["email"], []))
        still.append(k)
    kept = still

    # Can each domain receive email at all? (DNS, no mailbox connection.)
    if check_mail_servers and kept:
        domains = {k["email"].split("@", 1)[1] for k in kept}
        answers = (lookup or (lambda d: mail_servers(d, dns_cache)))(domains)
        still = []
        for k in kept:
            answer = answers.get(k["email"].split("@", 1)[1])
            if answer == "none":
                reject(k, "domain can't receive email (no mail server)"); continue
            if answer == "no-mx":
                k["confidence"] = "low"
                note = "domain has a website but no mail-server record"
                k["notes"] = f"{k['notes']}; {note}" if k["notes"] else note
            still.append(k)
        kept = still

    # Optional cap: best addresses first (own domain, named person, then role).
    if max_per_company:
        rank = {"high": 0, "medium": 1, "low": 2}
        groups = defaultdict(list)
        for k in kept:
            # Bare emails are grouped by their domain (one company per domain).
            groups[k["company_name"] or reg_domain(k["email"])].append(k)
        kept = []
        for c, g in groups.items():
            if not c or c.endswith(tuple(FREEMAIL)) and not g[0]["company_name"]:
                kept += g; continue
            g.sort(key=lambda k: (rank[k["confidence"]], k["name"] == "", k["email"]))
            kept += g[:max_per_company]
            for extra in g[max_per_company:]:
                reject(extra, f"over {max_per_company} per company")

    kept.sort(key=lambda k: (k["company_name"] == "", k["company_name"].lower(), k["email"]))
    return kept, rejected


def write_outputs(kept: list[dict], rejected: list[dict], output_csv: str,
                  input_rows: int, rejected_csv: str | None = None) -> dict:
    # Social media columns go last, so the existing columns keep their places.
    extra = [k for k in (kept[0] if kept else {}) if k not in
             (*BASE_FIELDS, "confidence", "email_type", *SOCIAL_FIELDS)]
    socials = [k for k in SOCIAL_FIELDS if k in (kept[0] if kept else rejected[0] if rejected else {})]
    out = Path(output_csv)
    stem = out.stem[:-6] if out.stem.endswith("_final") else out.stem
    rej = Path(rejected_csv) if rejected_csv else out.with_name(stem + "_rejected.csv")
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=[*BASE_FIELDS, "confidence", "email_type", *extra, *socials],
                           extrasaction="ignore")
        w.writeheader(); w.writerows(kept)
    rej_extra = [k for k in (rejected[0] if rejected else {})
                 if k not in (*BASE_FIELDS, "reason", *SOCIAL_FIELDS)]
    with open(rej, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=[*BASE_FIELDS, *rej_extra, "reason", *socials],
                           extrasaction="ignore")
        w.writeheader(); w.writerows(rejected)

    reasons = Counter(x["reason"] for x in rejected)
    stats = {
        "input_rows": input_rows, "kept": len(kept), "rejected": len(rejected),
        "companies": len({k["company_name"] for k in kept}),
        "named": sum(1 for k in kept if k["name"]),
        "by_type": dict(Counter(k["email_type"] for k in kept)),
        "reasons": dict(reasons), "output": str(out), "rejected_file": str(rej),
    }
    print(f"Kept {stats['kept']} emails across {stats['companies']} companies "
          f"({stats['named']} with a person name). Rejected {stats['rejected']}.", file=sys.stderr)
    print("  kept by type: " + ", ".join(f"{k} {v}" for k, v in stats["by_type"].items()), file=sys.stderr)
    for reason, n in reasons.most_common():
        print(f"  dropped {n:>4}  {reason}", file=sys.stderr)
    print(f"Output:   {out}\nRejected: {rej}", file=sys.stderr)
    return stats


def default_output(input_csv: str) -> str:
    p = Path(input_csv)
    stem = p.stem[:-6] if p.stem.endswith("_clean") else p.stem
    return str(p.with_name(stem + "_final.csv"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Final cleaning pass for an email lead list.")
    ap.add_argument("input", help="*_clean.csv (company_name, company_url, email, name)")
    ap.add_argument("-o", "--output", default=None, help="default: <input>_final.csv")
    ap.add_argument("--max-per-company", type=int, default=None,
                    help="keep at most N emails per company (best first)")
    ap.add_argument("--allow-foreign", action="store_true",
                    help="keep companies whose website is on a non-US country domain")
    ap.add_argument("--no-dns", action="store_true",
                    help="skip checking that each domain can receive email")
    a = ap.parse_args(argv)
    run(a.input, a.output or default_output(a.input), a.max_per_company, a.allow_foreign,
        not a.no_dns)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
