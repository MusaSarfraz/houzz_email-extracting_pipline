"""Find a business's social media profiles in pages that were already downloaded.

No extra requests: the email finder hands every page it fetched to
``extract_socials``; ``pick_socials`` then chooses one profile per platform for
the whole site.

Only profile links count. Share buttons, single posts and videos, login,
privacy and help pages are skipped, and so are the accounts of website
builders and themes (Wix, Squarespace, GoDaddy, WordPress, ...), which sit in
the footer of many small-business sites.

Links are read from ``<a href>`` and also from the rest of the page code
(schema.org ``sameAs`` lists, scripts, data attributes), because many sites put
their social icons in JavaScript or JSON.
"""
from __future__ import annotations

import html as _html
import re
from collections import Counter
from urllib.parse import parse_qs, unquote, urlsplit

SOCIAL_FIELDS = ("facebook", "instagram", "linkedin", "twitter", "youtube", "tiktok")

# Any URL on a social host, as it appears in markup. JSON escapes "/" as "\/".
_URL_RE = re.compile(
    r"""(?:https?:)?(?:\\?/\\?/)(?:[a-z0-9-]+\.)*"""
    r"""(?:facebook\.com|fb\.com|fb\.me|instagram\.com|instagr\.am|linkedin\.com|"""
    r"""twitter\.com|x\.com|youtube\.com|tiktok\.com)"""
    r"""(?:\\?/[^\s"'<>()\[\]{},|^`]*)?""",
    re.I,
)

_HOSTS = {
    "facebook.com": "facebook", "fb.com": "facebook", "fb.me": "facebook",
    "instagram.com": "instagram", "instagr.am": "instagram",
    "linkedin.com": "linkedin",
    "twitter.com": "twitter", "x.com": "twitter",
    "youtube.com": "youtube",
    "tiktok.com": "tiktok",
}

# Accounts that belong to website builders, themes, hosts, marketing vendors,
# directories or the platforms themselves, never to the business.
VENDOR_HANDLES = {
    # builders and hosts
    "wix", "wixcom", "wixofficial", "squarespace", "godaddy", "godaddyofficial",
    "wordpress", "wordpressdotcom", "wordpresscom", "wpengine", "weebly", "shopify",
    "webflow", "duda", "dudamobile", "jimdo", "strikingly", "yola", "site123",
    "homestead", "webdotcom", "webcom", "networksolutions", "bluehost", "hostgator",
    "siteground", "dreamhost", "ionos", "1and1", "namecheap", "hostinger", "vistaprint",
    "carrd", "zyro", "googlesites", "blogger", "tumblr", "hubspot", "mailchimp",
    "constantcontact", "yext", "hibu", "hibuusa", "thryv", "thryvinc", "scorpion",
    "scorpionnet", "localiq", "yodle", "dexmedia", "reachlocal", "birdeye", "podium",
    "boostability", "webstarts", "sitebuilder", "websitebuilder", "gator", "zoho",
    "cloudflare", "netlify", "vercel", "github",
    # themes and page builders
    "elementor", "divi", "elegantthemes", "themeforest", "envato", "envatomarket",
    "themeisle", "themefusion", "avada", "qodeinteractive", "mikadothemes",
    "themepunch", "wpbakery", "visualcomposer", "yithemes", "rockettheme", "wpastra",
    "astra", "generatepress", "oceanwp", "kadencewp", "uxthemes", "brizy",
    "beaverbuilder", "thrivethemes", "studiopress", "colorlib", "templatemonster",
    "w3layouts", "themeum", "themegrill", "anpsthemes", "bold_themes", "boldthemes",
    "pixelgrade", "cmsmasters", "themerex", "ancorathemes", "axiomthemes",
    "themetrex", "stylemix", "stylemixthemes", "fuelthemes", "thembay", "wpzoom",
    "athemes", "mythemeshop", "themify", "themifyme", "woocommerce", "woothemes",
    "jetpack", "automattic", "yoast", "wpforms", "gravityforms", "smashballoon",
    "ninjaforms", "monsterinsights",
    # directories and lead sites
    "houzz", "homeadvisor", "angi", "angieslist", "angihomeservices", "thumbtack",
    "bbb", "betterbusinessbureau", "porch", "nextdoor", "yelp", "google",
    "googlemybusiness", "buildzoom", "guildquality", "networx", "bark", "fixr",
    # the platforms' own accounts
    "facebook", "facebookapp", "meta", "instagram", "linkedin", "twitter", "x",
    "youtube", "tiktok", "tiktok_us", "tiktokus",
    # placeholders left in templates
    "username", "yourusername", "youruser", "yourname", "yourpage", "yourpagename",
    "yourcompany", "yourbusiness", "yourchannel", "yourhandle", "yourprofile",
    "your_username", "your-page", "page", "pages", "profile", "account", "user",
    "example", "examplepage", "company", "companyname", "mycompany", "test",
    "handle", "home", "index", "null", "undefined", "none", "share", "sharer",
}

# First path parts that are never a profile.
_FB_RESERVED = {
    "sharer", "sharer.php", "share", "share.php", "dialog", "plugins", "tr", "login",
    "login.php", "logout.php", "privacy", "policies", "policy.php", "policy", "help",
    "legal", "terms", "terms.php", "about", "watch", "events", "event", "photo",
    "photo.php", "photos", "video", "video.php", "videos", "story.php", "permalink.php",
    "hashtag", "search", "home.php", "settings", "marketplace", "gaming", "groups",
    "l.php", "flx", "ads", "business", "media", "notes", "places", "public", "recover",
    "reg", "r.php", "campaign", "careers", "fundraisers", "bookmarks", "messages",
    "notifications", "friends", "live", "stories", "reel", "reels", "posts", "watch.php",
    "pg", "places", "maps", "offers", "jobs", "developers", "dyi", "connect", "cookie",
    "cookies", "pages_reaction_units", "ajax", "react", "v2.0", "v3.0", "2008",
    "fbml", "signup", "checkpoint", "unsupportedbrowser", "mobile", "apps", "badges",
    "brandresources", "communitystandards", "safety", "lite", "help.php", "rsrc.php",
    "images", "static", "common", "favicon.ico", "robots.txt", "watchparty",
}
# Second path parts that are tabs of a profile, not separate content.
_FB_TABS = {"", "about", "reviews", "community", "timeline", "info", "services",
            "page_internal", "about_profile_transparency", "mentions", "followers",
            "likes", "shop", "menu", "events", "photos", "videos"}
_IG_RESERVED = {
    "p", "reel", "reels", "tv", "stories", "explore", "accounts", "about", "developer",
    "developers", "legal", "direct", "share", "web", "embed.js", "privacy", "oauth",
    "static", "s", "challenge", "emails", "session", "press", "api", "graphql",
    "ar", "lite", "download", "terms", "directory", "topics", "locations", "invites",
}
_IG_TABS = {"", "reels", "tagged", "guides", "igtv", "channel"}
_LI_KINDS = {"company", "in", "school", "showcase"}
_TW_RESERVED = {
    "share", "intent", "home", "hashtag", "search", "i", "login", "signup", "privacy",
    "tos", "settings", "explore", "notifications", "messages", "compose", "widgets.js",
    "widgets", "about", "account", "logout", "oauth", "download", "jobs", "help",
    "en", "rules", "lists", "communities", "who_to_follow", "intent.php", "statuses",
}
_TW_TABS = {"", "with_replies", "media", "likes", "highlights", "articles"}
_YT_RESERVED = {
    "watch", "embed", "shorts", "playlist", "results", "feed", "live", "redirect",
    "account", "t", "about", "premium", "kids", "music", "gaming", "iframe_api", "s",
    "yts", "v", "attribution_link", "signin", "logout", "hashtag", "post",
    "howyoutubeworks", "creators", "ads", "player_api", "subscription_center",
    "user", "channel", "c", "favicon.ico", "sw.js", "img", "api", "oembed", "get_video_info",
}
_YT_TABS = {"", "videos", "featured", "about", "shorts", "streams", "playlists",
            "community", "channels", "live", "posts"}
_TT_TABS = {""}

_FB_HANDLE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-_]{1,79}$")
_IG_HANDLE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_TW_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_TT_HANDLE = re.compile(r"^[A-Za-z0-9._]{2,24}$")
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-_%]{0,99}$")
_YT_CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{20,24}$")


def _vendor(handle: str) -> bool:
    h = handle.lower().strip("@")
    return h in VENDOR_HANDLES or h.replace(".", "").replace("_", "").replace("-", "") in VENDOR_HANDLES


def _platform_of_host(host: str) -> tuple[str, str] | tuple[None, None]:
    host = (host or "").lower()
    for h, p in _HOSTS.items():
        if host == h or host.endswith("." + h):
            return p, h
    return None, None


def _parts(path: str) -> list[str]:
    return [unquote(p) for p in path.split("/") if p != ""]


def normalize(url: str) -> tuple[str, str] | None:
    """Return ``(platform, canonical profile URL)``, or None when the link is not
    a business profile (share button, post, video, login page, vendor account...)."""
    raw = _html.unescape((url or "").strip()).replace("\\/", "/")
    raw = re.split(r"[\"'<>\s\\]", raw)[0]     # cut at an escaped quote or tag
    if raw.startswith("//"):
        raw = "https:" + raw
    if not raw.lower().startswith(("http://", "https://")):
        raw = "https://" + raw.lstrip("/")
    try:
        sp = urlsplit(raw)
    except ValueError:
        return None
    host = (sp.hostname or "").lower()
    platform, base = _platform_of_host(host)
    if platform is None:
        return None
    sub = host[: -len(base)].rstrip(".")
    path = sp.path.rstrip("/")
    parts = _parts(path)
    query = parse_qs(sp.query)

    if platform == "facebook":
        if sub not in ("", "www", "m", "web", "mbasic", "touch", "business") \
                and not re.fullmatch(r"[a-z]{2}(?:-[a-z]{2})?", sub):
            return None              # developers., l., connect., static. ...
        if base == "fb.me":
            if len(parts) != 1 or not _FB_HANDLE.match(parts[0]) or _vendor(parts[0]):
                return None
            return platform, f"https://www.facebook.com/{parts[0]}"
        if not parts:
            return None
        first = parts[0].lower()
        if first == "profile.php":
            pid = (query.get("id") or [""])[0]
            return (platform, f"https://www.facebook.com/profile.php?id={pid}") if pid.isdigit() else None
        if first in ("pages", "people") and len(parts) >= 3 and parts[-1].isdigit():
            if len(parts) > 3 or parts[1].lower() in ("category", "create"):
                return None
            return platform, f"https://www.facebook.com/{first}/{parts[1]}/{parts[2]}"
        if first == "pg" and len(parts) >= 2:
            parts = parts[1:]
            first = parts[0].lower()
        if first in _FB_RESERVED or not _FB_HANDLE.match(parts[0]) or _vendor(parts[0]):
            return None
        if len(parts) > 2 or (len(parts) == 2 and parts[1].lower() not in _FB_TABS):
            return None              # /Page/posts/123, /Page/videos/456 ...
        if first.endswith(".php") or first.endswith(".html"):
            return None
        return platform, f"https://www.facebook.com/{parts[0]}"

    if platform == "instagram":
        if sub not in ("", "www", "m"):
            return None
        if not parts or len(parts) > 2:
            return None
        if parts[0].lower() in _IG_RESERVED or not _IG_HANDLE.match(parts[0]) or _vendor(parts[0]):
            return None
        if len(parts) == 2 and parts[1].lower() not in _IG_TABS:
            return None
        return platform, f"https://www.instagram.com/{parts[0].lower()}"

    if platform == "linkedin":
        if sub and sub != "www" and not re.fullmatch(r"[a-z]{2}", sub):
            return None
        if len(parts) < 2 or parts[0].lower() not in _LI_KINDS:
            return None
        kind, slug = parts[0].lower(), parts[1]
        if not _SLUG.match(slug) or _vendor(slug):
            return None
        if kind == "in" and len(parts) > 2:
            return None              # /in/name/recent-activity/...
        if len(parts) > 2 and parts[2].lower() in ("posts", "jobs", "life") and len(parts) > 3:
            return None
        return platform, f"https://www.linkedin.com/{kind}/{slug}"

    if platform == "twitter":
        if sub not in ("", "www", "mobile", "m"):
            return None
        if parts and parts[0].lower() == "intent" and len(parts) >= 2 \
                and parts[1].lower() in ("follow", "user"):
            name = (query.get("screen_name") or [""])[0]
            if _TW_HANDLE.match(name) and not _vendor(name):
                return platform, f"https://x.com/{name}"
            return None
        if not parts or len(parts) > 2:
            return None
        handle = parts[0].lstrip("@")
        if handle.lower() in _TW_RESERVED or not _TW_HANDLE.match(handle) or _vendor(handle):
            return None
        if len(parts) == 2 and parts[1].lower() not in _TW_TABS:
            return None              # /name/status/123
        return platform, f"https://x.com/{handle}"

    if platform == "youtube":
        if sub not in ("", "www", "m"):
            return None
        if not parts:
            return None
        first = parts[0]
        low = first.lower()
        if first.startswith("@"):
            handle, rest = first[1:], parts[1:]
            if not _SLUG.match(handle) or _vendor(handle):
                return None
            canon = f"https://www.youtube.com/@{handle}"
        elif low == "channel" and len(parts) >= 2:
            if not _YT_CHANNEL_ID.match(parts[1]):
                return None
            rest = parts[2:]
            canon = f"https://www.youtube.com/channel/{parts[1]}"
        elif low in ("c", "user") and len(parts) >= 2:
            if not _SLUG.match(parts[1]) or _vendor(parts[1]):
                return None
            rest = parts[2:]
            canon = f"https://www.youtube.com/{low}/{parts[1]}"
        else:
            if low in _YT_RESERVED or not _SLUG.match(first) or _vendor(first) or "." in first:
                return None
            rest = parts[1:]
            canon = f"https://www.youtube.com/{first}"
        if len(rest) > 1 or (rest and rest[0].lower() not in _YT_TABS):
            return None
        return platform, canon

    if platform == "tiktok":
        if sub not in ("", "www", "m"):
            return None
        if not parts or not parts[0].startswith("@") or len(parts) > 2:
            return None
        handle = parts[0][1:]
        if not _TT_HANDLE.match(handle) or _vendor(handle):
            return None
        if len(parts) == 2 and parts[1].lower() not in _TT_TABS:
            return None              # /@name/video/123
        return platform, f"https://www.tiktok.com/@{handle.lower()}"
    return None


def extract_socials(markup: str) -> dict[str, list[str]]:
    """All profile links on one page: ``{platform: [canonical url, ...]}``.

    Reads the whole page source, so links in ``<a href>``, schema.org
    ``sameAs``, scripts and data attributes are all found."""
    if not markup:
        return {}
    found: dict[str, list[str]] = {}
    keys: set[str] = set()
    text = markup.replace("\\u002F", "/").replace("\\u002f", "/").replace("&#x2F;", "/").replace("&#47;", "/")
    for m in _URL_RE.finditer(text):
        hit = normalize(m.group(0).rstrip(".;:!?'\"\\"))
        if hit:
            plat, url = hit
            if url.lower() not in keys:          # same profile, different capitals
                keys.add(url.lower())
                found.setdefault(plat, []).append(url)
    return found


def handle_of(url: str) -> str:
    """The name part of a canonical profile URL ("" for numeric ids)."""
    sp = urlsplit(url)
    parts = _parts(sp.path)
    if not parts or parts[0] in ("profile.php", "channel"):
        return ""
    if parts[0] in ("pages", "people", "company", "in", "school", "showcase", "c", "user") and len(parts) > 1:
        return parts[1]
    return parts[0].lstrip("@")


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


_GENERIC = re.compile(r"(?:llc|inc|co|corp|company|the|and|ltd)$")


def site_name(site_url: str) -> str:
    """'acme-roofing' from https://www.acme-roofing.com/contact, squashed."""
    host = (urlsplit(site_url if "//" in site_url else "https://" + site_url).hostname or "").lower()
    host = host.removeprefix("www.")
    labels = host.split(".")
    if len(labels) >= 3 and len(labels[-2]) <= 3 and len(labels[-1]) == 2:
        label = labels[-3]          # acme.co.uk
    else:
        label = labels[-2] if len(labels) >= 2 else labels[0]
    return _squash(label)


def _match_score(handle: str, name: str) -> int:
    h = _squash(handle)
    if not h or not name:
        return 0
    if h == name:
        return 3
    if len(name) >= 4 and len(h) >= 4 and (name in h or h in name):
        return 2
    hb, nb = _GENERIC.sub("", h), _GENERIC.sub("", name)
    if len(nb) >= 4 and len(hb) >= 4 and (nb in hb or hb in nb):
        return 1
    return 0


def pick_socials(pages: list[dict[str, list[str]]], site_url: str) -> dict[str, str]:
    """One profile per platform for a site, from each page's ``extract_socials``.
    ``pages[0]`` is the homepage (``{}`` if it couldn't be fetched).

    When a site links several accounts on one platform, the one whose handle
    matches the website's name wins; otherwise the one linked from the most
    pages (ties: the one seen first). A website that is itself a social profile
    (e.g. a Facebook page) is used for its own platform, and links on it are
    ignored: they belong to the platform, not the business.

    One link in a page's content is dropped when the site's own accounts sit in
    a footer: a profile that doesn't match the site's name, appears on a single
    page and isn't on the homepage, while another profile appears on 2+ pages,
    is someone else's (a press page linking an influencer, a featured post)."""
    out = {f: "" for f in SOCIAL_FIELDS}
    own = normalize(site_url) if site_url else None
    if own:
        out[own[0]] = own[1]
        return out
    try:
        site_host = urlsplit(site_url if "//" in site_url else "https://" + site_url).hostname
    except ValueError:
        site_host = None
    if site_url and _platform_of_host(site_host)[0]:
        return out                   # a social site we can't use (e.g. a post): skip its links
    name = site_name(site_url) if site_url else ""
    # Counted case-insensitively; the first spelling seen is the one written.
    counts: dict[str, Counter] = {f: Counter() for f in SOCIAL_FIELDS}
    first_seen: dict[str, dict[str, int]] = {f: {} for f in SOCIAL_FIELDS}
    spelling: dict[str, str] = {}
    order = 0
    for page in pages:
        for plat, urls in (page or {}).items():
            if plat not in counts:
                continue
            for key in dict.fromkeys(u.lower() for u in urls):
                counts[plat][key] += 1
                if key not in first_seen[plat]:
                    first_seen[plat][key] = order
                    order += 1
            for u in urls:
                spelling.setdefault(u.lower(), u)
    home = {u.lower() for urls in (pages[0] if pages else {}).values() for u in urls}
    footer = any(n >= 2 for c in counts.values() for n in c.values())
    for plat in SOCIAL_FIELDS:
        if not counts[plat]:
            continue
        best = max(counts[plat], key=lambda k: (
            _match_score(handle_of(k), name),
            counts[plat][k],
            "/in/" not in k,                 # a company page over a personal profile
            -first_seen[plat][k]))
        if (footer and counts[plat][best] == 1 and best not in home
                and not _match_score(handle_of(best), name)):
            continue                         # a one-off link in some page's content
        out[plat] = spelling[best]
    return out
