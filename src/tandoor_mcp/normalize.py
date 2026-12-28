"""Name normalization and German number handling shared by matching, drafts and expansion."""

import re
import unicodedata
from decimal import Decimal, InvalidOperation

_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})
_NON_WORD = re.compile(r"[^\w\s]|_")
_SPACES = re.compile(r"\s+")
_THOUSANDTH = Decimal("0.001")
# Far above any real amount, far below the 28-digit context where quantize() raises InvalidOperation.
_MAX_AMOUNT = Decimal(10) ** 9


def normalize(s: str) -> str:
    """Comparison key for food/unit/recipe names: case, umlaut spelling, ß and punctuation do not matter."""
    s = unicodedata.normalize("NFC", s).casefold()  # casefold also turns ß into ss
    s = s.translate(_UMLAUTS)
    s = _NON_WORD.sub(" ", s)
    return _SPACES.sub(" ", s).strip()


def _plain(d: Decimal) -> Decimal:
    """Strip trailing zeros without switching to exponent notation (1000, not 1E+3)."""
    return d.quantize(Decimal(1)) if d == d.to_integral_value() else d.normalize()


def _decimal(s: str) -> Decimal:
    try:
        d = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"keine Zahl: {s!r}") from None
    if not d.is_finite():
        raise ValueError(f"keine Zahl: {s!r}")
    return d


def parse_amount(v: str | int | float | Decimal) -> Decimal:
    """Amount as Claude writes it: 250, 0.5, "0,5", "1/2", "1 1/2". Raises ValueError otherwise."""
    if isinstance(v, bool):
        raise ValueError(f"keine Zahl: {v!r}")
    if isinstance(v, (int, float, Decimal)):
        d = _decimal(str(v))
    else:
        parts = v.strip().replace(",", ".").split()
        if not parts or len(parts) > 2:
            raise ValueError(f"keine Zahl: {v!r}")
        d = Decimal(0)
        for part in parts:
            if "/" in part:
                num, _, den = part.partition("/")
                denominator = _decimal(den)
                if denominator == 0:
                    raise ValueError(f"keine Zahl: {v!r}")
                d += _decimal(num) / denominator
            else:
                d += _decimal(part)
    if d < 0:
        raise ValueError(f"negative Menge: {v!r}")
    if d >= _MAX_AMOUNT:
        raise ValueError(f"Menge zu groß: {v!r}")
    return _plain(d)


def parse_factor(s: str) -> Decimal:
    return parse_amount(s)


def format_factor(d: Decimal) -> str:
    """German rendering for step names and link lines: 2, 0,5, 1,25."""
    return format(_plain(d), "f").replace(".", ",")


def scale(amount: Decimal, factor: Decimal) -> Decimal:
    return _plain((amount * factor).quantize(_THOUSANDTH))
