"""save_plan for update and restore plans: concurrency check, snapshot first, then PATCH."""

import copy

import pytest

from fake_client import FakeClient
from recipe_fixtures import BOLOGNESE, LASAGNE
from tandoor_mcp.draft import Draft
from tandoor_mcp.matching import Rename, Use
from tandoor_mcp.planner import NO_CHANGES, build_plan, build_restore
from tandoor_mcp.recipe import editable_draft, parse_recipe
from tandoor_mcp.saver import SaveError, save_plan
from tandoor_mcp.snapshots import SnapshotStore
from tandoor_mcp.tandoor import TandoorError

URL = "https://cook.example.com"
UNKNOWN_ID = 999_999_999


@pytest.fixture
def client() -> FakeClient:
    c = FakeClient()
    c.add_recipe(copy.deepcopy(BOLOGNESE))
    c.add_recipe(copy.deepcopy(LASAGNE), base=False)
    return c


@pytest.fixture
def store(tmp_path) -> SnapshotStore:
    return SnapshotStore(tmp_path)


async def _plan(client, recipe_id=40, **changes):
    draft, _ = await editable_draft(parse_recipe(await client.recipe(recipe_id)), client)
    return await build_plan(Draft(**{**draft, **changes}), client, recipe_id=recipe_id)


def _updates(client) -> list:
    return [c for c in client.created if c[0] == "update"]


async def test_update_patches_same_id_and_snapshots_old_state(client, store):
    result = await save_plan(await _plan(client, servings=6), {}, client, URL, store)
    assert result.recipe_id == 40 and result.url == f"{URL}/recipe/40"
    assert client.recipes[40]["servings"] == 6
    snapshot = store.load(40, result.snapshot_id)
    assert snapshot["recipe"]["servings"] == 4 and snapshot["kind"] == "update" and snapshot["summary"] == "Portionen"
    assert "internal" not in client.payloads[-1]


async def test_update_refreshes_copy_from_current_base(client, store):
    client.recipes[12]["steps"][0]["ingredients"][0]["amount"] = 600
    plan = await _plan(client)
    assert plan.changes["steps"][0]["status"] == "refreshed"
    await save_plan(plan, {}, client, URL, store)
    assert client.payloads[-1]["steps"][0]["ingredients"][0]["amount"] == "1200"


async def test_changed_since_plan_is_refused_before_snapshot(client, store):
    plan = await _plan(client, servings=6)
    client.recipes[40]["updated_at"] = "2026-11-01T12:00:00+01:00"
    with pytest.raises(SaveError, match="inzwischen geändert"):
        await save_plan(plan, {}, client, URL, store)
    assert store.history(40) == [] and _updates(client) == []


async def test_second_of_two_plans_is_refused(client, store):
    first, second = await _plan(client, servings=6), await _plan(client, servings=8)
    await save_plan(first, {}, client, URL, store)
    with pytest.raises(SaveError, match="inzwischen geändert"):
        await save_plan(second, {}, client, URL, store)
    assert client.recipes[40]["servings"] == 6


async def test_deleted_since_plan_is_refused(client, store):
    plan = await _plan(client, servings=6)
    del client.recipes[40]
    with pytest.raises(SaveError, match="gelöscht"):
        await save_plan(plan, {}, client, URL, store)
    assert store.history(40) == [] and _updates(client) == []


async def test_empty_update_is_refused(client, store):
    with pytest.raises(SaveError, match="Keine Änderungen"):
        await save_plan(await _plan(client), {}, client, URL, store)
    assert store.history(40) == [] and _updates(client) == []


async def test_snapshot_failure_writes_nothing(client, tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory")
    plan = await _plan(client, servings=6, steps=[{"ingredients": [{"food": "Yuzukosho", "amount": 1}]}])
    with pytest.raises(SaveError, match="Snapshot"):
        await save_plan(plan, {}, client, URL, SnapshotStore(blocked))
    assert client.created == []


async def test_patch_failure_names_snapshot(client, store):
    client.fail_update_recipe = True
    with pytest.raises(SaveError, match="restore_recipe") as e:
        await save_plan(await _plan(client, servings=6), {}, client, URL, store)
    [entry] = store.history(40)
    assert entry["snapshot_id"] in str(e.value) and "unvollständig" in str(e.value)


async def test_food_creation_failure_leaves_recipe_untouched(client, store, monkeypatch):
    async def refuse(name, plural):
        raise TandoorError("Tandoor POST /api/food/: HTTP 500")

    monkeypatch.setattr(client, "create_food", refuse)
    plan = await _plan(client, steps=[{"ingredients": [{"food": "Yuzukosho", "amount": 1}]}])
    with pytest.raises(SaveError, match="nicht geändert") as e:
        await save_plan(plan, {}, client, URL, store)
    assert "unvollständig" not in str(e.value) and _updates(client) == []


async def test_rename_to_other_recipes_name_is_refused(client, store):
    plan = await _plan(client, name="Lasagne al forno")
    client.add_recipe({"id": 41, "name": "Lasagne al Forno", "steps": []}, base=False)
    with pytest.raises(SaveError, match="gibt es schon"):
        await save_plan(plan, {}, client, URL, store)


async def test_update_without_snapshot_store_is_a_wiring_error(client):
    with pytest.raises(ValueError):
        await save_plan(await _plan(client, servings=6), {}, client, URL)


async def _restore(client, store, snapshot_id):
    return await build_restore(parse_recipe(store.load(40, snapshot_id)["recipe"]), client, 40)


async def test_restore_writes_snapshot_literally(client, store):
    before = await save_plan(await _plan(client, servings=6), {}, client, URL, store)
    client.recipes[12]["steps"][0]["ingredients"][0]["amount"] = 600  # the base recipe moved on since
    plan = await _restore(client, store, before.snapshot_id)
    assert plan.changes["recipe"] == {"servings": [6, 4]} and plan.changes["steps"] == []
    await save_plan(plan, {}, client, URL, store)
    assert client.recipes[40]["servings"] == 4
    assert client.recipes[40]["steps"][0]["ingredients"][0]["amount"] == "1000"  # old copy, not refreshed


async def test_restore_snapshots_current_state_first(client, store):
    before = await save_plan(await _plan(client, servings=6), {}, client, URL, store)
    restored = await save_plan(await _restore(client, store, before.snapshot_id), {}, client, URL, store)
    history = store.history(40)
    assert [h["snapshot_id"] for h in history] == [restored.snapshot_id, before.snapshot_id]
    assert history[0]["kind"] == "restore" and store.load(40, restored.snapshot_id)["recipe"]["servings"] == 6


async def test_missing_updated_at_is_refused(client, store):
    del client.recipes[40]["updated_at"]
    plan = await _plan(client, servings=6)
    with pytest.raises(SaveError, match="inzwischen geändert"):
        await save_plan(plan, {}, client, URL, store)
    assert store.history(40) == [] and _updates(client) == []


async def test_content_edit_without_updated_at_bump_is_refused(client, store):
    """Tandoor's ingredient editor changes ingredient rows without touching the recipe's updated_at."""
    plan = await _plan(client, servings=6)
    client.recipes[40]["steps"][1]["ingredients"][0]["amount"] = 300
    with pytest.raises(SaveError, match="inzwischen geändert"):
        await save_plan(plan, {}, client, URL, store)
    assert store.history(40) == [] and _updates(client) == []


async def test_amount_that_became_unusable_since_the_plan_counts_as_changed(client, store):
    plan = await _plan(client, servings=6)
    client.recipes[40]["steps"][1]["ingredients"][0]["amount"] = -1
    with pytest.raises(SaveError, match="inzwischen geändert"):
        await save_plan(plan, {}, client, URL, store)


async def test_snapshot_is_the_whole_old_recipe(client, store):
    before = await client.recipe(40)
    result = await save_plan(await _plan(client, servings=6), {}, client, URL, store)
    assert store.load(40, result.snapshot_id)["recipe"] == before


# --- rows are updated in place -----------------------------------------------------------------------------------

def _layered(client) -> dict:
    """Lasagne's plain step as someone set it up in Tandoor: with a file, no ingredients table and no header."""
    step = client.recipes[40]["steps"][1]
    step |= {"file": client.add_file("skizze.pdf"), "show_ingredients_table": False, "show_as_header": False}
    step["ingredients"][0] |= {"original_text": "250 g Platten", "amount": 1 / 3}
    return step


async def test_servings_update_leaves_every_row_as_it_is(client, store):
    _layered(client)
    before = await client.recipe(40)
    plan = await _plan(client, servings=6)
    assert plan.warnings == []
    result = await save_plan(plan, {}, client, URL, store)
    assert (await client.recipe(40))["steps"] == before["steps"] and result.warnings == []
    assert client.recipes[40]["steps"][1]["ingredients"][0]["amount"] == 1 / 3  # not the rounded one a GET shows


def _ids(recipe) -> list[tuple[int, list[int]]]:
    return [(s["id"], [i["id"] for i in s["ingredients"]]) for s in recipe["steps"]]


async def test_edited_rows_keep_their_ids_and_unmanaged_fields(client, store):
    _layered(client)
    before = await client.recipe(40)
    plan = await _plan(client, steps=[
        {"name": "Vorbereiten", "ingredients": [{"food": "Mehl", "amount": 5, "unit": "g"}]},
        {"name": "schichten", "instruction": "Anders schichten.", "time": 5, "ingredients": [
            {"food": "Zwiebel", "amount": 1}, {"food": "Lasagneplatten", "amount": 300, "unit": "g", "note": "dünn"}]},
        {"base_recipe": {"id": 12}, "factor": 3}])
    result = await save_plan(plan, {}, client, URL, store)
    after = await client.recipe(40)
    [(copy_id, [meat]), (layers, [sheets])] = _ids(before)
    [(new, _), (second, [onion, kept]), (third, copied)] = _ids(after)
    assert (second, kept, third, copied) == (layers, sheets, copy_id, [meat])
    assert new not in (copy_id, layers) and onion not in (meat, sheets) and result.warnings == []
    step = after["steps"][1]
    assert (step["file"]["name"], step["show_ingredients_table"], step["show_as_header"]) == ("skizze.pdf", False, False)
    assert step["ingredients"][1] | {"amount": 300.0, "note": "dünn", "original_text": "250 g Platten"} == step["ingredients"][1]
    assert after["steps"][0]["show_ingredients_table"] is True and after["steps"][2]["ingredients"][0]["amount"] == 1500


async def test_ingredient_moved_to_another_step_becomes_a_new_row_there(client, store):
    client.recipes[40]["steps"].append(client._add_row("step", client.recipes[40]["steps"][1], {
        "id": 960, "name": "Backen", "order": 2, "ingredients": []}))
    draft, _ = await editable_draft(parse_recipe(await client.recipe(40)), client)
    draft["steps"][2]["ingredients"] = [draft["steps"][1]["ingredients"].pop()]
    plan = await _plan(client, steps=draft["steps"])
    assert [s["ingredients"] for s in plan.changes["steps"]] == [["− 250 g Lasagneplatten"], ["+ 250 g Lasagneplatten"]]
    assert (await save_plan(plan, {}, client, URL, store)).warnings == []


async def _with_an_update_that(client, store, change, **changes):
    """Saves while Tandoor silently does something else."""
    plan, update = await _plan(client, **changes), client.update_recipe

    async def update_recipe(recipe_id, payload):
        change(payload)
        return await update(recipe_id, payload)

    client.update_recipe = update_recipe
    return await save_plan(plan, {}, client, URL, store)


@pytest.mark.parametrize("change", [
    lambda p: p["steps"][1]["ingredients"][0].update(id=None),
    lambda p: p["steps"][1]["ingredients"][1]["food"].update(id=UNKNOWN_ID),
    lambda p: p["steps"][1]["ingredients"][0].update(amount="251"),
    lambda p: p["steps"][1]["ingredients"][0].update(amount="250.0002"),
    lambda p: p["steps"][1]["ingredients"][0].update(unit=None),
    lambda p: p["steps"][1]["ingredients"][0].update(note="grob"),
    lambda p: p["steps"][1].update(show_as_header=False),
    lambda p: p["steps"][1].update(name="Anders"),
    lambda p: p["steps"][1].update(instruction="Anders."),
    lambda p: p["steps"][1].update(time=99),
], ids=["row dropped", "food ignored", "amount", "slightly different amount", "unit", "note", "unmanaged field", "name",
        "instruction", "time"])
async def test_what_tandoor_saved_differently_is_a_warning_naming_the_snapshot(client, store, change):
    client.recipes[40]["steps"][1]["ingredients"].append(client._add_row(
        "ingredient", client.recipes[40]["steps"][1]["ingredients"][0], {"id": 990, "food": {
            "id": client.food("Mehl").id, "name": "Mehl"}, "order": 1}))
    draft, _ = await editable_draft(parse_recipe(await client.recipe(40)), client)
    draft["steps"][1]["ingredients"][1]["food"] = "mehl"  # near-duplicate: same row, other food
    client.add("food", "mehl")
    result = await _with_an_update_that(client, store, change, steps=draft["steps"])
    [warning] = result.warnings
    assert "Schichten" in warning and result.snapshot_id in warning


async def test_replaced_rows_are_noticed_although_they_look_the_same(client, store):
    def as_new(payload, *path):
        """What Tandoor would make of rows sent without their ids."""
        [step] = [s for s in client.recipes[40]["steps"] if s["name"] == "Schichten"]
        ingredient = {**step["ingredients"][0], "order": 0}
        payload["steps"][1]["ingredients"] = [{k: v for k, v in ingredient.items() if k != "id"}]
        if path:
            payload["steps"][1] = {**{k: v for k, v in step.items() if k != "id"}, "time": 0,
                                   "ingredients": payload["steps"][1]["ingredients"]}

    [warning] = (await _with_an_update_that(client, store, as_new, servings=6)).warnings
    assert "Schichten" in warning
    [warning] = (await _with_an_update_that(client, store, lambda p: as_new(p, "step"), servings=7)).warnings
    assert "Schritte" in warning


async def test_a_third_is_saved_without_a_warning(client, store):
    draft, _ = await editable_draft(parse_recipe(await client.recipe(40)), client)
    draft["steps"][1]["ingredients"] = [{"food": "Lasagneplatten", "amount": "1/3", "unit": "g"},
                                        {"food": "Mehl", "amount": "2/3", "unit": "g"}]
    assert (await save_plan(await _plan(client, steps=draft["steps"]), {}, client, URL, store)).warnings == []


async def test_dropped_step_and_keyword_are_noticed(client, store):
    def drop(payload):
        payload["steps"][0]["id"] = None
        payload["keywords"][0]["id"] = UNKNOWN_ID

    [warning] = (await _with_an_update_that(client, store, drop, servings=6)).warnings
    assert "Schlagwörter" in warning and "Schritte" in warning


async def test_unreadable_answer_after_the_save_is_only_a_warning(client, store):
    async def update_recipe(recipe_id, payload):
        return None

    plan = await _plan(client, servings=6)
    client.update_recipe = update_recipe
    result = await save_plan(plan, {}, client, URL, store)
    assert result.snapshot_id in result.warnings[0]


async def test_edit_while_foods_were_created_is_refused(client, store):
    plan, create = await _plan(client, steps=[{"ingredients": [{"food": "Yuzukosho", "amount": 1}]}]), client.create_food

    async def create_food(name, plural):
        client.recipes[40]["steps"][1]["file"] = client.add_file("neu.pdf")
        return await create(name, plural)

    client.create_food = create_food
    with pytest.raises(SaveError, match="inzwischen geändert.*Bereits angelegt.*Yuzukosho"):
        await save_plan(plan, {}, client, URL, store)
    assert _updates(client) == []


async def test_failed_second_read_says_nothing_was_changed(client, store, monkeypatch):
    plan, create = await _plan(client, steps=[{"ingredients": [{"food": "Yuzukosho", "amount": 1}]}]), client.create_food

    async def unreachable(recipe_id):
        raise TandoorError("Tandoor nicht erreichbar")

    async def create_food(name, plural):
        client.recipe = unreachable
        return await create(name, plural)

    client.create_food = create_food
    with pytest.raises(SaveError, match="nicht geändert.*Yuzukosho"):
        await save_plan(plan, {}, client, URL, store)
    assert _updates(client) == []


async def test_decision_does_not_change_which_step_is_which(client, store):
    """The renamed step pairs by its ingredients. A decision that gives them other names must not undo that, or the
    file would be lost without having been announced."""
    step = _layered(client)
    step["ingredients"] = [client._add_row("ingredient", step["ingredients"][0], {
        "id": 991 + n, "food": {"id": client.food(food).id, "name": food}, "order": n})
        for n, food in enumerate(("Mehl", "Milch"))]
    step["instruction"] = ""
    plan = await _plan(client, steps=[{"name": "Teig", "ingredients": [
        {"food": "Mehl", "amount": "0,3333", "unit": "g"}, {"food": "Milch", "amount": "0,3333", "unit": "g"}]}])
    assert plan.warnings == []
    decisions = {i.key: Use(use=client.food("Zwiebel").id) for i in plan.items if i.kind == "food"}
    result = await save_plan(plan, decisions, client, URL, store)
    [after] = (await client.recipe(40))["steps"]
    assert after["id"] == 950 and after["file"]["name"] == "skizze.pdf" and result.warnings == []


# --- restoring what drafts do not carry --------------------------------------------------------------------------

async def _saved(client, store, **changes) -> str:
    """Update the recipe; returns the id of the snapshot of its state before."""
    return (await save_plan(await _plan(client, **changes), {}, client, URL, store)).snapshot_id


def _without_ids(steps: list[dict]) -> list[dict]:
    """And with an empty value for null, which the connector does not tell apart."""
    return [{**s, "id": 0, "time": s["time"] or 0, "file": s["file"] and s["file"]["id"], "ingredients": [
        {**i, "id": 0, "note": i["note"] or ""} for i in s["ingredients"]]} for s in steps]


async def test_restore_of_a_removed_step_brings_back_its_unmanaged_fields(client, store):
    _layered(client)
    before = await client.recipe(40)
    draft, _ = await editable_draft(parse_recipe(before), client)
    snapshot_id = await _saved(client, store, steps=draft["steps"][:1])
    plan = await _restore(client, store, snapshot_id)
    assert plan.changes["steps"] == [{"step": "Schichten", "status": "added"}] and plan.warnings == []
    assert (await save_plan(plan, {}, client, URL, store)).warnings == []
    after = await client.recipe(40)
    assert _without_ids(after["steps"]) == _without_ids(before["steps"])
    assert after["steps"][0] == before["steps"][0] and after["steps"][1]["id"] != before["steps"][1]["id"]


async def test_restore_onto_existing_rows_shows_and_resets_unmanaged_fields(client, store):
    """As after an update by version 1.0.0, which replaced the rows and lost these fields."""
    step = _layered(client)
    before = await client.recipe(40)
    snapshot_id = store.write(before, "update", "p", "Portionen")
    client.recipes[40]["steps"][1] = client._add_row("step", {}, {**step, "file": None, "show_ingredients_table": True,
                                                                  "show_as_header": True, "ingredients": [
        client._add_row("ingredient", {}, {**step["ingredients"][0], "original_text": None})]})
    rows = _ids(await client.recipe(40))
    plan = await _restore(client, store, snapshot_id)
    assert plan.changes["steps"] == [{"step": "Schichten", "status": "changed", "show_ingredients_table": [True, False],
                                      "show_as_header": [True, False], "file": [None, "skizze.pdf"]}]
    [warning] = plan.warnings
    assert "Importtext von 1 Zutat " in warning
    assert (await save_plan(plan, {}, client, URL, store)).warnings == []
    after = await client.recipe(40)
    assert _ids(after) == rows and after["steps"][1]["file"]["name"] == "skizze.pdf"
    assert after["steps"][1]["show_ingredients_table"] is False and after["steps"][1]["show_as_header"] is False


async def test_restore_takes_a_file_away_again(client, store):
    snapshot_id = await _saved(client, store, servings=6)
    client.recipes[40]["steps"][1]["file"] = client.add_file("neu.pdf")
    plan = await _restore(client, store, snapshot_id)
    assert plan.changes["steps"] == [{"step": "Schichten", "status": "changed", "file": ["neu.pdf", None]}]
    await save_plan(plan, {}, client, URL, store)
    assert (await client.recipe(40))["steps"][1]["file"] is None


async def test_restore_warns_about_a_file_that_is_gone(client, store):
    _layered(client)
    draft, _ = await editable_draft(parse_recipe(await client.recipe(40)), client)
    snapshot_id = await _saved(client, store, steps=draft["steps"][:1])
    client.files.clear()
    plan = await _restore(client, store, snapshot_id)
    [warning] = plan.warnings
    assert "„skizze.pdf“" in warning and "„Schichten“" in warning
    assert (await save_plan(plan, {}, client, URL, store)).warnings == []


async def test_file_deleted_after_the_restore_was_planned_is_noticed(client, store):
    _layered(client)
    draft, _ = await editable_draft(parse_recipe(await client.recipe(40)), client)
    plan = await _restore(client, store, await _saved(client, store, steps=draft["steps"][:1]))
    client.files.clear()
    [warning] = (await save_plan(plan, {}, client, URL, store)).warnings
    assert "Schichten" in warning


async def test_restore_after_a_half_written_update(client, store):
    _layered(client)
    before = await client.recipe(40)
    draft, _ = await editable_draft(parse_recipe(before), client)
    draft["steps"][1]["ingredients"].append({"food": "Mehl", "amount": 1})
    draft["steps"][1]["name"] = "Anders"
    plan, update = await _plan(client, steps=draft["steps"], servings=6), client.update_recipe

    async def incomplete(recipe_id, payload):
        del payload["steps"][1]["ingredients"][1]["unit"]
        return await update(recipe_id, payload)

    client.update_recipe = incomplete
    with pytest.raises(SaveError, match="unvollständig"):
        await save_plan(plan, {}, client, URL, store)
    client.update_recipe = update
    assert (await client.recipe(40))["steps"][1]["name"] == "Anders"
    [entry] = store.history(40)
    await save_plan(await _restore(client, store, entry["snapshot_id"]), {}, client, URL, store)
    assert (await client.recipe(40))["steps"] == before["steps"] and client.recipes[40]["servings"] == 4


async def test_restoring_the_current_state_changes_nothing(client, store):
    _layered(client)
    snapshot_id = store.write(await client.recipe(40), "update", "p", "")
    assert (await _restore(client, store, snapshot_id)).warnings == [NO_CHANGES]


async def _mehl_removed(client, store) -> str:
    """A step with 1 g Mehl was removed; returns the snapshot of the recipe that still had it."""
    client.recipes[40]["keywords"].append({"id": client.add("keyword", "Ofen").id, "name": "Ofen"})
    client.recipes[40]["steps"] = [client._add_row("step", {}, {**client.recipes[40]["steps"][1], "ingredients": [
        client._add_row("ingredient", client.recipes[40]["steps"][1]["ingredients"][0], {
            "id": None, "food": {"id": client.food("Mehl").id, "name": "Mehl"}})]})]
    return await _saved(client, store, keywords=[], steps=[{"name": "Neu", "ingredients": [{"food": "Zwiebel"}]}])


@pytest.mark.parametrize("taken", [False, True], ids=["renamed", "old name taken by another"])
@pytest.mark.parametrize("kind,old", [("food", "Mehl"), ("unit", "g"), ("keyword", "Ofen")])
async def test_restore_finds_what_was_renamed_since(client, store, kind, old, taken):
    snapshot_id = await _mehl_removed(client, store)
    stored = client.add(kind, old)
    client.rename(kind, old, "Umbenannt")
    if taken:
        client.add(kind, old)
    before = {k: list(v) for k, v in client._objects.items()}
    plan = await _restore(client, store, snapshot_id)
    summary = plan.summary()
    assert summary["unsure"] == summary["new"] == summary["new_keywords"] == []
    assert (await save_plan(plan, {}, client, URL, store)).warnings == []
    recipe = await client.recipe(40)
    used = recipe["keywords"] if kind == "keyword" else [recipe["steps"][0]["ingredients"][0][kind]]
    assert (stored.id, "Umbenannt") in [(o["id"], o["name"]) for o in used]
    assert client._objects == before and client.renamed == client.implicitly_created == []


async def test_restore_creates_a_deleted_food_or_uses_another_after_a_decision(client, store):
    snapshot_id = await _mehl_removed(client, store)
    client.rename("food", "Mehl", "Yuzukosho")
    client.recipes[40]["steps"][0]["ingredients"][0]["food"] = {"id": client.food("Zwiebel").id, "name": "Zwiebel"}
    snapshot = parse_recipe(store.load(40, snapshot_id)["recipe"])
    client.remove("food", "Yuzukosho")
    client.add("food", "Mehl")  # created again under the same name
    assert (await build_restore(snapshot, client, 40)).summary()["unsure"] == []
    client.remove("food", "Mehl")
    client.add("food", "Mehle")
    plan = await build_restore(snapshot, client, 40)
    [unsure] = plan.summary()["unsure"]
    assert unsure["input"] == "Mehl"
    await save_plan(plan, {unsure["key"]: Use(use=client.food("Mehle").id)}, client, URL, store)
    assert (await client.recipe(40))["steps"][0]["ingredients"][0]["food"]["name"] == "Mehle"


async def test_restore_keeps_the_spelling_of_the_base_keyword(client, store):
    client.add("keyword", "Grundrezept")
    mine = client.add("keyword", "grundrezept")
    client.recipes[40]["keywords"] = [{"id": mine.id, "name": mine.name}]
    client.recipes[40]["steps"].pop(0)
    snapshot_id = await _saved(client, store, is_base_recipe=False)
    assert client.recipes[40]["keywords"] == []
    await save_plan(await _restore(client, store, snapshot_id), {}, client, URL, store)
    assert [k["id"] for k in client.recipes[40]["keywords"]] == [mine.id]


async def test_restore_creates_a_deleted_keyword_again(client, store):
    snapshot_id = await _mehl_removed(client, store)
    client.remove("keyword", "Ofen")
    plan = await _restore(client, store, snapshot_id)
    assert [k["name"] for k in plan.summary()["new_keywords"]] == ["Ofen"]
    assert (await save_plan(plan, {}, client, URL, store)).warnings == []
    assert {k["name"] for k in client.recipes[40]["keywords"]} == {"Pasta", "Ofen"}


async def test_restore_under_another_name_if_the_old_one_is_taken(client, store):
    snapshot_id = await _saved(client, store, name="Auflauf")
    client.add_recipe({"id": 41, "name": "Lasagne", "steps": []}, base=False)
    plan = await _restore(client, store, snapshot_id)
    await save_plan(plan, {"recipe_name": Rename(rename="Lasagne alt")}, client, URL, store)
    assert client.recipes[40]["name"] == "Lasagne alt"


async def test_restore_brings_back_a_file_renamed_since(client, store):
    _layered(client)
    snapshot_id = store.write(await client.recipe(40), "update", "p", "")
    client.recipes[40]["steps"][1]["file"] = None
    [file_id] = client.files
    client.files[file_id] = "neu.pdf"
    plan = await _restore(client, store, snapshot_id)
    assert plan.changes["steps"] == [{"step": "Schichten", "status": "changed", "file": [None, "neu.pdf"]}]


async def test_restore_lists_foods_units_and_keywords_once(client, store):
    snapshot_id, calls = await _saved(client, store, servings=6), []
    for name in ("foods", "units", "keywords"):
        def counted(name=name, original=getattr(client, name)):
            calls.append(name)
            return original()
        setattr(client, name, counted)
    await _restore(client, store, snapshot_id)
    assert sorted(calls) == ["foods", "keywords", "units"]


async def test_restored_copy_is_changed_not_refreshed(client, store):
    draft, _ = await editable_draft(parse_recipe(await client.recipe(40)), client)
    client.recipes[12]["steps"][0]["ingredients"][0]["amount"] = 600
    snapshot_id = await _saved(client, store, steps=draft["steps"])
    [entry] = (await _restore(client, store, snapshot_id)).changes["steps"]
    assert entry["status"] == "changed" and entry["ingredients"] == ["Hackfleisch: 1200 g → 1000 g"]


# --- a renamed base recipe ------------------------------------------------------------------------------------------

async def test_renamed_base_recipe_is_shown_even_if_the_copy_has_its_own_name(client, store):
    draft, _ = await editable_draft(parse_recipe(await client.recipe(40)), client)
    draft["steps"][0]["name"] = "Sugo"
    await _saved(client, store, steps=draft["steps"])
    client.recipes[12]["name"] = "Ragù"
    plan = await _plan(client)
    assert plan.warnings == [] and plan.changes["steps"] == [
        {"step": "Sugo (2×)", "status": "refreshed", "base_recipe": ["Bolognese", "Ragù"]}]
    await save_plan(plan, {}, client, URL, store)
    assert client.recipes[40]["steps"][0]["instruction"].startswith("→ [Ragù](/recipe/12)")
    assert (await _plan(client)).warnings == [NO_CHANGES]


# --- a file on a step that was rewritten -----------------------------------------------------------------------------

async def test_file_on_a_completely_rewritten_step_is_mentioned(client):
    _layered(client)
    draft, _ = await editable_draft(parse_recipe(await client.recipe(40)), client)
    draft["steps"][1] |= {"instruction": "Salat waschen.", "ingredients": [{"food": "Zwiebel", "amount": 1}]}
    [warning] = (await _plan(client, steps=draft["steps"])).warnings
    assert "„skizze.pdf“" in warning and "„Schichten“" in warning
    draft["steps"][1]["instruction"] = "Lasagne schichten."
    assert (await _plan(client, steps=draft["steps"])).warnings == []
    client.recipes[40]["steps"][1] |= {"instruction": "", "ingredients": []}  # nothing but the file before
    assert (await _plan(client, steps=draft["steps"])).warnings == []


async def test_a_completely_rewritten_step_without_a_file_needs_no_warning(client):
    _layered(client)
    client.recipes[40]["steps"][1]["file"] = None
    draft, _ = await editable_draft(parse_recipe(await client.recipe(40)), client)
    draft["steps"][1] |= {"instruction": "Salat waschen.", "ingredients": [{"food": "Zwiebel", "amount": 1}]}
    assert (await _plan(client, steps=draft["steps"])).warnings == []
