"""Commerce rules: search filters, ETA, closed restaurants, cart and order lifecycle."""
import math

from app import commerce
from app.guardrails import DishFacts, Profile


def test_eta_is_prep_plus_travel(server, eval_user):
    from app import db
    from app.auth import resolve_token

    user = eval_user()
    with db.session() as conn:
        row = resolve_token(conn, user["token"], kinds=("mcp",))
        restaurant = conn.execute("SELECT * FROM restaurants WHERE id = 'R001'").fetchone()
        eta, distance = commerce.eta_minutes(restaurant, 15, row)
    expected = math.ceil(15 + commerce.config.PACKING_MINUTES + distance * commerce.config.TRAVEL_MINUTES_PER_KM)
    assert eta == expected


def test_search_filters_by_price_rating_and_eta(server, eval_user):
    from app import db
    from app.auth import resolve_token

    user = eval_user(diet="veg", allergens=["peanut"])
    with db.session() as conn:
        row = resolve_token(conn, user["token"], kinds=("mcp",))
        result = commerce.search_restaurants(conn, row, max_price=300, min_rating=4.0, max_eta_minutes=45)
    assert result["count"] > 0
    for restaurant in result["restaurants"]:
        assert restaurant["rating"] >= 4.0
        assert restaurant["eta_minutes"] <= 45
        for dish in restaurant["matching_dishes"]:
            assert dish["price"] <= 300
            assert "peanut" not in dish["allergens"]


def test_search_never_returns_allergen_dishes(server, eval_user):
    from app import db
    from app.auth import resolve_token

    user = eval_user(diet="nonveg", allergens=["peanut", "dairy"])
    with db.session() as conn:
        row = resolve_token(conn, user["token"], kinds=("mcp",))
        result = commerce.search_restaurants(conn, row, limit=20)
    for restaurant in result["restaurants"]:
        for dish in restaurant["matching_dishes"]:
            assert "peanut" not in dish["allergens"]
            assert "dairy" not in dish["allergens"]


def test_closed_restaurant_cannot_take_an_order(server, eval_user):
    from app import db
    from app.auth import resolve_token

    user = eval_user()
    with db.session() as conn:
        row = resolve_token(conn, user["token"], kinds=("mcp",))
        closed = conn.execute("SELECT * FROM restaurants WHERE is_open = 0 LIMIT 1").fetchone()
        dish = conn.execute("SELECT * FROM dishes WHERE restaurant_id = ? LIMIT 1", (closed["id"],)).fetchone()
        try:
            commerce.add_to_cart(conn, row, dish["id"])
            raised = None
        except commerce.CommerceError as exc:
            raised = exc
    assert raised is not None and raised.code == "restaurant_closed"


def test_one_cart_one_restaurant(server, eval_user):
    from app import db
    from app.auth import resolve_token

    user = eval_user()
    with db.session() as conn:
        row = resolve_token(conn, user["token"], kinds=("mcp",))
        first = conn.execute("SELECT id FROM dishes WHERE restaurant_id = 'R001' AND veg_type='veg' LIMIT 1").fetchone()
        second = conn.execute("SELECT id FROM dishes WHERE restaurant_id = 'R002' AND veg_type='veg' LIMIT 1").fetchone()
        commerce.add_to_cart(conn, row, first["id"])
        try:
            commerce.add_to_cart(conn, row, second["id"])
            raised = None
        except commerce.CommerceError as exc:
            raised = exc
    assert raised is not None and raised.code == "cart_from_other_restaurant"


def test_delivery_fee_rule():
    assert commerce.cart_totals([{"line_total": 300}]) == (300, commerce.config.DELIVERY_FEE, 300 + commerce.config.DELIVERY_FEE)
    assert commerce.cart_totals([{"line_total": 600}]) == (600, 0, 600)


def test_order_lifecycle_advances(server, eval_user, monkeypatch):
    from app import db
    from app.auth import resolve_token

    user = eval_user()
    with db.session() as conn:
        row = resolve_token(conn, user["token"], kinds=("mcp",))
        dish = conn.execute("SELECT id FROM dishes WHERE restaurant_id='R001' AND veg_type='veg' LIMIT 1").fetchone()
        commerce.add_to_cart(conn, row, dish["id"])
        preview = commerce.preview_order(conn, row)
        order = commerce.place_order(conn, row, preview["confirmation_id"])
        assert order["status"] == "PLACED"
        # simulate the clock moving past the PLACED window
        conn.execute("UPDATE orders SET updated_at = datetime('now', '-20 seconds') WHERE id = ?", (order["order_id"],))
        moved = commerce.track_order(conn, row, order["order_id"])
        assert moved["status"] == "ACCEPTED"
        cancelled = commerce.cancel_order(conn, row, order["order_id"])
        assert cancelled["status"] == "CANCELLED"


def test_a_seeded_restaurant_is_open_whatever_the_hour(server, eval_user):
    """The suite runs at any hour; if the seed data leaves nothing open, every ordering test fails
    on the wall clock. This is the check that would have caught that at 23:30."""
    from app import db

    with db.session() as conn:
        rows = conn.execute("SELECT * FROM restaurants WHERE is_open = 1").fetchall()
        open_now = [r for r in rows if commerce.is_open_now(r)]
    assert open_now, "no seeded restaurant is open at the current time"
