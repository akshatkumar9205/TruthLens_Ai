import os                                                    # to read environment variables like API keys
import time                                                  # for cache expiry times
import re                                                    # to tidy up claim text for the cache
from flask import Flask, render_template, request, jsonify, session, redirect   # Flask tools
from werkzeug.middleware.proxy_fix import ProxyFix           # reads the real visitor IP behind Render's proxy
from flask_limiter import Limiter                            # limits requests
from flask_limiter.util import get_remote_address            # identifies a visitor by IP
from google import genai                                     # Gemini SDK client
from google.genai import types                               # for sending image bytes safely
from search_tools import google_search, fact_check_search    # our search functions
from verdict import get_verdict                              # our AI function
from news_feed import get_country_news, COUNTRY_EDITIONS     # country RSS headlines (no Serper/query)
from link_tools import looks_like_url, get_page_text         # link support
from auth_routes import auth_bp, login_required              # login / signup / forgot password / captcha
from account_routes import account_bp, profile_for_template  # NEW: profile, history, reports, dashboard
from user_data import add_check                              # NEW: saves each check to the user's history

app = Flask(__name__)                                        # create the web app

secret = os.getenv("SECRET_KEY")                             # the real key comes from .env / Render settings
if not secret:                                               # no key set
    print("WARNING: SECRET_KEY is not set. Using a temporary key (logins reset on restart).")
    secret = os.urandom(32).hex()                            # random, so nobody can guess it
app.secret_key = secret

app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)   # trust Render's proxy for IP, https and host

# Rate-limit counters must be shared by every worker/instance, otherwise each process counts separately and the
# per-user and site-wide limits (which protect Gemini/Serper quota) can be exceeded. Set RATELIMIT_STORAGE_URI
# (e.g. redis://:password@host:6379/0 or rediss://...) in any multi-worker or multi-instance deployment.
RATELIMIT_STORAGE_URI = (os.getenv("RATELIMIT_STORAGE_URI") or "").strip()
if not RATELIMIT_STORAGE_URI:
    print("WARNING: RATELIMIT_STORAGE_URI is not set. Rate limits are kept in process memory and are only "
          "accurate for a single-process deployment.")
    RATELIMIT_STORAGE_URI = "memory://"

limiter = Limiter(
    get_remote_address,
    app=app,                                                 # rate limiter (limits are set per route below)
    storage_uri=RATELIMIT_STORAGE_URI,                       # shared store so all workers use the same counters
)
app.register_blueprint(auth_bp)                              # register /auth, /forgot-password, /logout, /api/auth
app.register_blueprint(account_bp)                           # NEW: register /api/profile, /api/history/*, /api/reports, /api/dashboard

# Secure by default: the login cookie is HTTPS-only unless COOKIE_SECURE is explicitly set to "0"
# (intended only for local development over plain http).
COOKIE_SECURE = (os.getenv("COOKIE_SECURE") or "1").strip() != "0"

app.config.update(
    MAX_CONTENT_LENGTH=6 * 1024 * 1024,                      # reject uploads over 6 MB early
    SESSION_COOKIE_HTTPONLY=True,                            # JavaScript can't read the login cookie
    SESSION_COOKIE_SAMESITE="Lax",                           # blocks most cross-site cookie abuse
    SESSION_COOKIE_SECURE=COOKIE_SECURE,                     # https-only cookie unless COOKIE_SECURE=0 (local dev)
)


@app.before_request
def enforce_https():
    """Redirect plaintext requests to HTTPS before any session or route handling occurs."""
    if COOKIE_SECURE and not request.is_secure:              # ProxyFix supplies the scheme from X-Forwarded-Proto
        return redirect(request.url.replace("http://", "https://", 1), code=301)


@app.after_request
def add_hsts(response):
    if COOKIE_SECURE and request.is_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response

CACHE = {}                                                   # saved answers: {claim: (time saved, result)}
CACHE_SECONDS = 24 * 60 * 60                                 # keep an answer for 24 hours
MAX_CACHE = 500                                              # never store more than 500 answers

ALLOWED_IMAGE_TYPES = {
    "image/png": "image/png",
    "image/jpeg": "image/jpeg",
    "image/jpg": "image/jpeg",
    "image/webp": "image/webp",
}
MAX_IMAGE_BYTES = 5 * 1024 * 1024                            # max 5 MB in memory only; never saved to disk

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


def _extract_image_text(image_bytes: bytes, mime_type: str) -> str:
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("Missing Gemini API key.")

    model_name = (
        os.getenv("GEMINI_OCR_MODEL")
        or os.getenv("GEMINI_MODEL")
        or "gemini-3.1-flash-lite"
    ).strip()

    client = genai.Client(api_key=api_key)
    prompt = (
        "Extract the main news headline, claim, or article text visible in this image. "
        "Skip site navigation menus, breadcrumbs, category bars, dates, and reporter bylines "
        "unless they are part of the claim itself. "
        "Do not verify, explain, or add outside facts. "
        "If there is no readable text, return nothing."
    )
    response = client.models.generate_content(
        model=model_name,
        contents=[
            types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
            prompt,
        ],
    )
    return (response.text or "").strip()


@app.route("/")                                              # home page (open without login)
def home():
    country = detect_country()
    headlines = get_country_news(country)
    profile = None                                           # NEW: name + picture for the page header
    if session.get("user_email"):
        try:
            profile = profile_for_template(session["user_email"])
        except Exception as e:
            print("Could not load profile:", e)              # the page still works without it
    return render_template(
        "index.html",
        headlines=headlines,
        selected_country=country,
        profile=profile,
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


@app.route("/api/ocr", methods=["POST"])                     # extract text from an uploaded image (memory only)
@login_required
@limiter.limit("10 per minute")                              # per visitor: max 10 OCR requests a minute
@limiter.limit("40 per day")                                 # per visitor: max 40 OCR requests a day
@limiter.limit("100 per day", key_func=lambda: "global")     # whole site: max 100 image reads a day (protects Gemini quota)
def api_ocr():
    file = request.files.get("image")
    if not file or not file.filename:
        return jsonify(error="Please choose an image file first."), 400

    mime_type = (file.mimetype or "").lower()
    if mime_type not in ALLOWED_IMAGE_TYPES:
        return jsonify(error="Only PNG, JPG, JPEG, or WEBP images are allowed."), 400

    image_bytes = file.read(MAX_IMAGE_BYTES + 1)
    if not image_bytes:
        return jsonify(error="The uploaded image is empty."), 400
    if len(image_bytes) > MAX_IMAGE_BYTES:
        return jsonify(error="Image size must be 5 MB or less."), 400

    try:
        extracted = _extract_image_text(image_bytes, ALLOWED_IMAGE_TYPES[mime_type])
    except Exception as e:
        print("OCR failed:", e)
        return jsonify(error="Could not read text from the image right now."), 503

    if len(extracted) < 5:
        return jsonify(error="No clear text found in this image. Try another image or paste the claim."), 400

    return jsonify({"text": extracted[:2000]})


@app.errorhandler(413)                                       # shown when an upload is too big
def too_large(e):
    return jsonify(error="That file is too large. Please use an image under 5 MB."), 413


@app.errorhandler(429)                                       # shown when any limit is hit
def too_many(e):
    return jsonify(error="Usage limit reached. Please wait a bit and try again later."), 429


def _save_and_reply(result, user_input, input_type, extra):
    """NEW: save the finished check to this person's history, then send the answer to the browser."""
    payload = {**result, **extra}                            # what the browser receives
    try:
        payload["history_id"] = add_check(                   # the browser needs this id to report a problem
            session["user_email"], user_input, extra.get("source_url"), input_type, dict(payload))
    except Exception as e:
        print("Could not save history:", e)                  # never break a check because saving failed
    return jsonify(payload)


@app.route("/api/check", methods=["POST"])                   # the endpoint our JavaScript calls
@login_required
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

    user_input = claim                                       # NEW: what the person typed, kept for their history
    input_type = "image" if body.get("input_type") == "image" else "text"   # NEW: the page says if text came from an image

    extra = {}                                               # extra info to show when a link was checked
    if looks_like_url(claim):                                # the user pasted a link
        try:
            page = get_page_text(claim)                      # open the page and read its text
        except ValueError as e:
            return jsonify(error=str(e)), 400                # friendly message for the user
        extra = {"checked_title": page["title"], "source_url": claim}
        input_type = "link"                                  # NEW
        claim = page["text"]                                 # from here on we check the page's text
        if len(claim) < 40:                                  # nothing useful found (paywall, JavaScript page)
            return jsonify(error="I couldn't read enough text from that page. Try pasting the headline instead."), 400

    key = cache_key(claim)                                   # tidy version of the claim
    hit = CACHE.get(key)                                     # did we already answer this?
    if hit and time.time() - hit[0] < CACHE_SECONDS:         # yes, and it is still fresh
        return _save_and_reply(hit[1], user_input, input_type, extra)   # reuse it: no Serper or Gemini credit used

    t_search = time.perf_counter()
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
    print(f"[TIMING] Search took: {time.perf_counter() - t_search:.2f}s (items={len(evidence)})")

    if not evidence:                                         # nothing found = honest "don't know" (not cached)
        return _save_and_reply(
            {"verdict": "UNVERIFIED", "confidence": "LOW", "sources": [], "sources_conflict": False,
             "explanation": "I could not find any sources about this claim, so I can't assess it. "
                            "That does not mean it is false; it may be very new or very local."},
            user_input, input_type, extra)
    try:
        result = get_verdict(claim, evidence)                # AI verdict
    except Exception as e:
        print("Verdict failed:", e)                          # the real error shows in the terminal
        return jsonify(error="The AI service is busy or unavailable. Please try again soon."), 503

    if len(CACHE) >= MAX_CACHE:                              # cache full?
        CACHE.pop(next(iter(CACHE)))                         # remove the oldest saved answer
    CACHE[key] = (time.time(), result)                       # save this answer for next time
    return _save_and_reply(result, user_input, input_type, extra)   # send the answer (plus link info if any)


if __name__ == "__main__":
    app.run()                                      # local testing only