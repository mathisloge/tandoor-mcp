import json
from pathlib import Path

import pytest

from tandoor_mcp.draft import Draft
from tandoor_mcp.matching import DraftMatches, Named, PlanItem, Stored, match_keywords
from tandoor_mcp.normalize import normalize

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> list[Named]:
    return [Named(r["id"], r["name"], r["plural_name"]) for r in json.loads((FIXTURES / name).read_text())]


FOODS = _load("foods.json")
UNITS = _load("units.json")


def match_food(name: str, foods: list[Named], aliases: dict[str, str]) -> PlanItem:
    draft = Draft(name="x", steps=[{"ingredients": [{"food": name}]}])
    return DraftMatches(draft, Stored(foods, [], aliases)).items[0]


def match_unit(name: str, units: list[Named], aliases: dict[str, str]) -> PlanItem:
    draft = Draft(name="x", steps=[{"ingredients": [{"food": "Mehl", "unit": name}]}])
    return DraftMatches(draft, Stored([], units, unit_aliases=aliases)).items[1]


def test_exact_name_is_sure():
    r = match_food("Zwiebel", FOODS, {})
    assert r.status == "sure" and r.match.name == "Zwiebel" and r.candidates == []


def test_case_and_umlaut_spelling_is_sure():
    r = match_food("WEISSE ZWIEBEL", FOODS, {})
    assert r.status == "sure" and r.match.name == "weiße Zwiebel"


def test_plural_is_sure():
    assert match_food("Zwiebeln", FOODS, {}).match.name == "Zwiebel"


def test_alias_is_sure():
    r = match_food("Hack", FOODS, {normalize("Hack"): "Hackfleisch"})
    assert r.status == "sure" and r.match.name == "Hackfleisch"


@pytest.mark.parametrize("target,status,match", [("Sahne", "sure", 1), ("sahne", "sure", 2), ("SAHNE", "unsure", None),
                                                 ("Rahm", "new", None)])
def test_alias_target_is_matched_like_any_name(target, status, match):
    r = match_food("Obers", [Named(1, "Sahne"), Named(2, "sahne")], {"obers": target})
    assert (r.status, r.match and r.match.id) == (status, match)


def test_word_containment_is_unsure():
    r = match_food("frische Zwiebel", FOODS, {})
    assert r.status == "unsure" and r.match is None
    assert "Zwiebel" in [c.name for c in r.candidates]


def test_two_exact_hits_are_unsure():
    r = match_food("SCHWARZE BOHNEN", FOODS, {})
    assert r.status == "unsure"
    assert len({c.id for c in r.candidates}) == 2
    assert all(normalize(c.name) == "schwarze bohnen" for c in r.candidates)


def test_two_exact_hits_with_one_literal_match_are_sure():
    foods = [Named(1, "Sahne"), Named(2, "sahne")]
    r = match_food("sahne", foods, {})
    assert r.status == "sure" and r.match.id == 2


def test_unknown_is_new():
    r = match_food("Drachenfruchtsirup", FOODS, {})
    assert r.status == "new" and r.match is None and r.candidates == []


def test_similarity_typo_is_unsure():
    r = match_food("Zwibel", FOODS, {})
    assert r.status == "unsure" and "Zwiebel" in [c.name for c in r.candidates]


def test_candidates_capped_at_three():
    foods = [Named(i, f"Tomate {s}") for i, s in enumerate(["rot", "gelb", "grün", "schwarz", "gestreift"], 1)]
    r = match_food("Tomate", foods, {})
    assert r.status == "unsure" and len(r.candidates) == 3


def test_unit_exact_is_sure():
    assert match_unit("EL", UNITS, {}).match.name == "EL"


def test_unit_synonym_is_sure():
    r = match_unit("Esslöffel", UNITS, {})
    assert r.status == "sure" and r.match.name == "EL"


def test_unit_synonym_with_dot_in_stored_name():
    r = match_unit("Päckchen", UNITS, {})
    assert r.status == "sure" and r.match.name == "Pck."


def test_unit_literal_tiebreak():
    assert match_unit("Stk.", UNITS, {}).match.name == "Stk."
    assert match_unit("Stk", UNITS, {}).match.name == "Stk"


def test_new_unit_is_unsure():
    r = match_unit("Messerspitze", UNITS, {})
    assert r.status == "unsure" and r.match is None


def test_word_inside_longer_input_is_unsure():
    r = match_food("Drachenfrucht-Essig", FOODS, {})
    assert r.status == "unsure" and any(normalize(c.name) == "essig" for c in r.candidates)


def test_exact_name_wins_over_a_plural():
    foods = [Named(1, "Tomate", "Tomaten"), Named(2, "Tomaten")]
    assert match_food("Tomaten", foods, {}).match.id == 2
    assert match_food("Tomate", foods, {}).match.id == 1


def test_one_exact_plural_wins_over_near_duplicates_of_it():
    foods = [Named(1, "Möhre", "Möhren"), Named(2, "Karotte", "möhren")]
    assert match_food("Möhren", foods, {}).match.id == 1
    assert match_food("MÖHREN", foods, {}).status == "unsure"


@pytest.mark.parametrize("plural", ["Rüben", "%"])
def test_two_foods_with_the_same_exact_plural_are_unsure(plural):
    r = match_food(plural, [Named(1, "Möhre", plural), Named(2, "Karotte", plural)], {})
    assert r.status == "unsure" and [c.id for c in r.candidates] == [1, 2]


def test_exact_name_wins_over_an_alias():
    foods = [Named(1, "Hack"), Named(2, "Hackfleisch")]
    assert match_food("Hack", foods, {"hack": "Hackfleisch"}).match.id == 1
    assert match_food("hack", foods, {"hack": "Hackfleisch"}).status == "unsure"


def test_unit_synonym_takes_the_exact_name_of_near_duplicates():
    assert match_unit("Stück", [Named(1, "Stk."), Named(2, "Stk")], {}).match.id == 2


def test_symbols_match_nothing_but_themselves():
    units = [Named(1, "%", "%"), Named(2, "g", "°")]
    assert match_unit("%", units, {"": "g"}).match.id == 1
    r = match_unit("€", units, {"": "g"})
    assert r.status == "unsure" and r.candidates == []


def test_new_keyword_comes_with_similar_ones():
    r = match_keywords(["hauptgericht"], [Named(1, "Hauptgerichte"), Named(2, "Indisch")])
    assert r.keywords == [Named(None, "hauptgericht")] and r.warnings == []
    assert r.new == [{"name": "hauptgericht", "similar": ["Hauptgerichte"]}]
