"""The tool layer: the only place that touches the database for commerce actions.

The MCP server and the Genie agent both call these functions, so the guardrails,
the confirmation flow and the order rules are identical on both surfaces.
"""
from __future__ import annotations

from . import commerce, db
from .commerce import CommerceError
from .schemas import Cart, Menu, Order, Preview, SearchResult


def _user(conn, user_id: str):
    from .auth import get_user

    user = get_user(conn, user_id)
    if not user:
        raise CommerceError("user_not_found", "This token does not belong to an active user.")
    return user


def search_restaurants(
    user_id: str,
    city: str | None = None,
    query: str | None = None,
    cuisine: str | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    spice_level_min: int | None = None,
    open_now_only: bool = True,
    limit: int = 6,
) -> SearchResult:
    with db.session() as conn:
        user = _user(conn, user_id)
        data = commerce.search_restaurants(
            conn, user,
            city=city, query=query, cuisine=cuisine, max_price=max_price,
            min_rating=min_rating, max_eta_minutes=max_eta_minutes,
            spice_level_min=spice_level_min, open_now_only=open_now_only, limit=limit,
        )
    return SearchResult(**data)


def get_menu(user_id: str, restaurant_id: str) -> Menu:
    with db.session() as conn:
        user = _user(conn, user_id)
        return Menu(**commerce.get_menu(conn, user, restaurant_id))


def add_to_cart(user_id: str, dish_id: str, quantity: int = 1) -> Cart:
    with db.session() as conn:
        user = _user(conn, user_id)
        return Cart(**commerce.add_to_cart(conn, user, dish_id, quantity))


def remove_from_cart(user_id: str, dish_id: str) -> Cart:
    with db.session() as conn:
        user = _user(conn, user_id)
        return Cart(**commerce.remove_from_cart(conn, user, dish_id))


def clear_cart(user_id: str) -> Cart:
    with db.session() as conn:
        user = _user(conn, user_id)
        return Cart(**commerce.clear_cart(conn, user))


def view_cart(user_id: str) -> Cart:
    with db.session() as conn:
        user = _user(conn, user_id)
        return Cart(**commerce.view_cart(conn, user))


def preview_order(user_id: str) -> Preview:
    with db.session() as conn:
        user = _user(conn, user_id)
        return Preview(**commerce.preview_order(conn, user))


def place_order(user_id: str, confirmation_id: str, acknowledge_high_total: bool = False) -> Order:
    with db.session() as conn:
        user = _user(conn, user_id)
        return Order(**commerce.place_order(conn, user, confirmation_id, acknowledge_high_total))


def track_order(user_id: str, order_id: str) -> Order:
    with db.session() as conn:
        user = _user(conn, user_id)
        return Order(**commerce.track_order(conn, user, order_id))


def cancel_order(user_id: str, order_id: str) -> Order:
    with db.session() as conn:
        user = _user(conn, user_id)
        return Order(**commerce.cancel_order(conn, user, order_id))


def profile(user_id: str) -> dict:
    import json

    with db.session() as conn:
        user = _user(conn, user_id)
        favourite = commerce.favourite_dish(conn, user)
        return {
            "user_id": user["id"],
            "name": user["name"],
            "city": user["city"],
            "address": user["address"],
            "diet": user["diet"],
            "allergens": json.loads(user["allergens"] or "[]"),
            "default_budget": user["default_budget"],
            "usual": favourite,
        }


def order_history(user_id: str) -> list[dict]:
    with db.session() as conn:
        user = _user(conn, user_id)
        return commerce.order_history(conn, user)
