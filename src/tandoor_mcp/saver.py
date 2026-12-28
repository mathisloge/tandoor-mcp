"""save_recipe: carry out a checked plan. Everything is re-validated before the first write."""

import asyncio
from dataclasses import dataclass, field

from tandoor_mcp.diff import diff_recipe, is_empty, summarize
from tandoor_mcp.draft import BaseRecipeStepIn
from tandoor_mcp.matching import (Abort, Decision, KeywordMatches, MatchError, Rename, Resolution, Stored,
                                   match_keywords)
from tandoor_mcp.planner import Plan
from tandoor_mcp.recipe import (NotCopyable, NotEditable, Recipe, Step, copy_step, draft_recipe, keyword_names,
                                 parse_recipe)
from tandoor_mcp.snapshots import SnapshotStore
from tandoor_mcp.tandoor import TandoorClient, TandoorError, TandoorNotFound


class SaveError(Exception):
    """Message is German and meant for Claude to relay."""


@dataclass
class SaveResult:
    recipe_id: int
    url: str
    created_foods: list[str] = field(default_factory=list)
    created_units: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    snapshot_id: str | None = None  # update/restore: where the state before the write was saved


def _check_decisions(plan: Plan, decisions: dict[str, Decision]) -> None:
    if errors := [i for i in plan.items if i.status == "error"]:
        raise SaveError("Der Plan enthält Fehler: " + "; ".join(f"{i.input}: {i.message}" for i in errors))
    keys = {i.key for i in plan.items}
    if unknown := sorted(set(decisions) - keys):
        raise SaveError(f"Unbekannte Schlüssel in decisions: {', '.join(unknown)}")
    if any(isinstance(d, Abort) for d in decisions.values()):
        raise SaveError("Speichern abgebrochen, nichts wurde angelegt")
    if missing := [i for i in plan.items if i.status == "unsure" and i.key not in decisions]:
        raise SaveError("Für diese unsicheren Punkte fehlt eine Entscheidung: "
                        + ", ".join(f"{i.input} ({i.key})" for i in missing))


def _recipe_name(plan: Plan, decisions: dict[str, Decision]) -> str:
    name = plan.draft.name
    for item in plan.items:
        d = decisions.get(item.key)
        if item.kind == "recipe_name":
            if not isinstance(d, Rename):
                raise SaveError("Für den Rezeptnamen geht nur rename oder abort")
            name = d.rename
        elif item.kind == "base_recipe" and d is not None:
            raise SaveError(f"{item.key}: für Grundrezepte gibt es keine Entscheidung")
    return name


async def _fresh_copies(plan: Plan, resolved: Resolution, client: TandoorClient) -> dict[int, Step]:
    copies: dict[int, Step] = {}
    for index, step in enumerate(plan.draft.steps):
        if not isinstance(step, BaseRecipeStepIn):
            continue
        planned = plan.base_recipes[index]
        try:
            base = parse_recipe(await client.recipe(planned.id))
        except TandoorNotFound:
            raise SaveError(f"Grundrezept „{planned.name}“ wurde gelöscht — bitte neu planen") from None
        if not base.is_base_recipe:
            raise SaveError(f"„{base.name}“ ist kein Grundrezept mehr — bitte neu planen")
        try:
            copies[index] = copy_step(step, base, resolved.current)
        except (NotCopyable, MatchError) as e:
            raise SaveError(str(e)) from None
    return copies


def _created_note(resolved: Resolution) -> str:
    done = resolved.created_units + resolved.created_foods
    return f" Bereits angelegt (bleibt bestehen, zählt beim nächsten Versuch als sicher): {', '.join(done)}." if done else ""


async def save_plan(plan: Plan, decisions: dict[str, Decision], client: TandoorClient, public_url: str,
                    snapshots: SnapshotStore | None = None) -> SaveResult:
    """Carry out a plan. Update and restore plans need `snapshots`: the old state is written there first."""
    _check_decisions(plan, decisions)
    if plan.kind != "create" and snapshots is None:
        raise ValueError("update/restore plans need a SnapshotStore")

    # Re-validate against Tandoor as it is now; nothing has been written yet.
    foods, units, stored_keywords = await asyncio.gather(client.foods(), client.units(), client.keywords())
    name = _recipe_name(plan, decisions)
    try:
        resolved = plan.matches.resolve(decisions, Stored(foods, units))
    except MatchError as e:
        raise SaveError(str(e)) from None
    keywords = match_keywords(keyword_names(plan.draft, plan.target), stored_keywords)
    if await client.recipe_name_exists(name, exclude_id=plan.recipe_id):
        raise SaveError(f"Ein Rezept „{name}“ gibt es schon — anders benennen oder abbrechen")
    if plan.kind == "create":
        recipe_id, snapshot_id = await _create(plan, name, resolved, keywords, client), None
    else:
        recipe_id = plan.recipe_id
        snapshot_id = await _update(plan, name, resolved, keywords, client, snapshots)
    return SaveResult(recipe_id, f"{public_url.rstrip('/')}/recipe/{recipe_id}", resolved.created_foods,
                      resolved.created_units, keywords.warnings, snapshot_id)


async def _create(plan: Plan, name: str, resolved: Resolution, keywords: KeywordMatches, client: TandoorClient) -> int:
    """Returns the id of the new recipe."""
    copies = await _fresh_copies(plan, resolved, client)
    try:
        await resolved.create(client)
        recipe = draft_recipe(plan.draft, name, keywords.keywords, copies, resolved.get)
        return parse_recipe(await client.create_recipe(recipe.create_payload())).id
    except TandoorError as e:
        note = _created_note(resolved)
        # Tandoor creates a recipe with its steps without a transaction: a timeout or 5xx can leave part of it.
        try:
            if await client.recipe_name_exists(name):
                note += f" Ein Rezept „{name}“ steht jetzt in Tandoor, eventuell unvollständig — bitte prüfen."
        except TandoorError:
            pass
        raise SaveError(f"Speichern in Tandoor fehlgeschlagen: {e}.{note}") from None


def _differ(planned: Recipe, current: Recipe) -> bool:
    try:
        return not is_empty(diff_recipe(planned, current))
    except NotEditable:  # the plan's side was fine, or there would be no plan to save
        return True


async def _update(plan: Plan, name: str, resolved: Resolution, keywords: KeywordMatches, client: TandoorClient,
                  snapshots: SnapshotStore) -> str:
    """Returns the id of the snapshot taken before."""
    try:
        current_json = await client.recipe(plan.recipe_id)
    except TandoorNotFound:
        raise SaveError(f"„{plan.target.name}“ wurde inzwischen gelöscht — nichts gespeichert") from None
    current = parse_recipe(current_json)
    # updated_at alone misses edits made through Tandoor's ingredient endpoints, which never touch the recipe row;
    # comparing the content as well means the PATCH can only overwrite what the user saw in the diff.
    stamp = plan.target.updated_at
    if not stamp or current.updated_at != stamp or _differ(plan.target, current):
        raise SaveError(f"„{current.name}“ wurde inzwischen geändert — bitte neu planen")
    copies = await _fresh_copies(plan, resolved, client)

    changes = diff_recipe(current, draft_recipe(plan.draft, name, keywords.keywords, copies, resolved.get))
    if is_empty(changes):
        raise SaveError("Keine Änderungen gegenüber dem Stand in Tandoor — nichts gespeichert")
    try:
        snapshot_id = snapshots.write(current_json, plan.kind, plan.id, summarize(changes))
    except OSError as e:
        raise SaveError(f"Snapshot konnte nicht geschrieben werden, nichts geändert: {e}") from None

    try:
        await resolved.create(client)
    except TandoorError as e:
        raise SaveError(f"Speichern in Tandoor fehlgeschlagen: {e}. Das Rezept wurde nicht geändert."
                        f"{_created_note(resolved)}") from None
    recipe = draft_recipe(plan.draft, name, keywords.keywords, copies, resolved.get)
    try:
        await client.update_recipe(plan.recipe_id, recipe.update_payload())
    except TandoorError as e:
        raise SaveError(f"Speichern in Tandoor fehlgeschlagen: {e}. Das Rezept kann unvollständig sein. Der alte Stand "
                        f"liegt in Snapshot {snapshot_id}; restore_recipe holt ihn zurück.{_created_note(resolved)}") from None
    return snapshot_id
