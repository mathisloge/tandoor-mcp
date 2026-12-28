"""What an update changes: the recipe as Tandoor has it against the one about to be saved. After saving, the same
question about what Tandoor made of it.

The new recipe comes from keep_rows, which has already decided which steps and ingredients are the old ones and what
only looks different. Names of foods, units and keywords are compared exactly, because near-duplicates are different
objects. The result is compact on purpose: Claude relays it to the user before asking for consent.
"""

import difflib
from decimal import Decimal
from typing import Collection

from tandoor_mcp.matching import Named
from tandoor_mcp.normalize import format_factor
from tandoor_mcp.recipe import Ingredient, Recipe, Step, text_lines

MAX_INSTRUCTION_LINES = 6

# In summarize's order.
_RECIPE_LABELS = {"name": "Name", "servings": "Portionen", "servings_text": "Portionen", "working_time": "Zeiten",
                  "waiting_time": "Zeiten", "description": "Beschreibung", "keywords": "Schlagwörter"}
_STATUS_LABELS = {"changed": "geändert", "refreshed": "aufgefrischt", "added": "neu", "removed": "entfernt"}
INGREDIENTS_REORDERED = "Reihenfolge der Zutaten geändert"


def _name(o: Named | None) -> str:
    return o.name if o else ""


def _quantity(ing: Ingredient, food: str = "") -> str:
    """"2 TL (grob)": what changed about an ingredient that is still there."""
    amount = "" if ing.amount is None else format_factor(ing.amount)
    text = " ".join(p for p in (amount, _name(ing.unit), food) if p)
    return f"{text} ({ing.note.strip()})" if ing.note.strip() else text


def _line(ing: Ingredient) -> str:
    """"1 Stk Karotte (gewürfelt)": an ingredient that was added or removed."""
    return f"Überschrift „{ing.note.strip()}“" if ing.is_header else _quantity(ing, _name(ing.food))


def _ingredient_change(old: Ingredient, new: Ingredient) -> str | None:
    if new.is_header:
        return None if old.note == new.note else f"{_line(old)} → „{new.note.strip()}“"
    if _name(old.food) != _name(new.food):  # near-duplicates are different foods
        return f"{_line(old)} → {_line(new)}"
    if (old.raw_amount, _name(old.unit), old.note) == (new.raw_amount, _name(new.unit), new.note):
        return None
    return f"{_name(new.food)}: {_quantity(old) or 'ohne Menge'} → {_quantity(new) or 'ohne Menge'}"


def _ingredient_lines(old: tuple[Ingredient, ...], new: tuple[Ingredient, ...]) -> list[str]:
    rows, kept = {i.id: i for i in old}, _ids(new)
    lines = [_ingredient_change(rows[i.id], i) if i.id is not None else f"+ {_line(i)}" for i in new]
    lines = [line for line in lines if line] + [f"− {_line(i)}" for i in old if i.id not in kept]
    return lines + [INGREDIENTS_REORDERED] if _reordered(old, new) else lines


def _ids(rows: tuple[Ingredient, ...] | tuple[Step, ...]) -> list[int]:
    return [r.id for r in rows if r.id is not None]


def _reordered(old: tuple, new: tuple) -> bool:
    kept = _ids(new)
    return kept != [i for i in _ids(old) if i in kept]


def _instruction_lines(old: tuple[str, ...], new: tuple[str, ...]) -> list[str]:
    changed = [("− " if d[0] == "-" else "+ ") + d[2:] for d in difflib.ndiff(old, new) if d[:2] in ("- ", "+ ")]
    return changed[:MAX_INSTRUCTION_LINES] + ["…"] if len(changed) > MAX_INSTRUCTION_LINES else changed


def _step_entry(label: str, old: Step, new: Step, is_refreshed: bool) -> dict | None:
    entry: dict = {}
    if old.link and new.link:
        if old.link.factor != new.link.factor:
            entry["factor"] = [format_factor(old.link.factor), format_factor(new.link.factor)]
        if old.link.name != new.link.name:
            entry["base_recipe"] = [old.link.name, new.link.name]
    if old.name != new.name and not ("factor" in entry and old.own_name == new.own_name):
        entry["name"] = [old.name, new.name]
    if old.time != new.time:
        entry["time"] = [old.time, new.time]
    if ingredients := _ingredient_lines(old.ingredients, new.ingredients):
        entry["ingredients"] = ingredients
    if old.body != new.body:
        entry["instruction"] = _instruction_lines(old.body, new.body)
    for field, value in new.unmanaged.items():  # only a restore changes them
        if (before := old.unmanaged.get(field)) != value:
            entry[field] = [before and before["name"], value and value["name"]] if field == "file" else [before, value]
    if not entry:
        return None
    status = "refreshed" if is_refreshed and "factor" not in entry else "changed"
    return {"step": label, "status": status, **entry}


def _keyword_changes(old: Recipe, new: Recipe) -> dict | None:
    before, after = [k.name for k in old.keywords], [k.name for k in new.keywords]
    added = [name for name in after if name not in before]
    removed = [name for name in before if name not in after]
    return {"added": added, "removed": removed} if added or removed else None


def _recipe_changes(old: Recipe, new: Recipe) -> dict:
    out: dict = {}
    for field in ("name", "servings", "working_time", "waiting_time"):
        before, after = getattr(old, field), getattr(new, field)
        if before != after:
            out[field] = [before, after]
    for field in ("description", "servings_text"):
        if getattr(old, field) != getattr(new, field):
            out[field] = "geändert"
    if keywords := _keyword_changes(old, new):
        out["keywords"] = keywords
    return out


def _label(step: Step, at: int) -> str:
    return step.name or f"Schritt {at + 1}"


def removed_steps(current: Recipe, new: Recipe) -> list[tuple[str, Step]]:
    """(label, step) of each step the new version no longer has."""
    kept = _ids(new.steps)
    return [(_label(s, at), s) for at, s in enumerate(current.steps) if s.id not in kept]


def diff_recipe(current: Recipe, new: Recipe, copies: Collection[int]) -> dict:
    """`new`: from keep_rows. `copies`: positions of the steps just built from their base recipe."""
    rows = {s.id: s for s in current.steps}
    entries, unchanged = [], 0
    for at, step in enumerate(new.steps):
        if step.id is None:
            entries.append({"step": _label(step, at), "status": "added"})
        elif entry := _step_entry(_label(step, at), rows[step.id], step, at in copies):
            entries.append(entry)
        else:
            unchanged += 1
    entries += [{"step": label, "status": "removed"} for label, _ in removed_steps(current, new)]
    return {"recipe": _recipe_changes(current, new), "steps": entries, "unchanged_steps": unchanged,
            "reordered": _reordered(current.steps, new.steps)}


def is_empty(changes: dict) -> bool:
    return not changes["recipe"] and not changes["steps"] and not changes["reordered"]


def summarize(changes: dict) -> str:
    parts = list(dict.fromkeys(label for field, label in _RECIPE_LABELS.items() if field in changes["recipe"]))
    for status, label in _STATUS_LABELS.items():
        parts += [f"{s['step']} {label}" for s in changes["steps"] if s["status"] == status]
    if changes["reordered"]:
        parts.append("Reihenfolge geändert")
    return ", ".join(parts) or "keine Änderungen"


# --- after saving ------------------------------------------------------------------------------------------------

_ROUNDING = Decimal("0.00005")  # Tandoor shows 4 decimals


def deviations(intended: Recipe, saved: Recipe) -> list[str]:
    """What Tandoor did not save as intended: labels of steps and recipe fields."""
    out = [label for field, label in _RECIPE_LABELS.items() if _comparable(field, intended) != _comparable(field, saved)]
    if len(intended.steps) != len(saved.steps) or not all(map(_same_row, intended.steps, saved.steps)):
        return list(dict.fromkeys(out)) + ["Zahl oder Reihenfolge der Schritte"]
    out += [_label(step, at) for at, step in enumerate(intended.steps) if not _step_saved(step, saved.steps[at])]
    return list(dict.fromkeys(out))


def _comparable(field: str, recipe: Recipe) -> object:
    value = getattr(recipe, field)
    if field == "keywords":
        return {k.name for k in value}
    return text_lines(value) if isinstance(value, str) else value


def _same_row(intended: Step | Ingredient, saved: Step | Ingredient) -> bool:
    return intended.id in (None, saved.id)


def _step_saved(intended: Step, saved: Step) -> bool:
    def texts(step: Step) -> tuple:
        return step.name.strip(), text_lines(step.instruction), step.time, step.step_recipe

    return (texts(intended) == texts(saved)
            and all(saved.unmanaged.get(field) == value for field, value in intended.unmanaged.items())
            and len(intended.ingredients) == len(saved.ingredients)
            and all(map(_ingredient_saved, intended.ingredients, saved.ingredients)))


def _ingredient_saved(intended: Ingredient, saved: Ingredient) -> bool:
    def rest(ing: Ingredient) -> tuple:
        return ing.food and ing.food.id, ing.unit and ing.unit.id, ing.note.strip(), ing.is_header

    a, b = intended.amount, saved.amount
    same_amount = a == b if a is None or b is None else abs(a - b) <= _ROUNDING
    return same_amount and _same_row(intended, saved) and rest(intended) == rest(saved)
