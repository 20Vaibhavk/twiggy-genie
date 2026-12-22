"""HTTP API: auth, per-user isolation, and the REST mirror of the tools."""


def _signup(client, email, **kwargs):
    body = {"email": email, "password": "hunter2hunter2", "name": "Test", "city": "Bengaluru",
            "address": "1 Test Road", "diet": "veg", "allergens": [], **kwargs}
    response = client.post("/api/auth/signup", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_signup_login_and_me(client):
    user = _signup(client, "api-signup@twiggy.test")
    assert user["user"]["diet"] == "veg"
    login = client.post("/api/auth/login", json={"email": "api-signup@twiggy.test", "password": "hunter2hunter2"})
    assert login.status_code == 200
    me = client.get("/api/me", headers={"Authorization": f"Bearer {login.json()['token']}"})
    assert me.json()["email"] == "api-signup@twiggy.test"


def test_duplicate_email_is_rejected(client):
    _signup(client, "dupe@twiggy.test")
    response = client.post("/api/auth/signup", json={
        "email": "dupe@twiggy.test", "password": "hunter2hunter2", "city": "Pune"})
    assert response.status_code == 409


def test_orders_are_isolated_between_users(client):
    a = _signup(client, "iso-a@twiggy.test")
    b = _signup(client, "iso-b@twiggy.test")
    headers_a = {"Authorization": f"Bearer {a['token']}"}
    headers_b = {"Authorization": f"Bearer {b['token']}"}

    menu = client.get("/api/restaurants", headers=headers_a).json()
    dish = menu["restaurants"][0]["matching_dishes"][0]["id"]
    client.post("/api/cart/items", json={"dish_id": dish}, headers=headers_a)
    preview = client.post("/api/orders/preview", headers=headers_a).json()
    order = client.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=headers_a)
    assert order.status_code == 200
    order_id = order.json()["order_id"]

    assert client.get(f"/api/orders/{order_id}", headers=headers_b).status_code == 404
    assert client.get("/api/orders", headers=headers_b).json() == []
    assert client.get("/api/orders", headers=headers_a).json()[0]["order_id"] == order_id


def test_cart_endpoints_round_trip(client):
    user = _signup(client, "cart@twiggy.test")
    headers = {"Authorization": f"Bearer {user['token']}"}
    menu = client.get("/api/restaurants", headers=headers).json()
    dish = menu["restaurants"][0]["matching_dishes"][0]["id"]
    added = client.post("/api/cart/items", json={"dish_id": dish, "quantity": 2}, headers=headers).json()
    assert added["items"][0]["qty"] == 2
    removed = client.delete(f"/api/cart/items/{dish}", headers=headers).json()
    assert removed["items"] == []


def test_unauthenticated_requests_are_refused(client):
    assert client.get("/api/cart").status_code == 401
    assert client.get("/api/me").status_code == 401


def test_health_and_mcp_mount(client):
    health = client.get("/api/health").json()
    assert health["ok"] and health["restaurants"] == 120 and health["dishes"] == 3000
    # the MCP endpoint answers a POST with a JSON-RPC error rather than a redirect
    response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert response.status_code in (200, 400, 401, 406)


def test_readable_error_unwraps_exception_groups():
    """The chat stream must show the cause, not anyio's wrapper."""
    from app.llm import LLMError
    from app.main import _readable_error
    from exceptiongroup import ExceptionGroup

    wrapped = ExceptionGroup("unhandled errors in a TaskGroup",
                             [ExceptionGroup("sub", [LLMError("rate limited")])])
    assert _readable_error(wrapped) == "rate limited"
    assert _readable_error(ExceptionGroup("unhandled errors in a TaskGroup", [ValueError("boom")])) == "boom"
    assert "Try again" in _readable_error(ExceptionGroup("unhandled errors in a TaskGroup", [RuntimeError("")]))


def test_place_without_confirmation_id_is_a_clear_400(client):
    user = _signup(client, "no-cfm@twiggy.test")
    headers = {"Authorization": f"Bearer {user['token']}"}
    response = client.post("/api/orders", json={}, headers=headers)
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "confirmation_required"
