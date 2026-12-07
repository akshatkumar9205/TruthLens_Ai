import requests                                 # library for calling other websites' APIs
import config                                   # our keys from config.py

SERPER_URL = "https://google.serper.dev/search"
FACTCHECK_URL = "https://factchecktools.googleapis.com/v1alpha1/claims:search"
TAVILY_URL = "https://api.tavily.com/search"
FIRECRAWL_SEARCH_URL = "https://api.firecrawl.dev/v1/search"
BRIGHTDATA_SERP_URL = "https://api.brightdata.com/request"


def _normalize(title, url, snippet, date=""):
    return {
        "title": (title or "").strip(),
        "url": (url or "").strip(),
        "snippet": (snippet or "").strip()[:300],
        "date": (date or "").strip(),
    }


def _search_tavily(query, max_results=6):
    if not config.TAVILY_API_KEY:
        raise RuntimeError("TAVILY_API_KEY is missing")
    payload = {
        "api_key": config.TAVILY_API_KEY,
        "query": query[:250],
        "max_results": max_results,
        "search_depth": "basic",
    }
    resp = requests.post(TAVILY_URL, json=payload, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    return [
        _normalize(
            item.get("title"),
            item.get("url"),
            item.get("content"),
            item.get("published_date", ""),
        )
        for item in data.get("results", [])[:max_results]
    ]


def _search_firecrawl(query, max_results=6):
    if not config.FIRECRAWL_API_KEY:
        raise RuntimeError("FIRECRAWL_API_KEY is missing")
    headers = {
        "Authorization": f"Bearer {config.FIRECRAWL_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "query": query[:250],
        "limit": max_results,
    }
    resp = requests.post(FIRECRAWL_SEARCH_URL, headers=headers, json=payload, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    items = data.get("data", [])
    if isinstance(items, dict):
        items = items.get("web", [])
    return [
        _normalize(
            item.get("title"),
            item.get("url"),
            item.get("description") or item.get("snippet") or item.get("markdown", ""),
            item.get("publishedDate", ""),
        )
        for item in items[:max_results]
    ]


def _search_brightdata(query, max_results=6):
    if not config.BRIGHTDATA_API_KEY:
        raise RuntimeError("BRIGHTDATA_API_KEY is missing")
    headers = {
        "Authorization": f"Bearer {config.BRIGHTDATA_API_KEY}",
        "Content-Type": "application/json",
    }
    search_url = f"https://www.google.com/search?q={requests.utils.quote(query[:250])}&num={max_results}&brd_json=1"
    payload = {
        "zone": "serp_api1",
        "url": search_url,
        "format": "json",
    }
    resp = requests.post(BRIGHTDATA_SERP_URL, headers=headers, json=payload, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    organic = data.get("organic") or []
    return [
        _normalize(
            item.get("title"),
            item.get("link") or item.get("url"),
            item.get("description") or item.get("snippet"),
            item.get("date", ""),
        )
        for item in organic[:max_results]
    ]


def _search_serper(query, max_results=6):
    if not config.SERPER_API_KEY:
        raise RuntimeError("SERPER_API_KEY is missing in .env")
    headers = {
        "X-API-KEY": config.SERPER_API_KEY,
        "Content-Type": "application/json",
    }
    payload = {"q": query[:250], "num": max_results}
    resp = requests.post(SERPER_URL, headers=headers, json=payload, timeout=15)
    resp.raise_for_status()
    return [
        _normalize(
            item.get("title"),
            item.get("link"),
            item.get("snippet"),
            item.get("date", ""),
        )
        for item in resp.json().get("organic", [])[:max_results]
    ]


PROVIDERS = [
    ("tavily", _search_tavily),
    ("firecrawl", _search_firecrawl),
    ("brightdata", _search_brightdata),
    ("serper", _search_serper),
]


def google_search(claim, max_results=6):
    """Search across configured providers with automatic fallback."""
    last_error = None
    for name, fn in PROVIDERS:
        try:
            results = fn(claim, max_results=max_results)
            if results:
                print(f"[SEARCH] Using {name}", flush=True)
                return results
        except Exception as e:
            last_error = e
            print(f"Search provider '{name}' failed, trying next:", e, flush=True)

    if last_error:
        raise RuntimeError(f"All search providers failed. Last error: {last_error}")
    return []


def fact_check_search(claim, max_results=5):
    """Find fact-checks that already exist for this claim (optional)."""
    if not config.FACTCHECK_API_KEY:
        return []
    params = {
        "query": claim[:200],
        "key": config.FACTCHECK_API_KEY,
        "pageSize": max_results,
        "languageCode": "en",
    }
    resp = requests.get(FACTCHECK_URL, params=params, timeout=15)
    resp.raise_for_status()
    results = []
    for c in resp.json().get("claims", []):
        for review in c.get("claimReview", []):
            publisher = review.get("publisher", {}).get("name", "unknown")
            rating = review.get("textualRating", "")
            results.append(
                _normalize(
                    review.get("title") or c.get("text", ""),
                    review.get("url", ""),
                    f'Claim: {c.get("text", "")} | Rated by {publisher}: {rating}',
                    review.get("reviewDate", ""),
                )
            )
    return results[:max_results]