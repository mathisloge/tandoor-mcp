"""Which steps and ingredients of a new version of a recipe are the ones Tandoor already has.

Steps are paired once per plan, their ingredients again when saving, since a decision can change which food a name
means. keep_rows gives the paired ones the id of their row, and both the changes (diff.py) and what is sent (recipe.py)
go by these ids.
"""

from collections import Counter
from dataclasses import replace
from decimal import Decimal
from typing import Any, Callable, Iterable

from tandoor_mcp.normalize import normalize
from tandoor_mcp.recipe import Ingredient, Recipe, Step, text_lines

# From here on a step under another name counts as renamed, not as another step.
# Just over half: losing a file costs more than keeping it on a changed step, and only half is often a shared phrase.
_RENAMED = 0.51
_SHOWN_DECIMALS = Decimal("0.0001")  # Tandoor stores more than it shows

Pairs = dict[int, int]  # position in the new version -> position in Tandoor; each at most once


# --- steps -------------------------------------------------------------------------------------------------------

def pair_steps(current: Recipe, new: Recipe) -> Pairs:
    """A copy pairs only with a copy of the same base recipe. Other steps pair by name, then by content, for a step
    that was renamed or never had a name. NotEditable if an amount in Tandoor is unusable."""
    pairs: Pairs = {}
    _pair_best(pairs, current.steps, new.steps, _exact_name)
    _pair_best(pairs, current.steps, new.steps, _loose_name)
    _pair_best(pairs, current.steps, new.steps, _plain, at_least=_RENAMED)
    _pair_unnamed(pairs, current.steps, new.steps)
    return pairs


def _exact_name(step: Step) -> tuple | None:
    if step.link:
        return step.link.recipe_id, step.link.factor, step.name.strip()
    return (step.name.strip(),) if step.name.strip() else None


def _loose_name(step: Step) -> tuple | None:
    if step.link:
        return (step.link.recipe_id,)
    return (normalize(step.name) or step.name.strip(),) if step.name.strip() else None


def _plain(step: Step) -> bool | None:
    return True if step.link is None else None


def _pair_best(pairs: Pairs, old: tuple[Step, ...], new: tuple[Step, ...], key: Callable[[Step], Any],
               at_least: float = 0) -> None:
    """Pair what is left and has the same key (None: has none), the most similar first and equals in their order."""
    taken = set(pairs.values())
    fits = []
    for a, before in enumerate(old):
        for b, after in enumerate(new):
            if a not in taken and b not in pairs and key(before) is not None and key(before) == key(after):
                if (similarity := _similarity(before, after)) >= at_least:
                    fits.append((-similarity, before.time != after.time, a, b))
    for *_, a, b in sorted(fits):
        if a not in taken and b not in pairs:
            pairs[b] = a
            taken.add(a)


def _similarity(old: Step, new: Step) -> float:
    """0 to 1: how much of their ingredients and of their instructions two steps share."""
    shares = []
    for tokens in (_ingredient_tokens, _words):
        a, b = Counter(tokens(old)), Counter(tokens(new))
        if a or b:
            shares.append(2 * (a & b).total() / (a.total() + b.total()))
    if not shares:  # nothing to go by but the name
        return float(old.name.strip() == new.name.strip())
    return sum(shares) / len(shares)


def rewritten_steps(current: Recipe, kept: Recipe) -> list[Step]:
    """The steps of a recipe from keep_rows that share nothing with what their row held before."""
    rows = {s.id: s for s in current.steps}
    return [s for s in kept.steps if (old := rows.get(s.id)) and (old.body or old.ingredients) and not _similarity(old, s)]


def _ingredient_tokens(step: Step) -> Iterable:
    return [token for i in step.ingredients for token in (_loose_food(i), _line(i))]


def _words(step: Step) -> Iterable:
    return normalize(" ".join(step.body)).split()


def _pair_unnamed(pairs: Pairs, old: tuple[Step, ...], new: tuple[Step, ...]) -> None:
    """Unnamed steps that were rewritten have only their place left: after the same step as before."""
    def gaps(steps: tuple[Step, ...], row_at: Callable[[int], int | None]) -> dict[int, list[int]]:
        """Row of the last paired step -> positions of the unnamed steps left after it."""
        out: dict[int, list[int]] = {}
        after = -1
        for at, step in enumerate(steps):
            if (row := row_at(at)) is not None:
                after = row
            elif not step.name.strip() and step.link is None:
                out.setdefault(after, []).append(at)
        return out

    taken = set(pairs.values())
    left = gaps(old, lambda at: at if at in taken else None)
    for after, positions in gaps(new, dict(pairs).get).items():
        pairs.update(zip(positions, left.get(after, [])))


# --- ingredients -------------------------------------------------------------------------------------------------

def _pair_ingredients(old: tuple[Ingredient, ...], new: tuple[Ingredient, ...]) -> Pairs:
    """The unchanged ones first, so that of two salt lines the right one stays, then by exact name, so near-duplicates
    are not mixed up, then by normalized name. Equals pair in their order."""
    pairs: Pairs = {}
    for key in (_line, _food, _loose_food):
        free: dict[tuple, list[int]] = {}
        for at, ing in enumerate(old):
            if at not in pairs.values():
                free.setdefault(key(ing), []).append(at)
        for at, ing in enumerate(new):
            if at not in pairs and free.get(key(ing)):
                pairs[at] = free[key(ing)].pop(0)
    return pairs


def _food(ing: Ingredient) -> tuple:
    return ing.is_header, ing.note.strip() if ing.is_header else ing.food.name if ing.food else ""


def _loose_food(ing: Ingredient) -> tuple:
    is_header, name = _food(ing)
    return is_header, normalize(name) or name


def _line(ing: Ingredient) -> tuple:
    return *_food(ing), _shown_amount(ing), ing.unit and ing.unit.name, ing.note.strip()


def _shown_amount(ing: Ingredient) -> Decimal | None:
    return None if ing.amount is None else ing.amount.quantize(_SHOWN_DECIMALS)


# --- the new version on the rows of the old one ------------------------------------------------------------------

def keep_rows(current: Recipe, new: Recipe, pairs: Pairs) -> Recipe:
    """`new` as it is to be saved over `current`: paired steps and ingredients get the id of their row, its unmanaged
    fields, and its own value wherever the new one only looks different (white space, decimals Tandoor does not
    show). `pairs`: from pair_steps."""
    steps = tuple(_keep_step(current.steps[pairs[at]], step) if at in pairs else step
                  for at, step in enumerate(new.steps))
    return replace(new, id=current.id, steps=steps,
                   **_same(current, new, name=str.strip, description=text_lines, servings_text=text_lines))


def _same(old: Any, new: Any, **form: Callable) -> dict:
    """The fields that are equal in the given form, with the old value."""
    return {name: getattr(old, name) for name, f in form.items() if f(getattr(old, name)) == f(getattr(new, name))}


def _keep_step(old: Step, new: Step) -> Step:
    pairs = _pair_ingredients(old.ingredients, new.ingredients)
    ingredients = tuple(_keep_ingredient(old.ingredients[pairs[at]], ing) if at in pairs else ing
                        for at, ing in enumerate(new.ingredients))
    same_text = (old.link, old.body) == (new.link, new.body)
    return replace(new, id=old.id, ingredients=ingredients, unmanaged={**old.unmanaged, **new.unmanaged},
                   instruction=old.instruction if same_text else new.instruction, **_same(old, new, name=str.strip))


def _keep_ingredient(old: Ingredient, new: Ingredient) -> Ingredient:
    if new.is_header:
        return replace(old, note=_same(old, new, note=str.strip).get("note", new.note))
    amount = old.raw_amount if _shown_amount(old) == _shown_amount(new) else new.raw_amount
    return replace(new, id=old.id, raw_amount=amount, original_text=old.original_text,
                   **_same(old, new, note=str.strip))
