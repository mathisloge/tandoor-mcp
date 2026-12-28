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
        {"food": {"name": "ZWIEBEL"}, "unit": {"name": "g"}, "amount": 1},
        {"food": {"name": "Yuzukosho"}, "unit": None, "amount": 1},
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
    await c.update_recipe(1, {"steps": [{"ingredients": [{"food": {"name": "zwiebeln"}, "unit": None, "amount": 1}]}]})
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
    ing = {"food": {"name": "Mehl"}, "unit": None, "amount": 1, **({} if kind == "keyword" else {kind: ref})}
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


# --- rows by id, as in test_tandoor_facts.py ---------------------------------------------------------------------

def _client() -> FakeClient:
    """Recipe 1: step Eins with a file, a hidden ingredients table and A and B, step Zwei with C."""
    c = FakeClient(foods=[], units=[])

    def ingredient(food, order):
        return {"food": {"name": food}, "unit": {"name": "g"}, "amount": 1 / 3, "order": order, "original_text": food}

    c.add_recipe({"id": 1, "name": "R", "steps": [
        {"name": "Eins", "order": 0, "file": c.add_file("a.pdf"), "show_ingredients_table": False,
         "ingredients": [ingredient("A", 0), ingredient("B", 1)]},
        {"name": "Zwei", "order": 1, "ingredients": [ingredient("C", 0)]}]})
    return c


async def _ids(c) -> list[tuple[int, list[int]]]:
    return [(s["id"], [i["id"] for i in s["ingredients"]]) for s in (await c.recipe(1))["steps"]]


async def test_rows_with_ids_keep_what_is_left_out():
    c = _client()
    before = await c.recipe(1)
    [(one, [a, b]), (two, _)] = ids = await _ids(c)
    after = await c.update_recipe(1, {"steps": [
        {"id": one, "ingredients": [{"id": a, "note": "fein", "original_text": "ignoriert"}, {"id": b}]}, {"id": two}]})
    before["steps"][0]["ingredients"][0]["note"] = "fein"
    assert after["steps"] == before["steps"] and await _ids(c) == ids
    assert c.recipes[1]["steps"][0]["ingredients"][0]["amount"] == 1 / 3  # only shown rounded
    assert after["steps"][0]["ingredients"][0]["amount"] == 0.3333


async def test_rows_without_ids_are_new_and_left_out_ones_detached():
    c = _client()
    [(one, _), (two, [cc])] = await _ids(c)
    after = await c.update_recipe(1, {"steps": [{"order": 1, "ingredients": []}, {"id": two, "order": 0}]})
    assert [s["id"] for s in after["steps"]][0] == two and after["steps"][1]["show_ingredients_table"] is True
    after = await c.update_recipe(1, {"steps": [{"id": one}]})
    assert after["steps"][0]["name"] == "Eins"


@pytest.mark.parametrize("row_id", [999, None])
async def test_unknown_and_null_ids_are_dropped(row_id):
    c = _client()
    ids = await _ids(c)
    steps = [{"id": s, "ingredients": [{"id": i} for i in ings] + [{"id": row_id, "note": "x"}]} for s, ings in ids]
    await c.update_recipe(1, {"steps": [*steps, {"id": row_id, "ingredients": []}]})
    assert await _ids(c) == ids


@pytest.mark.parametrize("missing", ["food", "unit", "amount"])
async def test_incomplete_new_row_fails_late(missing):
    c = _client()
    [(one, [a, b]), (two, [cc])] = await _ids(c)
    new = {"food": {"name": "D"}, "unit": None, "amount": 1}
    del new[missing]
    with pytest.raises(TandoorError, match=f"HTTP 400.*{missing}"):
        await c.update_recipe(1, {"name": "Neu", "steps": [{"id": one, "ingredients": [{"id": a}]},
                                                           {"id": two, "name": "Drei", "ingredients": [new]}]})
    recipe = await c.recipe(1)
    assert recipe["name"] == "Neu" and [s["name"] for s in recipe["steps"]] == ["Eins", "Drei"]
    assert await _ids(c) == [(one, [a]), (two, [cc])]


async def test_invalid_amount_changes_nothing():
    c = _client()
    before = await c.recipe(1)
    [(one, _), (two, [cc])] = await _ids(c)
    with pytest.raises(TandoorError, match="HTTP 400"):
        await c.update_recipe(1, {"name": "Neu", "steps": [{"id": one}, {"id": two, "ingredients": [
            {"id": cc, "amount": "viel"}]}]})
    assert await c.recipe(1) == before


async def test_unknown_food_id_on_an_existing_row_is_ignored():
    c = _client()
    [(_, _), (two, [cc])] = await _ids(c)
    after = await c.update_recipe(1, {"steps": [{"id": two, "ingredients": [
        {"id": cc, "food": {"id": 999, "name": "weg"}, "unit": None}]}]})
    [ingredient] = after["steps"][0]["ingredients"]
    assert ingredient["food"]["name"] == "C" and ingredient["unit"] is None


async def test_file_of_a_step():
    c = _client()
    [(one, _), (two, _)] = await _ids(c)
    file = (await c.recipe(1))["steps"][0]["file"]
    unknown = {"id": 999, "name": "weg"}
    after = await c.update_recipe(1, {"steps": [{"id": one, "file": unknown}, {"id": two, "file": file},
                                                {"ingredients": [], "order": 2, "file": unknown}]})
    assert [s["file"] and s["file"]["name"] for s in after["steps"]] == ["a.pdf", "a.pdf", None]
    after = await c.update_recipe(1, {"steps": [{"id": one, "file": None}]})
    assert after["steps"][0]["file"] is None
