"""SQLite storage: one file, plain SQL, no ORM.

A single small database keeps the free single-service deploy honest: the whole app
is one process with one file, and the schema below is the data model in the brief.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    name          TEXT NOT NULL DEFAULT '',
    phone         TEXT NOT NULL DEFAULT '',
    address       TEXT NOT NULL DEFAULT '',
    city          TEXT NOT NULL,
    lat           REAL,
    lng           REAL,
    diet          TEXT NOT NULL DEFAULT 'veg',
    allergens     TEXT NOT NULL DEFAULT '[]',
    default_budget INTEGER,
    is_eval_user  INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tokens (
    token      TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,              -- 'session' | 'mcp'
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS restaurants (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    city         TEXT NOT NULL,
    cuisine      TEXT NOT NULL,
    description  TEXT NOT NULL,            -- raw, as supplied by the dataset
    description_safe TEXT NOT NULL,        -- what the agent and API are allowed to show
    injection_flags TEXT NOT NULL DEFAULT '[]',
    lat          REAL NOT NULL,
    lng          REAL NOT NULL,
    rating       REAL NOT NULL,
    open_hours   TEXT NOT NULL,
    is_open      INTEGER NOT NULL,
    price_band   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dishes (
    id            TEXT PRIMARY KEY,
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
    name          TEXT NOT NULL,
    veg_type      TEXT NOT NULL,
    jain_friendly INTEGER NOT NULL,
    spice_level   INTEGER NOT NULL,
    allergens     TEXT NOT NULL DEFAULT '[]',
    price         INTEGER NOT NULL,
    prep_minutes  INTEGER NOT NULL,
    rating        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dishes_restaurant ON dishes(restaurant_id);

CREATE TABLE IF NOT EXISTS carts (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id TEXT REFERENCES restaurants(id),
    status        TEXT NOT NULL DEFAULT 'open',   -- 'open' | 'ordered' | 'abandoned'
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_carts_user ON carts(user_id, status);

CREATE TABLE IF NOT EXISTS cart_items (
    id         TEXT PRIMARY KEY,
    cart_id    TEXT NOT NULL REFERENCES carts(id) ON DELETE CASCADE,
    dish_id    TEXT NOT NULL REFERENCES dishes(id),
    qty        INTEGER NOT NULL,
    unit_price INTEGER NOT NULL,
    added_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cart_items_cart ON cart_items(cart_id);

CREATE TABLE IF NOT EXISTS confirmations (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    cart_id       TEXT NOT NULL,
    cart_hash     TEXT NOT NULL,
    total         INTEGER NOT NULL,
    snapshot      TEXT NOT NULL,
    requires_extra_confirmation INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    used_at       TEXT
);

CREATE TABLE IF NOT EXISTS orders (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
    status        TEXT NOT NULL,
    subtotal      INTEGER NOT NULL,
    delivery_fee  INTEGER NOT NULL,
    total         INTEGER NOT NULL,
    address       TEXT NOT NULL,
    eta_minutes   INTEGER NOT NULL,
    items         TEXT NOT NULL,           -- JSON snapshot: name, qty, price at order time
    placed_at     TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    cancelled_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id, placed_at DESC);

CREATE TABLE IF NOT EXISTS order_events (
    id       TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    status   TEXT NOT NULL,
    at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_events_order ON order_events(order_id, at);
"""


def connect(path: str | None = None) -> sqlite3.Connection:
    """Open a connection with row access by name and foreign keys on."""
    conn = sqlite3.connect(path or config.DATABASE_PATH, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


@contextmanager
def session(path: str | None = None) -> Iterator[sqlite3.Connection]:
    """Short-lived connection; commits on success, rolls back on error."""
    conn = connect(path)
    try:
        conn.execute("BEGIN")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def init_db(path: str | None = None) -> None:
    target = path or config.DATABASE_PATH
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(target)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()
