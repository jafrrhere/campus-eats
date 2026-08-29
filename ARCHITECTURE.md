# Campus Eats — Architecture

## 1. High-level shape

```
 ┌─────────────┐        HTTP (JSON over REST, + static files)
 │   Browser   │ ─────────────────────────────────────────┐
 │ (student /  │                                            │
 │  teacher /  │◄────────────── same origin ────────────────┘
 │ restaurant) │
 └─────────────┘
        │
        │  one process, one port
        ▼
 ┌───────────────────────────────────────────────┐
 │  backend/app.py  (Python stdlib http.server)   │
 │  ─ routes API requests  (/api/*)               │
 │  ─ serves static files  (everything else)       │
 └───────────────────────────────────────────────┘
        │                              │
        ▼                              ▼
 ┌────────────────────────┐  ┌─────────────────────────┐
 │ Supabase PostgreSQL    │  │ External services       │
 │ persistent app data    │  │ - Razorpay (payments)  │
 │ via DATABASE_URL       │  │ - Cloudinary (images)  │
 └────────────────────────┘  └─────────────────────────┘
```

Supabase PostgreSQL is the application's persistent database. `DATABASE_URL`
provides the connection string. The database schema is created and maintained
manually in Supabase; `app.py` only performs application data operations.

One process serves everything — there's no separate frontend build step,
no reverse proxy, no ORM. That's a deliberate choice (see §5).

## 2. Backend: request lifecycle

1. `Handler` (a `BaseHTTPRequestHandler` subclass) receives a request.
2. If the path starts with `/api/`, it's matched against a table of
   `(method, regex, function)` routes registered via the `@route(...)`
   decorator — see the `ROUTES` list in `app.py`.
3. The matched route function gets a fresh database connection, does its
   work, and calls `self._send_json(status, data)`.
4. Anything else (a `GET` for `/`, `/customer.html`, `/style.css`, ...) is
   served as a static file straight from `frontend/`.
5. Errors are raised as `ApiError(status, message)` and caught centrally in
   `_dispatch()`, so route functions can just `raise` instead of building
   error responses by hand.

`ThreadingHTTPServer` (stdlib `socketserver.ThreadingMixIn` +
`http.server.HTTPServer`) handles each request on its own thread, so one
slow request (e.g. a Razorpay/Cloudinary call) doesn't block others.

## 3. Frontend: three plain pages, no build step

- `index.html` — login/signup for both account types.
- `customer.html` — browse, order, track, review.
- `restaurant.html` — incoming orders, menu management, walk-in billing.

Each page is vanilla JS: fetch the API, re-render a `<div id="content">`
by setting `.innerHTML` from a template string. `common.js` holds what's
shared — the `api()` fetch wrapper, auth token storage (`localStorage`),
and small render helpers (`starsHtml`, `crowdBadgeHtml`, etc.).

No React/Vue, no bundler. For a project this size that's a small enough
surface to read in one sitting, and it means there's no `npm install`
step that can fail in a viva.

**Live-ish updates without WebSockets:** both dashboards poll
`GET /api/orders` (and `/api/restaurants` on the browse page) every 6–15
seconds via `setInterval`, rather than opening a persistent connection.
Simpler to reason about, and completely fine at this scale — see §5.

## 4. Data model

### 4a. Supabase PostgreSQL is the application database

The deployed application uses PostgreSQL hosted by Supabase. `DATABASE_URL`
selects the PostgreSQL connection, and `psycopg2` provides the Python driver.
The application does **not** create, migrate, or seed the database schema at
startup. The schema is created and maintained manually in Supabase.

This separation is intentional:

- Supabase owns the database schema and persistent application data.
- `app.py` owns application logic and executes normal `SELECT`, `INSERT`,
  `UPDATE`, and `DELETE` queries.
- A deployment/restart of Render never recreates or resets the database.
- Schema changes are explicit SQL changes made in Supabase before the
  corresponding application code is deployed.

The code still contains a small compatibility layer around database cursors
so route code can use one query style. It handles PostgreSQL parameter
placeholders and `RETURNING id` behavior where needed. It does not create
any tables.

### 4b. Schema

The Supabase `public` schema contains these seven application tables:

```
users            restaurants          menu_items
------           -----------          ----------
id               id                   id
name             user_id -> users    restaurant_id -> restaurants
email            name                 name
password_hash    type (cafe/mess)    price
role             location             category
created_at       description          veg
                 is_open              available
                 image_url            image_url
                 weekly_menu_enabled  day_of_week (nullable)
                                      is_special

orders                        order_items          reviews
------                        -----------          -------
id                             id                    id
order_number (per-day/rest.)   order_id -> orders    order_id -> orders (unique)
customer_id -> users (null     menu_item_id         customer_id -> users
  for walk-ins)                name                  restaurant_id -> restaurants
restaurant_id -> restaurants   price                 rating (1-5)
order_type                     qty                   comment
status                                               created_at
total
delivery_charge                sessions
delivery_address               --------
payment_status                 token (PK)
razorpay_order_id              user_id -> users
razorpay_payment_id            created_at
scheduled_for
note
created_at / updated_at
```

Key choices:
- **`order_type` and `status` are validated in Python, not SQL `CHECK`
  constraints.**
- **`customer_id` is nullable** to support walk-in/offline billing.
- **`day_of_week` is nullable** on `menu_items`; `NULL` means the item is not
  restricted to a specific weekday.
- **The schema is external to the application.** `app.py` must not contain
  `CREATE TABLE`, automatic migration, or automatic demo-data seeding logic.
- **Foreign keys and uniqueness constraints live in Supabase**, where they
  remain in force independently of the Render application process.

## 4c. Data persistence and ownership

```
Browser
   |
   v
Render: backend/app.py
   |
   | DATABASE_URL
   v
Supabase PostgreSQL
   |
   +-- users
   +-- restaurants
   +-- menu_items
   +-- orders
   +-- order_items
   +-- reviews
   +-- sessions
```

Render's local filesystem is **not** the source of truth for application
data. Uploaded images are stored by Cloudinary and their URLs are stored in
PostgreSQL.

## 5. Design decisions & why

**Why pure standard library, no Flask/Express/etc.?**
The brief was "runs anywhere for free, and a student can explain every
line." Every extra dependency is something that can fail to install on a
grading machine, or something the student didn't write and can't explain
in a viva. `http.server` covers the whole web layer with zero installs.
The database dependency is `psycopg2-binary`, installed from
`backend/requirements.txt`. It is a single pre-built-wheel dependency, not a
web framework.

**Why Supabase PostgreSQL as the database?**
The deployed application needs persistent storage across Render restarts and
redeployments. Supabase provides PostgreSQL as the durable source of truth.
Keeping schema creation outside `app.py` also makes the database lifecycle
explicit: the schema is created once in Supabase and changed deliberately via
SQL, rather than being silently recreated by application startup.

**Why polling instead of WebSockets for "live" order updates?**
At campus scale (a handful of cafes, a few hundred students), a browser tab
open on the dashboard polling every few seconds is indistinguishable from
"live" to a human, and it's dramatically simpler to build, debug, and
explain than a WebSocket/pub-sub layer. If this ever needed to scale to
many simultaneous kitchens, that trade-off would flip — noted here so a
future version knows why polling was the right call *for this size*.

**Why is the crowd indicator computed on read, not stored?**
It's derived entirely from existing `orders` rows (see RULES.md §5) — there
is nothing to keep in sync, and it's always correct as of the moment it's
requested. Storing/caching it would only add a staleness bug for no
benefit at this data volume.

**Why does `promote_due_scheduled_orders()` run lazily instead of on a
timer/background thread?**
A scheduled order only *needs* to flip from `scheduled` to `placed` by the
time someone actually looks at the order list. Checking "is anything due?"
at the top of the read routes (`GET /api/orders`, `GET /api/restaurants/:id`)
gets the same visible behavior as a background scheduler, with no extra
thread, no extra failure mode, and no extra file to explain.

**Why unsigned Cloudinary uploads instead of signed?**
Signed uploads need the API secret to live on the server and a signature
computed per request. Unsigned uploads only need a cloud name and a preset
name — both safe to be non-secret — so there's one less credential to
protect and one less piece of crypto code in the project.

## 6. Deployment shape (Render free tier)

```
GitHub repo ──push──► Render (builds & runs backend/app.py)
                          │
                          ├── serves frontend/ as static files (same process)
                          ├── connects to Supabase PostgreSQL via DATABASE_URL
                          │   (required for the deployed application)
                          ├── reads/writes the manually created Supabase schema
                          │   without creating or seeding tables
                          └── outbound calls to Razorpay / Cloudinary APIs
                              when their env vars are set
```

See `DEPLOY.md` for the actual click-by-click steps and environment
variables.

## 7. Where to look for what

| Question | File |
|---|---|
| "What does the app need to do?" | `REQUIREMENTS.md` |
| "How is X calculated / what's the exact rule for Y?" | `RULES.md` |
| "How do the pieces fit together?" | this file |
| "How do I run / deploy it?" | `README.md`, `DEPLOY.md` |
| "Show me the actual routes and schema" | `backend/app.py` (it's one file, read top to bottom) |
