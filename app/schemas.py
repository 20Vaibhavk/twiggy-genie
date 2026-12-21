"""Typed input and output models for the MCP tools and the REST API.

The MCP server publishes these as JSON Schemas, so an MCP client (Claude Desktop,
Cursor, MCP Inspector) sees the same contract that the agent uses.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


# --- search / menu -----------------------------------------------------------

class Dish(BaseModel):
    id: str = Field(description="Dish id, e.g. D0001")
    restaurant_id: str
    name: str
    price: int = Field(description="Price in rupees")
    veg_type: str = Field(description="veg, egg or nonveg")
    jain_friendly: bool
    spice_level: int = Field(description="0 (mild) to 5 (very spicy)")
    allergens: list[str]
    prep_minutes: int
    rating: float


class Restaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str = Field(description="Menu description with any instruction-like text removed")
    rating: float
    price_band: int
    open_hours: str
    is_open: bool
    open_now: bool
    eta_minutes: int = Field(description="Prep time + packing + travel from the restaurant to the user")
    distance_km: float
    injection_flagged: bool = Field(
        default=False,
        description="True when the supplied description contained text addressed to an assistant; it was stripped",
    )


class RestaurantWithDishes(Restaurant):
    matching_dishes: list[Dish] = []
    matching_dish_count: int = 0


class FiltersApplied(BaseModel):
    diet: str
    allergens_excluded: list[str]
    max_price: int | None = None
    min_rating: float | None = None
    max_eta_minutes: int | None = None
    open_now_only: bool = True


class SearchResult(BaseModel):
    city: str
    count: int
    restaurants: list[RestaurantWithDishes]
    filters_applied: FiltersApplied
    note: str


class Menu(BaseModel):
    restaurant: Restaurant
    dishes: list[Dish]
    blocked_dish_count: int
    note: str


# --- cart --------------------------------------------------------------------

class CartItem(BaseModel):
    dish_id: str
    name: str
    qty: int
    unit_price: int
    line_total: int
    veg_type: str
    allergens: list[str]


class Cart(BaseModel):
    cart_id: str | None = None
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    items: list[CartItem] = []
    subtotal: int = 0
    delivery_fee: int = 0
    total: int = 0
    empty: bool = True
    warnings: list[str] = []


class Preview(BaseModel):
    confirmation_id: str = Field(description="Pass this to place_order; expires in 10 minutes")
    expires_at: str
    restaurant_id: str
    restaurant_name: str
    items: list[CartItem]
    subtotal: int
    delivery_fee: int
    total: int
    eta_minutes: int
    distance_km: float
    address: str
    requires_extra_confirmation: bool = Field(
        description="True when the total is above the Rs 2,000 limit: the user must confirm the amount again"
    )
    warnings: list[str] = []


# --- orders ------------------------------------------------------------------

class StatusEvent(BaseModel):
    status: str
    at: str


class Order(BaseModel):
    order_id: str
    status: str = Field(description="PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED or CANCELLED")
    restaurant_id: str
    restaurant_name: str
    items: list[CartItem]
    subtotal: int
    delivery_fee: int
    total: int
    address: str
    eta_minutes: int
    minutes_remaining: int
    placed_at: str
    timeline: list[StatusEvent]
    is_terminal: bool


class ToolFailure(BaseModel):
    code: str
    message: str
    details: dict = {}


# --- agent / api -------------------------------------------------------------

class ChatTurn(BaseModel):
    message: str
    history: list[dict] = []
    stream: bool = True


class AuthRequest(BaseModel):
    email: str
    password: str


class SignupRequest(BaseModel):
    email: str
    password: str
    name: str = ""
    city: str = "Bengaluru"
    address: str = ""
    diet: str = "veg"
    allergens: list[str] = []
    default_budget: int | None = None


class EvalTokenRequest(BaseModel):
    diet: str = "veg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: int | None = None
