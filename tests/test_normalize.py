from decimal import Decimal

import pytest

from tandoor_mcp.normalize import format_factor, normalize, parse_amount, parse_factor, scale


@pytest.mark.parametrize("a,b", [
    ("Zwiebel", "zwiebel"),
    ("  Rote  Zwiebel ", "rote zwiebel"),
    ("Muskatnuss.", "muskatnuss"),
    ("Kaese", "käse"),
    ("Strasse", "straße"),
    ("Crème fraîche", "crème fraîche"),
])
def test_normalize_equivalences(a, b):
    assert normalize(a) == normalize(b)


def test_normalize_keeps_distinct_words_distinct():
    assert normalize("Zwiebel") != normalize("Zwiebeln")


@pytest.mark.parametrize("v,exp", [
    ("0,5", "0.5"), ("1/2", "0.5"), (0.5, "0.5"), ("250", "250"), (2, "2"), ("1 1/2", "1.5"),
    (Decimal("3"), "3"), (" 1,25 ", "1.25"),
])
def test_parse_amount(v, exp):
    assert parse_amount(v) == Decimal(exp)


@pytest.mark.parametrize("v", ["etwas", "", "1/0", "-1", True, "1e30", 10**12])
def test_parse_amount_rejects(v):
    with pytest.raises(ValueError):
        parse_amount(v)


@pytest.mark.parametrize("d,s", [("1", "1"), ("2", "2"), ("0.5", "0,5"), ("1.25", "1,25"), ("2.000", "2"), ("10", "10")])
def test_format_factor(d, s):
    assert format_factor(Decimal(d)) == s


@pytest.mark.parametrize("s", ["0,5", "0.5"])
def test_parse_factor(s):
    assert parse_factor(s) == Decimal("0.5")


def test_scale_quantizes():
    assert scale(Decimal("100"), Decimal("0.333")) == Decimal("33.3")


def test_scale_has_no_exponent_notation():
    assert str(scale(Decimal("500"), Decimal("2"))) == "1000"
