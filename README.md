# Campus Eats

A food-ordering website for ordering from the cafes and messes inside a
college campus — built for a college project. Students and teachers browse
menus and order **dine-in** or **takeaway**; cafe/mess owners manage their
menu and incoming orders from their own dashboard.

## Why it's built this way

The whole thing runs with **zero installs** — no `pip install`, no
`npm install`. The backend uses only Python's standard library
(`http.server`, `sqlite3`, `hashlib`, `json`), and the frontend is plain
HTML/CSS/JS. That means:

- It runs on any lab machine with Python 3 already on it.
- There's nothing to explain away in a viva about "why does this need the
  internet to even start."
- The code is short enough to read end to end and explain in a review.

If your course wants you to use a specific framework (Flask/Django/Express),
this is still a good reference for the data model and API design — you'd
mainly be swapping the `backend/app.py` routing layer.

## Project structure

```
campus-eats/
├── backend/
│   └── app.py          # HTTP server, REST API, SQLite schema + queries
├── frontend/
│   ├── index.html       # Login / signup (customer + restaurant)
│   ├── customer.html     # Browse restaurants, order, track orders
│   ├── restaurant.html    # Vendor dashboard: menu + incoming orders
│   ├── style.css
│   └── common.js         # Shared API client + auth helpers
└── README.md
```

## Running it

```
cd backend
python3 app.py
```

Then open **http://localhost:8000** in a browser. That's it — the server
serves both the API (under `/api/...`) and the frontend files.

A SQLite database file `backend/campus_eats.db` is created automatically on
first run, seeded with 3 demo campus outlets and a few accounts so there's
something to click through immediately. Delete that file to reset to a blank
seeded state.

### Demo accounts (password: `password123`)

| Role | Email |
|---|---|
| Student | student@campus.edu |
| Teacher | teacher@campus.edu |
| Restaurant — Cafe Mocha | mocha@campus.edu |
| Restaurant — Main Mess | mainmess@campus.edu |
| Restaurant — South Court Cafe | southcourt@campus.edu |

Or just sign up a new account from the landing page — both account types
(student/teacher and restaurant) are open for signup.

## How the two account types work

- **Customer accounts** (`student` or `teacher` role): sign up with name,
  email, password, and whether they're a student or teacher. They can
  browse every cafe/mess, view its menu, add items to a cart, choose
  **Dine-in** or **Takeaway**, and place the order. "My orders" shows
  live status, polling the server every few seconds.

- **Restaurant accounts** (`restaurant` role): sign up with an owner name
  plus the cafe/mess's own name, type (cafe/mess), and location. They get
  a dashboard with two tabs: **Menu management** (add items, mark an item
  unavailable/available, delete items, toggle the whole restaurant
  open/closed) and **Incoming orders** (see new orders as they arrive and
  move them through the status pipeline).

Both account types authenticate against the same `users` table but are
kept strictly separate by `role` — the API checks the role on every
protected route (e.g. only a `restaurant` account can add a menu item, and
only for *their own* restaurant).

## Order status flow

```
placed → accepted → preparing → ready → completed
   ↓         ↓          ↓         ↓
   └────── cancelled (any of the above) ──────┘
```

The API enforces valid transitions server-side (`STATUS_TRANSITIONS` in
`app.py`) so a restaurant can't, say, jump straight from `placed` to
`completed`.

## Data model

- `users` — every account (student / teacher / restaurant), password
  stored as a salted PBKDF2 hash, never plaintext.
- `restaurants` — one row per cafe/mess, linked 1:1 to a `restaurant`-role
  user.
- `menu_items` — belongs to a restaurant; has price, category, veg flag,
  availability.
- `orders` — belongs to a customer + a restaurant; has `order_type`
  (`dine_in` / `takeaway`) and `status`.
- `order_items` — line items for an order, with the price captured **at
  order time** (so a later menu price change doesn't rewrite history).
- `sessions` — auth tokens, checked via `Authorization: Bearer <token>`.

## Things to extend if you have time

- Password reset / email verification (currently none — fine for a demo).
- Real-time updates via WebSockets instead of polling every 6–8 seconds.
- Order ratings/reviews.
- An admin view across all restaurants.
- Deploying it (e.g. behind `gunicorn`/Docker) instead of the built-in dev
  server — the current server is fine for local demos and small classroom
  use but isn't hardened for production traffic.

## Security notes (worth mentioning if asked in review)

- Passwords are hashed with PBKDF2-HMAC-SHA256 (100,000 iterations) + a
  random salt per user — never stored or logged in plaintext.
- All state-changing routes require a valid session token, and role checks
  happen server-side (not just hidden in the UI).
- Menu item prices used in orders come from the database at order time, not
  from the client request, so a modified frontend request can't set an
  arbitrary price.
- SQL uses parameterized queries throughout (`?` placeholders) — no string-
  formatted SQL, so no SQL injection surface.
