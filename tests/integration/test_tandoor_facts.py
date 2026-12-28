"""What Tandoor 2.7.12 does with a recipe PATCH: the facts an in-place update relies on, without any connector logic.

    ./run-integration.sh tests/integration/test_tandoor_facts.py

A failure after a Tandoor upgrade means that updating recipes in place has to be checked again.
"""

import os
import uuid

import httpx
import pytest

from tandoor_mcp.tandoor import TandoorClient, TandoorError

URL = os.environ.get("TEST_TANDOOR_URL")
TOKEN = os.environ.get("TEST_TANDOOR_TOKEN")
TEST_SPACE = "mcp-test"
HOST = os.environ.get("TEST_TANDOOR_HOST")  # see TandoorClient(host=…)
UNKNOWN_ID = 999_999_999

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (URL and TOKEN), reason="TEST_TANDOOR_URL/TEST_TANDOOR_TOKEN not set"),
]


@pytest.fixture(scope="module", autouse=True)
def only_in_test_space():
    """Runs before any test writes: abort the whole session unless the token's active space is the test space."""
    r = httpx.get(f"{URL.rstrip('/')}/api/space/current/", timeout=20,
                  headers={"Authorization": f"Bearer {TOKEN}", **({"Host": HOST} if HOST else {})})
    r.raise_for_status()
    if (name := r.json().get("name")) != TEST_SPACE:
        pytest.exit(f"refusing to run: token's active Tandoor space is {name!r}, not {TEST_SPACE!r}", returncode=2)


@pytest.fixture
async def client():
    c = TandoorClient(URL, TOKEN, host=HOST)
    yield c
    await c.aclose()


@pytest.fixture
def s() -> str:
    """Suffix that keeps the names of one test apart from all others."""
    return uuid.uuid4().hex[:6]


def _ing(food: str | dict, amount: float | str = 1, order: int = 0, **extra) -> dict:
    return {"food": {"name": food} if isinstance(food, str) else food, "unit": None, "amount": amount, "order": order,
            **extra}


def _step(name: str, *ingredients: dict, order: int = 0, **extra) -> dict:
    return {"name": name, "instruction": f"Anleitung {name}", "order": order, "ingredients": list(ingredients), **extra}


async def _two_steps(client, s: str) -> dict:
    """Step Eins with ingredients A and B, step Zwei with C."""
    return await client.create_recipe({"name": f"Testfakten {s}", "servings": 2, "steps": [
        _step("Eins", _ing(f"A {s}", 1, 0), _ing(f"B {s}", 2, 1), order=0),
        _step("Zwei", _ing(f"C {s}", 3, 0), order=1),
    ]})


async def _upload(client, name: str) -> dict:
    return await client._request("POST", "/api/user-file/", data={"name": name},
                                 files={"file": (f"{name}.pdf", b"%PDF-1.4 test", "application/pdf")})


def _ids(recipe: dict) -> list[tuple[int, list[int]]]:
    return [(st["id"], [i["id"] for i in st["ingredients"]]) for st in recipe["steps"]]


def _keep(recipe: dict) -> list[dict]:
    """Every step and ingredient named by nothing but its id."""
    return [{"id": step, "ingredients": [{"id": i} for i in ingredients]} for step, ingredients in _ids(recipe)]


async def _patch_steps(client, recipe: dict, steps: list[dict]) -> dict:
    """The recipe as a fresh GET shows it after the PATCH."""
    await client.update_recipe(recipe["id"], {"steps": steps})
    return await client.recipe(recipe["id"])


async def _name(client, kind: str, object_id: int) -> str:
    return (await client._request("GET", f"/api/{kind}/{object_id}/"))["name"]


# --- rows with and without ids


async def _with_unmanaged_fields(client, s: str) -> tuple[dict, dict]:
    file = await _upload(client, f"Datei {s}")
    recipe = await client.create_recipe({"name": f"Testfakten {s}", "servings": 2, "steps": [
        _step("Eins", _ing(f"A {s}", 1, original_text="1 A, gehackt"), file=file, time=7,
              show_ingredients_table=False, show_as_header=False)]})
    step = recipe["steps"][0]
    assert (step["file"]["id"], step["show_ingredients_table"], step["show_as_header"]) == (file["id"], False, False)
    assert step["ingredients"][0]["original_text"] == "1 A, gehackt"
    return recipe, file


async def test_rows_with_ids_keep_ids_and_omitted_fields(client, s):
    recipe, file = await _with_unmanaged_fields(client, s)
    [(step_id, [ingredient_id])] = _ids(recipe)
    after = await _patch_steps(client, recipe, [
        {"id": step_id, "name": "Neu", "instruction": "Neu.", "order": 0,
         "ingredients": [{"id": ingredient_id, "amount": 5, "note": "fein", "order": 0}]}])
    assert _ids(after) == _ids(recipe)
    step, ingredient = after["steps"][0], after["steps"][0]["ingredients"][0]
    assert (step["name"], step["instruction"], ingredient["amount"], ingredient["note"]) == ("Neu", "Neu.", 5, "fein")
    assert (step["show_ingredients_table"], step["show_as_header"], step["time"]) == (False, False, 7)
    assert step["file"]["id"] == file["id"]
    assert ingredient["original_text"] == "1 A, gehackt"
    assert ingredient["food"]["name"] == f"A {s}"


async def test_rows_without_ids_are_replaced_and_lose_omitted_fields(client, s):
    recipe, _ = await _with_unmanaged_fields(client, s)
    after = await _patch_steps(client, recipe, [_step("Eins", _ing(f"A {s}", 1))])
    [(old_step, [old_ingredient])], [(new_step, [new_ingredient])] = _ids(recipe), _ids(after)
    assert new_step != old_step and new_ingredient != old_ingredient
    step = after["steps"][0]
    assert (step["show_ingredients_table"], step["show_as_header"], step["time"], step["file"]) == (True, True, 0, None)
    assert step["ingredients"][0]["original_text"] is None


async def test_step_without_ingredients_key_keeps_them_and_empty_list_removes_them(client, s):
    recipe = await _two_steps(client, s)
    [(one, _), (two, _)] = _ids(recipe)
    after = await _patch_steps(client, recipe, [{"id": one}, {"id": two, "ingredients": []}])
    assert _ids(after) == [_ids(recipe)[0], (two, [])]


async def _shopping_amount(client, recipe_id: int, servings: int) -> float:
    """GET of a recipe rounds amounts to 4 decimals; a shopping list scaled up shows the stored ones."""
    await client.add_to_shopping(recipe_id, servings)
    [entry] = [e for e in await client.shopping_entries() if e["list_recipe_data"]["recipe"] == recipe_id]
    return float(entry["amount"])


@pytest.mark.parametrize("send_amount, scaled", [(False, 3_000), (True, 2_999.7)])
async def test_omitted_amount_keeps_the_precision_a_get_rounds_away(client, s, send_amount, scaled):
    recipe = await client.create_recipe({"name": f"Testfakten {s}", "servings": 1, "steps": [
        _step("Eins", _ing(f"A {s}", "0.3333333333333333"))]})
    [(step_id, [ingredient_id])] = _ids(recipe)
    shown = (await client.recipe(recipe["id"]))["steps"][0]["ingredients"][0]["amount"]
    assert shown == 0.3333
    ingredient = {"id": ingredient_id, "note": "neu", **({"amount": shown} if send_amount else {})}
    await _patch_steps(client, recipe, [{"id": step_id, "ingredients": [ingredient]}])
    assert await _shopping_amount(client, recipe["id"], 9_000) == pytest.approx(scaled, abs=0.01)


async def test_left_out_rows_disappear_and_the_others_keep_their_ids(client, s):
    recipe = await _two_steps(client, s)
    [(one, [a, b]), (two, [c])] = _ids(recipe)
    after = await _patch_steps(client, recipe, [{"id": one, "ingredients": [{"id": b}]}, {"id": two}])
    assert _ids(after) == [(one, [b]), (two, [c])]
    after = await _patch_steps(client, recipe, [{"id": two}])
    assert _ids(after) == [(two, [c])]
    # Detached, not deleted: its id is still accepted and brings the step back as it was.
    after = await _patch_steps(client, recipe, [{"id": one}, {"id": two}])
    assert _ids(after) == [(one, [b]), (two, [c])]
    assert after["steps"][0]["name"] == "Eins"


@pytest.mark.parametrize("row_id", [UNKNOWN_ID, None])
async def test_rows_with_an_unknown_or_null_id_are_silently_dropped(client, s, row_id):
    recipe = await _two_steps(client, s)
    steps = _keep(recipe)
    steps[0]["ingredients"].append({"id": row_id, **_ing(f"D {s}", 4, 2)})
    steps.append({"id": row_id, **_step("Drei", _ing(f"E {s}", 5), order=2)})
    after = await _patch_steps(client, recipe, steps)  # no error: HTTP 200
    assert _ids(after) == _ids(recipe)
    assert not {f"D {s}", f"E {s}"} & {f.name for f in await client.foods()}


async def test_step_id_of_another_recipe_is_accepted_and_then_shared(client, s):
    recipe, other = await _two_steps(client, s), await _two_steps(client, f"{s} b")
    foreign = _ids(other)[0][0]
    after = await _patch_steps(client, recipe, [*_keep(recipe), {"id": foreign, "name": "Geteilt", "order": 5}])
    assert foreign in [i for i, _ in _ids(after)]
    assert {st["id"]: st["name"] for st in (await client.recipe(other["id"]))["steps"]}[foreign] == "Geteilt"


async def test_new_rows_among_existing_ones(client, s):
    recipe = await _two_steps(client, s)
    [(one, [a, b]), (two, [c])] = _ids(recipe)
    after = await _patch_steps(client, recipe, [
        {"id": one, "order": 0, "ingredients": [
            {"id": a, "order": 0}, _ing(f"Neu {s}", 9, 1), {"id": b, "order": 2}]},
        _step("Dazwischen", _ing(f"Neu {s}", 8), order=1),
        {"id": two, "order": 2},
    ])
    [(s1, [i1, i2, i3]), (s2, [_]), (s3, i4)] = _ids(after)
    assert (s1, i1, i3, s3, i4) == (one, a, b, two, [c])
    assert s2 not in (one, two) and i2 not in (a, b, c)
    assert after["steps"][0]["ingredients"][1]["food"]["name"] == f"Neu {s}"


@pytest.mark.parametrize("source, target", [(0, 1), (1, 0)])
async def test_ingredient_moves_between_steps_by_its_id(client, s, source, target):
    recipe = await _two_steps(client, s)
    steps = _keep(recipe)
    moved = steps[source]["ingredients"].pop(0)
    steps[target]["ingredients"].append({**moved, "order": 9})
    expected = [(st["id"], [i["id"] for i in st["ingredients"]]) for st in steps]
    assert _ids(await _patch_steps(client, recipe, steps)) == expected


async def test_order_field_decides_not_the_position_in_the_list(client, s):
    recipe = await _two_steps(client, s)
    [(one, [a, b]), (two, [c])] = _ids(recipe)
    assert _ids(await _patch_steps(client, recipe, _keep(recipe)[::-1])) == _ids(recipe)
    after = await _patch_steps(client, recipe, [
        {"id": one, "order": 1, "ingredients": [{"id": a, "order": 1}, {"id": b, "order": 0}]}, {"id": two, "order": 0}])
    assert _ids(after) == [(two, [c]), (one, [b, a])]


# --- food, unit and keyword by id


async def _near_duplicates(client, kind: str, s: str) -> tuple[dict, dict]:
    first, second = {"food": (f"Sahne {s}", f"sahne {s}"), "unit": (f"Stk {s}", f"Stk {s}."),
                     "keyword": (f"Comfort Food {s}", f"Comfort-Food {s}")}[kind]
    a = await client._request("POST", f"/api/{kind}/", json={"name": first})
    # Creating "sahne" next to "Sahne" returns "Sahne"; a rename gets past that.
    b = await client._request("POST", f"/api/{kind}/", json={"name": f"Vorläufig {s}"})
    b = await client._request("PATCH", f"/api/{kind}/{b['id']}/", json={"name": second})
    assert a["id"] != b["id"] and (a["name"], b["name"]) == (first, second)
    return a, b


def _ref(o: dict, **changes) -> dict:
    return {"id": o["id"], "name": o["name"], **changes}


async def _recipe_with(client, s: str, kind: str, ref: dict) -> dict:
    ingredient = _ing(f"Mehl {s}")
    if kind != "keyword":
        ingredient[kind] = ref
    return await client.create_recipe({"name": f"Testfakten {s}", "servings": 1, "steps": [_step("Eins", ingredient)],
                                       "keywords": [ref] if kind == "keyword" else []})


async def _patch_ref(client, recipe: dict, kind: str, ref: dict) -> dict:
    if kind == "keyword":
        await client.update_recipe(recipe["id"], {"keywords": [ref]})
    else:
        steps = _keep(recipe)
        steps[0]["ingredients"][0][kind] = ref
        await client.update_recipe(recipe["id"], {"steps": steps})
    return await client.recipe(recipe["id"])


def _used(recipe: dict, kind: str) -> dict:
    return recipe["keywords"][0] if kind == "keyword" else recipe["steps"][0]["ingredients"][0][kind]


KINDS = pytest.mark.parametrize("kind", ["food", "unit", "keyword"])


@KINDS
async def test_id_picks_between_near_duplicates(client, s, kind):
    a, b = await _near_duplicates(client, kind, s)
    for first, second in ((a, b), (b, a)):
        recipe = await _recipe_with(client, s, kind, _ref(first))
        assert _used(recipe, kind)["id"] == first["id"]
        assert _used(await _patch_ref(client, recipe, kind, _ref(second)), kind)["id"] == second["id"]
    assert (await _name(client, kind, a["id"]), await _name(client, kind, b["id"])) == (a["name"], b["name"])


@KINDS
async def test_id_with_a_different_name_renames_the_object(client, s, kind):
    a, _ = await _near_duplicates(client, kind, s)
    recipe = await _recipe_with(client, s, kind, _ref(a))
    after = await _patch_ref(client, recipe, kind, _ref(a, name=f"Umbenannt {s}"))
    assert _used(after, kind)["id"] == a["id"]
    assert await _name(client, kind, a["id"]) == f"Umbenannt {s}"


@KINDS
async def test_id_and_name_leave_the_other_fields_of_the_object_alone(client, s, kind):
    a, _ = await _near_duplicates(client, kind, s)
    extra = {"name": a["name"], "description": "bleibt", **({} if kind == "keyword" else {"plural_name": f"Mehrzahl {s}"})}
    await client._request("PATCH", f"/api/{kind}/{a['id']}/", json=extra)
    before = await client._request("GET", f"/api/{kind}/{a['id']}/")
    recipe = await _recipe_with(client, s, kind, _ref(a))
    await _patch_ref(client, recipe, kind, _ref(a))
    after = await client._request("GET", f"/api/{kind}/{a['id']}/")
    assert {k: v for k, v in after.items() if k != "updated_at"} == {k: v for k, v in before.items() if k != "updated_at"}


@pytest.mark.parametrize("kind", ["food", "unit"])
async def test_unknown_food_or_unit_id_on_an_existing_ingredient_is_ignored(client, s, kind):
    a, b = await _near_duplicates(client, kind, s)
    recipe = await _recipe_with(client, s, kind, _ref(a))
    after = await _patch_ref(client, recipe, kind, {"id": UNKNOWN_ID, "name": b["name"]})
    assert _used(after, kind)["id"] == a["id"]


@pytest.mark.parametrize("kind", ["food", "unit"])
async def test_unknown_food_or_unit_id_on_a_new_ingredient_is_refused(client, s, kind):
    recipe = await _two_steps(client, s)
    steps = _keep(recipe)
    steps[1]["ingredients"].append({**_ing(f"A {s}"), kind: {"id": UNKNOWN_ID, "name": f"A {s}"}})
    with pytest.raises(TandoorError, match=f"HTTP 400.*{kind}"):
        await client.update_recipe(recipe["id"], {"steps": steps})


async def test_unknown_keyword_id_is_silently_dropped(client, s):
    a, _ = await _near_duplicates(client, "keyword", s)
    recipe = await _recipe_with(client, s, "keyword", _ref(a))
    await client.update_recipe(recipe["id"], {"keywords": [_ref(a), {"id": UNKNOWN_ID, "name": f"Neu {s}"}]})
    assert [k["id"] for k in (await client.recipe(recipe["id"]))["keywords"]] == [a["id"]]


# --- failing halfway


async def test_invalid_value_in_a_later_step_changes_nothing(client, s):
    recipe = await _two_steps(client, s)
    before = await client.recipe(recipe["id"])
    steps = _keep(recipe)
    steps[0]["name"] = "Geändert"
    steps[1]["ingredients"][0]["amount"] = "viel"
    with pytest.raises(TandoorError, match="HTTP 400"):
        await client.update_recipe(recipe["id"], {"name": f"Geändert {s}", "steps": steps})
    assert await client.recipe(recipe["id"]) == before


@pytest.mark.parametrize("missing", ["food", "unit", "amount"])
async def test_missing_field_of_a_new_row_in_a_later_step_leaves_a_half_written_recipe(client, s, missing):
    """A PATCH does not check required fields up front, only when it reaches the new row, and nothing is rolled back."""
    recipe = await _two_steps(client, s)
    [(one, [a, b]), (two, [c])] = _ids(recipe)
    new = _ing(f"D {s}")
    del new[missing]
    with pytest.raises(TandoorError, match=f"HTTP 400.*{missing}"):
        await client.update_recipe(recipe["id"], {"name": f"Geändert {s}", "steps": [
            {"id": one, "name": "Geändert", "ingredients": [{"id": a, "amount": 100}]},
            {"id": two, "name": "Auch geändert", "ingredients": [{"id": c, "amount": 300}, new]}]})
    after = await client.recipe(recipe["id"])
    assert after["name"] == f"Geändert {s}"
    assert _ids(after) == [(one, [a]), (two, [c])]
    assert [st["name"] for st in after["steps"]] == ["Geändert", "Auch geändert"]
    assert [i["amount"] for st in after["steps"] for i in st["ingredients"]] == [100, 300]


async def test_minimal_new_rows(client, s):
    """What a new row needs, and the defaults of the rest."""
    recipe = await _two_steps(client, s)
    after = await _patch_steps(client, recipe, [
        *_keep(recipe), {"order": 2, "ingredients": [{"food": {"name": f"D {s}"}, "unit": None, "amount": 1}]}])
    step = after["steps"][2]
    assert (step["name"], step["instruction"], step["time"], step["file"], step["step_recipe"]) == ("", "", 0, None, None)
    ingredient = step["ingredients"][0]
    assert (ingredient["order"], ingredient["note"], ingredient["is_header"], ingredient["no_amount"]) == (
        0, None, False, False)


@KINDS
async def test_renaming_onto_an_existing_name_fails(client, s, kind):
    a, b = await _near_duplicates(client, kind, s)
    recipe = await _recipe_with(client, s, kind, _ref(a))
    with pytest.raises(TandoorError, match="HTTP 500"):
        await _patch_ref(client, recipe, kind, _ref(a, name=b["name"]))
    assert await _name(client, kind, a["id"]) == a["name"]


# --- step file and original_text


async def test_null_clears_the_file_of_a_step(client, s):
    recipe, _ = await _with_unmanaged_fields(client, s)
    steps = _keep(recipe)
    steps[0]["file"] = None
    assert (await _patch_steps(client, recipe, steps))["steps"][0]["file"] is None


async def test_file_can_be_sent_back_as_id_and_name(client, s):
    recipe, file = await _with_unmanaged_fields(client, s)
    ref = _ref(recipe["steps"][0]["file"])
    cleared = _keep(recipe)
    cleared[0]["file"] = None
    await _patch_steps(client, recipe, cleared)
    steps = _keep(recipe)
    steps[0]["file"] = ref
    steps.append(_step("Neu", order=1, file=ref))
    after = await _patch_steps(client, recipe, steps)
    assert [st["file"]["id"] for st in after["steps"]] == [file["id"], file["id"]]
    assert [st["file"]["name"] for st in after["steps"]] == [file["name"], file["name"]]


async def test_unknown_file_id_is_silently_dropped(client, s):
    recipe, file = await _with_unmanaged_fields(client, s)
    steps = _keep(recipe)
    steps[0]["file"] = {"id": UNKNOWN_ID, "name": "weg"}
    steps.append(_step("Neu", order=1, file={"id": UNKNOWN_ID, "name": "weg"}))
    after = await _patch_steps(client, recipe, steps)
    assert after["steps"][0]["file"]["id"] == file["id"]
    assert after["steps"][1]["file"] is None


async def test_original_text_is_written_on_new_rows_only(client, s):
    recipe, _ = await _with_unmanaged_fields(client, s)
    steps = _keep(recipe)
    steps[0]["ingredients"][0]["original_text"] = "überschrieben"
    steps[0]["ingredients"].append(_ing(f"B {s}", 2, 1, original_text="2 B"))
    after = await _patch_steps(client, recipe, steps)
    assert [i["original_text"] for i in after["steps"][0]["ingredients"]] == ["1 A, gehackt", "2 B"]


# --- answer of the PATCH


async def test_patch_answer_equals_a_following_get(client, s):
    """Rows kept, changed, moved, added, removed and reordered, an embedded recipe and a file, all in one PATCH."""
    base = await _two_steps(client, f"{s} b")
    file = await _upload(client, f"Datei {s}")
    word = await client._request("POST", "/api/keyword/", json={"name": f"Wort {s}"})
    recipe = await _two_steps(client, s)
    [(one, [a, b]), (two, [c])] = _ids(recipe)
    answer = await client.update_recipe(recipe["id"], {"name": f"Neu {s}", "keywords": [_ref(word)], "steps": [
        {"id": one, "order": 2, "ingredients": [
            {"id": b, "order": 1, "amount": "0.3333333333333333", "food": _ref(recipe["steps"][1]["ingredients"][0]["food"])}]},
        {"id": two, "order": 1, "file": _ref(file), "ingredients": [{"id": c, "order": 1}, {"id": a, "order": 0}]},
        _step("Neu", _ing(f"D {s}", 1, 1), _ing(f"E {s}", 1, 0), order=0, step_recipe=base["id"]),
    ]})
    got = await client.recipe(recipe["id"])
    assert _ids(got)[1:] == [(two, [a, c]), (one, [b])]
    assert [i["food"]["name"] for i in got["steps"][0]["ingredients"]] == [f"E {s}", f"D {s}"]
    assert got["steps"][2]["ingredients"][0]["food"]["name"] == f"C {s}"
    for ingredient in [i for st in got["steps"] for i in st["ingredients"]]:
        assert ingredient.pop("checked") is False  # the one field a PATCH answer leaves out
    assert answer == got
