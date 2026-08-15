"""
Campus Eats — backend server
-----------------------------
A self-contained REST API + static file server for a campus food-ordering app.

Built with ONLY the Python standard library (http.server, sqlite3, json,
hashlib, urllib) so it runs anywhere with just `python3 app.py` — no pip
install required for the core app. That makes it easy to run on a lab
machine or submit as a college project.

Optional integrations (off by default, enabled via environment variables):
  - Razorpay test-mode payments  -> RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET
  - Cloudinary image uploads     -> CLOUDINARY_CLOUD_NAME, CLOUDINARY_UPLOAD_PRESET
  - Delivery charge amount       -> DELIVERY_CHARGE (defaults to 25)
See DEPLOY.md / README.md for how to get free credentials for these.

Run:
    cd backend
    python3 app.py
    -> open http://localhost:8000 in your browser

Data is stored in backend/campus_eats.db (SQLite). This update changes the
schema (delivery orders, payments, reviews, images) — delete that file to
get a clean re-seeded database rather than trying to migrate an old one.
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
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone

# --------------------------------------------------------------------------
# Config / paths
# --------------------------------------------------------------------------

# Free hosts (e.g. Render) assign a port at runtime via the PORT env var —
# fall back to 8000 for running locally.
PORT = int(os.environ.get("PORT", 8000))
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BACKEND_DIR, "campus_eats.db")
FRONTEND_DIR = os.path.abspath(os.path.join(BACKEND_DIR, "..", "frontend"))

VALID_CUSTOMER_ROLES = ("student", "teacher")
VALID_ORDER_TYPES = ("dine_in", "takeaway", "delivery")
VALID_STATUSES = ("placed", "accepted", "preparing", "ready", "completed", "cancelled")
STATUS_TRANSITIONS = {
    "placed": {"accepted", "cancelled"},
    "accepted": {"preparing", "cancelled"},
    "preparing": {"ready", "cancelled"},
    "ready": {"completed", "cancelled"},
    "completed": set(),
    "cancelled": set(),
}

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

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db():
    fresh = not os.path.exists(DB_PATH)
    conn = get_db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('student','teacher','restaurant')),
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS restaurants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL UNIQUE REFERENCES users(id),
            name TEXT NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('cafe','mess')),
            location TEXT,
            description TEXT,
            is_open INTEGER NOT NULL DEFAULT 1,
            image_url TEXT
        );

        CREATE TABLE IF NOT EXISTS menu_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            restaurant_id INTEGER NOT NULL REFERENCES restaurants(id),
            name TEXT NOT NULL,
            price REAL NOT NULL,
            category TEXT DEFAULT 'General',
            veg INTEGER NOT NULL DEFAULT 1,
            available INTEGER NOT NULL DEFAULT 1,
            image_url TEXT
        );

        -- order_type is validated in Python (VALID_ORDER_TYPES) rather than a
        -- SQL CHECK constraint, so adding new order types later never requires
        -- a schema migration.
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id INTEGER NOT NULL REFERENCES users(id),
            restaurant_id INTEGER NOT NULL REFERENCES restaurants(id),
            order_type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'placed',
            total REAL NOT NULL,
            delivery_charge REAL NOT NULL DEFAULT 0,
            delivery_address TEXT,
            payment_status TEXT NOT NULL DEFAULT 'unpaid',
            razorpay_order_id TEXT,
            razorpay_payment_id TEXT,
            note TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL REFERENCES orders(id),
            menu_item_id INTEGER,
            name TEXT NOT NULL,
            price REAL NOT NULL,
            qty INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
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

    if fresh:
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

    def make_restaurant(owner_id, name, type_, location, description):
        cur.execute(
            "INSERT INTO restaurants (user_id, name, type, location, description) VALUES (?,?,?,?,?)",
            (owner_id, name, type_, location, description),
        )
        return cur.lastrowid

    def make_item(rid, name, price, category, veg=1, available=1):
        cur.execute(
            "INSERT INTO menu_items (restaurant_id, name, price, category, veg, available) VALUES (?,?,?,?,?,?)",
            (rid, name, price, category, veg, available),
        )

    # demo customer accounts
    student_id = make_user("Aisha Khan", "student@campus.edu", "password123", "student")
    make_user("Dr. Rao", "teacher@campus.edu", "password123", "teacher")

    # Cafe Mocha
    owner1 = make_user("Cafe Mocha Owner", "mocha@campus.edu", "password123", "restaurant")
    r1 = make_restaurant(owner1, "Cafe Mocha", "cafe", "Student Center, Ground Floor", "Coffee, quick bites & sandwiches.")
    make_item(r1, "Cappuccino", 60, "Beverages")
    make_item(r1, "Cold Coffee", 80, "Beverages")
    make_item(r1, "Veg Grilled Sandwich", 90, "Snacks")
    make_item(r1, "Chicken Sandwich", 120, "Snacks", veg=0)
    make_item(r1, "French Fries", 70, "Snacks")
    make_item(r1, "Chocolate Brownie", 65, "Desserts")

    # Main Mess
    owner2 = make_user("Main Mess Owner", "mainmess@campus.edu", "password123", "restaurant")
    r2 = make_restaurant(owner2, "Main Mess", "mess", "Hostel Block A", "Daily thali & staple meals for students.")
    make_item(r2, "Veg Thali", 90, "Meals")
    make_item(r2, "Dal Rice", 60, "Meals")
    make_item(r2, "Chicken Curry + Rice", 130, "Meals", veg=0)
    make_item(r2, "Curd Rice", 50, "Meals")
    make_item(r2, "Roti (2 pc)", 20, "Sides")

    # South Court Cafe
    owner3 = make_user("South Court Owner", "southcourt@campus.edu", "password123", "restaurant")
    r3 = make_restaurant(owner3, "South Court Cafe", "cafe", "Academic Block C, Near Library", "Dosas, idlis & filter coffee.")
    make_item(r3, "Masala Dosa", 70, "South Indian")
    make_item(r3, "Idli Sambar (4pc)", 50, "South Indian")
    make_item(r3, "Filter Coffee", 30, "Beverages")
    make_item(r3, "Veg Uttapam", 65, "South Indian")

    # a couple of demo completed orders + reviews so ratings aren't empty on first run
    cur.execute(
        """INSERT INTO orders (customer_id, restaurant_id, order_type, status, total, delivery_charge,
                                payment_status, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (student_id, r1, "dine_in", "completed", 140, 0, "paid", now_iso(), now_iso()),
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
    """Create a Razorpay order (test or live mode, depending on which keys are set)."""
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
    """Unsigned upload — only needs a cloud name + an unsigned upload preset, no secret key involved."""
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
    """Minimal multipart/form-data parser (stdlib only) — enough for a single-file upload form."""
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
# Request helpers
# --------------------------------------------------------------------------

def user_public_dict(row, restaurant=None):
    d = {"id": row["id"], "name": row["name"], "email": row["email"], "role": row["role"]}
    if restaurant is not None:
        d["restaurant"] = dict(restaurant)
    return d


def get_user_by_token(conn, token):
    if not token:
        return None
    row = conn.execute(
        """SELECT users.* FROM sessions
           JOIN users ON users.id = sessions.user_id
           WHERE sessions.token = ?""",
        (token,),
    ).fetchone()
    return row


def restaurant_rating_summary(conn, restaurant_id):
    row = conn.execute(
        "SELECT COUNT(*) AS c, AVG(rating) AS a FROM reviews WHERE restaurant_id = ?", (restaurant_id,)
    ).fetchone()
    count = row["c"] or 0
    avg = round(row["a"], 1) if row["a"] is not None else None
    return avg, count


class ApiError(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------

ROUTES = []  # list of (method, regex, handler_name)


def route(method, pattern):
    regex = re.compile("^" + pattern + "$")

    def deco(fn):
        ROUTES.append((method, regex, fn))
        return fn

    return deco


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "CampusEats/2.0"

    # ---- low level helpers ----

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
                    except Exception as e:  # pragma: no cover - safety net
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

        # URL paths always use forward slashes, regardless of OS — normalize
        # with posixpath first, THEN build an OS-appropriate filesystem path.
        import posixpath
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

    # ---- HTTP verbs ----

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
        out.append(d)
    self._send_json(200, {"restaurants": out})


@route("GET", r"/api/restaurants/(\d+)")
def get_restaurant(self, conn, query, rid):
    r = conn.execute("SELECT * FROM restaurants WHERE id = ?", (rid,)).fetchone()
    if not r:
        raise ApiError(404, "Restaurant not found")
    items = conn.execute(
        "SELECT * FROM menu_items WHERE restaurant_id = ? ORDER BY category, name", (rid,)
    ).fetchall()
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
    self._send_json(200, {
        "restaurant": d,
        "menu": [dict(i) for i in items],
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
    conn.execute(
        "UPDATE restaurants SET name=?, location=?, description=?, is_open=?, image_url=? WHERE id=?",
        (name, location, description, is_open, image_url, r["id"]),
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
    image_url = body.get("image_url")

    if not name or price <= 0:
        raise ApiError(400, "name and a positive price are required")

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO menu_items (restaurant_id, name, price, category, veg, available, image_url) VALUES (?,?,?,?,?,?,?)",
        (r["id"], name, price, category, veg, available, image_url),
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
    image_url = body.get("image_url", item["image_url"])

    try:
        price = float(price)
    except (TypeError, ValueError):
        raise ApiError(400, "price must be a number")
    if price <= 0 or not str(name).strip():
        raise ApiError(400, "name and a positive price are required")

    conn.execute(
        "UPDATE menu_items SET name=?, price=?, category=?, veg=?, available=?, image_url=? WHERE id=?",
        (name, price, category, veg, available, image_url, item_id),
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
        """SELECT orders.*, restaurants.name AS restaurant_name, users.name AS customer_name
           FROM orders
           JOIN restaurants ON restaurants.id = orders.restaurant_id
           JOIN users ON users.id = orders.customer_id
           WHERE orders.id = ?""",
        (order_id,),
    ).fetchone()
    items = conn.execute("SELECT * FROM order_items WHERE order_id = ?", (order_id,)).fetchall()
    review = conn.execute("SELECT * FROM reviews WHERE order_id = ?", (order_id,)).fetchone()
    d = dict(o)
    d["items"] = [dict(i) for i in items]
    d["review"] = dict(review) if review else None
    return d


@route("POST", r"/api/orders")
def create_order(self, conn, query):
    user = self._auth_user(conn)
    self._require_role(user, *VALID_CUSTOMER_ROLES)

    body = self._read_json_body()
    restaurant_id = body.get("restaurant_id")
    order_type = body.get("order_type")
    note = (body.get("note") or "").strip()
    delivery_address = (body.get("delivery_address") or "").strip()
    items = body.get("items") or []

    if order_type not in VALID_ORDER_TYPES:
        raise ApiError(400, "order_type must be 'dine_in', 'takeaway' or 'delivery'")
    if order_type == "delivery" and not delivery_address:
        raise ApiError(400, "delivery_address is required for delivery orders")
    if not items:
        raise ApiError(400, "Order must include at least one item")

    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
    if not restaurant:
        raise ApiError(404, "Restaurant not found")
    if not restaurant["is_open"]:
        raise ApiError(400, "This restaurant is currently closed")

    items_total = 0.0
    resolved_items = []
    for entry in items:
        mid = entry.get("menu_item_id")
        qty = int(entry.get("qty", 1))
        if qty <= 0:
            raise ApiError(400, "Item quantity must be positive")
        mi = conn.execute(
            "SELECT * FROM menu_items WHERE id = ? AND restaurant_id = ?", (mid, restaurant_id)
        ).fetchone()
        if not mi or not mi["available"]:
            raise ApiError(400, f"Item {mid} is not available")
        items_total += mi["price"] * qty
        resolved_items.append((mi, qty))

    delivery_charge = DELIVERY_CHARGE if order_type == "delivery" else 0.0
    total = items_total + delivery_charge

    cur = conn.cursor()
    cur.execute(
        """INSERT INTO orders (customer_id, restaurant_id, order_type, status, total, delivery_charge,
                                delivery_address, payment_status, note, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (user["id"], restaurant_id, order_type, "placed", total, delivery_charge,
         delivery_address or None, "unpaid", note, now_iso(), now_iso()),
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
            # Payment step just won't be offered for this order — the order itself
            # is still placed, so a flaky Razorpay call never blocks ordering.
            pass

    self._send_json(201, response)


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
        rows = conn.execute("SELECT id FROM orders WHERE customer_id = ? ORDER BY id DESC", (user["id"],)).fetchall()
    elif user["role"] == "restaurant":
        r = conn.execute("SELECT * FROM restaurants WHERE user_id = ?", (user["id"],)).fetchone()
        if not r:
            raise ApiError(400, "No restaurant profile linked to this account")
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
    init_db()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Campus Eats server running at http://localhost:{PORT}")
    print(f"Database file: {DB_PATH}")
    print(f"Razorpay payments: {'ENABLED (test/live keys set)' if RAZORPAY_ENABLED else 'disabled (no keys set)'}")
    print(f"Cloudinary uploads: {'ENABLED' if CLOUDINARY_ENABLED else 'disabled (no cloud name / preset set)'}")
    print(f"Delivery charge: {DELIVERY_CHARGE}")
    print("Demo accounts (password: password123):")
    print("  student@campus.edu   (student)")
    print("  teacher@campus.edu   (teacher)")
    print("  mocha@campus.edu     (restaurant — Cafe Mocha)")
    print("  mainmess@campus.edu  (restaurant — Main Mess)")
    print("  southcourt@campus.edu (restaurant — South Court Cafe)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
