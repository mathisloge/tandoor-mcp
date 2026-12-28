"""Against a throwaway Tandoor (compose.test.yml), in the space "mcp-test". Never point these at a real space.

    ./run-integration.sh
"""

import os
import uuid

import httpx
import pytest

from tandoor_mcp.tandoor import BASE_KEYWORD, TandoorClient

URL = os.environ.get("TEST_TANDOOR_URL")
TOKEN = os.environ.get("TEST_TANDOOR_TOKEN")
TEST_SPACE = "mcp-test"
HOST = os.environ.get("TEST_TANDOOR_HOST")  # see TandoorClient(host=…)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (URL and TOKEN), reason="TEST_TANDOOR_URL/TEST_TANDOOR_TOKEN not set"),
]


@pytest.fixture(scope="module", autouse=True)
def only_in_test_space():
    """Runs before any test writes: abort the whole session unless the token's active space is the test space."""
    r = httpx.get(f"{URL.rstrip('/')}/api/space/current/", headers={"Authorization": f"Bearer {TOKEN}", **({"Host": HOST} if HOST else {})},
                  timeout=20)
    r.raise_for_status()
    if (name := r.json().get("name")) != TEST_SPACE:
        pytest.exit(f"refusing to run: token's active Tandoor space is {name!r}, not {TEST_SPACE!r}", returncode=2)


@pytest.fixture
async def client():
    c = TandoorClient(URL, TOKEN, host=HOST)
    yield c
    await c.aclose()


def _unique(name: str) -> str:
    return f"{name} {uuid.uuid4().hex[:6]}"


def _recipe(name: str, steps: list[dict], keywords: list[str] = (), servings: int = 4) -> dict:
    return {"name": name, "servings": servings, "keywords": [{"name": k} for k in keywords], "steps": steps}


def _step(ingredients: list[dict], name: str = "", instruction: str = "") -> dict:
    return {"name": name, "instruction": instruction, "ingredients": ingredients}


def _ing(food: str, amount: str, unit: str | None = "g", order: int = 0) -> dict:
    return {"food": {"name": food}, "unit": {"name": unit} if unit else None, "amount": amount, "note": "",
            "order": order, "is_header": False, "no_amount": False}


async def test_create_food_is_get_or_create(client):
    name = _unique("Testzwiebel")
    first = await client.create_food(name, None)
    second = await client.create_food(name, None)
    assert first.id == second.id


async def test_recipe_ingredient_by_stored_name_reuses_food(client):
    name = _unique("Testmöhre")
    food = await client.create_food(name, None)
    before = len(await client.foods())
    recipe = await client.create_recipe(_recipe(_unique("Testrezept"), [_step([_ing(name.lower(), "2")])]))
    ingredient = recipe["steps"][0]["ingredients"][0]
    assert ingredient["food"]["id"] == food.id
    assert len(await client.foods()) == before


async def test_recipe_with_keyword_and_base_listing(client):
    name = _unique("Testgrundrezept")
    created = await client.create_recipe(_recipe(name, [_step([_ing(_unique("Testmehl"), "100")])], [BASE_KEYWORD]))
    assert created["id"] in [r["id"] for r in await client.base_recipes()]
    assert await client.recipe_name_exists(name)


async def test_aliases_empty_or_dict(client):
    assert isinstance(await client.aliases("FOOD_ALIAS"), dict)
    assert isinstance(await client.aliases("UNIT_ALIAS"), dict)


async def test_plan_and_save_roundtrip(client):
    from tandoor_mcp.draft import Draft
    from tandoor_mcp.planner import build_plan
    from tandoor_mcp.saver import save_plan

    new_food = _unique("Testyuzu")
    draft = {"name": _unique("Testrunde"), "servings": 2, "steps": [
        {"name": "Eins", "ingredients": [{"food": new_food, "amount": 1}]},
        {"name": "Zwei", "ingredients": [{"food": new_food, "amount": 2}]},
    ]}
    foods_before = len(await client.foods())
    first = await build_plan(Draft(**draft), client)
    assert [i.status for i in first.items] == ["new"]
    await save_plan(first, {}, client, "https://cook.example.com")

    second = await build_plan(Draft(**{**draft, "name": _unique("Testrunde")}), client)
    assert [i.status for i in second.items] == ["sure"]
    await save_plan(second, {}, client, "https://cook.example.com")
    assert len(await client.foods()) == foods_before + 1


async def _save(client, draft: dict) -> int:
    """Plan and save, creating whatever the empty test space does not have yet (units included)."""
    from tandoor_mcp.draft import Draft
    from tandoor_mcp.planner import build_plan
    from tandoor_mcp.matching import Create
    from tandoor_mcp.saver import save_plan

    plan = await build_plan(Draft(**draft), client)
    assert plan.summary()["errors"] == []
    decisions = {i.key: Create(create=True) for i in plan.items if i.status == "unsure" and i.kind in ("food", "unit")}
    return (await save_plan(plan, decisions, client, "https://cook.example.com")).recipe_id


async def test_lasagne_shopping_amounts(client):
    """The hard requirement: a combination puts base × factor × servings ratio on the shopping list."""
    s = uuid.uuid4().hex[:6]
    hack, milch, platten = f"Hackfleisch {s}", f"Milch {s}", f"Lasagneplatten {s}"
    bolognese = await _save(client, {"name": f"Bolognese {s}", "servings": 4, "is_base_recipe": True,
                                     "steps": [{"ingredients": [{"food": hack, "amount": 500, "unit": "g"}]}]})
    bechamel = await _save(client, {"name": f"Béchamel {s}", "servings": 4, "is_base_recipe": True,
                                    "steps": [{"ingredients": [{"food": milch, "amount": 500, "unit": "ml"}]}]})
    lasagne = await _save(client, {"name": f"Lasagne {s}", "servings": 4, "steps": [
        {"base_recipe": {"id": bolognese}, "factor": 1},
        {"base_recipe": {"id": bechamel}, "factor": 2},
        {"name": "Schichten", "ingredients": [{"food": platten, "amount": 250, "unit": "g"}]},
    ]})

    async def amounts(servings: int) -> dict[str, float]:
        await client.add_to_shopping(lasagne, servings)
        mine = [e for e in await client.shopping_entries()
                if e["list_recipe_data"]["recipe"] == lasagne and float(e["list_recipe_data"]["servings"]) == servings]
        names = [e["food"]["name"] for e in mine]
        assert sorted(names) == sorted({hack, milch, platten}), names  # each food exactly once
        return {e["food"]["name"]: float(e["amount"]) for e in mine}

    assert await amounts(4) == {hack: 500, milch: 1000, platten: 250}
    assert await amounts(8) == {hack: 1000, milch: 2000, platten: 500}


# --- updates (2026-11-01) -------------------------------------------------------------------------------------

async def _save_plan(client, plan, store=None):
    """Save a plan, creating whatever the test space does not have yet (units included)."""
    from tandoor_mcp.matching import Create
    from tandoor_mcp.saver import save_plan

    assert plan.summary()["errors"] == [], plan.summary()["errors"]
    decisions = {i.key: Create(create=True) for i in plan.items if i.status == "unsure" and i.kind in ("food", "unit")}
    return await save_plan(plan, decisions, client, "https://cook.example.com", store)


async def _update(client, recipe_id: int, store, edit=lambda draft: draft):
    """get_recipe → edit the draft → plan with recipe_id; returns the plan (not saved)."""
    from tandoor_mcp.draft import Draft
    from tandoor_mcp.planner import build_plan
    from tandoor_mcp.recipe import editable_draft, parse_recipe

    draft, _ = await editable_draft(parse_recipe(await client.recipe(recipe_id)), client)
    return await build_plan(Draft(**edit(draft)), client, recipe_id=recipe_id)


async def test_patch_replaces_keywords_and_drops_left_out_steps(client):
    s = uuid.uuid4().hex[:6]
    created = await client.create_recipe(_recipe(f"Testpatch {s}", [
        _step([_ing(f"Testmehl {s}", "100")], name="Eins"), _step([_ing(f"Testmehl {s}", "200")], name="Zwei"),
    ], [f"Testwort A {s}"]))
    await client.update_recipe(created["id"], {"keywords": [{"name": f"Testwort B {s}"}],
                                               "steps": [_step([_ing(f"Testmehl {s}", "300")], name="Nur")]})
    after = await client.recipe(created["id"])
    assert after["id"] == created["id"] and after["name"] == f"Testpatch {s}"
    assert [k["name"] for k in after["keywords"]] == [f"Testwort B {s}"]
    assert [st["name"] for st in after["steps"]] == ["Nur"]
    assert after["updated_at"] != created["updated_at"]


async def test_roundtrip_against_real_tandoor_is_empty(client, tmp_path):
    from tandoor_mcp.diff import is_empty
    from tandoor_mcp.snapshots import SnapshotStore

    s = uuid.uuid4().hex[:6]
    base = await _save(client, {"name": f"Testbasis {s}", "servings": 2, "is_base_recipe": True, "steps": [
        {"ingredients": [{"food": f"Testmehl {s}", "amount": "1/3", "unit": "g"}]}]})
    combo = await _save(client, {"name": f"Testkombi {s}", "servings": 4, "description": "Zeile 1\nZeile 2",
                                 "keywords": ["Testwort"], "steps": [
        {"base_recipe": {"id": base}, "factor": "1,5"},
        {"name": "Rest", "instruction": "Mischen.", "time": 5, "ingredients": [
            {"food": "Für oben", "is_header": True},
            {"food": f"Testsalz {s}"},
            {"food": f"Testmehl {s}", "amount": 2, "unit": "g", "note": "fein"}]}]})
    store = SnapshotStore(tmp_path)
    for recipe_id in (base, combo):
        plan = await _update(client, recipe_id, store)
        assert plan.summary()["errors"] == [] and is_empty(plan.changes), plan.changes


async def test_update_combination_refreshes_copy_and_shopping_stays_exact(client, tmp_path):
    from tandoor_mcp.snapshots import SnapshotStore

    store = SnapshotStore(tmp_path)
    s = uuid.uuid4().hex[:6]
    hack, milch, platten = f"Hackfleisch {s}", f"Milch {s}", f"Lasagneplatten {s}"
    bolognese = await _save(client, {"name": f"Bolognese {s}", "servings": 4, "is_base_recipe": True,
                                     "steps": [{"ingredients": [{"food": hack, "amount": 500, "unit": "g"}]}]})
    bechamel = await _save(client, {"name": f"Béchamel {s}", "servings": 4, "is_base_recipe": True,
                                    "steps": [{"ingredients": [{"food": milch, "amount": 500, "unit": "ml"}]}]})
    lasagne = await _save(client, {"name": f"Lasagne {s}", "servings": 4, "steps": [
        {"base_recipe": {"id": bolognese}, "factor": 1},
        {"base_recipe": {"id": bechamel}, "factor": 2},
        {"name": "Schichten", "ingredients": [{"food": platten, "amount": 250, "unit": "g"}]},
    ]})

    def more_meat(draft):
        draft["steps"][0]["ingredients"][0]["amount"] = "600"
        return draft

    plan = await _update(client, bolognese, store, more_meat)
    assert any(f"Lasagne {s} (id {lasagne})" in w for w in plan.warnings), plan.warnings
    await _save_plan(client, plan, store)

    plan = await _update(client, lasagne, store)
    assert [st["status"] for st in plan.changes["steps"]] == ["refreshed"], plan.changes
    saved = await _save_plan(client, plan, store)
    assert saved.recipe_id == lasagne

    async def amounts(servings: int) -> dict[str, float]:
        await client.add_to_shopping(lasagne, servings)
        mine = [e for e in await client.shopping_entries()
                if e["list_recipe_data"]["recipe"] == lasagne and float(e["list_recipe_data"]["servings"]) == servings]
        names = [e["food"]["name"] for e in mine]
        assert sorted(names) == sorted({hack, milch, platten}), names
        return {e["food"]["name"]: float(e["amount"]) for e in mine}

    assert await amounts(4) == {hack: 600, milch: 1000, platten: 250}
    assert await amounts(8) == {hack: 1200, milch: 2000, platten: 500}


async def test_restore_roundtrip(client, tmp_path):
    from tandoor_mcp.planner import build_restore
    from tandoor_mcp.recipe import parse_recipe
    from tandoor_mcp.snapshots import SnapshotStore

    store = SnapshotStore(tmp_path)
    s = uuid.uuid4().hex[:6]
    recipe_id = await _save(client, {"name": f"Testrestore {s}", "servings": 2, "steps": [
        {"name": "Eins", "ingredients": [{"food": f"Testmehl {s}", "amount": 100, "unit": "g"}]}]})
    before = await client.recipe(recipe_id)

    def bigger(draft):
        draft["servings"] = 6
        draft["steps"].append({"name": "Zwei", "instruction": "Noch mehr."})
        return draft

    updated = await _save_plan(client, await _update(client, recipe_id, store, bigger), store)
    snapshot = store.load(recipe_id, updated.snapshot_id)
    plan = await build_restore(parse_recipe(snapshot["recipe"]), client, recipe_id)
    restored = await _save_plan(client, plan, store)
    after = await client.recipe(recipe_id)
    assert restored.recipe_id == recipe_id and after["servings"] == 2
    assert after["steps"] == before["steps"]
    assert len(store.history(recipe_id)) == 2


async def test_keyword_usage_counts_in_test_space(client):
    s = uuid.uuid4().hex[:6]
    word = f"Testzählwort {s}"
    for i in range(2):
        await client.create_recipe(_recipe(f"Testzählung {s} {i}", [_step([_ing(f"Testmehl {s}", "1")])], [word]))
    usage = {k["name"]: k["recipes"] for k in await client.keyword_usage()}
    assert usage[word] == 2


# --- near-duplicates --------------------------------------------------------------------------------------------

async def _near_duplicates(client, kind: str, s: str) -> tuple[dict, dict]:
    first, second = {"food": (f"Sahne {s}", f"sahne {s}"), "unit": (f"Stk {s}", f"Stk {s}."),
                     "keyword": (f"Comfort Food {s}", f"Comfort-Food {s}")}[kind]
    a = await client._request("POST", f"/api/{kind}/", json={"name": first})
    # Creating "sahne" next to "Sahne" returns "Sahne"; a rename gets past that.
    b = await client._request("POST", f"/api/{kind}/", json={"name": f"Vorläufig {s}"})
    b = await client._request("PATCH", f"/api/{kind}/{b['id']}/", json={"name": second})
    assert a["id"] != b["id"] and (a["name"], b["name"]) == (first, second)
    return a, b


def _used(recipe: dict, kind: str) -> list[int]:
    if kind == "keyword":
        return sorted(k["id"] for k in recipe["keywords"])
    return [i[kind]["id"] for step in recipe["steps"] for i in step["ingredients"]]


@pytest.mark.parametrize("kind", ["food", "unit", "keyword"])
async def test_near_duplicates_survive_plan_and_save(client, tmp_path, kind):
    from tandoor_mcp.diff import is_empty
    from tandoor_mcp.draft import Draft
    from tandoor_mcp.planner import build_plan
    from tandoor_mcp.snapshots import SnapshotStore

    s = uuid.uuid4().hex[:6]
    a, b = await _near_duplicates(client, kind, s)
    names = [a["name"], b["name"]]
    draft = {"name": f"Testdublette {s}", "servings": 2, "keywords": names if kind == "keyword" else [], "steps": [
        {"name": "Eins", "ingredients": [{"food": n if kind == "food" else f"Testmehl {s}",
                                          "unit": n if kind == "unit" else None, "amount": 1} for n in names]}]}
    plan = await build_plan(Draft(**draft), client)
    assert plan.summary()["unsure"] == [] and plan.keywords.new == []
    recipe_id = (await _save_plan(client, plan)).recipe_id
    assert _used(await client.recipe(recipe_id), kind) == [a["id"], b["id"]]

    store = SnapshotStore(tmp_path)
    plan = await _update(client, recipe_id, store)
    assert plan.summary()["unsure"] == [] and is_empty(plan.changes), plan.changes
    plan = await _update(client, recipe_id, store, lambda draft: {**draft, "servings": 6})
    assert plan.changes["recipe"] == {"servings": [2, 6]} and plan.changes["steps"] == []
    await _save_plan(client, plan, store)
    after = await client.recipe(recipe_id)
    assert after["servings"] == 6 and _used(after, kind) == [a["id"], b["id"]]
    assert [(await client._request("GET", f"/api/{kind}/{o['id']}/"))["name"] for o in (a, b)] == names


async def test_rename_to_an_existing_food_uses_it(client):
    from tandoor_mcp.draft import Draft
    from tandoor_mcp.matching import Rename
    from tandoor_mcp.planner import build_plan
    from tandoor_mcp.saver import save_plan

    s = uuid.uuid4().hex[:6]
    food = await client.create_food(f"Testlauch {s}", None)
    plan = await build_plan(Draft(name=f"Testumbenennung {s}", steps=[
        {"ingredients": [{"food": f"junger Testlauch {s}", "amount": 1}]}]), client)
    [item] = plan.summary()["unsure"]
    saved = await save_plan(plan, {item["key"]: Rename(rename=food.name.upper())}, client, "https://cook.example.com")
    assert saved.created_foods == [] and _used(await client.recipe(saved.recipe_id), "food") == [food.id]


# --- rows are updated in place ------------------------------------------------------------------------------------

async def _set_up(client, s: str) -> dict:
    """A copy, a step someone set up in Tandoor (file, no table, no header, imported ingredients) and a third step."""
    base = await _save(client, {"name": f"Testbasis {s}", "servings": 1, "is_base_recipe": True, "steps": [
        {"name": "Kochen", "ingredients": [{"food": f"Testreis {s}", "amount": 100, "unit": "g"}]}]})
    recipe_id = await _save(client, {"name": f"Testzeilen {s}", "servings": 1, "steps": [
        {"base_recipe": {"id": base}, "factor": 2}]})
    [copy] = (await client.recipe(recipe_id))["steps"]
    file = await client._request("POST", "/api/user-file/", data={"name": f"Skizze {s}"},
                                 files={"file": ("skizze.pdf", b"%PDF-1.4 test", "application/pdf")})
    await client.update_recipe(recipe_id, {"steps": [
        {"id": copy["id"], "order": 0},
        {**_step([{**_ing(f"Testmehl {s}", "0.3333333333333333"), "original_text": "1/3 g Mehl"},
                  {**_ing(f"Testsalz {s}", "2", None, 1), "original_text": "2 Salz"}], "Teig", "Kneten."),
         "order": 1, "file": file, "show_ingredients_table": False, "show_as_header": False},
        {**_step([_ing(f"Testöl {s}", "3")], "Backen", "Backen."), "order": 2}]})
    return await client.recipe(recipe_id)


def _row_ids(recipe: dict) -> list[tuple[int, list[int]]]:
    return [(st["id"], [i["id"] for i in st["ingredients"]]) for st in recipe["steps"]]


async def test_servings_update_leaves_every_row_as_it_is(client, tmp_path):
    from tandoor_mcp.snapshots import SnapshotStore

    before, store = await _set_up(client, uuid.uuid4().hex[:6]), SnapshotStore(tmp_path)
    plan = await _update(client, before["id"], store, lambda draft: {**draft, "servings": 2})
    assert plan.warnings == [] and plan.changes["recipe"] == {"servings": [1, 2]} and plan.changes["steps"] == []
    assert (await _save_plan(client, plan, store)).warnings == []
    assert (await client.recipe(before["id"]))["steps"] == before["steps"]
    # The amount is still the exact third, not the 0.3333 a GET shows.
    await client.add_to_shopping(before["id"], 9_000)
    [flour] = [float(e["amount"]) for e in await client.shopping_entries()
               if e["list_recipe_data"]["recipe"] == before["id"] and e["food"]["name"].startswith("Testmehl")]
    assert flour == pytest.approx(1_500, abs=0.01)


async def test_edited_rows_keep_their_ids_and_unmanaged_fields(client, tmp_path):
    from tandoor_mcp.snapshots import SnapshotStore

    s = uuid.uuid4().hex[:6]
    before, store = await _set_up(client, s), SnapshotStore(tmp_path)

    def edit(draft):
        copy, dough, _ = draft["steps"]
        flour, salt = dough["ingredients"]
        dough |= {"name": "Hefeteig", "time": 5, "ingredients": [
            {**salt, "note": "grob"}, {"food": f"Testhefe {s}", "amount": 1}, flour]}
        copy["factor"] = "3"
        return {**draft, "keywords": [f"Testneu {s}"], "steps": [dough, {"name": "Vorher", "instruction": " Heizen.  "}, copy]}

    plan = await _update(client, before["id"], store, edit)
    assert plan.warnings == [] and plan.changes["reordered"]
    result = await _save_plan(client, plan, store)
    assert result.warnings == [] and result.created_foods == [f"Testhefe {s}"]
    after = await client.recipe(before["id"])
    [(copy, [rice]), (dough, [flour, salt]), _] = _row_ids(before)
    [(first, [i1, yeast, i3]), (new, []), (third, [i4])] = _row_ids(after)
    assert (first, i1, i3, third, i4) == (dough, salt, flour, copy, rice) and new not in (copy, dough)
    step, was = after["steps"][0], before["steps"][1]
    assert (step["name"], step["time"], step["file"], step["show_ingredients_table"], step["show_as_header"]) == (
        "Hefeteig", 5, was["file"], False, False)
    assert [i["original_text"] for i in step["ingredients"]] == ["2 Salz", None, "1/3 g Mehl"]
    assert after["steps"][1]["show_ingredients_table"] is True and after["steps"][2]["ingredients"][0]["amount"] == 300


async def test_row_tandoor_drops_is_reported(client, tmp_path, monkeypatch):
    from tandoor_mcp.snapshots import SnapshotStore

    before, store = await _set_up(client, uuid.uuid4().hex[:6]), SnapshotStore(tmp_path)
    plan, update = await _update(client, before["id"], store, lambda draft: {**draft, "servings": 2}), client.update_recipe

    async def with_an_unknown_row(recipe_id, payload):
        payload["steps"][1]["ingredients"][0]["id"] = 999_999_999
        return await update(recipe_id, payload)

    monkeypatch.setattr(client, "update_recipe", with_an_unknown_row)
    result = await _save_plan(client, plan, store)
    assert len(result.warnings) == 1 and "Teig" in result.warnings[0] and result.snapshot_id in result.warnings[0]


@pytest.mark.parametrize("since", ["edited", "rows replaced"])
async def test_restore_brings_back_unmanaged_fields(client, tmp_path, since):
    from tandoor_mcp.planner import build_restore
    from tandoor_mcp.recipe import parse_recipe
    from tandoor_mcp.snapshots import SnapshotStore

    before, store = await _set_up(client, uuid.uuid4().hex[:6]), SnapshotStore(tmp_path)
    if since == "edited":  # the step with the file is gone, the last one shorter
        plan = await _update(client, before["id"], store, lambda draft: {**draft, "servings": 3, "steps": [
            {**draft["steps"][2], "ingredients": []}, draft["steps"][0]]})
        assert [w for w in plan.warnings if "Skizze" in w and "Teig" in w]
        snapshot_id = (await _save_plan(client, plan, store)).snapshot_id
    else:  # as version 1.0.0 did: no ids, and the unmanaged fields lost
        snapshot_id = store.write(before, "update", "p", "Portionen")
        fields = ("name", "instruction", "time", "order")
        await client.update_recipe(before["id"], {"steps": [{**{f: st[f] for f in fields}, "ingredients": [
            {f: i[f] for f in ("food", "unit", "amount", "note", "order", "is_header", "no_amount")}
            for i in st["ingredients"]]} for st in before["steps"]]})
    plan = await build_restore(parse_recipe(store.load(before["id"], snapshot_id)["recipe"]), client, before["id"])
    assert len(plan.warnings) == (since == "rows replaced")  # the import text of ingredients that are still there
    assert (await _save_plan(client, plan, store)).warnings == []
    after = await client.recipe(before["id"])

    def content(recipe: dict) -> list[dict]:
        # conversions repeat the amount unrounded; a snapshot holds it as shown, with 4 decimals.
        ignored = {"id", "conversions"} | ({"original_text"} if since == "rows replaced" else set())
        return [{**{k: v for k, v in st.items() if k != "id"}, "ingredients": [
            {k: v for k, v in i.items() if k not in ignored} for i in st["ingredients"]]} for st in recipe["steps"]]

    assert content(after) == content(before) and after["servings"] == before["servings"]


async def test_file_by_id(client):
    from tandoor_mcp.tandoor import TandoorNotFound

    file = await client._request("POST", "/api/user-file/", data={"name": "Testdatei"},
                                 files={"file": ("a.pdf", b"%PDF-1.4 test", "application/pdf")})
    assert (await client.file(file["id"]))["name"] == "Testdatei"
    with pytest.raises(TandoorNotFound):
        await client.file(999_999_999)


async def test_restore_finds_what_was_renamed_since(client, tmp_path):
    from tandoor_mcp.planner import build_restore
    from tandoor_mcp.recipe import parse_recipe
    from tandoor_mcp.snapshots import SnapshotStore

    s, store = uuid.uuid4().hex[:6], SnapshotStore(tmp_path)
    names = {"food": f"Testmehl {s}", "unit": f"Testbecher {s}", "keyword": f"Testwort {s}"}
    recipe_id = await _save(client, {"name": f"Testumbenannt {s}", "keywords": [names["keyword"]], "steps": [
        {"name": "Eins", "ingredients": [{"food": names["food"], "unit": names["unit"], "amount": 1}]}]})
    before = await client.recipe(recipe_id)
    plan = await _update(client, recipe_id, store, lambda draft: {
        **draft, "keywords": [], "steps": [{"name": "Zwei", "instruction": "Anders."}]})
    snapshot_id = (await _save_plan(client, plan, store)).snapshot_id
    for kind, name in names.items():
        [old_id] = _used(before, kind)
        await client._request("PATCH", f"/api/{kind}/{old_id}/", json={"name": f"{name} neu"})
        await client._request("POST", f"/api/{kind}/", json={"name": name})  # the old name now means something else
    plan = await build_restore(parse_recipe(store.load(recipe_id, snapshot_id)["recipe"]), client, recipe_id)
    summary = plan.summary()
    assert summary["unsure"] == summary["new"] == summary["new_keywords"] == []
    assert (await _save_plan(client, plan, store)).warnings == []
    after = await client.recipe(recipe_id)
    assert all(_used(after, kind) == _used(before, kind) for kind in names)
    for kind, name in names.items():
        assert (await client._request("GET", f"/api/{kind}/{_used(after, kind)[0]}/"))["name"] == f"{name} neu"
