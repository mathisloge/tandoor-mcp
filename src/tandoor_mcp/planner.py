"""plan_recipe: check a draft against Tandoor without writing anything, and keep the result for save_recipe.

A plan creates a recipe, updates one (recipe_id given) or restores one from a snapshot. Update and restore plans
also carry the diff against the recipe as Tandoor has it now.
"""

import asyncio
import secrets
import time
from dataclasses import dataclass, field
from typing import Callable, Literal

from tandoor_mcp.diff import diff_recipe, is_empty
from tandoor_mcp.draft import BASE_KEYWORD, BaseRecipeStepIn, Draft
from tandoor_mcp.matching import MatchResult, Named, match_food, match_unit
from tandoor_mcp.normalize import normalize
from tandoor_mcp.recipe import (NotCopyable, NotEditable, Recipe, Step, copy_step, draft_recipe, keyword_names,
                                 parse_recipe)
from tandoor_mcp.tandoor import TandoorClient, TandoorNotFound

PLAN_TTL = 3600
NO_CHANGES = "Keine Änderungen gegenüber dem Stand in Tandoor."

PlanKind = Literal["create", "update", "restore"]


@dataclass
class PlanItem:
    key: str  # "food:<normalized>", "unit:<normalized>", "recipe_name", "base:<step index>", "recipe"
    kind: Literal["food", "unit", "recipe_name", "base_recipe", "recipe"]
    input: str
    status: Literal["sure", "unsure", "new", "error"]
    match: Named | None = None
    candidates: list[Named] = field(default_factory=list)
    message: str = ""

    def to_dict(self) -> dict:
        def ref(n: Named) -> dict:
            return {"id": n.id, "name": n.name}

        return {"key": self.key, "kind": self.kind, "input": self.input, "status": self.status,
                "match": ref(self.match) if self.match else None,
                "candidates": [ref(c) for c in self.candidates], "message": self.message}


@dataclass
class Plan:
    id: str
    draft: Draft
    created_at: float
    items: list[PlanItem]
    base_recipes: dict[int, Recipe]  # step index -> base recipe as fetched at plan time
    kind: PlanKind = "create"
    recipe_id: int | None = None
    target: Recipe | None = None  # the recipe to update, as it was in Tandoor at plan time
    changes: dict | None = None
    warnings: list[str] = field(default_factory=list)
    new_keywords: list[dict] = field(default_factory=list)  # {"name", "similar": [existing names]}

    def summary(self) -> dict:
        groups = {"sure": "sure", "unsure": "unsure", "new": "new", "error": "errors"}
        out: dict = {"plan_id": self.id, "kind": self.kind, "sure": [], "unsure": [], "new": [], "errors": [],
                     "warnings": list(self.warnings), "new_keywords": list(self.new_keywords)}
        for item in self.items:
            out[groups[item.status]].append(item.to_dict())
        if self.changes is not None:
            out["changes"] = self.changes
        return out


def item_key(kind: Literal["food", "unit"], name: str) -> str:
    return f"{kind}:{normalize(name)}"


def _item(key: str, kind: str, text: str, result: MatchResult) -> PlanItem:
    return PlanItem(key, kind, text, result.status, result.match, result.candidates)


def _new_keywords(names: list[str], existing: list[Named]) -> list[dict]:
    """Keywords saving would create, each with existing ones it looks like ("Hauptgericht" next to "hauptgerichte"),
    so the user can pick the established spelling instead of starting a near-duplicate."""
    out, seen = [], set()
    for name in names:
        if normalize(name) in seen:
            continue
        seen.add(normalize(name))
        result = match_food(name, existing, {})
        if result.status != "sure":
            out.append({"name": name, "similar": [c.name for c in result.candidates]})
    return out


async def _resolve_base(step: BaseRecipeStepIn, client: TandoorClient, bases: list[Recipe] | None) -> tuple[Recipe | None, str]:
    """(base recipe, error message). `bases` is the list of all base recipes, only needed for name lookups."""
    ref = step.base_recipe
    if ref.id is not None:
        try:
            recipe = parse_recipe(await client.recipe(ref.id))
        except TandoorNotFound:
            return None, f"Rezept mit id {ref.id} nicht gefunden"
        if not recipe.is_base_recipe:
            return None, f"„{recipe.name}“ hat nicht das Schlagwort „{BASE_KEYWORD}“ und ist kein Grundrezept"
        return recipe, ""
    hits = [b for b in bases or [] if normalize(b.name) == normalize(ref.name)]
    if len(hits) != 1:
        found = "mehrere Grundrezepte" if hits else "kein Grundrezept"
        return None, f"{found} mit dem Namen „{ref.name}“ gefunden; list_base_recipes zeigt die vorhandenen"
    return hits[0], ""


async def copying_recipes(base_id: int, client: TandoorClient) -> list[Recipe]:
    recipes = [parse_recipe(r) for r in await client.all_recipes()]
    return [r for r in recipes if r.id != base_id and r.has_copy_of(base_id)]


async def _check_target(plan: Plan, items: dict[str, PlanItem], copies: dict[int, Step],
                        client: TandoorClient) -> None:
    """Update/restore only: what the recipe as it is now forbids or puts at risk, and the diff against it."""
    target, draft = plan.target, plan.draft
    problems = []
    if target.embeds_recipe:
        problems.append(f"„{target.name}“ bindet in einem Schritt ein Rezept direkt ein (step_recipe); "
                        f"das kann der Connector nicht ändern")
    if target.is_base_recipe and (copying := await copying_recipes(target.id, client)):
        listed = ", ".join(f"{r.name} (id {r.id})" for r in copying)
        plan.warnings.append(f"Kopiert in: {listed} — diese Kopien ziehen nicht automatisch nach, sie werden erst "
                             f"beim nächsten Update der jeweiligen Kombination aufgefrischt.")
        if not draft.is_base_recipe:
            problems.append(f"Das Schlagwort „{BASE_KEYWORD}“ kann nicht entfernt werden, solange diese Rezepte es "
                            f"kopieren: {listed}")
    for step in target.steps:
        if step.has_file:
            plan.warnings.append(f"Schritt „{step.name or '(ohne Namen)'}“ hat einen Dateianhang, der beim "
                                 f"Speichern verloren geht.")

    def stored_name(kind: Literal["food", "unit"], name: str) -> str:
        item = items[item_key(kind, name)]
        return item.match.name if item.status == "sure" else item.input

    # With a base reference in error there is nothing sensible to diff.
    if all(i in copies for i, s in enumerate(draft.steps) if isinstance(s, BaseRecipeStepIn)):
        try:
            plan.changes = diff_recipe(target, draft_recipe(draft, draft.name, keyword_names(draft), copies, stored_name))
            if is_empty(plan.changes):
                plan.warnings.append(NO_CHANGES)
        except NotEditable as e:
            problems.append(str(e))
    if problems:
        items["recipe"] = PlanItem("recipe", "recipe", target.name, "error", message="; ".join(problems))


async def build_plan(draft: Draft, client: TandoorClient, recipe_id: int | None = None,
                     kind: PlanKind | None = None) -> Plan:
    """recipe_id given: an update (or, with kind="restore", a restore) of that recipe. TandoorNotFound propagates."""
    target = None
    if recipe_id is not None:
        try:
            target = parse_recipe(await client.recipe(recipe_id))
        except TandoorNotFound:
            raise TandoorNotFound(f"Rezept {recipe_id} nicht gefunden") from None
    foods, units, food_aliases, unit_aliases, name_taken, keywords = await asyncio.gather(
        client.foods(), client.units(), client.aliases("FOOD_ALIAS"), client.aliases("UNIT_ALIAS"),
        client.recipe_name_exists(draft.name, exclude_id=recipe_id), client.keywords(),
    )
    items: dict[str, PlanItem] = {}
    base_recipes: dict[int, Recipe] = {}
    copies: dict[int, Step] = {}

    if name_taken:
        items["recipe_name"] = PlanItem("recipe_name", "recipe_name", draft.name, "unsure",
                                        message=f"Ein Rezept „{draft.name}“ gibt es schon: anders benennen oder abbrechen")

    bases = None
    if any(isinstance(s, BaseRecipeStepIn) and s.base_recipe.name for s in draft.steps):
        bases = [parse_recipe(r) for r in await client.base_recipes()]

    for index, step in enumerate(draft.steps):
        if isinstance(step, BaseRecipeStepIn):
            key = f"base:{index}"
            text = str(step.base_recipe.id if step.base_recipe.id is not None else step.base_recipe.name)
            base, error = await _resolve_base(step, client, bases)
            if base is not None:
                try:
                    copies[index] = copy_step(step, base)
                except NotCopyable as e:
                    error = str(e)
            if error:
                items[key] = PlanItem(key, "base_recipe", text, "error", message=error)
            else:
                items[key] = PlanItem(key, "base_recipe", text, "sure", Named(base.id, base.name))
                base_recipes[index] = base
            continue
        for ing in step.ingredients:
            if ing.is_header:
                continue
            food_key = item_key("food", ing.food)
            if food_key not in items:
                items[food_key] = _item(food_key, "food", ing.food, match_food(ing.food, foods, food_aliases))
            if ing.unit:
                unit_key = item_key("unit", ing.unit)
                if unit_key not in items:
                    items[unit_key] = _item(unit_key, "unit", ing.unit, match_unit(ing.unit, units, unit_aliases))

    plan = Plan(secrets.token_urlsafe(8), draft, time.time(), [], base_recipes,
                kind=kind or ("create" if recipe_id is None else "update"), recipe_id=recipe_id, target=target,
                new_keywords=_new_keywords(draft.keywords, keywords))
    if target is not None:
        await _check_target(plan, items, copies, client)
    plan.items = list(items.values())
    return plan


class PlanStore:
    """Plans live in memory for `ttl` seconds; after a restart Claude simply plans again."""

    def __init__(self, ttl: float = PLAN_TTL, clock: Callable[[], float] = time.monotonic):
        self._ttl = ttl
        self._clock = clock
        self._plans: dict[str, tuple[float, Plan]] = {}

    def put(self, plan: Plan) -> None:
        now = self._clock()
        self._plans = {k: v for k, v in self._plans.items() if now - v[0] <= self._ttl}
        self._plans[plan.id] = (now, plan)

    def get(self, plan_id: str) -> Plan:
        entry = self._plans.get(plan_id)
        if entry is None:
            raise KeyError(f"Plan {plan_id} unbekannt oder abgelaufen: plan_recipe erneut aufrufen")
        if self._clock() - entry[0] > self._ttl:
            del self._plans[plan_id]
            raise KeyError(f"Plan {plan_id} abgelaufen: plan_recipe erneut aufrufen")
        return entry[1]
