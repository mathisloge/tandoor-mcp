"""Recipes as Tandoor returns them, shared by the tests."""

from tandoor_mcp.draft import BASE_KEYWORD, Draft
from tandoor_mcp.matching import Named
from tandoor_mcp.recipe import Recipe, copy_step, draft_recipe, keyword_names, parse_recipe

BOLOGNESE = {
    "id": 12, "name": "Bolognese", "servings": 4,
    "steps": [{"name": "", "instruction": "Anbraten.", "time": 30, "order": 0, "step_recipe": None,
               "ingredients": [{"food": {"id": 1, "name": "Hackfleisch"}, "unit": {"id": 2, "name": "g"},
                                "amount": 500, "note": "", "order": 0, "is_header": False, "no_amount": False}]}],
}
BASE = {**BOLOGNESE, "keywords": [{"name": BASE_KEYWORD}]}


def ingredient_json(food, amount, unit="g", order=0, **kw) -> dict:
    return {"food": {"id": 1, "name": food}, "unit": {"id": 2, "name": unit} if unit else None, "amount": amount,
            "note": None, "order": order, "is_header": False, "no_amount": False, **kw}


def header_json(text, order=0) -> dict:
    return {"food": None, "unit": None, "amount": 0, "note": text, "order": order, "is_header": True,
            "no_amount": False}


def drafted(draft: Draft, base: dict = BASE) -> Recipe:
    """The recipe a draft describes if every name in it is a stored one and `base` is the only base recipe."""
    copies = {i: copy_step(s, parse_recipe(base)) for i, s in enumerate(draft.steps) if hasattr(s, "base_recipe")}
    return draft_recipe(draft, draft.name, [Named(None, k) for k in keyword_names(draft)], copies,
                        lambda kind, name: Named(None, name))


def copy_json(factor="2", name=None, base=BASE, order=0) -> dict:
    """A copy of `base` as a step in Tandoor."""
    draft = Draft(name="x", steps=[{"base_recipe": {"id": base["id"]}, "factor": factor, "name": name}])
    return {**drafted(draft, base).create_payload()["steps"][0], "order": order, "id": 900 + order}


LASAGNE = {
    "id": 40, "name": "Lasagne", "description": None, "servings": 4, "servings_text": None, "working_time": 30,
    "waiting_time": None, "keywords": [{"name": "Pasta"}], "updated_at": "2026-11-01T10:00:00+01:00",
    "steps": [copy_json(),
              {"id": 950, "name": "Schichten", "instruction": "Schichten.", "time": None, "order": 1, "step_recipe": None,
               "ingredients": [ingredient_json("Lasagneplatten", 250)]}],
}
