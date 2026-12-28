"""The fake must behave like Tandoor where planner/saver tests depend on it."""

import pytest

from fake_client import FakeClient
from tandoor_mcp.matching import Named
from tandoor_mcp.tandoor import TandoorError


async def test_create_food_is_get_or_create_by_name_or_plural():
    c = FakeClient(foods=[Named(1, "Zwiebel", "Zwiebeln")], units=[])
    assert (await c.create_food("zwiebeln", None)).id == 1
    assert len(await c.foods()) == 1


async def test_create_unit_sets_plural_to_name():
    c = FakeClient(foods=[], units=[])
    assert (await c.create_unit("Messerspitze")).plural_name == "Messerspitze"


async def test_keyword_id_none_without_base_recipes():
    c = FakeClient(foods=[], units=[])
    assert await c.keyword_id("Grundrezept") is None
    c.add_recipe({"id": 1, "name": "Bolognese", "steps": []})
    assert await c.keyword_id("Grundrezept") == (await c.keywords())[0].id


async def test_create_recipe_resolves_nested_foods_like_tandoor():
    c = FakeClient(foods=[Named(1, "Zwiebel", "Zwiebeln")], units=[Named(2, "g", "g")])
    recipe = await c.create_recipe({"name": "R", "steps": [{"ingredients": [
        {"food": {"name": "ZWIEBEL"}, "unit": {"name": "g"}},
        {"food": {"name": "Yuzukosho"}, "unit": None},
    ]}]})
    first, second = recipe["steps"][0]["ingredients"]
    assert first["food"]["id"] == 1 and first["unit"]["id"] == 2
    assert c.implicitly_created == [("food", "Yuzukosho")]


async def test_fake_update_replaces_steps_and_bumps_updated_at():
    c = FakeClient(foods=[Named(1, "Zwiebel", "Zwiebeln")], units=[])
    c.add_recipe({"id": 1, "name": "A", "servings": 2, "steps": [{"name": "", "instruction": "", "ingredients": [
        {"food": {"id": 1, "name": "Zwiebel"}, "unit": None, "amount": 1}]}]}, base=False)
    before = (await c.recipe(1))["updated_at"]
    await c.update_recipe(1, {"name": "B", "keywords": [], "steps": []})
    r = await c.recipe(1)
    assert r["name"] == "B" and r["steps"] == [] and r["servings"] == 2 and r["updated_at"] > before
    assert c.created[-1] == ("update", "B")


async def test_fake_update_resolves_foods_and_can_fail():
    c = FakeClient(foods=[Named(1, "Zwiebel", "Zwiebeln")], units=[])
    c.add_recipe({"id": 1, "name": "A", "steps": []}, base=False)
    await c.update_recipe(1, {"steps": [{"ingredients": [{"food": {"name": "zwiebeln"}, "unit": None}]}]})
    assert (await c.recipe(1))["steps"][0]["ingredients"][0]["food"]["id"] == 1
    c.fail_update_recipe = True
    with pytest.raises(TandoorError):
        await c.update_recipe(1, {"name": "C"})


async def test_fake_name_exists_excludes_id():
    c = FakeClient(foods=[], units=[])
    c.add_recipe({"id": 5, "name": "Lasagne", "steps": []}, base=False)
    assert await c.recipe_name_exists("lasagne") and not await c.recipe_name_exists("lasagne", exclude_id=5)
    assert [r["id"] for r in await c.all_recipes()] == [5]


async def test_fake_keyword_usage():
    c = FakeClient(foods=[], units=[])
    c.add_recipe({"id": 1, "name": "A", "steps": [], "keywords": [{"name": "vegetarisch"}]}, base=False)
    c.add_recipe({"id": 2, "name": "B", "steps": [], "keywords": [{"name": "vegetarisch"}, {"name": "Indisch"}]},
                 base=False)
    c.add("keyword", "Nachtisch")
    assert await c.keyword_usage() == [{"name": "vegetarisch", "recipes": 2}, {"name": "Indisch", "recipes": 1},
                                       {"name": "Nachtisch", "recipes": 0}]
    assert {k.name for k in await c.keywords()} == {"vegetarisch", "Indisch", "Nachtisch"}


# --- foods, units and keywords by id (tests/integration/test_tandoor_facts.py shows the real ones do the same)

def _recipe(kind: str, ref: dict) -> dict:
    ing = {"food": {"name": "Mehl"}, "unit": None, **({} if kind == "keyword" else {kind: ref})}
    return {"name": "R", "steps": [{"ingredients": [ing]}], "keywords": [ref] if kind == "keyword" else []}


def _used(recipe: dict, kind: str) -> list[dict]:
    return recipe["keywords"] if kind == "keyword" else [recipe["steps"][0]["ingredients"][0][kind]]


KINDS = pytest.mark.parametrize("kind", ["food", "unit", "keyword"])


@KINDS
async def test_id_picks_between_near_duplicates(kind):
    c = FakeClient(foods=[], units=[])
    for o in (c.add(kind, "Sahne"), c.add(kind, "sahne")):
        assert [u["id"] for u in _used(await c.create_recipe(_recipe(kind, {"id": o.id, "name": o.name})), kind)] == [o.id]
    assert c.renamed == []


@KINDS
async def test_id_with_a_different_name_renames_the_object(kind):
    c = FakeClient(foods=[], units=[])
    o = c.add(kind, "Sahne")
    recipe = await c.create_recipe(_recipe(kind, {"id": o.id, "name": "Rahm"}))
    assert _used(recipe, kind)[0]["name"] == "Rahm" and c.renamed == [(kind, "Sahne", "Rahm")]


@KINDS
async def test_renaming_onto_a_taken_name_fails(kind):
    c = FakeClient(foods=[], units=[])
    o, _ = c.add(kind, "Sahne"), c.add(kind, "Rahm")
    with pytest.raises(TandoorError, match="HTTP 500"):
        await c.create_recipe(_recipe(kind, {"id": o.id, "name": "Rahm"}))


@pytest.mark.parametrize("kind", ["food", "unit"])
async def test_unknown_food_or_unit_id_is_refused(kind):
    with pytest.raises(TandoorError, match="HTTP 400"):
        await FakeClient(foods=[], units=[]).create_recipe(_recipe(kind, {"id": 9, "name": "Sahne"}))


async def test_unknown_keyword_id_is_dropped():
    c = FakeClient(foods=[], units=[])
    assert (await c.create_recipe(_recipe("keyword", {"id": 9, "name": "Pasta"})))["keywords"] == []


async def test_a_recipe_shows_the_current_names():
    c = FakeClient(foods=[], units=[])
    recipe = c.add_recipe({"id": 1, **_recipe("food", {"name": "Sahne"})})
    c.rename("food", "Sahne", "Rahm")
    assert (await c.recipe(1))["steps"][0]["ingredients"][0]["food"] == {
        "id": recipe["steps"][0]["ingredients"][0]["food"]["id"], "name": "Rahm", "plural_name": None}
