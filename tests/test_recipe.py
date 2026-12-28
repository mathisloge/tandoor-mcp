import copy
from dataclasses import replace
from decimal import Decimal

import pytest

from fake_client import FakeClient
from recipe_fixtures import BASE, BOLOGNESE, LASAGNE, copy_json, drafted, header_json, ingredient_json
from tandoor_mcp.draft import BASE_KEYWORD, BaseRecipeStepIn, Draft
from tandoor_mcp.matching import Named
from tandoor_mcp.recipe import (Ingredient, Link, NotCopyable, NotEditable, Recipe, copy_step, draft_recipe,
                                 editable_draft, keyword_names, parse_recipe)

BECHAMEL = {
    "id": 31, "name": "Parmesan-Béchamel", "servings": 4,
    "steps": [
        {"name": "Mehlschwitze", "instruction": "Butter schmelzen, Mehl einrühren.", "time": 5, "order": 0,
         "step_recipe": None, "ingredients": [ingredient_json("Butter", 50), ingredient_json("Mehl", 40, order=1)]},
        {"name": "", "instruction": "Milch angießen, Parmesan unterrühren.", "time": 10, "order": 1,
         "step_recipe": None, "ingredients": [
             header_json("Zum Abschmecken"),
             ingredient_json("Milch", 500, "ml", order=1),
             ingredient_json("Muskatnuss", 0, None, order=2, no_amount=True),
             ingredient_json("Parmesan", 0.5, "Kugel/n", order=3),
         ]},
    ],
}


def _with_step(**fields) -> dict:
    """LASAGNE with only its plain step, changed."""
    return {**LASAGNE, "steps": [LASAGNE["steps"][1] | fields]}


# --- parsing ---------------------------------------------------------------------------------------------------

def test_steps_and_ingredients_follow_their_order_field():
    raw = {**BECHAMEL, "steps": [{**s, "ingredients": s["ingredients"][::-1]} for s in reversed(BECHAMEL["steps"])]}
    assert parse_recipe(raw) == parse_recipe(BECHAMEL)


def test_nulls_are_normalized():
    recipe = parse_recipe({"id": 1, "name": "A", "description": None, "servings_text": None, "working_time": None,
                           "waiting_time": None, "keywords": None,
                           "steps": [{"name": None, "instruction": None, "time": None, "ingredients": None}]})
    [step] = recipe.steps
    assert (recipe.description, recipe.servings_text, recipe.working_time, recipe.waiting_time, recipe.keywords) == \
        ("", "", 0, 0, ())
    assert (step.name, step.instruction, step.time, step.ingredients) == ("", "", 0, ())


@pytest.mark.parametrize("keywords,expected", [([BASE_KEYWORD], True), (["grundrezept"], True), (["Pasta"], False),
                                               ([], False)])
def test_base_recipe_is_told_by_its_keyword(keywords, expected):
    assert parse_recipe({**BOLOGNESE, "keywords": [{"name": k} for k in keywords]}).is_base_recipe is expected


def _link(instruction: str) -> Link | None:
    return parse_recipe(_with_step(instruction=instruction)).steps[0].link


@pytest.mark.parametrize("text", ["", "Zwiebeln schneiden.", "Text\n→ [X](/recipe/1) × 2", "→ [X](/recipe/abc) × 2"])
def test_no_link_in_other_text(text):
    assert _link(text) is None


@pytest.mark.parametrize("text,factor", [("× 0.5", "0.5"), ("× 1,25", "1.25"), ("× 1.25", "1.25")])
def test_link_line_accepts_both_separators(text, factor):
    assert _link(f"→ [Béchamel](/recipe/31) {text}") == Link("Béchamel", 31, Decimal(factor))


def test_has_copy_of():
    recipe = parse_recipe(LASAGNE)
    assert recipe.has_copy_of(12) and not recipe.has_copy_of(31)


@pytest.mark.parametrize("factor", ["0", "9999999999"])
def test_link_line_with_an_impossible_factor_is_plain_text(factor):
    assert _link(f"→ [Béchamel](/recipe/31) × {factor}") is None


def test_header_has_no_amount():
    header = parse_recipe(_with_step(ingredients=[header_json("Teig") | {"amount": 5}])).steps[0].ingredients[0]
    assert header.amount is None


# --- copies ----------------------------------------------------------------------------------------------------

def _copy(factor="1", name=None, base=BECHAMEL) -> dict:
    return copy_json(factor, name, base)


@pytest.mark.parametrize("factor,text", [("2", "× 2"), ("0,5", "× 0,5"), ("1", "× 1")])
def test_link_line_roundtrip(factor, text):
    instruction = _copy(factor)["instruction"]
    assert instruction.startswith(f"→ [Parmesan-Béchamel](/recipe/31) {text}\n\n")
    assert _link(instruction) == Link("Parmesan-Béchamel", 31, Decimal(factor.replace(",", ".")))


def test_copy_scales_amounts():
    amounts = {i["food"]["name"]: i["amount"] for i in _copy("2")["ingredients"] if i["food"]}
    assert amounts["Milch"] == "1000" and amounts["Butter"] == "100" and amounts["Parmesan"] == "1"
    assert _copy("2")["step_recipe"] is None


def test_copy_references_the_same_objects():
    milch = next(i for i in _copy()["ingredients"] if i["food"] and i["food"]["name"] == "Milch")
    assert milch["food"] == {"id": 1, "name": "Milch"} and milch["unit"] == {"id": 2, "name": "ml"}


@pytest.mark.parametrize("factor,name,expected", [
    ("1", None, "Parmesan-Béchamel"),
    ("2", None, "Parmesan-Béchamel (2×)"),
    ("0,5", None, "Parmesan-Béchamel (0,5×)"),
    ("2", "Béchamel", "Béchamel (2×)"),
])
def test_copy_name(factor, name, expected):
    assert _copy(factor, name)["name"] == expected


def test_copy_keeps_headers_and_no_amount():
    ings = _copy("2")["ingredients"]
    header = next(i for i in ings if i["is_header"])
    assert header["food"] is None and header["note"] == "Zum Abschmecken" and header["amount"] == "0"
    muskat = next(i for i in ings if i["food"] and i["food"]["name"] == "Muskatnuss")
    assert muskat["no_amount"] is True and muskat["amount"] == "0" and muskat["unit"] is None


def test_copy_ingredient_order_is_continuous():
    assert [i["order"] for i in _copy()["ingredients"]] == list(range(6))


def test_copy_instruction():
    assert _copy("2")["instruction"] == (
        "→ [Parmesan-Béchamel](/recipe/31) × 2\n\n"
        "**Mehlschwitze**\nButter schmelzen, Mehl einrühren.\n\n"
        "Milch angießen, Parmesan unterrühren."
    )


def test_copy_time_is_sum_of_base_step_times():
    assert _copy()["time"] == 15


def test_copy_takes_the_current_names():
    step = copy_step(BaseRecipeStepIn(base_recipe={"id": 31}), parse_recipe(BECHAMEL),
                     lambda kind, ref: Named(ref.id, f"{kind} {ref.name}"))
    butter, _, header, *_ = step.ingredients
    assert (butter.food, butter.unit) == (Named(1, "food Butter"), Named(2, "unit g")) and header.food is None


def test_base_with_step_recipe_is_not_copyable():
    base = {**BECHAMEL, "steps": [{**BECHAMEL["steps"][0], "step_recipe": 7}]}
    with pytest.raises(NotCopyable, match="Parmesan-Béchamel"):
        copy_step(BaseRecipeStepIn(base_recipe={"id": 31}), parse_recipe(base))


@pytest.mark.parametrize("amount,factor", [(-1, "1"), (5e9, "1"), (4e8, "3")])
def test_base_with_an_unusable_amount_is_not_copyable(amount, factor):
    base = {**BECHAMEL, "steps": [{**BECHAMEL["steps"][0], "ingredients": [ingredient_json("Mehl", amount)]}]}
    with pytest.raises(NotCopyable, match="Parmesan-Béchamel.*Mehl"):
        copy_step(BaseRecipeStepIn(base_recipe={"id": 31}, factor=factor), parse_recipe(base))


# --- from a draft to a payload ---------------------------------------------------------------------------------

def test_payload_of_a_draft_with_plain_and_base_steps():
    draft = Draft(name="lasagne", servings=4, description="Lecker", servings_text="Portionen", working_time=20,
                  waiting_time=40, keywords=["Pasta"], steps=[
        {"base_recipe": {"id": 31}, "factor": 2},
        {"name": "Schichten", "instruction": "Schichten.", "time": 5, "ingredients": [
            {"food": "lasagneplatte", "amount": 250, "unit": "gramm", "note": "trocken"},
            {"food": "Zum Belegen", "is_header": True},
            {"food": "salz"},
        ]},
    ])
    stored = {("food", "lasagneplatte"): Named(5, "Lasagneplatten"), ("unit", "gramm"): Named(6, "g"),
              ("food", "salz"): Named(None, "Salz")}
    copies = {0: copy_step(draft.steps[0], parse_recipe(BECHAMEL))}
    recipe = draft_recipe(draft, "Lasagne", [Named(8, "Pasta"), Named(None, "Neu")], copies,
                          lambda kind, name: stored[kind, name])
    payload = recipe.create_payload()
    [copied, plain] = payload.pop("steps")
    assert payload == {"name": "Lasagne", "description": "Lecker", "servings": 4, "servings_text": "Portionen",
                       "working_time": 20, "waiting_time": 40, "keywords": [{"id": 8, "name": "Pasta"}, {"name": "Neu"}],
                       "internal": True}
    assert copied["order"] == 0 and copied["name"] == "Parmesan-Béchamel (2×)"
    assert plain == {
        "name": "Schichten", "instruction": "Schichten.", "time": 5, "order": 1, "step_recipe": None,
        "ingredients": [
            {"food": {"id": 5, "name": "Lasagneplatten"}, "unit": {"id": 6, "name": "g"}, "amount": "250", "note": "trocken",
             "order": 0, "is_header": False, "no_amount": False},
            {"food": None, "unit": None, "amount": "0", "note": "Zum Belegen", "order": 1, "is_header": True,
             "no_amount": False},
            {"food": {"name": "Salz"}, "unit": None, "amount": "0", "note": "", "order": 2, "is_header": False,
             "no_amount": True}]}


def _rows() -> Recipe:
    return parse_recipe({**LASAGNE, "steps": [{
        "id": 7, "name": "Schichten", "instruction": "Schichten.", "order": 0, "show_ingredients_table": False,
        "file": {"id": 3, "name": "a.pdf", "preview": ""}, "ingredients": [
            ingredient_json("Mehl", 0.3333, id=70, original_text="1/3 g Mehl"), ingredient_json("Salz", 1, order=1, id=71)]}]})


def test_payload_of_unchanged_rows_is_only_their_ids_and_order():
    payload = _rows().update_payload(_rows())
    assert payload["steps"] == [{"id": 7, "order": 0, "ingredients": [{"id": 70, "order": 0}, {"id": 71, "order": 1}]}]
    assert "internal" not in payload and payload["servings"] == 4


def test_payload_of_changed_and_new_rows():
    """What changed is sent, the rest left out; a new row is always complete, or Tandoor fails halfway."""
    [step] = _rows().steps
    mehl, salz = step.ingredients
    new = replace(_rows(), steps=(replace(step, time=5, ingredients=(
        replace(salz, note="grob"), Ingredient(Named(9, "Zucker"), None, None, ""), replace(mehl, raw_amount=2))),))
    assert new.update_payload(_rows())["steps"] == [{"id": 7, "order": 0, "time": 5, "ingredients": [
        {"id": 71, "order": 0, "note": "grob"},
        {"food": {"id": 9, "name": "Zucker"}, "unit": None, "amount": "0", "note": "", "order": 1, "is_header": False,
         "no_amount": True},
        {"id": 70, "order": 2, "amount": "2"}]}]


def test_copy_takes_no_rows_and_unmanaged_fields_of_the_base_recipe():
    base = parse_recipe({**BASE, "steps": [{**BASE["steps"][0], "id": 1, "file": {"id": 3, "name": "a.pdf"}, "ingredients": [
        ingredient_json("Mehl", 1, id=70, original_text="1 g Mehl")]}]})
    step = copy_step(BaseRecipeStepIn(base_recipe={"id": 12}), base)
    assert (step.id, step.unmanaged, step.ingredients[0].id, step.ingredients[0].original_text) == (None, {}, None, "")


def test_keyword_names_include_the_base_keyword():
    draft = Draft(name="A", keywords=["Soße"], is_base_recipe=True, steps=[{}])
    assert keyword_names(draft) == keyword_names(draft, parse_recipe(BOLOGNESE)) == ["Soße", BASE_KEYWORD]
    assert keyword_names(draft, parse_recipe({**BOLOGNESE, "keywords": [{"name": "grundrezept"}]})) == ["Soße", "grundrezept"]
    draft.is_base_recipe = False
    assert keyword_names(draft, parse_recipe(BASE)) == ["Soße"]


# --- back to a draft -------------------------------------------------------------------------------------------

async def _editable(recipe: dict, *linked: dict) -> tuple[dict, list[str]]:
    """`linked`: the recipes that exist in Tandoor."""
    client = FakeClient()
    for r in linked:
        client.add_recipe(copy.deepcopy(r), base=False)
    return await editable_draft(parse_recipe(recipe), client)


async def test_plain_recipe_fields_and_ingredients():
    draft, warnings = await _editable(_with_step(ingredients=[
        ingredient_json("Lasagneplatten", 250), ingredient_json("Salz", 0, unit=None, order=1, no_amount=True)]))
    assert warnings == []
    assert {k: draft[k] for k in ("name", "description", "servings", "servings_text", "working_time", "waiting_time")} \
        == {"name": "Lasagne", "description": "", "servings": 4, "servings_text": "", "working_time": 30, "waiting_time": 0}
    assert draft["steps"] == [{"name": "Schichten", "instruction": "Schichten.", "time": 0, "ingredients": [
        {"food": "Lasagneplatten", "amount": "250", "unit": "g", "note": "", "is_header": False},
        {"food": "Salz", "amount": None, "unit": None, "note": "", "is_header": False},
    ]}]


async def test_base_keyword_becomes_flag():
    draft, _ = await _editable({**_with_step(), "keywords": [{"name": BASE_KEYWORD}, {"name": "Pasta"}]})
    assert draft["is_base_recipe"] is True and draft["keywords"] == ["Pasta"]


@pytest.mark.parametrize("step,reference", [
    (copy_json(), {"factor": "2"}),
    (copy_json(name="Soße"), {"factor": "2", "name": "Soße"}),
    (copy_json(factor="0,5"), {"factor": "0,5"}),
    (copy_json(factor="1"), {"factor": "1"}),
])
async def test_copy_becomes_base_recipe_reference(step, reference):
    draft, warnings = await _editable({**LASAGNE, "steps": [step]}, BASE)
    assert draft["steps"] == [{"base_recipe": {"id": 12}, **reference}] and warnings == []


async def test_renamed_base_recipe_drops_old_name():
    step = copy_json(base={**BASE, "name": "Bolo"})  # its link line names "Bolo" too
    assert step["name"] == "Bolo (2×)"
    draft, _ = await _editable({**LASAGNE, "steps": [step]}, BASE)
    assert draft["steps"][0] == {"base_recipe": {"id": 12}, "factor": "2"}


async def test_link_to_deleted_recipe_stays_plain_with_warning():
    draft, warnings = await _editable(LASAGNE)
    step = draft["steps"][0]
    assert "base_recipe" not in step and step["instruction"].startswith("→ [Bolognese](/recipe/12) × 2")
    assert step["ingredients"][0]["food"] == "Hackfleisch" and step["ingredients"][0]["amount"] == "1000"
    assert len(warnings) == 1 and "gelöscht" in warnings[0] and "Bolognese (2×)" in warnings[0]


async def test_link_to_non_base_recipe_stays_plain_with_warning():
    draft, warnings = await _editable(LASAGNE, BOLOGNESE)
    assert "base_recipe" not in draft["steps"][0]
    assert len(warnings) == 1 and "kein Grundrezept mehr" in warnings[0]


def test_literal_draft_keeps_copies_as_plain_steps():
    draft = parse_recipe(LASAGNE).literal_draft()
    assert draft["steps"][0]["instruction"].startswith("→ [Bolognese](/recipe/12) × 2")
    assert "base_recipe" not in draft["steps"][0]


async def test_header_ingredient():
    draft, _ = await _editable(_with_step(ingredients=[header_json("Für die Soße")]))
    assert draft["steps"][0]["ingredients"] == [
        {"food": "Für die Soße", "amount": None, "unit": None, "note": "", "is_header": True}]


async def test_long_decimal_amount_is_kept_exactly():
    draft, _ = await _editable(_with_step(ingredients=[ingredient_json("Zucker", 0.3333333333333333)]))
    assert draft["steps"][0]["ingredients"][0]["amount"] == "0.3333333333333333"


@pytest.mark.parametrize("fields,message", [
    ({"step_recipe": 12}, "Schichten.*step_recipe"),
    ({"ingredients": [ingredient_json("x", 1) | {"food": None}]}, "Zutat ohne Lebensmittel"),
    ({"ingredients": [header_json("")]}, "Zwischenüberschrift ohne Text"),
    ({"ingredients": [header_json(None)]}, "Zwischenüberschrift ohne Text"),
    ({"ingredients": [header_json("  ")]}, "Zwischenüberschrift ohne Text"),
    ({"ingredients": [ingredient_json("Mehl", -1)]}, "Mehl.*negative Menge"),
    ({"ingredients": [ingredient_json("Mehl", 5e9)]}, "Mehl.*Menge zu groß"),
    ({"name": "", "step_recipe": 12}, "Schritt 1 bindet"),
])
async def test_not_editable(fields, message):
    with pytest.raises(NotEditable, match=message):
        await _editable(_with_step(**fields))
    with pytest.raises(NotEditable, match=message):
        parse_recipe(_with_step(**fields)).literal_draft()


async def test_recipe_without_steps_is_not_editable():
    with pytest.raises(NotEditable, match="keine Schritte"):
        await _editable({**LASAGNE, "steps": []})


async def test_base_recipe_with_a_copy_is_not_editable():
    with pytest.raises(NotEditable, match="Ein Grundrezept darf keine anderen Grundrezepte einbinden"):
        await _editable({**LASAGNE, "keywords": [{"name": BASE_KEYWORD}]}, BASE)


async def test_whatever_else_a_draft_rejects_is_not_editable():
    recipe = {**LASAGNE, "servings": -1}
    with pytest.raises(NotEditable, match="Entwurf: ungültiger Wert für servings$"):
        await _editable(recipe)
    with pytest.raises(NotEditable, match="Entwurf: ungültiger Wert für servings$"):
        parse_recipe(recipe).literal_draft()


async def test_zero_servings_become_one():
    assert (await _editable({**_with_step(), "servings": 0}))[0]["servings"] == 1


async def test_draft_validates():
    Draft(**(await _editable(LASAGNE, BASE))[0])
    Draft(**parse_recipe(LASAGNE).literal_draft())


async def test_links_are_fetched_once():
    class Counting(FakeClient):
        calls: list[int] = []

        async def recipe(self, recipe_id):
            self.calls.append(recipe_id)
            return await super().recipe(recipe_id)

    client = Counting()
    client.add_recipe(copy.deepcopy(BOLOGNESE))
    recipe = {**LASAGNE, "steps": [copy_json(order=0), copy_json(factor="1", order=1), copy_json(order=2) | {
        "instruction": "→ [Gibt es nicht](/recipe/77) × 1"}]}
    draft, warnings = await editable_draft(parse_recipe(recipe), client)
    assert sorted(client.calls) == [12, 77]
    assert [s.get("base_recipe") for s in draft["steps"]] == [{"id": 12}, {"id": 12}, None]
    assert len(warnings) == 1


# --- read-only view --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ingredient,text", [
    (ingredient_json("Mehl", 250.0, note="fein"), "250 g Mehl (fein)"),
    (ingredient_json("Mehl", 0.3333333333333333), "0.333333 g Mehl"),
    (ingredient_json("Mehl", "250.50"), "250.50 g Mehl"),
    (ingredient_json("Ei", 0.0, None), "Ei"),
    (ingredient_json("Salz", 5, None, no_amount=True), "Salz"),
    (header_json("Für den Teig"), "## Für den Teig"),
    (header_json(None), "## "),
    (ingredient_json("Mehl", -1), "-1 g Mehl"),  # no draft could hold it, but it can still be listed
])
def test_readable_ingredient(ingredient, text):
    assert parse_recipe(_with_step(ingredients=[ingredient])).steps[0].ingredients[0].readable() == text


def test_readable_recipe():
    assert parse_recipe(_with_step()).readable() == {
        "name": "Lasagne", "servings": 4, "keywords": ["Pasta"],
        "steps": [{"name": "Schichten", "instruction": "Schichten.", "ingredients": ["250 g Lasagneplatten"]}]}
