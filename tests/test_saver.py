import pytest

from fake_client import FakeClient
from recipe_fixtures import BOLOGNESE
from tandoor_mcp.draft import Draft
from tandoor_mcp.planner import build_plan
from tandoor_mcp.matching import Abort, Create, Named, Rename, Use
from tandoor_mcp.saver import SaveError, save_plan
from tandoor_mcp.tandoor import TandoorError

URL = "https://cook.example.com"


@pytest.fixture
def client() -> FakeClient:
    c = FakeClient()
    c.add_recipe(BOLOGNESE)
    return c


def _draft(steps, **kw) -> Draft:
    return Draft(name=kw.pop("name", "Testlasagne"), servings=4, steps=steps, **kw)


async def _plan(client, steps, **kw):
    return await build_plan(_draft(steps, **kw), client)


def _key(plan, text: str) -> str:
    return next(i.key for i in plan.items if i.input == text)


def _payload(client) -> dict:
    assert client.implicitly_created == [], "Tandoor would have created these on its own"
    assert client.renamed == [], "Tandoor would have renamed these for every recipe"
    return client.payloads[-1]


async def test_missing_decision_for_unsure_raises(client):
    plan = await _plan(client, [{"ingredients": [{"food": "frische Zwiebel", "amount": 1}]}])
    with pytest.raises(SaveError, match="frische Zwiebel"):
        await save_plan(plan, {}, client, URL)
    assert client.created == []


async def test_error_items_block_save(client):
    plan = await _plan(client, [{"base_recipe": {"id": 999}}])
    with pytest.raises(SaveError, match="999"):
        await save_plan(plan, {}, client, URL)
    assert client.created == []


async def test_abort_raises_without_writes(client):
    plan = await _plan(client, [{"ingredients": [{"food": "frische Zwiebel"}, {"food": "Yuzukosho"}]}])
    with pytest.raises(SaveError, match="abgebrochen"):
        await save_plan(plan, {_key(plan, "frische Zwiebel"): Abort(abort=True)}, client, URL)
    assert client.created == []


async def test_unknown_decision_key_raises(client):
    plan = await _plan(client, [{"ingredients": [{"food": "Zwiebel"}]}])
    with pytest.raises(SaveError, match="food:tomate"):
        await save_plan(plan, {"food:tomate": Create(create=True)}, client, URL)


async def test_use_decision_references_candidate(client):
    plan = await _plan(client, [{"ingredients": [{"food": "frische Zwiebel", "amount": 1}]}])
    zwiebel = client.food("Zwiebel")
    await save_plan(plan, {_key(plan, "frische Zwiebel"): Use(use=zwiebel.id)}, client, URL)
    ing = _payload(client)["steps"][0]["ingredients"][0]
    assert ing["food"] == {"id": zwiebel.id, "name": "Zwiebel"}
    assert client.created == [("recipe", "Testlasagne")]


async def test_use_decision_with_unknown_id_raises(client):
    plan = await _plan(client, [{"ingredients": [{"food": "frische Zwiebel"}]}])
    with pytest.raises(SaveError):
        await save_plan(plan, {_key(plan, "frische Zwiebel"): Use(use=987654)}, client, URL)
    assert client.created == []


async def test_create_decision_creates_food(client):
    plan = await _plan(client, [{"ingredients": [{"food": "frische Zwiebel", "amount": 1}]}])
    result = await save_plan(plan, {_key(plan, "frische Zwiebel"): Create(create=True)}, client, URL)
    assert ("food", "frische Zwiebel") in client.created and result.created_foods == ["frische Zwiebel"]


async def test_new_food_is_created_with_plural(client):
    plan = await _plan(client, [{"ingredients": [{"food": "Yuzukosho", "plural": "Yuzukoshos", "amount": 1}]}])
    result = await save_plan(plan, {}, client, URL)
    assert result.created_foods == ["Yuzukosho"] and client.food("Yuzukosho").plural_name == "Yuzukoshos"


async def test_new_unit_requires_explicit_create(client):
    plan = await _plan(client, [{"ingredients": [{"food": "Zwiebel", "amount": 1, "unit": "Messerspitze"}]}])
    with pytest.raises(SaveError, match="Messerspitze"):
        await save_plan(plan, {}, client, URL)
    result = await save_plan(plan, {_key(plan, "Messerspitze"): Create(create=True)}, client, URL)
    assert result.created_units == ["Messerspitze"]


async def test_save_uses_stored_names(client):
    plan = await _plan(client, [{"ingredients": [{"food": "Zwiebeln", "amount": 2, "unit": "Esslöffel"}]}])
    await save_plan(plan, {}, client, URL)
    ing = _payload(client)["steps"][0]["ingredients"][0]
    assert ing["food"] == {"id": client.food("Zwiebel").id, "name": "Zwiebel"} and ing["unit"]["name"] == "EL" and ing["amount"] == "2"


async def test_rename_recipe(client):
    plan = await _plan(client, [{"name": "x"}], name="Bolognese")
    result = await save_plan(plan, {"recipe_name": Rename(rename="Bolognese scharf")}, client, URL)
    assert client.recipes[result.recipe_id]["name"] == "Bolognese scharf"
    assert result.url == f"{URL}/recipe/{result.recipe_id}"


async def test_recipe_name_cannot_be_created_twice(client):
    plan = await _plan(client, [{"name": "x"}], name="Bolognese")
    with pytest.raises(SaveError):
        await save_plan(plan, {"recipe_name": Create(create=True)}, client, URL)


async def test_rename_collision_aborts_before_writes(client):
    client.add_recipe({**BOLOGNESE, "id": 13, "name": "Bolognese scharf"})
    plan = await _plan(client, [{"ingredients": [{"food": "Yuzukosho"}]}], name="Bolognese")
    with pytest.raises(SaveError, match="Bolognese scharf"):
        await save_plan(plan, {"recipe_name": Rename(rename="Bolognese scharf")}, client, URL)
    assert client.created == []


async def test_name_taken_since_planning_aborts(client):
    plan = await _plan(client, [{"name": "x"}])
    client.add_recipe({**BOLOGNESE, "id": 13, "name": "Testlasagne"})
    with pytest.raises(SaveError, match="Testlasagne"):
        await save_plan(plan, {}, client, URL)
    assert client.created == []


async def test_revalidation_detects_deleted_food(client):
    plan = await _plan(client, [{"ingredients": [{"food": "Zwiebel"}, {"food": "Yuzukosho"}]}])
    client.remove("food", "Zwiebel")
    with pytest.raises(SaveError, match="neu planen"):
        await save_plan(plan, {}, client, URL)
    assert client.created == []


async def test_revalidation_detects_base_recipe_no_longer_base(client):
    plan = await _plan(client, [{"base_recipe": {"id": 12}}])
    client.recipes[12]["keywords"] = []
    with pytest.raises(SaveError, match="Bolognese"):
        await save_plan(plan, {}, client, URL)
    assert client.created == []


async def test_write_order_units_foods_recipe(client):
    plan = await _plan(client, [{"ingredients": [{"food": "Yuzukosho", "amount": 1, "unit": "Messerspitze"}]}])
    await save_plan(plan, {_key(plan, "Messerspitze"): Create(create=True)}, client, URL)
    assert [kind for kind, _ in client.created] == ["unit", "food", "recipe"]


async def test_recipe_payload(client):
    plan = await _plan(client, [
        {"name": "Vorbereiten", "instruction": "Schneiden.", "time": 5,
         "ingredients": [{"food": "Für die Soße", "is_header": True}, {"food": "Zwiebel", "amount": "0,5", "note": "fein"},
                         {"food": "Salz"}]},
        {"base_recipe": {"id": 12}, "factor": 2},
    ], keywords=["hauptspeise"], description="Lecker", working_time=20, waiting_time=40, servings_text="Portionen")
    await save_plan(plan, {}, client, URL)
    p = _payload(client)
    assert (p["name"], p["description"], p["servings"], p["servings_text"], p["working_time"], p["waiting_time"]) == \
        ("Testlasagne", "Lecker", 4, "Portionen", 20, 40)
    assert p["internal"] is True and p["keywords"] == [{"name": "hauptspeise"}]
    s0, s1 = p["steps"]
    assert (s0["name"], s0["instruction"], s0["time"], s0["order"], s0["step_recipe"]) == ("Vorbereiten", "Schneiden.", 5, 0, None)
    header, zwiebel, salz = s0["ingredients"]
    assert header["is_header"] and header["food"] is None and header["note"] == "Für die Soße"
    assert zwiebel["amount"] == "0.5" and zwiebel["note"] == "fein" and zwiebel["order"] == 1 and zwiebel["unit"] is None
    assert salz["no_amount"]
    assert s1["order"] == 1 and s1["name"] == "Bolognese (2×)" and s1["ingredients"][0]["amount"] == "1000"
    assert s1["step_recipe"] is None


async def test_base_recipe_keyword_added(client):
    plan = await _plan(client, [{"name": "x"}], name="Béchamel", is_base_recipe=True, keywords=["Soße"])
    await save_plan(plan, {}, client, URL)
    assert [k["name"] for k in _payload(client)["keywords"]] == ["Soße", "Grundrezept"]


async def test_partial_failure_reports_created_foods(client):
    plan = await _plan(client, [{"ingredients": [{"food": "Yuzukosho"}]}])
    client.fail_create_recipe = True
    with pytest.raises(SaveError) as e:
        await save_plan(plan, {}, client, URL)
    assert "Yuzukosho" in str(e.value) and "angelegt" in str(e.value)


async def test_exact_food_name_that_is_also_a_plural_is_used_without_asking():
    client = FakeClient(foods=[Named(368, "Tomate", "Tomaten"), Named(25, "Tomaten")])
    plan = await _plan(client, [{"ingredients": [{"food": "Tomaten", "amount": 400, "unit": "g"}]}])
    assert plan.summary()["unsure"] == []
    result = await save_plan(plan, {}, client, URL)
    assert _payload(client)["steps"][0]["ingredients"][0]["food"] == {"id": 25, "name": "Tomaten"} and result.warnings == []


async def test_unambiguous_save_has_no_warnings(client):
    plan = await _plan(client, [{"ingredients": [{"food": "Zwiebel", "amount": 1}]}, {"base_recipe": {"id": 12}}])
    assert (await save_plan(plan, {}, client, URL)).warnings == []


async def test_keywords_use_stored_spelling(client):
    client.add_recipe({"id": 13, "name": "Alt", "steps": [], "keywords": [{"name": "Hauptspeise"}]}, base=False)
    plan = await _plan(client, [{"name": "x"}], keywords=["hauptspeise", "Neu"])
    await save_plan(plan, {}, client, URL)
    assert _payload(client)["keywords"] == [{"id": client.add("keyword", "Hauptspeise").id, "name": "Hauptspeise"},
                                            {"name": "Neu"}]


async def test_failed_create_reports_possibly_partial_recipe(client):
    async def store_then_fail(payload):
        client.recipes[999] = {"id": 999, **payload}
        raise TandoorError("Tandoor POST /api/recipe/: HTTP 502: Bad Gateway")

    client.create_recipe = store_then_fail
    plan = await _plan(client, [{"name": "x"}])
    with pytest.raises(SaveError, match="eventuell unvollständig"):
        await save_plan(plan, {}, client, URL)


def test_rename_rejects_blank():
    with pytest.raises(ValueError):
        Rename(rename="   ")


async def test_same_new_food_in_two_steps_is_created_once(client):
    plan = await _plan(client, [{"ingredients": [{"food": "Yuzukosho", "amount": 1}]},
                                {"ingredients": [{"food": "yuzukosho", "amount": 2}]}])
    await save_plan(plan, {}, client, URL)
    assert [c for c in client.created if c[0] == "food"] == [("food", "Yuzukosho")]
