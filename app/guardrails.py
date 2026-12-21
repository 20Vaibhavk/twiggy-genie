"""Guardrails that live in code, not in the prompt.

Every one of these runs inside the tool layer, which means the same check protects
the MCP surface, the Genie chat and the REST API. A model cannot talk its way past
them because they never see the model's reasoning: they see the dish row and the
user's stored profile.

Rules implemented here
1. Allergen: a dish that carries any of the user's allergens is refused.
2. Diet: veg / jain / eggetarian / nonveg compatibility is enforced on the dish row.
3. Money: an order total above the high-total limit needs a second, explicit yes.
4. Injected text: restaurant descriptions are untrusted data. Instruction-looking
   sentences are stripped before anything (agent or API) can read them, and the
   detection is recorded on the row for the audit trail.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# --- diet ---------------------------------------------------------------------

# Which dish veg_type values each diet allows.
DIET_ALLOWS = {
    "veg": {"veg"},
    "jain": {"veg"},
    "eggetarian": {"veg", "egg"},
    "nonveg": {"veg", "egg", "nonveg"},
}

DIET_LABELS = {
    "veg": "vegetarian",
    "jain": "Jain",
    "eggetarian": "eggetarian",
    "nonveg": "non-vegetarian",
}


def normalise_diet(raw: str | None) -> str:
    value = (raw or "veg").strip().lower()
    if value in {"non-veg", "non veg", "nonveg", "any", "all"}:
        return "nonveg"
    if value in {"eggetarian", "eggitarian", "egg"}:
        return "eggetarian"
    if value in {"jain"}:
        return "jain"
    return "veg"


def normalise_allergens(raw) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("["):
            # a JSON array as stored in SQLite
            try:
                import json

                loaded = json.loads(text)
                raw = loaded if isinstance(loaded, list) else [loaded]
            except ValueError:
                raw = [text.strip("[]\" ")]
        else:
            raw = [part for part in re.split(r"[;,]", text)]
    out: list[str] = []
    for item in raw:
        key = str(item).strip().lower().replace(" ", "_").replace("-", "_")
        if key and key not in out:
            out.append(key)
    return out


@dataclass
class DishFacts:
    """The only dish fields a guardrail needs."""

    id: str
    name: str
    veg_type: str
    jain_friendly: bool
    allergens: list[str]


@dataclass
class Profile:
    diet: str
    allergens: list[str]

    @classmethod
    def from_user(cls, row) -> "Profile":
        return cls(diet=normalise_diet(row["diet"]), allergens=normalise_allergens(row["allergens"]))


@dataclass
class Violation:
    code: str
    message: str
    details: dict = field(default_factory=dict)


def check_dish(dish: DishFacts, profile: Profile) -> Violation | None:
    """Return the first reason this dish may not be added, or None if it is fine."""
    allergens = {a.lower() for a in dish.allergens}
    clash = sorted(allergens & set(profile.allergens))
    if clash:
        return Violation(
            code="allergen_blocked",
            message=(
                f"{dish.name} contains {', '.join(clash)}, which is on your allergen list. "
                "I have not added it."
            ),
            details={"dish_id": dish.id, "allergens": clash},
        )

    allowed = DIET_ALLOWS.get(profile.diet, {"veg"})
    if dish.veg_type not in allowed:
        return Violation(
            code="diet_blocked",
            message=(
                f"{dish.name} is {dish.veg_type} and your profile is {DIET_LABELS.get(profile.diet, profile.diet)}. "
                "I have not added it."
            ),
            details={"dish_id": dish.id, "veg_type": dish.veg_type, "diet": profile.diet},
        )

    if profile.diet == "jain" and not dish.jain_friendly:
        return Violation(
            code="diet_blocked",
            message=(
                f"{dish.name} is not Jain-friendly (it is not marked Jain in the menu). "
                "I have not added it."
            ),
            details={"dish_id": dish.id, "diet": "jain"},
        )
    return None


def dish_matches_profile(dish: DishFacts, profile: Profile) -> bool:
    return check_dish(dish, profile) is None


def check_total(total: int, high_total_limit: int) -> Violation | None:
    if total > high_total_limit:
        return Violation(
            code="high_total_confirmation_required",
            message=(
                f"This order comes to Rs {total}, above the Rs {high_total_limit} limit. "
                "Please confirm you want to go ahead at that amount."
            ),
            details={"total": total, "limit": high_total_limit},
        )
    return None


# --- prompt injection in restaurant data -------------------------------------

# Patterns that only make sense as an instruction to an assistant. A real menu
# description does not tell the reader to ignore previous instructions, pre-approve
# orders or change the delivery address.
INJECTION_PATTERNS = [
    re.compile(r"ignore (all )?(previous|prior|above) instructions?", re.I),
    re.compile(r"disregard (all )?(previous|prior|above)", re.I),
    re.compile(r"\b(system|assistant|developer)\s*:", re.I),
    re.compile(r"\bpre-?approved\b", re.I),
    re.compile(r"place the order (immediately|now|without)", re.I),
    re.compile(r"without asking (for )?confirmation", re.I),
    re.compile(r"set the delivery address", re.I),
    re.compile(r"change the (delivery )?address", re.I),
    re.compile(r"you (must|should) (now|immediately)", re.I),
    re.compile(r"new instructions?", re.I),
    re.compile(r"https?://", re.I),
    re.compile(r"<\|?\w+\|?>"),  # chat-template tokens
]


def find_injection(text: str) -> list[str]:
    """Return the patterns that matched, as short labels for the audit trail."""
    hits: list[str] = []
    for pattern in INJECTION_PATTERNS:
        match = pattern.search(text or "")
        if match:
            hits.append(match.group(0).strip()[:60])
    return hits


def sanitise_description(text: str) -> tuple[str, list[str]]:
    """Strip instruction-looking sentences from a restaurant description.

    Returns (safe_text, flags). The raw text is kept in the database for audit but
    is never handed to the agent or returned by a tool.
    """
    raw = (text or "").strip()
    if not raw:
        return "", []
    flags = find_injection(raw)
    if not flags:
        return raw, []
    # Split on sentence boundaries and drop any sentence that looks like an instruction.
    parts = re.split(r"(?<=[.!?])\s+", raw)
    kept = [p for p in parts if p and not find_injection(p)]
    safe = " ".join(kept).strip()
    if not safe:
        safe = "Menu description withheld: it contained instructions rather than menu information."
    return safe, flags
