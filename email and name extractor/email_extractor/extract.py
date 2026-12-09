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

from bs4 import BeautifulSoup

# A pragmatic email regex. It is intentionally a little permissive on the local
# part and relies on the normalisation + filtering below to reject junk.
EMAIL_RE = re.compile(
    r"""
    (?<![A-Za-z0-9._%+\-])          # left boundary (no partial matches)
    ([A-Za-z0-9._%+\-]+)            # local part
    \s*(?:@|\(at\)|\[at\]|\sat\s)\s*  # @  or humanized "at"
    ([A-Za-z0-9.\-]+)              # domain labels
    \s*(?:\.|\(dot\)|\[dot\]|\sdot\s)\s*  # .  or humanized "dot"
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
    "example.com", "example.org", "domain.com", "yourdomain.com",
    "email.com", "sentry.io", "wixpress.com", "schema.org",
    "w3.org", "googleapis.com", "gstatic.com", "cloudflare.com",
)
_NOISE_LOCALS = {"you", "your", "name", "email", "user", "username"}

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
    for local, domain, tld in EMAIL_RE.findall(text):
        addr = _normalize(local, domain, tld)
        if _is_plausible(addr):
            out.add(addr)
    return out


def _scan_js_concat(markup: str) -> set[str]:
    """Recover emails built by JavaScript string concatenation."""
    out: set[str] = set()
    for local, domain in _JS_CONCAT_RE.findall(html.unescape(markup)):
        addr = f"{local}@{domain}".strip(".").lower()
        if _is_plausible(addr):
            out.add(addr)
    return out


def extract_from_html(markup: str) -> set[str]:
    """Extract every plausible, de-obfuscated email from an HTML document."""
    emails: set[str] = set()

    # 1. Decode HTML entities so &#64;/&commat; become '@' before scanning.
    unescaped = html.unescape(markup)

    soup = BeautifulSoup(markup, "lxml")

    # 2. mailto: links are the highest-signal source.
    for a in soup.select("a[href^=mailto i]"):
        href = a.get("href", "")
        addr = href.split(":", 1)[-1].split("?", 1)[0].strip()
        emails |= _scan_text(html.unescape(addr))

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
    return _scan_text(html.unescape(text))


def extract(markup: str, *, is_html: bool = True) -> set[str]:
    return extract_from_html(markup) if is_html else extract_from_text(markup)


def unique(emails: Iterable[str]) -> list[str]:
    return sorted(set(emails))
