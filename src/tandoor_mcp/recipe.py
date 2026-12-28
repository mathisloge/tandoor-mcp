"""Tandoor's recipe format. The only module that reads or builds recipe, step and ingredient JSON.

parse_recipe turns what Tandoor returns into a Recipe, draft_recipe does the same for a draft, and a Recipe turns
into a payload, back into a draft, or into a read-only view. A step or ingredient with an id is a row Tandoor has;
one without is new.

A base recipe goes into a combination as a copy: a plain step with its ingredients × factor. Tandoor's own
step_recipe has no factor and the shopping list would add the embedded recipe once, scaled like the parent (see
TandoorRecipes/recipes#4437). The link line on top of the instructions is the machine-readable mark of a copy.
"""

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Callable

from pydantic import ValidationError

from tandoor_mcp.draft import BASE_KEYWORD, BaseRecipeStepIn, Draft, StepIn
from tandoor_mcp.matching import Kind, Named
from tandoor_mcp.normalize import format_factor, normalize, parse_amount, parse_factor, scale
from tandoor_mcp.tandoor import TandoorClient, TandoorNotFound

_LINK = re.compile(r"→ \[(?P<name>.+?)\]\(/recipe/(?P<id>\d+)\) × (?P<factor>\d+(?:[.,]\d+)?)")

# The unmanaged fields of a step. The only one of an ingredient is Tandoor's import text, original_text.
_UNMANAGED = ("show_ingredients_table", "show_as_header", "file")

# (kind, name as the draft has it) -> the stored object, or the one about to be created.
Lookup = Callable[[Kind, str], Named]
# (kind, food or unit as a base recipe shows it) -> the same object under its current name.
Current = Callable[[Kind, Named], Named]


class NotEditable(ValueError):
    """The recipe has no draft form. Message is German and meant for Claude to relay."""


class NotCopyable(ValueError):
    """The base recipe cannot go into a combination. Message is German and meant for Claude to relay."""


@dataclass(frozen=True)
class Link:
    """What a link line says: the base recipe a step was copied from, its name at that time, and the factor."""
    name: str
    recipe_id: int
    factor: Decimal

    def _line(self) -> str:
        return f"→ [{self.name}](/recipe/{self.recipe_id}) × {format_factor(self.factor)}"


def _ref(o: Named) -> dict:
    """The id decides, since a name can fit several near-duplicates. The name has to be the stored one: Tandoor writes
    it back to the object, which would rename it for every recipe."""
    return {"name": o.name} if o.id is None else {"id": o.id, "name": o.name}


def text_lines(text: str) -> tuple[str, ...]:
    """The lines of a text, without what makes no difference to a reader."""
    return tuple(line.rstrip() for line in text.replace("\r\n", "\n").strip().split("\n")) if text.strip() else ()


def _row(row: "Step | Ingredient", order: int, fields: dict, before: dict | None) -> dict:
    """The payload of a row. A new one needs all fields. An existing one gets only those that differ from `before`:
    Tandoor keeps the others as they are, an amount for example with more decimals than it shows."""
    if row.id is None:
        return {**fields, "order": order}
    return {"id": row.id, "order": order, **{k: v for k, v in fields.items() if before.get(k) != v}}


@dataclass(frozen=True)
class Ingredient:
    food: Named | None
    unit: Named | None
    raw_amount: str | int | float | Decimal | None  # None: "no amount" (always so for a header)
    note: str  # a header's text
    is_header: bool = False
    id: int | None = None
    original_text: str = ""  # Tandoor takes it for new rows only

    @property
    def amount(self) -> Decimal | None:
        """Raises NotEditable for an amount no draft could hold (negative, huge). Checked here and not while
        parsing, so that one such ingredient does not make every listing containing its recipe fail."""
        if self.raw_amount is None:
            return None
        try:
            return parse_amount(str(self.raw_amount))
        except ValueError as e:
            food = "einer Zutat ohne Lebensmittel" if self.food is None else f"„{self.food.name}“"
            raise NotEditable(f"Die Menge von {food} lässt sich nicht verwenden ({e})") from None

    def readable(self) -> str:
        if self.is_header:
            return f"## {self.note}"
        parts = []
        if self.raw_amount:
            parts.append(f"{self.raw_amount:g}" if isinstance(self.raw_amount, float) else str(self.raw_amount))
        parts += [o.name for o in (self.unit, self.food) if o is not None]
        if self.note:
            parts.append(f"({self.note})")
        return " ".join(parts)

    def _times(self, factor: Decimal) -> "Ingredient":
        if (amount := self.amount) is None:
            return self
        scaled = replace(self, raw_amount=scale(amount, factor))
        scaled.amount  # raises if the factor made it too large
        return scaled

    def _draft(self, label: str) -> dict:
        if self.is_header:
            if not self.note.strip():
                raise NotEditable(f"{label} hat eine Zwischenüberschrift ohne Text")
            return {"food": self.note, "amount": None, "unit": None, "note": "", "is_header": True}
        if self.food is None:
            raise NotEditable(f"{label} hat eine Zutat ohne Lebensmittel")
        amount = self.amount
        return {"food": self.food.name, "amount": None if amount is None else str(amount),
                "unit": None if self.unit is None else self.unit.name, "note": self.note, "is_header": False}

    def _fields(self) -> dict:
        return {
            "food": None if self.food is None else _ref(self.food),
            "unit": None if self.unit is None else _ref(self.unit),
            "amount": "0" if self.raw_amount is None else str(self.raw_amount),
            "note": self.note,
            "is_header": self.is_header,
            "no_amount": self.raw_amount is None and not self.is_header,
            **({"original_text": self.original_text} if self.original_text else {}),
        }


@dataclass(frozen=True)
class Step:
    name: str
    instruction: str
    time: int
    ingredients: tuple[Ingredient, ...]
    step_recipe: int | None = None  # a recipe embedded Tandoor's own way, which the connector cannot change
    id: int | None = None
    unmanaged: dict[str, Any] = field(default_factory=dict)  # a missing one is left to Tandoor

    @property
    def file(self) -> dict | None:
        """{"id", "name"} of the attached file."""
        return self.unmanaged.get("file")

    @property
    def body(self) -> tuple[str, ...]:
        """The lines of the instruction, without the link line of a copy."""
        lines = text_lines(self.instruction)
        return lines if self.link is None else lines[1:]

    @property
    def own_name(self) -> str:
        """The name without the factor that copy_step appends for a copy."""
        return self.name.removesuffix(_factor_suffix(self.link.factor)) if self.link else self.name

    @property
    def link(self) -> Link | None:
        """Set if the step is a copy of a base recipe."""
        m = _LINK.fullmatch(self.instruction.split("\n", 1)[0].strip())
        if m is None:
            return None
        try:
            factor = parse_factor(m["factor"])
        except ValueError:
            return None
        return Link(m["name"], int(m["id"]), factor) if factor > 0 else None

    def _draft(self, label: str) -> dict:
        return {"name": self.name, "instruction": self.instruction, "time": self.time,
                "ingredients": [i._draft(label) for i in self.ingredients]}

    def _fields(self) -> dict:
        return {"name": self.name, "instruction": self.instruction, "time": self.time,
                "step_recipe": self.step_recipe, **self.unmanaged}

    def _payload(self, order: int, rows: "dict[int, Step]") -> dict:
        before = rows[self.id] if self.id is not None else None
        ingredients = {i.id: i._fields() for i in before.ingredients} if before else {}
        return {**_row(self, order, self._fields(), before and before._fields()),
                "ingredients": [_row(ing, i, ing._fields(), ingredients.get(ing.id))
                                for i, ing in enumerate(self.ingredients)]}


@dataclass(frozen=True)
class Recipe:
    """Steps and ingredients are in their display order."""
    id: int | None  # None, like updated_at and the ids of its rows, for a recipe that comes from a draft
    updated_at: str | None
    name: str
    description: str
    servings: int
    servings_text: str
    working_time: int
    waiting_time: int
    keywords: tuple[Named, ...]
    steps: tuple[Step, ...]

    @property
    def is_base_recipe(self) -> bool:
        return bool(self.base_keywords)

    @property
    def base_keywords(self) -> list[str]:
        """Usually one, but its near-duplicates count as well."""
        return [k.name for k in self.keywords if _is_base_keyword(k.name)]

    @property
    def embeds_recipe(self) -> bool:
        """Has a step with Tandoor's own step_recipe."""
        return any(s.step_recipe for s in self.steps)

    def has_copy_of(self, base_id: int) -> bool:
        return any(link is not None and link.recipe_id == base_id for link in (s.link for s in self.steps))

    def readable(self) -> dict:
        """A read-only view for recipes without a draft form."""
        return {"name": self.name, "servings": self.servings, "keywords": [k.name for k in self.keywords],
                "steps": [{"name": s.name, "instruction": s.instruction,
                           "ingredients": [i.readable() for i in s.ingredients]} for s in self.steps]}

    def literal_draft(self) -> dict:
        """The draft (for Draft(**d)) that keeps every step exactly as it is, copies included: what a restore
        needs. Raises NotEditable."""
        return self._draft({})[0]

    def with_current_names(self, foods: list[Named], units: list[Named], keywords: list[Named]) -> "Recipe":
        """A snapshot with every food, unit and keyword under the name it has now. What was deleted keeps its name."""
        by_id = [{o.id: o for o in objects} for objects in (foods, units, keywords)]

        def now(kind: int, ref: Named | None) -> Named | None:
            return ref and by_id[kind].get(ref.id, ref)

        steps = tuple(replace(s, ingredients=tuple(replace(i, food=now(0, i.food), unit=now(1, i.unit))
                                                   for i in s.ingredients)) for s in self.steps)
        return replace(self, keywords=tuple(now(2, k) for k in self.keywords), steps=steps)

    def restored(self, named: "Recipe") -> "Recipe":
        """This snapshot as a recipe to save: all of it, also what drafts do not carry, but none of its ids, since
        those rows may no longer be the recipe's. `named`: the recipe of its literal_draft, for the name, foods, units
        and keywords as they are to be saved."""
        steps = tuple(
            replace(step, id=None, ingredients=tuple(
                replace(ing, id=None, food=now.food, unit=now.unit)
                for ing, now in zip(step.ingredients, named_step.ingredients, strict=True)))
            for step, named_step in zip(self.steps, named.steps, strict=True))
        return replace(self, id=None, updated_at=None, name=named.name, keywords=named.keywords, steps=steps)

    def create_payload(self) -> dict:
        return {**self._payload({}), "internal": True}

    def update_payload(self, current: "Recipe") -> dict:
        """For a recipe that keep_rows fitted to `current`, the state in Tandoor."""
        return self._payload({s.id: s for s in current.steps})

    def _payload(self, rows: dict[int, Step]) -> dict:
        return {"name": self.name, "description": self.description, "servings": self.servings,
                "servings_text": self.servings_text, "working_time": self.working_time,
                "waiting_time": self.waiting_time, "keywords": [_ref(k) for k in self.keywords],
                "steps": [s._payload(i, rows) for i, s in enumerate(self.steps)]}

    def _draft(self, linked: "dict[int, Recipe | None]") -> tuple[dict, list[str]]:
        """`linked`: link-line recipe id -> that recipe, None if deleted. Empty: follow no links."""
        if not self.steps:
            raise NotEditable("Das Rezept hat keine Schritte")
        others = [k.name for k in self.keywords if not _is_base_keyword(k.name)]
        warnings: list[str] = []
        steps = []
        for index, step in enumerate(self.steps):
            label = f"„{step.name}“" if step.name else f"Schritt {index + 1}"
            if step.step_recipe:
                raise NotEditable(f"{label} bindet ein Rezept direkt ein (step_recipe); das kann der Connector nicht ändern")
            if linked and (link := step.link) is not None:
                target = linked[link.recipe_id]
                if target is not None and target.is_base_recipe:
                    steps.append(_reference(step, link))
                    continue
                state = "gelöscht ist" if target is None else "kein Grundrezept mehr ist"
                warnings.append(f"{label} verweist auf {link.name} (id {link.recipe_id}), das {state} — bleibt ein "
                                f"normaler Schritt")
            steps.append(step._draft(label))
        draft = {
            "name": self.name,
            "description": self.description,
            "servings": self.servings or 1,
            "servings_text": self.servings_text,
            "working_time": self.working_time,
            "waiting_time": self.waiting_time,
            "keywords": others,
            "is_base_recipe": len(others) != len(self.keywords),
            "steps": steps,
        }
        try:
            Draft(**draft)
        except ValidationError as e:
            error = e.errors()[0]
            # Only the checks written in draft.py have German messages.
            reason = (str(error["ctx"]["error"]) if error["type"] == "value_error"
                      else f"ungültiger Wert für {'.'.join(map(str, error['loc']))}")
            raise NotEditable(f"Das Rezept passt nicht in einen Entwurf: {reason}") from None
        return draft, warnings


def _is_base_keyword(name: str) -> bool:
    return normalize(name) == normalize(BASE_KEYWORD)


# --- from Tandoor ----------------------------------------------------------------------------------------------

def _ordered(rows: list[dict] | None) -> list[dict]:
    return sorted(rows or [], key=lambda r: r.get("order") or 0)


def _parse_named(raw: dict | None) -> Named | None:
    return Named(raw.get("id"), raw["name"]) if raw else None


def _parse_ingredient(raw: dict) -> Ingredient:
    is_header = bool(raw.get("is_header"))
    return Ingredient(
        food=_parse_named(raw.get("food")),
        unit=_parse_named(raw.get("unit")),
        raw_amount=None if is_header or raw.get("no_amount") else raw.get("amount") or 0,
        note=raw.get("note") or "",
        is_header=is_header,
        id=raw.get("id"),
        original_text=raw.get("original_text") or "",
    )


def _parse_step(raw: dict) -> Step:
    unmanaged = {name: raw[name] for name in _UNMANAGED if name in raw}
    if file := unmanaged.get("file"):
        unmanaged["file"] = {"id": file["id"], "name": file["name"]}
    return Step(raw.get("name") or "", raw.get("instruction") or "", raw.get("time") or 0,
                tuple(_parse_ingredient(i) for i in _ordered(raw.get("ingredients"))),
                raw.get("step_recipe"), raw.get("id"), unmanaged)


def parse_recipe(raw: dict) -> Recipe:
    """A recipe as Tandoor returns it."""
    return Recipe(
        id=raw["id"],
        updated_at=raw.get("updated_at"),
        name=raw["name"],
        description=raw.get("description") or "",
        servings=raw.get("servings") or 0,
        servings_text=raw.get("servings_text") or "",
        working_time=raw.get("working_time") or 0,
        waiting_time=raw.get("waiting_time") or 0,
        keywords=tuple(_parse_named(k) for k in raw.get("keywords") or []),
        steps=tuple(_parse_step(s) for s in _ordered(raw.get("steps"))),
    )


# --- from a draft ----------------------------------------------------------------------------------------------

def _factor_suffix(factor: Decimal) -> str:
    return "" if factor == 1 else f" ({format_factor(factor)}×)"


def copy_step(step: BaseRecipeStepIn, base: Recipe, current: Current = lambda kind, ref: ref) -> Step:
    """The step a base-recipe reference in a draft stands for. Raises NotCopyable, and whatever `current` raises;
    a copy that is going to be saved needs it."""
    if base.embeds_recipe:
        raise NotCopyable(f"Grundrezept „{base.name}“ bindet selbst ein Rezept ein und kann nicht kopiert werden")

    ingredients: list[Ingredient] = []
    texts = [Link(base.name, base.id, step.factor)._line()]
    for base_step in base.steps:
        heading = f"**{base_step.name}**" if base_step.name else ""
        texts.append("\n".join(t for t in (heading, base_step.instruction.strip()) if t))
        for ing in base_step.ingredients:
            try:
                scaled = ing._times(step.factor)
            except NotEditable as e:
                raise NotCopyable(f"Grundrezept „{base.name}“ kann nicht kopiert werden: {e}") from None
            ingredients.append(Ingredient(ing.food and current("food", ing.food),
                                          ing.unit and current("unit", ing.unit),
                                          scaled.raw_amount, ing.note, ing.is_header))
    return Step(name=(step.name or base.name) + _factor_suffix(step.factor),
                instruction="\n\n".join(t for t in texts if t),
                time=sum(s.time for s in base.steps),
                ingredients=tuple(ingredients))


def _plain_step(step: StepIn, lookup: Lookup) -> Step:
    ingredients = []
    for ing in step.ingredients:
        if ing.is_header:
            ingredients.append(Ingredient(None, None, None, ing.food, is_header=True))
        else:
            ingredients.append(Ingredient(lookup("food", ing.food), lookup("unit", ing.unit) if ing.unit else None,
                                          ing.amount, ing.note))
    return Step(step.name, step.instruction, step.time, tuple(ingredients))


def keyword_names(draft: Draft, target: Recipe | None = None) -> list[str]:
    """All keywords the draft asks for, the one behind is_base_recipe included: in the spelling the recipe to be
    updated already has, if any."""
    base = (target.base_keywords if target else []) or [BASE_KEYWORD]
    return draft.keywords + (base if draft.is_base_recipe else [])


def draft_recipe(draft: Draft, name: str, keywords: list[Named], copies: dict[int, Step], lookup: Lookup) -> Recipe:
    """The recipe a draft describes. `name` and `keywords` as they are to be saved; `copies`: step index ->
    copy_step result for each base-recipe reference."""
    return Recipe(
        id=None, updated_at=None, name=name, description=draft.description, servings=draft.servings,
        servings_text=draft.servings_text, working_time=draft.working_time, waiting_time=draft.waiting_time,
        keywords=tuple(keywords),
        steps=tuple(copies[i] if isinstance(s, BaseRecipeStepIn) else _plain_step(s, lookup)
                    for i, s in enumerate(draft.steps)),
    )


# --- back to a draft -------------------------------------------------------------------------------------------

def _reference(step: Step, link: Link) -> dict:
    """Undo copy_step's naming: drop the " (f×)" suffix, and the name entirely if it is the base recipe's own name
    at copy time (the link line's) — then a renamed base recipe gives the refreshed step its new name."""
    out: dict = {"base_recipe": {"id": link.recipe_id}, "factor": format_factor(link.factor)}
    if step.own_name and step.own_name != link.name:
        out["name"] = step.own_name
    return out


async def editable_draft(recipe: Recipe, client: TandoorClient) -> tuple[dict, list[str]]:
    """(draft for Draft(**d), warnings), for Claude to edit and plan an update with. A copy comes back as a
    base_recipe reference, so saving refreshes it; for that, every linked recipe is fetched once. Raises NotEditable."""
    linked: dict[int, Recipe | None] = {}
    for step in recipe.steps:
        link = step.link
        if link is None or link.recipe_id in linked:
            continue
        try:
            linked[link.recipe_id] = parse_recipe(await client.recipe(link.recipe_id))
        except TandoorNotFound:
            linked[link.recipe_id] = None
    return recipe._draft(linked)
