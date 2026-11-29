import requests                             # library for calling other websites' APIs
import config                               # our keys from config.py

SERPER_URL = "https://google.serper.dev/search"                                # Serper's address
FACTCHECK_URL = "https://factchecktools.googleapis.com/v1alpha1/claims:search" # Fact Check address

def google_search(claim, max_results=6):
    """Ask Google (via Serper) for pages about the claim."""
    if not config.SERPER_API_KEY:                                  # stop early if the key is missing
        raise RuntimeError("SERPER_API_KEY is missing in .env")
    headers = {"X-API-KEY": config.SERPER_API_KEY,                 # proves who we are
               "Content-Type": "application/json"}                 # we are sending JSON
    payload = {"q": claim[:250], "num": max_results}               # q = search text, trimmed to 250 chars
    resp = requests.post(SERPER_URL, headers=headers, json=payload, timeout=15)  # send request, wait max 15s
    resp.raise_for_status()                                        # turn HTTP errors into Python errors
    results = []                                                   # cleaned-up results go here
    for item in resp.json().get("organic", [])[:max_results]:      # "organic" = normal Google results
        results.append({
            "title": item.get("title", ""),                        # page title
            "url": item.get("link", ""),                           # page address
            "snippet": item.get("snippet", "")[:300],              # short preview text
            "date": item.get("date", ""),                          # publish date if shown
        })
    return results

def fact_check_search(claim, max_results=5):
    """Find fact-checks that already exist for this claim (optional)."""
    if not config.FACTCHECK_API_KEY:                               # no key = skip quietly
        return []
    params = {"query": claim[:200], "key": config.FACTCHECK_API_KEY,
              "pageSize": max_results, "languageCode": "en"}
    resp = requests.get(FACTCHECK_URL, params=params, timeout=15)
    resp.raise_for_status()
    results = []
    for c in resp.json().get("claims", []):                        # each claim someone checked
        for review in c.get("claimReview", []):                    # each fact-checker's review
            publisher = review.get("publisher", {}).get("name", "unknown")
            rating = review.get("textualRating", "")               # e.g. "False"
            results.append({
                "title": review.get("title") or c.get("text", ""),
                "url": review.get("url", ""),
                "snippet": f'Claim: {c.get("text", "")} | Rated by {publisher}: {rating}',
                "date": review.get("reviewDate", ""),
            })
    return results[:max_results]
