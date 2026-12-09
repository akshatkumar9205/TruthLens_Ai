import hashlib
import json
import os
import random
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from functools import wraps
from urllib.parse import quote, urlsplit

import requests
from dotenv import load_dotenv
from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import psycopg
except ImportError:
    psycopg = None

load_dotenv()

auth_bp = Blueprint("auth", __name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
USERS_FILE = os.path.join(BASE_DIR, "users.json")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
RESET_TOKEN_TTL_SECONDS = 15 * 60
RESET_COOLDOWN = {}
RESET_COOLDOWN_SECONDS = 60

# Failed-login throttling (in-memory, per process). Keys are tracked per client IP,
# per client IP + account, and per account, so a single source cannot guess passwords
# without bound and a distributed guesser is still capped per account.
LOGIN_FAIL_WINDOW_SECONDS = 15 * 60
LOGIN_MAX_FAILS_PER_IP = 20
LOGIN_MAX_FAILS_PER_IP_EMAIL = 5
LOGIN_MAX_FAILS_PER_EMAIL = 30
LOGIN_FAILURES = {}
LOGIN_FAILURES_LOCK = threading.Lock()
LOGIN_LOCKED_MESSAGE = "Too many failed login attempts. Please try again later."


def _login_keys(email):
    ip = request.remote_addr or "unknown"
    email = (email or "").strip().lower()
    return [
        (("ip", ip), LOGIN_MAX_FAILS_PER_IP),
        (("ip_email", ip, email), LOGIN_MAX_FAILS_PER_IP_EMAIL),
        (("email", email), LOGIN_MAX_FAILS_PER_EMAIL),
    ]


def _prune_login_failures(now):
    cutoff = now - LOGIN_FAIL_WINDOW_SECONDS
    for key in list(LOGIN_FAILURES):
        recent = [t for t in LOGIN_FAILURES[key] if t > cutoff]
        if recent:
            LOGIN_FAILURES[key] = recent
        else:
            del LOGIN_FAILURES[key]


def _login_retry_after(email):
    """Return seconds until another login attempt is allowed (0 if allowed now)."""
    now = time.time()
    cutoff = now - LOGIN_FAIL_WINDOW_SECONDS
    retry = 0
    with LOGIN_FAILURES_LOCK:
        for key, limit in _login_keys(email):
            recent = [t for t in LOGIN_FAILURES.get(key, []) if t > cutoff]
            if len(recent) >= limit:
                retry = max(retry, int(recent[-limit] + LOGIN_FAIL_WINDOW_SECONDS - now) + 1)
    return retry


def _record_login_failure(email):
    now = time.time()
    with LOGIN_FAILURES_LOCK:
        if len(LOGIN_FAILURES) > 10000:
            _prune_login_failures(now)
        for key, _limit in _login_keys(email):
            LOGIN_FAILURES.setdefault(key, []).append(now)


def _clear_login_failures(email):
    with LOGIN_FAILURES_LOCK:
        for key, _limit in _login_keys(email)[1:2]:
            LOGIN_FAILURES.pop(key, None)


def _login_locked_response(retry):
    """JSON 429 response for the API login endpoint."""
    response = jsonify({"ok": False, "error": LOGIN_LOCKED_MESSAGE, "retry_after": retry})
    response.status_code = 429
    response.headers["Retry-After"] = str(retry)
    return response


RESET_SENT_MESSAGE = (
    "If this email is registered, a password reset link has been sent. "
    "Please check your spam folder too."
)

# Forgot-password request throttling (in-memory, per process). Every request is counted,
# whether or not the address is registered, so the limit neither depends on nor reveals
# account existence. A per-client-IP cap bounds a single source; a global cap bounds the
# total volume of outbound reset mail that rotating addresses or source IPs can trigger.
RESET_REQUEST_WINDOW_SECONDS = 15 * 60
RESET_MAX_REQUESTS_PER_IP = 5
RESET_MAX_REQUESTS_GLOBAL = 100
RESET_REQUESTS = {}
RESET_REQUESTS_LOCK = threading.Lock()
RESET_THROTTLED_MESSAGE = "Too many password reset requests. Please try again later."


def _reset_request_retry_after():
    """Record a forgot-password request and return seconds to wait if it is over limit (0 if allowed)."""
    now = time.time()
    cutoff = now - RESET_REQUEST_WINDOW_SECONDS
    ip = request.remote_addr or "unknown"
    retry = 0
    with RESET_REQUESTS_LOCK:
        if len(RESET_REQUESTS) > 10000:
            for key in list(RESET_REQUESTS):
                kept = [t for t in RESET_REQUESTS[key] if t > cutoff]
                if kept:
                    RESET_REQUESTS[key] = kept
                else:
                    del RESET_REQUESTS[key]
        checks = [(("ip", ip), RESET_MAX_REQUESTS_PER_IP), (("global",), RESET_MAX_REQUESTS_GLOBAL)]
        for key, limit in checks:
            recent = [t for t in RESET_REQUESTS.get(key, []) if t > cutoff]
            RESET_REQUESTS[key] = recent
            if len(recent) >= limit:
                retry = max(retry, int(recent[-limit] + RESET_REQUEST_WINDOW_SECONDS - now) + 1)
        if not retry:
            for key, _limit in checks:
                RESET_REQUESTS[key].append(now)
    return retry

DOODLE_THEMES = [
    ("#38bdf8", "#0f172a", "#a5f3fc"),
    ("#818cf8", "#1e1b4b", "#e0e7ff"),
    ("#34d399", "#062e22", "#a7f3d0"),
    ("#f472b6", "#3b0724", "#fbcfe8"),
    ("#fbbf24", "#2e1d04", "#fef3c7"),
    ("#2dd4bf", "#042f2e", "#99f6e4"),
]


def generate_doodle_avatar(seed_text: str = "") -> str:
    """Return a lightweight inline SVG data URI doodle avatar."""
    accent, bg, eye = random.choice(DOODLE_THEMES)
    style = random.randint(0, 3)
    if style == 0:
        shape = (
            f'<circle cx="32" cy="34" r="18" fill="none" stroke="{accent}" stroke-width="3"/>'
            f'<circle cx="26" cy="30" r="2.5" fill="{eye}"/>'
            f'<circle cx="38" cy="30" r="2.5" fill="{eye}"/>'
            f'<path d="M25 40 Q32 46 39 40" fill="none" stroke="{accent}" stroke-width="2.5" stroke-linecap="round"/>'
            f'<path d="M18 16 L24 22 M46 16 L40 22" stroke="{eye}" stroke-width="2.2" stroke-linecap="round"/>'
        )
    elif style == 1:
        shape = (
            f'<rect x="15" y="16" width="34" height="32" rx="10" fill="none" stroke="{accent}" stroke-width="3"/>'
            f'<circle cx="26" cy="31" r="2.5" fill="{eye}"/>'
            f'<circle cx="38" cy="31" r="2.5" fill="{eye}"/>'
            f'<line x1="25" y1="40" x2="39" y2="40" stroke="{accent}" stroke-width="2.5" stroke-linecap="round"/>'
            f'<circle cx="32" cy="10" r="3" fill="{eye}"/>'
        )
    elif style == 2:
        shape = (
            f'<polygon points="32,12 50,46 14,46" fill="none" stroke="{accent}" stroke-width="3" stroke-linejoin="round"/>'
            f'<circle cx="28" cy="34" r="2.2" fill="{eye}"/>'
            f'<circle cx="36" cy="34" r="2.2" fill="{eye}"/>'
            f'<path d="M27 40 Q32 43 37 40" fill="none" stroke="{accent}" stroke-width="2.2" stroke-linecap="round"/>'
        )
    else:
        shape = (
            f'<circle cx="32" cy="32" r="19" fill="none" stroke="{accent}" stroke-width="2.5" stroke-dasharray="5 3"/>'
            f'<circle cx="25" cy="29" r="2.5" fill="{eye}"/>'
            f'<circle cx="39" cy="29" r="2.5" fill="{eye}"/>'
            f'<path d="M24 38 C28 43, 36 43, 40 38" fill="none" stroke="{accent}" stroke-width="2.5" stroke-linecap="round"/>'
        )

    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        f'<rect width="64" height="64" rx="18" fill="{bg}"/>'
        f"{shape}</svg>"
    )
    return "data:image/svg+xml;utf8," + quote(svg)


def default_name_from_email(email: str) -> str:
    local = (email or "user").split("@", 1)[0].replace(".", " ").replace("_", " ").strip()
    return local.title() if local else "User"


if not DATABASE_URL:
    print("WARNING: DATABASE_URL is not set. Accounts are saved in users.json and will be lost on Render.")

_TABLE_READY = False


class StorageError(Exception):
    """Raised when the database can't be reached or a query fails."""


@auth_bp.app_errorhandler(StorageError)
def _storage_error(exc):
    message = "The account service is busy right now. Please try again in a moment."
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": message}), 503
    return message, 503


def _db():
    """Open a database connection and make sure the users table exists."""
    global _TABLE_READY
    if psycopg is None:
        raise RuntimeError('psycopg is not installed. Run: py -m pip install "psycopg[binary]"')
    conn = psycopg.connect(DATABASE_URL, connect_timeout=15, prepare_threshold=None)
    try:
        if not _TABLE_READY:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS users ("
                "email TEXT PRIMARY KEY, "
                "password_hash TEXT NOT NULL, "
                "name TEXT NOT NULL DEFAULT '', "
                "avatar TEXT NOT NULL DEFAULT '', "
                "created_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS name TEXT NOT NULL DEFAULT ''")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar TEXT NOT NULL DEFAULT ''")
            conn.commit()
            _TABLE_READY = True
    except Exception:
        conn.close()
        raise
    return conn


def _load_users():
    if not os.path.exists(USERS_FILE):
        return {}
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_users(users):
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, indent=2)


def _normalize_user_record(email: str, raw: dict) -> dict:
    name = (raw.get("name") or "").strip() or default_name_from_email(email)
    avatar = (raw.get("avatar") or "").strip() or generate_doodle_avatar(email)
    return {
        "email": email,
        "password_hash": raw.get("password_hash", ""),
        "name": name,
        "avatar": avatar,
    }


def _get_user(email):
    """Return user record for this email, or None if there is no such account."""
    email = (email or "").strip().lower()
    if not email:
        return None
    if not DATABASE_URL:
        raw = _load_users().get(email)
        return _normalize_user_record(email, raw) if isinstance(raw, dict) else None
    try:
        with _db() as conn:
            row = conn.execute(
                "SELECT password_hash, name, avatar FROM users WHERE email = %s",
                (email,),
            ).fetchone()
    except Exception as exc:
        print("Database error (get user):", exc)
        raise StorageError() from exc
    if not row:
        return None
    return _normalize_user_record(email, {
        "password_hash": row[0],
        "name": row[1],
        "avatar": row[2],
    })


def _create_user(email, password_hash, name="", avatar=""):
    """Create an account. Returns False if the email is already registered."""
    email = (email or "").strip().lower()
    clean_name = (name or "").strip() or default_name_from_email(email)
    clean_avatar = (avatar or "").strip() or generate_doodle_avatar(email)
    if not DATABASE_URL:
        users = _load_users()
        if email in users:
            return False
        users[email] = {
            "password_hash": password_hash,
            "name": clean_name,
            "avatar": clean_avatar,
        }
        _save_users(users)
        return True
    try:
        with _db() as conn:
            cur = conn.execute(
                "INSERT INTO users (email, password_hash, name, avatar) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (email) DO NOTHING",
                (email, password_hash, clean_name, clean_avatar),
            )
            conn.commit()
            return cur.rowcount == 1
    except Exception as exc:
        print("Database error (create user):", exc)
        raise StorageError() from exc


def _set_password(email, password_hash):
    email = (email or "").strip().lower()
    if not DATABASE_URL:
        users = _load_users()
        if email in users:
            users[email]["password_hash"] = password_hash
            _save_users(users)
        return
    try:
        with _db() as conn:
            conn.execute("UPDATE users SET password_hash = %s WHERE email = %s", (password_hash, email))
            conn.commit()
    except Exception as exc:
        print("Database error (set password):", exc)
        raise StorageError() from exc


def _sync_session_user(user: dict):
    session["user_email"] = user["email"]
    session["user_name"] = user["name"]
    session["user_avatar"] = user["avatar"]


def _generate_captcha():
    a = random.randint(2, 9)
    b = random.randint(2, 9)
    op = random.choice(["+", "-"])
    if op == "-" and a < b:
        a, b = b, a
    answer = str(a + b if op == "+" else a - b)
    session["captcha_answer"] = answer
    return f"{a} {op} {b} = ?"


def _reset_serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="password-reset")


def _password_stamp(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]


def _read_reset_token(token: str):
    try:
        data = _reset_serializer().loads(token, max_age=RESET_TOKEN_TTL_SECONDS)
    except BadSignature:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("e"), str):
        return None
    user = _get_user(data["e"])
    if not user or _password_stamp(user["password_hash"]) != data.get("p"):
        return None
    return data["e"]


# Hostnames for which the request-derived origin is considered safe (local development only).
# urlsplit().hostname returns IPv6 addresses without brackets, so "::1" matches "[::1]:5000".
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _trusted_base_url():
    """Return the origin used in reset links, or None if no trustworthy origin is available.

    The configured BASE_URL is always preferred. Without it, the request-derived origin is
    accepted only for loopback hosts (local development); any other Host / X-Forwarded-Host
    value is attacker-controllable and must never be placed in an emailed reset link.
    """
    # Operator-configured origin: not influenced by the client, so always safe to use.
    base = os.getenv("BASE_URL", "").strip().rstrip("/")
    if base:
        return base
    # No BASE_URL: inspect the request host (which ProxyFix may have populated from
    # X-Forwarded-Host) and only trust it if it is a loopback name.
    try:
        hostname = urlsplit("//" + request.host).hostname
    except ValueError:
        # Malformed Host header (e.g. invalid port); treat as untrusted.
        return None
    if hostname and hostname.lower() in _LOOPBACK_HOSTS:
        return request.host_url.rstrip("/")
    # Any other host could be attacker-supplied; the caller must refuse to send a link.
    return None


def _create_reset_link(email: str, password_hash: str, base: str) -> str:
    token = _reset_serializer().dumps({"e": email, "p": _password_stamp(password_hash)})
    # `base` must come from _trusted_base_url(); we deliberately avoid url_for(_external=True)
    # because it builds the origin from the (spoofable) request host.
    return base + url_for("auth.reset_password", token=token)


def _send_reset_email(to_email: str, reset_url: str) -> None:
    subject = "TruthLens AI - Reset Your Password"
    body = (
        "We received a request to reset your TruthLens AI password.\n\n"
        f"Click this link to set a new password (valid for 15 minutes):\n{reset_url}\n\n"
        "If you did not request this, you can safely ignore this email."
    )
    smtp_user = os.getenv("SMTP_USER", "").strip()
    mail_from = (os.getenv("MAIL_FROM") or os.getenv("SMTP_FROM") or smtp_user).strip()

    brevo_key = os.getenv("BREVO_API_KEY", "").strip()
    if brevo_key:
        if not mail_from:
            raise RuntimeError("Set MAIL_FROM (or SMTP_FROM) to the sender address you verified in Brevo.")
        resp = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={
                "api-key": brevo_key,
                "accept": "application/json",
                "content-type": "application/json",
            },
            json={
                "sender": {"name": "TruthLens AI", "email": mail_from},
                "to": [{"email": to_email}],
                "subject": subject,
                "textContent": body,
            },
            timeout=15,
        )
        if not resp.ok:
            raise RuntimeError(f"Brevo error {resp.status_code}: {resp.text[:300]}")
        return

    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587").strip() or "587")
    smtp_pass = (os.getenv("SMTP_PASS") or os.getenv("SMTP_PASSWORD") or "").replace(" ", "").strip()

    if not smtp_user or not smtp_pass:
        # The reset URL embeds a replayable bearer token and must never be written to
        # stdout or any log sink, including in development (DEV_PRINT_LINKS is ignored).
        print("Email is not configured, so no reset email was sent.")
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = mail_from
    msg["To"] = to_email
    msg.set_content(body)

    context = ssl.create_default_context()
    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15, context=context) as server:
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)


def _dispatch_password_reset(email: str) -> None:
    # Resolve the trusted origin first, before any token is minted or emailed. Failing here
    # (instead of falling back to the request host) prevents Host-header poisoning from
    # sending a valid reset token to an attacker-controlled origin.
    base = _trusted_base_url()
    if not base:
        print("[ERROR] Password reset not sent: set BASE_URL to the public site origin.")
        return
    user = _get_user(email)
    if not user:
        return
    now = time.time()
    if now - RESET_COOLDOWN.get(email, 0) < RESET_COOLDOWN_SECONDS:
        return
    RESET_COOLDOWN[email] = now
    reset_url = _create_reset_link(email, user["password_hash"], base)
    try:
        _send_reset_email(email, reset_url)
    except Exception as exc:
        print(f"[ERROR sending reset email to {email}]: {exc}")
        RESET_COOLDOWN.pop(email, None)


def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not session.get("user_email"):
            if request.path.startswith("/api/"):
                return jsonify({"error": "Please log in first to continue.", "auth_required": True}), 401
            flash("Please log in first to continue.", "error")
            return redirect(url_for("auth.auth_page", mode="login"))
        return view_func(*args, **kwargs)

    return wrapped


AUTH_HTML = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>TruthLens AI - {{ 'Sign Up' if mode == 'signup' else 'Login' }}</title>
  <style>
    body { font-family: Arial, sans-serif; background: #0f172a; color: #e2e8f0; display: flex; justify-content: center; align-items: center; min-height: 100vh; margin: 0; }
    .card { background: #1e293b; padding: 28px; border-radius: 12px; width: 100%; max-width: 380px; box-shadow: 0 10px 30px rgba(0,0,0,0.4); }
    h2 { margin: 0 0 6px; font-size: 22px; }
    .sub { color: #94a3b8; font-size: 13px; margin-bottom: 18px; }
    .tabs { display: flex; gap: 8px; margin-bottom: 18px; }
    .tab { flex: 1; text-align: center; padding: 8px; border-radius: 8px; text-decoration: none; font-size: 14px; background: #0f172a; color: #94a3b8; }
    .tab.active { background: #2563eb; color: #fff; font-weight: bold; }
    label { display: block; font-size: 13px; margin: 12px 0 5px; color: #cbd5e1; }
    input { width: 100%; box-sizing: border-box; padding: 10px; border-radius: 8px; border: 1px solid #334155; background: #0f172a; color: #fff; font-size: 14px; }
    .captcha-box { background: #0f172a; border: 1px dashed #475569; padding: 9px 12px; border-radius: 8px; margin-top: 6px; font-weight: bold; letter-spacing: 1px; }
    button { width: 100%; margin-top: 18px; padding: 11px; border: none; border-radius: 8px; background: #2563eb; color: #fff; font-size: 15px; font-weight: bold; cursor: pointer; }
    button:hover { background: #1d4ed8; }
    .links { display: flex; justify-content: space-between; margin-top: 14px; font-size: 13px; gap: 10px; flex-wrap: wrap; }
    .links a { color: #60a5fa; text-decoration: none; }
    .msg { padding: 10px; border-radius: 8px; margin-bottom: 12px; font-size: 13px; word-break: break-word; }
    .msg.error { background: #450a0a; color: #fca5a5; border: 1px solid #991b1b; }
    .msg.success { background: #052e16; color: #86efac; border: 1px solid #166534; }
  </style>
</head>
<body>
  <div class="card">
    <h2>TruthLens AI</h2>
    <div class="sub">{{ 'Create a new account' if mode == 'signup' else 'Sign in to your account' }}</div>

    <div class="tabs">
      <a class="tab {{ 'active' if mode == 'login' else '' }}" href="{{ url_for('auth.auth_page', mode='login') }}">Login</a>
      <a class="tab {{ 'active' if mode == 'signup' else '' }}" href="{{ url_for('auth.auth_page', mode='signup') }}">Sign Up</a>
    </div>

    {% with messages = get_flashed_messages(with_categories=true) %}
      {% for cat, msg in messages %}
        <div class="msg {{ cat }}">{{ msg }}</div>
      {% endfor %}
    {% endwith %}

    <form method="post">
      <input type="hidden" name="mode" value="{{ mode }}" />
      {% if mode == 'signup' %}
      <label for="name">Display Name</label>
      <input id="name" name="name" type="text" maxlength="60" placeholder="Your name" />
      {% endif %}
      <label for="email">Email</label>
      <input id="email" name="email" type="email" required placeholder="you@example.com" />

      <label for="password">Password</label>
      <input id="password" name="password" type="password" required minlength="6" placeholder="Minimum 6 characters" />

      <label for="captcha">Captcha</label>
      <div class="captcha-box">{{ captcha_question }}</div>
      <input id="captcha" name="captcha" type="text" required placeholder="Enter answer" autocomplete="off" />

      <button type="submit">{{ 'Create Account' if mode == 'signup' else 'Login' }}</button>
    </form>

    <div class="links">
      {% if mode == 'login' %}
        <a href="{{ url_for('auth.forgot_password') }}">Forgot password?</a>
        <a href="{{ url_for('auth.auth_page', mode='signup') }}">No account? Sign up</a>
      {% else %}
        <a href="{{ url_for('auth.auth_page', mode='login') }}">Already have an account? Login</a>
      {% endif %}
    </div>
  </div>
</body>
</html>
"""

FORGOT_HTML = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>TruthLens AI - Forgot Password</title>
  <style>
    body { font-family: Arial, sans-serif; background: #0f172a; color: #e2e8f0; display: flex; justify-content: center; align-items: center; min-height: 100vh; margin: 0; }
    .card { background: #1e293b; padding: 28px; border-radius: 12px; width: 100%; max-width: 380px; }
    label { display: block; font-size: 13px; margin: 12px 0 5px; }
    input { width: 100%; box-sizing: border-box; padding: 10px; border-radius: 8px; border: 1px solid #334155; background: #0f172a; color: #fff; }
    button { width: 100%; margin-top: 16px; padding: 11px; border: none; border-radius: 8px; background: #2563eb; color: #fff; font-weight: bold; cursor: pointer; }
    .msg { padding: 10px; border-radius: 8px; margin-bottom: 12px; font-size: 13px; word-break: break-word; }
    .msg.error { background: #450a0a; color: #fca5a5; }
    .msg.success { background: #052e16; color: #86efac; }
    a { color: #60a5fa; text-decoration: none; font-size: 13px; display: inline-block; margin-top: 14px; }
  </style>
</head>
<body>
  <div class="card">
    <h2>Forgot Password</h2>
    {% with messages = get_flashed_messages(with_categories=true) %}
      {% for cat, msg in messages %}
        <div class="msg {{ cat }}">{{ msg }}</div>
      {% endfor %}
    {% endwith %}
    <form method="post">
      <label for="email">Registered Email</label>
      <input id="email" name="email" type="email" required placeholder="you@example.com" />
      <button type="submit">Send Reset Link</button>
    </form>
    <a href="{{ url_for('auth.auth_page', mode='login') }}">Back to Login</a>
  </div>
</body>
</html>
"""

RESET_HTML = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>TruthLens AI - Reset Password</title>
  <style>
    body { font-family: Arial, sans-serif; background: #0f172a; color: #e2e8f0; display: flex; justify-content: center; align-items: center; min-height: 100vh; margin: 0; }
    .card { background: #1e293b; padding: 28px; border-radius: 12px; width: 100%; max-width: 380px; }
    label { display: block; font-size: 13px; margin: 12px 0 5px; }
    input { width: 100%; box-sizing: border-box; padding: 10px; border-radius: 8px; border: 1px solid #334155; background: #0f172a; color: #fff; }
    button { width: 100%; margin-top: 16px; padding: 11px; border: none; border-radius: 8px; background: #2563eb; color: #fff; font-weight: bold; cursor: pointer; }
    .msg { padding: 10px; border-radius: 8px; margin-bottom: 12px; font-size: 13px; }
    .msg.error { background: #450a0a; color: #fca5a5; }
  </style>
</head>
<body>
  <div class="card">
    <h2>Set New Password</h2>
    {% with messages = get_flashed_messages(with_categories=true) %}
      {% for cat, msg in messages %}
        <div class="msg {{ cat }}">{{ msg }}</div>
      {% endfor %}
    {% endwith %}
    <form method="post">
      <label for="password">New Password</label>
      <input id="password" name="password" type="password" required minlength="6" />
      <button type="submit">Update Password</button>
    </form>
  </div>
</body>
</html>
"""


@auth_bp.route("/api/auth/captcha")
def api_captcha():
    email = session.get("user_email")
    user = _get_user(email) if email else None
    if user:
        _sync_session_user(user)
    return jsonify({
        "captcha_question": _generate_captcha(),
        "user_email": user["email"] if user else None,
        "user_name": user["name"] if user else "",
        "user_avatar": user["avatar"] if user else "",
    })


@auth_bp.route("/api/auth", methods=["POST"])
def api_auth():
    body = request.get_json(silent=True) or request.form or {}
    action = (body.get("action") or body.get("mode") or "login").strip().lower()
    email = (body.get("email") or "").strip().lower()
    name = (body.get("name") or "").strip()[:60]
    password = body.get("password") or ""
    captcha_input = str(body.get("captcha") or "").strip()
    expected_captcha = session.pop("captcha_answer", None)

    if action == "forgot":
        if not email or "@" not in email:
            return jsonify({"ok": False, "error": "Please enter a valid email address."}), 400
        retry_after = _reset_request_retry_after()
        if retry_after:
            response = jsonify({"ok": False, "error": RESET_THROTTLED_MESSAGE, "retry_after": retry_after})
            response.status_code = 429
            response.headers["Retry-After"] = str(retry_after)
            return response
        _dispatch_password_reset(email)
        return jsonify({
            "ok": True,
            "message": RESET_SENT_MESSAGE,
        })

    if action != "signup":
        retry_after = _login_retry_after(email)
        if retry_after:
            return _login_locked_response(retry_after)

    if not expected_captcha or captcha_input != expected_captcha:
        return jsonify({
            "ok": False,
            "error": "Incorrect captcha. Please try a new captcha.",
            "captcha_question": _generate_captcha(),
        }), 400

    if not email or "@" not in email:
        return jsonify({
            "ok": False,
            "error": "Please enter a valid email address.",
            "captcha_question": _generate_captcha(),
        }), 400

    if action == "signup":
        if len(password) < 6:
            return jsonify({
                "ok": False,
                "error": "Password must be at least 6 characters long.",
                "captcha_question": _generate_captcha(),
            }), 400
        doodle = generate_doodle_avatar(email)
        if not _create_user(email, generate_password_hash(password), name=name, avatar=doodle):
            return jsonify({
                "ok": False,
                "error": "An account with this email already exists. Please log in.",
                "captcha_question": _generate_captcha(),
            }), 400
        user = _get_user(email)
        _sync_session_user(user)
        return jsonify({
            "ok": True,
            "user_email": user["email"],
            "user_name": user["name"],
            "user_avatar": user["avatar"],
            "message": "Account created and logged in.",
        })

    user = _get_user(email)
    if user and check_password_hash(user["password_hash"], password):
        _clear_login_failures(email)
        _sync_session_user(user)
        return jsonify({
            "ok": True,
            "user_email": user["email"],
            "user_name": user["name"],
            "user_avatar": user["avatar"],
            "message": "Login successful.",
        })

    _record_login_failure(email)
    return jsonify({
        "ok": False,
        "error": "Invalid email or password.",
        "captcha_question": _generate_captcha(),
    }), 401


@auth_bp.route("/auth", methods=["GET", "POST"])
def auth_page():
    mode = request.args.get("mode", "login")
    if mode not in ("login", "signup"):
        mode = "login"

    if request.method == "POST":
        mode = request.form.get("mode", "login")
        name = (request.form.get("name") or "").strip()[:60]
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        captcha_input = (request.form.get("captcha") or "").strip()
        expected_captcha = session.pop("captcha_answer", None)

        if mode != "signup":
            retry_after = _login_retry_after(email)
            if retry_after:
                flash(LOGIN_LOCKED_MESSAGE, "error")
                response = make_response(
                    render_template_string(AUTH_HTML, mode=mode, captcha_question=_generate_captcha()),
                    429,
                )
                response.headers["Retry-After"] = str(retry_after)
                return response

        if not expected_captcha or captcha_input != expected_captcha:
            flash("Incorrect captcha. Please try a new captcha.", "error")
            return render_template_string(AUTH_HTML, mode=mode, captcha_question=_generate_captcha())

        if mode == "signup":
            if len(password) < 6:
                flash("Password must be at least 6 characters long.", "error")
            elif not _create_user(email, generate_password_hash(password), name=name, avatar=generate_doodle_avatar(email)):
                flash("An account with this email already exists. Please log in.", "error")
                mode = "login"
            else:
                user = _get_user(email)
                _sync_session_user(user)
                flash("Account created and logged in.", "success")
                return redirect("/")
        else:
            user = _get_user(email)
            if user and check_password_hash(user["password_hash"], password):
                _clear_login_failures(email)
                _sync_session_user(user)
                flash("Login successful.", "success")
                return redirect("/")
            _record_login_failure(email)
            flash("Invalid email or password.", "error")

    return render_template_string(AUTH_HTML, mode=mode, captcha_question=_generate_captcha())


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        if email and "@" in email:
            retry_after = _reset_request_retry_after()
            if retry_after:
                flash(RESET_THROTTLED_MESSAGE, "error")
                response = make_response(render_template_string(FORGOT_HTML), 429)
                response.headers["Retry-After"] = str(retry_after)
                return response
            _dispatch_password_reset(email)
            flash(RESET_SENT_MESSAGE, "success")
        else:
            flash("Please enter a valid email address.", "error")
    return render_template_string(FORGOT_HTML)


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    email = _read_reset_token(token)
    if not email:
        flash("This reset link is invalid or has expired.", "error")
        return redirect(url_for("auth.forgot_password"))

    if request.method == "POST":
        new_password = request.form.get("password") or ""
        if len(new_password) < 6:
            flash("Password must be at least 6 characters long.", "error")
            return render_template_string(RESET_HTML)

        _set_password(email, generate_password_hash(new_password))
        flash("Password updated. You can log in now.", "success")
        return redirect(url_for("auth.auth_page", mode="login"))

    return render_template_string(RESET_HTML)


@auth_bp.route("/logout")
def logout():
    for k in ("user_email", "user_name", "user_avatar"):
        session.pop(k, None)
    flash("Logged out.", "success")
    return redirect("/")