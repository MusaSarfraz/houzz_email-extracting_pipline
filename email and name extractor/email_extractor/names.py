"""Pair a *person's name* to each email found on a page.

This is the "name" half of Email Extractor Pro. It never invents names: every
result is grounded in something on the page, found by one of four strategies,
tried in order of confidence (a higher-confidence source is never overwritten
by a weaker one):

1. **Structured data** - schema.org ``Person`` in JSON-LD or microdata, which
   usually ships an explicit ``name`` + ``email`` pair. Highest signal.
2. **mailto: context** - the anchor text of a ``mailto:`` link, or a name sitting
   right next to it, is very often the person who owns that address.
3. **Email local-part** - ``john.smith@acme.com`` -> "John Smith". Only fired for
   personal-looking locals, never for role mailboxes like ``info@`` / ``sales@``.
4. **Visible-text proximity** - a "First Last" appearing just before an email in
   the running text.

Everything is pure/stateless and parses the markup itself, so it is easy to
unit-test offline and carries no extra dependencies beyond BeautifulSoup.
"""
from __future__ import annotations

import html
import json
import re
from typing import Iterable

from bs4 import BeautifulSoup

from .extract import extract_from_text

# Role / department mailboxes that are not a person. Names are never derived
# from the local-part for these (an explicit schema.org name can still win).
_GENERIC_LOCALS = {
    "info", "contact", "contactus", "hello", "hi", "sales", "support",
    "help", "helpdesk", "service", "services", "admin", "administrator",
    "office", "mail", "email", "enquiry", "enquiries", "inquiry", "inquiries",
    "team", "marketing", "press", "media", "pr", "hr", "jobs", "careers",
    "career", "recruitment", "recruiting", "booking", "bookings",
    "reservations", "reception", "noreply", "no-reply", "donotreply",
    "newsletter", "subscribe", "accounts", "account", "billing", "finance",
    "invoices", "legal", "privacy", "gdpr", "dpo", "compliance", "security",
    "abuse", "webmaster", "postmaster", "hostmaster", "sysadmin", "it",
    "customerservice", "customercare", "general", "general-enquiries",
    "feedback", "orders", "order", "shop", "store", "studio", "web",
}

# Words that can be capitalised like a name but almost never are one. Keeps the
# proximity/anchor heuristics from grabbing headings and nav labels.
_NON_NAME_WORDS = {
    "the", "and", "our", "your", "team", "contact", "about", "home", "email",
    "phone", "call", "us", "we", "company", "ltd", "llc", "inc", "gmbh",
    "limited", "group", "services", "solutions", "support", "sales", "info",
    "office", "director", "manager", "ceo", "cto", "cfo", "founder", "owner",
    "president", "head", "lead", "department", "sales", "marketing", "hr",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december", "street",
    "road", "avenue", "suite", "floor", "city", "copyright", "reserved",
    "privacy", "policy", "terms", "cookie", "cookies", "menu", "search",
    "please", "click", "here", "more", "read", "welcome", "hello",
    # common lead-in verbs that sit right before a name/email in prose
    "reach", "meet", "write", "message", "mail", "ask", "see", "visit",
    "send", "drop", "follow", "join", "us", "me",
    # calls-to-action / button + heading text
    "book", "online", "quote", "quotes", "free", "get", "touch", "enquire",
    "enquiry", "enquiries", "obligation", "open", "opening", "hours", "now",
    "today", "map", "maps", "location", "locations", "address", "find",
    "learn", "view", "submit", "subscribe", "newsletter", "login", "account",
    "expert", "experts", "licence", "license", "licensed", "insured", "abn",
    "acn", "quotefree", "noobligation", "getintouch", "mon", "tue", "wed",
    "thu", "fri", "sat", "sun", "am", "pm",
    # geography: states, directions, region words, common suburb tails
    "vic", "nsw", "qld", "sa", "wa", "tas", "act", "nt", "australia",
    "australian", "north", "south", "east", "west", "central", "coast",
    "coastal", "region", "regional", "greater", "serving", "area", "areas",
    "nationwide", "wide", "metro", "metropolitan", "valley", "creek", "bay",
    "beach", "heights", "park", "hill", "hills", "vale", "ridge", "waters",
    "point", "head", "heads", "grange", "grove", "lakes", "harbour", "river",
    # street / address types
    "st", "street", "rd", "road", "ave", "avenue", "cct", "circuit", "pde",
    "parade", "dr", "drive", "ln", "lane", "ct", "court", "hwy", "highway",
    "blvd", "boulevard", "cres", "crescent", "pl", "place", "way", "close",
    "po", "box", "unit", "shop", "level", "suite", "nsw",
    # branch / department / venue mailbox words (not a person)
    "resort", "resorts", "hotel", "hotels", "motel", "lodge", "club", "clubs",
    "accounts", "account", "receivable", "payable", "general", "branch",
    "store", "stores", "dept", "department", "bookings", "reception",
}

# Honorifics stripped from the front of a candidate name.
_TITLES = {
    "mr", "mrs", "ms", "miss", "mx", "dr", "prof", "professor", "sir",
    "madam", "rev", "fr", "hon",
}
# Post-nominals / role suffixes stripped from the end.
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "phd", "md", "esq", "mba", "cpa"}

# One name token: starts with an uppercase (incl. accented) letter; allows
# internal apostrophes and hyphens (O'Brien, Anne-Marie). Length >= 2.
_NAME_TOKEN = re.compile(r"^[A-ZÀ-Þ][A-Za-zÀ-ſ'’\-]{1,}$")

# A "First Last[-ish]" run of 2-4 capitalised tokens, for proximity scanning.
_NAME_RUN = re.compile(
    r"(?:[A-ZÀ-Þ][A-Za-zÀ-ſ'’\-]+\.?\s+){1,3}"
    r"[A-ZÀ-Þ][A-Za-zÀ-ſ'’\-]+"
)


def _strip_affixes(tokens: list[str]) -> list[str]:
    """Drop a leading honorific and trailing post-nominals/suffixes."""
    toks = tokens[:]
    while toks and toks[0].lower().strip(".") in _TITLES:
        toks = toks[1:]
    while toks and toks[-1].lower().strip(".,") in _SUFFIXES:
        toks = toks[:-1]
    return toks


def clean_name(text: str) -> str:
    """Normalise a candidate string into a person name, or "" if it isn't one.

    Keeps 1-4 word names where every word looks like a name token and none is a
    known non-name word. Cuts anything after a comma or pipe (usually a job
    title: "Jane Doe, Head of Sales" -> "Jane Doe").
    """
    if not text:
        return ""
    text = html.unescape(text)
    # A role usually follows a comma, pipe, dash-with-spaces or newline.
    text = re.split(r"[\n,|–—]| - ", text, maxsplit=1)[0]
    text = " ".join(text.split())
    if not text or "@" in text or any(ch.isdigit() for ch in text):
        return ""
    def _is_noise(tok: str) -> bool:
        return tok.lower().strip(".'’-") in _NON_NAME_WORDS

    tokens = _strip_affixes(text.split())
    # Trim non-name words at the edges — a lead-in verb ("Reach Jane Doe") or a
    # trailing role word ("Jane Doe Team") — but a non-name word *inside* the
    # run still disqualifies it.
    while tokens and _is_noise(tokens[0]):
        tokens = tokens[1:]
    while tokens and _is_noise(tokens[-1]):
        tokens = tokens[:-1]
    if not (2 <= len(tokens) <= 4):  # require at least First + Last
        return ""
    for tok in tokens:
        if not _NAME_TOKEN.match(tok) or _is_noise(tok):
            return ""
        # Reject all-caps acronym tokens (VIC, NSW, PTY, ABN) — not real names.
        letters = re.sub(r"[^A-Za-z]", "", tok)
        if len(letters) >= 2 and letters.isupper():
            return ""
    return " ".join(tokens)


def name_from_local(email_or_local: str) -> str:
    """Derive a name from an email local-part: ``john.smith`` -> "John Smith".

    Returns "" for role mailboxes and for locals we can't confidently split
    into >= 2 alphabetic name parts (precision over recall).
    """
    local = email_or_local.split("@", 1)[0].strip().lower()
    local = re.sub(r"\d+$", "", local)  # drop a trailing number: john.smith2
    if not local or local in _GENERIC_LOCALS:
        return ""
    parts = [p for p in re.split(r"[._\-+]+", local) if p]
    if len(parts) < 2:
        return ""  # single token (jsmith / john) is too ambiguous
    if any(len(p) < 2 or not p.isalpha() for p in parts):
        return ""
    if any(p in _GENERIC_LOCALS for p in parts):
        return ""
    if len(parts) > 3:
        return ""
    # Run the result through the same name validator so geographic / acronym /
    # stoplist rules apply to local-part names too (e.g. "narrogin.wa" and
    # "umpag.au" are branch mailboxes, not people).
    return clean_name(" ".join(p.capitalize() for p in parts))


def _emails_in(text: str) -> set[str]:
    """Normalised, filtered emails from a text fragment (reuses extract.py)."""
    return extract_from_text(text or "")


def _walk_jsonld(node, out: dict[str, str]) -> None:
    """Collect email -> name from any schema.org Person nodes in parsed JSON."""
    if isinstance(node, list):
        for item in node:
            _walk_jsonld(item, out)
        return
    if not isinstance(node, dict):
        return
    types = node.get("@type")
    types = types if isinstance(types, list) else [types]
    if any(isinstance(t, str) and t.lower() == "person" for t in types):
        name = node.get("name")
        if isinstance(name, dict):  # {"@value": "..."} form
            name = name.get("@value")
        email = node.get("email")
        if isinstance(email, list):
            email = email[0] if email else None
        if isinstance(name, str) and isinstance(email, str):
            nm = clean_name(name)
            for e in _emails_in(email.replace("mailto:", "")):
                if nm and e not in out:
                    out[e] = nm
    # Recurse into nested values (employee, founder, member, author, ...).
    for value in node.values():
        if isinstance(value, (list, dict)):
            _walk_jsonld(value, out)


def _from_structured(soup: BeautifulSoup) -> dict[str, str]:
    out: dict[str, str] = {}
    # JSON-LD
    for script in soup.select('script[type="application/ld+json"]'):
        raw = script.string or script.get_text() or ""
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            continue
        _walk_jsonld(data, out)
    # Microdata: <... itemtype=".../Person"> with itemprop name + email.
    for el in soup.select('[itemtype*="Person" i]'):
        name_el = el.select_one('[itemprop="name" i]')
        name = clean_name(name_el.get_text(" ") if name_el else "")
        if not name:
            continue
        for mail_el in el.select('[itemprop="email" i]'):
            raw = mail_el.get("content") or mail_el.get("href", "") or mail_el.get_text(" ")
            for e in _emails_in(str(raw).replace("mailto:", "")):
                out.setdefault(e, name)
    return out


def _from_mailto(soup: BeautifulSoup) -> dict[str, str]:
    out: dict[str, str] = {}
    for a in soup.select("a[href^=mailto i]"):
        href = a.get("href", "")
        targets = _emails_in(href.split(":", 1)[-1].split("?", 1)[0])
        if not targets:
            continue
        # 1) The link text itself may be the person's name.
        name = clean_name(a.get_text(" "))
        # 2) Otherwise look at the nearest heading or the parent block's text.
        if not name:
            parent = a.find_parent(["li", "td", "div", "p", "article", "section"])
            if parent:
                heading = parent.find(["h1", "h2", "h3", "h4", "h5", "h6", "strong", "b"])
                if heading:
                    name = clean_name(heading.get_text(" "))
                if not name:
                    # First name-shaped run in the surrounding block.
                    m = _NAME_RUN.search(parent.get_text(" "))
                    if m:
                        name = clean_name(m.group(0))
        if name:
            for e in targets:
                out.setdefault(e, name)
    return out


def _from_proximity(text: str) -> dict[str, str]:
    """A capitalised name immediately preceding an email in running text."""
    out: dict[str, str] = {}
    unescaped = html.unescape(text or "")
    for m in re.finditer(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}", unescaped):
        emails = _emails_in(m.group(0))
        if not emails:
            continue
        window = unescaped[max(0, m.start() - 60):m.start()]
        # Keep only the text after the last sentence / clause / bracket break,
        # so a name belonging to an earlier address or sentence can't leak
        # forward onto this one (e.g. "...(Jane Doe) Email support@acme.com").
        window = re.split(r"[.!?;:)\]\n–—]", window)[-1]
        runs = list(_NAME_RUN.finditer(window))
        if not runs:
            continue
        name = clean_name(runs[-1].group(0))  # the one closest to the email
        if name:
            for e in emails:
                out.setdefault(e, name)
    return out


def names_from_markup(markup: str) -> dict[str, str]:
    """email -> best person name, using every context-based strategy.

    Does *not* include the local-part fallback; see :func:`pair`, which layers
    that on top for the final, known set of emails.
    """
    soup = BeautifulSoup(markup, "lxml")
    result: dict[str, str] = {}
    for source in (
        _from_structured(soup),
        _from_mailto(soup),
        _from_proximity(soup.get_text(" ")),
    ):
        for email, name in source.items():
            result.setdefault(email, name)  # first (highest-priority) wins
    return result


def pair(markup: str, emails: Iterable[str]) -> dict[str, str]:
    """Map each email in ``emails`` to a name ("" if none could be found).

    Context strategies run first; the email local-part is the final fallback.
    """
    context = names_from_markup(markup)
    out: dict[str, str] = {}
    for email in emails:
        name = context.get(email) or name_from_local(email)
        out[email] = name or ""
    return out
