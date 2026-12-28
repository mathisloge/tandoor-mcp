from decimal import Decimal

import pytest

from tandoor_mcp.draft import BaseRecipeStepIn, Draft
from tandoor_mcp.expand import (ExpansionError, LinkRef, draft_steps, expand_base_step, ingredient_payload, link_line,
                                 parse_link_line)


def _ing(food, amount, unit="g", *, order=0, is_header=False, no_amount=False, note=""):
    return {
        "food": None if food is None else {"id": 1, "name": food, "plural_name": None},
        "unit": None if unit is None else {"id": 2, "name": unit},
        "amount": amount, "note": note, "order": order, "is_header": is_header, "no_amount": no_amount,
    }


BECHAMEL = {
    "id": 31, "name": "Parmesan-Béchamel", "servings": 4,
    "steps": [
        {"name": "Mehlschwitze", "instruction": "Butter schmelzen, Mehl einrühren.", "time": 5, "order": 0,
         "step_recipe": None, "ingredients": [_ing("Butter", 50), _ing("Mehl", 40, order=1)]},
        {"name": "", "instruction": "Milch angießen, Parmesan unterrühren.", "time": 10, "order": 1,
         "step_recipe": None, "ingredients": [
             _ing(None, 0, None, is_header=True, note="Zum Abschmecken"),
             _ing("Milch", 500, "ml", order=1),
             _ing("Muskatnuss", 0, None, order=2, no_amount=True),
             _ing("Parmesan", 0.5, "Kugel/n", order=3),
         ]},
    ],
}


def _step(factor="1", name=None):
    return BaseRecipeStepIn(base_recipe={"id": 31}, factor=factor, name=name)


@pytest.mark.parametrize("factor,text", [("2", "× 2"), ("0,5", "× 0,5"), ("1", "× 1")])
def test_link_line_roundtrip(factor, text):
    line = link_line("Parmesan-Béchamel", 31, Decimal(factor.replace(",", ".")))
    assert line == f"→ [Parmesan-Béchamel](/recipe/31) {text}"
    assert parse_link_line(line + "\n\nweiterer Text") == LinkRef("Parmesan-Béchamel", 31, Decimal(factor.replace(",", ".")))


@pytest.mark.parametrize("text", ["", "Zwiebeln schneiden.", "Text\n→ [X](/recipe/1) × 2", "→ [X](/recipe/abc) × 2"])
def test_parse_link_line_none_for_other_text(text):
    assert parse_link_line(text) is None


def test_expand_scales_amounts():
    payload = expand_base_step(_step("2"), BECHAMEL, order=3)
    amounts = {i["food"]["name"]: i["amount"] for i in payload["ingredients"] if i["food"]}
    assert amounts["Milch"] == "1000" and amounts["Butter"] == "100" and amounts["Parmesan"] == "1"
    assert payload["order"] == 3 and payload["step_recipe"] is None


def test_expand_references_stored_names():
    milch = next(i for i in expand_base_step(_step(), BECHAMEL, 0)["ingredients"] if i["food"] and i["food"]["name"] == "Milch")
    assert milch["food"] == {"name": "Milch"} and milch["unit"] == {"name": "ml"}


@pytest.mark.parametrize("factor,name,expected", [
    ("1", None, "Parmesan-Béchamel"),
    ("2", None, "Parmesan-Béchamel (2×)"),
    ("0,5", None, "Parmesan-Béchamel (0,5×)"),
    ("2", "Béchamel", "Béchamel (2×)"),
])
def test_expand_name(factor, name, expected):
    assert expand_base_step(_step(factor, name), BECHAMEL, 0)["name"] == expected


def test_expand_keeps_headers_and_no_amount():
    ings = expand_base_step(_step("2"), BECHAMEL, 0)["ingredients"]
    header = next(i for i in ings if i["is_header"])
    assert header["food"] is None and header["note"] == "Zum Abschmecken" and header["amount"] == "0"
    muskat = next(i for i in ings if i["food"] and i["food"]["name"] == "Muskatnuss")
    assert muskat["no_amount"] is True and muskat["amount"] == "0" and muskat["unit"] is None


def test_expand_ingredient_order_is_continuous():
    ings = expand_base_step(_step(), BECHAMEL, 0)["ingredients"]
    assert [i["order"] for i in ings] == list(range(6))


def test_expand_instruction():
    instruction = expand_base_step(_step("2"), BECHAMEL, 0)["instruction"]
    assert instruction == (
        "→ [Parmesan-Béchamel](/recipe/31) × 2\n\n"
        "**Mehlschwitze**\nButter schmelzen, Mehl einrühren.\n\n"
        "Milch angießen, Parmesan unterrühren."
    )


def test_expand_follows_step_order_field():
    base = {**BECHAMEL, "steps": list(reversed(BECHAMEL["steps"]))}
    assert expand_base_step(_step(), base, 0)["instruction"] == expand_base_step(_step(), BECHAMEL, 0)["instruction"]


def test_expand_time_is_sum_of_base_step_times():
    assert expand_base_step(_step(), BECHAMEL, 0)["time"] == 15


def test_expand_rejects_base_with_step_recipe():
    base = {**BECHAMEL, "steps": [{**BECHAMEL["steps"][0], "step_recipe": 7}]}
    with pytest.raises(ExpansionError):
        expand_base_step(_step(), base, 0)


def test_ingredient_payload_plain():
    assert ingredient_payload("Zwiebel", "Stk", Decimal("2"), "gewürfelt", 4) == {
        "food": {"name": "Zwiebel"}, "unit": {"name": "Stk"}, "amount": "2", "note": "gewürfelt",
        "order": 4, "is_header": False, "no_amount": False,
    }


def test_ingredient_payload_header_and_no_amount():
    header = ingredient_payload(None, None, None, "Für die Soße", 0, is_header=True)
    assert header["food"] is None and header["is_header"] and not header["no_amount"] and header["amount"] == "0"
    salz = ingredient_payload("Salz", None, None, "", 1)
    assert salz["no_amount"] and salz["unit"] is None and salz["amount"] == "0"


@pytest.mark.parametrize("text,factor", [("× 0.5", "0.5"), ("× 1,25", "1.25"), ("× 1.25", "1.25")])
def test_parse_link_line_accepts_both_separators(text, factor):
    assert parse_link_line(f"→ [Béchamel](/recipe/31) {text}") == LinkRef("Béchamel", 31, Decimal(factor))


def test_draft_steps_mixes_plain_and_base():
    draft = Draft(name="Lasagne", steps=[
        {"base_recipe": {"id": 31}, "factor": 2},
        {"name": "Schichten", "instruction": "Schichten.", "time": 5, "ingredients": [
            {"food": "lasagneplatte", "amount": 250, "unit": "gramm", "note": "trocken"},
            {"food": "Zum Belegen", "is_header": True},
        ]},
    ])
    base = expand_base_step(draft.steps[0], BECHAMEL, 0)
    names = {"food:lasagneplatte": "Lasagneplatten", "unit:gramm": "g"}
    steps = draft_steps(draft, {0: base}, names.__getitem__)
    assert steps[0] is base
    assert steps[1] == {"name": "Schichten", "instruction": "Schichten.", "time": 5, "order": 1, "step_recipe": None,
                        "show_ingredients_table": True, "ingredients": [
                            ingredient_payload("Lasagneplatten", "g", Decimal(250), "trocken", 0),
                            ingredient_payload(None, None, None, "Zum Belegen", 1, is_header=True)]}
