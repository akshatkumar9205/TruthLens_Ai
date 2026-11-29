import time
import urllib.request
from calendar import timegm
import feedparser

COUNTRY_EDITIONS = {
    "IN": ("en-IN", "IN", "IN:en"),
    "US": ("en-US", "US", "US:en"),
    "GB": ("en-GB", "GB", "GB:en"),
    "CA": ("en-CA", "CA", "CA:en"),
    "AU": ("en-AU", "AU", "AU:en"),
    "DE": ("de", "DE", "DE:de"),
    "JP": ("ja", "JP", "JP:ja"),
}

_CACHE = {}
CACHE_TTL_SECONDS = 300  # 15 minutes


def _fetch_rss_xml(url: str, timeout: int = 8) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; TruthLensBot/1.0)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _published_ts(entry) -> int:
    parsed_dt = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
    if parsed_dt:
        try:
            return int(timegm(parsed_dt))
        except Exception:
            pass
    return 0


def get_country_news(country_code: str = "IN") -> list[dict]:
    code = (country_code or "IN").upper()
    if code not in COUNTRY_EDITIONS:
        code = "IN"

    now = time.time()
    cached = _CACHE.get(code)
    if cached and (now - cached["ts"]) < CACHE_TTL_SECONDS:
        return cached["items"]

    hl, gl, ceid = COUNTRY_EDITIONS[code]
    url = f"https://news.google.com/rss?hl={hl}&gl={gl}&ceid={ceid}"

    try:
        raw_xml = _fetch_rss_xml(url)
        parsed = feedparser.parse(raw_xml)
    except Exception:
        return cached["items"] if cached else []

    raw_items = []
    for entry in parsed.entries:
        raw_title = entry.get("title", "")
        source_name = ""
        if getattr(entry, "source", None) and entry.source.get("title"):
            source_name = entry.source.get("title")
        elif " - " in raw_title:
            raw_title, source_name = raw_title.rsplit(" - ", 1)

        raw_items.append({
            "title": raw_title.strip(),
            "source": source_name.strip(),
            "link": entry.get("link", ""),
            "published": entry.get("published", ""),
            "_ts": _published_ts(entry),
        })

    # Newest first so dates stay in sequence
    raw_items.sort(key=lambda x: x["_ts"], reverse=True)

    items = [
        {
            "title": it["title"],
            "source": it["source"],
            "link": it["link"],
            "published": it["published"],
        }
        for it in raw_items
    ]

    _CACHE[code] = {"ts": now, "items": items}
    return items