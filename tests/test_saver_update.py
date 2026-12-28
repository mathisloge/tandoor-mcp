"""save_plan for update and restore plans: concurrency check, snapshot first, then PATCH."""

import copy

import pytest

from fake_client import FakeClient
from recipe_fixtures import BOLOGNESE, LASAGNE
from tandoor_mcp.draft import Draft
from tandoor_mcp.planner import build_plan
from tandoor_mcp.recipe import editable_draft, parse_recipe
from tandoor_mcp.saver import SaveError, save_plan
from tandoor_mcp.snapshots import SnapshotStore

URL = "https://cook.example.com"


@pytest.fixture
def client() -> FakeClient:
    c = FakeClient()
    c.add_recipe(copy.deepcopy(BOLOGNESE))
    c.add_recipe(copy.deepcopy(LASAGNE), base=False)
    c.add_food("Lasagneplatten")  # without it, the fixture's "Lasagneplatte(n)" makes it an unsure match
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
        from tandoor_mcp.tandoor import TandoorError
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
    snapshot = store.load(40, snapshot_id)
    draft = parse_recipe(snapshot["recipe"]).literal_draft()
    return await build_plan(Draft(**draft), client, recipe_id=40, kind="restore")


async def test_restore_writes_snapshot_literally(client, store):
    before = await save_plan(await _plan(client, servings=6), {}, client, URL, store)
    client.recipes[12]["steps"][0]["ingredients"][0]["amount"] = 600  # the base recipe moved on since
    plan = await _restore(client, store, before.snapshot_id)
    assert plan.changes["recipe"] == {"servings": [6, 4]} and plan.changes["steps"] == []
    await save_plan(plan, {}, client, URL, store)
    assert client.recipes[40]["servings"] == 4
    assert client.payloads[-1]["steps"][0]["ingredients"][0]["amount"] == "1000"  # old copy, not refreshed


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
    before = copy.deepcopy(client.recipes[40])
    result = await save_plan(await _plan(client, servings=6), {}, client, URL, store)
    assert store.load(40, result.snapshot_id)["recipe"] == before
