# Campus Eats

A food-ordering website for ordering from the cafes and messes inside a
college campus — built for a college project. Students and teachers browse
menus and order **dine-in** or **takeaway**; cafe/mess owners manage their
menu and incoming orders from their own dashboard.

## Why it's built this way

The frontend is plain HTML/CSS/JS and has no npm build step. The backend uses
Python's standard library for the HTTP/API layer and `psycopg2-binary` for
the production PostgreSQL connection to Supabase. That means:

- It runs on a machine with Python 3 and the dependencies in
`backend/requirements.txt` installed.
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
│   ├── app.py          # HTTP server, REST API, database queries
│   ├── requirements.txt # Python dependency for PostgreSQL/Supabase
│   └── .env.example    # environment-variable template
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

The production application uses **Supabase PostgreSQL**. The database schema
is created and managed manually in Supabase; `app.py` does **not** create
tables, run schema migrations, or seed demo data.

For local development, set `DATABASE_URL` in `backend/.env` to the same
Supabase PostgreSQL connection string used by the deployment and install the
backend dependency with `pip install -r backend/requirements.txt`. The app
expects the required tables to already exist in Supabase.

### Demo accounts (if present in your Supabase database)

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

## v2 additions: delivery, payments, ratings, images

- **Order types** are now Dine-in, Takeaway, or **Delivery** (with a delivery
  address field). Only delivery orders get a delivery charge added — dine-in
  and takeaway stay free. The charge amount is set by the `DELIVERY_CHARGE`
  environment variable (defaults to ₹25).
- **Payments** go through **Razorpay in test mode** — a real checkout flow
  with no real money involved, using Razorpay's `rzp_test_...` keys. If
  those keys aren't set as environment variables, the app just skips the
  payment step entirely (orders still work, marked "unpaid" — treat that as
  "pay at the counter" for the demo).
- **Ratings & reviews**: once an order reaches `completed`, the customer who
  placed it can leave a 1–5 star rating + optional comment. Restaurant cards
  and detail pages show the average rating and review count.
- **Photos** for a restaurant's profile and individual menu items, uploaded
  from the vendor's own device, stored via a free **Cloudinary** account
  (needed because Render's free tier has no persistent disk to save
  uploaded files to directly).

These features are controlled by environment variables (see below). Leave any of them unset and that feature
just quietly stays off; the app still works.

### Environment variables

| Variable | Required for | Where to get it |
|---|---|---|
| `RAZORPAY_KEY_ID` | Payments | Razorpay Dashboard → test mode → API Keys |
| `RAZORPAY_KEY_SECRET` | Payments | same place, shown once when generated |
| `CLOUDINARY_CLOUD_NAME` | Image uploads | Cloudinary Dashboard homepage |
| `CLOUDINARY_UPLOAD_PRESET` | Image uploads | Settings → Upload → an **unsigned** preset you create |
| `DELIVERY_CHARGE` | optional | flat rupee amount, defaults to `25` |
| `PORT` | set automatically by Render | don't set this yourself |

**Setting up Razorpay (free, test mode, no KYC needed):**
1. Sign up at [dashboard.razorpay.com](https://dashboard.razorpay.com).
2. Make sure you're in **Test Mode** (toggle in the dashboard).
3. Account & Settings → API Keys → Generate Test Key. Copy the **Key Id**
   (`rzp_test_...`) and **Key Secret** — the secret is shown once, save it.
4. Test payments use dummy card `4111 1111 1111 1111`, any future expiry,
   any CVV — no real money ever moves in test mode.

**Setting up Cloudinary (free tier):**
1. Sign up at [cloudinary.com](https://cloudinary.com).
2. Your **Cloud name** is right on the dashboard homepage.
3. Go to Settings → Upload → "Upload presets" → **Add upload preset**.
   Set **Signing Mode** to **Unsigned**, save, and copy its name — that's
   your `CLOUDINARY_UPLOAD_PRESET`. (Unsigned means no API secret needs to
   sit on the server, which keeps this simple and free.)

**Setting these locally — the easy way: a `.env` file.**
Copy `backend/.env.example` to `backend/.env` and fill in your values:
```
CLOUDINARY_CLOUD_NAME=your-cloud-name
CLOUDINARY_UPLOAD_PRESET=your-preset-name
RAZORPAY_KEY_ID=rzp_test_xxxxxxxx
RAZORPAY_KEY_SECRET=xxxxxxxxxxxxxxxx
```
`app.py` loads this file automatically on startup (a few lines of plain
Python — no extra package needed). **`backend/.env` is already listed in
`.gitignore`**, so it never gets committed or pushed to GitHub — only the
blank `.env.example` template is. This is the standard way to keep secrets
out of source control: real values live in a file that stays on your
machine only.

**Alternative — setting them per PowerShell session instead:**
```powershell
$env:RAZORPAY_KEY_ID="rzp_test_xxxxxxxx"
$env:RAZORPAY_KEY_SECRET="xxxxxxxxxxxxxxxx"
$env:CLOUDINARY_CLOUD_NAME="your-cloud-name"
$env:CLOUDINARY_UPLOAD_PRESET="your-preset-name"
python3 app.py
```
These only last for that terminal session — set them again next time you
open a new terminal, or use `setx` instead of `$env:` for them to persist.
A real environment variable set this way always takes priority over
anything in `.env`, if both happen to be set.

**Setting these on Render:** your service's dashboard → **Environment** tab
→ Add Environment Variable, one per row → Save. Render redeploys
automatically after you save.

### Database schema management

The seven application tables are created manually in Supabase. `app.py` does
not create tables or seed records. If the schema changes, apply the required
SQL change in Supabase first, then deploy the matching application code. Do
not delete or recreate the production database as part of an application
restart or deployment.

## v2 additions: delivery, payments, ratings, images

- **Order types** are now Dine-in, Takeaway, or **Delivery** (with a delivery
  address field). Only delivery orders get a delivery charge added — dine-in
  and takeaway stay free. The charge amount is set by the `DELIVERY_CHARGE`
  environment variable (defaults to ₹25).
- **Payments** go through **Razorpay in test mode** — a real checkout flow
  with no real money involved, using Razorpay's `rzp_test_...` keys. If
  those keys aren't set as environment variables, the app just skips the
  payment step entirely (orders still work, marked "unpaid" — treat that as
  "pay at the counter" for the demo).
- **Ratings & reviews**: once an order reaches `completed`, the customer who
  placed it can leave a 1–5 star rating + optional comment. Restaurant cards
  and detail pages show the average rating and review count.
- **Photos** for a restaurant's profile and individual menu items, uploaded
  from the vendor's own device, stored via a free **Cloudinary** account
  (needed because Render's free tier has no persistent disk to save
  uploaded files to directly).

## v3 additions: weekly menus, specials, crowd, billing, scheduling

- **Weekly menu (mess accounts only)**: a mess can turn on a toggle that
  makes its menu different for each day of the week. Customers
  automatically see today's items; a "View full week" link shows the whole
  schedule. Cafes always show one fixed menu — the toggle isn't offered to
  them. See `RULES.md` §8 for the exact rules.
- **Today's specials**: any item (cafe or mess) can be flagged as a
  special by its restaurant — shown in a dedicated block at the top of the
  customer-facing menu. This is a manual toggle the restaurant turns on/off
  themselves, not an automatic daily reset (`RULES.md` §9).
- **Online/offline status**: the restaurant's existing open/closed toggle is
  now framed as Online/Offline throughout the UI — offline restaurants
  don't accept new online orders and show as offline to customers.
- **Walk-in / offline billing**: restaurants get a "Bill a walk-in" tab —
  a simple point-of-sale flow for in-person customers who didn't order
  through the app. It records the sale (contributing to order history and
  the crowd indicator) and marks it paid immediately, no customer account
  needed.
- **Live crowd indicator**: 🟢/🟡/🔴 badge + estimated wait time on every
  restaurant, computed from current order backlog and recent completion
  rate. Fully explained, formula and all, in `RULES.md` §5.
- **Order numbers**: every order (online or walk-in) gets a friendly,
  per-restaurant, per-day order number ("Order #7") separate from its
  internal database id — resets each day automatically.
- **Order scheduling**: dine-in, takeaway, and delivery orders can be
  scheduled for a future time instead of placed immediately. Known
  limitation: no timezone conversion — see `RULES.md` §6.

New project docs, if you want the fuller picture beyond this README:
- **`REQUIREMENTS.md`** — what the app is supposed to do, by actor.
- **`ARCHITECTURE.md`** — how the pieces fit together, and *why* each major
  decision was made (useful if you get asked "why didn't you use X" in a
  review).
- **`RULES.md`** — the exact business rules and formulas (status
  transitions, crowd calculation, delivery charge logic, etc.) in one place.

### Reminder: reset your database again after this update

Same as before — the schema changed again (order numbers, scheduling,
weekly menus, specials, walk-in orders). **Delete
`backend/campus_eats.db`** before running locally. Render's free tier
resets its storage on its own, so nothing to do there.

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
