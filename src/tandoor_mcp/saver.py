"""save_recipe: carry out a checked plan. Everything is re-validated before the first write."""

import asyncio
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from tandoor_mcp.diff import diff_recipe, is_empty, summarize
from tandoor_mcp.draft import BaseRecipeStepIn
from tandoor_mcp.expand import ExpansionError, draft_steps, expand_base_step
from tandoor_mcp.matching import Named
from tandoor_mcp.normalize import normalize
from tandoor_mcp.planner import Plan, PlanItem, is_base_recipe, keyword_names, recipe_payload
from tandoor_mcp.snapshots import SnapshotStore
from tandoor_mcp.tandoor import TandoorClient, TandoorError, TandoorNotFound


class _Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Use(_Decision):
    use: int = Field(description="id eines vorhandenen Lebensmittels bzw. einer vorhandenen Einheit")


class Create(_Decision):
    create: Literal[True]


class Rename(_Decision):
    rename: str = Field(min_length=1, description="neuer Name (Rezept) bzw. Name für das neu anzulegende Lebensmittel")


class Abort(_Decision):
    abort: Literal[True]


Decision = Use | Create | Rename | Abort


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


@dataclass
class _Resolution:
    existing: dict[str, Named] = field(default_factory=dict)  # item key -> object to reference
    create: dict[str, tuple[str, str | None]] = field(default_factory=dict)  # item key -> (name, plural)
    recipe_name: str = ""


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


def _plural(plan: Plan, key: str) -> str | None:
    for step in plan.draft.steps:
        for ing in getattr(step, "ingredients", []):
            if f"food:{normalize(ing.food)}" == key and ing.plural:
                return ing.plural
    return None


def _resolve(plan: Plan, decisions: dict[str, Decision], foods: list[Named], units: list[Named]) -> _Resolution:
    pools = {"food": {f.id: f for f in foods}, "unit": {u.id: u for u in units}}
    res = _Resolution(recipe_name=plan.draft.name)
    for item in plan.items:
        d = decisions.get(item.key)
        if item.kind == "recipe_name":
            if not isinstance(d, Rename):
                raise SaveError("Für den Rezeptnamen geht nur rename oder abort")
            res.recipe_name = d.rename
            continue
        if item.kind == "base_recipe":
            if d is not None:
                raise SaveError(f"{item.key}: für Grundrezepte gibt es keine Entscheidung")
            continue
        pool = pools[item.kind]
        if isinstance(d, Use):
            if d.use not in pool:
                raise SaveError(f"{item.input}: id {d.use} gibt es in Tandoor nicht (mehr)")
            res.existing[item.key] = pool[d.use]
        elif isinstance(d, (Create, Rename)):
            name = d.rename if isinstance(d, Rename) else item.input
            res.create[item.key] = (name, _plural(plan, item.key) if item.kind == "food" else None)
        elif item.status == "sure":
            if item.match.id not in pool:
                raise SaveError(f"„{item.match.name}“ gibt es in Tandoor nicht mehr — bitte neu planen")
            res.existing[item.key] = pool[item.match.id]
        else:  # "new" food without a decision: creating it is the default
            res.create[item.key] = (item.input, _plural(plan, item.key))
    return res


async def _fresh_base_steps(plan: Plan, client: TandoorClient) -> dict[int, dict]:
    steps: dict[int, dict] = {}
    for index, step in enumerate(plan.draft.steps):
        if not isinstance(step, BaseRecipeStepIn):
            continue
        planned = plan.base_recipes[index]
        try:
            base = await client.recipe(planned["id"])
        except TandoorNotFound:
            raise SaveError(f"Grundrezept „{planned['name']}“ wurde gelöscht — bitte neu planen") from None
        if not is_base_recipe(base):
            raise SaveError(f"„{base['name']}“ ist kein Grundrezept mehr — bitte neu planen")
        try:
            steps[index] = expand_base_step(step, base, index)
        except ExpansionError as e:
            raise SaveError(str(e)) from None
    return steps


def _ambiguous(names: set[str], foods: list[Named]) -> list[str]:
    """Tandoor resolves a food name by name__iexact OR plural_name__iexact and takes the first hit. Where that
    matches two foods (duplicates like "Tomaten" next to "Tomate"/plural "Tomaten"), the ingredient may land on
    either. They are near-certainly the same food, so this warns instead of refusing to save."""
    warnings = []
    for name in sorted(names):
        key = name.casefold()
        twins = [f for f in foods if key in (f.name.casefold(), (f.plural_name or "").casefold())]
        if len(twins) > 1:
            listed = ", ".join(f"„{f.name}“ (id {f.id})" for f in twins)
            warnings.append(f"„{name}“ passt in Tandoor auf mehrere Lebensmittel: {listed}. Tandoor nimmt eines "
                            f"davon — am besten in Tandoor zusammenführen.")
    return warnings


async def _stored_keywords(names: list[str], client: TandoorClient) -> list[dict]:
    """Keywords in their stored spelling, so "hauptspeise" does not create a second "Hauptspeise"."""
    return [{"name": await client.keyword_name(k) or k} for k in names]


@dataclass
class _Writes:
    """Foods and units created so far, and the objects every ingredient key now refers to."""
    objects: dict[str, Named]
    created: dict[str, list[str]] = field(default_factory=lambda: {"unit": [], "food": []})

    def note(self) -> str:
        done = self.created["unit"] + self.created["food"]
        return f" Bereits angelegt (bleibt bestehen, zählt beim nächsten Versuch als sicher): {', '.join(done)}." if done else ""


async def _create_objects(res: _Resolution, client: TandoorClient, writes: _Writes) -> None:
    """Units before foods before the recipe: the recipe then only references names that exist."""
    for kind in ("unit", "food"):
        for key, (name, plural) in res.create.items():
            if key.startswith(f"{kind}:"):
                obj = await (client.create_unit(name) if kind == "unit" else client.create_food(name, plural))
                writes.objects[key] = obj
                writes.created[kind].append(obj.name)


def _result(recipe_id: int, public_url: str, steps: list[dict], foods: list[Named], res: _Resolution, writes: _Writes,
            snapshot_id: str | None = None) -> SaveResult:
    referenced = {i["food"]["name"] for s in steps for i in s["ingredients"] if i["food"]}
    created_foods = [writes.objects[k] for k in res.create if k.startswith("food:")]
    return SaveResult(recipe_id, f"{public_url.rstrip('/')}/recipe/{recipe_id}", writes.created["food"],
                      writes.created["unit"], _ambiguous(referenced, foods + created_foods), snapshot_id)


async def save_plan(plan: Plan, decisions: dict[str, Decision], client: TandoorClient, public_url: str,
                    snapshots: SnapshotStore | None = None) -> SaveResult:
    """Carry out a plan. Update and restore plans need `snapshots`: the old state is written there first."""
    _check_decisions(plan, decisions)
    if plan.kind != "create" and snapshots is None:
        raise ValueError("update/restore plans need a SnapshotStore")

    # Re-validate against Tandoor as it is now; nothing has been written yet.
    foods, units = await asyncio.gather(client.foods(), client.units())
    res = _resolve(plan, decisions, foods, units)
    if await client.recipe_name_exists(res.recipe_name, exclude_id=plan.recipe_id):
        raise SaveError(f"Ein Rezept „{res.recipe_name}“ gibt es schon — anders benennen oder abbrechen")
    if plan.kind == "create":
        return await _create(plan, res, client, public_url, foods)
    return await _update(plan, res, client, public_url, foods, snapshots)


async def _create(plan: Plan, res: _Resolution, client: TandoorClient, public_url: str,
                  foods: list[Named]) -> SaveResult:
    base_steps = await _fresh_base_steps(plan, client)
    draft = plan.draft
    writes = _Writes(dict(res.existing))
    try:
        await _create_objects(res, client, writes)
        keywords = await _stored_keywords(keyword_names(draft), client)
        steps = draft_steps(draft, base_steps, lambda key: writes.objects[key].name)
        recipe = await client.create_recipe({**recipe_payload(draft, res.recipe_name, keywords, steps), "internal": True})
    except TandoorError as e:
        note = writes.note()
        # Tandoor creates a recipe with its steps without a transaction: a timeout or 5xx can leave part of it.
        try:
            if await client.recipe_name_exists(res.recipe_name):
                note += f" Ein Rezept „{res.recipe_name}“ steht jetzt in Tandoor, eventuell unvollständig — bitte prüfen."
        except TandoorError:
            pass
        raise SaveError(f"Speichern in Tandoor fehlgeschlagen: {e}.{note}") from None
    return _result(recipe["id"], public_url, steps, foods, res, writes)


async def _update(plan: Plan, res: _Resolution, client: TandoorClient, public_url: str, foods: list[Named],
                  snapshots: SnapshotStore) -> SaveResult:
    try:
        current = await client.recipe(plan.recipe_id)
    except TandoorNotFound:
        raise SaveError(f"„{plan.target['name']}“ wurde inzwischen gelöscht — nichts gespeichert") from None
    # updated_at alone misses edits made through Tandoor's ingredient endpoints, which never touch the recipe row;
    # comparing the content as well means the PATCH can only overwrite what the user saw in the diff.
    stamp = plan.target.get("updated_at")
    if not stamp or current.get("updated_at") != stamp or not is_empty(diff_recipe(plan.target, current)):
        raise SaveError(f"„{current['name']}“ wurde inzwischen geändert — bitte neu planen")
    base_steps = await _fresh_base_steps(plan, client)
    draft = plan.draft
    keywords = await _stored_keywords(keyword_names(draft), client)

    planned = {**{k: o.name for k, o in res.existing.items()}, **{k: name for k, (name, _) in res.create.items()}}
    changes = diff_recipe(current, recipe_payload(draft, res.recipe_name, keywords,
                                                  draft_steps(draft, base_steps, planned.__getitem__)))
    if is_empty(changes):
        raise SaveError("Keine Änderungen gegenüber dem Stand in Tandoor — nichts gespeichert")
    try:
        snapshot_id = snapshots.write(current, plan.kind, plan.id, summarize(changes))
    except OSError as e:
        raise SaveError(f"Snapshot konnte nicht geschrieben werden, nichts geändert: {e}") from None

    writes = _Writes(dict(res.existing))
    try:
        await _create_objects(res, client, writes)
    except TandoorError as e:
        raise SaveError(f"Speichern in Tandoor fehlgeschlagen: {e}. Das Rezept wurde nicht geändert.{writes.note()}") from None
    steps = draft_steps(draft, base_steps, lambda key: writes.objects[key].name)
    try:
        await client.update_recipe(plan.recipe_id, recipe_payload(draft, res.recipe_name, keywords, steps))
    except TandoorError as e:
        raise SaveError(f"Speichern in Tandoor fehlgeschlagen: {e}. Das Rezept kann unvollständig sein. Der alte Stand "
                        f"liegt in Snapshot {snapshot_id}; restore_recipe holt ihn zurück.{writes.note()}") from None
    return _result(plan.recipe_id, public_url, steps, foods, res, writes, snapshot_id)
