"""All runtime settings in one place, read from environment variables.

Nothing here has a secret default: the LLM key and the cookie/session signing salt
come from the environment so the repo can stay public.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# --- storage -----------------------------------------------------------------
DATABASE_PATH = os.getenv("DATABASE_PATH", str(BASE_DIR / "twiggy.db"))
SEED_ON_START = _bool("SEED_ON_START", True)

# --- auth --------------------------------------------------------------------
SESSION_TTL_HOURS = _int("SESSION_TTL_HOURS", 24 * 30)
MCP_TOKEN_TTL_HOURS = _int("MCP_TOKEN_TTL_HOURS", 24 * 30)
# Salt used for password hashing. Set it in production; the default is only for local runs.
PASSWORD_SALT = os.getenv("PASSWORD_SALT", "twiggy-dev-salt")

# --- commerce rules ----------------------------------------------------------
CONFIRMATION_TTL_SECONDS = _int("CONFIRMATION_TTL_SECONDS", 600)
HIGH_TOTAL_LIMIT = _int("HIGH_TOTAL_LIMIT", 2000)  # rupees; above this the user is asked again
DELIVERY_FEE = _int("DELIVERY_FEE", 29)
FREE_DELIVERY_ABOVE = _int("FREE_DELIVERY_ABOVE", 499)
TRAVEL_MINUTES_PER_KM = float(os.getenv("TRAVEL_MINUTES_PER_KM", "3.0"))
PACKING_MINUTES = _int("PACKING_MINUTES", 4)

# Order simulator: seconds spent in each state before moving on.
SIMULATOR_ENABLED = _bool("SIMULATOR_ENABLED", True)
SIMULATOR_TICK_SECONDS = float(os.getenv("SIMULATOR_TICK_SECONDS", "5"))
STATUS_SECONDS = {
    "PLACED": _int("STATUS_SECONDS_PLACED", 10),
    "ACCEPTED": _int("STATUS_SECONDS_ACCEPTED", 20),
    "PREPARING": _int("STATUS_SECONDS_PREPARING", 40),
    "OUT_FOR_DELIVERY": _int("STATUS_SECONDS_OUT_FOR_DELIVERY", 60),
}

# --- agent / LLM -------------------------------------------------------------
# Free tier only. The key is supplied by the host, never committed.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini")
LLM_MODEL = os.getenv("LLM_MODEL", "gemini-3.5-flash-lite")
LLM_API_KEY = os.getenv("LLM_API_KEY") or os.getenv("GEMINI_API_KEY") or ""
LLM_MAX_STEPS = _int("LLM_MAX_STEPS", 8)
LLM_TIMEOUT_SECONDS = _int("LLM_TIMEOUT_SECONDS", 60)
# USD per 1M tokens, used only to price the eval report. Free tier => 0.
LLM_PRICE_INPUT_PER_MTOK = float(os.getenv("LLM_PRICE_INPUT_PER_MTOK", "0"))
LLM_PRICE_OUTPUT_PER_MTOK = float(os.getenv("LLM_PRICE_OUTPUT_PER_MTOK", "0"))

# --- service ----------------------------------------------------------------
PORT = _int("PORT", 7860)
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
CITY_CENTRES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
