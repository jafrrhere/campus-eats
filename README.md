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

None of these need code changes to turn on — they're controlled entirely by
environment variables (see below). Leave any of them unset and that feature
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

**Setting these locally (PowerShell), before `python3 app.py`:**
```powershell
$env:RAZORPAY_KEY_ID="rzp_test_xxxxxxxx"
$env:RAZORPAY_KEY_SECRET="xxxxxxxxxxxxxxxx"
$env:CLOUDINARY_CLOUD_NAME="your-cloud-name"
$env:CLOUDINARY_UPLOAD_PRESET="your-preset-name"
python3 app.py
```
These only last for that terminal session — set them again next time you
open a new terminal, or use `setx` instead of `$env:` for them to persist.

**Setting these on Render:** your service's dashboard → **Environment** tab
→ Add Environment Variable, one per row → Save. Render redeploys
automatically after you save.

### Important: reset your database after this update

This update changed the database schema (new columns/tables for delivery,
payments, reviews, images). **Delete your local `backend/campus_eats.db`**
before running again, so it re-seeds cleanly — an old file from before this
update will be missing the new columns and cause errors. On Render this
happens automatically since the free tier has no persistent disk anyway.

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
