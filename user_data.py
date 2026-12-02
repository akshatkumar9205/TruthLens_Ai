"""user_data.py - saves each user's profile, check history, news history and reports.

Uses your Neon database when DATABASE_URL is set. Otherwise it uses a local file (user_data.json),
which is fine for testing on your own computer but is wiped on Render's free plan.
"""
import base64
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from dotenv import load_dotenv                               # read .env before looking for DATABASE_URL

try:
    import psycopg                                           # PostgreSQL driver (same one auth_routes.py uses)
except ImportError:
    psycopg = None

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "user_data.json")         # only used when DATABASE_URL is not set
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

MAX_CHECKS = 200                                             # per user; the oldest ones are removed automatically
MAX_NEWS = 200
INPUT_TYPES = {"text", "link", "image"}

_LOCK = threading.Lock()                                     # stops two requests writing the JSON file at once
_TABLES_READY = False


class DataError(Exception):
    """Raised when the database can't be reached or a query fails."""


# ---------- Small helpers ----------
def clean(text, limit):
    """Remove control characters, trim spaces and cut to a maximum length."""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(text or ""))
    return text.strip()[:limit]


def default_name(email):
    """Name used until the person picks their own: the part of the email before the @."""
    local = (email or "").split("@")[0]
    name = re.sub(r"[._+\-]+", " ", local).strip().title()
    return name[:40] or "Friend"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


# ---------- Neon (PostgreSQL) connection ----------
_SCHEMA = [
    "CREATE TABLE IF NOT EXISTS profiles ("
    "email TEXT PRIMARY KEY, display_name TEXT NOT NULL DEFAULT '', "
    "avatar BYTEA, avatar_mime TEXT, updated_at BIGINT NOT NULL DEFAULT 0)",

    "CREATE TABLE IF NOT EXISTS check_history ("
    "id BIGSERIAL PRIMARY KEY, email TEXT NOT NULL, claim TEXT NOT NULL, source_url TEXT, "
    "input_type TEXT NOT NULL DEFAULT 'text', result JSONB NOT NULL, "
    "created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS check_history_email_idx ON check_history (email, id DESC)",

    "CREATE TABLE IF NOT EXISTS news_history ("
    "id BIGSERIAL PRIMARY KEY, email TEXT NOT NULL, title TEXT NOT NULL, source TEXT, link TEXT NOT NULL, "
    "published TEXT, read_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE (email, link))",

    "CREATE TABLE IF NOT EXISTS reports ("
    "id BIGSERIAL PRIMARY KEY, email TEXT NOT NULL, check_id BIGINT, category TEXT NOT NULL, comment TEXT, "
    "original_text TEXT, corrected_text TEXT, verdict_shown TEXT, status TEXT NOT NULL DEFAULT 'open', "
    "created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS reports_email_idx ON reports (email, id DESC)",
]


def _db():
    """Open a database connection and make sure our tables exist."""
    global _TABLES_READY
    if psycopg is None:
        raise RuntimeError('psycopg is not installed. Run: py -m pip install "psycopg[binary]"')
    conn = psycopg.connect(DATABASE_URL, connect_timeout=15, prepare_threshold=None)   # Neon may need a moment to wake up
    try:
        if not _TABLES_READY:
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.commit()
            _TABLES_READY = True
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def _conn():
    """Use like:  with _conn() as conn: ...   Any database problem becomes a DataError."""
    try:
        with _db() as conn:                                  # commits when the block ends, closes the connection
            yield conn
    except Exception as exc:
        print("Database error:", exc)
        raise DataError() from exc


# ---------- Local JSON file (used only when DATABASE_URL is not set) ----------
def _read_json():
    data = {}
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            data = {}
    for key, default in (("profiles", {}), ("checks", []), ("news", []), ("reports", []), ("seq", 0)):
        data.setdefault(key, default)
    return data


def _write_json(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)


def _next_id(data):
    data["seq"] += 1
    return data["seq"]


# ======================================================================
# Profile: display name + photo
# ======================================================================
def get_profile(email):
    """Return {name, has_photo, version}. Works even if the person never saved a profile."""
    name, has_photo, version = "", False, 0
    if DATABASE_URL:
        with _conn() as conn:
            row = conn.execute(
                "SELECT display_name, avatar IS NOT NULL, updated_at FROM profiles WHERE email = %s", (email,)
            ).fetchone()
        if row:
            name, has_photo, version = row[0], bool(row[1]), int(row[2])
    else:
        with _LOCK:
            p = _read_json()["profiles"].get(email)
        if p:
            name, has_photo, version = p.get("name", ""), bool(p.get("avatar_b64")), int(p.get("updated", 0))
    return {"name": name or default_name(email), "has_photo": has_photo, "version": version}


def save_profile(email, name, avatar_bytes=None, remove_avatar=False):
    name = clean(name, 40)
    stamp = int(time.time())                                 # also used to refresh the browser's cached picture
    if DATABASE_URL:
        with _conn() as conn:
            conn.execute(
                "INSERT INTO profiles (email, display_name, updated_at) VALUES (%s, %s, %s) "
                "ON CONFLICT (email) DO UPDATE SET display_name = EXCLUDED.display_name, updated_at = EXCLUDED.updated_at",
                (email, name, stamp),
            )
            if avatar_bytes:
                conn.execute("UPDATE profiles SET avatar = %s, avatar_mime = 'image/jpeg' WHERE email = %s",
                             (avatar_bytes, email))
            elif remove_avatar:
                conn.execute("UPDATE profiles SET avatar = NULL, avatar_mime = NULL WHERE email = %s", (email,))
        return
    with _LOCK:
        data = _read_json()
        p = data["profiles"].setdefault(email, {})
        p["name"], p["updated"] = name, stamp
        if avatar_bytes:
            p["avatar_b64"] = base64.b64encode(avatar_bytes).decode("ascii")
        elif remove_avatar:
            p.pop("avatar_b64", None)
        _write_json(data)


def get_avatar(email):
    """Return (bytes, mime) for the person's photo, or None if they have not uploaded one."""
    if DATABASE_URL:
        with _conn() as conn:
            row = conn.execute(
                "SELECT avatar, avatar_mime FROM profiles WHERE email = %s AND avatar IS NOT NULL", (email,)
            ).fetchone()
        return (bytes(row[0]), row[1] or "image/jpeg") if row else None
    with _LOCK:
        p = _read_json()["profiles"].get(email) or {}
    if p.get("avatar_b64"):
        return base64.b64decode(p["avatar_b64"]), "image/jpeg"
    return None


# ======================================================================
# Analyzer history
# ======================================================================
def add_check(email, claim, source_url, input_type, result):
    """Save one finished check. Returns its id."""
    claim = clean(claim, 2000)
    source_url = clean(source_url, 2000) or None
    if input_type not in INPUT_TYPES:
        input_type = "text"
    if DATABASE_URL:
        with _conn() as conn:
            new_id = conn.execute(
                "INSERT INTO check_history (email, claim, source_url, input_type, result) "
                "VALUES (%s, %s, %s, %s, %s::jsonb) RETURNING id",
                (email, claim, source_url, input_type, json.dumps(result)),
            ).fetchone()[0]
            conn.execute(                                    # keep only the newest MAX_CHECKS
                "DELETE FROM check_history WHERE email = %s AND id NOT IN "
                "(SELECT id FROM check_history WHERE email = %s ORDER BY id DESC LIMIT %s)",
                (email, email, MAX_CHECKS),
            )
        return new_id
    with _LOCK:
        data = _read_json()
        new_id = _next_id(data)
        data["checks"].append({"id": new_id, "email": email, "claim": claim, "source_url": source_url,
                               "input_type": input_type, "result": result, "created_at": _now()})
        mine = [c for c in data["checks"] if c["email"] == email]
        if len(mine) > MAX_CHECKS:
            drop = {c["id"] for c in sorted(mine, key=lambda c: c["id"])[:len(mine) - MAX_CHECKS]}
            data["checks"] = [c for c in data["checks"] if c["id"] not in drop]
        _write_json(data)
    return new_id


def list_checks(email, limit=50, light=False):
    """Newest first. light=True returns only the verdict (cheaper; used by the dashboard)."""
    if DATABASE_URL:
        result_sql = "jsonb_build_object('verdict', result->>'verdict')" if light else "result"
        with _conn() as conn:
            rows = conn.execute(
                "SELECT id, claim, source_url, input_type, " + result_sql + ", created_at "
                "FROM check_history WHERE email = %s ORDER BY id DESC LIMIT %s", (email, limit)
            ).fetchall()
        return [{"id": r[0], "claim": r[1], "source_url": r[2], "input_type": r[3],
                 "result": r[4], "created_at": _iso(r[5])} for r in rows]
    with _LOCK:
        rows = [c for c in _read_json()["checks"] if c["email"] == email]
    rows.sort(key=lambda c: c["id"], reverse=True)
    out = []
    for c in rows[:limit]:
        item = {k: c.get(k) for k in ("id", "claim", "source_url", "input_type", "created_at")}
        item["result"] = {"verdict": c["result"].get("verdict")} if light else c["result"]
        out.append(item)
    return out


def get_check(email, check_id):
    """One saved check, or None. Only returns it if it belongs to this person."""
    if DATABASE_URL:
        with _conn() as conn:
            r = conn.execute(
                "SELECT id, claim, source_url, input_type, result, created_at "
                "FROM check_history WHERE email = %s AND id = %s", (email, check_id)
            ).fetchone()
        return ({"id": r[0], "claim": r[1], "source_url": r[2], "input_type": r[3],
                 "result": r[4], "created_at": _iso(r[5])} if r else None)
    with _LOCK:
        for c in _read_json()["checks"]:
            if c["email"] == email and c["id"] == check_id:
                return dict(c)
    return None


def delete_check(email, check_id):
    if DATABASE_URL:
        with _conn() as conn:
            conn.execute("DELETE FROM check_history WHERE email = %s AND id = %s", (email, check_id))
        return
    with _LOCK:
        data = _read_json()
        data["checks"] = [c for c in data["checks"] if not (c["email"] == email and c["id"] == check_id)]
        _write_json(data)


def clear_checks(email):
    if DATABASE_URL:
        with _conn() as conn:
            conn.execute("DELETE FROM check_history WHERE email = %s", (email,))
        return
    with _LOCK:
        data = _read_json()
        data["checks"] = [c for c in data["checks"] if c["email"] != email]
        _write_json(data)


# ======================================================================
# News history (articles the person opened)
# ======================================================================
def add_news_read(email, title, source, link, published):
    title, source, link, published = clean(title, 300), clean(source, 120), clean(link, 2000), clean(published, 80)
    if DATABASE_URL:
        with _conn() as conn:
            conn.execute(
                "INSERT INTO news_history (email, title, source, link, published) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (email, link) DO UPDATE SET read_at = now(), title = EXCLUDED.title",
                (email, title, source, link, published),
            )
            conn.execute(
                "DELETE FROM news_history WHERE email = %s AND id NOT IN "
                "(SELECT id FROM news_history WHERE email = %s ORDER BY read_at DESC, id DESC LIMIT %s)",
                (email, email, MAX_NEWS),
            )
        return
    with _LOCK:
        data = _read_json()
        for n in data["news"]:
            if n["email"] == email and n["link"] == link:    # same article again: just update the time
                n["read_at"], n["title"] = _now(), title
                break
        else:
            data["news"].append({"id": _next_id(data), "email": email, "title": title, "source": source,
                                 "link": link, "published": published, "read_at": _now()})
        mine = sorted((n for n in data["news"] if n["email"] == email), key=lambda n: n["read_at"])
        if len(mine) > MAX_NEWS:
            drop = {n["id"] for n in mine[:len(mine) - MAX_NEWS]}
            data["news"] = [n for n in data["news"] if n["id"] not in drop]
        _write_json(data)


def list_news(email, limit=100):
    if DATABASE_URL:
        with _conn() as conn:
            rows = conn.execute(
                "SELECT id, title, source, link, published, read_at FROM news_history "
                "WHERE email = %s ORDER BY read_at DESC, id DESC LIMIT %s", (email, limit)
            ).fetchall()
        return [{"id": r[0], "title": r[1], "source": r[2], "link": r[3], "published": r[4],
                 "read_at": _iso(r[5])} for r in rows]
    with _LOCK:
        rows = [n for n in _read_json()["news"] if n["email"] == email]
    rows.sort(key=lambda n: n["read_at"], reverse=True)
    return [{k: n.get(k) for k in ("id", "title", "source", "link", "published", "read_at")} for n in rows[:limit]]


def count_news(email):
    if DATABASE_URL:
        with _conn() as conn:
            return conn.execute("SELECT count(*) FROM news_history WHERE email = %s", (email,)).fetchone()[0]
    with _LOCK:
        return sum(1 for n in _read_json()["news"] if n["email"] == email)


def delete_news(email, news_id):
    if DATABASE_URL:
        with _conn() as conn:
            conn.execute("DELETE FROM news_history WHERE email = %s AND id = %s", (email, news_id))
        return
    with _LOCK:
        data = _read_json()
        data["news"] = [n for n in data["news"] if not (n["email"] == email and n["id"] == news_id)]
        _write_json(data)


def clear_news(email):
    if DATABASE_URL:
        with _conn() as conn:
            conn.execute("DELETE FROM news_history WHERE email = %s", (email,))
        return
    with _LOCK:
        data = _read_json()
        data["news"] = [n for n in data["news"] if n["email"] != email]
        _write_json(data)


# ======================================================================
# Reports (wrong results, image-to-text mistakes ...)
# ======================================================================
def add_report(email, check_id, category, comment, original_text, corrected_text, verdict_shown):
    comment, original_text = clean(comment, 500), clean(original_text, 2000)
    corrected_text, verdict_shown = clean(corrected_text, 2000), clean(verdict_shown, 30)
    if DATABASE_URL:
        with _conn() as conn:
            return conn.execute(
                "INSERT INTO reports (email, check_id, category, comment, original_text, corrected_text, verdict_shown) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (email, check_id, category, comment, original_text, corrected_text, verdict_shown),
            ).fetchone()[0]
    with _LOCK:
        data = _read_json()
        new_id = _next_id(data)
        data["reports"].append({"id": new_id, "email": email, "check_id": check_id, "category": category,
                                "comment": comment, "original_text": original_text,
                                "corrected_text": corrected_text, "verdict_shown": verdict_shown,
                                "status": "open", "created_at": _now()})
        _write_json(data)
    return new_id


def list_reports(email, limit=50):
    keys = ("id", "check_id", "category", "comment", "original_text", "corrected_text",
            "verdict_shown", "status", "created_at")
    if DATABASE_URL:
        with _conn() as conn:
            rows = conn.execute(
                "SELECT id, check_id, category, comment, original_text, corrected_text, verdict_shown, status, "
                "created_at FROM reports WHERE email = %s ORDER BY id DESC LIMIT %s", (email, limit)
            ).fetchall()
        return [dict(zip(keys, (r[:-1] + (_iso(r[-1]),)))) for r in rows]
    with _LOCK:
        rows = [r for r in _read_json()["reports"] if r["email"] == email]
    rows.sort(key=lambda r: r["id"], reverse=True)
    return [{k: r.get(k) for k in keys} for r in rows[:limit]]


def count_reports(email):
    if DATABASE_URL:
        with _conn() as conn:
            return conn.execute("SELECT count(*) FROM reports WHERE email = %s", (email,)).fetchone()[0]
    with _LOCK:
        return sum(1 for r in _read_json()["reports"] if r["email"] == email)