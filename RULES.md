# Campus Eats — Business Rules

Precise rules encoded in `backend/app.py`, gathered in one place so they
don't have to be reverse-engineered from the code (or re-explained from
memory in a viva). Each section names the enforcing function(s).

## 0. Database ownership and schema rules

- The production database is **Supabase PostgreSQL**.
- The seven application tables (`users`, `restaurants`, `menu_items`, `orders`,
  `order_items`, `reviews`, `sessions`) are created and maintained manually in
  Supabase.
- `backend/app.py` must not create tables at startup. There is no automatic
  schema creation or demo-data seeding in the production application.
- If a schema change is required, update the Supabase schema first using SQL,
  then deploy the application code that depends on it.
- `DATABASE_URL` is the connection boundary between the application and
  Supabase. Secrets must be supplied through local `.env` files or deployment
  environment variables, never committed to source control.
- Render's local filesystem is not persistent application storage. Database
  records belong in Supabase; uploaded image files belong in Cloudinary.

## 1. Roles & permissions

| Action | Student/Teacher | Restaurant |
|---|---|---|
| Browse restaurants, view menu | ✅ | ✅ |
| Place an online order | ✅ | ❌ |
| Bill a walk-in / offline order | ❌ | ✅ (own restaurant only) |
| Add/edit/delete menu items | ❌ | ✅ (own restaurant only) |
| Change an order's status | ❌ | ✅ (own restaurant's orders only) |
| Leave a review | ✅ (own completed orders only) | ❌ |
| Toggle online/offline, weekly menu | ❌ | ✅ (own restaurant only) |

Enforced by `_require_role()` plus an explicit ownership check
(`restaurant["user_id"] == user["id"]`, or `order["customer_id"] ==
user["id"]`) in every route that touches another party's data — role alone
is never sufficient, ownership is always checked too.

## 2. Order types & charges

- Three **online** order types: `dine_in`, `takeaway`, `delivery`.
- One **offline** type: `walk_in` (created only via `POST
  /api/offline-orders`, by the restaurant itself, never by a customer).
- **Only `delivery` carries a delivery charge** (flat `DELIVERY_CHARGE`,
  default ₹25, env-configurable). Dine-in and takeaway are always
  charge-free. Walk-in orders never carry a delivery charge (no delivery
  is happening).
- `delivery` **requires** a non-empty `delivery_address`. The other three
  types ignore it even if one is sent.

## 3. Order status pipeline

```
scheduled ──► placed ──► accepted ──► preparing ──► ready ──► completed
    │            │           │             │            │
    └────────────┴───────────┴─────────────┴────────────┴──► cancelled
```

- A **restaurant** may only move an order to a status listed as reachable
  from its current status in `STATUS_TRANSITIONS` — e.g. `placed` can go to
  `accepted` or `cancelled`, never straight to `ready`.
- `scheduled` is the only status a restaurant can jump two steps from
  (straight to `accepted`) — letting them start prepping an order ahead of
  its scheduled time if they want to.
- `completed` and `cancelled` are terminal — no further transitions.
- **Walk-in orders skip the pipeline entirely** — they're inserted directly
  as `completed` (see §4), since billing happens after the food is already
  served.

## 4. Walk-in / offline billing

- Created only by the restaurant, for its own restaurant, via
  `POST /api/offline-orders`.
- `customer_id` is `NULL` (no account involved); displayed to the
  restaurant as "Walk-in customer".
- Inserted with `status='completed'` and `payment_status='paid'`
  immediately — the transaction already happened in person by the time
  it's being entered.
- Still validated against the **same** menu rules as an online order
  (item must exist, be available, and — for a weekly mess — be on
  *today's* menu). A restaurant can't accidentally bill for an item that
  isn't actually being served right now.
- Still gets an `order_number` from the same per-restaurant daily counter
  as online orders (§7) — so a printed/shown token number is consistent
  whether the order came from the app or the counter.

## 5. Live crowd indicator

Computed fresh on every read (`crowd_info()`), not stored. Three inputs:

1. **Current backlog** — count of this restaurant's orders with status in
   `('placed', 'accepted', 'preparing', 'ready')`. Completed/cancelled
   orders don't count as "waiting."
2. **Recent throughput** — count of orders that reached `completed` in the
   last 30 minutes, used as a stand-in for "orders finished per minute":
   `rate = completed_in_last_30_min / 30`.
3. **Fallback rate** — if nothing has completed in the last 30 minutes,
   `rate` is floored at `0.15/min` (~1 order every ~7 minutes) rather than
   left at zero, specifically so the wait-time formula below never divides
   by zero or reports an infinite wait on a slow morning.

```
estimated_wait_minutes = clamp(round(backlog / rate), min=2, max=45)   [if backlog > 0, else 0]

level:
  backlog <= 2   → 🟢 Low crowd
  backlog <= 5   → 🟡 Moderate crowd
  backlog  > 5   → 🔴 Very busy

If the restaurant is offline: level = "offline", no wait time shown.
```

This is a heuristic, not a queueing-theory-correct estimate — it's built
to be directionally right and cheap to compute from data the app already
has, not to be a precise ETA.

## 6. Order scheduling

- A customer may attach `scheduled_for` (an ISO datetime) to a `dine_in`,
  `takeaway`, or `delivery` order. Walk-in orders can't be scheduled (they
  represent something already happening).
- Rejected with a 400 if `scheduled_for` isn't a valid ISO datetime, or if
  it isn't strictly in the future at the moment the order is placed.
- An order with a valid future `scheduled_for` is inserted with
  `status='scheduled'` instead of `'placed'`.
- **Promotion:** any `scheduled` order whose time has arrived is flipped to
  `placed` the next time anyone reads the orders/restaurant for that
  restaurant (`promote_due_scheduled_orders()`) — see ARCHITECTURE.md §5
  for why this is lazy rather than a background timer.
- **Known limitation — no timezone conversion.** The datetime the browser
  sends is compared against the server's own clock as-is, with no
  timezone offset applied. This works correctly as long as the people
  using the app and the server are in (or close enough to) the same
  timezone, which is the expected case for a single-campus deployment.
  It is not correct for a deployment spanning multiple timezones — a known
  and accepted limitation for this version, not a bug to chase, see
  REQUIREMENTS.md §6.

## 7. Order numbering

- Every order — online or walk-in — gets an `order_number`: count of that
  restaurant's orders already placed **today** (by created-date, UTC), plus
  one. So it behaves like a per-restaurant, per-day token/counter number
  (`Order #1`, `#2`, ...), not the raw database id.
- Independent per restaurant: two different restaurants' `#1` for the day
  are unrelated orders.
- Resets naturally each day since it's computed from `COUNT(...) WHERE
  substr(created_at,1,10) = today`, not stored as a running total.
- The database `id` column still exists and is what API routes use
  internally (`/api/orders/{id}`) — `order_number` is purely the
  human/display-facing number.

## 8. Weekly menu (messes only)

- `weekly_menu_enabled` can only be set to `true` on a restaurant whose
  `type` is `'mess'` — attempting it on a `'cafe'` is rejected with a 400.
  Cafes always show a single fixed menu.
- **While `weekly_menu_enabled` is off** (the default, and the only option
  for cafes): every menu item's `day_of_week` is forced to `NULL`
  regardless of what's sent, and the full item list is shown every day.
- **While on:** every new/edited item **must** have a `day_of_week` (0 =
  Monday .. 6 = Sunday). Customers browsing that restaurant see only
  today's items by default (`GET /api/restaurants/:id` filters by the
  server's current weekday), with the complete week available via the same
  endpoint's `weekly_menu` field for anyone who wants to look ahead.
- **Ordering is restricted to today's items** when weekly menu is on, even
  if a client sends a different day's `menu_item_id` — `"X isn't on
  today's menu"` (400). This applies to both online orders and walk-in
  billing.

## 9. Today's specials

- Any menu item (cafe or mess, any day) can be flagged `is_special` by its
  restaurant — independent of the weekly-menu feature.
- This is a **manual toggle**, not a date-based auto-reset — "special"
  means "the restaurant currently has this flagged," not "flagged exactly
  today and no other day." The restaurant is expected to un-flag it
  themselves when it's no longer the case. (See REQUIREMENTS.md /
  ARCHITECTURE.md if extending this to auto-expire.)
- Special items are shown in a dedicated "Today's Specials" block at the
  top of the customer-facing menu, in addition to their normal spot in
  their category — not a replacement for it.

## 10. Reviews

- Only the customer who placed an order may review it, and only once the
  order's status is `completed`.
- One review per order (`orders.id` is `UNIQUE` on `reviews.order_id`) —
  a second attempt is rejected with a 409.
- A restaurant's average rating and review count are computed live
  (`AVG`/`COUNT` over its reviews), not cached.

## 11. Payments (Razorpay, test mode)

- Entirely optional — gated on both `RAZORPAY_KEY_ID` and
  `RAZORPAY_KEY_SECRET` being set. If either is missing, no payment step is
  offered anywhere and every order is simply left `payment_status='unpaid'`
  (treated as "pay at the counter").
- A Razorpay order is created **after** the local order already exists and
  is committed — if the Razorpay API call fails for any reason, the local
  order still stands; the customer just isn't offered a payment step for
  it (can still be paid at the counter).
- Payment is only marked `paid` after signature verification
  (`hmac_sha256(key_secret, "{order_id}|{payment_id}")`) succeeds
  server-side — the client's word alone is never trusted.

## 12. Image uploads (Cloudinary)

- Entirely optional — gated on both `CLOUDINARY_CLOUD_NAME` and
  `CLOUDINARY_UPLOAD_PRESET` being set. Upload attempts return a plain 400
  explaining that it isn't configured, rather than a confusing failure.
- Only a `restaurant` account can upload, and only for its own restaurant
  profile or its own menu items.
- Uses an **unsigned** upload preset specifically so no API secret needs to
  live on the server for this feature (see ARCHITECTURE.md §5).
- Capped at 6MB per upload (`MAX_UPLOAD_BYTES`), rejected with 413 above
  that, to avoid an accidental huge upload tying up the request thread.
