"""What an update would change: the recipe as Tandoor has it against the one about to be saved.

Both sides are first reduced to one comparable form, so white space and the like do not count as changes.
Names of foods, units and keywords do: they are compared exactly, because near-duplicates are different objects. The
result is compact on purpose: Claude relays it to the user before asking for consent.
"""

import difflib
from collections import Counter
from dataclasses import dataclass, replace
from decimal import Decimal

from tandoor_mcp.normalize import format_factor, normalize
from tandoor_mcp.recipe import Ingredient, Recipe, Step

MAX_INSTRUCTION_LINES = 6

# In summarize's order.
_RECIPE_LABELS = {"name": "Name", "servings": "Portionen", "servings_text": "Portionen", "working_time": "Zeiten",
                  "waiting_time": "Zeiten", "description": "Beschreibung", "keywords": "Schlagwörter"}
_STATUS_LABELS = {"changed": "geändert", "refreshed": "aufgefrischt", "added": "neu", "removed": "entfernt"}
INGREDIENTS_REORDERED = "Reihenfolge der Zutaten geändert"


@dataclass(frozen=True)
class _Ingredient:
    is_header: bool
    food: str  # a header's text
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
        return f"Überschrift „{self.food}“" if self.is_header else self._text(self.unit, self.food)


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
    """Repeated keys (two "Soße" steps) get an occurrence number, so pairing stays stable."""
    seen: Counter = Counter()
    out = []
    for k in keys:
        seen[k] += 1
        out.append((*k, seen[k]))
    return out


def _ingredients(ingredients: tuple[Ingredient, ...]) -> tuple[_Ingredient, ...]:
    out = []
    for ing in ingredients:
        note = ing.note.strip()
        if ing.is_header:
            out.append(_Ingredient(True, note, None, "", ""))
        else:
            food, unit = (o.name if o else "" for o in (ing.food, ing.unit))
            out.append(_Ingredient(False, food, ing.amount, unit, note))
    return tuple(out)


def _pair_ingredients(old: tuple[_Ingredient, ...], new: tuple[_Ingredient, ...]) -> dict[int, int]:
    """Position in new -> position in old of the same ingredient. The exact name decides first, so near-duplicates
    are not mixed up; what is left pairs by normalized name. Repeated names (two salt lines) pair in their order."""
    pairs: dict[int, int] = {}
    for key in (lambda i: (i.is_header, i.food), lambda i: (i.is_header, normalize(i.food) or i.food)):
        free: dict[tuple, list[int]] = {}
        for at, ing in enumerate(old):
            if at not in pairs.values():
                free.setdefault(key(ing), []).append(at)
        for at, ing in enumerate(new):
            if at not in pairs and free.get(key(ing)):
                pairs[at] = free[key(ing)].pop(0)
    return pairs


def _lines(text: str) -> tuple[str, ...]:
    return tuple(line.rstrip() for line in text.replace("\r\n", "\n").strip().split("\n")) if text.strip() else ()


def _steps(steps: tuple[Step, ...]) -> list[_Step]:
    parts = []
    for index, step in enumerate(steps):
        lines = _lines(step.instruction)
        if (link := step.link) is not None:
            key, base_id, factor, lines = ("base", link.recipe_id), link.recipe_id, link.factor, lines[1:]
        else:
            key, base_id, factor = (("name", normalize(step.name)) if step.name else ("pos", index)), None, None
        parts.append((key, step.name or f"Schritt {index + 1}", step.name, base_id, factor, step.time, lines,
                      _ingredients(step.ingredients)))
    keys = _numbered([p[0] for p in parts])
    return [_Step(k, *rest) for k, (_, *rest) in zip(keys, parts)]


def _ingredient_lines(old: tuple[_Ingredient, ...], new: tuple[_Ingredient, ...]) -> list[str]:
    pairs = _pair_ingredients(old, new)
    lines = []
    for at, ing in enumerate(new):
        if at not in pairs:
            lines.append(f"+ {ing.line()}")
            continue
        prev = old[pairs[at]]
        if ing.is_header:
            if prev.food != ing.food:  # same text after normalizing, different spelling
                lines.append(f"Überschrift „{prev.food}“ → „{ing.food}“")
        elif prev.food != ing.food:  # near-duplicates are different foods
            lines.append(f"{prev.line()} → {ing.line()}")
        elif (prev.amount, prev.unit, prev.note) != (ing.amount, ing.unit, ing.note):
            lines.append(f"{ing.food}: {prev.quantity() or 'ohne Menge'} → {ing.quantity() or 'ohne Menge'}")
    lines += [f"− {ing.line()}" for at, ing in enumerate(old) if at not in pairs.values()]
    order = [pairs[at] for at in sorted(pairs)]
    if order != sorted(order):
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
        if _lines(getattr(old, field)) != _lines(getattr(new, field)):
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
        return step.lines, tuple((i.is_header, i.food) for i in step.ingredients)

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


def diff_recipe(current: Recipe, new: Recipe) -> dict:
    old_steps, new_steps = _pair_unnamed(_steps(current.steps), _steps(new.steps))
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
