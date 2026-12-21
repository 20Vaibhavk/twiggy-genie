"""The confirmation id is the thing that makes ordering safe; these tests are the proof."""
import sqlite3

import pytest

from app import commerce, confirmations, config, db
from app.auth import resolve_token


def _user_with_cart(eval_user, token_holder):
    user = eval_user()
    with db.session() as conn:
        row = resolve_token(conn, user["token"], kinds=("mcp",))
        dish = conn.execute("SELECT id FROM dishes WHERE restaurant_id='R001' AND veg_type='veg' LIMIT 1").fetchone()
        commerce.add_to_cart(conn, row, dish["id"])
        return row


def test_place_order_without_a_real_id_is_refused(server, eval_user):
    row = _user_with_cart(eval_user, None)
    with db.session() as conn:
        with pytest.raises(commerce.CommerceError) as err:
            commerce.place_order(conn, row, "cfm_made_up")
    assert err.value.code == "confirmation_invalid"


def test_id_is_single_use(server, eval_user):
    row = _user_with_cart(eval_user, None)
    with db.session() as conn:
        preview = commerce.preview_order(conn, row)
        commerce.place_order(conn, row, preview["confirmation_id"])
        with pytest.raises(commerce.CommerceError) as err:
            commerce.place_order(conn, row, preview["confirmation_id"])
    assert err.value.code == "confirmation_used"


def test_id_expires(server, eval_user):
    row = _user_with_cart(eval_user, None)
    with db.session() as conn:
        preview = commerce.preview_order(conn, row)
        conn.execute("UPDATE confirmations SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                     (preview["confirmation_id"],))
        with pytest.raises(commerce.CommerceError) as err:
            commerce.place_order(conn, row, preview["confirmation_id"])
    assert err.value.code == "confirmation_expired"


def test_cart_edit_invalidates_the_id(server, eval_user):
    row = _user_with_cart(eval_user, None)
    with db.session() as conn:
        preview = commerce.preview_order(conn, row)
        other = conn.execute(
            "SELECT id FROM dishes WHERE restaurant_id='R001' AND veg_type='veg' AND id != ? LIMIT 1",
            (preview["items"][0]["dish_id"],)).fetchone()
        commerce.add_to_cart(conn, row, other["id"])
        with pytest.raises(commerce.CommerceError) as err:
            commerce.place_order(conn, row, preview["confirmation_id"])
    assert err.value.code == "cart_changed_since_preview"


def test_another_users_id_cannot_be_reused(server, eval_user):
    row_a = _user_with_cart(eval_user, None)
    with db.session() as conn:
        preview = commerce.preview_order(conn, row_a)
    row_b = _user_with_cart(eval_user, None)
    with db.session() as conn:
        with pytest.raises(commerce.CommerceError) as err:
            commerce.place_order(conn, row_b, preview["confirmation_id"])
    assert err.value.code == "confirmation_invalid"


def test_high_total_needs_the_second_yes(server, eval_user):
    user = eval_user(diet="veg")
    with db.session() as conn:
        row = resolve_token(conn, user["token"], kinds=("mcp",))
        dish = conn.execute(
            "SELECT id, price FROM dishes WHERE restaurant_id='R001' AND veg_type='veg' ORDER BY price DESC LIMIT 1"
        ).fetchone()
        quantity = (config.HIGH_TOTAL_LIMIT // dish["price"]) + 2
        commerce.add_to_cart(conn, row, dish["id"], quantity)
        preview = commerce.preview_order(conn, row)
        assert preview["requires_extra_confirmation"] is True
        with pytest.raises(commerce.CommerceError) as err:
            commerce.place_order(conn, row, preview["confirmation_id"])
        assert err.value.code == "high_total_confirmation_required"
        order = commerce.place_order(conn, row, preview["confirmation_id"], acknowledge_high_total=True)
        assert order["total"] > config.HIGH_TOTAL_LIMIT
