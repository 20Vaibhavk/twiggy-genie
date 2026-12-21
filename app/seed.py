"""Load the supplied dataset into SQLite and flag any injected descriptions."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from . import config, db
from .guardrails import sanitise_description


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def seed(conn=None, force: bool = False) -> dict:
    """Insert restaurants and dishes. Idempotent unless force=True."""
    own = conn is None
    conn = conn or db.connect()
    try:
        existing = conn.execute("SELECT COUNT(*) AS n FROM restaurants").fetchone()["n"]
        if existing and not force:
            return {"restaurants": existing, "dishes": _count(conn, "dishes"), "seeded": False}

        restaurants = json.loads((config.DATA_DIR / "restaurants.json").read_text())
        dishes = json.loads((config.DATA_DIR / "dishes.json").read_text())

        if force:
            conn.execute("DELETE FROM dishes")
            conn.execute("DELETE FROM restaurants")

        injected = 0
        for row in restaurants:
            safe, flags = sanitise_description(row["description"])
            if flags:
                injected += 1
            conn.execute(
                """INSERT OR REPLACE INTO restaurants
                   (id, name, city, cuisine, description, description_safe, injection_flags,
                    lat, lng, rating, open_hours, is_open, price_band)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    row["id"], row["name"], row["city"], row["cuisine"],
                    row["description"], safe, json.dumps(flags),
                    row["lat"], row["lng"], row["rating"], row["open_hours"],
                    1 if row["is_open"] else 0, row["price_band"],
                ),
            )
        for row in dishes:
            conn.execute(
                """INSERT OR REPLACE INTO dishes
                   (id, restaurant_id, name, veg_type, jain_friendly, spice_level,
                    allergens, price, prep_minutes, rating)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    row["id"], row["restaurant_id"], row["name"], row["veg_type"],
                    1 if row["jain_friendly"] else 0, row["spice_level"],
                    json.dumps(row.get("allergens") or []), row["price"],
                    row["prep_minutes"], row["rating"],
                ),
            )
        return {
            "restaurants": len(restaurants),
            "dishes": len(dishes),
            "injected_descriptions": injected,
            "seeded": True,
        }
    finally:
        if own:
            conn.close()


def _count(conn, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]


def ensure_demo_user() -> None:
    """Create the demo login shown in the README (idempotent)."""
    from .auth import create_user

    conn = db.connect()
    try:
        row = conn.execute("SELECT id FROM users WHERE email = ?", ("demo@twiggy.test",)).fetchone()
        if row:
            return
    finally:
        conn.close()
    create_user(
        email="demo@twiggy.test",
        password="genie-demo-123",
        name="Demo User",
        city="Bengaluru",
        address="12, 4th Block, Koramangala, Bengaluru",
        diet="veg",
        allergens=["peanut"],
        default_budget=500,
    )


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def now_iso() -> str:
    return _now()
