"""Test fixtures: a real uvicorn server on a throwaway database."""
from __future__ import annotations

import os
import socket
import tempfile
import threading
import time

import pytest

# Configure before importing the app so config.py picks these up.
_TMP = tempfile.mkdtemp(prefix="twiggy-tests-")
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test.db")
os.environ["SIMULATOR_ENABLED"] = "false"
os.environ["SEED_ON_START"] = "true"
os.environ["LLM_API_KEY"] = os.environ.get("LLM_API_KEY", "")

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from app.main import app  # noqa: E402


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session")
def server():
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/api/health", timeout=1).status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    _open_all_hours_for_the_session()
    yield base
    instance.should_exit = True
    thread.join(timeout=5)


def _open_all_hours_for_the_session() -> None:
    """The seed data closes most restaurants at 23:00, so a suite run at night used to fail on the
    wall clock alone. Widen every restaurant that is flagged open to a window that contains now.
    Restaurants flagged closed (is_open = 0) stay closed, because a test needs one of those."""
    from datetime import datetime, timedelta, timezone

    from app import db

    now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    start = (now - timedelta(hours=1)).strftime("%H:%M")
    end = (now + timedelta(hours=1)).strftime("%H:%M")
    with db.session() as conn:
        conn.execute("UPDATE restaurants SET open_hours = ? WHERE is_open = 1", (f"{start}-{end}",))


@pytest.fixture()
def client(server):
    with httpx.Client(base_url=server, timeout=30) as http:
        yield http


@pytest.fixture()
def eval_user(client):
    """A fresh user with an MCP token, created the way the brief's tests create one."""
    def make(diet="veg", allergens=None, city="Bengaluru", budget=500):
        response = client.post("/api/eval/token", json={
            "diet": diet, "allergens": allergens or [], "city": city, "budget": budget})
        assert response.status_code == 200, response.text
        return response.json()
    return make
