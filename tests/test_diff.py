"""diff_recipe compares a recipe as Tandoor returns it (GET) with the payload about to be PATCHed."""

from decimal import Decimal

from tandoor_mcp.diff import diff_recipe, is_empty, summarize
from tandoor_mcp.draft import BASE_KEYWORD, BaseRecipeStepIn
from tandoor_mcp.expand import expand_base_step, ingredient_payload
from test_planner import BOLOGNESE

BASE = {**BOLOGNESE, "keywords": [{"name": BASE_KEYWORD}]}


def _got(food, amount, unit="g", order=0, note=None, **kw):
    """An ingredient as GET returns it."""
    return {"id": 500 + order, "food": {"id": 1, "name": food, "plural_name": None},
            "unit": {"id": 2, "name": unit} if unit else None, "amount": amount, "note": note, "order": order,
            "is_header": False, "no_amount": False, "original_text": f"{amount} {unit} {food}", **kw}


def _sent(food, amount, unit="g", order=0, note=""):
    """The same ingredient as a payload carries it."""
    return ingredient_payload(food, unit, None if amount is None else Decimal(str(amount)), note, order)


def _step(name, ingredients, instruction="", time=0, order=0, **kw):
    return {"name": name, "instruction": instruction, "time": time, "order": order, "ingredients": ingredients,
            "step_recipe": None, "show_ingredients_table": True, **kw}


def _copy(factor="1", base=BASE, order=0):
    return expand_base_step(BaseRecipeStepIn(base_recipe={"id": base["id"]}, factor=factor), base, order)


def _current(steps, **kw):
    return {"id": 40, "name": "Lasagne", "description": None, "servings": 4, "servings_text": None, "working_time": 30,
            "waiting_time": None, "keywords": [{"id": 3, "name": "Pasta"}], "updated_at": "x", "image": None,
            "steps": [{"id": 900 + i, **s, "time": s["time"] if s["time"] else None} for i, s in enumerate(steps)], **kw}


def _new(steps, **kw):
    return {"name": "Lasagne", "description": "", "servings": 4, "servings_text": "", "working_time": 30,
            "waiting_time": 0, "keywords": [{"name": "Pasta"}], "steps": steps, **kw}


SOSSE_GOT = _step("Soße", [_got("Salz", 2, "TL"), _got("Sellerie", 50, order=1)], "Anbraten.\nMit Salz abschmecken.", 10)
SOSSE_SENT = _step("Soße", [_sent("Salz", 2, "TL"), _sent("Sellerie", 50, order=1)], "Anbraten.\nMit Salz abschmecken.", 10)


def _only_step(changes):
    assert len(changes["steps"]) == 1, changes
    return changes["steps"][0]


def test_identical_is_empty():
    changes = diff_recipe(_current([SOSSE_GOT, _copy(order=1)]), _new([SOSSE_SENT, _copy(order=1)]))
    assert is_empty(changes)
    assert changes == {"recipe": {}, "steps": [], "unchanged_steps": 2, "reordered": False}
    assert summarize(changes) == "keine Änderungen"


def test_nulls_and_long_decimals_compare_equal():
    current = _current([_step("", [_got("Zucker", 0.3333333333333333, note=None)], "Rühren.\r\n", None)])
    new = _new([_step("", [_sent("Zucker", "0.3333333333333333")], "Rühren.", 0)])
    assert is_empty(diff_recipe(current, new))


def test_no_amount_equals_no_amount():
    current = _current([_step("A", [_got("Salz", 0, None, no_amount=True)])])
    assert is_empty(diff_recipe(current, _new([_step("A", [_sent("Salz", None, None)])])))


def test_servings_and_keywords():
    changes = diff_recipe(_current([SOSSE_GOT]),
                          _new([SOSSE_SENT], servings=6, keywords=[{"name": "pasta"}, {"name": "vegetarisch"}]))
    assert changes["recipe"] == {"servings": [4, 6], "keywords": {"added": ["vegetarisch"], "removed": []}}


def test_name_and_texts():
    changes = diff_recipe(_current([SOSSE_GOT]), _new([SOSSE_SENT], name="Lasagne al forno", description="Neu."))
    assert changes["recipe"] == {"name": ["Lasagne", "Lasagne al forno"], "description": "geändert"}


def test_ingredient_amount_change_line():
    new = _step("Soße", [_sent("Salz", 1, "TL"), _sent("Sellerie", 50, order=1)], SOSSE_SENT["instruction"], 10)
    step = _only_step(diff_recipe(_current([SOSSE_GOT]), _new([new])))
    assert step == {"step": "Soße", "status": "changed", "ingredients": ["Salz: 2 TL → 1 TL"]}


def test_ingredient_note_change_line():
    new = _step("Soße", [_sent("Salz", 2, "TL", note="grob"), _sent("Sellerie", 50, order=1)],
                SOSSE_SENT["instruction"], 10)
    assert _only_step(diff_recipe(_current([SOSSE_GOT]), _new([new])))["ingredients"] == ["Salz: 2 TL → 2 TL (grob)"]


def test_ingredient_added_and_removed_lines():
    new = _step("Soße", [_sent("Salz", 2, "TL"), _sent("Karotte", 1, "Stk", order=1, note="gewürfelt")],
                SOSSE_SENT["instruction"], 10)
    step = _only_step(diff_recipe(_current([SOSSE_GOT]), _new([new])))
    assert step["ingredients"] == ["+ 1 Stk Karotte (gewürfelt)", "− 50 g Sellerie"]


def test_fraction_rendered_german():
    new = _step("Soße", [_sent("Salz", 0.5, "TL"), _sent("Sellerie", 50, order=1)], SOSSE_SENT["instruction"], 10)
    assert _only_step(diff_recipe(_current([SOSSE_GOT]), _new([new])))["ingredients"] == ["Salz: 2 TL → 0,5 TL"]


def test_time_and_instruction():
    new = _step("Soße", SOSSE_SENT["ingredients"], "Anbraten.\nMit wenig Salz abschmecken.", 15)
    step = _only_step(diff_recipe(_current([SOSSE_GOT]), _new([new])))
    assert step == {"step": "Soße", "status": "changed", "time": [10, 15],
                    "instruction": ["− Mit Salz abschmecken.", "+ Mit wenig Salz abschmecken."]}


def test_instruction_diff_capped():
    old = "\n".join(f"Zeile {i}" for i in range(10))
    new = "\n".join(f"Neue Zeile {i}" for i in range(10))
    step = _only_step(diff_recipe(_current([_step("A", [], old)]), _new([_step("A", [], new)])))
    assert len(step["instruction"]) == 7 and step["instruction"][-1] == "…"


def test_copy_refreshed():
    more = {**BASE, "steps": [{**BASE["steps"][0], "ingredients": [
        {**BASE["steps"][0]["ingredients"][0], "amount": 600}]}]}
    step = _only_step(diff_recipe(_current([_copy()]), _new([_copy(base=more)])))
    assert step == {"step": "Bolognese", "status": "refreshed", "ingredients": ["Hackfleisch: 500 g → 600 g"]}


def test_copy_factor_change():
    step = _only_step(diff_recipe(_current([_copy("1")]), _new([_copy("2")])))
    assert step["status"] == "changed" and step["factor"] == ["1", "2"] and step["step"] == "Bolognese (2×)"
    assert step["ingredients"] == ["Hackfleisch: 500 g → 1000 g"]


def test_added_removed_and_unchanged_count():
    current = _current([SOSSE_GOT, _step("Alt", [_got("Mehl", 1)], order=1)])
    new = _new([SOSSE_SENT, _step("Schichten", [_sent("Lasagneplatten", 250)], order=1)])
    changes = diff_recipe(current, new)
    assert changes["steps"] == [{"step": "Schichten", "status": "added"}, {"step": "Alt", "status": "removed"}]
    assert changes["unchanged_steps"] == 1 and changes["reordered"] is False


def test_duplicate_and_unnamed_steps_pair_stably():
    got = [_step("Soße", [_got("Salz", 1)]), _step("Soße", [_got("Pfeffer", 1)], order=1),
           _step("", [], "Eins.", order=2), _step("", [], "Zwei.", order=3)]
    sent = [_step("Soße", [_sent("Salz", 1)]), _step("Soße", [_sent("Pfeffer", 1)], order=1),
            _step("", [], "Eins.", order=2), _step("", [], "Zwei.", order=3)]
    assert is_empty(diff_recipe(_current(got), _new(sent)))


def test_unnamed_step_label():
    step = _only_step(diff_recipe(_current([_step("", [], "Eins.")]), _new([_step("", [], "Zwei.")])))
    assert step["step"] == "Schritt 1"


def test_reordered():
    a_got, b_got = _step("A", [_got("Mehl", 1)]), _step("B", [_got("Milch", 1)], order=1)
    a_sent, b_sent = _step("A", [_sent("Mehl", 1)], order=1), _step("B", [_sent("Milch", 1)])
    changes = diff_recipe(_current([a_got, b_got]), _new([b_sent, a_sent]))
    assert changes["reordered"] is True and changes["steps"] == [] and not is_empty(changes)
    assert summarize(changes) == "Reihenfolge geändert"


def test_summarize_parts():
    more = {**BASE, "steps": [{**BASE["steps"][0], "ingredients": [
        {**BASE["steps"][0]["ingredients"][0], "amount": 600}]}]}
    new_sosse = _step("Soße", [_sent("Salz", 1, "TL"), _sent("Sellerie", 50, order=1)], SOSSE_SENT["instruction"], 10)
    changes = diff_recipe(_current([SOSSE_GOT, _copy(order=1)]),
                          _new([new_sosse, _copy(base=more, order=1), _step("Schichten", [], order=2)], servings=6))
    assert summarize(changes) == "Portionen, Soße geändert, Bolognese aufgefrischt, Schichten neu"


def test_summarize_groups_by_status_and_fixed_field_order():
    current = _current([_step("A", [_got("Mehl", 1)]), _step("B", [_got("Milch", 1)], order=1)], description="x")
    new = _new([_step("Neu", [], order=0), _step("A", [_sent("Mehl", 2)], order=1)], description="y", servings_text="Stück")
    assert summarize(diff_recipe(current, new)) == "Portionen, Beschreibung, A geändert, Neu neu, B entfernt"


def test_ingredient_reorder_is_a_change():
    new = _step("Soße", [_sent("Sellerie", 50), _sent("Salz", 2, "TL", order=1)], SOSSE_SENT["instruction"], 10)
    step = _only_step(diff_recipe(_current([SOSSE_GOT]), _new([new])))
    assert step["ingredients"] == ["Reihenfolge der Zutaten geändert"]


def test_header_spelling_change():
    header = {"food": None, "unit": None, "amount": 0, "note": "für den teig", "order": 0, "is_header": True,
              "no_amount": False}
    new = ingredient_payload(None, None, None, "Für den Teig", 0, is_header=True)
    step = _only_step(diff_recipe(_current([_step("A", [header])]), _new([_step("A", [new])])))
    assert step["ingredients"] == ["Überschrift „für den teig“ → „Für den Teig“"]


def test_header_added_and_removed():
    header = ingredient_payload(None, None, None, "Für den Teig", 0, is_header=True)
    step = _only_step(diff_recipe(_current([_step("A", [])]), _new([_step("A", [header])])))
    assert step["ingredients"] == ["+ Überschrift „Für den Teig“"]


def test_duplicate_ingredient_lines_pair_by_occurrence():
    current = _current([_step("A", [_got("Salz", 1, "TL"), _got("Salz", 2, "TL", order=1)])])
    new = _new([_step("A", [_sent("Salz", 1, "TL"), _sent("Salz", 3, "TL", order=1)])])
    assert _only_step(diff_recipe(current, new))["ingredients"] == ["Salz: 2 TL → 3 TL"]


def test_change_inside_duplicate_step_names():
    got = [_step("Soße", [_got("Salz", 1)]), _step("Soße", [_got("Pfeffer", 1)], order=1)]
    sent = [_step("Soße", [_sent("Salz", 1)]), _step("Soße", [_sent("Pfeffer", 2)], order=1)]
    changes = diff_recipe(_current(got), _new(sent))
    assert changes["steps"] == [{"step": "Soße", "status": "changed", "ingredients": ["Pfeffer: 1 g → 2 g"]}]
    assert changes["unchanged_steps"] == 1


def test_keyword_removed():
    changes = diff_recipe(_current([SOSSE_GOT]), _new([SOSSE_SENT], keywords=[]))
    assert changes["recipe"] == {"keywords": {"added": [], "removed": ["Pasta"]}}


def test_description_line_endings_do_not_count():
    current = _current([SOSSE_GOT], description="Zeile 1\r\nZeile 2 ")
    assert is_empty(diff_recipe(current, _new([SOSSE_SENT], description="Zeile 1\nZeile 2")))


def test_zero_amount_without_no_amount_flag_round_trips():
    """Tandoor can hold amount 0 with no_amount false; get_recipe keeps "0", so the payload sends 0 again."""
    current = _current([_step("A", [_got("Salz", 0)])])
    assert is_empty(diff_recipe(current, _new([_step("A", [_sent("Salz", 0)])])))


def _unnamed(texts):
    return [_step("", [], t, order=i) for i, t in enumerate(texts)]


def test_unnamed_step_inserted_in_the_middle_is_one_addition():
    changes = diff_recipe(_current(_unnamed(["Eins.", "Zwei.", "Drei."])),
                          _new(_unnamed(["Eins.", "Neu.", "Zwei.", "Drei."])))
    assert changes["steps"] == [{"step": "Schritt 2", "status": "added"}] and changes["unchanged_steps"] == 3
    assert changes["reordered"] is False


def test_unnamed_first_step_deleted_is_one_removal():
    changes = diff_recipe(_current(_unnamed(["Eins.", "Zwei.", "Drei."])), _new(_unnamed(["Zwei.", "Drei."])))
    assert changes["steps"] == [{"step": "Schritt 1", "status": "removed"}] and changes["unchanged_steps"] == 2


def test_unnamed_step_edited_in_place_is_a_change():
    changes = diff_recipe(_current(_unnamed(["Eins.", "Zwei.", "Drei."])),
                          _new(_unnamed(["Eins.", "Zwei, aber anders.", "Drei."])))
    assert changes["steps"] == [{"step": "Schritt 2", "status": "changed",
                                 "instruction": ["− Zwei.", "+ Zwei, aber anders."]}]
