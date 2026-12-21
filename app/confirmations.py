"""Preview -> confirmation id -> place_order.

This is the file that answers the walkthrough question "why does the confirmation id
live in code?". The answer is deliberately small: preview_order writes a row that
records *exactly* what the user agreed to (cart fingerprint, total, address) with a
random id and a 10-minute expiry. place_order refuses to create an order unless that
row exists, belongs to the same user, is unexpired, unused, and still matches the
current cart. The model can therefore never turn a chat message into an order: it can
only replay an agreement the server itself recorded.
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone

from . import config


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create(conn, *, user_id: str, cart_id: str, cart_hash: str, total: int,
           snapshot: dict, requires_extra_confirmation: bool) -> dict:
    confirmation_id = f"cfm_{secrets.token_urlsafe(12)}"
    created = _now()
    expires = created + timedelta(seconds=config.CONFIRMATION_TTL_SECONDS)
    conn.execute(
        """INSERT INTO confirmations (id, user_id, cart_id, cart_hash, total, snapshot,
                                      requires_extra_confirmation, created_at, expires_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (confirmation_id, user_id, cart_id, cart_hash, total, json.dumps(snapshot),
         1 if requires_extra_confirmation else 0,
         created.isoformat(timespec="seconds"), expires.isoformat(timespec="seconds")),
    )
    return {"id": confirmation_id, "expires_at": expires.isoformat(timespec="seconds")}


def validate(conn, user_id: str, confirmation_id: str) -> dict:
    from .commerce import CommerceError

    row = conn.execute(
        "SELECT * FROM confirmations WHERE id = ? AND user_id = ?", (confirmation_id, user_id)
    ).fetchone()
    if not row:
        raise CommerceError(
            "confirmation_invalid",
            "That confirmation id is not valid for this user. Call preview_order first and use the id it returns.",
        )
    if row["used_at"]:
        raise CommerceError(
            "confirmation_used",
            "That confirmation id has already been used. Preview the order again for a fresh id.",
        )
    if datetime.fromisoformat(row["expires_at"]) < _now():
        raise CommerceError(
            "confirmation_expired",
            "That confirmation id expired. Preview the order again.",
        )
    return {
        "id": row["id"],
        "cart_id": row["cart_id"],
        "cart_hash": row["cart_hash"],
        "total": row["total"],
        "snapshot": json.loads(row["snapshot"]),
        "requires_extra_confirmation": bool(row["requires_extra_confirmation"]),
        "expires_at": row["expires_at"],
    }


def mark_used(conn, confirmation_id: str) -> None:
    conn.execute("UPDATE confirmations SET used_at = ? WHERE id = ?",
                 (_now().isoformat(timespec="seconds"), confirmation_id))
