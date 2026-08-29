"""
Campus Eats — backend server
-----------------------------
A self-contained REST API + static file server for a campus food-ordering app.

Built with ONLY the Python standard library (http.server, sqlite3, json,
hashlib, urllib) so it runs anywhere with just `python3 app.py` — no pip
install required for the core app.

Optional integrations (off by default, enabled via environment variables):
  - Razorpay test-mode payments  -> RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET
  - Cloudinary image uploads     -> CLOUDINARY_CLOUD_NAME, CLOUDINARY_UPLOAD_PRESET
  - Delivery charge amount       -> DELIVERY_CHARGE (defaults to 25)
See DEPLOY.md / README.md for how to get free credentials for these.

Run:
    cd backend
    python3 app.py
    -> open http://localhost:8000 in your browser

Storage: uses SQLite (backend/campus_eats.db) by default — zero setup,
but on Render's free tier that file gets wiped on every restart, since
free web services have no persistent disk. Set the DATABASE_URL
environment variable to a Postgres connection string (e.g. from a free
Supabase project) to use that instead — nothing else about the app
changes. See DEPLOY.md for exactly how to set this up.

This update changes the schema again (weekly menus, specials, walk-in
billing, order numbers, scheduling) — delete campus_eats.db (if using
SQLite) to get a clean re-seeded database.
See RULES.md for the business rules encoded in this file, and
ARCHITECTURE.md for how the pieces fit together.
"""

import http.server
import socketserver
import sqlite3
import json
import os
import re
import secrets
import hashlib
import hmac
import base64
import uuid
import mimetypes
import posixpath
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone

# --------------------------------------------------------------------------
# Config / paths
# --------------------------------------------------------------------------

PORT = int(os.environ.get("PORT", 8000))
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))


def load_dotenv(path):
    """Tiny stdlib-only .env loader — no python-dotenv dependency needed.
    Real environment variables (e.g. ones Render sets) always win over the
    file, via setdefault. Silently does nothing if the file isn't there."""
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, value)


load_dotenv(os.path.join(BACKEND_DIR, ".env"))
DB_PATH = os.path.join(BACKEND_DIR, "campus_eats.db")
FRONTEND_DIR = os.path.abspath(os.path.join(BACKEND_DIR, "..", "frontend"))

# If DATABASE_URL is set (a Postgres connection string, e.g. from Supabase),
# use that instead of the local SQLite file — this is what makes data survive
# a Render restart. Leave it unset for local dev and nothing changes: the app
# still runs with zero installs, using SQLite, exactly as before.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_POSTGRES = bool(DATABASE_URL)

if USE_POSTGRES:
    import psycopg2
    import psycopg2.extras

VALID_CUSTOMER_ROLES = ("student", "teacher")
VALID_ORDER_TYPES = ("dine_in", "takeaway", "delivery", "walk_in")
VALID_STATUSES = ("scheduled", "placed", "accepted", "preparing", "ready", "completed", "cancelled")
STATUS_TRANSITIONS = {
    "scheduled": {"placed", "accepted", "cancelled"},
    "placed": {"accepted", "cancelled"},
    "accepted": {"preparing", "cancelled"},
    "preparing": {"ready", "cancelled"},
    "ready": {"completed", "cancelled"},
    "completed": set(),
    "cancelled": set(),
}
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

MAX_UPLOAD_BYTES = 6 * 1024 * 1024  # 6MB

RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "").strip()
RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
RAZORPAY_ENABLED = bool(RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET)

CLOUDINARY_CLOUD_NAME = os.environ.get("CLOUDINARY_CLOUD_NAME", "").strip()
CLOUDINARY_UPLOAD_PRESET = os.environ.get("CLOUDINARY_UPLOAD_PRESET", "").strip()
CLOUDINARY_ENABLED = bool(CLOUDINARY_CLOUD_NAME and CLOUDINARY_UPLOAD_PRESET)

try:
    DELIVERY_CHARGE = float(os.environ.get("DELIVERY_CHARGE", "25"))
except ValueError:
    DELIVERY_CHARGE = 25.0


# --------------------------------------------------------------------------
# DB helpers
# --------------------------------------------------------------------------

# Tables with a serial/autoincrement integer "id" primary key — used to know
# which INSERTs can safely get an auto-appended "RETURNING id" under Postgres
# (sessions' primary key is "token", not "id", so it's deliberately excluded).
_TABLES_WITH_SERIAL_ID = {"users", "restaurants", "menu_items", "orders", "order_items", "reviews"}
_INSERT_TABLE_RE = re.compile(r"^\s*INSERT INTO\s+(\w+)", re.IGNORECASE)


class CompatCursor:
    """Wraps a raw sqlite3/psycopg2 cursor so every route in this file can use
    the same code — conn.execute(sql_with_question_marks, params), then
    .fetchone()/.fetchall()/.lastrowid — regardless of which database is
    behind it. See ARCHITECTURE.md for why this exists instead of writing
    every route twice."""

    def __init__(self, raw, use_pg):
        self._raw = raw
        self._pg = use_pg
        self.lastrowid = None

    def execute(self, sql, params=()):
        if self._pg:
            pg_sql = sql.replace("?", "%s")
            match = _INSERT_TABLE_RE.match(pg_sql)
            if match and match.group(1).lower() in _TABLES_WITH_SERIAL_ID and "RETURNING" not in pg_sql.upper():
                pg_sql = pg_sql.rstrip().rstrip(";") + " RETURNING id"
                self._raw.execute(pg_sql, params)
                row = self._raw.fetchone()
                self.lastrowid = row["id"] if row else None
            else:
                self._raw.execute(pg_sql, params)
        else:
            self._raw.execute(sql, params)
            self.lastrowid = self._raw.lastrowid
        return self

    def fetchone(self):
        return self._raw.fetchone()

    def fetchall(self):
        return self._raw.fetchall()

    @property
    def rowcount(self):
        return self._raw.rowcount


class CompatConnection:
    def __init__(self, raw, use_pg):
        self._raw = raw
        self._pg = use_pg

    def execute(self, sql, params=()):
        return CompatCursor(self._raw.cursor(), self._pg).execute(sql, params)

    def executescript(self, script):
        cur = self._raw.cursor()
        if self._pg:
            cur.execute(script)  # a semicolon-separated DDL block runs fine in one call
        else:
            cur.executescript(script)
        return cur

    def cursor(self):
        return CompatCursor(self._raw.cursor(), self._pg)

    def commit(self):
        self._raw.commit()

    def close(self):
        self._raw.close()


def get_db():
    if USE_POSTGRES:
        raw = psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)
        raw.autocommit = False
        return CompatConnection(raw, True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return CompatConnection(conn, False)


def now_dt():
    return datetime.now(timezone.utc)


def now_iso():
    return now_dt().isoformat(timespec="seconds")


def today_weekday():
    """0=Monday .. 6=Sunday, matching DAY_NAMES. Uses server (UTC) date."""
    return now_dt().weekday()


def init_db():
    conn = get_db()
    pk = "SERIAL PRIMARY KEY" if USE_POSTGRES else "INTEGER PRIMARY KEY AUTOINCREMENT"
    conn.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS users (
            id {pk},
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('student','teacher','restaurant')),
            created_at TEXT NOT NULL
        );

        -- 'type' is cafe/mess; weekly_menu_enabled only ever gets set for messes
        -- (enforced in the route, not the schema, so it stays simple to change later).
        CREATE TABLE IF NOT EXISTS restaurants (
            id {pk},
            user_id INTEGER NOT NULL UNIQUE REFERENCES users(id),
            name TEXT NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('cafe','mess')),
            location TEXT,
            description TEXT,
            is_open INTEGER NOT NULL DEFAULT 1,
            image_url TEXT,
            weekly_menu_enabled INTEGER NOT NULL DEFAULT 0
        );

        -- day_of_week: NULL = shown every day. 0-6 (Mon-Sun) = only shown on that
        -- day, used when the owning restaurant has weekly_menu_enabled = 1.
        CREATE TABLE IF NOT EXISTS menu_items (
            id {pk},
            restaurant_id INTEGER NOT NULL REFERENCES restaurants(id),
            name TEXT NOT NULL,
            price REAL NOT NULL,
            category TEXT DEFAULT 'General',
            veg INTEGER NOT NULL DEFAULT 1,
            available INTEGER NOT NULL DEFAULT 1,
            image_url TEXT,
            day_of_week INTEGER,
            is_special INTEGER NOT NULL DEFAULT 0
        );

        -- order_type / status are validated in Python (see VALID_ORDER_TYPES /
        -- VALID_STATUSES) rather than SQL CHECK constraints, so adding new
        -- values later never requires a schema migration.
        -- customer_id is nullable to support walk-in/offline billing, which
        -- has no linked customer account.
        CREATE TABLE IF NOT EXISTS orders (
            id {pk},
            order_number INTEGER NOT NULL,
            customer_id INTEGER REFERENCES users(id),
            restaurant_id INTEGER NOT NULL REFERENCES restaurants(id),
            order_type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'placed',
            total REAL NOT NULL,
            delivery_charge REAL NOT NULL DEFAULT 0,
            delivery_address TEXT,
            payment_status TEXT NOT NULL DEFAULT 'unpaid',
            razorpay_order_id TEXT,
            razorpay_payment_id TEXT,
            scheduled_for TEXT,
            note TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS order_items (
            id {pk},
            order_id INTEGER NOT NULL REFERENCES orders(id),
            menu_item_id INTEGER,
            name TEXT NOT NULL,
            price REAL NOT NULL,
            qty INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS reviews (
            id {pk},
            order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
            customer_id INTEGER NOT NULL REFERENCES users(id),
            restaurant_id INTEGER NOT NULL REFERENCES restaurants(id),
            rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
            comment TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL
        );
        """
    )
    conn.commit()

    # "Fresh" = no users yet, regardless of which database this is. Works the
    # same way whether this is a brand-new SQLite file or a brand-new (or
    # freshly-cleared) Postgres database — no filesystem check needed, which
    # matters since a Postgres database has no local file to check for.
    row = conn.execute("SELECT COUNT(*) c FROM users").fetchone()
    if row["c"] == 0:
        seed_demo_data(conn)

    conn.close()


def hash_password(password, salt=None):
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"{salt}${dk.hex()}"


def verify_password(password, stored):
    try:
        salt, hashval = stored.split("$")
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return secrets.compare_digest(dk.hex(), hashval)


def seed_demo_data(conn):
    """Populate a few demo campus cafes/messes + accounts so the app is usable immediately."""
    cur = conn.cursor()

    def make_user(name, email, password, role):
        cur.execute(
            "INSERT INTO users (name, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
            (name, email, hash_password(password), role, now_iso()),
        )
        return cur.lastrowid

    def make_restaurant(owner_id, name, type_, location, description, weekly_menu_enabled=0):
        cur.execute(
            "INSERT INTO restaurants (user_id, name, type, location, description, weekly_menu_enabled) VALUES (?,?,?,?,?,?)",
            (owner_id, name, type_, location, description, weekly_menu_enabled),
        )
        return cur.lastrowid

    def make_item(rid, name, price, category, veg=1, available=1, day_of_week=None, is_special=0):
        cur.execute(
            """INSERT INTO menu_items (restaurant_id, name, price, category, veg, available, day_of_week, is_special)
               VALUES (?,?,?,?,?,?,?,?)""",
            (rid, name, price, category, veg, available, day_of_week, is_special),
        )

    # demo customer accounts
    student_id = make_user("Aisha Khan", "student@campus.edu", "password123", "student")
    make_user("Dr. Rao", "teacher@campus.edu", "password123", "teacher")

    # Cafe Mocha — regular fixed menu, one item marked as today's special
    owner1 = make_user("Cafe Mocha Owner", "mocha@campus.edu", "password123", "restaurant")
    r1 = make_restaurant(owner1, "Cafe Mocha", "cafe", "Student Center, Ground Floor", "Coffee, quick bites & sandwiches.")
    make_item(r1, "Cappuccino", 60, "Beverages")
    make_item(r1, "Cold Coffee", 80, "Beverages", is_special=1)
    make_item(r1, "Veg Grilled Sandwich", 90, "Snacks")
    make_item(r1, "Chicken Sandwich", 120, "Snacks", veg=0)
    make_item(r1, "French Fries", 70, "Snacks")
    make_item(r1, "Chocolate Brownie", 65, "Desserts")

    # Main Mess — weekly menu ON, different items each day of the week
    owner2 = make_user("Main Mess Owner", "mainmess@campus.edu", "password123", "restaurant")
    r2 = make_restaurant(owner2, "Main Mess", "mess", "Hostel Block A", "Daily thali & staple meals for students.", weekly_menu_enabled=1)
    weekly_plan = {
        0: [("Veg Thali", 90, "Meals", 1), ("Dal Rice", 60, "Meals", 1)],                      # Monday
        1: [("Chicken Curry + Rice", 130, "Meals", 0), ("Roti (2 pc)", 20, "Sides", 1)],        # Tuesday
        2: [("Veg Thali", 90, "Meals", 1), ("Curd Rice", 50, "Meals", 1)],                      # Wednesday
        3: [("Rajma Chawal", 85, "Meals", 1), ("Roti (2 pc)", 20, "Sides", 1)],                 # Thursday
        4: [("Egg Curry + Rice", 100, "Meals", 0), ("Dal Rice", 60, "Meals", 1)],                # Friday
        5: [("Chole Bhature", 95, "Meals", 1), ("Curd Rice", 50, "Meals", 1)],                  # Saturday
        6: [("Sunday Special Biryani", 140, "Meals", 0), ("Raita", 30, "Sides", 1)],            # Sunday
    }
    for day_idx, items in weekly_plan.items():
        for i, (name, price, category, veg) in enumerate(items):
            make_item(r2, name, price, category, veg=veg, day_of_week=day_idx, is_special=(1 if day_idx == 6 and i == 0 else 0))

    # South Court Cafe — regular fixed menu
    owner3 = make_user("South Court Owner", "southcourt@campus.edu", "password123", "restaurant")
    r3 = make_restaurant(owner3, "South Court Cafe", "cafe", "Academic Block C, Near Library", "Dosas, idlis & filter coffee.")
    make_item(r3, "Masala Dosa", 70, "South Indian")
    make_item(r3, "Idli Sambar (4pc)", 50, "South Indian")
    make_item(r3, "Filter Coffee", 30, "Beverages")
    make_item(r3, "Veg Uttapam", 65, "South Indian")

    # a demo completed order + review so ratings aren't empty on first run
    cur.execute(
        """INSERT INTO orders (order_number, customer_id, restaurant_id, order_type, status, total, delivery_charge,
                                payment_status, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (1, student_id, r1, "dine_in", "completed", 140, 0, "paid", now_iso(), now_iso()),
    )
    demo_order_id = cur.lastrowid
    cur.execute(
        "INSERT INTO order_items (order_id, menu_item_id, name, price, qty) VALUES (?,?,?,?,?)",
        (demo_order_id, None, "Cappuccino", 60, 1),
    )
    cur.execute(
        "INSERT INTO reviews (order_id, customer_id, restaurant_id, rating, comment, created_at) VALUES (?,?,?,?,?,?)",
        (demo_order_id, student_id, r1, 5, "Great coffee, quick service between classes.", now_iso()),
    )

    conn.commit()


# --------------------------------------------------------------------------
# External integrations (all pure stdlib — urllib instead of `requests`)
# --------------------------------------------------------------------------

def razorpay_create_order(amount_rupees, receipt):
    url = "https://api.razorpay.com/v1/orders"
    payload = json.dumps({
        "amount": int(round(amount_rupees * 100)),  # paise
        "currency": "INR",
        "receipt": receipt,
    }).encode("utf-8")
    auth = base64.b64encode(f"{RAZORPAY_KEY_ID}:{RAZORPAY_KEY_SECRET}".encode()).decode()
    req = urllib.request.Request(
        url, data=payload, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Basic {auth}"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def verify_razorpay_signature(razorpay_order_id, razorpay_payment_id, razorpay_signature):
    payload = f"{razorpay_order_id}|{razorpay_payment_id}".encode("utf-8")
    expected = hmac.new(RAZORPAY_KEY_SECRET.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, razorpay_signature or "")


def cloudinary_upload(file_bytes, filename, content_type):
    boundary = uuid.uuid4().hex
    parts = []
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="upload_preset"\r\n\r\n{CLOUDINARY_UPLOAD_PRESET}\r\n'.encode("utf-8")
    )
    safe_filename = (filename or "upload").replace('"', "")
    parts.append(
        (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe_filename}"\r\n'
         f'Content-Type: {content_type or "application/octet-stream"}\r\n\r\n').encode("utf-8")
        + file_bytes
        + b"\r\n"
    )
    parts.append(f'--{boundary}--\r\n'.encode("utf-8"))
    body = b"".join(parts)

    url = f"https://api.cloudinary.com/v1_1/{CLOUDINARY_CLOUD_NAME}/image/upload"
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_multipart_form(content_type_header, body):
    if not content_type_header or "multipart/form-data" not in content_type_header:
        return {}
    boundary = None
    for piece in content_type_header.split(";"):
        piece = piece.strip()
        if piece.startswith("boundary="):
            boundary = piece[len("boundary="):].strip('"')
    if not boundary:
        return {}

    boundary_bytes = ("--" + boundary).encode("utf-8")
    fields = {}
    for segment in body.split(boundary_bytes):
        segment = segment.strip(b"\r\n")
        if not segment or segment == b"--":
            continue
        if b"\r\n\r\n" not in segment:
            continue
        header_blob, _, data = segment.partition(b"\r\n\r\n")
        if data.endswith(b"\r\n"):
            data = data[:-2]
        name, filename, ctype = None, None, "application/octet-stream"
        for line in header_blob.decode("utf-8", errors="ignore").split("\r\n"):
            low = line.lower()
            if low.startswith("content-disposition"):
                for bit in line.split(";"):
                    bit = bit.strip()
                    if bit.startswith("name="):
                        name = bit[len("name="):].strip('"')
                    elif bit.startswith("filename="):
                        filename = bit[len("filename="):].strip('"')
            elif low.startswith("content-type"):
                ctype = line.split(":", 1)[1].strip()
        if name:
            fields[name] = {"data": data, "filename": filename, "content_type": ctype}
    return fields


# --------------------------------------------------------------------------
# Domain helpers
# --------------------------------------------------------------------------

def user_public_dict(row, restaurant=None):
    d = {"id": row["id"], "name": row["name"], "email": row["email"], "role": row["role"]}
    if restaurant is not None:
        d["restaurant"] = dict(restaurant)
    return d


def get_user_by_token(conn, token):
    if not token:
        return None
    return conn.execute(
        """SELECT users.* FROM sessions
           JOIN users ON users.id = sessions.user_id
           WHERE sessions.token = ?""",
        (token,),
    ).fetchone()


def restaurant_rating_summary(conn, restaurant_id):
    row = conn.execute(
        "SELECT COUNT(*) AS c, AVG(rating) AS a FROM reviews WHERE restaurant_id = ?", (restaurant_id,)
    ).fetchone()
    count = row["c"] or 0
    # AVG() over an integer column returns a Decimal under Postgres (vs. a plain
    # float under SQLite) — Decimal isn't JSON-serializable, so it's converted
    # to float explicitly here before rounding, regardless of which DB is in use.
    avg = round(float(row["a"]), 1) if row["a"] is not None else None
    return avg, count


def crowd_info(conn, restaurant_id, is_open):
    """
    Rough live "how busy is it" estimate built from three signals:
      - current backlog: orders that are in the kitchen pipeline right now
      - recent throughput: how many orders this place has finished in the
        last 30 minutes (a stand-in for "orders completed per minute")
      - a conservative fallback rate so a quiet morning doesn't produce a
        divide-by-zero / infinite wait
    See RULES.md for the exact thresholds and formula.
    """
    if not is_open:
        return {"level": "offline", "label": "⚫ Offline", "wait_minutes": None}

    active = conn.execute(
        "SELECT COUNT(*) c FROM orders WHERE restaurant_id=? AND status IN ('placed','accepted','preparing','ready')",
        (restaurant_id,),
    ).fetchone()["c"]

    window_start = (now_dt() - timedelta(minutes=30)).isoformat(timespec="seconds")
    completed_recent = conn.execute(
        "SELECT COUNT(*) c FROM orders WHERE restaurant_id=? AND status='completed' AND updated_at >= ?",
        (restaurant_id, window_start),
    ).fetchone()["c"]

    rate_per_min = completed_recent / 30.0
    if rate_per_min <= 0:
        rate_per_min = 0.15  # conservative fallback: ~1 order finished every ~7 minutes

    wait_minutes = max(2, min(45, round(active / rate_per_min))) if active > 0 else 0

    if active <= 2:
        level, label = "low", "🟢 Low crowd"
    elif active <= 5:
        level, label = "moderate", "🟡 Moderate crowd"
    else:
        level, label = "busy", "🔴 Very busy"

    return {"level": level, "label": label, "wait_minutes": wait_minutes}


def next_order_number(conn, restaurant_id):
    """Per-restaurant, resets daily — like a token/counter number, not the DB row id."""
    today_str = now_dt().date().isoformat()
    row = conn.execute(
        "SELECT COUNT(*) c FROM orders WHERE restaurant_id=? AND substr(created_at,1,10)=?",
        (restaurant_id, today_str),
    ).fetchone()
    return row["c"] + 1


def promote_due_scheduled_orders(conn, restaurant_id=None):
    """Lazily flips 'scheduled' orders to 'placed' once their scheduled time arrives.
    Called at the top of read routes instead of running a background thread —
    simple and sufficient at this scale (see ARCHITECTURE.md)."""
    if restaurant_id is not None:
        conn.execute(
            """UPDATE orders SET status='placed', updated_at=?
               WHERE status='scheduled' AND restaurant_id=? AND scheduled_for IS NOT NULL AND scheduled_for <= ?""",
            (now_iso(), restaurant_id, now_iso()),
        )
    else:
        conn.execute(
            """UPDATE orders SET status='placed', updated_at=?
               WHERE status='scheduled' AND scheduled_for IS NOT NULL AND scheduled_for <= ?""",
            (now_iso(), now_iso()),
        )
    conn.commit()


class ApiError(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------

ROUTES = []


def route(method, pattern):
    regex = re.compile("^" + pattern + "$")

    def deco(fn):
        ROUTES.append((method, regex, fn))
        return fn

    return deco


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "CampusEats/3.0"

    def _send_json(self, status, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _read_raw_body(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length == 0:
            return b""
        if length > MAX_UPLOAD_BYTES:
            raise ApiError(413, f"Upload too large (max {MAX_UPLOAD_BYTES // (1024*1024)}MB)")
        return self.rfile.read(length)

    def _read_json_body(self):
        raw = self._read_raw_body()
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            raise ApiError(400, "Malformed JSON body")

    def _auth_user(self, conn):
        auth = self.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else None
        user = get_user_by_token(conn, token)
        if not user:
            raise ApiError(401, "Not authenticated")
        return user

    def _require_role(self, user, *roles):
        if user["role"] not in roles:
            raise ApiError(403, "Not allowed for this account type")

    def _dispatch(self, method):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path.startswith("/api/"):
            for m, regex, fn in ROUTES:
                if m != method:
                    continue
                match = regex.match(path)
                if match:
                    conn = get_db()
                    try:
                        fn(self, conn, query, *match.groups())
                    except ApiError as e:
                        self._send_json(e.status, {"error": e.message})
                    except urllib.error.HTTPError as e:
                        detail = e.read().decode("utf-8", errors="ignore")
                        self._send_json(502, {"error": f"Upstream service error: {detail[:300]}"})
                    except urllib.error.URLError as e:
                        self._send_json(502, {"error": f"Could not reach upstream service: {e.reason}"})
                    except Exception as e:  # pragma: no cover
                        self._send_json(500, {"error": f"Server error: {e}"})
                    finally:
                        conn.close()
                    return
            self._send_json(404, {"error": "No such API route"})
            return

        if method == "GET":
            self._serve_static(path)
        else:
            self._send_json(404, {"error": "Not found"})

    def _serve_static(self, path):
        path = urllib.parse.unquote(path)
        if path == "/":
            path = "/index.html"

        normalized = posixpath.normpath(path).lstrip("/")
        parts = [p for p in normalized.split("/") if p not in ("", ".", "..")]

        frontend_root = os.path.abspath(FRONTEND_DIR)
        full_path = os.path.abspath(os.path.join(frontend_root, *parts)) if parts else frontend_root

        if not (full_path == frontend_root or full_path.startswith(frontend_root + os.sep)):
            self.send_response(403)
            self.end_headers()
            return
        if not os.path.isfile(full_path):
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not found")
            return
        ctype = mimetypes.guess_type(full_path)[0] or "application/octet-stream"
        with open(full_path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.end_headers()

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))


# --------------------------------------------------------------------------
# Routes: config
# --------------------------------------------------------------------------

@route("GET", r"/api/config")
def get_config(self, conn, query):
    self._send_json(200, {
        "razorpay_enabled": RAZORPAY_ENABLED,
        "razorpay_key_id": RAZORPAY_KEY_ID if RAZORPAY_ENABLED else None,
        "cloudinary_enabled": CLOUDINARY_ENABLED,
        "delivery_charge": DELIVERY_CHARGE,
        "day_names": DAY_NAMES,
        "today_index": today_weekday(),
    })


# --------------------------------------------------------------------------
# Routes: auth
# --------------------------------------------------------------------------

@route("POST", r"/api/signup")
def signup(self, conn, query):
    body = self._read_json_body()
    name = (body.get("name") or "").strip()
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    role = body.get("role") or ""

    if not name or not email or not password or role not in (*VALID_CUSTOMER_ROLES, "restaurant"):
        raise ApiError(400, "name, email, password and a valid role are required")
    if len(password) < 6:
        raise ApiError(400, "Password must be at least 6 characters")

    existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if existing:
        raise ApiError(409, "An account with this email already exists")

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO users (name, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (name, email, hash_password(password), role, now_iso()),
    )
    user_id = cur.lastrowid

    restaurant_row = None
    if role == "restaurant":
        r_name = (body.get("restaurant_name") or "").strip()
        r_type = body.get("restaurant_type") or "cafe"
        r_location = (body.get("location") or "").strip()
        r_description = (body.get("description") or "").strip()
        if not r_name or r_type not in ("cafe", "mess"):
            raise ApiError(400, "restaurant_name and a valid restaurant_type are required")
        cur.execute(
            "INSERT INTO restaurants (user_id, name, type, location, description) VALUES (?,?,?,?,?)",
            (user_id, r_name, r_type, r_location, r_description),
        )
        restaurant_row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (cur.lastrowid,)).fetchone()

    conn.commit()

    token = secrets.token_hex(24)
    conn.execute("INSERT INTO sessions (token, user_id, created_at) VALUES (?,?,?)", (token, user_id, now_iso()))
    conn.commit()

    user_row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    self._send_json(201, {"token": token, "user": user_public_dict(user_row, restaurant_row)})


@route("POST", r"/api/login")
def login(self, conn, query):
    body = self._read_json_body()
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""

    user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if not user or not verify_password(password, user["password_hash"]):
        raise ApiError(401, "Incorrect email or password")

    token = secrets.token_hex(24)
    conn.execute("INSERT INTO sessions (token, user_id, created_at) VALUES (?,?,?)", (token, user["id"], now_iso()))
    conn.commit()

    restaurant_row = None
    if user["role"] == "restaurant":
        restaurant_row = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()

    self._send_json(200, {"token": token, "user": user_public_dict(user, restaurant_row)})


@route("POST", r"/api/logout")
def logout(self, conn, query):
    auth = self.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else None
    if token:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        conn.commit()
    self._send_json(200, {"ok": True})


@route("GET", r"/api/me")
def me(self, conn, query):
    user = self._auth_user(conn)
    restaurant_row = None
    if user["role"] == "restaurant":
        restaurant_row = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()
    self._send_json(200, {"user": user_public_dict(user, restaurant_row)})


# --------------------------------------------------------------------------
# Routes: restaurants & menu
# --------------------------------------------------------------------------

@route("GET", r"/api/restaurants")
def list_restaurants(self, conn, query):
    promote_due_scheduled_orders(conn)
    rows = conn.execute(
        """SELECT r.*, COUNT(m.id) AS item_count
           FROM restaurants r
           LEFT JOIN menu_items m ON m.restaurant_id = r.id AND m.available = 1
           GROUP BY r.id
           ORDER BY r.name"""
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        avg, count = restaurant_rating_summary(conn, r["id"])
        d["avg_rating"] = avg
        d["review_count"] = count
        d["crowd"] = crowd_info(conn, r["id"], r["is_open"])
        out.append(d)
    self._send_json(200, {"restaurants": out})


@route("GET", r"/api/restaurants/(\d+)")
def get_restaurant(self, conn, query, rid):
    promote_due_scheduled_orders(conn, rid)
    r = conn.execute("SELECT * FROM restaurants WHERE id = ?", (rid,)).fetchone()
    if not r:
        raise ApiError(404, "Restaurant not found")

    all_items = conn.execute(
        "SELECT * FROM menu_items WHERE restaurant_id = ? ORDER BY category, name", (rid,)
    ).fetchall()

    weekly_menu = None
    today_idx = today_weekday()
    if r["weekly_menu_enabled"]:
        menu = [dict(i) for i in all_items if i["day_of_week"] == today_idx]
        weekly_menu = {DAY_NAMES[d]: [dict(i) for i in all_items if i["day_of_week"] == d] for d in range(7)}
    else:
        menu = [dict(i) for i in all_items]

    reviews = conn.execute(
        """SELECT reviews.*, users.name AS customer_name
           FROM reviews JOIN users ON users.id = reviews.customer_id
           WHERE reviews.restaurant_id = ?
           ORDER BY reviews.id DESC LIMIT 20""",
        (rid,),
    ).fetchall()
    avg, count = restaurant_rating_summary(conn, rid)

    d = dict(r)
    d["avg_rating"] = avg
    d["review_count"] = count
    d["crowd"] = crowd_info(conn, rid, r["is_open"])
    self._send_json(200, {
        "restaurant": d,
        "menu": menu,
        "weekly_menu": weekly_menu,
        "today_label": DAY_NAMES[today_idx] if r["weekly_menu_enabled"] else None,
        "reviews": [dict(rv) for rv in reviews],
    })


@route("PUT", r"/api/restaurants/me")
def update_my_restaurant(self, conn, query):
    user = self._auth_user(conn)
    self._require_role(user, "restaurant")
    r = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()
    if not r:
        raise ApiError(404, "No restaurant profile found")
    body = self._read_json_body()
    name = body.get("name", r["name"])
    location = body.get("location", r["location"])
    description = body.get("description", r["description"])
    is_open = int(bool(body.get("is_open", r["is_open"])))
    image_url = body.get("image_url", r["image_url"])

    weekly_menu_enabled = r["weekly_menu_enabled"]
    if "weekly_menu_enabled" in body:
        wanted = bool(body["weekly_menu_enabled"])
        if wanted and r["type"] != "mess":
            raise ApiError(400, "Weekly menu is only available for messes")
        weekly_menu_enabled = int(wanted)

    conn.execute(
        "UPDATE restaurants SET name=?, location=?, description=?, is_open=?, image_url=?, weekly_menu_enabled=? WHERE id=?",
        (name, location, description, is_open, image_url, weekly_menu_enabled, r["id"]),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM restaurants WHERE id = ?", (r["id"],)).fetchone()
    self._send_json(200, {"restaurant": dict(updated)})


@route("POST", r"/api/menu-items")
def create_menu_item(self, conn, query):
    user = self._auth_user(conn)
    self._require_role(user, "restaurant")
    r = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()
    if not r:
        raise ApiError(400, "No restaurant profile linked to this account")

    body = self._read_json_body()
    name = (body.get("name") or "").strip()
    try:
        price = float(body.get("price"))
    except (TypeError, ValueError):
        raise ApiError(400, "price must be a number")
    category = (body.get("category") or "General").strip()
    veg = 1 if body.get("veg", True) else 0
    available = 1 if body.get("available", True) else 0
    is_special = 1 if body.get("is_special", False) else 0
    image_url = body.get("image_url")

    day_of_week = None
    if r["weekly_menu_enabled"]:
        day_of_week = body.get("day_of_week")
        if day_of_week is None or not (0 <= int(day_of_week) <= 6):
            raise ApiError(400, "day_of_week (0=Monday..6=Sunday) is required for weekly-menu messes")
        day_of_week = int(day_of_week)

    if not name or price <= 0:
        raise ApiError(400, "name and a positive price are required")

    cur = conn.cursor()
    cur.execute(
        """INSERT INTO menu_items (restaurant_id, name, price, category, veg, available, image_url, day_of_week, is_special)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (r["id"], name, price, category, veg, available, image_url, day_of_week, is_special),
    )
    conn.commit()
    item = conn.execute("SELECT * FROM menu_items WHERE id = ?", (cur.lastrowid,)).fetchone()
    self._send_json(201, {"item": dict(item)})


@route("PUT", r"/api/menu-items/(\d+)")
def update_menu_item(self, conn, query, item_id):
    user = self._auth_user(conn)
    self._require_role(user, "restaurant")
    r = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()
    item = conn.execute("SELECT * FROM menu_items WHERE id = ?", (item_id,)).fetchone()
    if not item or not r or item["restaurant_id"] != r["id"]:
        raise ApiError(404, "Menu item not found for this restaurant")

    body = self._read_json_body()
    name = body.get("name", item["name"])
    price = body.get("price", item["price"])
    category = body.get("category", item["category"])
    veg = int(bool(body.get("veg", item["veg"])))
    available = int(bool(body.get("available", item["available"])))
    is_special = int(bool(body.get("is_special", item["is_special"])))
    image_url = body.get("image_url", item["image_url"])

    day_of_week = item["day_of_week"]
    if r["weekly_menu_enabled"]:
        if "day_of_week" in body and body["day_of_week"] is not None:
            d = int(body["day_of_week"])
            if not (0 <= d <= 6):
                raise ApiError(400, "day_of_week must be 0-6 (Monday-Sunday)")
            day_of_week = d
    else:
        day_of_week = None

    try:
        price = float(price)
    except (TypeError, ValueError):
        raise ApiError(400, "price must be a number")
    if price <= 0 or not str(name).strip():
        raise ApiError(400, "name and a positive price are required")

    conn.execute(
        """UPDATE menu_items SET name=?, price=?, category=?, veg=?, available=?, image_url=?, day_of_week=?, is_special=?
           WHERE id=?""",
        (name, price, category, veg, available, image_url, day_of_week, is_special, item_id),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM menu_items WHERE id = ?", (item_id,)).fetchone()
    self._send_json(200, {"item": dict(updated)})


@route("DELETE", r"/api/menu-items/(\d+)")
def delete_menu_item(self, conn, query, item_id):
    user = self._auth_user(conn)
    self._require_role(user, "restaurant")
    r = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()
    item = conn.execute("SELECT * FROM menu_items WHERE id = ?", (item_id,)).fetchone()
    if not item or not r or item["restaurant_id"] != r["id"]:
        raise ApiError(404, "Menu item not found for this restaurant")
    conn.execute("DELETE FROM menu_items WHERE id = ?", (item_id,))
    conn.commit()
    self._send_json(200, {"ok": True})


# --------------------------------------------------------------------------
# Routes: image upload (Cloudinary)
# --------------------------------------------------------------------------

@route("POST", r"/api/upload-image")
def upload_image(self, conn, query):
    user = self._auth_user(conn)
    self._require_role(user, "restaurant")

    if not CLOUDINARY_ENABLED:
        raise ApiError(400, "Image upload isn't configured — set CLOUDINARY_CLOUD_NAME and "
                             "CLOUDINARY_UPLOAD_PRESET on the server (see DEPLOY.md).")

    content_type = self.headers.get("Content-Type", "")
    raw = self._read_raw_body()
    fields = parse_multipart_form(content_type, raw)
    file_field = fields.get("image")
    if not file_field or not file_field["data"]:
        raise ApiError(400, "No image file received (expected a form field named 'image')")
    if not (file_field["content_type"] or "").startswith("image/"):
        raise ApiError(400, "Uploaded file must be an image")

    result = cloudinary_upload(file_field["data"], file_field["filename"], file_field["content_type"])
    if "secure_url" not in result:
        raise ApiError(502, result.get("error", {}).get("message", "Image upload failed"))

    self._send_json(200, {"url": result["secure_url"]})


# --------------------------------------------------------------------------
# Routes: orders
# --------------------------------------------------------------------------

def _full_order(conn, order_id):
    o = conn.execute(
        """SELECT orders.*, restaurants.name AS restaurant_name,
                  COALESCE(users.name, 'Walk-in customer') AS customer_name
           FROM orders
           JOIN restaurants ON restaurants.id = orders.restaurant_id
           LEFT JOIN users ON users.id = orders.customer_id
           WHERE orders.id = ?""",
        (order_id,),
    ).fetchone()
    items = conn.execute("SELECT * FROM order_items WHERE order_id = ?", (order_id,)).fetchall()
    review = conn.execute("SELECT * FROM reviews WHERE order_id = ?", (order_id,)).fetchone()
    d = dict(o)
    d["items"] = [dict(i) for i in items]
    d["review"] = dict(review) if review else None
    return d


def _resolve_and_validate_items(conn, restaurant, items_payload):
    """Shared by online orders and offline/walk-in billing."""
    if not items_payload:
        raise ApiError(400, "Order must include at least one item")

    weekly_on = bool(restaurant["weekly_menu_enabled"])
    today_idx = today_weekday()

    items_total = 0.0
    resolved = []
    for entry in items_payload:
        mid = entry.get("menu_item_id")
        qty = int(entry.get("qty", 1))
        if qty <= 0:
            raise ApiError(400, "Item quantity must be positive")
        mi = conn.execute(
            "SELECT * FROM menu_items WHERE id = ? AND restaurant_id = ?", (mid, restaurant["id"])
        ).fetchone()
        if not mi or not mi["available"]:
            raise ApiError(400, f"Item {mid} is not available")
        if weekly_on and mi["day_of_week"] is not None and mi["day_of_week"] != today_idx:
            raise ApiError(400, f"{mi['name']} isn't on today's menu")
        items_total += mi["price"] * qty
        resolved.append((mi, qty))
    return resolved, items_total


@route("POST", r"/api/orders")
def create_order(self, conn, query):
    user = self._auth_user(conn)
    self._require_role(user, *VALID_CUSTOMER_ROLES)

    body = self._read_json_body()
    restaurant_id = body.get("restaurant_id")
    order_type = body.get("order_type")
    note = (body.get("note") or "").strip()
    delivery_address = (body.get("delivery_address") or "").strip()
    scheduled_for_raw = (body.get("scheduled_for") or "").strip()
    items = body.get("items") or []

    if order_type not in ("dine_in", "takeaway", "delivery"):
        raise ApiError(400, "order_type must be 'dine_in', 'takeaway' or 'delivery'")
    if order_type == "delivery" and not delivery_address:
        raise ApiError(400, "delivery_address is required for delivery orders")

    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
    if not restaurant:
        raise ApiError(404, "Restaurant not found")
    if not restaurant["is_open"]:
        raise ApiError(400, "This restaurant is currently offline")

    resolved_items, items_total = _resolve_and_validate_items(conn, restaurant, items)

    scheduled_for = None
    status = "placed"
    if scheduled_for_raw:
        try:
            parsed = datetime.fromisoformat(scheduled_for_raw)
        except ValueError:
            raise ApiError(400, "scheduled_for must be a valid date/time")
        compare_now = datetime.now(parsed.tzinfo) if parsed.tzinfo else datetime.now()
        if parsed <= compare_now:
            raise ApiError(400, "Scheduled time must be in the future")
        scheduled_for = scheduled_for_raw
        status = "scheduled"

    delivery_charge = DELIVERY_CHARGE if order_type == "delivery" else 0.0
    total = items_total + delivery_charge
    order_number = next_order_number(conn, restaurant_id)

    cur = conn.cursor()
    cur.execute(
        """INSERT INTO orders (order_number, customer_id, restaurant_id, order_type, status, total, delivery_charge,
                                delivery_address, payment_status, scheduled_for, note, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (order_number, user["id"], restaurant_id, order_type, status, total, delivery_charge,
         delivery_address or None, "unpaid", scheduled_for, note, now_iso(), now_iso()),
    )
    order_id = cur.lastrowid
    for mi, qty in resolved_items:
        cur.execute(
            "INSERT INTO order_items (order_id, menu_item_id, name, price, qty) VALUES (?,?,?,?,?)",
            (order_id, mi["id"], mi["name"], mi["price"], qty),
        )
    conn.commit()

    response = {"order": _full_order(conn, order_id)}

    if RAZORPAY_ENABLED:
        try:
            rp_order = razorpay_create_order(total, receipt=f"campus-eats-order-{order_id}")
            conn.execute("UPDATE orders SET razorpay_order_id=? WHERE id=?", (rp_order["id"], order_id))
            conn.commit()
            response["order"] = _full_order(conn, order_id)
            response["razorpay"] = {
                "key_id": RAZORPAY_KEY_ID,
                "razorpay_order_id": rp_order["id"],
                "amount": rp_order["amount"],
                "currency": rp_order["currency"],
            }
        except Exception:
            pass  # order still stands, just no payment step offered for it

    self._send_json(201, response)


@route("POST", r"/api/offline-orders")
def create_offline_order(self, conn, query):
    """Counter/walk-in billing for a restaurant's own in-person customers.
    Completed immediately (paid + served on the spot) — see RULES.md."""
    user = self._auth_user(conn)
    self._require_role(user, "restaurant")
    r = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()
    if not r:
        raise ApiError(400, "No restaurant profile linked to this account")

    body = self._read_json_body()
    items = body.get("items") or []
    note = (body.get("note") or "").strip()

    resolved_items, items_total = _resolve_and_validate_items(conn, r, items)
    order_number = next_order_number(conn, r["id"])

    cur = conn.cursor()
    cur.execute(
        """INSERT INTO orders (order_number, customer_id, restaurant_id, order_type, status, total, delivery_charge,
                                payment_status, note, created_at, updated_at)
           VALUES (?,NULL,?,?,?,?,0,?,?,?,?)""",
        (order_number, r["id"], "walk_in", "completed", items_total, "paid", note, now_iso(), now_iso()),
    )
    order_id = cur.lastrowid
    for mi, qty in resolved_items:
        cur.execute(
            "INSERT INTO order_items (order_id, menu_item_id, name, price, qty) VALUES (?,?,?,?,?)",
            (order_id, mi["id"], mi["name"], mi["price"], qty),
        )
    conn.commit()
    self._send_json(201, {"order": _full_order(conn, order_id)})


@route("POST", r"/api/orders/(\d+)/verify-payment")
def verify_payment(self, conn, query, order_id):
    user = self._auth_user(conn)
    self._require_role(user, *VALID_CUSTOMER_ROLES)

    o = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not o or o["customer_id"] != user["id"]:
        raise ApiError(404, "Order not found")
    if not RAZORPAY_ENABLED:
        raise ApiError(400, "Payments aren't configured on this server")

    body = self._read_json_body()
    rp_order_id = body.get("razorpay_order_id")
    rp_payment_id = body.get("razorpay_payment_id")
    rp_signature = body.get("razorpay_signature")

    if not rp_order_id or rp_order_id != o["razorpay_order_id"]:
        raise ApiError(400, "Payment does not match this order")
    if not verify_razorpay_signature(rp_order_id, rp_payment_id, rp_signature):
        raise ApiError(400, "Payment verification failed — signature mismatch")

    conn.execute(
        "UPDATE orders SET payment_status='paid', razorpay_payment_id=?, updated_at=? WHERE id=?",
        (rp_payment_id, now_iso(), order_id),
    )
    conn.commit()
    self._send_json(200, {"order": _full_order(conn, order_id)})


@route("GET", r"/api/orders")
def list_orders(self, conn, query):
    user = self._auth_user(conn)
    if user["role"] in VALID_CUSTOMER_ROLES:
        promote_due_scheduled_orders(conn)
        rows = conn.execute("SELECT id FROM orders WHERE customer_id = ? ORDER BY id DESC", (user["id"],)).fetchall()
    elif user["role"] == "restaurant":
        r = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()
        if not r:
            raise ApiError(400, "No restaurant profile linked to this account")
        promote_due_scheduled_orders(conn, r["id"])
        rows = conn.execute(
            "SELECT id FROM orders WHERE restaurant_id = ? ORDER BY id DESC", (r["id"],)
        ).fetchall()
    else:
        rows = []
    orders = [_full_order(conn, row["id"]) for row in rows]
    self._send_json(200, {"orders": orders})


@route("GET", r"/api/orders/(\d+)")
def get_order(self, conn, query, order_id):
    user = self._auth_user(conn)
    o = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not o:
        raise ApiError(404, "Order not found")
    if user["role"] in VALID_CUSTOMER_ROLES and o["customer_id"] != user["id"]:
        raise ApiError(403, "Not your order")
    if user["role"] == "restaurant":
        r = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()
        if not r or o["restaurant_id"] != r["id"]:
            raise ApiError(403, "Not your restaurant's order")
    self._send_json(200, {"order": _full_order(conn, order_id)})


@route("PATCH", r"/api/orders/(\d+)")
def update_order_status(self, conn, query, order_id):
    user = self._auth_user(conn)
    self._require_role(user, "restaurant")
    r = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()
    o = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not o or not r or o["restaurant_id"] != r["id"]:
        raise ApiError(404, "Order not found for this restaurant")

    body = self._read_json_body()
    new_status = body.get("status")
    if new_status not in VALID_STATUSES:
        raise ApiError(400, "Invalid status")
    allowed = STATUS_TRANSITIONS.get(o["status"], set())
    if new_status not in allowed:
        raise ApiError(400, f"Cannot move order from '{o['status']}' to '{new_status}'")

    conn.execute("UPDATE orders SET status=?, updated_at=? WHERE id=?", (new_status, now_iso(), order_id))
    conn.commit()
    self._send_json(200, {"order": _full_order(conn, order_id)})


# --------------------------------------------------------------------------
# Routes: reviews
# --------------------------------------------------------------------------

@route("POST", r"/api/reviews")
def create_review(self, conn, query):
    user = self._auth_user(conn)
    self._require_role(user, *VALID_CUSTOMER_ROLES)

    body = self._read_json_body()
    order_id = body.get("order_id")
    try:
        rating = int(body.get("rating"))
    except (TypeError, ValueError):
        raise ApiError(400, "rating must be an integer 1-5")
    comment = (body.get("comment") or "").strip()

    if rating < 1 or rating > 5:
        raise ApiError(400, "rating must be between 1 and 5")

    o = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not o or o["customer_id"] != user["id"]:
        raise ApiError(404, "Order not found")
    if o["status"] != "completed":
        raise ApiError(400, "You can only review a completed order")

    existing = conn.execute("SELECT id FROM reviews WHERE order_id = ?", (order_id,)).fetchone()
    if existing:
        raise ApiError(409, "This order has already been reviewed")

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO reviews (order_id, customer_id, restaurant_id, rating, comment, created_at) VALUES (?,?,?,?,?,?)",
        (order_id, user["id"], o["restaurant_id"], rating, comment, now_iso()),
    )
    conn.commit()
    review = conn.execute("SELECT * FROM reviews WHERE id = ?", (cur.lastrowid,)).fetchone()
    self._send_json(201, {"review": dict(review)})


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Campus Eats server running at http://localhost:{PORT}")
    print(f"Database file: {DB_PATH}")
    print(f"Razorpay payments: {'ENABLED' if RAZORPAY_ENABLED else 'disabled (no keys set)'}")
    print(f"Cloudinary uploads: {'ENABLED' if CLOUDINARY_ENABLED else 'disabled (no cloud name / preset set)'}")
    print(f"Delivery charge: {DELIVERY_CHARGE}")
    print("Demo accounts (password: password123):")
    print("  student@campus.edu   (student)")
    print("  teacher@campus.edu   (teacher)")
    print("  mocha@campus.edu     (restaurant — Cafe Mocha)")
    print("  mainmess@campus.edu  (restaurant — Main Mess, weekly menu ON)")
    print("  southcourt@campus.edu (restaurant — South Court Cafe)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
