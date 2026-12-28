from decimal import Decimal

import pytest
from pydantic import ValidationError

from tandoor_mcp.draft import BaseRecipeStepIn, Draft, IngredientIn, StepIn


def _draft(**kw) -> dict:
    return {"name": "Lasagne", "servings": 4, "steps": [{"name": "Schichten", "ingredients": []}], **kw}


@pytest.mark.parametrize("v,exp", [("0,5", "0.5"), ("1/2", "0.5"), (0.5, "0.5"), ("250", "250")])
def test_amount_parsing(v, exp):
    assert IngredientIn(food="Milch", amount=v).amount == Decimal(exp)


@pytest.mark.parametrize("v", ["etwas", "1e30"])
def test_amount_error_names_the_food(v):
    with pytest.raises(ValidationError) as e:
        IngredientIn(food="Milch", amount=v)
    assert "Milch" in str(e.value)


def test_ingredient_without_unit_or_amount():
    i = IngredientIn(food="Salz")
    assert i.amount is None and i.unit is None and i.note == "" and not i.is_header


def test_empty_unit_and_amount_mean_none():
    i = IngredientIn(food="Salz", amount="", unit=" ")
    assert i.amount is None and i.unit is None


def test_unknown_field_is_rejected():
    with pytest.raises(ValidationError):
        IngredientIn(food="Salz", unit_name="g")


def test_base_step_discriminated():
    d = Draft(**_draft(steps=[{"base_recipe": {"id": 12}, "factor": "0,5"}, {"name": "Rest"}]))
    assert isinstance(d.steps[0], BaseRecipeStepIn) and d.steps[0].factor == Decimal("0.5")
    assert isinstance(d.steps[1], StepIn)


def test_base_step_defaults():
    s = BaseRecipeStepIn(base_recipe={"name": "Bolognese"})
    assert s.factor == Decimal(1) and s.name is None


@pytest.mark.parametrize("ref", [{}, {"id": 1, "name": "Bolognese"}])
def test_base_recipe_ref_needs_exactly_one(ref):
    with pytest.raises(ValidationError):
        BaseRecipeStepIn(base_recipe=ref)


def test_base_recipe_may_not_contain_base_steps():
    with pytest.raises(ValidationError):
        Draft(**_draft(is_base_recipe=True, steps=[{"base_recipe": {"id": 12}}]))


@pytest.mark.parametrize("f", [0, "-1", "0,0"])
def test_factor_must_be_positive(f):
    with pytest.raises(ValidationError):
        BaseRecipeStepIn(base_recipe={"id": 12}, factor=f)


def test_at_least_one_step():
    with pytest.raises(ValidationError):
        Draft(**_draft(steps=[]))


def test_servings_at_least_one():
    with pytest.raises(ValidationError):
        Draft(**_draft(servings=0))


def test_name_required():
    with pytest.raises(ValidationError):
        Draft(**_draft(name="  "))
