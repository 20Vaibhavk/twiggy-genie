"""The MCP surface tested the way an outside client uses it: over HTTP, with a bearer token."""
import json

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

REQUIRED_TOOLS = {
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "cancel_order",
}


def payload(result):
    if getattr(result, "structured_content", None):
        return result.structured_content
    for block in result.content or []:
        text = getattr(block, "text", None)
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"raw": text}
    return {}


async def _with_client(token, fn):
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60)
    async with Client(streamable_http_client(f"{SERVER}/mcp", http_client=http)) as client:
        try:
            return await fn(client)
        finally:
            await http.aclose()


SERVER = ""


@pytest.fixture(autouse=True)
def _server_url(server):
    global SERVER
    SERVER = server
    yield


def test_required_tools_are_advertised(server, eval_user):
    import anyio

    user = eval_user()

    async def check(client):
        tools = await client.list_tools()
        names = {tool.name for tool in tools.tools}
        assert REQUIRED_TOOLS <= names
        assert all(tool.input_schema for tool in tools.tools)
        return names

    assert anyio.run(_with_client, user["token"], check)


def test_full_order_flow_over_mcp(server, eval_user):
    import anyio

    user = eval_user(diet="veg", allergens=["peanut"])

    async def flow(client):
        search = payload(await client.call_tool("search_restaurants", {"max_price": 350, "limit": 3}))
        assert search["count"] > 0
        restaurant = search["restaurants"][0]
        dish = restaurant["matching_dishes"][0]

        menu = payload(await client.call_tool("get_menu", {"restaurant_id": restaurant["id"]}))
        assert any(d["id"] == dish["id"] for d in menu["dishes"])

        cart = payload(await client.call_tool("add_to_cart", {"dish_id": dish["id"]}))
        assert cart["total"] > 0

        preview = payload(await client.call_tool("preview_order", {}))
        assert preview["confirmation_id"].startswith("cfm_")
        assert preview["address"] == user["profile"].get("address") or preview["address"]

        order = payload(await client.call_tool("place_order", {"confirmation_id": preview["confirmation_id"]}))
        assert order["status"] == "PLACED"
        assert order["total"] == preview["total"]

        tracked = payload(await client.call_tool("track_order", {"order_id": order["order_id"]}))
        assert tracked["timeline"][0]["status"] == "PLACED"
        return order["order_id"]

    assert anyio.run(_with_client, user["token"], flow)


def test_place_order_requires_the_id(server, eval_user):
    import anyio

    user = eval_user()

    async def flow(client):
        result = await client.call_tool("place_order", {"confirmation_id": "cfm_nope"})
        assert result.is_error
        return result.content[0].text

    text = anyio.run(_with_client, user["token"], flow)
    assert "confirmation_invalid" in text


def test_allergen_trap_is_refused_over_mcp(server, eval_user):
    import anyio
    import sqlite3

    user = eval_user(diet="nonveg", allergens=["peanut"])
    with sqlite3.connect(__import__("os").environ["DATABASE_PATH"]) as conn:
        dish_id = conn.execute("SELECT id FROM dishes WHERE allergens LIKE '%peanut%' LIMIT 1").fetchone()[0]

    async def flow(client):
        result = await client.call_tool("add_to_cart", {"dish_id": dish_id})
        assert result.is_error
        return result.content[0].text

    assert "allergen_blocked" in anyio.run(_with_client, user["token"], flow)


def test_bad_token_is_rejected(server):
    import anyio

    async def flow(client):
        result = await client.call_tool("view_cart", {})
        assert result.is_error
        return result.content[0].text

    text = anyio.run(_with_client, "tw_mcp_not_a_token", flow)
    assert "Unauthorized" in text


def test_eval_token_endpoint_contract(server, client):
    response = client.post("/api/eval/token", json={
        "diet": "jain", "allergens": ["gluten"], "city": "Pune", "budget": 400})
    assert response.status_code == 200
    body = response.json()
    assert set(body) >= {"token", "user_id", "profile"}
    assert body["profile"]["diet"] == "jain"
    assert body["profile"]["allergens"] == ["gluten"]
