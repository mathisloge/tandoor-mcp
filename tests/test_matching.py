import json
from pathlib import Path

import pytest

from tandoor_mcp.matching import Named, match_food, match_unit
from tandoor_mcp.normalize import normalize

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> list[Named]:
    return [Named(r["id"], r["name"], r["plural_name"]) for r in json.loads((FIXTURES / name).read_text())]


FOODS = _load("foods.json")
UNITS = _load("units.json")


def _id(items: list[Named], name: str) -> int:
    return next(i.id for i in items if i.name == name)


def test_exact_name_is_sure():
    r = match_food("Zwiebel", FOODS, {})
    assert r.status == "sure" and r.match.name == "Zwiebel" and r.candidates == []


def test_case_and_umlaut_spelling_is_sure():
    r = match_food("WEISSE ZWIEBEL", FOODS, {})
    assert r.status == "sure" and r.match.name == "weiße Zwiebel"


def test_plural_is_sure():
    assert match_food("Zwiebeln", FOODS, {}).match.name == "Zwiebel"


def test_alias_is_sure():
    hackfleisch = _id(FOODS, "Hackfleisch")
    r = match_food("Hack", FOODS, {normalize("Hack"): hackfleisch})
    assert r.status == "sure" and r.match.id == hackfleisch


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
