"""Turn a Tandoor recipe back into the draft plan_recipe takes, so Claude can edit it and plan an update.

A step that starts with a link line is a copy of a base recipe; it comes back as a base_recipe reference, so saving
expands it again from the base recipe's current state. With literal=True (restoring a snapshot) every step stays
exactly what it was.
"""

from tandoor_mcp.draft import BASE_KEYWORD
from tandoor_mcp.expand import LinkRef, parse_link_line
from tandoor_mcp.normalize import format_factor, normalize, parse_amount
from tandoor_mcp.planner import is_base_recipe
from tandoor_mcp.tandoor import TandoorNotFound


class NotEditable(ValueError):
    """Message is German and meant for Claude to relay."""


def _step_label(step: dict, index: int) -> str:
    return f"„{step['name']}“" if step.get("name") else f"Schritt {index + 1}"


def _ingredient(ing: dict, label: str) -> dict:
    if ing.get("is_header"):
        if not ing.get("note"):
            raise NotEditable(f"{label} hat eine Zwischenüberschrift ohne Text")
        return {"food": ing["note"], "amount": None, "unit": None, "note": "", "is_header": True}
    if not ing.get("food"):
        raise NotEditable(f"{label} hat eine Zutat ohne Lebensmittel")
    return {
        "food": ing["food"]["name"],
        "amount": None if ing.get("no_amount") else str(parse_amount(str(ing["amount"]))),
        "unit": ing["unit"]["name"] if ing.get("unit") else None,
        "note": ing.get("note") or "",
        "is_header": False,
    }


def _plain(step: dict, label: str) -> dict:
    return {
        "name": step.get("name") or "",
        "instruction": step.get("instruction") or "",
        "time": step.get("time") or 0,
        "ingredients": [_ingredient(i, label) for i in sorted(step.get("ingredients") or [], key=lambda i: i.get("order", 0))],
    }


def _reference(step: dict, link: LinkRef) -> dict:
    """Undo expand._step_name: drop the " (f×)" suffix, and the name entirely if it is the base recipe's own name
    at copy time (the link line's) — then a renamed base recipe gives the refreshed step its new name."""
    out: dict = {"base_recipe": {"id": link.recipe_id}, "factor": format_factor(link.factor)}
    name = step.get("name") or ""
    suffix = f" ({format_factor(link.factor)}×)"
    if link.factor != 1 and name.endswith(suffix):
        name = name[: -len(suffix)]
    if name and name != link.name:
        out["name"] = name
    return out


def recipe_to_draft(recipe: dict, linked: dict[int, dict | None], literal: bool = False) -> tuple[dict, list[str]]:
    """(draft dict for Draft(**d), warnings). `linked`: link-line recipe id -> that recipe's JSON, None if deleted."""
    keywords = [k["name"] for k in recipe.get("keywords") or []]
    others = [k for k in keywords if normalize(k) != normalize(BASE_KEYWORD)]
    warnings: list[str] = []
    steps = []
    for index, step in enumerate(sorted(recipe.get("steps") or [], key=lambda s: s.get("order", 0))):
        label = _step_label(step, index)
        if step.get("step_recipe"):
            raise NotEditable(f"{label} bindet ein Rezept direkt ein (step_recipe); das kann der Connector nicht ändern")
        link = None if literal else parse_link_line(step.get("instruction") or "")
        if link is not None:
            target = linked.get(link.recipe_id)
            if target is not None and is_base_recipe(target):
                steps.append(_reference(step, link))
                continue
            state = "gelöscht ist" if target is None else "kein Grundrezept mehr ist"
            warnings.append(f"{label} verweist auf {link.name} (id {link.recipe_id}), das {state} — bleibt ein "
                            f"normaler Schritt")
        steps.append(_plain(step, label))
    draft = {
        "name": recipe["name"],
        "description": recipe.get("description") or "",
        "servings": recipe.get("servings") or 1,
        "servings_text": recipe.get("servings_text") or "",
        "working_time": recipe.get("working_time") or 0,
        "waiting_time": recipe.get("waiting_time") or 0,
        "keywords": others,
        "is_base_recipe": len(others) != len(keywords),
        "steps": steps,
    }
    return draft, warnings


async def editable_recipe(recipe: dict, client, literal: bool = False) -> tuple[dict, list[str]]:
    """recipe_to_draft, after fetching every recipe a link line points at (each once)."""
    linked: dict[int, dict | None] = {}
    if not literal:
        for step in recipe.get("steps") or []:
            link = parse_link_line(step.get("instruction") or "")
            if link is None or link.recipe_id in linked:
                continue
            try:
                linked[link.recipe_id] = await client.recipe(link.recipe_id)
            except TandoorNotFound:
                linked[link.recipe_id] = None
    return recipe_to_draft(recipe, linked, literal)
