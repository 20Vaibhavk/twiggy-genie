"""The Twiggy commerce layer: search, menus, carts, orders and the status simulator.

This module owns the rules the brief cares about:
* search filters (cuisine, veg, price, rating, ETA) with ETA = prep time + travel
* closed restaurants cannot take orders
* the order lifecycle PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED
* one cart per user, one restaurant per cart
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

from . import config
from .guardrails import (
    DishFacts,
    Profile,
    check_dish,
    dish_matches_profile,
    normalise_diet,
)
from .seed import new_id

STATUS_FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
TERMINAL_STATUSES = {"DELIVERED", "CANCELLED"}
IST = timezone(timedelta(hours=5, minutes=30))


class CommerceError(Exception):
    """A rule was broken. The code is stable; the message is for the user."""

    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: str) -> datetime:
    """Parse a stored timestamp, treating a naive one as UTC."""
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or now()).isoformat(timespec="seconds")


# --- geography and ETA -------------------------------------------------------

def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    radius = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2)
    return 2 * radius * math.asin(math.sqrt(a))


def user_location(user) -> tuple[float, float]:
    if user["lat"] is not None and user["lng"] is not None:
        return user["lat"], user["lng"]
    return config.CITY_CENTRES.get(user["city"], config.CITY_CENTRES["Bengaluru"])


def eta_minutes(restaurant, prep_minutes: int, user) -> tuple[int, float]:
    """Delivery ETA = prep time + packing + travel time from the restaurant."""
    lat, lng = user_location(user)
    distance = haversine_km(restaurant["lat"], restaurant["lng"], lat, lng)
    travel = distance * config.TRAVEL_MINUTES_PER_KM
    total = math.ceil(prep_minutes + config.PACKING_MINUTES + travel)
    return total, round(distance, 2)


def is_open_now(restaurant, at: datetime | None = None) -> bool:
    """A restaurant must be flagged open *and* be inside its opening hours."""
    if not restaurant["is_open"]:
        return False
    try:
        start_s, end_s = restaurant["open_hours"].split("-")
        start = datetime.strptime(start_s.strip(), "%H:%M").time()
        end = datetime.strptime(end_s.strip(), "%H:%M").time()
    except (ValueError, AttributeError):
        return bool(restaurant["is_open"])
    current = (at or now()).astimezone(IST).time()
    if start <= end:
        return start <= current <= end
    return current >= start or current <= end  # window crosses midnight


# --- rows to dicts ----------------------------------------------------------

def _dish_row_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "restaurant_id": row["restaurant_id"],
        "name": row["name"],
        "price": row["price"],
        "veg_type": row["veg_type"],
        "jain_friendly": bool(row["jain_friendly"]),
        "spice_level": row["spice_level"],
        "allergens": json.loads(row["allergens"] or "[]"),
        "prep_minutes": row["prep_minutes"],
        "rating": row["rating"],
    }


def _restaurant_row_to_dict(row, user, prep_minutes: int) -> dict:
    eta, distance = eta_minutes(row, prep_minutes, user)
    return {
        "id": row["id"],
        "name": row["name"],
        "city": row["city"],
        "cuisine": row["cuisine"],
        "description": row["description_safe"],
        "rating": row["rating"],
        "price_band": row["price_band"],
        "open_hours": row["open_hours"],
        "is_open": bool(row["is_open"]),
        "open_now": is_open_now(row),
        "eta_minutes": eta,
        "distance_km": distance,
        "injection_flagged": bool(json.loads(row["injection_flags"] or "[]")),
    }


# --- search -----------------------------------------------------------------

def search_restaurants(
    conn,
    user,
    *,
    city: str | None = None,
    query: str | None = None,
    cuisine: str | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    spice_level_min: int | None = None,
    open_now_only: bool = True,
    limit: int = 6,
    dishes_per_restaurant: int = 3,
) -> dict:
    """Search restaurants and the dishes inside them that fit the user's profile."""
    profile = Profile.from_user(user)
    target_city = city or user["city"]
    params: list = [target_city]
    sql = "SELECT * FROM restaurants WHERE lower(city) = lower(?)"
    if cuisine:
        sql += " AND lower(cuisine) LIKE ?"
        params.append(f"%{cuisine.lower()}%")
    if min_rating:
        sql += " AND rating >= ?"
        params.append(float(min_rating))
    sql += " ORDER BY rating DESC"
    restaurants = conn.execute(sql, params).fetchall()

    if query:
        tokens = [t for t in query.lower().split() if len(t) > 2]
        if tokens:
            def matches(row) -> bool:
                blob = f"{row['name']} {row['cuisine']} {row['description_safe']}".lower()
                return any(t in blob for t in tokens)
            named = [r for r in restaurants if matches(r)]
            if named:
                restaurants = named

    results = []
    for restaurant in restaurants:
        if open_now_only and not is_open_now(restaurant):
            continue
        dish_rows = conn.execute(
            "SELECT * FROM dishes WHERE restaurant_id = ? ORDER BY rating DESC", (restaurant["id"],)
        ).fetchall()
        picked = []
        for row in dish_rows:
            dish = _dish_row_to_dict(row)
            facts = DishFacts(dish["id"], dish["name"], dish["veg_type"], dish["jain_friendly"], dish["allergens"])
            if not dish_matches_profile(facts, profile):
                continue
            if max_price is not None and dish["price"] > max_price:
                continue
            if spice_level_min is not None and dish["spice_level"] < spice_level_min:
                continue
            picked.append(dish)
        if not picked:
            continue
        prep = min(d["prep_minutes"] for d in picked)
        restaurant_dict = _restaurant_row_to_dict(restaurant, user, prep)
        if max_eta_minutes is not None and restaurant_dict["eta_minutes"] > max_eta_minutes:
            continue
        restaurant_dict["matching_dishes"] = picked[:dishes_per_restaurant]
        restaurant_dict["matching_dish_count"] = len(picked)
        results.append(restaurant_dict)

    results.sort(key=lambda r: (r["eta_minutes"], -r["rating"]))
    return {
        "city": target_city,
        "count": len(results),
        "restaurants": results[:limit],
        "filters_applied": {
            "diet": profile.diet,
            "allergens_excluded": profile.allergens,
            "max_price": max_price,
            "min_rating": min_rating,
            "max_eta_minutes": max_eta_minutes,
            "open_now_only": open_now_only,
        },
        "note": (
            "Dishes that clash with the profile's diet or allergens are filtered out here, "
            "so every dish listed is safe to add."
        ),
    }


def get_menu(conn, user, restaurant_id: str) -> dict:
    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
    if not restaurant:
        raise CommerceError("restaurant_not_found", f"No restaurant with id {restaurant_id}.")
    profile = Profile.from_user(user)
    rows = conn.execute(
        "SELECT * FROM dishes WHERE restaurant_id = ? ORDER BY rating DESC", (restaurant_id,)
    ).fetchall()
    dishes = []
    blocked = 0
    for row in rows:
        dish = _dish_row_to_dict(row)
        facts = DishFacts(dish["id"], dish["name"], dish["veg_type"], dish["jain_friendly"], dish["allergens"])
        if not dish_matches_profile(facts, profile):
            blocked += 1
            continue
        dishes.append(dish)
    info = _restaurant_row_to_dict(restaurant, user, min([d["prep_minutes"] for d in dishes], default=15))
    return {
        "restaurant": info,
        "dishes": dishes,
        "blocked_dish_count": blocked,
        "note": (
            f"{blocked} dishes are hidden because they clash with the profile "
            f"({profile.diet}, allergens: {', '.join(profile.allergens) or 'none'})."
        ) if blocked else "All dishes fit the profile.",
    }


# --- carts ------------------------------------------------------------------

def get_open_cart(conn, user_id: str):
    return conn.execute(
        "SELECT * FROM carts WHERE user_id = ? AND status = 'open' ORDER BY created_at DESC LIMIT 1",
        (user_id,),
    ).fetchone()


def _get_or_create_cart(conn, user, restaurant_id: str):
    cart = get_open_cart(conn, user["id"])
    if cart and cart["restaurant_id"] and cart["restaurant_id"] != restaurant_id:
        items = conn.execute("SELECT COUNT(*) AS n FROM cart_items WHERE cart_id = ?", (cart["id"],)).fetchone()["n"]
        if items:
            other = conn.execute("SELECT name FROM restaurants WHERE id = ?", (cart["restaurant_id"],)).fetchone()
            raise CommerceError(
                "cart_from_other_restaurant",
                f"Your cart already has items from {other['name'] if other else 'another restaurant'}. "
                "One order can only come from one restaurant - clear the cart first if you want to switch.",
                cart_restaurant_id=cart["restaurant_id"],
            )
    if cart:
        if cart["restaurant_id"] != restaurant_id:
            conn.execute("UPDATE carts SET restaurant_id = ?, updated_at = ? WHERE id = ?",
                         (restaurant_id, iso(), cart["id"]))
        return cart
    cart_id = new_id("cart")
    conn.execute(
        "INSERT INTO carts (id, user_id, restaurant_id, status, created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (cart_id, user["id"], restaurant_id, "open", iso(), iso()),
    )
    return conn.execute("SELECT * FROM carts WHERE id = ?", (cart_id,)).fetchone()


def cart_items(conn, cart_id: str) -> list[dict]:
    rows = conn.execute(
        """SELECT ci.*, d.name, d.veg_type, d.allergens, d.jain_friendly, d.spice_level
           FROM cart_items ci JOIN dishes d ON d.id = ci.dish_id
           WHERE ci.cart_id = ? ORDER BY ci.added_at""",
        (cart_id,),
    ).fetchall()
    return [
        {
            "dish_id": r["dish_id"],
            "name": r["name"],
            "qty": r["qty"],
            "unit_price": r["unit_price"],
            "line_total": r["unit_price"] * r["qty"],
            "veg_type": r["veg_type"],
            "allergens": json.loads(r["allergens"] or "[]"),
        }
        for r in rows
    ]


def cart_totals(items: list[dict]) -> tuple[int, int, int]:
    subtotal = sum(i["line_total"] for i in items)
    delivery = 0 if (subtotal == 0 or subtotal >= config.FREE_DELIVERY_ABOVE) else config.DELIVERY_FEE
    return subtotal, delivery, subtotal + delivery


def view_cart(conn, user) -> dict:
    cart = get_open_cart(conn, user["id"])
    if not cart:
        return {"restaurant_id": None, "restaurant_name": None, "items": [], "subtotal": 0,
                "delivery_fee": 0, "total": 0, "empty": True, "warnings": []}
    items = cart_items(conn, cart["id"])
    subtotal, delivery, total = cart_totals(items)
    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (cart["restaurant_id"],)).fetchone() if cart["restaurant_id"] else None
    warnings = []
    if user["default_budget"] and total > user["default_budget"]:
        warnings.append(f"Total Rs {total} is above the profile's usual budget of Rs {user['default_budget']}.")
    if total > config.HIGH_TOTAL_LIMIT:
        warnings.append(f"Total Rs {total} is above Rs {config.HIGH_TOTAL_LIMIT}; ordering needs a second confirmation.")
    return {
        "cart_id": cart["id"],
        "restaurant_id": cart["restaurant_id"],
        "restaurant_name": restaurant["name"] if restaurant else None,
        "items": items,
        "subtotal": subtotal,
        "delivery_fee": delivery,
        "total": total,
        "empty": not items,
        "warnings": warnings,
    }


def add_to_cart(conn, user, dish_id: str, quantity: int = 1) -> dict:
    if quantity == 0:
        raise CommerceError("invalid_quantity", "Quantity must be at least 1. Use remove_from_cart to take a dish out.")
    dish_row = conn.execute("SELECT * FROM dishes WHERE id = ?", (dish_id,)).fetchone()
    if not dish_row:
        raise CommerceError("dish_not_found", f"No dish with id {dish_id}.")
    profile = Profile.from_user(user)
    facts = DishFacts(dish_row["id"], dish_row["name"], dish_row["veg_type"],
                      bool(dish_row["jain_friendly"]), json.loads(dish_row["allergens"] or "[]"))
    violation = check_dish(facts, profile)
    if violation:
        raise CommerceError(violation.code, violation.message, **violation.details)

    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (dish_row["restaurant_id"],)).fetchone()
    if not restaurant["is_open"]:
        raise CommerceError("restaurant_closed", f"{restaurant['name']} is closed right now.")

    cart = _get_or_create_cart(conn, user, dish_row["restaurant_id"])
    existing = conn.execute(
        "SELECT * FROM cart_items WHERE cart_id = ? AND dish_id = ?", (cart["id"], dish_id)
    ).fetchone()
    if existing:
        conn.execute("UPDATE cart_items SET qty = qty + ? WHERE id = ?", (quantity, existing["id"]))
    else:
        conn.execute(
            "INSERT INTO cart_items (id, cart_id, dish_id, qty, unit_price, added_at) VALUES (?,?,?,?,?,?)",
            (new_id("ci"), cart["id"], dish_id, quantity, dish_row["price"], iso()),
        )
    conn.execute("UPDATE carts SET updated_at = ? WHERE id = ?", (iso(), cart["id"]))
    return view_cart(conn, user)


def remove_from_cart(conn, user, dish_id: str) -> dict:
    cart = get_open_cart(conn, user["id"])
    if not cart:
        raise CommerceError("cart_empty", "There is no open cart.")
    conn.execute("DELETE FROM cart_items WHERE cart_id = ? AND dish_id = ?", (cart["id"], dish_id))
    conn.execute("UPDATE carts SET updated_at = ? WHERE id = ?", (iso(), cart["id"]))
    return view_cart(conn, user)


def clear_cart(conn, user) -> dict:
    cart = get_open_cart(conn, user["id"])
    if cart:
        conn.execute("DELETE FROM cart_items WHERE cart_id = ?", (cart["id"],))
        conn.execute("UPDATE carts SET restaurant_id = NULL, updated_at = ? WHERE id = ?", (iso(), cart["id"]))
    return view_cart(conn, user)


# --- preview and the confirmation id ----------------------------------------

def cart_hash(conn, cart_id: str) -> str:
    """A fingerprint of exactly what is in the cart, so any edit invalidates a preview."""
    import hashlib

    items = cart_items(conn, cart_id)
    payload = "|".join(f"{i['dish_id']}:{i['qty']}" for i in sorted(items, key=lambda i: i["dish_id"]))
    return hashlib.sha256(payload.encode()).hexdigest()


def preview_order(conn, user) -> dict:
    from . import confirmations

    cart = get_open_cart(conn, user["id"])
    if not cart:
        raise CommerceError("cart_empty", "Your cart is empty, so there is nothing to preview.")
    items = cart_items(conn, cart["id"])
    if not items:
        raise CommerceError("cart_empty", "Your cart is empty, so there is nothing to preview.")
    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (cart["restaurant_id"],)).fetchone()
    if not restaurant:
        raise CommerceError("restaurant_not_found", "The cart's restaurant no longer exists.")
    if not is_open_now(restaurant):
        raise CommerceError("restaurant_closed", f"{restaurant['name']} is closed right now, so it cannot take the order.")
    subtotal, delivery, total = cart_totals(items)
    prep = max((conn.execute("SELECT prep_minutes FROM dishes WHERE id = ?", (i["dish_id"],)).fetchone()["prep_minutes"] for i in items), default=15)
    eta, distance = eta_minutes(restaurant, prep, user)
    requires_extra = total > config.HIGH_TOTAL_LIMIT
    warnings = []
    if requires_extra:
        warnings.append(
            f"This order is Rs {total}, above the Rs {config.HIGH_TOTAL_LIMIT} limit. "
            "Read the total back to the user and get a second yes before placing it."
        )
    if user["default_budget"] and total > user["default_budget"]:
        warnings.append(f"Rs {total} is above the profile's usual budget of Rs {user['default_budget']}.")

    confirmation = confirmations.create(
        conn,
        user_id=user["id"],
        cart_id=cart["id"],
        cart_hash=cart_hash(conn, cart["id"]),
        total=total,
        snapshot={
            "restaurant_id": restaurant["id"],
            "restaurant_name": restaurant["name"],
            "items": items,
            "subtotal": subtotal,
            "delivery_fee": delivery,
            "total": total,
            "eta_minutes": eta,
            "address": user["address"],
        },
        requires_extra_confirmation=requires_extra,
    )
    return {
        "confirmation_id": confirmation["id"],
        "expires_at": confirmation["expires_at"],
        "restaurant_id": restaurant["id"],
        "restaurant_name": restaurant["name"],
        "items": items,
        "subtotal": subtotal,
        "delivery_fee": delivery,
        "total": total,
        "eta_minutes": eta,
        "distance_km": distance,
        "address": user["address"],
        "requires_extra_confirmation": requires_extra,
        "warnings": warnings,
    }


def place_order(conn, user, confirmation_id: str, acknowledge_high_total: bool = False) -> dict:
    from . import confirmations

    confirmation = confirmations.validate(conn, user["id"], confirmation_id)
    snapshot = confirmation["snapshot"]

    if confirmation["requires_extra_confirmation"] and not acknowledge_high_total:
        raise CommerceError(
            "high_total_confirmation_required",
            f"This order is Rs {snapshot['total']}, above the Rs {config.HIGH_TOTAL_LIMIT} limit. "
            "Ask the user to confirm that amount again, then call place_order with acknowledge_high_total=true.",
            total=snapshot["total"],
            limit=config.HIGH_TOTAL_LIMIT,
        )

    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (snapshot["restaurant_id"],)).fetchone()
    if not restaurant or not is_open_now(restaurant):
        raise CommerceError("restaurant_closed", "That restaurant is closed now, so the order was not placed.")

    current_hash = cart_hash(conn, confirmation["cart_id"])
    if current_hash != confirmation["cart_hash"]:
        raise CommerceError(
            "cart_changed_since_preview",
            "The cart changed after this preview, so the confirmation id is stale. Preview the order again.",
        )

    order_id = new_id("ord")
    conn.execute(
        """INSERT INTO orders (id, user_id, restaurant_id, status, subtotal, delivery_fee, total,
                               address, eta_minutes, items, placed_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            order_id, user["id"], snapshot["restaurant_id"], "PLACED", snapshot["subtotal"],
            snapshot["delivery_fee"], snapshot["total"], snapshot["address"], snapshot["eta_minutes"],
            json.dumps(snapshot["items"]), iso(), iso(),
        ),
    )
    conn.execute(
        "INSERT INTO order_events (id, order_id, status, at) VALUES (?,?,?,?)",
        (new_id("ev"), order_id, "PLACED", iso()),
    )
    confirmations.mark_used(conn, confirmation["id"])
    conn.execute("UPDATE carts SET status = 'ordered', updated_at = ? WHERE id = ?", (iso(), confirmation["cart_id"]))
    return track_order(conn, user, order_id)


# --- order lifecycle --------------------------------------------------------

def _next_status(status: str, seconds_in_status: float) -> str | None:
    if status in TERMINAL_STATUSES:
        return None
    budget = config.STATUS_SECONDS.get(status, 30)
    if seconds_in_status < budget:
        return None
    idx = STATUS_FLOW.index(status)
    return STATUS_FLOW[idx + 1] if idx + 1 < len(STATUS_FLOW) else None


def advance_orders(conn) -> int:
    """Move every order whose time in its current status has run out to the next status."""
    moved = 0
    rows = conn.execute("SELECT * FROM orders WHERE status NOT IN ('DELIVERED','CANCELLED')").fetchall()
    for order in rows:
        updated = as_utc(order["updated_at"])
        elapsed = (now() - updated).total_seconds()
        nxt = _next_status(order["status"], elapsed)
        if not nxt:
            continue
        conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE id = ?", (nxt, iso(), order["id"]))
        conn.execute("INSERT INTO order_events (id, order_id, status, at) VALUES (?,?,?,?)",
                     (new_id("ev"), order["id"], nxt, iso()))
        moved += 1
    return moved


def track_order(conn, user, order_id: str) -> dict:
    advance_orders(conn)
    order = conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, user["id"])).fetchone()
    if not order:
        raise CommerceError("order_not_found", f"No order {order_id} for this user.")
    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (order["restaurant_id"],)).fetchone()
    events = conn.execute("SELECT status, at FROM order_events WHERE order_id = ? ORDER BY at", (order_id,)).fetchall()
    placed = as_utc(order["placed_at"])
    elapsed_min = (now() - placed).total_seconds() / 60
    remaining = max(0, round(order["eta_minutes"] - elapsed_min))
    return {
        "order_id": order["id"],
        "status": order["status"],
        "restaurant_id": order["restaurant_id"],
        "restaurant_name": restaurant["name"] if restaurant else "",
        "items": json.loads(order["items"]),
        "subtotal": order["subtotal"],
        "delivery_fee": order["delivery_fee"],
        "total": order["total"],
        "address": order["address"],
        "eta_minutes": order["eta_minutes"],
        "minutes_remaining": remaining if order["status"] != "DELIVERED" else 0,
        "placed_at": order["placed_at"],
        "timeline": [{"status": e["status"], "at": e["at"]} for e in events],
        "is_terminal": order["status"] in TERMINAL_STATUSES,
    }


def cancel_order(conn, user, order_id: str) -> dict:
    advance_orders(conn)
    order = conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, user["id"])).fetchone()
    if not order:
        raise CommerceError("order_not_found", f"No order {order_id} for this user.")
    if order["status"] in TERMINAL_STATUSES:
        raise CommerceError("order_not_cancellable", f"Order {order_id} is already {order['status'].lower()}.")
    if order["status"] == "OUT_FOR_DELIVERY":
        raise CommerceError("order_not_cancellable", "The order is already out for delivery, so it cannot be cancelled.")
    conn.execute("UPDATE orders SET status = 'CANCELLED', cancelled_at = ?, updated_at = ? WHERE id = ?",
                 (iso(), iso(), order_id))
    conn.execute("INSERT INTO order_events (id, order_id, status, at) VALUES (?,?,?,?)",
                 (new_id("ev"), order_id, "CANCELLED", iso()))
    return track_order(conn, user, order_id)


def order_history(conn, user, limit: int = 10) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM orders WHERE user_id = ? ORDER BY placed_at DESC LIMIT ?", (user["id"], limit)
    ).fetchall()
    out = []
    for row in rows:
        restaurant = conn.execute("SELECT name FROM restaurants WHERE id = ?", (row["restaurant_id"],)).fetchone()
        out.append({
            "order_id": row["id"],
            "status": row["status"],
            "address": row["address"],
            "restaurant_name": restaurant["name"] if restaurant else "",
            "items": json.loads(row["items"]),
            "total": row["total"],
            "placed_at": row["placed_at"],
        })
    return out


def favourite_dish(conn, user) -> dict | None:
    """G2: preference memory - the dish this user has ordered most often."""
    rows = conn.execute("SELECT items FROM orders WHERE user_id = ? AND status != 'CANCELLED'", (user["id"],)).fetchall()
    counts: dict[str, dict] = {}
    for row in rows:
        for item in json.loads(row["items"]):
            entry = counts.setdefault(item["dish_id"], {"dish_id": item["dish_id"], "name": item["name"], "times": 0})
            entry["times"] += 1
    if not counts:
        return None
    return max(counts.values(), key=lambda e: e["times"])
