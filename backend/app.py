"""
Campus Eats — backend server
-----------------------------
A self-contained REST API + static file server for a campus food-ordering app.

Deliberately built with ONLY the Python standard library (http.server, sqlite3,
json, hashlib) so it runs anywhere with just `python3 app.py` — no pip install,
no internet connection, no external services required. That makes it easy to
run on a lab machine or submit as a college project.

Run:
    cd backend
    python3 app.py
    -> open http://localhost:8000 in your browser

Data is stored in backend/campus_eats.db (SQLite). Delete that file to reset
all data back to the seeded demo state.
"""

import http.server
import socketserver
import sqlite3
import json
import os
import re
import secrets
import hashlib
import mimetypes
import posixpath
import urllib.parse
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
VALID_ORDER_TYPES = ("dine_in", "takeaway")
VALID_STATUSES = ("placed", "accepted", "preparing", "ready", "completed", "cancelled")
# what status a restaurant is allowed to move an order to, from its current status
STATUS_TRANSITIONS = {
    "placed": {"accepted", "cancelled"},
    "accepted": {"preparing", "cancelled"},
    "preparing": {"ready", "cancelled"},
    "ready": {"completed", "cancelled"},
    "completed": set(),
    "cancelled": set(),
}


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
            is_open INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS menu_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            restaurant_id INTEGER NOT NULL REFERENCES restaurants(id),
            name TEXT NOT NULL,
            price REAL NOT NULL,
            category TEXT DEFAULT 'General',
            veg INTEGER NOT NULL DEFAULT 1,
            available INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id INTEGER NOT NULL REFERENCES users(id),
            restaurant_id INTEGER NOT NULL REFERENCES restaurants(id),
            order_type TEXT NOT NULL CHECK(order_type IN ('dine_in','takeaway')),
            status TEXT NOT NULL DEFAULT 'placed',
            total REAL NOT NULL,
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
    make_user("Aisha Khan", "student@campus.edu", "password123", "student")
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

    conn.commit()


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
    server_version = "CampusEats/1.0"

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

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length == 0:
            return {}
        raw = self.rfile.read(length)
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

        # API routes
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
                    except Exception as e:  # pragma: no cover - safety net
                        self._send_json(500, {"error": f"Server error: {e}"})
                    finally:
                        conn.close()
                    return
            self._send_json(404, {"error": "No such API route"})
            return

        # static files
        if method == "GET":
            self._serve_static(path)
        else:
            self._send_json(404, {"error": "Not found"})

    def _serve_static(self, path):
        path = urllib.parse.unquote(path)
        if path == "/":
            path = "/index.html"

        # URL paths always use forward slashes, regardless of OS — normalize
        # with posixpath first (collapses "..", double slashes, etc.), THEN
        # build an OS-appropriate filesystem path. Doing this with
        # os.path.normpath directly on Windows turns "/index.html" into a
        # path anchored at the drive root, which broke static file serving
        # there — this two-step approach avoids that.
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
# Routes: restaurants & menu (public browse + owner management)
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
    self._send_json(200, {"restaurants": [dict(r) for r in rows]})


@route("GET", r"/api/restaurants/(\d+)")
def get_restaurant(self, conn, query, rid):
    r = conn.execute("SELECT * FROM restaurants WHERE id = ?", (rid,)).fetchone()
    if not r:
        raise ApiError(404, "Restaurant not found")
    items = conn.execute(
        "SELECT * FROM menu_items WHERE restaurant_id = ? ORDER BY category, name", (rid,)
    ).fetchall()
    self._send_json(200, {"restaurant": dict(r), "menu": [dict(i) for i in items]})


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

    if not name or price <= 0:
        raise ApiError(400, "name and a positive price are required")

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO menu_items (restaurant_id, name, price, category, veg, available) VALUES (?,?,?,?,?,?)",
        (r["id"], name, price, category, veg, available),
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

    try:
        price = float(price)
    except (TypeError, ValueError):
        raise ApiError(400, "price must be a number")
    if price <= 0 or not str(name).strip():
        raise ApiError(400, "name and a positive price are required")

    conn.execute(
        "UPDATE menu_items SET name=?, price=?, category=?, veg=?, available=? WHERE id=?",
        (name, price, category, veg, available, item_id),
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
    conn.execute(
        "UPDATE restaurants SET name=?, location=?, description=?, is_open=? WHERE id=?",
        (name, location, description, is_open, r["id"]),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM restaurants WHERE id = ?", (r["id"],)).fetchone()
    self._send_json(200, {"restaurant": dict(updated)})


# --------------------------------------------------------------------------
# Routes: orders
# --------------------------------------------------------------------------

@route("POST", r"/api/orders")
def create_order(self, conn, query):
    user = self._auth_user(conn)
    self._require_role(user, *VALID_CUSTOMER_ROLES)

    body = self._read_json_body()
    restaurant_id = body.get("restaurant_id")
    order_type = body.get("order_type")
    note = (body.get("note") or "").strip()
    items = body.get("items") or []

    if order_type not in VALID_ORDER_TYPES:
        raise ApiError(400, "order_type must be 'dine_in' or 'takeaway'")
    if not items:
        raise ApiError(400, "Order must include at least one item")

    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
    if not restaurant:
        raise ApiError(404, "Restaurant not found")
    if not restaurant["is_open"]:
        raise ApiError(400, "This restaurant is currently closed")

    total = 0.0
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
        total += mi["price"] * qty
        resolved_items.append((mi, qty))

    cur = conn.cursor()
    cur.execute(
        """INSERT INTO orders (customer_id, restaurant_id, order_type, status, total, note, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (user["id"], restaurant_id, order_type, "placed", total, note, now_iso(), now_iso()),
    )
    order_id = cur.lastrowid
    for mi, qty in resolved_items:
        cur.execute(
            "INSERT INTO order_items (order_id, menu_item_id, name, price, qty) VALUES (?,?,?,?,?)",
            (order_id, mi["id"], mi["name"], mi["price"], qty),
        )
    conn.commit()

    self._send_json(201, {"order": _full_order(conn, order_id)})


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
    d = dict(o)
    d["items"] = [dict(i) for i in items]
    return d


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
# Entry point
# --------------------------------------------------------------------------

class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main():
    init_db()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Campus Eats server running at http://localhost:{PORT}")
    print(f"Database file: {DB_PATH}")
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
