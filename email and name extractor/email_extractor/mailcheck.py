"""Extra address checks that need no mailbox connection (no port 25).

* ``junk_reason``      single-address junk rules
* ``slip_pairs``       list-level checks: a lost first letter ("nfo@" next to
                       "info@"), a stray "n"/"t" left from "\\n"/"\\t"
                       ("nryan@" next to "ryan@"), and look-alike typo pairs
* ``mail_servers``     DNS: can each domain receive email at all?

The rules are adapted from check-if-email-exists-python, a Python port of
Reacher's check-if-email-exists (MIT License, Copyright (c) 2026 Reacher).
The SMTP mailbox check is left out on purpose: it needs outbound port 25,
which most internet connections block.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections import defaultdict
from pathlib import Path

FREEMAIL = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "rocketmail.com", "hotmail.com",
    "outlook.com", "live.com", "msn.com", "aol.com", "icloud.com", "me.com", "mac.com",
    "mail.com", "protonmail.com", "proton.me",
})

# Template text, not someone's address.
_PLACEHOLDER_USERS = frozenset({
    "no", "noemail", "nomail", "none", "na", "n.a", "null", "nil", "unknown", "notavailable",
    "example", "sample", "test", "testing", "dummy", "fake", "anything", "something",
    "youremail", "your.email", "yourmail", "yourname", "your.name", "you", "someone", "somebody",
    "user", "username", "name", "firstname", "first.last", "firstname.lastname", "lastname",
    "john.doe", "johndoe", "jane.doe", "janedoe", "email.address", "xxx", "xxxx", "xxxxx",
    "asdf", "qwerty", "spam",
})
_PLACEHOLDER_USER_RE = re.compile(r"^(test\d+|x+|e\.?g\..*|example\d*|sample\d*)$")
# Words from the page's text, not usernames: "here@home.today", "or@outlook.com".
_FRAGMENT_USERS = frozenset({
    "here", "there", "from", "or", "and", "the", "to", "by", "at", "of", "with", "if", "when",
    "then", "our", "your", "this", "that", "these", "those", "is", "are", "was", "be", "for",
    "on", "in", "an", "them", "look", "both", "else",
})
# Lead-routing robots: 900617.lead.lag.100840964@leads.leadrouter.com
_SYSTEM_DOMAINS = ("leadrouter.com", "gname.com")
_DIGITS_USER = re.compile(r"^\d+$")
_YEAR_USER = re.compile(r"^(19|20)\d{2}$")
# "@media (max-width: 324px@768..." and "logo@2x.png" leftovers.
_CSS_SIZE = re.compile(r"^\d+(\.\d+)?(px|em|rem|vh|vw|pt|x)$")
# A machine-made id: admin1795140563152@, consumer+5be0b98e6634cb00@
_GENERATED_ID = re.compile(r"\d{12,}|[0-9a-f]{16,}")
# A US phone number inside the username: a2244740211@, jpr.7088605314@.
# Area code and exchange start with 2-9, so dates like 12191987 are left alone.
_PHONE_IN_USER = re.compile(r"(?<!\d)(?:(?:1[.-]?)?[2-9]\d{2}[.-]?)?[2-9]\d{2}[.-]?\d{4}(?!\d)")
# Shared role inboxes; used to decide which of "tinfo@"/"info@" is the slip.
_ROLE_USERS = frozenset({
    "info", "sales", "contact", "office", "admin", "support", "service", "services", "orders",
    "order", "help", "hello", "hi", "team", "jobs", "careers", "hr", "billing", "accounts",
    "accounting", "estimates", "estimating", "quotes", "quote", "bids", "marketing", "mail",
    "email", "inquiries", "enquiries", "customerservice", "projects", "parts", "dispatch",
    "scheduling", "warranty", "webmaster",
})


def junk_reason(email: str) -> str | None:
    """Why ``email`` is not a real address, or None if it passes."""
    local, _, domain = email.lower().partition("@")
    if not local or not domain:
        return "not a valid address"
    if local.endswith(".") or local.startswith(".") or ".." in local:
        return "not a valid address"
    if _DIGITS_USER.match(local) and (len(local) <= 2 or _YEAR_USER.match(local) or domain in FREEMAIL):
        return "just a number, not a username"
    if _CSS_SIZE.match(local):
        return "web page code, not an email"
    if any(domain == d or domain.endswith("." + d) for d in _SYSTEM_DOMAINS):
        return "automatic system address"
    if local in _PLACEHOLDER_USERS or _PLACEHOLDER_USER_RE.match(local):
        return "placeholder address"
    if local in _FRAGMENT_USERS:
        return "a word from the page text, not an email"
    if _PHONE_IN_USER.search(local):
        return "phone number, not an email"
    if domain in ("gmail.com", "googlemail.com"):
        user = local.split("+", 1)[0]
        if not re.fullmatch(r"[a-z0-9.]+", user) or not 6 <= len(user.replace(".", "")) <= 30:
            return "breaks Gmail's username rules"
    if _GENERATED_ID.search(local):
        return "generated id, not a person"
    return None


def _levenshtein(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def slip_pairs(emails: list[str]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Look across the whole list for scraping slips between addresses on the
    same domain. Returns (email -> removal reason, email -> notes)."""
    by_domain: dict[str, set[str]] = defaultdict(set)
    for e in set(emails):
        local, _, domain = e.partition("@")
        by_domain[domain].add(local)
    removed: dict[str, str] = {}
    notes: dict[str, list[str]] = defaultdict(list)

    for domain, locals_ in by_domain.items():
        # One character more at the start: "x" + "abc" next to "abc".
        for longer in sorted(locals_):
            shorter = longer[1:]
            if len(longer) <= 3 or shorter not in locals_:
                continue
            long_e, short_e = f"{longer}@{domain}", f"{shorter}@{domain}"
            if longer[0] not in ("n", "t"):
                if shorter in _ROLE_USERS or re.match(r"^[a-z]\.", shorter):
                    # "hello"/"mhello", "b.wilson"/"wb.wilson": both look real,
                    # so flag them and let a person choose.
                    notes[long_e].append(f"this or {short_e} is probably a scraping slip")
                    notes[short_e].append(f"this or {long_e} is probably a scraping slip")
                else:
                    # "info"/"nfo", "sunbeltcredit"/"unbeltcredit": first letter lost.
                    removed[short_e] = f"first letter missing ({long_e} is in the list)"
            elif shorter in _ROLE_USERS or len(shorter) >= 8 or any(c.isdigit() for c in shorter):
                # "tinfo"/"info": a stray "t" or "n" left from "\t" or "\n".
                removed[long_e] = f"stray leading '{longer[0]}' ({short_e} is in the list)"
            else:
                # "nettie"/"ettie": could be a name either way.
                notes[long_e].append(f"this or {short_e} is probably a scraping slip")
                notes[short_e].append(f"this or {long_e} is probably a scraping slip")

        # Look-alike pairs one letter apart: flag both, keep both.
        live = sorted(l for l in locals_ if f"{l}@{domain}" not in removed)
        by_len: dict[int, list[str]] = defaultdict(list)
        for l in live:
            by_len[len(l)].append(l)
        for length, group in by_len.items():
            if length < 6:
                continue
            for i, a in enumerate(group):
                for b in group[i + 1:] + by_len.get(length + 1, []):
                    if (a[0] == b[0] and _levenshtein(a, b) == 1
                            and re.sub(r"\d", "", a) != re.sub(r"\d", "", b)):
                        notes[f"{a}@{domain}"].append(f"possible typo of {b}@{domain}")
                        notes[f"{b}@{domain}"].append(f"possible typo of {a}@{domain}")
    return removed, dict(notes)


# --------------------------------------------------------------------------- #
# DNS: can the domain receive email?
#
# Answers:  "ok"       has a mail server (MX record)
#           "no-mx"    has a website but no mail-server record; mail may still
#                      be delivered there, so the address is kept as low confidence
#           "none"     the domain doesn't exist, or says it takes no mail
#           None       no answer (timeouts): the address is kept
#
# Public resolvers are used on purpose: a home router's DNS was seen answering
# "no such domain" for comcast.net.
PUBLIC_DNS = ["8.8.8.8", "1.1.1.1", "8.8.4.4", "1.0.0.1"]
CACHE_DAYS = 30
DEFAULT_CACHE = Path(__file__).resolve().parent.parent / ".mail_server_cache.json"


def _lookup(domains: list[str], concurrency: int, timeout: float) -> dict[str, str | None]:
    import dns.asyncresolver
    import dns.exception
    import dns.resolver

    async def run() -> dict[str, str | None]:
        resolver = dns.asyncresolver.Resolver(configure=False)
        resolver.nameservers = PUBLIC_DNS
        resolver.lifetime = timeout
        gate = asyncio.Semaphore(concurrency)

        async def one(domain: str) -> tuple[str, str | None]:
            async with gate:
                try:
                    answer = await resolver.resolve(domain, "MX")
                    hosts = [str(r.exchange) for r in answer]
                    return domain, "ok" if hosts and not all(h == "." for h in hosts) else "none"
                except dns.resolver.NXDOMAIN:
                    return domain, "none"
                except dns.resolver.NoAnswer:
                    pass
                except dns.exception.DNSException:
                    return domain, None
                for rtype in ("A", "AAAA"):
                    try:
                        await resolver.resolve(domain, rtype)
                        return domain, "no-mx"
                    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
                        continue
                    except dns.exception.DNSException:
                        return domain, None
                return domain, "none"

        return dict(await asyncio.gather(*(one(d) for d in domains)))

    return asyncio.run(run())


def mail_servers(domains, cache_file: Path | str | None = DEFAULT_CACHE,
                 concurrency: int = 10, timeout: float = 8.0) -> dict[str, str | None]:
    """Look up each domain once (answers are cached for CACHE_DAYS days)."""
    domains = sorted({d.lower() for d in domains if d})
    cache: dict[str, list] = {}
    path = Path(cache_file) if cache_file else None
    if path and path.is_file():
        try:
            cache = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
    now = time.time()
    fresh = {d: v[0] for d, v in cache.items() if now - v[1] < CACHE_DAYS * 86400}
    todo = [d for d in domains if d not in fresh and d not in FREEMAIL]
    found: dict[str, str | None] = {}
    if todo:
        found = _lookup(todo, concurrency, timeout)
        retry = [d for d, v in found.items() if v is None]
        if retry:  # timeouts: once more, slower
            found.update(_lookup(retry, max(1, concurrency // 2), timeout * 1.5))
        if path:
            for d, v in found.items():
                if v is not None:  # don't remember "no answer"
                    cache[d] = [v, now]
            try:
                path.write_text(json.dumps(cache), encoding="utf-8")
            except OSError:
                pass
    out = {}
    for d in domains:
        out[d] = "ok" if d in FREEMAIL else fresh.get(d, found.get(d))
    return out
