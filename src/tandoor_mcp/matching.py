"""Classify a food or unit name against Tandoor's existing ones: sure, unsure (with candidates) or new."""

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Literal

from tandoor_mcp.normalize import normalize

MAX_CANDIDATES = 3
# Calibrated on the real food list (669 foods, 2026-10-31): 24 pairs of distinct names reach 0.85, mostly
# plural/spelling variants ("tomate"/"tomaten", "thunfisch"/"tunfisch"), a few genuinely different foods
# ("gesalzene"/"ungesalzene butter", "haferflocken"/"hefeflocken"). A fuzzy hit is only ever "unsure", so a
# false hit costs one question, never a wrong merge. Typos are caught: "zwibel" 0.92, "hackflesch" 0.95.
SIMILARITY_THRESHOLD = 0.85

# normalized spelling -> canonical unit name as stored in Tandoor
UNIT_SYNONYMS: dict[str, str] = {
    **dict.fromkeys(["el", "essl", "essloeffel"], "EL"),
    **dict.fromkeys(["tl", "teel", "teeloeffel"], "TL"),
    **dict.fromkeys(["g", "gr", "gramm"], "g"),
    **dict.fromkeys(["kg", "kilo", "kilogramm"], "kg"),
    **dict.fromkeys(["ml", "milliliter"], "ml"),
    **dict.fromkeys(["l", "liter"], "l"),
    **dict.fromkeys(["prise", "prisen"], "Prise"),
    **dict.fromkeys(["stk", "stueck", "stuecke"], "Stk"),
    **dict.fromkeys(["bund", "bd"], "Bund"),
    **dict.fromkeys(["dose", "dosen"], "Dose"),
    **dict.fromkeys(["pck", "pckg", "paeckchen", "packung"], "Pck."),
}


@dataclass(frozen=True)
class Named:
    id: int
    name: str
    plural_name: str | None = None


@dataclass(frozen=True)
class MatchResult:
    status: Literal["sure", "unsure", "new"]
    match: Named | None = None
    candidates: list[Named] = field(default_factory=list)


def _keys(item: Named) -> set[str]:
    return {normalize(n) for n in (item.name, item.plural_name) if n}


def _exact(name: str, items: list[Named], aliases: dict[str, int]) -> MatchResult | None:
    key = normalize(name)
    hits = [i for i in items if key in _keys(i)]
    if key in aliases:
        hits += [i for i in items if i.id == aliases[key] and i not in hits]
    if not hits:
        return None
    if len(hits) == 1:
        return MatchResult("sure", hits[0])
    # Tandoor already holds near-duplicates that differ only by case or punctuation ("Stk"/"Stk.").
    literal = [i for i in hits if name.strip() in (i.name, i.plural_name)]
    if len(literal) == 1:
        return MatchResult("sure", literal[0])
    return MatchResult("unsure", candidates=hits[:MAX_CANDIDATES])


def _fuzzy(name: str, items: list[Named]) -> list[Named]:
    key = normalize(name)
    scored: list[tuple[float, Named]] = []
    for item in items:
        best = 0.0
        for k in _keys(item):
            ratio = SequenceMatcher(None, key, k).ratio()
            contained = f" {key} " in f" {k} " or f" {k} " in f" {key} "
            if contained or ratio >= SIMILARITY_THRESHOLD:
                best = max(best, ratio, 0.5 if contained else 0.0)
        if best:
            scored.append((best, item))
    scored.sort(key=lambda s: (-s[0], s[1].name))
    return [item for _, item in scored[:MAX_CANDIDATES]]


def match_food(name: str, foods: list[Named], aliases: dict[str, int]) -> MatchResult:
    if result := _exact(name, foods, aliases):
        return result
    if candidates := _fuzzy(name, foods):
        return MatchResult("unsure", candidates=candidates)
    return MatchResult("new")


def match_unit(name: str, units: list[Named], aliases: dict[str, int]) -> MatchResult:
    """Like match_food, but a unit is never created silently: "new" comes back as "unsure" without candidates."""
    result = _exact(name, units, aliases)
    if result is None and (canonical := UNIT_SYNONYMS.get(normalize(name))):
        result = _exact(canonical, units, {})
    if result:
        return result
    return MatchResult("unsure", candidates=_fuzzy(name, units))
