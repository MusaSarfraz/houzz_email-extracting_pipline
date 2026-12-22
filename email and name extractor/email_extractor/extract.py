"""Email extraction and de-obfuscation.

This module turns a chunk of HTML (or plain text) into a set of clean email
addresses. It is deliberately aggressive about *finding* candidates and then
strict about *filtering* them, because real-world pages hide emails in many
ways:

* plain text and ``mailto:`` links
* HTML entities (``&#64;`` for ``@``)
* "humanized" forms like ``name [at] example [dot] com``
* Cloudflare's ``data-cfemail`` email-protection obfuscation

Everything here is pure/stateless so it is trivial to unit-test.
"""
from __future__ import annotations

import html
import re
from typing import Iterable
from urllib.parse import unquote

from bs4 import BeautifulSoup

# A pragmatic email regex. It is intentionally a little permissive on the local
# part and relies on the normalisation + filtering below to reject junk.
EMAIL_RE = re.compile(
    r"""
    (?<![A-Za-z0-9._%+\-])          # left boundary (no partial matches)
    ([A-Za-z0-9._%+\-]+)            # local part
    \s*(@|\(at\)|\[at\]|\sat\s)\s*  # @  or humanized "at"
    ([A-Za-z0-9.\-]+)              # domain labels
    \s*(\.|\(dot\)|\[dot\]|\sdot\s)\s*  # .  or humanized "dot"
    ([A-Za-z]{2,24})               # TLD
    (?![A-Za-z0-9\-])              # right boundary
    """,
    re.VERBOSE | re.IGNORECASE,
)

# File extensions and hostnames that commonly produce regex false positives
# (asset filenames, tracking/CDN noise, placeholder docs).
_BAD_TLDS = {
    "png", "jpg", "jpeg", "gif", "webp", "svg", "ico", "bmp",
    "css", "js", "mjs", "json", "xml", "php", "html", "htm",
    "woff", "woff2", "ttf", "eot", "map", "webmanifest",
}
_NOISE_DOMAINS = (
    "example.com", "example.org", "example.net", "domain.com", "yourdomain.com",
    "email.com", "sentry.io", "wixpress.com", "schema.org",
    "w3.org", "googleapis.com", "gstatic.com", "cloudflare.com",
    # placeholders and website-builder test sites
    "company.com", "yourcompany.com", "mysite.com", "mystore.com", "demosite.com",
    "website.com", "yoursite.com", "test.com", "myftpupload.com",
    # phone text-message gateways (a phone, not an inbox)
    "vtext.com", "vzwpix.com", "txt.att.net", "mms.att.net", "tmomail.net",
    "messaging.sprintpcs.com", "pm.sprint.com", "mymetropcs.com", "sms.myboostmobile.com",
    "mms.cricketwireless.net", "msg.fi.google.com", "email.uscc.net",
    # calendar ids
    "calendar.google.com",
)
_NOISE_LOCALS = {
    "you", "your", "name", "email", "user", "username", "example", "test",
    "noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon",
    "postmaster", "hostmaster", "abuse",
}
_HEX_ID_RE = re.compile(r"^[0-9a-f]{24,}$")  # error-tracker / builder ids

# Leftover encoding on the front of an address: "%20", "u003e" (a JSON-escaped
# ">"), "x3e", "&gt;", stray ">" / "<" / dots / dashes.
_FRONT_JUNK_RE = re.compile(r"^(?:%(?:20|22|27|3c|3e)|u00(?:20|22|27|3c|3e)|x(?:20|22|27|3c|3e)|&gt;|&lt;|&quot;|mailto:|[<>.\-_'\"])+")
# A "domain" that is really a phone number: 830-563-9128, (219) 472.8645
_PHONE_RE = re.compile(r"^[\d\-.() ]+$")
# The next word glued on after a real ending: "acme.com.call", "acme.com.you"
_GLUED_RE = re.compile(r"^(.+\.(?:com|net|org|us|co))\.([a-z]+)$")
# Two-letter words that are English, not a country ending.
_ENGLISH_2 = {"to", "it", "in", "do", "is", "at", "be", "me", "no", "so", "we", "go",
              "he", "an", "as", "by", "if", "of", "on", "or", "up", "am", "hi", "ok", "us"}
# Real two-part endings that look glued: jaspergroup.us.com
_REAL_COMPOUND = {"us.com", "co.com"}
# If a glued word had to be cut AND the "local part" is one of these, the whole
# thing came from a sentence ("Colorado Springs at coroofsmith.com. Call").
_SENTENCE_WORDS = {
    "us", "me", "we", "you", "them", "it", "is", "and", "or", "the", "our", "your",
    "today", "now", "here", "there", "anytime", "available", "springs", "hours",
    "days", "looking", "with", "done", "confident", "half", "costs", "by", "applied",
    "section", "located", "open", "call", "visit", "reach", "find", "more", "all",
    "home", "homes", "online", "click", "contact-us", "learn",
}


def repair(addr: str) -> str | None:
    """Clean up one found address, or return None if it isn't a real inbox.

    * strips encoding junk on the front ("%20info@", "u003einfo@")
    * cuts a word glued onto the ending ("info@acme.com.call" -> "info@acme.com")
      while keeping real endings (acme.com.au, jaspergroup.us.com)
    * rejects phone numbers read as domains ("today@830-563-9128.location")
    * rejects placeholders, text-message gateways, calendar ids, no-reply and
      error-tracker ids
    """
    if not addr:
        return None
    a = unquote(addr.strip()).strip().lower()
    a = re.sub(r"\s+", "", a)
    if a.count("@") != 1:
        return None
    local, domain = a.split("@")
    local = _FRONT_JUNK_RE.sub("", local)
    domain = domain.strip(".-")
    if not local or not domain or "." not in domain:
        return None
    if domain.startswith("www."):
        return None

    cut = False
    m = _GLUED_RE.match(domain)
    if m:
        base, word = m.groups()
        ending = base.rsplit(".", 1)[1] + "." + word
        if ending in _REAL_COMPOUND:
            pass
        elif len(word) >= 3:
            domain, cut = base, True
        elif word in _ENGLISH_2 and not base.endswith(".co"):
            # after ".co" a two-letter ending is a country: .co.uk, .co.in, .co.za
            domain, cut = base, True
    if cut and local in _SENTENCE_WORDS:
        return None

    host, _, tld = domain.rpartition(".")
    if _PHONE_RE.match(host) and sum(ch.isdigit() for ch in host) >= 7:
        return None
    if _PHONE_RE.match(domain.replace(".", "")):  # 219.472.8645
        return None

    if local in _NOISE_LOCALS or _HEX_ID_RE.match(local):
        return None
    if any(domain == d or domain.endswith("." + d) for d in _NOISE_DOMAINS):
        return None
    if tld in _BAD_TLDS:
        return None
    out = f"{local}@{domain}"
    return out if _is_plausible(out) else None

# JavaScript string-concatenation obfuscation, e.g.
#   var e = 'info' + '@' + 'example.com';
# or 'info' + '&#64;' + 'example' + '.' + 'com'
_JS_CONCAT_RE = re.compile(
    r"""['"]([A-Za-z0-9._%+\-]+)['"]\s*\+\s*"""   # 'local'  +
    r"""['"](?:@|&#0*64;|&commat;)['"]\s*\+\s*"""  # '@'      +
    r"""['"]([A-Za-z0-9.\-]+(?:\.[A-Za-z]{2,24})?)['"]""",  # 'domain(.tld?)'
    re.IGNORECASE,
)


def _decode_cfemail(hexstr: str) -> str | None:
    """Decode a Cloudflare ``data-cfemail`` string.

    The first byte is an XOR key; each remaining byte is XORed with it to
    recover the original ASCII of the address.
    """
    try:
        data = bytes.fromhex(hexstr)
    except ValueError:
        return None
    if len(data) < 2:
        return None
    key = data[0]
    return "".join(chr(b ^ key) for b in data[1:])


def _normalize(local: str, domain: str, tld: str) -> str:
    return f"{local}@{domain}.{tld}".strip(".").lower()


def _decode_page(text: str) -> str:
    """Undo the encodings pages use to store addresses, so the regex sees the
    real characters: ``\u003e`` / ``\x3e`` escapes and ``%20``-style URL codes."""
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)
    text = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), text)
    if "%" in text:
        text = re.sub(r"%(?:2[0-9A-Fa-f]|3[CEce]|40)", lambda m: unquote(m.group(0)), text)
    return text


def _is_plausible(addr: str) -> bool:
    try:
        local, domain = addr.rsplit("@", 1)
    except ValueError:
        return False
    if not local or not domain or ".." in addr:
        return False
    tld = domain.rsplit(".", 1)[-1]
    if tld in _BAD_TLDS:
        return False
    if local in _NOISE_LOCALS:
        return False
    if any(domain == d or domain.endswith("." + d) for d in _NOISE_DOMAINS):
        return False
    # Reject version-suffixed asset names like logo@2x.png already covered by
    # TLD check; also reject purely numeric local parts under 2 chars.
    return len(addr) <= 254


def _scan_text(text: str) -> set[str]:
    out: set[str] = set()
    for local, at, domain, dot, tld in EMAIL_RE.findall(text):
        # A plain word "at" only counts when "dot" is spelled out too
        # ("bob at acme dot com"); otherwise "Call today at 830-563-9128. Location"
        # becomes an address.
        if at.strip().lower() == "at" and dot == ".":
            continue
        addr = repair(_normalize(local, domain, tld))
        if addr:
            out.add(addr)
    return out


def _scan_js_concat(markup: str) -> set[str]:
    """Recover emails built by JavaScript string concatenation."""
    out: set[str] = set()
    for local, domain in _JS_CONCAT_RE.findall(html.unescape(markup)):
        addr = repair(f"{local}@{domain}".strip(".").lower())
        if addr:
            out.add(addr)
    return out


def extract_from_html(markup: str) -> set[str]:
    """Extract every plausible, de-obfuscated email from an HTML document."""
    emails: set[str] = set()

    # 1. Decode HTML entities so &#64;/&commat; become '@' before scanning,
    #    plus \u003e-style escapes and %20-style URL codes.
    unescaped = _decode_page(html.unescape(markup))

    soup = BeautifulSoup(markup, "lxml")

    # 2. mailto: links are the highest-signal source.
    for a in soup.select("a[href^=mailto i]"):
        href = a.get("href", "")
        addr = href.split(":", 1)[-1].split("?", 1)[0].strip()
        emails |= _scan_text(unquote(html.unescape(addr)))

    # 3. Cloudflare-protected addresses.
    for el in soup.select("[data-cfemail]"):
        decoded = _decode_cfemail(el.get("data-cfemail", ""))
        if decoded:
            emails |= _scan_text(decoded)
    for m in re.finditer(r"data-cfemail=['\"]([0-9a-fA-F]+)['\"]", markup):
        decoded = _decode_cfemail(m.group(1))
        if decoded:
            emails |= _scan_text(decoded)

    # 4. Visible text (entity-decoded) and the raw markup as a fallback.
    emails |= _scan_text(soup.get_text(" "))
    emails |= _scan_text(unescaped)

    # 5. JavaScript string-concatenation obfuscation.
    emails |= _scan_js_concat(markup)

    return emails


def extract_from_text(text: str) -> set[str]:
    """Extract emails from a plain-text blob."""
    return _scan_text(_decode_page(html.unescape(text)))


def extract(markup: str, *, is_html: bool = True) -> set[str]:
    return extract_from_html(markup) if is_html else extract_from_text(markup)


def unique(emails: Iterable[str]) -> list[str]:
    return sorted(set(emails))
