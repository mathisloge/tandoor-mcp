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
    """The foods and units Tandoor has. Aliases: normalized alias -> id; only needed for matching."""
    foods: list[Named]
    units: list[Named]
    food_aliases: dict[str, int] = field(default_factory=dict)
    unit_aliases: dict[str, int] = field(default_factory=dict)

    def _of(self, kind: Kind) -> list[Named]:
        return self.foods if kind == "food" else self.units

    def _aliases(self, kind: Kind) -> dict[str, int]:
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
    rename: str = Field(min_length=1, description="neuer Name (Rezept) bzw. Name für das neu anzulegende Lebensmittel")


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
    """Items whose name or plural is the same after normalizing."""
    key = normalize(name)
    return [i for i in items if key in _keys(i)]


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


def _match(kind: Kind, name: str, stored: Stored) -> PlanItem:
    items, normalized = stored._of(kind), normalize(name)
    alias = stored._aliases(kind).get(normalized) if normalized else None
    hits = _alike(name, items)
    hits += [i for i in items if i.id == alias and i not in hits]
    key = f"{kind}:{normalized}"
    if match := _exact(name, items):
        # Another spelling of this name can mean another object, or stay unsure: it needs a key of its own then.
        return PlanItem(key if len(hits) == 1 else f"{kind}:={name}", kind, name, "sure", match)
    if not normalized:
        key = f"{kind}:={name}"
    if not hits and kind == "unit" and (canonical := UNIT_SYNONYMS.get(normalized)):
        hits = [exact] if (exact := _exact(canonical, items)) else _alike(canonical, items)
    if len(hits) == 1:
        return PlanItem(key, kind, name, "sure", hits[0])
    if candidates := hits[:MAX_CANDIDATES] or _fuzzy(name, items):
        return PlanItem(key, kind, name, "unsure", candidates=candidates)
    # A unit is never created silently.
    return PlanItem(key, kind, name, "unsure" if kind == "unit" else "new")


# --- the foods and units of a draft ------------------------------------------------------------------------------

@dataclass
class _New:
    kind: Kind
    name: str
    plural_name: str | None
    object: Named | None = None  # set once it is created


class DraftMatches:
    """One item per distinct food and unit of a draft: spellings that mean the same share one."""

    def __init__(self, draft: Draft, stored: Stored):
        self._items: dict[str, PlanItem] = {}
        self._keys: dict[tuple[Kind, str], str] = {}
        self._plurals: dict[str, str] = {}
        for ing in (i for s in draft.steps if isinstance(s, StepIn) for i in s.ingredients if not i.is_header):
            key = self._add("food", ing.food, stored)
            if ing.plural:
                self._plurals.setdefault(key, ing.plural)
            if ing.unit:
                self._add("unit", ing.unit, stored)

    def _add(self, kind: Kind, name: str, stored: Stored) -> str:
        if (kind, name) not in self._keys:
            item = _match(kind, name, stored)
            self._items.setdefault(item.key, item)
            self._keys[kind, name] = item.key
        return self._keys[kind, name]

    @property
    def items(self) -> list[PlanItem]:
        return list(self._items.values())

    def planned(self, kind: Kind, name: str) -> Named:
        """What a name in the draft stands for as long as nothing is decided."""
        item = self._items[self._keys[kind, name]]
        return item.match or Named(None, item.input)

    def resolve(self, decisions: dict[str, Decision], stored: Stored) -> "Resolution":
        """Apply the decisions to what Tandoor has now. Every unsure item needs one. Writes nothing; MatchError if
        something the plan relied on is gone or a new name is not clearly new."""
        targets: dict[str, Named | _New] = {}
        new: list[_New] = []
        for item in self._items.values():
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
                target = _existing(name, stored._of(item.kind)) or _pending(name, item.kind, new)
                if target is None:
                    target = _New(item.kind, name, self._plurals.get(item.key))
                    new.append(target)
                targets[item.key] = target
        return Resolution({ref: targets[key] for ref, key in self._keys.items()}, new, stored)


def _existing(name: str, items: list[Named]) -> Named | None:
    """The stored object a name about to be created already belongs to."""
    if exact := _exact(name, items):
        return exact
    hits = _alike(name, items)
    if len(hits) > 1:
        listed = ", ".join(f"„{h.name}“ (id {h.id})" for h in hits)
        raise MatchError(f"„{name}“ gibt es in Tandoor schon in mehreren Schreibweisen: {listed} — bitte eine davon "
                         f"mit use wählen oder einen anderen Namen nehmen")
    return hits[0] if hits else None


def _pending(name: str, kind: Kind, new: list[_New]) -> _New | None:
    key = normalize(name)
    return next((n for n in new if n.kind == kind and (n.name == name or key and normalize(n.name) == key)), None)


class Resolution:
    """The stored object behind every food and unit of a draft. Those still to be created have no id until create."""

    def __init__(self, targets: dict[tuple[Kind, str], Named | _New], new: list[_New], stored: Stored):
        self._targets = targets
        self._new = new
        self._stored = {kind: {o.id: o for o in stored._of(kind)} for kind in ("food", "unit")}
        self.created_foods: list[str] = []
        self.created_units: list[str] = []

    def get(self, kind: Kind, name: str) -> Named:
        target = self._targets[kind, name]
        if isinstance(target, _New):
            return target.object or Named(None, target.name, target.plural_name)
        return target

    def current(self, kind: Kind, ref: Named) -> Named:
        """The object a stored recipe refers to, under the name it has now: Tandoor renames an object that a
        recipe names differently. MatchError if it is gone."""
        if (stored := self._stored[kind].get(ref.id)) is None:
            raise MatchError(f"„{ref.name}“ gibt es in Tandoor nicht mehr — bitte neu planen")
        return stored

    async def create(self, client: "TandoorClient") -> None:
        """Create what is missing, units first. TandoorError propagates; created_* then hold what was created."""
        for new in sorted(self._new, key=lambda n: n.kind == "food"):
            if new.kind == "unit":
                new.object, created = await client.create_unit(new.name), self.created_units
            else:
                new.object, created = await client.create_food(new.name, new.plural_name), self.created_foods
            if new.object.id not in self._stored[new.kind]:
                created.append(new.object.name)


# --- keywords ----------------------------------------------------------------------------------------------------

@dataclass
class KeywordMatches:
    keywords: list[Named] = field(default_factory=list)  # id None: Tandoor creates it with the recipe
    new: list[dict] = field(default_factory=list)  # {"name", "similar": [existing names]}
    warnings: list[str] = field(default_factory=list)


def match_keywords(names: list[str], stored: list[Named]) -> KeywordMatches:
    """Keywords are never asked about: the worst a wrong one can do is to need fixing in Tandoor."""
    out = KeywordMatches()
    for name in names:
        hits = [exact] if (exact := _exact(name, stored)) else _alike(name, stored)
        if len(hits) > 1:
            listed = ", ".join(f"„{h.name}“" for h in hits)
            out.warnings.append(f"Das Schlagwort „{name}“ gibt es in Tandoor in mehreren Schreibweisen: {listed}. "
                                f"Verwendet wird „{hits[0].name}“.")
        keyword = hits[0] if hits else _alike_new(name, out.keywords) or Named(None, name)
        if keyword in out.keywords:
            continue
        out.keywords.append(keyword)
        if keyword.id is None:
            out.new.append({"name": name, "similar": [c.name for c in _fuzzy(name, stored)]})
    return out


def _alike_new(name: str, keywords: list[Named]) -> Named | None:
    return next(iter(_alike(name, [k for k in keywords if k.id is None])), None)
