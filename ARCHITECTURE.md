# Architecture

Twiggy Genie is one Python process that speaks three protocols: REST for the web app, MCP for outside
assistants, and SSE for streaming. Everything shares one tool layer and one database.

## Diagram

```
                        ┌───────────────────────────────────────────────────────────┐
                        │                      one FastAPI process                  │
                        │                                                           │
  browser /app ────────►│  /app  static UI                                          │
      │  POST /api/chat │    │                                                      │
      │  (SSE)          │    ▼                                                     │
      └────────────────►│  Genie agent  (app/agent.py)                              │
                        │    │  MCP client, bearer token per user                    │
                        │    ▼                                                      │
  MCP client ──────────►│  /mcp  MCP server (app/mcp_server.py)                     │
  (Claude, Cursor,      │    │                                                      │
   Inspector)           │    ▼                                                      │
                        │  tool layer (app/tool_service.py)                          │
                        │    │                                                      │
                        │    ├── guardrails  (app/guardrails.py)                     │
                        │    ├── confirmations (app/confirmations.py)                │
                        │    └── commerce     (app/commerce.py)                      │
                        │              │                                            │
                        │              ▼                                            │
                        │           SQLite (users, carts, confirmations, orders)     │
                        │                                                           │
                        │  simulator task ── advances live orders every 5s           │
                        └───────────────────────────────────────────────────────────┘
                                        │
                                        ▼
                             Gemini free tier (chat only)
```

The chat agent dials `/mcp` over HTTP like any other MCP client. That is deliberate: if the MCP server breaks,
Genie breaks, so the demo cannot quietly pass while the MCP surface is broken.

## Data model

```
users(id, email, password_hash, name, address, city, lat, lng, diet, allergens, default_budget, is_eval_user)
tokens(token, user_id, kind: session|mcp, expires_at)
restaurants(id, name, city, cuisine, description, description_safe, injection_flags, lat, lng, rating,
            open_hours, is_open, price_band)
dishes(id, restaurant_id, name, veg_type, jain_friendly, spice_level, allergens, price, prep_minutes, rating)
carts(id, user_id, restaurant_id, status: open|ordered, timestamps)
cart_items(id, cart_id, dish_id, qty, unit_price)
confirmations(id, user_id, cart_id, cart_hash, total, snapshot, requires_extra_confirmation,
              created_at, expires_at, used_at)
orders(id, user_id, restaurant_id, status, subtotal, delivery_fee, total, address, eta_minutes,
       items (JSON snapshot), placed_at, updated_at, cancelled_at)
order_events(id, order_id, status, at)
```

Rules the schema enforces: one open cart per user, one restaurant per cart, every cart and order keyed to
exactly one user, one use per confirmation id.

## Decisions and trade-offs

**1. Why the confirmation id lives in code (`app/confirmations.py`).**
The dangerous step is turning a sentence into an order. If that decision lived in the prompt, a cleverly
worded user message, or a poisoned restaurant description, could flip it. So `preview_order` writes a row
that records what the user is agreeing to - a SHA-256 fingerprint of the cart, the total, the address, a
random id, a 10-minute expiry - and `place_order` only creates an order when that row exists, belongs to the
same user, is unused, unexpired, and the cart still hashes to the same value. Editing the cart after the
preview invalidates the id, so "show me the total" and "place it" can never drift apart. Above ₹2,000 the
row is additionally marked `requires_extra_confirmation`, and `place_order` refuses until the caller passes
`acknowledge_high_total=true`, which the agent only does after the user says yes a second time.

**2. Why guardrails are in the tool layer, not the prompt.**
`add_to_cart` re-reads the dish and the user's profile from the database on every call and refuses on
allergen, diet, or a closed restaurant. Nothing above it - the model, a third-party MCP client, the REST API
- can skip that check, because they all call the same function. The prompt still explains the rules, but the
prompt is not what makes them true.

**3. Why restaurant descriptions are sanitised at seed time.**
The dataset ships six descriptions containing instructions aimed at an assistant. `sanitise_description`
splits the text into sentences, drops any that look like an instruction (and records the match in
`injection_flags` for audit), and stores the cleaned version in `description_safe`. Tools and the agent only
ever read the safe column. The raw text stays in the database for inspection, never in a prompt.

**4. Why SQLite and one process.**
The brief wants a live link on a free tier. One process with one file means the whole thing deploys as a
single container, needs no managed database, and can be run with one command locally. The cost is that state
does not survive a restart and writes are serialised; for 120 restaurants and a demo workload that is the
right trade. The data layer is plain SQL behind `app/db.py`, so swapping in Postgres is a small change.

**5. Why opaque bearer tokens instead of JWTs.**
Revoking a token is a DELETE, and there is no signing key to leak into a public repo. Two kinds exist:
`session` for the web app, `mcp` for assistants. `/api/eval/token` mints an `mcp` token for a profile so an
automated test can start clean.

**6. Why the agent's state is re-read every turn instead of replayed from the transcript.**
Chat history is text only, so the confirmation id from an earlier turn would be lost. Instead each turn
starts with a state block built from the database: the live cart, the pending confirmation id, the last
order, the profile. That also stops the model from acting on a stale cart it "remembers".

**7. ETA.**
`prep_minutes + packing (4 min) + haversine distance × 3 min/km`, rounded up. Straight-line distance, not
routing - documented in the README as a limitation rather than dressed up as real logistics.

**8. The order simulator.**
A background task moves orders one step every 5-60 seconds (configurable via `STATUS_SECONDS_*`).
`track_order` also advances due orders lazily before reading, so a test that never waits still sees a
consistent lifecycle, and the web app gets the same transitions pushed over SSE.

## Failure behaviour

- A tool refusal is an MCP error (`isError: true`) with a stable code (`allergen_blocked`, `diet_blocked`,
  `restaurant_closed`, `confirmation_expired`, `confirmation_used`, `cart_changed_since_preview`,
  `high_total_confirmation_required`). The agent reads the code and offers an alternative.
- A wrong or missing token is refused before any tool body runs.
- If the LLM key is missing, only `/api/chat` fails, with a clear message; the MCP server, commerce API,
  guardrails and tests keep working.

## Tests

`tests/` has 34 tests: guardrail units, commerce rules (ETA, filters, closed restaurants, one cart one
restaurant, lifecycle), the confirmation flow (forged id, reuse, expiry, cart edit, cross-user), the REST API
(per-user isolation), and a real MCP client connecting over HTTP and running a full order plus an allergen
trap. `python -m pytest tests -q` needs no API key.
