"""Turn a base-recipe reference into a plain Tandoor step: ingredients copied × factor, plus a link line.

Tandoor's own step_recipe has no factor and the shopping list would add the embedded recipe once, scaled like
the parent — so combinations carry copies instead (see TandoorRecipes/recipes#4437). The link line is the
machine-readable mark of such a copy.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

from tandoor_mcp.draft import BaseRecipeStepIn, Draft, StepIn
from tandoor_mcp.normalize import format_factor, normalize, parse_amount, parse_factor, scale

_LINK = re.compile(r"→ \[(?P<name>.+?)\]\(/recipe/(?P<id>\d+)\) × (?P<factor>\d+(?:[.,]\d+)?)")


@dataclass(frozen=True)
class LinkRef:
    name: str
    recipe_id: int
    factor: Decimal


class ExpansionError(ValueError):
    pass


def link_line(name: str, recipe_id: int, factor: Decimal) -> str:
    return f"→ [{name}](/recipe/{recipe_id}) × {format_factor(factor)}"


def parse_link_line(instruction: str) -> LinkRef | None:
    first = instruction.split("\n", 1)[0].strip()
    if m := _LINK.fullmatch(first):
        return LinkRef(m["name"], int(m["id"]), parse_factor(m["factor"]))
    return None


def ingredient_payload(
    food: str | None, unit: str | None, amount: Decimal | None, note: str, order: int, is_header: bool = False
) -> dict:
    """One ingredient as Tandoor's recipe API takes it. Food and unit go by their stored name: Tandoor resolves
    nested foods/units by name (get-or-create), so a stored name always lands on the existing object."""
    no_amount = amount is None and not is_header
    return {
        "food": None if food is None else {"name": food},
        "unit": None if unit is None else {"name": unit},
        "amount": "0" if amount is None else str(amount),
        "note": note,
        "order": order,
        "is_header": is_header,
        "no_amount": no_amount,
    }


def _step_name(step: BaseRecipeStepIn, base: dict) -> str:
    name = step.name or base["name"]
    return name if step.factor == 1 else f"{name} ({format_factor(step.factor)}×)"


def expand_base_step(step: BaseRecipeStepIn, base: dict, order: int) -> dict:
    """Tandoor step payload for one base-recipe reference. `base` is the base recipe's JSON from Tandoor."""
    base_steps = sorted(base["steps"], key=lambda s: s.get("order", 0))
    if any(s.get("step_recipe") for s in base_steps):
        raise ExpansionError(f"Grundrezept „{base['name']}“ bindet selbst ein Rezept ein und kann nicht kopiert werden")

    ingredients: list[dict] = []
    texts = [link_line(base["name"], base["id"], step.factor)]
    for base_step in base_steps:
        texts.append("\n".join(t for t in (f"**{base_step['name']}**" if base_step.get("name") else "",
                                            base_step.get("instruction", "").strip()) if t))
        for ing in sorted(base_step["ingredients"], key=lambda i: i.get("order", 0)):
            keep_amount = ing["is_header"] or ing["no_amount"]
            amount = None if keep_amount else scale(parse_amount(ing["amount"]), step.factor)
            ingredients.append(ingredient_payload(
                ing["food"]["name"] if ing["food"] else None,
                ing["unit"]["name"] if ing["unit"] else None,
                amount, ing.get("note") or "", len(ingredients), ing["is_header"],
            ))

    return {
        "name": _step_name(step, base),
        "instruction": "\n\n".join(t for t in texts if t),
        "time": sum(s.get("time") or 0 for s in base_steps),
        "order": order,
        "ingredients": ingredients,
        "step_recipe": None,
        "show_ingredients_table": True,
    }


def plain_step(step: StepIn, order: int, name_for: Callable[[str], str]) -> dict:
    """Tandoor step payload for a step written out in the draft. `name_for` maps a plan item key
    ("food:<normalized>", "unit:<normalized>") to the name to send: the stored one, or the one about to be created."""
    ingredients = []
    for index, ing in enumerate(step.ingredients):
        if ing.is_header:
            ingredients.append(ingredient_payload(None, None, None, ing.food, index, is_header=True))
            continue
        unit = name_for(f"unit:{normalize(ing.unit)}") if ing.unit else None
        ingredients.append(ingredient_payload(name_for(f"food:{normalize(ing.food)}"), unit, ing.amount, ing.note, index))
    return {"name": step.name, "instruction": step.instruction, "time": step.time, "order": order,
            "ingredients": ingredients, "step_recipe": None, "show_ingredients_table": True}


def draft_steps(draft: Draft, base_steps: dict[int, dict], name_for: Callable[[str], str]) -> list[dict]:
    """All step payloads of a draft. `base_steps`: step index -> expand_base_step result for each base reference."""
    return [base_steps[i] if isinstance(s, BaseRecipeStepIn) else plain_step(s, i, name_for)
            for i, s in enumerate(draft.steps)]
