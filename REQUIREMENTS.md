# Campus Eats — Requirements Document

## 1. Purpose

A food-ordering web app for the cafes and messes inside a single college
campus. Students and teachers order ahead (or bill in person); cafe/mess
owners manage their own menu and fulfil orders — all from one system.

## 2. Actors

| Actor | Description |
|---|---|
| **Student** | Customer account. Browses, orders, pays, reviews. |
| **Teacher** | Same permissions as Student — a separate role only so the account is labeled correctly. |
| **Restaurant (cafe/mess owner)** | Manages one linked restaurant: menu, orders, status, billing. |

A user is exactly one of these — there is no admin/super-user role in this
version (see §6, Out of Scope).

## 3. Functional requirements

### 3.1 Accounts & auth
- FR1: A person can sign up as Student, Teacher, or Restaurant.
- FR2: A Restaurant signup also creates its linked restaurant profile
  (name, type, location, description) in the same step.
- FR3: Sessions use a bearer token; passwords are never stored in plaintext.

### 3.2 Browsing & ordering (Student/Teacher)
- FR4: Browse all cafes/messes with rating, live crowd level, and open/closed
  status visible before opening one.
- FR5: View a restaurant's menu, grouped by category, with today's specials
  surfaced at the top.
- FR6: For a mess with weekly menu turned on, see **only today's items** by
  default, with an option to view the full week.
- FR7: Choose order type: **Dine-in**, **Takeaway**, or **Delivery**.
  Delivery requires an address and adds a delivery charge; dine-in and
  takeaway do not.
- FR8: Optionally schedule an order for a future time instead of ordering
  immediately.
- FR9: Pay online (Razorpay test mode) when configured; otherwise the order
  is still placed, marked unpaid ("pay at counter").
- FR10: View own order history with live status, and retry payment on an
  unpaid order.
- FR11: Rate (1–5 stars) + review a completed order, once.

### 3.3 Restaurant management (Restaurant role)
- FR12: Add / edit / delete menu items (name, price, category, veg flag,
  photo).
- FR13: Mark any item as "today's special" — shown at the top of the
  customer-facing menu.
- FR14: Toggle online/offline — offline restaurants don't accept new online
  orders and show as offline to customers.
- FR15: **Mess accounts only** may turn on a weekly menu: items are then
  assigned to a specific day of the week (Mon–Sun) instead of showing every
  day.
- FR16: View incoming orders and move them through a fixed status pipeline;
  cancel at any pre-completion stage.
- FR17: Bill a walk-in (in-person, unregistered) customer directly — select
  items, get a total, mark it paid — without needing a customer account.
- FR18: See a live crowd indicator (current backlog + estimated wait) for
  their own restaurant.

### 3.4 Cross-cutting
- FR19: Every order (online or walk-in) gets a restaurant-scoped, daily
  order number (like a token/counter number), separate from its internal
  database id.
- FR20: Image uploads (restaurant photo, menu item photo) go through a free
  external image host, since the app's own hosting has no persistent disk.

## 4. Non-functional requirements

- NFR1: **Zero-cost to run.** No paid service is required for the core app.
  Optional integrations (payments, images) must have a genuinely free tier
  and degrade gracefully (app still works) when not configured.
- NFR2: **No npm install/build step** is required for the frontend. The backend
  uses the Python standard library for its web layer and requires
  `psycopg2-binary` for the Supabase PostgreSQL connection, installed from
  `backend/requirements.txt`.
- NFR3: Runs on a free hosting tier (Render) with no persistent disk. Persistent
  application data must live in Supabase PostgreSQL, not in the Render
  filesystem.
- NFR4: The database schema is managed explicitly in Supabase. `app.py` must
  not create tables, run schema migrations automatically, or seed demo data
  during startup.
- NFR5: Understandable/explainable by the student who owns this project —
  favor a small number of plain files over a sprawling framework-generated
  structure.

## 5. Data entities (see ARCHITECTURE.md for the full schema)

Users, Restaurants, Menu Items, Orders, Order Items, Reviews, Sessions.

## 6. Out of scope (explicitly, for this version)

- An admin/super-user role that oversees all restaurants.
- Push notifications (order tracking is via polling in the browser tab).
- Multi-campus / multi-tenant support.
- Refunds or partial payments.
- Inventory/stock-count tracking per ingredient.
- Timezone-aware scheduling (see RULES.md §6 for the known limitation).
- Automated tests shipped in the repo (testing was done manually/via
  scripted scenarios during development — see the project's commit history
  for what was checked before each feature shipped).
