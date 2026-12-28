"""Plan and save when Tandoor holds near-duplicates, or changes names in between: the recipe must end up with exactly
the stored foods, units and keywords the plan showed, and nothing may be renamed."""

import copy

import pytest

from fake_client import FakeClient
from recipe_fixtures import BOLOGNESE
from tandoor_mcp.diff import is_empty
from tandoor_mcp.draft import Draft
from tandoor_mcp.matching import Create, Rename, Use
from tandoor_mcp.planner import build_plan
from tandoor_mcp.recipe import editable_draft, parse_recipe
from tandoor_mcp.saver import SaveError, save_plan
from tandoor_mcp.snapshots import SnapshotStore

URL = "https://cook.example.com"


@pytest.fixture
def client():
    c = FakeClient(foods=[], units=[])
    yield c
    assert c.renamed == [] and c.implicitly_created == []


@pytest.fixture
def store(tmp_path) -> SnapshotStore:
    return SnapshotStore(tmp_path)


def _row(food, unit=None, amount=1):
    return {"food": {"name": food}, "unit": {"name": unit} if unit else None, "amount": amount}


def _stored(client, *rows, keywords=()) -> dict:
    return client.add_recipe({"id": 7, "name": "Suppe", "servings": 4, "keywords": [{"name": k} for k in keywords],
                              "steps": [{"name": "Kochen", "ingredients": list(rows)}]}, base=False)


async def _update(client, **changes):
    draft, _ = await editable_draft(parse_recipe(await client.recipe(7)), client)
    return await build_plan(Draft(**{**draft, **changes}), client, recipe_id=7)


def _new(*ingredients, **kw) -> Draft:
    return Draft(name="Neu", steps=[{"ingredients": list(ingredients)}], **kw)


def _key(plan, text: str) -> str:
    return next(i.key for i in plan.items if i.input == text)


def _ids(recipe: dict, kind: str) -> list[int]:
    return [i[kind]["id"] for s in recipe["steps"] for i in s["ingredients"]]


# --- unedited ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("rows,keywords", [
    ([_row("Ei", "Stk"), _row("Mehl", "Stk.")], []),
    ([_row("Sahne"), _row("sahne")], []),
    ([_row("sahne"), _row("Sahne")], []),
    ([_row("Tomaten"), _row("Tomate")], []),
    ([_row("Mehl", "%"), _row("Salz", "€")], []),
    ([_row("Ei")], ["Comfort Food", "Comfort-Food"]),
    ([_row("Ei")], ["Comfort-Food"]),
    ([_row("Ei")], ["Grundrezept", "grundrezept"]),
    ([_row("Ei")], ["grundrezept"]),
])
async def test_unedited_recipe_plans_as_no_changes_and_servings_change_only_servings(client, store, rows, keywords):
    for kind, names in {"food": ["Sahne", "sahne"], "unit": ["Stk", "Stk.", "%", "€"],
                        "keyword": ["Grundrezept", "Comfort Food", "Comfort-Food"]}.items():
        for name in names:
            client.add(kind, name)
    client.add("food", "Tomaten")
    client.add("food", "Tomate", "Tomaten")
    before = copy.deepcopy(_stored(client, *rows, keywords=keywords))
    plan = await _update(client)
    assert plan.summary()["unsure"] == [] and is_empty(plan.changes), plan.changes

    plan = await _update(client, servings=6)
    assert plan.changes["recipe"] == {"servings": [4, 6]} and plan.changes["steps"] == []
    result = await save_plan(plan, {}, client, URL, store)
    after = client.recipes[7]
    assert _ids(after, "food") == _ids(before, "food")
    assert [i["unit"] for s in after["steps"] for i in s["ingredients"]] == \
        [i["unit"] for s in before["steps"] for i in s["ingredients"]]
    assert sorted(k["id"] for k in after["keywords"]) == sorted(k["id"] for k in before["keywords"])
    assert result.created_foods == result.created_units == result.warnings == []


async def test_swapping_near_duplicates_is_a_change(client, store):
    _stored(client, _row("Sahne", "Stk"))
    client.add("food", "sahne"), client.add("unit", "Stk.")
    plan = await _update(client, steps=[{"name": "Kochen", "ingredients": [{"food": "sahne", "unit": "Stk.", "amount": 1}]}])
    assert plan.changes["steps"][0]["ingredients"] == ["1 Stk Sahne → 1 Stk. sahne"]


# --- decisions ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["Zwiebel", "zwiebel", "Zwiebeln"])
async def test_rename_to_an_existing_food_uses_it(client, name):
    zwiebel = client.add("food", "Zwiebel", "Zwiebeln")
    plan = await build_plan(_new({"food": "frische Zwiebel"}), client)
    result = await save_plan(plan, {_key(plan, "frische Zwiebel"): Rename(rename=name)}, client, URL)
    assert result.created_foods == [] and _ids(client.recipes[result.recipe_id], "food") == [zwiebel.id]
    assert client.created == [("recipe", "Neu")]


@pytest.mark.parametrize("decision", [Create(create=True), Rename(rename="SAHNE")])
async def test_new_name_that_hits_several_near_duplicates_is_refused(client, decision):
    client.add("food", "Sahne"), client.add("food", "sahne")
    plan = await build_plan(_new({"food": "SAHNE"}, {"food": "Neuware"}), client)
    [item] = plan.summary()["unsure"]
    with pytest.raises(SaveError, match="SAHNE.*Sahne.*sahne"):
        await save_plan(plan, {item["key"]: decision}, client, URL)
    assert client.created == []


async def test_an_exact_and_an_inexact_spelling_are_two_items(client):
    first, second = client.add("food", "Sahne"), client.add("food", "sahne")
    plan = await build_plan(_new({"food": "sahne"}, {"food": "SAHNE"}, {"food": "Sahne"}), client)
    [unsure] = plan.summary()["unsure"]
    assert unsure["input"] == "SAHNE" and [i["match"]["id"] for i in plan.summary()["sure"]] == [second.id, first.id]
    result = await save_plan(plan, {unsure["key"]: Use(use=first.id)}, client, URL)
    assert _ids(client.recipes[result.recipe_id], "food") == [second.id, first.id, first.id]


async def test_two_items_renamed_to_one_new_name_create_it_once(client):
    client.add("food", "Zwiebel")
    plan = await build_plan(_new({"food": "rote Zwiebel"}, {"food": "alte Zwiebel"}), client)
    result = await save_plan(plan, {_key(plan, "rote Zwiebel"): Rename(rename="Schalotte"),
                                    _key(plan, "alte Zwiebel"): Rename(rename="schalotte")}, client, URL)
    assert result.created_foods == ["Schalotte"] and client.created[:-1] == [("food", "Schalotte")]
    assert len(set(_ids(client.recipes[result.recipe_id], "food"))) == 1


async def test_a_renamed_food_does_not_get_the_old_names_plural(client):
    client.add("food", "Zwiebel")
    plan = await build_plan(_new({"food": "rote Zwiebel", "plural": "rote Zwiebeln"}), client)
    await save_plan(plan, {_key(plan, "rote Zwiebel"): Rename(rename="Schalotte")}, client, URL)
    assert client.food("Schalotte").plural_name is None


@pytest.mark.parametrize("ingredients", [
    [{"food": "Yuzu", "plural": "Yuzus"}, {"food": "Yuzus"}],
    [{"food": "Yuzus"}, {"food": "Yuzu", "plural": "Yuzus"}],
    [{"food": "yuzus"}, {"food": "Yuzu", "plural": "Yuzus"}, {"food": "YUZU"}],
])
async def test_a_new_food_and_its_plural_are_one_item(client, ingredients):
    plan = await build_plan(_new(*ingredients), client)
    assert [i["input"] for i in plan.summary()["new"]] == ["Yuzu"]
    result = await save_plan(plan, {}, client, URL)
    assert result.created_foods == ["Yuzu"] and client.food("Yuzu").plural_name == "Yuzus"
    assert set(_ids(client.recipes[result.recipe_id], "food")) == {client.food("Yuzu").id}


async def test_an_unsure_food_and_its_plural_are_asked_about_once(client):
    client.add("food", "Zwiebel")
    plan = await build_plan(_new({"food": "rote Zwiebel", "plural": "rote Zwiebeln"}, {"food": "rote Zwiebeln"}), client)
    s = plan.summary()
    assert [i["input"] for i in s["unsure"]] == ["rote Zwiebel"] and s["new"] == []


async def test_rename_to_the_plural_of_another_new_food_uses_that_one(client):
    client.add("food", "Zwiebel")
    plan = await build_plan(_new({"food": "rote Zwiebel"}, {"food": "Yuzu", "plural": "Yuzus"}), client)
    result = await save_plan(plan, {_key(plan, "rote Zwiebel"): Rename(rename="Yuzus")}, client, URL)
    assert result.created_foods == ["Yuzu"] and [c for c in client.created if c[0] == "food"] == [("food", "Yuzu")]


async def test_a_food_and_a_unit_may_be_new_under_the_same_name(client):
    plan = await build_plan(_new({"food": "Dose", "unit": "Dose"}), client)
    result = await save_plan(plan, {plan.summary()["unsure"][0]["key"]: Create(create=True)}, client, URL)
    assert result.created_foods == result.created_units == ["Dose"]


async def test_food_created_by_someone_else_since_the_plan_is_not_listed_as_created(client):
    plan = await build_plan(_new({"food": "Yuzukosho"}), client)
    client.add("food", "Yuzukosho")
    assert (await save_plan(plan, {}, client, URL)).created_foods == []


async def test_symbols_only_match_literally(client):
    percent = client.add("unit", "%")
    plan = await build_plan(_new({"food": "Mehl", "unit": "%"}, {"food": "Salz", "unit": "€"}), client)
    [euro] = plan.summary()["unsure"]
    assert euro["input"] == "€" and euro["candidates"] == []
    result = await save_plan(plan, {euro["key"]: Create(create=True)}, client, URL)
    units = _ids(client.recipes[result.recipe_id], "unit")
    assert units[0] == percent.id != units[1] and result.created_units == ["€"]


# --- keywords ----------------------------------------------------------------------------------------------------

async def test_keyword_near_duplicates_without_an_exact_name_take_the_first_and_warn(client):
    first, _ = client.add("keyword", "Comfort Food"), client.add("keyword", "Comfort-Food")
    plan = await build_plan(_new({"food": "Ei"}, keywords=["comfort food"]), client)
    assert plan.keywords.new == [] and len(plan.warnings) == 1
    assert "„Comfort Food“" in plan.warnings[0] and "„Comfort-Food“" in plan.warnings[0]
    result = await save_plan(plan, {}, client, URL)
    assert [k["id"] for k in client.recipes[result.recipe_id]["keywords"]] == [first.id]
    assert result.warnings == plan.warnings


async def test_a_keyword_renamed_since_the_plan_stays_the_same_one(client):
    client.add("keyword", "Pasta")
    plan = await build_plan(_new({"food": "Ei"}, keywords=["Pasta"]), client)
    client.rename("keyword", "Pasta", "Nudeln")
    await save_plan(plan, {}, client, URL)
    assert [k["name"] for k in client.payloads[-1]["keywords"]] == ["Nudeln"]


async def test_a_keyword_deleted_since_the_plan_is_refused(client):
    client.add("keyword", "Pasta")
    plan = await build_plan(_new({"food": "Ei"}, keywords=["Pasta"]), client)
    client.remove("keyword", "Pasta")
    with pytest.raises(SaveError, match="Pasta.*neu planen"):
        await save_plan(plan, {}, client, URL)
    assert client.created == []


async def test_a_new_keyword_created_by_someone_else_since_the_plan_is_used(client):
    plan = await build_plan(_new({"food": "Ei"}, keywords=["pasta"]), client)
    pasta = client.add("keyword", "Pasta")
    result = await save_plan(plan, {}, client, URL)
    assert [k["id"] for k in client.recipes[result.recipe_id]["keywords"]] == [pasta.id]


async def test_two_spellings_of_one_keyword_are_one(client):
    client.add("keyword", "Pasta")
    plan = await build_plan(_new({"food": "Ei"}, keywords=["pasta", "Pasta", "Neu", "neu"]), client)
    await save_plan(plan, {}, client, URL)
    assert [k["name"] for k in client.payloads[-1]["keywords"]] == ["Pasta", "Neu"]


# --- never rename ------------------------------------------------------------------------------------------------

async def test_objects_renamed_since_the_plan_keep_their_new_name(client):
    client.add_recipe(BOLOGNESE)
    client.add("food", "Zwiebel"), client.add("keyword", "Pasta")
    plan = await build_plan(Draft(name="Neu", keywords=["Pasta"], steps=[
        {"base_recipe": {"id": 12}}, {"ingredients": [{"food": "Zwiebel", "unit": "g", "amount": 1}]}]), client)
    for kind, old, new in (("food", "Hackfleisch", "Rinderhack"), ("food", "Zwiebel", "Gemüsezwiebel"), ("unit", "g", "Gramm")):
        client.rename(kind, old, new)
    await save_plan(plan, {}, client, URL)
    refs = [i[kind]["name"] for s in client.payloads[-1]["steps"] for i in s["ingredients"] for kind in ("food", "unit")]
    assert refs == ["Rinderhack", "Gramm", "Gemüsezwiebel", "Gramm"]


async def test_copies_are_sent_with_the_listed_name_even_if_the_base_recipe_shows_another(client):
    client.add_recipe(BOLOGNESE)
    plan = await build_plan(Draft(name="Neu", steps=[{"base_recipe": {"id": 12}}]), client)
    client._shown = lambda recipe: recipe  # the base recipe's JSON goes on saying "Hackfleisch"
    client.rename("food", "Hackfleisch", "Rinderhack")
    await save_plan(plan, {}, client, URL)
    assert client.payloads[-1]["steps"][0]["ingredients"][0]["food"] == {"id": client.food("Rinderhack").id,
                                                                         "name": "Rinderhack"}


async def test_copied_food_that_is_gone_is_refused_before_writing(client):
    client.add_recipe(BOLOGNESE)
    plan = await build_plan(Draft(name="Neu", steps=[{"base_recipe": {"id": 12}},
                                                     {"ingredients": [{"food": "Yuzukosho"}]}]), client)
    client.remove("food", "Hackfleisch")
    with pytest.raises(SaveError, match="Hackfleisch.*neu planen"):
        await save_plan(plan, {}, client, URL)
    assert client.created == []
