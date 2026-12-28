"""plan_recipe: check a draft against Tandoor without writing anything, and keep the result for save_recipe.

A plan creates a recipe, updates one (recipe_id given) or restores one from a snapshot. Update and restore plans
also carry the diff against the recipe as Tandoor has it now.
"""

import asyncio
import secrets
import time
from dataclasses import dataclass, field, replace
from typing import Callable, Literal

from tandoor_mcp.diff import diff_recipe, is_empty, removed_steps
from tandoor_mcp.draft import BASE_KEYWORD, BaseRecipeStepIn, Draft
from tandoor_mcp.matching import DraftMatches, KeywordMatches, Named, PlanItem, Stored, match_keywords
from tandoor_mcp.normalize import normalize
from tandoor_mcp.pairing import Pairs, keep_rows, pair_steps, rewritten_steps
from tandoor_mcp.recipe import (Lookup, NotCopyable, NotEditable, Recipe, Step, copy_step, draft_recipe,
                                 keyword_names, parse_recipe)
from tandoor_mcp.tandoor import TandoorClient, TandoorNotFound

PLAN_TTL = 3600
NO_CHANGES = "Keine Änderungen gegenüber dem Stand in Tandoor."

PlanKind = Literal["create", "update", "restore"]


@dataclass
class Plan:
    id: str
    draft: Draft
    matches: DraftMatches  # the draft's foods and units
    keywords: KeywordMatches
    created_at: float
    items: list[PlanItem]
    base_recipes: dict[int, Recipe]  # step index -> base recipe as fetched at plan time
    kind: PlanKind = "create"
    recipe_id: int | None = None
    target: Recipe | None = None  # the recipe to update, as it was in Tandoor at plan time
    snapshot: Recipe | None = None  # what a restore brings back; the draft lacks its unmanaged fields
    pairs: Pairs = field(default_factory=dict)  # which steps of the draft are which of the target
    changes: dict | None = None
    warnings: list[str] = field(default_factory=list)

    def recipe(self, name: str, keywords: list[Named], copies: dict[int, Step], lookup: Lookup) -> Recipe:
        """The recipe to save. Arguments as for draft_recipe."""
        recipe = draft_recipe(self.draft, name, keywords, copies, lookup)
        return recipe if self.snapshot is None else self.snapshot.restored(recipe)

    def summary(self) -> dict:
        groups = {"sure": "sure", "unsure": "unsure", "new": "new", "error": "errors"}
        out: dict = {"plan_id": self.id, "kind": self.kind, "sure": [], "unsure": [], "new": [], "errors": [],
                     "warnings": list(self.warnings), "new_keywords": list(self.keywords.new)}
        for item in self.items:
            out[groups[item.status]].append(item.to_dict())
        if self.changes is not None:
            out["changes"] = self.changes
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


async def _check_target(plan: Plan, copies: dict[int, Step], client: TandoorClient) -> None:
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

    # With a base reference in error there is nothing sensible to diff.
    if all(i in copies for i, s in enumerate(draft.steps) if isinstance(s, BaseRecipeStepIn)):
        new = plan.recipe(draft.name, plan.keywords.keywords, copies, plan.matches.planned)
        try:
            plan.pairs = pair_steps(target, new)
            new = keep_rows(target, new, plan.pairs)
            plan.changes = diff_recipe(target, new, copies)
        except NotEditable as e:
            problems.append(str(e))
        else:
            if is_empty(plan.changes):
                plan.warnings.append(NO_CHANGES)
            plan.warnings += [f"„{label}“ wird entfernt; der Dateianhang „{step.file['name']}“ geht dabei verloren."
                              for label, step in removed_steps(target, new) if step.file]
            if plan.snapshot is None:
                plan.warnings += [f"Der Dateianhang „{step.file['name']}“ bleibt an „{step.name or 'Schritt ohne Namen'}“, "
                                  f"obwohl sich der Schritt stark ändert; bitte prüfen, ob er noch passt."
                                  for step in rewritten_steps(target, new) if step.file]
            elif lost := _lost_texts(plan.snapshot, new):
                plan.warnings.append(f"Der Importtext von {lost} Zutat{'en' if lost > 1 else ''} "
                                     f"(original_text) lässt sich nicht zurückholen.")
    if problems:
        plan.items.append(PlanItem("recipe", "recipe", target.name, "error", message="; ".join(problems)))


def _lost_texts(snapshot: Recipe, new: Recipe) -> int:
    """Tandoor takes original_text for new ingredients only, so one that is still there keeps what it has."""
    return sum(bool(was.original_text) and was.original_text != ing.original_text
               for before, step in zip(snapshot.steps, new.steps)
               for was, ing in zip(before.ingredients, step.ingredients))


@dataclass
class _Listings:
    stored: Stored
    keywords: list[Named]


async def _listings(client: TandoorClient) -> _Listings:
    foods, units, food_aliases, unit_aliases, keywords = await asyncio.gather(
        client.foods(), client.units(), client.aliases("FOOD_ALIAS"), client.aliases("UNIT_ALIAS"), client.keywords())
    return _Listings(Stored(foods, units, food_aliases, unit_aliases), keywords)


async def build_restore(snapshot: Recipe, client: TandoorClient, recipe_id: int) -> Plan:
    """Bring a recipe back to a snapshot. NotEditable if the snapshot has no draft form, TandoorNotFound if the recipe
    is gone."""
    listings = await _listings(client)
    snapshot = snapshot.with_current_names(listings.stored.foods, listings.stored.units, listings.keywords)
    draft = Draft(**snapshot.literal_draft())
    steps, warnings = [], []
    for step in snapshot.steps:
        if step.file:
            try:
                file = await client.file(step.file["id"])
                step = replace(step, unmanaged={**step.unmanaged, "file": {"id": file["id"], "name": file["name"]}})
            except TandoorNotFound:
                warnings.append(f"Der Dateianhang „{step.file['name']}“ von „{step.name or 'Schritt ohne Namen'}“ ist in "
                                f"Tandoor gelöscht und lässt sich nicht zurückholen.")
                step = replace(step, unmanaged={k: v for k, v in step.unmanaged.items() if k != "file"})
        steps.append(step)
    plan = await _build(draft, client, recipe_id, replace(snapshot, steps=tuple(steps)), listings)
    plan.warnings += warnings
    return plan


async def build_plan(draft: Draft, client: TandoorClient, recipe_id: int | None = None) -> Plan:
    """recipe_id given: an update of that recipe. TandoorNotFound if it is gone."""
    return await _build(draft, client, recipe_id, None, await _listings(client))


async def _build(draft: Draft, client: TandoorClient, recipe_id: int | None, snapshot: Recipe | None,
                 listings: _Listings) -> Plan:
    target = None
    if recipe_id is not None:
        try:
            target = parse_recipe(await client.recipe(recipe_id))
        except TandoorNotFound:
            raise TandoorNotFound(f"Rezept {recipe_id} nicht gefunden") from None
    name_taken = await client.recipe_name_exists(draft.name, exclude_id=recipe_id)
    matches = DraftMatches(draft, listings.stored)
    names = keyword_names(draft, target) if snapshot is None else [k.name for k in snapshot.keywords]
    keywords = match_keywords(names, listings.keywords)
    items: list[PlanItem] = []
    base_recipes: dict[int, Recipe] = {}
    copies: dict[int, Step] = {}

    if name_taken:
        items.append(PlanItem("recipe_name", "recipe_name", draft.name, "unsure",
                              message=f"Ein Rezept „{draft.name}“ gibt es schon: anders benennen oder abbrechen"))

    bases = None
    if any(isinstance(s, BaseRecipeStepIn) and s.base_recipe.name for s in draft.steps):
        bases = [parse_recipe(r) for r in await client.base_recipes()]

    for index, step in enumerate(draft.steps):
        if not isinstance(step, BaseRecipeStepIn):
            continue
        key = f"base:{index}"
        text = str(step.base_recipe.id if step.base_recipe.id is not None else step.base_recipe.name)
        base, error = await _resolve_base(step, client, bases)
        if base is not None:
            try:
                copies[index] = copy_step(step, base)
            except NotCopyable as e:
                error = str(e)
        if error:
            items.append(PlanItem(key, "base_recipe", text, "error", message=error))
        else:
            items.append(PlanItem(key, "base_recipe", text, "sure", Named(base.id, base.name)))
            base_recipes[index] = base

    kind = "create" if recipe_id is None else "update" if snapshot is None else "restore"
    plan = Plan(secrets.token_urlsafe(8), draft, matches, keywords, time.time(), items + matches.items, base_recipes,
                kind=kind, recipe_id=recipe_id, target=target, snapshot=snapshot, warnings=list(keywords.warnings))
    if target is not None:
        await _check_target(plan, copies, client)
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
