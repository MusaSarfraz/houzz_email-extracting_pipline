"""Email validation: syntax plus optional DNS/MX checking.

Syntax validation is cheap and always on. MX validation is opt-in because it
makes network calls; results are cached per-domain so a crawl that finds 500
addresses at ``@acme.com`` only performs one DNS lookup.
"""
from __future__ import annotations

import re
from functools import lru_cache

# RFC-pragmatic syntax check (not full RFC 5322, but rejects real junk).
_SYNTAX_RE = re.compile(
    r"^(?=.{1,254}$)(?=.{1,64}@)"
    r"[A-Za-z0-9._%+\-]+"
    r"@[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)+$"
)


def is_valid_syntax(addr: str) -> bool:
    return bool(_SYNTAX_RE.match(addr))


@lru_cache(maxsize=4096)
def domain_has_mx(domain: str, timeout: float = 5.0) -> bool:
    """Return True if the domain publishes MX (or at least A) records.

    Requires ``dnspython``. If it is not installed we fail open (treat the
    domain as deliverable) so validation never silently drops real addresses.
    """
    try:
        import dns.resolver  # type: ignore
    except ImportError:
        return True

    resolver = dns.resolver.Resolver()
    resolver.timeout = timeout
    resolver.lifetime = timeout
    for rtype in ("MX", "A"):
        try:
            answers = resolver.resolve(domain, rtype)
            if answers:
                return True
        except Exception:
            continue
    return False


def validate(addr: str, *, check_mx: bool = False) -> bool:
    if not is_valid_syntax(addr):
        return False
    if check_mx:
        return domain_has_mx(addr.rsplit("@", 1)[-1])
    return True
