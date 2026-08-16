# Deploying Campus Eats for free

**Recommended: [Render](https://render.com)** — it's the one host that
currently gives a genuinely free, no-credit-card web service that can run an
arbitrary Python process (not just static files), which is what this app
needs. (Railway removed its free tier in 2023 — it's trial-credits-only now.
Most other "free" Python hosts are static-site-only or require a WSGI
framework.)

## The one thing to know before you deploy

Render's **free** web services don't include a persistent disk. Your SQLite
database file lives fine while the service is running, but:

- Free services **spin down after 15 minutes of no traffic**, and the next
  request wakes it back up (~30–60 seconds delay).
- Data can reset back to the seeded demo state on restart/redeploy, since
  there's no persistent disk to hold `campus_eats.db` between them.

**For a college project demo, this is usually fine** — the app always comes
back up with working seeded data, so it's never "broken," and if you're
demoing live, place your orders during the live session. If you need orders
to genuinely persist long-term (e.g. it's graded by evaluators poking at it
over several days), see **"If you need real persistence"** at the bottom.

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
   - **Build Command:** (leave blank, or `echo "no build needed"`) — there's
     nothing to install since the app only uses the standard library.
   - **Start Command:** `python3 app.py`
   - **Instance Type:** Free

   (If Render offers "Deploy from Blueprint" instead, it'll pick all of this
   up automatically from `render.yaml` in the repo root.)

5. Click **Deploy**. After the build finishes you'll get a URL like
   `https://campus-eats-xxxx.onrender.com` — that's your live site, with
   HTTPS included automatically. Share that link for the demo/submission.

That's it — no environment variables to set. The app already reads the
`PORT` Render assigns automatically (falls back to 8000 for local runs).

## Turning on payments / image uploads on the live site

Your local `backend/.env` file **never reaches Render** — it's excluded by
`.gitignore`, so it isn't part of what you `git push`. That's intentional:
Render gets its own copy of each variable, entered directly in its
dashboard, which is the standard place for secrets to live for a deployed
app (never in the repo, not even a gitignored file that could theoretically
be uploaded some other way by mistake).

To turn on Razorpay/Cloudinary on the live site: your Render service →
**Environment** tab → **Add Environment Variable**, one row per key
(`RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `CLOUDINARY_CLOUD_NAME`,
`CLOUDINARY_UPLOAD_PRESET`, and optionally `DELIVERY_CHARGE`) → **Save
Changes**. Render redeploys automatically once you save. Full instructions
for getting each value for free are in `README.md`.

## If you need real persistence

Two options, roughly in order of effort:

- **Add a Render persistent disk** ($0.25/GB/month — cheapest is well under
  $1/month for a SQLite file this size) under your service's **Disks** tab,
  mounted at `backend/`. This is the smallest change: nothing in the code
  needs to move.
- **Migrate to Render's free PostgreSQL** instead of SQLite. This is more
  work (swapping `sqlite3` calls for a Postgres driver) but Render's free
  Postgres persists for 30 days at a time and is meant for exactly this. Ask
  me if you want help making that change — it's a bounded, mechanical
  rewrite of the `get_db()`/query layer in `app.py`, the rest of the app
  doesn't need to change.
