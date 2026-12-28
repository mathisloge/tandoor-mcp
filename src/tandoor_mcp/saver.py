"""save_recipe: carry out a checked plan. Everything is re-validated before the first write."""

import asyncio
from dataclasses import dataclass, field

from tandoor_mcp.diff import deviations, diff_recipe, is_empty, summarize
from tandoor_mcp.draft import BaseRecipeStepIn
from tandoor_mcp.matching import Abort, Decision, MatchError, Named, Rename, Resolution, Stored
from tandoor_mcp.pairing import keep_rows
from tandoor_mcp.planner import Plan
from tandoor_mcp.recipe import NotCopyable, Recipe, Step, copy_step, draft_recipe, parse_recipe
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
        matched = plan.keywords.refreshed(stored_keywords)
    except MatchError as e:
        raise SaveError(str(e)) from None
    if await client.recipe_name_exists(name, exclude_id=plan.recipe_id):
        raise SaveError(f"Ein Rezept „{name}“ gibt es schon — anders benennen oder abbrechen")
    snapshot_id, warnings = None, list(matched.warnings)
    if plan.kind == "create":
        recipe_id = await _create(plan, name, resolved, matched.keywords, client)
    else:
        recipe_id = plan.recipe_id
        snapshot_id, deviating = await _update(plan, name, resolved, matched.keywords, client, snapshots)
        warnings += deviating
    return SaveResult(recipe_id, f"{public_url.rstrip('/')}/recipe/{recipe_id}", resolved.created_foods,
                      resolved.created_units, warnings, snapshot_id)


async def _create(plan: Plan, name: str, resolved: Resolution, keywords: list[Named], client: TandoorClient) -> int:
    """Returns the id of the new recipe."""
    copies = await _fresh_copies(plan, resolved, client)
    try:
        await resolved.create(client)
        recipe = draft_recipe(plan.draft, name, keywords, copies, resolved.get)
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


async def _read_unchanged(plan: Plan, client: TandoorClient) -> dict:
    """The recipe as it is in Tandoor. SaveError unless that is still the one planned against: then the ids are right,
    and the PATCH can only overwrite what the user saw in the changes."""
    try:
        current_json = await client.recipe(plan.recipe_id)
    except TandoorNotFound:
        raise SaveError(f"„{plan.target.name}“ wurde inzwischen gelöscht — nichts gespeichert") from None
    current = parse_recipe(current_json)
    # updated_at alone misses edits made through Tandoor's ingredient endpoints, which never touch the recipe row.
    if not current.updated_at or current != plan.target:
        raise SaveError(f"„{current.name}“ wurde inzwischen geändert — bitte neu planen")
    return current_json


def _check_saved(intended: Recipe, answer: dict, snapshot_id: str) -> list[str]:
    """A warning if Tandoor, which skips what it does not know without an error, saved something else."""
    try:
        wrong = deviations(intended, parse_recipe(answer))
    except Exception:  # the recipe is saved: whatever is wrong with the answer must not look like a failed save
        wrong = ["die Antwort von Tandoor war nicht lesbar"]
    if not wrong:
        return []
    return [f"Tandoor hat nicht alles so gespeichert wie geplant ({', '.join(wrong)}). Bitte das Rezept prüfen; der "
            f"alte Stand liegt in Snapshot {snapshot_id}, restore_recipe holt ihn zurück."]


async def _update(plan: Plan, name: str, resolved: Resolution, keywords: list[Named], client: TandoorClient,
                  snapshots: SnapshotStore) -> tuple[str, list[str]]:
    """Returns the id of the snapshot taken before, and warnings."""
    current_json = await _read_unchanged(plan, client)
    current = plan.target
    copies = await _fresh_copies(plan, resolved, client)

    def new() -> Recipe:
        return keep_rows(current, draft_recipe(plan.draft, name, keywords, copies, resolved.get), plan.pairs)

    changes = diff_recipe(current, new())
    if is_empty(changes):
        raise SaveError("Keine Änderungen gegenüber dem Stand in Tandoor — nichts gespeichert")
    try:
        snapshot_id = snapshots.write(current_json, plan.kind, plan.id, summarize(changes))
    except OSError as e:
        raise SaveError(f"Snapshot konnte nicht geschrieben werden, nichts geändert: {e}") from None

    try:
        await resolved.create(client)
        await _read_unchanged(plan, client)  # again: until here someone could still have edited it
    except TandoorError as e:
        raise SaveError(f"Speichern in Tandoor fehlgeschlagen: {e}. Das Rezept wurde nicht geändert."
                        f"{_created_note(resolved)}") from None
    except SaveError as e:
        raise SaveError(f"{e}.{_created_note(resolved)}") from None
    intended = new()  # now with the ids of what was created
    try:
        answer = await client.update_recipe(plan.recipe_id, intended.update_payload(current))
    except TandoorError as e:
        raise SaveError(f"Speichern in Tandoor fehlgeschlagen: {e}. Das Rezept kann unvollständig sein. Der alte Stand "
                        f"liegt in Snapshot {snapshot_id}; restore_recipe holt ihn zurück.{_created_note(resolved)}") from None
    return snapshot_id, _check_saved(intended, answer, snapshot_id)
