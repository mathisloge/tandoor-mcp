"""Which steps and ingredients of a new version are the ones Tandoor has, and what they keep."""

from dataclasses import replace

import pytest

from recipe_fixtures import BASE, copy_json, drafted, ingredient_json
from tandoor_mcp.draft import Draft
from tandoor_mcp.matching import Named
from tandoor_mcp.pairing import keep_rows, pair_steps
from tandoor_mcp.recipe import Ingredient, Recipe, parse_recipe


def _step(name="", instruction="", *foods, **kw) -> dict:
    return {"name": name, "instruction": instruction, "ingredients": [{"food": f, "amount": 1, "unit": "g"} for f in foods],
            **kw}


def _copy(factor="1", **kw) -> dict:
    return {"base_recipe": {"id": 12}, "factor": factor, **kw}


def _current(*steps) -> Recipe:
    """Steps get the ids 100, 101, ..., their ingredients 1000, 1001, ..., 1010, ..."""
    rows = []
    for at, step in enumerate(steps):
        if "base_recipe" in step:
            step = copy_json(step["factor"], step.get("name"))
        else:
            step = {**step, "ingredients": [ingredient_json(i["food"], i["amount"], i["unit"], note=i.get("note"))
                                            for i in step["ingredients"]]}
        rows.append({**step, "id": 100 + at, "order": at, "ingredients": [
            {**i, "id": 1000 + 10 * at + n, "order": n} for n, i in enumerate(step["ingredients"])]})
    return parse_recipe({**BASE, "id": 40, "steps": rows})


def _fit(current: Recipe, *steps) -> Recipe:
    new = drafted(Draft(name="x", steps=list(steps)))
    return keep_rows(current, new, pair_steps(current, new))


def _rows(old: list, new: list) -> list[int | None]:
    """For each new step the position of the old one it continues."""
    return [None if s.id is None else s.id - 100 for s in _fit(_current(*old), *new).steps]


A, B, C = _step("Soße", "Zwiebel anbraten.", "Zwiebel"), _step("Soße", "Tomaten kochen.", "Tomate"), _step("Teig", "Kneten.", "Mehl")


@pytest.mark.parametrize("old,new,rows", [
    # equal names: the best fit, not the first
    ([A, B], [B], [1]),
    ([A, B], [B, A], [1, 0]),
    ([A, B], [_step("Soße", "Tomaten lange kochen.", "Tomate"), A], [1, 0]),
    ([A, A], [A, A], [0, 1]),
    ([A], [A, A], [0, None]),
    ([_step("Backen", time=20), _step("Backen", time=40)], [_step("Backen", time=40)], [1]),
    # another spelling: the exact name first, whatever the content
    ([A, {**B, "name": "soße"}], [{**A, "name": "soße"}, B], [1, 0]),
    ([A, {**B, "name": "soße"}], [{**A, "name": "SOSSE"}], [0]),
    ([_step("🔥"), _step("❄")], [_step("❄")], [1]),
    # renamed, named for the first time, name removed
    ([A, C], [{**A, "name": "Sugo"}, C], [0, 1]),
    ([{**A, "name": ""}, {**B, "name": ""}], [{**B, "name": "Tomaten"}, {**A, "name": "Zwiebeln"}], [1, 0]),
    ([A], [{**A, "name": ""}], [0]),
    ([A], [_step("Teig", "Kneten.", "Mehl")], [None]),
    ([_step("Alt")], [_step("Neu")], [None]),
    ([_step("🔥")], [_step("❄")], [None]),
    ([_step("Karotten", "Schälen und schneiden.", "Karotte")], [_step("Zwiebeln", "Schälen und schneiden.", "Zwiebel")], [None]),
    ([_step("Karotten", "Schälen und in Scheiben schneiden.", "Karotte", "Salz")],
     [_step("Kartoffeln", "Kochen und schneiden.", "Kartoffel", "Salz")], [None]),
    # unnamed
    ([_step("", "Eins."), _step("", "Zwei.")], [_step("", "Zwei."), _step("", "Drei.")], [1, None]),
    ([_step("", "Eins."), _step("", "Zwei.")], [_step("", "Zwei."), _step("", "Eins.")], [1, 0]),
    ([_step("", "Eins."), C, _step("", "Zwei.")], [_step("", "Anders."), C, _step("", "Neu.")], [0, 1, 2]),
    ([_step("", "Eins."), _step("", "Zwei.")], [_step("", "Neu.")], [0]),
    ([_step(), _step("", "Zwei.")], [_step("", "Zwei."), _step()], [1, 0]),
    # copies: only with copies, by factor and name first
    ([_copy("1"), _copy("2")], [_copy("2")], [1]),
    ([_copy("1"), _copy("2")], [_copy("3"), _copy("1")], [1, 0]),
    ([_copy("1"), _copy("1", name="Extra")], [_copy("1", name="Extra")], [1]),
    ([_step("Bolognese", "Anbraten.", "Hackfleisch")], [_copy("1")], [None]),
    ([_copy("1")], [_step("Bolognese", "Anbraten.", "Hackfleisch")], [None]),
])
def test_steps(old, new, rows):
    assert _rows(old, new) == rows


def _salt(amount, note="", food="Salz") -> dict:
    return {"food": food, "amount": amount, "unit": "g", "note": note}


@pytest.mark.parametrize("old,new,rows", [
    ([_salt(1), _salt(2)], [_salt(2)], [1]),
    ([_salt(1), _salt(2)], [_salt(2), _salt(1)], [1, 0]),
    ([_salt(1), _salt(2)], [_salt(1), _salt(3)], [0, 1]),
    ([_salt(1), _salt(1)], [_salt(1), _salt(1), _salt(1)], [0, 1, None]),
    ([_salt(1), _salt(2, food="salz")], [_salt(1, food="salz"), _salt(2)], [1, 0]),
    ([_salt(1)], [_salt(1, food="Pfeffer")], [None]),
    ([_salt(1, food="%")], [_salt(1, food="€")], [None]),
])
def test_ingredients(old, new, rows):
    [step] = _fit(_current({"name": "A", "ingredients": old}), {"name": "A", "ingredients": new}).steps
    assert [None if i.id is None else i.id - 1000 for i in step.ingredients] == rows


def test_what_only_looks_different_keeps_its_value():
    current = parse_recipe({"id": 40, "name": "x ", "steps": [{
        "id": 1, "name": " Teig", "instruction": "Kneten.  \r\nRuhen.\n", "ingredients": [
            ingredient_json("Mehl", 0.3333, id=10, note="fein "), ingredient_json("Salz", 1, id=11, order=1)]}]})
    kept = _fit(current, {"name": "Teig", "instruction": "Kneten.\nRuhen.", "ingredients": [
        {"food": "Mehl", "amount": "1/3", "unit": "g", "note": "fein"}, {"food": "Salz", "amount": "1,001", "unit": "g"}]})
    step, before = kept.steps[0], current.steps[0]
    assert (kept.id, kept.name) == (40, "x ")
    assert (step.name, step.instruction) == (" Teig", "Kneten.  \r\nRuhen.\n")
    assert (step.ingredients[0].raw_amount, step.ingredients[0].note) == (0.3333, "fein ")
    assert str(step.ingredients[1].raw_amount) == "1.001" and before.ingredients[1].raw_amount == 1


def test_copy_follows_a_renamed_base_recipe():
    current = parse_recipe({**BASE, "id": 40, "steps": [copy_json(base={**BASE, "name": "Bolo"})]})
    [step] = _fit(current, _copy("2")).steps
    assert step.id == 900 and step.name == "Bolognese (2×)" and step.link.name == "Bolognese"


def test_copies_of_the_same_name_pair_by_factor():
    """Without amounts nothing else tells them apart."""
    base = {**BASE, "steps": [{**BASE["steps"][0], "ingredients": []}]}
    [once] = parse_recipe({**BASE, "steps": [copy_json("1", "Sugo (2×)", base)]}).steps
    [twice] = parse_recipe({**BASE, "steps": [copy_json("2", "Sugo", base)]}).steps
    assert once.name == twice.name
    current = replace(_current(), steps=(replace(twice, id=1), replace(once, id=2)))
    assert pair_steps(current, replace(current, steps=(once,))) == {0: 1}


def test_unnamed_copy_does_not_become_another_unnamed_step():
    current = _current(_copy("1"))
    current = replace(current, steps=(replace(current.steps[0], name=""),))
    assert _fit(current, _step("", "Salat waschen.")).steps[0].id is None


def test_header_keeps_a_food_nobody_sees():
    food = Named(5, "Mehl")
    current = _current(_step("Teig"))
    header = Ingredient(food, None, None, "für oben", is_header=True, id=10)
    current = replace(current, steps=(replace(current.steps[0], ingredients=(header,)),))
    [step] = _fit(current, {"name": "Teig", "ingredients": [{"food": "Für oben", "is_header": True}]}).steps
    assert step.ingredients == (replace(header, note="Für oben"),)


def test_step_renamed_with_a_new_instruction_keeps_its_row():
    def dough(name: str, instruction: str) -> Recipe:
        foods = [ingredient_json(food, 100, order=i) for i, food in enumerate(("Mehl", "Butter", "Zucker"))]
        return parse_recipe({"id": 1, "name": "Kuchen", "servings": 1, "steps": [
            {"id": 7, "name": name, "instruction": instruction, "ingredients": foods}]})

    before = dough("Teig", "Alles kurz verkneten und kalt stellen.")
    after = dough("Mürbeteig", "Mehl mit Butter zerreiben, dann rasch zusammendrücken und ruhen lassen.")
    assert pair_steps(before, after) == {0: 0}
