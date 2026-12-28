import copy

import pytest

from fake_client import FakeClient
from tandoor_mcp.draft import BASE_KEYWORD, BaseRecipeStepIn, Draft
from tandoor_mcp.editable import NotEditable, editable_recipe, recipe_to_draft
from tandoor_mcp.expand import expand_base_step
from test_planner import BOLOGNESE

BASE = {**BOLOGNESE, "keywords": [{"name": BASE_KEYWORD}]}


def _ing(food, amount, unit="g", order=0, **kw):
    return {"food": {"id": 1, "name": food}, "unit": {"id": 2, "name": unit} if unit else None, "amount": amount,
            "note": None, "order": order, "is_header": False, "no_amount": False, **kw}


def _copy_step(factor="2", name=None, base=BASE, order=0):
    return {**expand_base_step(BaseRecipeStepIn(base_recipe={"id": base["id"]}, factor=factor, name=name), base, order),
            "id": 900 + order}


LASAGNE = {
    "id": 40, "name": "Lasagne", "description": None, "servings": 4, "servings_text": None, "working_time": 30,
    "waiting_time": None, "keywords": [{"name": "Pasta"}], "updated_at": "2026-11-01T10:00:00+01:00",
    "steps": [_copy_step(),
              {"id": 950, "name": "Schichten", "instruction": "Schichten.", "time": None, "order": 1, "step_recipe": None,
               "ingredients": [_ing("Lasagneplatten", 250)]}],
}


def test_plain_recipe_fields_and_ingredients():
    recipe = {**LASAGNE, "steps": [LASAGNE["steps"][1] | {"ingredients": [
        _ing("Lasagneplatten", 250), _ing("Salz", 0, unit=None, order=1, no_amount=True)]}]}
    draft, warnings = recipe_to_draft(recipe, {})
    assert warnings == []
    assert {k: draft[k] for k in ("name", "description", "servings", "servings_text", "working_time", "waiting_time")} \
        == {"name": "Lasagne", "description": "", "servings": 4, "servings_text": "", "working_time": 30, "waiting_time": 0}
    assert draft["steps"] == [{"name": "Schichten", "instruction": "Schichten.", "time": 0, "ingredients": [
        {"food": "Lasagneplatten", "amount": "250", "unit": "g", "note": "", "is_header": False},
        {"food": "Salz", "amount": None, "unit": None, "note": "", "is_header": False},
    ]}]


def test_base_keyword_becomes_flag():
    draft, _ = recipe_to_draft({**LASAGNE, "steps": LASAGNE["steps"][1:],
                                "keywords": [{"name": BASE_KEYWORD}, {"name": "Pasta"}]}, {})
    assert draft["is_base_recipe"] is True and draft["keywords"] == ["Pasta"]


def test_copy_becomes_base_recipe_reference():
    draft, warnings = recipe_to_draft(LASAGNE, {12: BASE})
    assert draft["steps"][0] == {"base_recipe": {"id": 12}, "factor": "2"}
    assert warnings == []


def test_copy_with_own_name_keeps_it():
    recipe = {**LASAGNE, "steps": [_copy_step(name="Soße")]}
    assert recipe_to_draft(recipe, {12: BASE})[0]["steps"][0] == {"base_recipe": {"id": 12}, "factor": "2", "name": "Soße"}


def test_fractional_factor():
    recipe = {**LASAGNE, "steps": [_copy_step(factor="0,5")]}
    assert recipe_to_draft(recipe, {12: BASE})[0]["steps"][0] == {"base_recipe": {"id": 12}, "factor": "0,5"}


def test_renamed_base_recipe_drops_old_name():
    old = {**BASE, "name": "Bolo"}
    recipe = {**LASAGNE, "steps": [_copy_step(base=old)]}  # step "Bolo (2×)", link line names "Bolo"
    assert recipe["steps"][0]["name"] == "Bolo (2×)"
    assert recipe_to_draft(recipe, {12: BASE})[0]["steps"][0] == {"base_recipe": {"id": 12}, "factor": "2"}


def test_link_to_deleted_recipe_stays_plain_with_warning():
    draft, warnings = recipe_to_draft(LASAGNE, {12: None})
    step = draft["steps"][0]
    assert "base_recipe" not in step and step["instruction"].startswith("→ [Bolognese](/recipe/12) × 2")
    assert step["ingredients"][0]["food"] == "Hackfleisch" and step["ingredients"][0]["amount"] == "1000"
    assert len(warnings) == 1 and "gelöscht" in warnings[0] and "Bolognese (2×)" in warnings[0]


def test_link_to_non_base_recipe_stays_plain_with_warning():
    draft, warnings = recipe_to_draft(LASAGNE, {12: {**BASE, "keywords": []}})
    assert "base_recipe" not in draft["steps"][0]
    assert len(warnings) == 1 and "kein Grundrezept mehr" in warnings[0]


def test_literal_keeps_copies_as_plain_steps():
    draft, warnings = recipe_to_draft(LASAGNE, {}, literal=True)
    assert draft["steps"][0]["instruction"].startswith("→ [Bolognese](/recipe/12) × 2")
    assert warnings == []


def test_header_ingredient():
    header = {"food": None, "unit": None, "amount": 0, "note": "Für die Soße", "order": 0, "is_header": True,
              "no_amount": False}
    recipe = {**LASAGNE, "steps": [LASAGNE["steps"][1] | {"ingredients": [header]}]}
    assert recipe_to_draft(recipe, {})[0]["steps"][0]["ingredients"] == [
        {"food": "Für die Soße", "amount": None, "unit": None, "note": "", "is_header": True}]


def test_ingredients_follow_order_field():
    recipe = {**LASAGNE, "steps": [LASAGNE["steps"][1] | {"ingredients": [_ing("B", 1, order=1), _ing("A", 1, order=0)]}]}
    assert [i["food"] for i in recipe_to_draft(recipe, {})[0]["steps"][0]["ingredients"]] == ["A", "B"]


def test_long_decimal_amount_is_kept_exactly():
    recipe = {**LASAGNE, "steps": [LASAGNE["steps"][1] | {"ingredients": [_ing("Zucker", 0.3333333333333333)]}]}
    assert recipe_to_draft(recipe, {})[0]["steps"][0]["ingredients"][0]["amount"] == "0.3333333333333333"


def test_step_recipe_is_not_editable():
    recipe = {**LASAGNE, "steps": [LASAGNE["steps"][1] | {"step_recipe": 12}]}
    with pytest.raises(NotEditable, match="Schichten"):
        recipe_to_draft(recipe, {})


def test_ingredient_without_food_is_not_editable():
    recipe = {**LASAGNE, "steps": [LASAGNE["steps"][1] | {"ingredients": [_ing("x", 1) | {"food": None}]}]}
    with pytest.raises(NotEditable):
        recipe_to_draft(recipe, {})


def test_draft_validates():
    Draft(**recipe_to_draft(LASAGNE, {12: BASE})[0])
    Draft(**recipe_to_draft(LASAGNE, {}, literal=True)[0])


async def test_editable_recipe_fetches_links_once():
    class Counting(FakeClient):
        calls: list[int] = []

        async def recipe(self, recipe_id):
            self.calls.append(recipe_id)
            return await super().recipe(recipe_id)

    client = Counting()
    client.add_recipe(copy.deepcopy(BOLOGNESE))
    twice = {**LASAGNE, "steps": [_copy_step(order=0), _copy_step(factor="1", order=1), _copy_step(order=2) | {
        "instruction": "→ [Gibt es nicht](/recipe/77) × 1"}]}
    draft, warnings = await editable_recipe(twice, client)
    assert sorted(client.calls) == [12, 77]
    assert [s.get("base_recipe") for s in draft["steps"]] == [{"id": 12}, {"id": 12}, None]
    assert len(warnings) == 1


async def test_editable_recipe_literal_fetches_nothing():
    client = FakeClient()
    draft, _ = await editable_recipe(LASAGNE, client, literal=True)
    assert "base_recipe" not in draft["steps"][0]
