import time                                                  # for cache expiry times
import re                                                    # to tidy up claim text for the cache
from flask import Flask, render_template, request, jsonify   # Flask tools
from werkzeug.middleware.proxy_fix import ProxyFix           # reads the real visitor IP behind Render's proxy
from flask_limiter import Limiter                            # limits requests
from flask_limiter.util import get_remote_address            # identifies a visitor by IP
from search_tools import google_search, fact_check_search    # our search functions
from verdict import get_verdict                              # our AI function
from news_feed import get_country_news, COUNTRY_EDITIONS     # country RSS headlines (no Serper/query)
from link_tools import looks_like_url, get_page_text         # link support

app = Flask(__name__)                                        # create the web app
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)               # trust one proxy layer for visitor IPs
limiter = Limiter(get_remote_address, app=app)               # rate limiter (limits are set per route below)

CACHE = {}                                                   # saved answers: {claim: (time saved, result)}
CACHE_SECONDS = 24 * 60 * 60                                 # keep an answer for 24 hours
MAX_CACHE = 500                                              # never store more than 500 answers

COUNTRY_HEADERS = (
    "CF-IPCountry",
    "X-Country-Code",
    "X-Vercel-IP-Country",
    "CloudFront-Viewer-Country",
)
SUPPORTED_COUNTRIES = set(COUNTRY_EDITIONS.keys())


def detect_country() -> str:
    explicit = (request.args.get("country") or "").strip().upper()
    if explicit in SUPPORTED_COUNTRIES:
        return explicit

    for header in COUNTRY_HEADERS:
        val = (request.headers.get(header) or "").strip().upper()
        if val in SUPPORTED_COUNTRIES:
            return val

    return "IN"


def cache_key(claim):
    return re.sub(r"\s+", " ", claim.lower()).strip()        # lowercase + collapse spaces so tiny differences match


@app.route("/")                                              # home page
def home():
    country = detect_country()
    headlines = get_country_news(country)
    return render_template(
        "index.html",
        headlines=headlines,
        selected_country=country,
    )


@app.route("/api/news")                                       # country headlines endpoint (no limit)
def api_news():
    country = detect_country()
    articles = get_country_news(country)
    return jsonify({
        "country": country,
        "count": len(articles),
        "articles": articles,
    })


@app.errorhandler(429)                                       # shown when any limit is hit
def too_many(e):
    return jsonify(error="Usage limit reached. Please wait a bit and try again later."), 429


@app.route("/api/check", methods=["POST"])                   # the endpoint our JavaScript calls
@limiter.limit("6 per minute")                               # per visitor: max 6 checks a minute
@limiter.limit("30 per day")                                 # per visitor: max 30 checks a day
@limiter.limit("100 per day", key_func=lambda: "global")     # whole site: max 100 checks a day (protects Serper credits)
def check():
    body = request.get_json(silent=True) or {}               # read JSON from the browser
    claim = (body.get("claim") or "").strip()                # get the claim text
    if len(claim) < 10:                                      # too short
        return jsonify(error="Please enter at least 10 characters."), 400
    if len(claim) > 2000:                                    # too long
        return jsonify(error="Please keep it under 2000 characters."), 400

    extra = {}                                               # extra info to show when a link was checked
    if looks_like_url(claim):                                # the user pasted a link
        try:
            page = get_page_text(claim)                      # open the page and read its text
        except ValueError as e:
            return jsonify(error=str(e)), 400                # friendly message for the user
        extra = {"checked_title": page["title"], "source_url": claim}
        claim = page["text"]                                 # from here on we check the page's text
        if len(claim) < 40:                                  # nothing useful found (paywall, JavaScript page)
            return jsonify(error="I couldn't read enough text from that page. Try pasting the headline instead."), 400

    key = cache_key(claim)                                   # tidy version of the claim
    hit = CACHE.get(key)                                     # did we already answer this?
    if hit and time.time() - hit[0] < CACHE_SECONDS:         # yes, and it is still fresh
        return jsonify({**hit[1], **extra})                  # reuse it: no Serper or Gemini credit used

    evidence = []                                            # all evidence goes in this list
    try:
        for r in fact_check_search(claim):                   # fact-checks first (skipped without a key)
            evidence.append({**r, "kind": "fact-check"})
    except Exception as e:
        print("Fact-check lookup failed:", e)                # log it, keep going
    try:
        for r in google_search(claim):                       # Google results via Serper
            evidence.append({**r, "kind": "search"})
    except Exception as e:
        print("Search failed:", e)                           # check the terminal if results are empty

    if not evidence:                                         # nothing found = honest "don't know" (not cached)
        return jsonify({"verdict": "UNVERIFIED", "confidence": "LOW", "sources": [], "sources_conflict": False,
                        "explanation": "I could not find any sources about this claim, so I can't assess it. "
                                       "That does not mean it is false; it may be very new or very local.",
                        **extra})
    try:
        result = get_verdict(claim, evidence)                # AI verdict
    except Exception as e:
        print("Verdict failed:", e)                          # the real error shows in the terminal
        return jsonify(error="The AI service is busy or unavailable. Please try again soon."), 503

    if len(CACHE) >= MAX_CACHE:                              # cache full?
        CACHE.pop(next(iter(CACHE)))                         # remove the oldest saved answer
    CACHE[key] = (time.time(), result)                       # save this answer for next time
    return jsonify({**result, **extra})                      # send the answer (plus link info if any)


if __name__ == "__main__":
    app.run(debug=True)                                      # local testing only