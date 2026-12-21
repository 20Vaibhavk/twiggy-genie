"""Accounts and bearer tokens.

Two kinds of token, both opaque random strings stored hashed-free in SQLite:
* session tokens - what the Genie web app sends in its `Authorization` header
* mcp tokens     - what an MCP client sends to /mcp, and what /api/eval/token returns

Opaque server-side tokens were chosen over JWTs on purpose: revoking one is a
DELETE, and there is no signing key to leak into a public repo.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone

from . import config, db
from .guardrails import normalise_allergens, normalise_diet
from .seed import new_id


def _now() -> datetime:
    return datetime.now(timezone.utc)


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or config.PASSWORD_SALT
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000)
    return digest.hex()


def verify_password(password: str, stored: str) -> bool:
    return hmac.compare_digest(hash_password(password), stored)


def create_user(
    *,
    email: str,
    password: str,
    name: str = "",
    city: str,
    address: str = "",
    diet: str = "veg",
    allergens=None,
    default_budget: int | None = None,
    is_eval_user: bool = False,
    conn=None,
) -> dict:
    """Create a user row. Raises ValueError if the email already exists."""
    own = conn is None
    conn = conn or db.connect()
    try:
        existing = conn.execute("SELECT id FROM users WHERE lower(email) = lower(?)", (email,)).fetchone()
        if existing:
            raise ValueError("email_taken")
        city = city if city in config.CITY_CENTRES else "Bengaluru"
        lat, lng = config.CITY_CENTRES[city]
        user_id = new_id("u")
        conn.execute(
            """INSERT INTO users (id, email, password_hash, name, city, lat, lng, diet, allergens,
                                  default_budget, is_eval_user, created_at, address)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                user_id, email.strip(), hash_password(password), name, city, lat, lng,
                normalise_diet(diet), json.dumps(normalise_allergens(allergens)),
                default_budget, 1 if is_eval_user else 0, _now().isoformat(timespec="seconds"),
                address,
            ),
        )
        return get_user(conn, user_id)
    finally:
        if own:
            conn.close()


def get_user(conn, user_id: str):
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def find_user_by_email(conn, email: str):
    return conn.execute("SELECT * FROM users WHERE lower(email) = lower(?)", (email,)).fetchone()


def issue_token(conn, user_id: str, kind: str, ttl_hours: int | None = None) -> str:
    ttl = ttl_hours or (config.SESSION_TTL_HOURS if kind == "session" else config.MCP_TOKEN_TTL_HOURS)
    token = f"tw_{kind}_{secrets.token_urlsafe(24)}"
    now = _now()
    conn.execute(
        "INSERT INTO tokens (token, user_id, kind, created_at, expires_at) VALUES (?,?,?,?,?)",
        (token, user_id, kind, now.isoformat(timespec="seconds"),
         (now + timedelta(hours=ttl)).isoformat(timespec="seconds")),
    )
    return token


def resolve_token(conn, token: str | None, kinds: tuple[str, ...] = ("session", "mcp")):
    """Return the user row for a bearer token, or None."""
    if not token:
        return None
    row = conn.execute("SELECT * FROM tokens WHERE token = ?", (token,)).fetchone()
    if not row or row["kind"] not in kinds:
        return None
    if datetime.fromisoformat(row["expires_at"]) < _now():
        return None
    return get_user(conn, row["user_id"])


def login(email: str, password: str, conn=None) -> tuple[str, dict]:
    own = conn is None
    conn = conn or db.connect()
    try:
        row = find_user_by_email(conn, email)
        if not row or not verify_password(password, row["password_hash"]):
            raise ValueError("invalid_credentials")
        token = issue_token(conn, row["id"], "session")
        return token, dict(row)
    finally:
        if own:
            conn.close()


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def create_eval_user(profile: dict) -> dict:
    """POST /api/eval/token: a fresh user plus an MCP token, from a profile dict."""
    conn = db.connect()
    try:
        diet = normalise_diet(profile.get("diet"))
        allergens = normalise_allergens(profile.get("allergens"))
        city = profile.get("city") or "Bengaluru"
        budget = profile.get("budget")
        email = f"eval-{secrets.token_hex(6)}@twiggy.test"
        user = create_user(
            email=email,
            password=secrets.token_urlsafe(12),
            name="Eval User",
            city=city,
            address=f"Eval address, {city}",
            diet=diet,
            allergens=allergens,
            default_budget=int(budget) if budget is not None else None,
            is_eval_user=True,
            conn=conn,
        )
        token = issue_token(conn, user["id"], "mcp")
        return {"token": token, "user_id": user["id"], "profile": {
            "diet": diet, "allergens": allergens, "city": user["city"], "budget": budget}}
    finally:
        conn.close()
