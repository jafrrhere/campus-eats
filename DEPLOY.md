# Deploying Campus Eats for free

**Recommended: [Render](https://render.com)** — it's the one host that
currently gives a genuinely free, no-credit-card web service that can run an
arbitrary Python process (not just static files), which is what this app
needs. (Railway removed its free tier in 2023 — it's trial-credits-only now.
Most other "free" Python hosts are static-site-only or require a WSGI
framework.)

## Storage: use Supabase (Postgres), not Render's local disk

Render's **free** web services have no persistent disk at all — not
expensive, just not offered on the free tier. Anything written to the
local filesystem (like a SQLite file) gets wiped on every restart, and free
services restart often (they spin down after 15 minutes of no traffic).
Render's own free Postgres isn't a fix either — it auto-deletes 30 days
after creation.

**The app is already built to use a real Postgres database instead when
you give it one** — nothing else changes. [Supabase](https://supabase.com)
is a genuinely free way to get that: a real Postgres database that never
gets forcibly deleted (it only *pauses* after 7 days with zero traffic —
one click in the dashboard un-pauses it, with all data intact).

### Getting your Supabase connection string

1. In your Supabase project → **Connect** (top of the dashboard) or
   **Project Settings → Database**.
2. Look for the **Connection string** section, **URI** tab. Copy it — it
   looks like:
   ```
   postgresql://postgres.xxxxxxxxxxxx:[YOUR-PASSWORD]@aws-0-xx-xxxx-1.pooler.supabase.com:6543/postgres
   ```
3. Replace `[YOUR-PASSWORD]` with your actual database password (the one
   you set when creating the project — reset it under **Database →
   Settings** if you don't remember it).
4. Prefer the **pooled/transaction-mode connection** (usually port `6543`,
   labeled "Transaction pooler" or similar in the dashboard) over the
   direct connection (`5432`) if you're offered a choice — it holds up
   better against a server that opens a fresh connection per request, which
   is how this app is written.

That full string is your `DATABASE_URL`.

### Using it locally

Add it to `backend/.env` (see `backend/.env.example`):
```
DATABASE_URL=postgresql://postgres.xxxx:yourpassword@aws-0-xx-xxxx-1.pooler.supabase.com:6543/postgres
```
Run `python3 app.py` as normal — the startup log will tell you which
database it connected to. Leave `DATABASE_URL` blank (or delete the line)
to fall back to the local SQLite file instead, e.g. for a quick offline
test — nothing else about the app changes either way.

### Using it on Render

Same variable, entered directly in Render's dashboard (see below) rather
than committed anywhere — never paste your real connection string into a
file you `git add`.

## Steps

1. **Push this project to GitHub.**
   ```
   cd campus-eats
   git init
   git add .
   git commit -m "Campus Eats"
   ```
   Create an empty repo on GitHub, then:
   ```
   git remote add origin <your-repo-url>
   git branch -M main
   git push -u origin main
   ```

2. **Sign up at [render.com](https://render.com)** (GitHub login is fastest,
   no card required for the free tier).

3. **New + → Web Service**, connect your GitHub repo.

4. Fill in:
   - **Root Directory:** `backend`
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `python3 app.py`
   - **Instance Type:** Free

   (If Render offers "Deploy from Blueprint" instead, it'll pick all of this
   up automatically from `render.yaml` in the repo root.)

5. Before or right after your first deploy, add your environment
   variables — your service → **Environment** tab → **Add Environment
   Variable**, one row per key:
   - `DATABASE_URL` — your Supabase connection string (see above). Without
     this, the app still runs, just back on the local SQLite file that
     Render will reset on its own.
   - `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` — optional, for payments.
   - `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_UPLOAD_PRESET` — optional, for
     photo uploads.
   - `DELIVERY_CHARGE` — optional, defaults to 25.

   **Save Changes** — Render redeploys automatically.

6. After the build finishes you'll get a URL like
   `https://campus-eats-xxxx.onrender.com` — that's your live site, with
   HTTPS included automatically. Share that link for the demo/submission.

The app already reads the `PORT` Render assigns automatically (falls back
to 8000 for local runs) — nothing to configure there.

## What still resets on Render's free tier, and what doesn't, now

- **Your data (users, orders, menus, reviews) — persists.** It lives in
  Supabase now, not in the Render container, so a Render restart/redeploy/
  spin-down no longer touches it.
- **Uploaded photos — already persisted**, and always were: they live on
  Cloudinary, not on Render, regardless of the database question. (What
  used to "lose" photos was really the database forgetting which URL
  belonged to which item — fixed by the same database move above.)
- **The Render service itself still spins down after 15 minutes idle**,
  with the usual ~30–60 second wake-up delay on the next request. That's
  a Render free-tier behavior independent of storage, and still the
  tradeoff you're making for $0/month compute.
