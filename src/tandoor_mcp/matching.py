"""Which stored food, unit or keyword a name means: from the names in a draft, through match and decision, to the
stored object or the one to create. How item keys are built is known only here."""

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from tandoor_mcp.draft import Draft, StepIn
from tandoor_mcp.normalize import normalize

if TYPE_CHECKING:
    from tandoor_mcp.tandoor import TandoorClient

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


Kind = Literal["food", "unit"]


@dataclass(frozen=True)
class Named:
    """A food, unit or keyword. id None: not in Tandoor yet."""
    id: int | None
    name: str
    plural_name: str | None = None


@dataclass(frozen=True)
class Stored:
    """The foods and units Tandoor has. Aliases: normalized alias -> name it stands for; only needed for matching."""
    foods: list[Named]
    units: list[Named]
    food_aliases: dict[str, str] = field(default_factory=dict)
    unit_aliases: dict[str, str] = field(default_factory=dict)

    def _of(self, kind: Kind) -> list[Named]:
        return self.foods if kind == "food" else self.units

    def _aliases(self, kind: Kind) -> dict[str, str]:
        return self.food_aliases if kind == "food" else self.unit_aliases


@dataclass
class PlanItem:
    """One thing a plan checked. `key` is what `decisions` refer to it by."""
    key: str
    kind: Literal["food", "unit", "recipe_name", "base_recipe", "recipe"]
    input: str
    status: Literal["sure", "unsure", "new", "error"]
    match: Named | None = None
    candidates: list[Named] = field(default_factory=list)
    message: str = ""

    def to_dict(self) -> dict:
        def ref(n: Named) -> dict:
            return {"id": n.id, "name": n.name}

        return {"key": self.key, "kind": self.kind, "input": self.input, "status": self.status,
                "match": ref(self.match) if self.match else None,
                "candidates": [ref(c) for c in self.candidates], "message": self.message}


class _Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Use(_Decision):
    use: int = Field(description="id eines vorhandenen Lebensmittels bzw. einer vorhandenen Einheit")


class Create(_Decision):
    create: Literal[True]


class Rename(_Decision):
    rename: str = Field(min_length=1, description="neuer Name für das Rezept, das Lebensmittel oder die Einheit; gibt es "
                                                 "ein Lebensmittel oder eine Einheit dieses Namens schon, wird das "
                                                 "vorhandene Objekt verwendet")


class Abort(_Decision):
    abort: Literal[True]


Decision = Use | Create | Rename | Abort


class MatchError(Exception):
    """Message is German and meant for Claude to relay."""


# --- matching one name -------------------------------------------------------------------------------------------

def _keys(item: Named) -> set[str]:
    # A name of symbols only ("%") normalizes to "", which would make all such names equal.
    return {key for n in (item.name, item.plural_name) if n and (key := normalize(n))}


def _exact(name: str, items: list[Named]) -> Named | None:
    """The item with exactly this name, or else the only one with exactly this plural."""
    for item in items:
        if item.name == name:
            return item
    plurals = [i for i in items if i.plural_name == name]
    return plurals[0] if len(plurals) == 1 else None


def _alike(name: str, items: list[Named]) -> list[Named]:
    """Items whose name or plural is the same after normalizing; symbols only match literally."""
    key = normalize(name)
    return [i for i in items if (key in _keys(i) if key else name in (i.name, i.plural_name))]


def _hits(name: str, items: list[Named]) -> list[Named]:
    """The rule for every name: the exact one, or else all that are alike. Several mean that it is not clear which."""
    exact = _exact(name, items)
    return [exact] if exact else _alike(name, items)


def _fuzzy(name: str, items: list[Named]) -> list[Named]:
    key = normalize(name)
    if not key:
        return []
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


def _match(kind: Kind, name: str, stored: Stored) -> tuple[str, list[Named]]:
    """(item key, hits) of a name."""
    items, normalized = stored._of(kind), normalize(name)
    alike = _alike(name, items)
    if normalized in stored._aliases(kind) and normalized:
        alike += [i for i in _hits(stored._aliases(kind)[normalized], items) if i not in alike]
    if not alike and kind == "unit" and normalized in UNIT_SYNONYMS:
        alike = _hits(UNIT_SYNONYMS[normalized], items)
    exact = _exact(name, items)
    # If other spellings of an exact name can mean something else, it needs a key of its own.
    own_key = not normalized or exact and alike != [exact]
    return f"{kind}:={name}" if own_key else f"{kind}:{normalized}", [exact] if exact else alike


# --- the foods and units of a draft ------------------------------------------------------------------------------

class DraftMatches:
    """One item per distinct food and unit of a draft: spellings that mean the same share one."""

    def __init__(self, draft: Draft, stored: Stored):
        ingredients = [i for s in draft.steps if isinstance(s, StepIn) for i in s.ingredients if not i.is_header]
        self._plurals = {("food", i.food): i.plural for i in reversed(ingredients) if i.plural}
        self._items: dict[tuple[Kind, str], PlanItem] = {}  # by kind and name in the draft
        missing: dict[tuple[Kind, Named], PlanItem] = {}
        names = [ref for i in ingredients for ref in (("food", i.food), ("unit", i.unit)) if ref[1]]
        # A name given with its plural comes first, so that the plural elsewhere in the draft finds it.
        for kind, name in sorted(names, key=lambda ref: ref not in self._plurals):
            if (kind, name) in self._items:
                continue
            key, hits = _match(kind, name, stored)
            if not hits:
                known = _hits(name, [n for k, n in missing if k == kind])
                if len(known) == 1:
                    self._items[kind, name] = missing[kind, known[0]]
                    continue
            item = _item(key, kind, name, hits, stored)
            self._items[kind, name] = next((i for i in self._items.values() if i.key == key), item)
            if not hits:
                missing[kind, Named(None, name, self._plurals.get((kind, name)))] = item
        self._items = {ref: self._items[ref] for ref in names}

    @property
    def items(self) -> list[PlanItem]:
        return list({item.key: item for item in self._items.values()}.values())

    def planned(self, kind: Kind, name: str) -> Named:
        """What a name in the draft stands for as long as nothing is decided."""
        item = self._items[kind, name]
        return item.match or Named(None, item.input)

    def resolve(self, decisions: dict[str, Decision], stored: Stored) -> "Resolution":
        """Apply the decisions to what Tandoor has now. Every unsure item needs one. Writes nothing; MatchError if
        something the plan relied on is gone or a new name is not clearly new."""
        targets: dict[str, Named] = {}
        missing: dict[Kind, list[Named]] = {"food": [], "unit": []}

        def plural(item: PlanItem) -> str | None:  # it belongs to the name in the draft, not to a new one
            return None if isinstance(decisions.get(item.key), Rename) else self._plurals.get((item.kind, item.input))

        for item in sorted(self.items, key=lambda i: plural(i) is None):  # plurals first, as when matching
            decision = decisions.get(item.key)
            by_id = {o.id: o for o in stored._of(item.kind)}
            if isinstance(decision, Use):
                if decision.use not in by_id:
                    raise MatchError(f"{item.input}: id {decision.use} gibt es in Tandoor nicht (mehr)")
                targets[item.key] = by_id[decision.use]
            elif decision is None and item.match:
                if item.match.id not in by_id:
                    raise MatchError(f"„{item.match.name}“ gibt es in Tandoor nicht mehr — bitte neu planen")
                targets[item.key] = by_id[item.match.id]
            else:  # a "new" food needs no decision: creating it is the default
                name = decision.rename if isinstance(decision, Rename) else item.input
                hits = _hits(name, stored._of(item.kind) + missing[item.kind])
                if len(hits) > 1:
                    listed = ", ".join(f"„{h.name}“ ({'neu' if h.id is None else f'id {h.id}'})" for h in hits)
                    raise MatchError(f"„{name}“ ist nicht eindeutig, es passt auf {listed} — bitte eines davon mit "
                                     f"use wählen oder einen anderen Namen nehmen")
                if not hits:
                    hits = [Named(None, name, plural(item))]
                    missing[item.kind] += hits
                targets[item.key] = hits[0]
        return Resolution({ref: targets[item.key] for ref, item in self._items.items()}, missing, stored)


def _item(key: str, kind: Kind, name: str, hits: list[Named], stored: Stored) -> PlanItem:
    if len(hits) == 1:
        return PlanItem(key, kind, name, "sure", hits[0])
    if candidates := hits[:MAX_CANDIDATES] or _fuzzy(name, stored._of(kind)):
        return PlanItem(key, kind, name, "unsure", candidates=candidates)
    # A unit is never created silently.
    return PlanItem(key, kind, name, "unsure" if kind == "unit" else "new")


class Resolution:
    """The stored object behind every food and unit of a draft. Those still to be created have no id until create."""

    def __init__(self, targets: dict[tuple[Kind, str], Named], missing: dict[Kind, list[Named]], stored: Stored):
        self._targets = targets
        self._missing = missing
        self._stored = {kind: {o.id: o for o in stored._of(kind)} for kind in ("food", "unit")}
        self._created: dict[tuple[Kind, Named], Named] = {}

    @property
    def created_foods(self) -> list[str]:
        return [o.name for (kind, _), o in self._created.items() if kind == "food"]

    @property
    def created_units(self) -> list[str]:
        return [o.name for (kind, _), o in self._created.items() if kind == "unit"]

    def get(self, kind: Kind, name: str) -> Named:
        target = self._targets[kind, name]
        return self._created.get((kind, target), target)

    def current(self, kind: Kind, ref: Named) -> Named:
        """The object a stored recipe refers to, under the name it has now: Tandoor renames an object that a
        recipe names differently. MatchError if it is gone."""
        if (stored := self._stored[kind].get(ref.id)) is None:
            raise MatchError(f"„{ref.name}“ gibt es in Tandoor nicht mehr — bitte neu planen")
        return stored

    async def create(self, client: "TandoorClient") -> None:
        """Create what is missing, units first. TandoorError propagates; created_* then hold what was created."""
        for unit in self._missing["unit"]:
            self._created["unit", unit] = await client.create_unit(unit.name)
        for food in self._missing["food"]:
            self._created["food", food] = await client.create_food(food.name, food.plural_name)


# --- keywords ----------------------------------------------------------------------------------------------------

@dataclass
class KeywordMatches:
    keywords: list[Named] = field(default_factory=list)  # id None: Tandoor creates it with the recipe
    new: list[dict] = field(default_factory=list)  # {"name", "similar": [existing names]}
    warnings: list[str] = field(default_factory=list)

    def refreshed(self, stored: list[Named]) -> "KeywordMatches":
        """The same keywords as Tandoor has them now. Only those that were new are matched again. MatchError if one
        is gone."""
        by_id = {k.id: k for k in stored}
        out = KeywordMatches(warnings=list(self.warnings))
        for planned in self.keywords:
            if planned.id is None:
                again = match_keywords([planned.name], stored)
                out.warnings += again.warnings
                keyword = again.keywords[0]
            elif planned.id in by_id:
                keyword = by_id[planned.id]
            else:
                raise MatchError(f"Das Schlagwort „{planned.name}“ gibt es in Tandoor nicht mehr — bitte neu planen")
            if keyword not in out.keywords:
                out.keywords.append(keyword)
        return out


def match_keywords(names: list[str], stored: list[Named]) -> KeywordMatches:
    """Keywords are never asked about: the worst a wrong one can do is to need fixing in Tandoor."""
    out = KeywordMatches()
    for name in names:
        hits = _hits(name, stored)
        if len(hits) > 1:
            listed = ", ".join(f"„{h.name}“" for h in hits)
            out.warnings.append(f"Das Schlagwort „{name}“ gibt es in Tandoor in mehreren Schreibweisen: {listed}. "
                                f"Verwendet wird „{hits[0].name}“.")
        hits = hits or _hits(name, [k for k in out.keywords if k.id is None])
        keyword = hits[0] if hits else Named(None, name)
        if keyword in out.keywords:
            continue
        out.keywords.append(keyword)
        if keyword.id is None:
            out.new.append({"name": name, "similar": [c.name for c in _fuzzy(name, stored)]})
    return out
