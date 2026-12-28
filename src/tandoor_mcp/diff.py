"""What an update would change: the recipe as Tandoor has it (GET JSON) against the payload about to be PATCHed.

Both sides are first reduced to one comparable form, so Tandoor's nulls, float amounts and ids do not count as
changes. The result is compact on purpose: Claude relays it to the user before asking for consent.
"""

import difflib
from collections import Counter
from dataclasses import dataclass, replace
from decimal import Decimal

from tandoor_mcp.expand import parse_link_line
from tandoor_mcp.normalize import format_factor, normalize, parse_amount

MAX_INSTRUCTION_LINES = 6

# In summarize's order.
_RECIPE_LABELS = {"name": "Name", "servings": "Portionen", "servings_text": "Portionen", "working_time": "Zeiten",
                  "waiting_time": "Zeiten", "description": "Beschreibung", "keywords": "Schlagwörter"}
_STATUS_LABELS = {"changed": "geändert", "refreshed": "aufgefrischt", "added": "neu", "removed": "entfernt"}
INGREDIENTS_REORDERED = "Reihenfolge der Zutaten geändert"


@dataclass(frozen=True)
class _Ingredient:
    key: tuple
    food: str
    amount: Decimal | None
    unit: str
    note: str

    def _text(self, *parts: str) -> str:
        amount = format_factor(self.amount) if self.amount is not None else ""
        text = " ".join(p for p in (amount, *parts) if p)
        return f"{text} ({self.note})" if self.note else text

    def quantity(self) -> str:
        """"2 TL (grob)": what changed about an ingredient that is still there."""
        return self._text(self.unit)

    def line(self) -> str:
        """"1 Stk Karotte (gewürfelt)": an ingredient that was added or removed."""
        return f"Überschrift „{self.food}“" if self.key[0] == "header" else self._text(self.unit, self.food)


@dataclass(frozen=True)
class _Step:
    key: tuple
    label: str
    name: str
    base_id: int | None
    factor: Decimal | None
    time: int
    lines: tuple[str, ...]
    ingredients: tuple[_Ingredient, ...]


def _numbered(keys: list[tuple]) -> list[tuple]:
    """Repeated keys (two "Soße" steps, two salt lines) get an occurrence number, so pairing stays stable."""
    seen: Counter = Counter()
    out = []
    for k in keys:
        seen[k] += 1
        out.append((*k, seen[k]))
    return out


def _ingredients(raw: list[dict]) -> tuple[_Ingredient, ...]:
    items = []
    for ing in sorted(raw, key=lambda i: i.get("order", 0)):
        note = (ing.get("note") or "").strip()
        if ing.get("is_header"):
            items.append((("header", normalize(note)), note, None, "", ""))
            continue
        food = ing["food"]["name"] if ing.get("food") else ""
        amount = None if ing.get("no_amount") else parse_amount(str(ing.get("amount") or 0))
        unit = ing["unit"]["name"] if ing.get("unit") else ""
        items.append((("food", normalize(food)), food, amount, unit, note))
    keys = _numbered([i[0] for i in items])
    return tuple(_Ingredient(k, *rest) for k, (_, *rest) in zip(keys, items))


def _lines(text: str) -> tuple[str, ...]:
    return tuple(line.rstrip() for line in text.replace("\r\n", "\n").strip().split("\n")) if text.strip() else ()


def _steps(recipe: dict) -> list[_Step]:
    raw = sorted(recipe.get("steps") or [], key=lambda s: s.get("order", 0))
    parts = []
    for index, step in enumerate(raw):
        name = step.get("name") or ""
        lines = _lines(step.get("instruction") or "")
        link = parse_link_line(step.get("instruction") or "")
        if link is not None:
            key, base_id, factor, lines = ("base", link.recipe_id), link.recipe_id, link.factor, lines[1:]
        else:
            key, base_id, factor = (("name", normalize(name)) if name else ("pos", index)), None, None
        parts.append((key, name or f"Schritt {index + 1}", name, base_id, factor, step.get("time") or 0, lines,
                      _ingredients(step.get("ingredients") or [])))
    keys = _numbered([p[0] for p in parts])
    return [_Step(k, *rest) for k, (_, *rest) in zip(keys, parts)]


def _ingredient_lines(old: tuple[_Ingredient, ...], new: tuple[_Ingredient, ...]) -> list[str]:
    before = {i.key: i for i in old}
    after = {i.key: i for i in new}
    lines = []
    for ing in new:
        prev = before.get(ing.key)
        if prev is None:
            lines.append(f"+ {ing.line()}")
        elif ing.key[0] == "header":
            if prev.food != ing.food:  # same text after normalizing, different spelling
                lines.append(f"Überschrift „{prev.food}“ → „{ing.food}“")
        elif (prev.amount, prev.unit, prev.note) != (ing.amount, ing.unit, ing.note):
            lines.append(f"{ing.food}: {prev.quantity() or 'ohne Menge'} → {ing.quantity() or 'ohne Menge'}")
    lines += [f"− {ing.line()}" for ing in old if ing.key not in after]
    if [i.key for i in old if i.key in after] != [i.key for i in new if i.key in before]:
        lines.append(INGREDIENTS_REORDERED)
    return lines


def _instruction_lines(old: tuple[str, ...], new: tuple[str, ...]) -> list[str]:
    changed = [("− " if d[0] == "-" else "+ ") + d[2:] for d in difflib.ndiff(old, new) if d[:2] in ("- ", "+ ")]
    return changed[:MAX_INSTRUCTION_LINES] + ["…"] if len(changed) > MAX_INSTRUCTION_LINES else changed


def _step_entry(old: _Step, new: _Step) -> dict | None:
    entry: dict = {}
    if old.factor != new.factor:
        entry["factor"] = [format_factor(old.factor), format_factor(new.factor)]
    elif old.name != new.name:
        entry["name"] = [old.name, new.name]
    if old.time != new.time:
        entry["time"] = [old.time, new.time]
    if ingredients := _ingredient_lines(old.ingredients, new.ingredients):
        entry["ingredients"] = ingredients
    if old.lines != new.lines:
        entry["instruction"] = _instruction_lines(old.lines, new.lines)
    if not entry:
        return None
    status = "refreshed" if new.base_id is not None and "factor" not in entry else "changed"
    return {"step": new.label, "status": status, **entry}


def _keyword_changes(old: dict, new: dict) -> dict | None:
    before = {normalize(k["name"]): k["name"] for k in old.get("keywords") or []}
    after = {normalize(k["name"]): k["name"] for k in new.get("keywords") or []}
    added = [name for key, name in after.items() if key not in before]
    removed = [name for key, name in before.items() if key not in after]
    return {"added": added, "removed": removed} if added or removed else None


def _recipe_changes(old: dict, new: dict) -> dict:
    out: dict = {}
    for field, empty in (("name", ""), ("servings", 0), ("working_time", 0), ("waiting_time", 0)):
        before, after = old.get(field) or empty, new.get(field) or empty
        if before != after:
            out[field] = [before, after]
    for field in ("description", "servings_text"):
        if _lines(old.get(field) or "") != _lines(new.get(field) or ""):
            out[field] = "geändert"
    if keywords := _keyword_changes(old, new):
        out["keywords"] = keywords
    return out


def _pair_unnamed(old: list[_Step], new: list[_Step]) -> tuple[list[_Step], list[_Step]]:
    """Unnamed steps (most imported recipes) have nothing to pair them by but their content. Matching them as a
    sequence turns "a step inserted at the front" into one addition instead of every later step "changed"; only
    within a block that was replaced do they pair by position."""
    old, new = list(old), list(new)
    old_at = [i for i, s in enumerate(old) if s.key[0] == "pos"]
    new_at = [i for i, s in enumerate(new) if s.key[0] == "pos"]

    def signature(step: _Step) -> tuple:
        return step.lines, tuple(i.key for i in step.ingredients)

    matcher = difflib.SequenceMatcher(None, [signature(old[i]) for i in old_at], [signature(new[i]) for i in new_at],
                                      autojunk=False)
    pair = 0
    for tag, a0, a1, b0, b1 in matcher.get_opcodes():
        paired = min(a1 - a0, b1 - b0) if tag in ("equal", "replace") else 0
        for k in range(a0, a1):
            key = ("pos", pair + k - a0, 1) if k - a0 < paired else ("pos-old", k, 1)
            old[old_at[k]] = replace(old[old_at[k]], key=key)
        for k in range(b0, b1):
            key = ("pos", pair + k - b0, 1) if k - b0 < paired else ("pos-new", k, 1)
            new[new_at[k]] = replace(new[new_at[k]], key=key)
        pair += paired
    return old, new


def diff_recipe(current: dict, new: dict) -> dict:
    old_steps, new_steps = _pair_unnamed(_steps(current), _steps(new))
    old_by_key = {s.key: s for s in old_steps}
    new_keys = {s.key for s in new_steps}
    entries, unchanged = [], 0
    for step in new_steps:
        prev = old_by_key.get(step.key)
        if prev is None:
            entries.append({"step": step.label, "status": "added"})
        elif entry := _step_entry(prev, step):
            entries.append(entry)
        else:
            unchanged += 1
    entries += [{"step": s.label, "status": "removed"} for s in old_steps if s.key not in new_keys]
    paired_old = [s.key for s in old_steps if s.key in new_keys]
    paired_new = [s.key for s in new_steps if s.key in old_by_key]
    return {"recipe": _recipe_changes(current, new), "steps": entries, "unchanged_steps": unchanged,
            "reordered": paired_old != paired_new}


def is_empty(changes: dict) -> bool:
    return not changes["recipe"] and not changes["steps"] and not changes["reordered"]


def summarize(changes: dict) -> str:
    parts = list(dict.fromkeys(label for field, label in _RECIPE_LABELS.items() if field in changes["recipe"]))
    for status, label in _STATUS_LABELS.items():
        parts += [f"{s['step']} {label}" for s in changes["steps"] if s["status"] == status]
    if changes["reordered"]:
        parts.append("Reihenfolge geändert")
    return ", ".join(parts) or "keine Änderungen"
