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
from tandoor_mcp.expand import ExpansionError, draft_steps, expand_base_step, parse_link_line
from tandoor_mcp.matching import MatchResult, Named, match_food, match_unit
from tandoor_mcp.normalize import normalize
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
    base_recipes: dict[int, dict]  # step index -> base recipe JSON as fetched at plan time
    kind: PlanKind = "create"
    recipe_id: int | None = None
    target: dict | None = None  # the recipe to update, as Tandoor returned it at plan time (has "updated_at")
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


def is_base_recipe(recipe: dict) -> bool:
    return any(normalize(k["name"]) == normalize(BASE_KEYWORD) for k in recipe.get("keywords") or [])


async def _resolve_base(step: BaseRecipeStepIn, client: TandoorClient, bases: list[dict] | None) -> tuple[dict | None, str]:
    """(base recipe JSON, error message). `bases` is the list of all base recipes, only needed for name lookups."""
    ref = step.base_recipe
    if ref.id is not None:
        try:
            recipe = await client.recipe(ref.id)
        except TandoorNotFound:
            return None, f"Rezept mit id {ref.id} nicht gefunden"
        if not is_base_recipe(recipe):
            return None, f"„{recipe['name']}“ hat nicht das Schlagwort „{BASE_KEYWORD}“ und ist kein Grundrezept"
        return recipe, ""
    hits = [b for b in bases or [] if normalize(b["name"]) == normalize(ref.name)]
    if len(hits) != 1:
        found = "mehrere Grundrezepte" if hits else "kein Grundrezept"
        return None, f"{found} mit dem Namen „{ref.name}“ gefunden; list_base_recipes zeigt die vorhandenen"
    return hits[0], ""


def recipe_payload(draft: Draft, name: str, keywords: list[dict], steps: list[dict]) -> dict:
    """The recipe fields create_recipe and update_recipe send (create adds "internal")."""
    return {"name": name, "description": draft.description, "servings": draft.servings,
            "servings_text": draft.servings_text, "working_time": draft.working_time,
            "waiting_time": draft.waiting_time, "keywords": keywords, "steps": steps}


def keyword_names(draft: Draft) -> list[str]:
    return draft.keywords + ([BASE_KEYWORD] if draft.is_base_recipe else [])


async def copying_recipes(base_id: int, client: TandoorClient) -> list[dict]:
    """Recipes with a step whose link line points at base_id, i.e. that hold a copy of it."""
    def copies(recipe: dict) -> bool:
        links = (parse_link_line(s.get("instruction") or "") for s in recipe.get("steps") or [])
        return any(link is not None and link.recipe_id == base_id for link in links)

    return [r for r in await client.all_recipes() if r["id"] != base_id and copies(r)]


async def _check_target(plan: Plan, items: dict[str, PlanItem], expanded: dict[int, dict],
                        client: TandoorClient) -> None:
    """Update/restore only: what the recipe as it is now forbids or puts at risk, and the diff against it."""
    target, draft = plan.target, plan.draft
    problems = []
    if any(s.get("step_recipe") for s in target.get("steps") or []):
        problems.append(f"„{target['name']}“ bindet in einem Schritt ein Rezept direkt ein (step_recipe); "
                        f"das kann der Connector nicht ändern")
    if is_base_recipe(target) and (copying := await copying_recipes(target["id"], client)):
        listed = ", ".join(f"{r['name']} (id {r['id']})" for r in copying)
        plan.warnings.append(f"Kopiert in: {listed} — diese Kopien ziehen nicht automatisch nach, sie werden erst "
                             f"beim nächsten Update der jeweiligen Kombination aufgefrischt.")
        if not draft.is_base_recipe:
            problems.append(f"Das Schlagwort „{BASE_KEYWORD}“ kann nicht entfernt werden, solange diese Rezepte es "
                            f"kopieren: {listed}")
    if problems:
        items["recipe"] = PlanItem("recipe", "recipe", target["name"], "error", message="; ".join(problems))
    for step in target.get("steps") or []:
        if step.get("file"):
            plan.warnings.append(f"Schritt „{step.get('name') or '(ohne Namen)'}“ hat einen Dateianhang, der beim "
                                 f"Speichern verloren geht.")

    if any(isinstance(s, BaseRecipeStepIn) and i not in expanded for i, s in enumerate(draft.steps)):
        return  # a base reference is in error; there is nothing sensible to diff

    def name_for(key: str) -> str:
        item = items[key]
        return item.match.name if item.status == "sure" else item.input

    keywords = [{"name": k} for k in keyword_names(draft)]
    steps = draft_steps(draft, expanded, name_for)
    plan.changes = diff_recipe(target, recipe_payload(draft, draft.name, keywords, steps))
    if is_empty(plan.changes):
        plan.warnings.append(NO_CHANGES)


async def build_plan(draft: Draft, client: TandoorClient, recipe_id: int | None = None,
                     kind: PlanKind | None = None) -> Plan:
    """recipe_id given: an update (or, with kind="restore", a restore) of that recipe. TandoorNotFound propagates."""
    target = None
    if recipe_id is not None:
        try:
            target = await client.recipe(recipe_id)
        except TandoorNotFound:
            raise TandoorNotFound(f"Rezept {recipe_id} nicht gefunden") from None
    foods, units, food_aliases, unit_aliases, name_taken, keywords = await asyncio.gather(
        client.foods(), client.units(), client.aliases("FOOD_ALIAS"), client.aliases("UNIT_ALIAS"),
        client.recipe_name_exists(draft.name, exclude_id=recipe_id), client.keywords(),
    )
    items: dict[str, PlanItem] = {}
    base_recipes: dict[int, dict] = {}
    expanded: dict[int, dict] = {}

    if name_taken:
        items["recipe_name"] = PlanItem("recipe_name", "recipe_name", draft.name, "unsure",
                                        message=f"Ein Rezept „{draft.name}“ gibt es schon: anders benennen oder abbrechen")

    bases = None
    if any(isinstance(s, BaseRecipeStepIn) and s.base_recipe.name for s in draft.steps):
        bases = await client.base_recipes()

    for index, step in enumerate(draft.steps):
        if isinstance(step, BaseRecipeStepIn):
            key = f"base:{index}"
            text = str(step.base_recipe.id if step.base_recipe.id is not None else step.base_recipe.name)
            base, error = await _resolve_base(step, client, bases)
            if base is not None:
                try:
                    expanded[index] = expand_base_step(step, base, index)
                except ExpansionError as e:
                    error = str(e)
            if error:
                items[key] = PlanItem(key, "base_recipe", text, "error", message=error)
            else:
                items[key] = PlanItem(key, "base_recipe", text, "sure", Named(base["id"], base["name"]))
                base_recipes[index] = base
            continue
        for ing in step.ingredients:
            if ing.is_header:
                continue
            food_key = f"food:{normalize(ing.food)}"
            if food_key not in items:
                items[food_key] = _item(food_key, "food", ing.food, match_food(ing.food, foods, food_aliases))
            if ing.unit:
                unit_key = f"unit:{normalize(ing.unit)}"
                if unit_key not in items:
                    items[unit_key] = _item(unit_key, "unit", ing.unit, match_unit(ing.unit, units, unit_aliases))

    plan = Plan(secrets.token_urlsafe(8), draft, time.time(), [], base_recipes,
                kind=kind or ("create" if recipe_id is None else "update"), recipe_id=recipe_id, target=target,
                new_keywords=_new_keywords(draft.keywords, keywords))
    if target is not None:
        await _check_target(plan, items, expanded, client)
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
