import copy

import pytest

from fake_client import FakeClient
from recipe_fixtures import BOLOGNESE, LASAGNE
from tandoor_mcp.draft import Draft
from tandoor_mcp.matching import Named
from tandoor_mcp.planner import PlanStore, build_plan
from tandoor_mcp.recipe import editable_draft, parse_recipe
from tandoor_mcp.tandoor import TandoorError


def _draft(steps, **kw) -> Draft:
    return Draft(name=kw.pop("name", "Testlasagne"), servings=4, steps=steps, **kw)


def _ing(food, amount=None, unit=None, **kw):
    return {"food": food, "amount": amount, "unit": unit, **kw}


@pytest.fixture
def client() -> FakeClient:
    c = FakeClient()
    c.add_recipe(BOLOGNESE)
    return c


async def test_all_known_is_all_sure(client):
    plan = await build_plan(_draft([{"ingredients": [_ing("Zwiebel", 1, "Stk"), _ing("Milch", 200, "ml")]}]), client)
    s = plan.summary()
    assert s["unsure"] == [] and s["new"] == [] and s["errors"] == []
    assert {i["input"] for i in s["sure"]} == {"Zwiebel", "Stk", "Milch", "ml"}


async def test_duplicate_food_across_steps_is_one_item(client):
    plan = await build_plan(_draft([{"ingredients": [_ing("Yuzukosho", 1)]}, {"ingredients": [_ing("yuzukosho", 2)]}]), client)
    new = [i for i in plan.items if i.status == "new"]
    assert [(i.kind, i.key) for i in new] == [("food", "food:yuzukosho")]


async def test_unit_none_creates_no_item(client):
    plan = await build_plan(_draft([{"ingredients": [_ing("Salz")]}]), client)
    assert [i.kind for i in plan.items] == ["food"]


async def test_header_creates_no_item(client):
    plan = await build_plan(_draft([{"ingredients": [_ing("Für die Soße", is_header=True)]}]), client)
    assert plan.items == []


async def test_existing_recipe_name_is_unsure(client):
    plan = await build_plan(_draft([{"name": "x"}], name="bolognese"), client)
    item = next(i for i in plan.items if i.kind == "recipe_name")
    assert item.status == "unsure" and item.key == "recipe_name" and "bolognese" in item.message


async def test_base_ref_by_id_ok(client):
    plan = await build_plan(_draft([{"base_recipe": {"id": 12}, "factor": 2}]), client)
    item = next(i for i in plan.items if i.kind == "base_recipe")
    assert item.status == "sure" and item.key == "base:0" and item.match == Named(12, "Bolognese")
    assert plan.base_recipes[0].id == 12


async def test_base_ref_by_name_resolves(client):
    plan = await build_plan(_draft([{"name": "x"}, {"base_recipe": {"name": "BOLOGNESE"}}]), client)
    item = next(i for i in plan.items if i.kind == "base_recipe")
    assert item.status == "sure" and item.key == "base:1" and item.match.id == 12


async def test_base_ref_without_keyword_is_error(client):
    client.add_recipe({**BOLOGNESE, "id": 13, "name": "Lasagne alt"}, base=False)
    plan = await build_plan(_draft([{"base_recipe": {"id": 13}}]), client)
    item = next(i for i in plan.items if i.kind == "base_recipe")
    assert item.status == "error" and "Grundrezept" in item.message


async def test_base_ref_by_unknown_id_is_error(client):
    plan = await build_plan(_draft([{"base_recipe": {"id": 999}}]), client)
    assert next(i for i in plan.items if i.kind == "base_recipe").status == "error"


async def test_base_ref_by_unknown_name_is_error(client):
    plan = await build_plan(_draft([{"base_recipe": {"name": "Pesto Rosso"}}]), client)
    assert next(i for i in plan.items if i.kind == "base_recipe").status == "error"


async def test_base_recipe_that_cannot_be_copied_is_an_error_item(client):
    client.add_recipe({**BOLOGNESE, "id": 14, "name": "Verschachtelt",
                       "steps": [{**BOLOGNESE["steps"][0], "step_recipe": 12}]})
    plan = await build_plan(_draft([{"base_recipe": {"id": 14}}]), client)
    item = next(i for i in plan.items if i.kind == "base_recipe")
    assert item.status == "error" and "Verschachtelt" in item.message


async def test_base_recipe_with_an_unusable_amount_is_an_error_item(client):
    client.recipes[12]["steps"][0]["ingredients"][0]["amount"] = -1
    [error] = (await build_plan(_draft([{"base_recipe": {"id": 12}}]), client)).summary()["errors"]
    assert error["key"] == "base:0" and "Hackfleisch" in error["message"]


async def test_base_recipe_ingredients_are_not_matched(client):
    client.remove("food", "Hackfleisch")  # would be "new" if the planner matched copied ingredients
    plan = await build_plan(_draft([{"base_recipe": {"id": 12}}]), client)
    assert [i.kind for i in plan.items] == ["base_recipe"]


async def test_plan_writes_nothing(client):
    await build_plan(_draft([{"ingredients": [_ing("Yuzukosho", 1, "Handvoll")]}, {"base_recipe": {"id": 12}}]), client)
    assert client.created == []


def test_grundrezept_keyword_means_base_recipe():
    d = Draft(name="Béchamel", keywords=["grundrezept", "Soße"], steps=[{"name": "x"}])
    assert d.is_base_recipe and d.keywords == ["Soße"]
    with pytest.raises(ValueError):
        Draft(name="Béchamel", keywords=["Grundrezept"], steps=[{"base_recipe": {"id": 1}}])


async def test_summary_shape(client):
    plan = await build_plan(_draft([{"ingredients": [_ing("Zwiebel", 1), _ing("frische Zwiebel", 1), _ing("Yuzukosho", 1)]},
                                    {"base_recipe": {"id": 999}}]), client)
    s = plan.summary()
    assert s["plan_id"] == plan.id
    assert set(s) == {"plan_id", "kind", "sure", "unsure", "new", "errors", "warnings", "new_keywords"}
    unsure = s["unsure"][0]
    assert unsure["key"] == "food:frische zwiebel" and unsure["kind"] == "food"
    assert {"id", "name"} <= set(unsure["candidates"][0])
    assert s["sure"][0]["match"] == {"id": client.food("Zwiebel").id, "name": "Zwiebel"}
    assert [i["input"] for i in s["new"]] == ["Yuzukosho"]
    assert len(s["errors"]) == 1 and s["errors"][0]["message"]


def test_store_roundtrip_and_expiry():
    now = [0.0]
    store = PlanStore(ttl=3600, clock=lambda: now[0])
    plan = type("P", (), {"id": "abc"})()
    store.put(plan)
    now[0] = 3599
    assert store.get("abc") is plan
    now[0] = 3601
    with pytest.raises(KeyError, match="abgelaufen"):
        store.get("abc")


def test_store_unknown_id():
    with pytest.raises(KeyError, match="unbekannt"):
        PlanStore().get("nope")


async def test_tandoor_failure_is_not_reported_as_missing_recipe(client):
    async def broken(recipe_id):
        raise TandoorError("Tandoor GET /api/recipe/12/: HTTP 401: Invalid token")

    client.recipe = broken
    with pytest.raises(TandoorError, match="401"):
        await build_plan(_draft([{"base_recipe": {"id": 12}}]), client)


async def test_new_unit_is_unsure_without_candidates(client):
    plan = await build_plan(_draft([{"ingredients": [_ing("Zwiebel", 1, "Messerspitze")]}]), client)
    unit = next(i for i in plan.items if i.kind == "unit")
    assert unit.status == "unsure" and unit.key == "unit:messerspitze"


# --- update and restore plans ----------------------------------------------------------------------------------

def _lasagne(client):
    return client.add_recipe(copy.deepcopy(LASAGNE), base=False)


async def _update_plan(client, recipe_id, **changes):
    draft, _ = await editable_draft(parse_recipe(await client.recipe(recipe_id)), client)
    return await build_plan(Draft(**{**draft, **changes}), client, recipe_id=recipe_id)


async def test_update_plan_ignores_own_name(client):
    _lasagne(client)
    plan = await _update_plan(client, 40)
    assert "recipe_name" not in {i.key for i in plan.items}
    assert plan.kind == "update" and plan.recipe_id == 40 and plan.target.updated_at


async def test_update_plan_flags_name_of_other_recipe(client):
    _lasagne(client)
    plan = await _update_plan(client, 40, name="Bolognese")
    assert plan.summary()["unsure"][0]["key"] == "recipe_name"


async def test_update_plan_has_changes_and_kind(client):
    _lasagne(client)
    s = (await _update_plan(client, 40, servings=6)).summary()
    assert s["kind"] == "update" and s["changes"]["recipe"] == {"servings": [4, 6]} and s["warnings"] == []


async def test_unchanged_update_plan_warns(client):
    _lasagne(client)
    s = (await _update_plan(client, 40)).summary()
    assert s["changes"]["steps"] == [] and s["warnings"] == ["Keine Änderungen gegenüber dem Stand in Tandoor."]


async def test_create_plan_summary_has_no_changes(client):
    s = (await build_plan(_draft([{"ingredients": [_ing("Zwiebel", 1)]}]), client)).summary()
    assert s["kind"] == "create" and s["warnings"] == [] and "changes" not in s


async def test_update_of_base_recipe_warns_about_copies(client):
    _lasagne(client)
    s = (await _update_plan(client, 12, servings=2)).summary()
    assert s["errors"] == []
    assert len(s["warnings"]) == 1 and "Lasagne (id 40)" in s["warnings"][0]


async def test_removing_base_keyword_while_copied_is_error(client):
    _lasagne(client)
    s = (await _update_plan(client, 12, is_base_recipe=False)).summary()
    assert [e["key"] for e in s["errors"]] == ["recipe"] and "Lasagne" in s["errors"][0]["message"]


async def test_removing_base_keyword_without_copies_is_fine(client):
    s = (await _update_plan(client, 12, is_base_recipe=False)).summary()
    assert s["errors"] == [] and s["changes"]["recipe"]["keywords"] == {"added": [], "removed": ["Grundrezept"]}


async def test_step_recipe_target_is_error(client):
    recipe = _lasagne(client)
    draft = Draft(name="Lasagne", servings=4, steps=[{"ingredients": [_ing("Zwiebel", 1)]}])
    recipe["steps"][1]["step_recipe"] = 12
    s = (await build_plan(draft, client, recipe_id=40)).summary()
    assert [e["key"] for e in s["errors"]] == ["recipe"] and "step_recipe" in s["errors"][0]["message"]


async def test_target_with_an_unusable_amount_is_error(client):
    recipe = _lasagne(client)
    recipe["steps"][1]["ingredients"][0]["amount"] = -1
    s = (await build_plan(_draft([{"ingredients": [_ing("Zwiebel", 1)]}]), client, recipe_id=40)).summary()
    assert [e["key"] for e in s["errors"]] == ["recipe"] and "Lasagneplatten" in s["errors"][0]["message"]


async def test_base_recipe_is_not_listed_as_its_own_copy(client):
    client.recipes[12]["steps"][0]["instruction"] = "→ [Bolognese](/recipe/12) × 1"
    draft = _draft([{"ingredients": [_ing("Zwiebel", 1)]}], is_base_recipe=True)
    assert not any("Kopiert in" in w for w in (await build_plan(draft, client, recipe_id=12)).warnings)


async def test_only_removing_a_step_with_a_file_warns(client):
    recipe = _lasagne(client)
    recipe["steps"][1]["file"] = client.add_file("skizze.pdf")
    assert (await _update_plan(client, 40, servings=6)).warnings == []
    draft, _ = await editable_draft(parse_recipe(await client.recipe(40)), client)
    [warning] = (await _update_plan(client, 40, steps=draft["steps"][:1])).warnings
    assert "„Schichten“" in warning and "Dateianhang „skizze.pdf“" in warning
    renamed = {**draft["steps"][1], "name": "Aufschichten"}
    plan = await _update_plan(client, 40, steps=[draft["steps"][0], renamed])
    assert plan.warnings == [] and plan.changes["steps"] == [
        {"step": "Aufschichten", "status": "changed", "name": ["Schichten", "Aufschichten"]}]


async def test_unknown_recipe_id_raises_not_found(client):
    from tandoor_mcp.tandoor import TandoorNotFound
    with pytest.raises(TandoorNotFound, match="Rezept 999 nicht gefunden"):
        await build_plan(_draft([{"ingredients": [_ing("Zwiebel", 1)]}]), client, recipe_id=999)


async def test_restore_plan_from_literal_draft_recreates_deleted_food(client):
    recipe = _lasagne(client)
    draft = parse_recipe(recipe).literal_draft()
    client.remove("food", "Hackfleisch")
    plan = await build_plan(Draft(**draft), client, recipe_id=40, kind="restore")
    assert plan.kind == "restore"
    assert {i.key: i.status for i in plan.items}["food:hackfleisch"] == "new"


# --- keywords ---------------------------------------------------------------------------------------------------

def _tagged(client, *names):
    client.add_recipe({"id": 60, "name": "Getaggt", "steps": [], "keywords": [{"name": n} for n in names]}, base=False)


async def test_new_keywords_lists_unknown_with_similar(client):
    _tagged(client, "hauptgerichte", "Indisch")
    s = (await build_plan(_draft([{"ingredients": [_ing("Zwiebel", 1)]}],
                                 keywords=["hauptgericht", "indisch", "Comfort-Food"]), client)).summary()
    assert s["new_keywords"] == [{"name": "hauptgericht", "similar": ["hauptgerichte"]},
                                 {"name": "Comfort-Food", "similar": []}]


async def test_base_keyword_is_never_new(client):
    s = (await build_plan(_draft([{"ingredients": [_ing("Zwiebel", 1)]}], is_base_recipe=True), client)).summary()
    assert s["new_keywords"] == []


async def test_update_plan_reports_new_keywords_too(client):
    _lasagne(client)
    s = (await _update_plan(client, 40, keywords=["Pasta", "Ofengericht"])).summary()
    assert s["new_keywords"] == [{"name": "Ofengericht", "similar": []}]
    assert s["changes"]["recipe"]["keywords"] == {"added": ["Ofengericht"], "removed": []}
