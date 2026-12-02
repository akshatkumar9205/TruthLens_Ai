"""account_routes.py - profile, avatar, history, reports and dashboard routes (all need login)."""
import hashlib
import random
import time
from datetime import datetime, timedelta, timezone

from flask import Blueprint, Response, jsonify, request, session

from auth_routes import login_required                       # same login check the other routes use
import user_data as store

account_bp = Blueprint("account", __name__)

MAX_AVATAR_BYTES = 100 * 1024                                # the page shrinks photos to ~10 KB; this is a safety net
REPORT_CATEGORIES = {
    "wrong_verdict": "The verdict looks wrong",
    "wrong_sources": "Sources are wrong or not relevant",
    "image_text": "Image text was read wrongly",
    "link_read": "The link or page was read wrongly",
    "other": "Something else",
}
VERDICTS = ("REAL", "FAKE", "PARTIALLY TRUE", "UNVERIFIED")
MAX_REPORTS_PER_USER = 100


@account_bp.app_errorhandler(store.DataError)
def _data_error(exc):
    return jsonify(error="Your saved data is unavailable right now. Please try again in a moment."), 503


# ---------- Small helpers ----------
_HITS = {}                                                   # (email, bucket) -> times of recent requests


def _allow(email, bucket, max_hits, window_seconds):
    """Tiny per-user rate limit so nobody can flood the database."""
    now = time.time()
    hits = [t for t in _HITS.get((email, bucket), []) if now - t < window_seconds]
    if len(hits) >= max_hits:
        _HITS[(email, bucket)] = hits
        return False
    hits.append(now)
    _HITS[(email, bucket)] = hits
    return True


def _email():
    return session["user_email"]


def _int_arg(name, default, low, high):
    try:
        value = int(request.args.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def _parse_time(text):
    when = datetime.fromisoformat(str(text))
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _avatar_url(profile):
    return "/api/avatar?v=" + str(profile["version"])        # the ?v= number changes when the picture changes


def profile_for_template(email):
    """Used by app.py so the page header can show the name and picture straight away."""
    p = store.get_profile(email)
    return {"name": p["name"], "avatar_url": _avatar_url(p)}


# ---------- Doodle avatar (drawn in code, same face every time for the same person) ----------
INK = "#1d2433"
BACKGROUNDS = ["#ffd6e0", "#d6f0ff", "#e2ffd6", "#fff3c4", "#e5d9ff", "#ffe0c2", "#c9f5ee", "#f9d6ff"]
FACE_FILLS = ["#fff6c9", "#ffd9d9", "#d9f0ff", "#e6ffd9", "#f1e0ff", "#ffe8cf", "#ffffff"]


def doodle_svg(seed):
    r = random.Random(seed)                                  # same seed -> same doodle
    bg, face = r.choice(BACKGROUNDS), r.choice(FACE_FILLS)
    face_rx, face_ry = r.randint(38, 46), r.randint(38, 46)
    top = 68 - face_ry                                       # y of the top of the head
    dx, ey = r.choice([15, 18, 20]), r.choice([58, 60, 62])  # eye spacing and height
    lx, rx = 64 - dx, 64 + dx
    parts = []

    extra = r.choice(["tufts", "antenna", "ears", "none", "tufts"])        # drawn behind the face
    if extra == "tufts":
        parts.append(f'<path d="M52 {top + 2} q-6 -12 -12 -14 M64 {top + 1} q0 -12 0 -14 M76 {top + 2} q6 -12 12 -14"/>')
    elif extra == "antenna":
        parts.append(f'<path d="M64 {top + 2} q-2 -10 4 -16"/><circle cx="68" cy="{top - 14}" r="4" fill="#ff7aa2"/>')
    elif extra == "ears":
        parts.append(f'<circle cx="{64 - face_rx}" cy="68" r="9" fill="{face}"/>'
                     f'<circle cx="{64 + face_rx}" cy="68" r="9" fill="{face}"/>')

    parts.append(f'<ellipse cx="64" cy="68" rx="{face_rx}" ry="{face_ry}" fill="{face}"/>')

    eyes = r.choice(["dots", "rings", "sleepy", "cross", "wide"])
    if eyes == "dots":
        parts.append(f'<circle cx="{lx}" cy="{ey}" r="3" fill="{INK}"/><circle cx="{rx}" cy="{ey}" r="3" fill="{INK}"/>')
    elif eyes == "rings":
        parts.append(f'<circle cx="{lx}" cy="{ey}" r="8" fill="#fff"/><circle cx="{rx}" cy="{ey}" r="8" fill="#fff"/>'
                     f'<circle cx="{lx + 2}" cy="{ey}" r="2.5" fill="{INK}"/><circle cx="{rx + 2}" cy="{ey}" r="2.5" fill="{INK}"/>')
    elif eyes == "sleepy":
        parts.append(f'<path d="M{lx - 7} {ey} q7 -8 14 0 M{rx - 7} {ey} q7 -8 14 0"/>')
    elif eyes == "cross":
        parts.append(f'<path d="M{lx - 5} {ey - 5} l10 10 M{lx + 5} {ey - 5} l-10 10 '
                     f'M{rx - 5} {ey - 5} l10 10 M{rx + 5} {ey - 5} l-10 10"/>')
    else:
        parts.append(f'<circle cx="{lx}" cy="{ey}" r="10" fill="#fff"/><circle cx="{rx}" cy="{ey}" r="10" fill="#fff"/>'
                     f'<circle cx="{lx}" cy="{ey + 1}" r="3.5" fill="{INK}"/><circle cx="{rx}" cy="{ey + 1}" r="3.5" fill="{INK}"/>')

    my = ey + 24                                             # mouth height
    mouth = r.choice(["smile", "flat", "open", "grin", "tongue"])
    if mouth == "smile":
        parts.append(f'<path d="M50 {my} q14 14 28 0"/>')
    elif mouth == "flat":
        parts.append(f'<path d="M52 {my + 4} h24"/>')
    elif mouth == "open":
        parts.append(f'<ellipse cx="64" cy="{my + 4}" rx="8" ry="6" fill="{INK}"/>')
    elif mouth == "grin":
        parts.append(f'<path d="M48 {my} q16 22 32 0 z" fill="#fff"/>')
    else:
        parts.append(f'<path d="M50 {my} q14 14 28 0"/><path d="M58 {my + 8} q6 12 12 0" fill="#ff7aa2"/>')

    front = r.choice(["glasses", "blush", "freckles", "none", "none"])     # drawn on top of the face
    if front == "glasses":
        parts.append(f'<circle cx="{lx}" cy="{ey}" r="12"/><circle cx="{rx}" cy="{ey}" r="12"/>'
                     f'<path d="M{lx + 12} {ey} h{rx - lx - 24}"/>')
    elif front == "blush":
        parts.append(f'<ellipse cx="{lx - 5}" cy="{ey + 15}" rx="6" ry="4" fill="#ff9db5" stroke="none"/>'
                     f'<ellipse cx="{rx + 5}" cy="{ey + 15}" rx="6" ry="4" fill="#ff9db5" stroke="none"/>')
    elif front == "freckles":
        for fx, fy in ((-26, 12), (-20, 16), (-14, 11), (14, 11), (20, 16), (26, 12)):
            parts.append(f'<circle cx="{64 + fx}" cy="{ey + fy}" r="1.5" fill="{INK}" stroke="none"/>')

    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">'
            f'<rect width="128" height="128" fill="{bg}"/>'
            f'<g fill="none" stroke="{INK}" stroke-width="4" stroke-linecap="round" stroke-linejoin="round">'
            + "".join(parts) + "</g></svg>")


def _seed(email):
    return hashlib.sha256((email + "|truthlens-avatar").encode("utf-8")).hexdigest()


# ======================================================================
# Profile + avatar
# ======================================================================
@account_bp.route("/api/profile", methods=["GET"])
@login_required
def api_profile_get():
    p = store.get_profile(_email())
    return jsonify(name=p["name"], has_photo=p["has_photo"], avatar_url=_avatar_url(p))


@account_bp.route("/api/profile", methods=["POST"])
@login_required
def api_profile_save():
    email = _email()
    if not _allow(email, "profile", 20, 3600):
        return jsonify(error="Too many profile changes. Please try again later."), 429
    name = store.clean(request.form.get("name"), 40)
    if not name:
        return jsonify(error="Please enter a display name."), 400

    avatar_bytes = None
    photo = request.files.get("avatar")
    if photo and photo.filename:
        avatar_bytes = photo.read(MAX_AVATAR_BYTES + 1)
        if len(avatar_bytes) > MAX_AVATAR_BYTES:
            return jsonify(error="That photo is too large."), 400
        if not avatar_bytes.startswith(b"\xff\xd8\xff"):     # the page always converts photos to JPEG first
            return jsonify(error="Please choose a PNG, JPG or WEBP photo."), 400

    store.save_profile(email, name, avatar_bytes, remove_avatar=request.form.get("remove_avatar") == "1")
    p = store.get_profile(email)
    return jsonify(name=p["name"], has_photo=p["has_photo"], avatar_url=_avatar_url(p))


@account_bp.route("/api/avatar")
@login_required
def api_avatar():
    email = _email()
    photo = None
    if request.args.get("doodle") != "1":                    # ?doodle=1 is used for the preview in "Edit profile"
        try:
            photo = store.get_avatar(email)
        except store.DataError:
            photo = None
    if photo:
        resp = Response(photo[0], mimetype=photo[1])
    else:
        resp = Response(doodle_svg(_seed(email)), mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "private, max-age=3600"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


# ======================================================================
# Analyzer history + news history
# ======================================================================
@account_bp.route("/api/history/checks", methods=["GET"])
@login_required
def api_checks_list():
    return jsonify(items=store.list_checks(_email(), _int_arg("limit", 50, 1, 200)))


@account_bp.route("/api/history/checks/<int:check_id>", methods=["DELETE"])
@login_required
def api_checks_delete(check_id):
    store.delete_check(_email(), check_id)
    return jsonify(ok=True)


@account_bp.route("/api/history/checks", methods=["DELETE"])
@login_required
def api_checks_clear():
    store.clear_checks(_email())
    return jsonify(ok=True)


@account_bp.route("/api/history/news", methods=["GET"])
@login_required
def api_news_list():
    return jsonify(items=store.list_news(_email(), _int_arg("limit", 100, 1, 200)))


@account_bp.route("/api/history/news", methods=["POST"])
@login_required
def api_news_record():
    email = _email()
    if not _allow(email, "news", 120, 3600):
        return jsonify(ok=False), 429
    body = request.get_json(silent=True) or {}
    link = store.clean(body.get("link"), 2000)
    title = store.clean(body.get("title"), 300)
    if not title or not link.lower().startswith(("http://", "https://")):
        return jsonify(error="Not a valid article."), 400
    store.add_news_read(email, title, body.get("source"), link, body.get("published"))
    return jsonify(ok=True)


@account_bp.route("/api/history/news/<int:news_id>", methods=["DELETE"])
@login_required
def api_news_delete(news_id):
    store.delete_news(_email(), news_id)
    return jsonify(ok=True)


@account_bp.route("/api/history/news", methods=["DELETE"])
@login_required
def api_news_clear():
    store.clear_news(_email())
    return jsonify(ok=True)


# ======================================================================
# Reports
# ======================================================================
@account_bp.route("/api/reports", methods=["GET"])
@login_required
def api_reports_list():
    items = store.list_reports(_email(), 50)
    for item in items:
        item["category_label"] = REPORT_CATEGORIES.get(item["category"], "Something else")
    return jsonify(items=items)


@account_bp.route("/api/reports", methods=["POST"])
@login_required
def api_reports_create():
    email = _email()
    body = request.get_json(silent=True) or {}
    category = body.get("category")
    if category not in REPORT_CATEGORIES:
        return jsonify(error="Please choose what went wrong."), 400

    comment = store.clean(body.get("comment"), 500)
    corrected = store.clean(body.get("corrected_text"), 2000)
    if not comment and not corrected:
        return jsonify(error="Please add a short description or the corrected text."), 400
    if not _allow(email, "report", 10, 3600):
        return jsonify(error="You have sent several reports already. Please try again in a while."), 429
    if store.count_reports(email) >= MAX_REPORTS_PER_USER:
        return jsonify(error="You have reached the report limit."), 400

    check_id = body.get("check_id")
    if not isinstance(check_id, int) or isinstance(check_id, bool) or not store.get_check(email, check_id):
        check_id = None                                      # only link reports to the person's own checks
    verdict = str(body.get("verdict_shown") or "").upper()
    if verdict not in VERDICTS:
        verdict = ""

    store.add_report(email, check_id, category, comment, body.get("original_text"), corrected, verdict)
    return jsonify(ok=True)


# ======================================================================
# Dashboard
# ======================================================================
@account_bp.route("/api/dashboard")
@login_required
def api_dashboard():
    email = _email()
    tz = _int_arg("tz", 0, -840, 840)                        # minutes ahead of UTC, sent by the browser (India = 330)
    checks = store.list_checks(email, store.MAX_CHECKS, light=True)
    recent_news = store.list_news(email, 5)
    recent_reports = store.list_reports(email, 5)

    verdicts = {v: 0 for v in VERDICTS}
    for c in checks:
        v = str(c["result"].get("verdict") or "").upper()
        verdicts[v if v in verdicts else "UNVERIFIED"] += 1

    today = (datetime.now(timezone.utc) + timedelta(minutes=tz)).date()
    per_day = {today - timedelta(days=i): 0 for i in range(6, -1, -1)}     # last 7 days, oldest first
    for c in checks:
        day = (_parse_time(c["created_at"]) + timedelta(minutes=tz)).date()
        if day in per_day:
            per_day[day] += 1
    days = [{"date": d.isoformat(), "label": d.strftime("%a"), "count": n} for d, n in per_day.items()]

    activity = []
    for c in checks[:5]:
        activity.append({"type": "check", "text": c["claim"], "detail": c["result"].get("verdict") or "",
                         "time": c["created_at"]})
    for n in recent_news:
        activity.append({"type": "news", "text": n["title"], "detail": n["source"] or "", "time": n["read_at"]})
    for r in recent_reports:
        activity.append({"type": "report", "text": REPORT_CATEGORIES.get(r["category"], "Report"),
                         "detail": r["status"], "time": r["created_at"]})
    activity.sort(key=lambda a: _parse_time(a["time"]), reverse=True)

    return jsonify(
        totals={"checks": len(checks), "news": store.count_news(email), "reports": store.count_reports(email),
                "week": sum(d["count"] for d in days)},
        verdicts=verdicts, days=days, recent=activity[:8],
    )