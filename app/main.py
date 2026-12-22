"""The single FastAPI service: commerce API + MCP server + Genie web app.

One process, one SQLite file, one free-tier deploy. The MCP server is mounted at /mcp
and the web app is served from /app; /api/* is the commerce API and the chat stream.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.transport_security import TransportSecuritySettings

from . import agent, auth, commerce, config, db, seed, tool_service
from .llm import LLMError
from .commerce import CommerceError
from .mcp_server import build_server
from .schemas import AuthRequest, EvalTokenRequest, SignupRequest

WEB_DIR = Path(__file__).resolve().parent / "web"

mcp = build_server()
mcp_asgi = mcp.streamable_http_app(
    streamable_http_path="/",
    stateless_http=True,
    json_response=False,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


async def _simulator() -> None:
    """Advance every live order through its lifecycle, on a timer."""
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:  # a simulator hiccup must never kill the server
            pass
        await asyncio.sleep(config.SIMULATOR_TICK_SECONDS)


def _tick() -> None:
    with db.session() as conn:
        commerce.advance_orders(conn)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    with db.session() as conn:
        info = seed.seed(conn)
    seed.ensure_demo_user()
    print(f"[twiggy] seeded {info}")
    task = None
    if config.SIMULATOR_ENABLED:
        task = asyncio.create_task(_simulator())
    async with mcp.session_manager.run():
        try:
            yield
        finally:
            if task:
                task.cancel()


app = FastAPI(title="Twiggy Genie", version="1.0.0", lifespan=lifespan)


# --- auth helpers ------------------------------------------------------------

def current_user(authorization: str | None = Header(default=None)):
    token = auth.bearer_token(authorization)
    with db.session() as conn:
        user = auth.resolve_token(conn, token, kinds=("session",))
        if not user:
            raise HTTPException(status_code=401, detail="Sign in first.")
        return dict(user)


def _public_user(user: dict) -> dict:
    return {
        "user_id": user["id"],
        "email": user["email"],
        "name": user["name"],
        "city": user["city"],
        "address": user["address"],
        "diet": user["diet"],
        "allergens": json.loads(user["allergens"] or "[]"),
        "default_budget": user["default_budget"],
    }


@app.post("/api/auth/signup")
def signup(body: SignupRequest):
    try:
        with db.session() as conn:
            user = auth.create_user(
                email=body.email, password=body.password, name=body.name, city=body.city,
                address=body.address, diet=body.diet, allergens=body.allergens,
                default_budget=body.default_budget, conn=conn,
            )
            token = auth.issue_token(conn, user["id"], "session")
    except ValueError:
        raise HTTPException(status_code=409, detail="That email is already registered.")
    return {"token": token, "user": _public_user(dict(user))}


@app.post("/api/auth/login")
def login(body: AuthRequest):
    try:
        token, user = auth.login(body.email, body.password)
    except ValueError:
        raise HTTPException(status_code=401, detail="Wrong email or password.")
    return {"token": token, "user": _public_user(user)}


@app.get("/api/me")
def me(user=Depends(current_user)):
    return _public_user(user)


@app.patch("/api/me")
async def update_me(request: Request, user=Depends(current_user)):
    body = await request.json()
    allowed = {"name", "address", "city", "diet", "allergens", "default_budget"}
    fields = {k: v for k, v in body.items() if k in allowed}
    if not fields:
        raise HTTPException(status_code=400, detail="Nothing to update.")
    with db.session() as conn:
        if "allergens" in fields:
            from .guardrails import normalise_allergens

            fields["allergens"] = json.dumps(normalise_allergens(fields["allergens"]))
        if "city" in fields and fields["city"] in config.CITY_CENTRES:
            fields["lat"], fields["lng"] = config.CITY_CENTRES[fields["city"]]
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE users SET {sets} WHERE id = ?", (*fields.values(), user["id"]))
        updated = auth.get_user(conn, user["id"])
    return _public_user(dict(updated))


# --- commerce api ------------------------------------------------------------

@app.get("/api/restaurants")
def restaurants(user=Depends(current_user)):
    with db.session() as conn:
        row = auth.get_user(conn, user["id"])
        return commerce.search_restaurants(conn, row, limit=6)


@app.get("/api/cart")
def cart(user=Depends(current_user)):
    return tool_service.view_cart(user["id"]).model_dump()


@app.post("/api/cart/items")
async def add_item(request: Request, user=Depends(current_user)):
    body = await request.json()
    try:
        return tool_service.add_to_cart(user["id"], body["dish_id"], int(body.get("quantity", 1))).model_dump()
    except CommerceError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.message})


@app.delete("/api/cart/items/{dish_id}")
def remove_item(dish_id: str, user=Depends(current_user)):
    try:
        return tool_service.remove_from_cart(user["id"], dish_id).model_dump()
    except CommerceError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.message})


@app.post("/api/cart/clear")
def clear(user=Depends(current_user)):
    return tool_service.clear_cart(user["id"]).model_dump()


@app.post("/api/orders/preview")
def preview(user=Depends(current_user)):
    try:
        return tool_service.preview_order(user["id"]).model_dump()
    except CommerceError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.message})


@app.post("/api/orders")
async def place(request: Request, user=Depends(current_user)):
    body = await request.json()
    confirmation_id = body.get("confirmation_id")
    if not isinstance(confirmation_id, str) or not confirmation_id.strip():
        raise HTTPException(status_code=400, detail={
            "code": "confirmation_required",
            "message": "Orders go through a preview first: send the confirmation_id that /api/orders/preview returns.",
        })
    try:
        order = tool_service.place_order(
            user["id"], confirmation_id, bool(body.get("acknowledge_high_total", False))
        )
        return order.model_dump()
    except CommerceError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.message})


@app.get("/api/orders")
def orders(user=Depends(current_user)):
    return tool_service.order_history(user["id"])


@app.get("/api/orders/{order_id}")
def order(order_id: str, user=Depends(current_user)):
    try:
        return tool_service.track_order(user["id"], order_id).model_dump()
    except CommerceError as exc:
        raise HTTPException(status_code=404, detail={"code": exc.code, "message": exc.message})


@app.post("/api/orders/{order_id}/cancel")
def cancel(order_id: str, user=Depends(current_user)):
    try:
        return tool_service.cancel_order(user["id"], order_id).model_dump()
    except CommerceError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.message})


@app.get("/api/orders/{order_id}/events")
async def order_events(order_id: str, token: str | None = None,
                       authorization: str | None = Header(default=None)):
    """G3: push status changes into the browser instead of polling.

    EventSource cannot send headers, so this one endpoint also accepts ?token=.
    """
    with db.session() as conn:
        user = auth.resolve_token(conn, auth.bearer_token(authorization) or token, kinds=("session",))
        if not user:
            raise HTTPException(status_code=401, detail="Sign in first.")
        user = dict(user)

    async def stream():
        last = None
        for _ in range(240):
            try:
                data = await asyncio.to_thread(tool_service.track_order, user["id"], order_id)
            except CommerceError as exc:
                yield f"event: error\ndata: {json.dumps({'message': exc.message})}\n\n"
                return
            if data.status != last:
                last = data.status
                yield f"event: status\ndata: {data.model_dump_json()}\n\n"
            if data.is_terminal:
                yield "event: done\ndata: {}\n\n"
                return
            await asyncio.sleep(5)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# --- eval contract -----------------------------------------------------------

@app.post("/api/eval/token")
def eval_token(body: EvalTokenRequest):
    """The endpoint the brief's automated tests use: profile in, bearer token out."""
    return auth.create_eval_user(body.model_dump())


# --- chat --------------------------------------------------------------------

def _internal_base_url(request: Request) -> str:
    """The address this process is bound to, so Genie can reach its own /mcp."""
    host, port = (request.scope.get("server") or ("127.0.0.1", config.PORT))[:2]
    if host in {"0.0.0.0", "::", ""}:
        host = "127.0.0.1"
    return f"http://{host}:{port}"


try:  # Python < 3.11 has no builtin ExceptionGroup; anyio brings the backport
    BaseExceptionGroup  # type: ignore[used-before-def]
except NameError:  # pragma: no cover
    from exceptiongroup import BaseExceptionGroup  # type: ignore[no-redef]


def _readable_error(exc: BaseException) -> str:
    """anyio wraps failures from the MCP client in ExceptionGroups; show the cause, not the wrapper."""
    seen: list[BaseException] = []
    stack: list[BaseException] = [exc]
    while stack and len(seen) < 20:
        current = stack.pop()
        seen.append(current)
        if isinstance(current, BaseExceptionGroup):
            stack.extend(current.exceptions)
    for candidate in seen:
        if isinstance(candidate, LLMError):
            return str(candidate)
    for candidate in seen:
        text = str(candidate).strip()
        if text and not text.startswith("unhandled errors in a TaskGroup"):
            return text[:300]
    return "Genie could not finish that turn. Try again in a moment."


@app.post("/api/chat")
async def chat(request: Request, user=Depends(current_user)):
    body = await request.json()
    message = (body.get("message") or "").strip()
    history = body.get("history") or []
    if not message:
        raise HTTPException(status_code=400, detail="Empty message.")

    async def stream():
        try:
            async for event in agent.run(user["id"], message, history, base_url=_internal_base_url(request)):
                yield f"data: {json.dumps(event)}\n\n"
        except BaseException as exc:  # surface the real reason in the UI instead of a dead stream
            yield f"data: {json.dumps({'type': 'error', 'message': _readable_error(exc)})}\n\n"
        yield "data: {\"type\": \"end\"}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/health")
def health():
    with db.session() as conn:
        restaurants = conn.execute("SELECT COUNT(*) AS n FROM restaurants").fetchone()["n"]
        dishes = conn.execute("SELECT COUNT(*) AS n FROM dishes").fetchone()["n"]
    return {
        "ok": True,
        "restaurants": restaurants,
        "dishes": dishes,
        "llm_model": config.LLM_MODEL,
        "llm_configured": bool(config.LLM_API_KEY),
        "mcp_endpoint": "/mcp",
    }


# --- web app -----------------------------------------------------------------

app.mount("/app", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


@app.get("/")
def index():
    return FileResponse(str(WEB_DIR / "index.html"))


# --- MCP mount + trailing-slash rewrite --------------------------------------
@app.exception_handler(CommerceError)
async def commerce_error_handler(request: Request, exc: CommerceError):
    return JSONResponse(status_code=400, content={"code": exc.code, "message": exc.message})



app.mount("/mcp", mcp_asgi)


class _MCPPathRewrite:
    """Serve /mcp and /mcp/ identically so no client has to follow a redirect."""

    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path") == "/mcp":
            scope = dict(scope)
            scope["path"] = "/mcp/"
            scope["raw_path"] = b"/mcp/"
        await self.asgi_app(scope, receive, send)


app = _MCPPathRewrite(app)


def run() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=config.PORT, log_level="info")
