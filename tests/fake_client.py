"""In-memory stand-in for TandoorClient, with the same async methods. Records every write in `created`."""

import copy
import json
from pathlib import Path

from tandoor_mcp.matching import Named
from tandoor_mcp.normalize import normalize
from tandoor_mcp.tandoor import BASE_KEYWORD, TandoorError, TandoorNotFound

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> list[Named]:
    return [Named(r["id"], r["name"], r["plural_name"]) for r in json.loads((FIXTURES / name).read_text())]


class FakeClient:
    def __init__(self, foods: list[Named] | None = None, units: list[Named] | None = None):
        self._foods = list(_load("foods.json") if foods is None else foods)
        self._units = list(_load("units.json") if units is None else units)
        self.food_aliases: dict[str, int] = {}
        self.unit_aliases: dict[str, int] = {}
        self.recipes: dict[int, dict] = {}
        self.created: list[tuple[str, str]] = []  # ("food"|"unit"|"recipe", name), in call order
        # Foods/units Tandoor would create on its own because a recipe payload named one that does not exist.
        self.implicitly_created: list[tuple[str, str]] = []
        self.payloads: list[dict] = []  # every create_recipe payload exactly as sent
        self.fail_create_recipe = False
        self.fail_update_recipe = False
        self._next_id = 100_000
        self._updates = 0
        self.extra_keywords: list[str] = []  # keywords that exist without any recipe carrying them

    # --- test helpers -------------------------------------------------------------------------
    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    def add_recipe(self, recipe: dict, base: bool = True) -> dict:
        recipe = {"keywords": [{"name": BASE_KEYWORD}] if base else [], "description": "",
                  "updated_at": "2026-11-01T10:00:00+01:00", **copy.deepcopy(recipe)}
        self.recipes[recipe["id"]] = recipe
        return recipe

    def remove_food(self, name: str) -> None:
        self._foods = [f for f in self._foods if f.name != name]

    def add_food(self, name: str, plural_name: str | None = None) -> Named:
        return self._get_or_create_food(name, plural_name)[0]

    def food(self, name: str) -> Named:
        return next(f for f in self._foods if f.name == name)

    # --- TandoorClient interface --------------------------------------------------------------
    async def foods(self) -> list[Named]:
        return list(self._foods)

    async def units(self) -> list[Named]:
        return list(self._units)

    async def aliases(self, kind: str) -> dict[str, int]:
        return dict(self.food_aliases if kind == "FOOD_ALIAS" else self.unit_aliases)

    async def keyword_name(self, name: str) -> str | None:
        for r in self.recipes.values():
            for k in r.get("keywords", []):
                if normalize(k["name"]) == normalize(name):
                    return k["name"]
        return None

    async def keyword_usage(self) -> list[dict]:
        counts: dict[str, int] = {}
        for r in self.recipes.values():
            for k in r.get("keywords", []):
                counts[k["name"]] = counts.get(k["name"], 0) + 1
        for name in self.extra_keywords:
            counts.setdefault(name, 0)
        usage = [{"name": n, "recipes": c} for n, c in counts.items()]
        return sorted(usage, key=lambda u: (-u["recipes"], normalize(u["name"])))

    async def keywords(self) -> list[Named]:
        return [Named(i, u["name"]) for i, u in enumerate(await self.keyword_usage(), start=1)]

    async def keyword_id(self, name: str) -> int | None:
        used = any(normalize(k["name"]) == normalize(name) for r in self.recipes.values() for k in r.get("keywords", []))
        return 1 if used and normalize(name) == normalize(BASE_KEYWORD) else None

    async def base_recipes(self, query: str | None = None) -> list[dict]:
        return [copy.deepcopy(r) for r in self.recipes.values()
                if any(k["name"] == BASE_KEYWORD for k in r.get("keywords", []))
                and (not query or normalize(query) in normalize(r["name"]))]

    async def recipe(self, recipe_id: int) -> dict:
        if recipe_id not in self.recipes:
            raise TandoorNotFound(f"Tandoor GET /api/recipe/{recipe_id}/: HTTP 404")
        return copy.deepcopy(self.recipes[recipe_id])

    async def all_recipes(self) -> list[dict]:
        return [copy.deepcopy(r) for r in self.recipes.values()]

    async def recipe_name_exists(self, name: str, exclude_id: int | None = None) -> bool:
        return any(normalize(r["name"]) == normalize(name) and r["id"] != exclude_id for r in self.recipes.values())

    async def search_foods(self, text: str) -> list[Named]:
        return [f for f in self._foods if normalize(text) in normalize(f.name)][:20]

    async def search_units(self, text: str) -> list[Named]:
        return [u for u in self._units if normalize(text) in normalize(u.name)][:20]

    # Tandoor's Food/UnitSerializer.create: get-or-create, by name__iexact or plural_name__iexact.
    @staticmethod
    def _existing(items: list[Named], name: str) -> Named | None:
        name = name.strip().casefold()
        return next((i for i in items if name in (i.name.casefold(), (i.plural_name or "").casefold())), None)

    def _get_or_create_food(self, name: str, plural_name: str | None) -> tuple[Named, bool]:
        if found := self._existing(self._foods, name):
            return found, False
        food = Named(self._id(), name.strip(), plural_name)
        self._foods.append(food)
        return food, True

    def _get_or_create_unit(self, name: str) -> tuple[Named, bool]:
        if found := self._existing(self._units, name):
            return found, False
        unit = Named(self._id(), name.strip(), name.strip())  # Tandoor sets plural_name = name for units
        self._units.append(unit)
        return unit, True

    async def create_food(self, name: str, plural_name: str | None) -> Named:
        self.created.append(("food", name))
        return self._get_or_create_food(name, plural_name)[0]

    async def create_unit(self, name: str) -> Named:
        self.created.append(("unit", name))
        return self._get_or_create_unit(name)[0]

    async def create_recipe(self, payload: dict) -> dict:
        self.created.append(("recipe", payload["name"]))
        self.payloads.append(copy.deepcopy(payload))
        if self.fail_create_recipe:
            raise TandoorError("Tandoor POST /api/recipe/: HTTP 400: {'steps': ['invalid']}")
        recipe = {"id": self._id(), "updated_at": "2026-11-01T10:00:00+01:00", **copy.deepcopy(payload)}
        self._resolve_nested(recipe["steps"])
        self.recipes[recipe["id"]] = recipe
        return recipe

    # Tandoor's PATCH (drf-writable-nested): given fields replace, keywords and steps are replaced as a whole.
    async def update_recipe(self, recipe_id: int, payload: dict) -> dict:
        self.created.append(("update", payload.get("name", self.recipes[recipe_id]["name"])))
        self.payloads.append(copy.deepcopy(payload))
        if self.fail_update_recipe:
            raise TandoorError(f"Tandoor PATCH /api/recipe/{recipe_id}/: HTTP 500: server error")
        recipe = self.recipes[recipe_id]
        recipe.update(copy.deepcopy(payload))
        if "steps" in payload:
            for step in recipe["steps"]:
                step["id"] = self._id()
            self._resolve_nested(recipe["steps"])
        self._updates += 1
        recipe["updated_at"] = f"2026-11-01T11:00:00.{self._updates:06d}+01:00"
        return copy.deepcopy(recipe)

    def _resolve_nested(self, steps: list[dict]) -> None:
        for step in steps:
            for ing in step["ingredients"]:
                if ing.get("food"):
                    food, new = self._get_or_create_food(ing["food"]["name"], None)
                    ing["food"] = {"id": food.id, "name": food.name, "plural_name": food.plural_name}
                    if new:
                        self.implicitly_created.append(("food", food.name))
                if ing.get("unit"):
                    unit, new = self._get_or_create_unit(ing["unit"]["name"])
                    ing["unit"] = {"id": unit.id, "name": unit.name, "plural_name": unit.plural_name}
                    if new:
                        self.implicitly_created.append(("unit", unit.name))
