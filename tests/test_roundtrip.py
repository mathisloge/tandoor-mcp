"""The key property of updates: load a recipe, plan it without edits, and nothing changes."""

import copy

from fake_client import FakeClient
from recipe_fixtures import BOLOGNESE, LASAGNE
from tandoor_mcp.diff import is_empty
from tandoor_mcp.draft import Draft
from tandoor_mcp.planner import build_plan
from tandoor_mcp.recipe import editable_draft, parse_recipe


def _client(*recipes) -> FakeClient:
    client = FakeClient()
    client.add_recipe(copy.deepcopy(BOLOGNESE))
    for r in recipes:
        client.add_recipe(copy.deepcopy(r), base=False)
    return client


async def _roundtrip(client, recipe_id):
    draft, warnings = await editable_draft(parse_recipe(await client.recipe(recipe_id)), client)
    plan = await build_plan(Draft(**draft), client, recipe_id=recipe_id)
    return plan, warnings


async def test_plain_recipe_roundtrip_is_empty():
    header = {"food": None, "unit": None, "amount": 0, "note": "Für den Teig", "order": 0, "is_header": True,
              "no_amount": False}
    recipe = {"id": 50, "name": "Kuchen", "description": None, "servings": 12, "servings_text": None,
              "working_time": None, "waiting_time": 45, "keywords": [{"name": "Backen"}], "steps": [
                  {"id": 1, "name": "", "instruction": "Alles verrühren.\r\n", "time": None, "order": 0,
                   "step_recipe": None, "ingredients": [
                       header,
                       {"food": {"id": 10, "name": "Mehl"}, "unit": {"id": 1, "name": "g"}, "amount": 250.0,
                        "note": None, "order": 1, "is_header": False, "no_amount": False},
                       {"food": {"id": 11, "name": "Zucker"}, "unit": {"id": 6, "name": "TL"},
                        "amount": 0.3333333333333333, "note": "fein", "order": 2, "is_header": False,
                        "no_amount": False},
                       {"food": {"id": 12, "name": "Salz"}, "unit": None, "amount": 0, "note": None, "order": 3,
                        "is_header": False, "no_amount": True}]}]}
    plan, warnings = await _roundtrip(_client(recipe), 50)
    assert warnings == [] and plan.summary()["errors"] == []
    assert is_empty(plan.changes), plan.changes


async def test_combination_roundtrip_is_empty():
    plan, warnings = await _roundtrip(_client(LASAGNE), 40)
    assert warnings == [] and plan.summary()["errors"] == []
    assert is_empty(plan.changes), plan.changes


async def test_stale_copy_roundtrip_still_plans():
    client = _client(LASAGNE)
    del client.recipes[12]
    plan, warnings = await _roundtrip(client, 40)
    assert len(warnings) == 1 and plan.summary()["errors"] == []
    assert is_empty(plan.changes), plan.changes
