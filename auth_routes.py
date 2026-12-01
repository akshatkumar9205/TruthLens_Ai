import hashlib
import json
import os
import random
import smtplib
import ssl
import time
from email.message import EmailMessage
from functools import wraps

import requests                                              # used to call the Brevo email API
from dotenv import load_dotenv                               # make sure .env is read before we look for DATABASE_URL
from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import psycopg                                           # PostgreSQL driver (for Neon)
except ImportError:
    psycopg = None

load_dotenv()

auth_bp = Blueprint("auth", __name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
USERS_FILE = os.path.join(BASE_DIR, "users.json")            # only used if DATABASE_URL is not set
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
RESET_TOKEN_TTL_SECONDS = 15 * 60
RESET_COOLDOWN = {}  # email -> time of the last reset request (stops email spam)
RESET_COOLDOWN_SECONDS = 60
RESET_SENT_MESSAGE = (
    "If this email is registered, a password reset link has been sent. "
    "Please check your spam folder too."
)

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


# ---------- User storage: Neon database, or users.json as a fallback ----------
def _db():
    """Open a database connection and make sure the users table exists."""
    global _TABLE_READY
    if psycopg is None:
        raise RuntimeError("psycopg is not installed. Run: py -m pip install \"psycopg[binary]\"")
    conn = psycopg.connect(DATABASE_URL, connect_timeout=15, prepare_threshold=None)  # Neon may need a few seconds to wake up
    try:
        if not _TABLE_READY:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS users ("
                "email TEXT PRIMARY KEY, "
                "password_hash TEXT NOT NULL, "
                "created_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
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


def _get_user(email):
    """Return {"password_hash": ...} for this email, or None if there is no such account."""
    if not DATABASE_URL:
        return _load_users().get(email)
    try:
        with _db() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE email = %s", (email,)).fetchone()
    except Exception as exc:
        print("Database error (get user):", exc)
        raise StorageError() from exc
    return {"password_hash": row[0]} if row else None


def _create_user(email, password_hash):
    """Create an account. Returns False if the email is already registered."""
    if not DATABASE_URL:
        users = _load_users()
        if email in users:
            return False
        users[email] = {"password_hash": password_hash}
        _save_users(users)
        return True
    try:
        with _db() as conn:
            cur = conn.execute(
                "INSERT INTO users (email, password_hash) VALUES (%s, %s) ON CONFLICT (email) DO NOTHING",
                (email, password_hash),
            )
            return cur.rowcount == 1
    except Exception as exc:
        print("Database error (create user):", exc)
        raise StorageError() from exc


def _set_password(email, password_hash):
    if not DATABASE_URL:
        users = _load_users()
        if email in users:
            users[email]["password_hash"] = password_hash
            _save_users(users)
        return
    try:
        with _db() as conn:
            conn.execute("UPDATE users SET password_hash = %s WHERE email = %s", (password_hash, email))
    except Exception as exc:
        print("Database error (set password):", exc)
        raise StorageError() from exc


def _generate_captcha():
    a = random.randint(2, 9)
    b = random.randint(2, 9)
    op = random.choice(["+", "-"])
    if op == "-" and a < b:
        a, b = b, a
    answer = str(a + b if op == "+" else a - b)
    session["captcha_answer"] = answer
    return f"{a} {op} {b} = ?"


# ---------- Reset links: signed with SECRET_KEY, so they survive server restarts ----------
def _reset_serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="password-reset")


def _password_stamp(password_hash: str) -> str:
    # A short fingerprint of the current password. It changes when the password changes,
    # which makes a link stop working after it has been used once.
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]


def _read_reset_token(token: str):
    """Return the email if the link is valid, unexpired and unused. Otherwise None."""
    try:
        data = _reset_serializer().loads(token, max_age=RESET_TOKEN_TTL_SECONDS)
    except BadSignature:                                     # tampered with, or older than 15 minutes
        return None
    if not isinstance(data, dict) or not isinstance(data.get("e"), str):
        return None
    user = _get_user(data["e"])
    if not user or _password_stamp(user["password_hash"]) != data.get("p"):
        return None                                          # account missing, or password already changed
    return data["e"]


def _create_reset_link(email: str, password_hash: str) -> str:
    token = _reset_serializer().dumps({"e": email, "p": _password_stamp(password_hash)})
    path = url_for("auth.reset_password", token=token)       # e.g. /reset-password/abc123
    base = os.getenv("BASE_URL", "").strip().rstrip("/")     # your real site address, set on Render
    if base:
        return base + path                                   # fixed address, can't be faked by a forged Host header
    return url_for("auth.reset_password", token=token, _external=True)   # local testing


def _send_reset_email(to_email: str, reset_url: str) -> None:
    subject = "TruthLens AI - Reset Your Password"
    body = (
        "We received a request to reset your TruthLens AI password.\n\n"
        f"Click this link to set a new password (valid for 15 minutes):\n{reset_url}\n\n"
        "If you did not request this, you can safely ignore this email."
    )
    smtp_user = os.getenv("SMTP_USER", "").strip()
    mail_from = (os.getenv("MAIL_FROM") or os.getenv("SMTP_FROM") or smtp_user).strip()

    # Option 1: Brevo over HTTPS (works on Render's free plan)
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

    # Option 2: Gmail SMTP (works on your own computer only; Render's free plan blocks it)
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587").strip() or "587")
    smtp_pass = (os.getenv("SMTP_PASS") or os.getenv("SMTP_PASSWORD") or "").replace(" ", "").strip()

    if not smtp_user or not smtp_pass:                       # email isn't set up
        if os.getenv("DEV_PRINT_LINKS") == "1":              # only in your local .env
            print(f"[DEV RESET LINK for {to_email}]: {reset_url}")
        else:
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
    user = _get_user(email)
    if not user:
        return
    now = time.time()
    if now - RESET_COOLDOWN.get(email, 0) < RESET_COOLDOWN_SECONDS:
        return                                               # asked less than a minute ago: skip silently
    RESET_COOLDOWN[email] = now
    reset_url = _create_reset_link(email, user["password_hash"])
    try:
        _send_reset_email(email, reset_url)
    except Exception as exc:
        print(f"[ERROR sending reset email to {email}]: {exc}")
        RESET_COOLDOWN.pop(email, None)                      # sending failed, so let them try again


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
    return jsonify({
        "captcha_question": _generate_captcha(),
        "user_email": session.get("user_email"),
    })


@auth_bp.route("/api/auth", methods=["POST"])
def api_auth():
    body = request.get_json(silent=True) or request.form or {}
    action = (body.get("action") or body.get("mode") or "login").strip().lower()
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    captcha_input = str(body.get("captcha") or "").strip()
    expected_captcha = session.pop("captcha_answer", None)

    if action == "forgot":
        if not email or "@" not in email:
            return jsonify({"ok": False, "error": "Please enter a valid email address."}), 400
        _dispatch_password_reset(email)
        return jsonify({
            "ok": True,
            "message": RESET_SENT_MESSAGE,
        })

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
        if not _create_user(email, generate_password_hash(password)):
            return jsonify({
                "ok": False,
                "error": "An account with this email already exists. Please log in.",
                "captcha_question": _generate_captcha(),
            }), 400
        session["user_email"] = email
        return jsonify({"ok": True, "user_email": email, "message": "Account created and logged in."})

    user = _get_user(email)
    if user and check_password_hash(user["password_hash"], password):
        session["user_email"] = email
        return jsonify({"ok": True, "user_email": email, "message": "Login successful."})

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
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        captcha_input = (request.form.get("captcha") or "").strip()
        expected_captcha = session.pop("captcha_answer", None)

        if not expected_captcha or captcha_input != expected_captcha:
            flash("Incorrect captcha. Please try a new captcha.", "error")
            return render_template_string(AUTH_HTML, mode=mode, captcha_question=_generate_captcha())

        if mode == "signup":
            if len(password) < 6:
                flash("Password must be at least 6 characters long.", "error")
            elif not _create_user(email, generate_password_hash(password)):
                flash("An account with this email already exists. Please log in.", "error")
                mode = "login"
            else:
                session["user_email"] = email
                flash("Account created and logged in.", "success")
                return redirect("/")
        else:
            user = _get_user(email)
            if user and check_password_hash(user["password_hash"], password):
                session["user_email"] = email
                flash("Login successful.", "success")
                return redirect("/")
            flash("Invalid email or password.", "error")

    return render_template_string(AUTH_HTML, mode=mode, captcha_question=_generate_captcha())


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        if email and "@" in email:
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
    session.pop("user_email", None)
    flash("Logged out.", "success")
    return redirect("/")