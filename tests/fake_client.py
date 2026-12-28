"""In-memory stand-in for TandoorClient, with the same async methods. Records every write in `created`."""

import copy
import json
from dataclasses import replace
from pathlib import Path

from tandoor_mcp.matching import Named
from tandoor_mcp.normalize import normalize
from tandoor_mcp.tandoor import BASE_KEYWORD, TandoorError, TandoorNotFound

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> list[Named]:
    return [Named(r["id"], r["name"], r["plural_name"]) for r in json.loads((FIXTURES / name).read_text())]


def _ref(o: Named) -> dict:
    return {"id": o.id, "name": o.name, "plural_name": o.plural_name}


_STEP_DEFAULTS = {"name": "", "instruction": "", "time": 0, "order": 0, "file": None, "step_recipe": None,
                  "show_ingredients_table": True, "show_as_header": True, "ingredients": []}
_INGREDIENT_DEFAULTS = {"food": None, "unit": None, "amount": 0, "note": None, "order": 0, "is_header": False,
                        "no_amount": False, "original_text": None}


def _in_order(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: r["order"])


def _require(fields: dict, *names: str) -> None:
    if missing := [n for n in names if n not in fields]:
        raise TandoorError(f"Tandoor: HTTP 400: {{'{missing[0]}': ['required']}}")


class FakeClient:
    def __init__(self, foods: list[Named] | None = None, units: list[Named] | None = None):
        self._objects: dict[str, list[Named]] = {
            "food": list(_load("foods.json") if foods is None else foods),
            "unit": list(_load("units.json") if units is None else units),
            "keyword": [],
        }
        self.food_aliases: dict[str, str] = {}  # normalized alias -> name of the target
        self.unit_aliases: dict[str, str] = {}
        self.recipes: dict[int, dict] = {}
        # Every step and ingredient by id, also those no recipe holds any more: Tandoor detaches rows, it keeps them.
        self._rows: dict[str, dict[int, dict]] = {"step": {}, "ingredient": {}}
        self.files: dict[int, str] = {}  # id -> name
        self.created: list[tuple[str, str]] = []  # ("food"|"unit"|"recipe", name), in call order
        # Foods/units Tandoor would create on its own because a recipe payload named one that does not exist.
        self.implicitly_created: list[tuple[str, str]] = []
        # Foods, units and keywords renamed for the whole space because a recipe payload carried another name for an id.
        self.renamed: list[tuple[str, str, str]] = []
        self.payloads: list[dict] = []  # every create_recipe payload exactly as sent
        self.fail_create_recipe = False
        self.fail_update_recipe = False
        self._next_id = 100_000
        self._updates = 0

    # --- test helpers -------------------------------------------------------------------------
    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    def add_recipe(self, recipe: dict, base: bool = True) -> dict:
        """Its foods, units and keywords go by name; the ids become those of the stored objects. Rows without an id
        get one, and every row what Tandoor shows for fields that were never set."""
        recipe = {"keywords": [{"name": BASE_KEYWORD}] if base else [], "description": "",
                  "updated_at": "2026-11-01T10:00:00+01:00", **copy.deepcopy(recipe)}
        recipe["keywords"] = [_ref(self.add("keyword", k["name"])) for k in recipe["keywords"]]
        recipe["steps"] = [self._add_row("step", _STEP_DEFAULTS, step) for step in recipe["steps"]]
        for step in recipe["steps"]:
            step["ingredients"] = [self._add_row("ingredient", _INGREDIENT_DEFAULTS, i) for i in step["ingredients"]]
            for ing in step["ingredients"]:
                for kind in ("food", "unit"):
                    if ing.get(kind):
                        ing[kind] = _ref(self.add(kind, ing[kind]["name"]))
        self.recipes[recipe["id"]] = recipe
        return recipe

    def add(self, kind: str, name: str, plural_name: str | None = None) -> Named:
        """The object with exactly this name, created if need be. Near-duplicates are possible, as in Tandoor's UI."""
        found = next((o for o in self._objects[kind] if o.name == name), None)
        return found or self._create(kind, name, plural_name)

    def rename(self, kind: str, old: str, new: str) -> None:
        self._objects[kind] = [replace(o, name=new) if o.name == old else o for o in self._objects[kind]]

    def remove(self, kind: str, name: str) -> None:
        self._objects[kind] = [o for o in self._objects[kind] if o.name != name]

    def add_file(self, name: str) -> dict:
        """The file as a step shows it."""
        file_id = self._id()
        self.files[file_id] = name
        return {"id": file_id, "name": name, "file_download": f"https://tandoor/api/download-file/{file_id}/"}

    def _add_row(self, table: str, defaults: dict, fields: dict) -> dict:
        row = {**copy.deepcopy(defaults), **fields}
        if row.get("id") is None or row["id"] in self._rows[table]:
            row["id"] = self._id()
        self._rows[table][row["id"]] = row
        return row

    def food(self, name: str) -> Named:
        return next(f for f in self._objects["food"] if f.name == name)

    # --- TandoorClient interface --------------------------------------------------------------
    async def foods(self) -> list[Named]:
        return list(self._objects["food"])

    async def units(self) -> list[Named]:
        return list(self._objects["unit"])

    async def aliases(self, kind: str) -> dict[str, str]:
        return dict(self.food_aliases if kind == "FOOD_ALIAS" else self.unit_aliases)

    async def keyword_usage(self) -> list[dict]:
        used = [k["id"] for r in self.recipes.values() for k in r.get("keywords", [])]
        usage = [{"name": k.name, "recipes": used.count(k.id)} for k in self._objects["keyword"]]
        return sorted(usage, key=lambda u: (-u["recipes"], normalize(u["name"])))

    async def keywords(self) -> list[Named]:
        return list(self._objects["keyword"])

    async def keyword_id(self, name: str) -> int | None:
        hits = [k for k in self._objects["keyword"] if normalize(k.name) == normalize(name)]
        return min(hits, key=lambda k: k.name != name).id if hits else None

    async def base_recipes(self, query: str | None = None) -> list[dict]:
        keyword = await self.keyword_id(BASE_KEYWORD)
        return [self._shown(r) for r in self.recipes.values()
                if any(k["id"] == keyword for k in r.get("keywords", []))
                and (not query or normalize(query) in normalize(r["name"]))]

    async def recipe(self, recipe_id: int) -> dict:
        if recipe_id not in self.recipes:
            raise TandoorNotFound(f"Tandoor GET /api/recipe/{recipe_id}/: HTTP 404")
        return self._shown(self.recipes[recipe_id])

    async def all_recipes(self) -> list[dict]:
        return [self._shown(r) for r in self.recipes.values()]

    async def recipe_name_exists(self, name: str, exclude_id: int | None = None) -> bool:
        return any(normalize(r["name"]) == normalize(name) and r["id"] != exclude_id for r in self.recipes.values())

    async def search_foods(self, text: str) -> list[Named]:
        return [f for f in self._objects["food"] if normalize(text) in normalize(f.name)][:20]

    async def search_units(self, text: str) -> list[Named]:
        return [u for u in self._objects["unit"] if normalize(text) in normalize(u.name)][:20]

    async def create_food(self, name: str, plural_name: str | None) -> Named:
        self.created.append(("food", name))
        return self._get_or_create("food", name, plural_name)[0]

    async def create_unit(self, name: str) -> Named:
        self.created.append(("unit", name))
        return self._get_or_create("unit", name)[0]

    async def file(self, file_id: int) -> dict:
        if file_id not in self.files:
            raise TandoorNotFound(f"Tandoor GET /api/user-file/{file_id}/: HTTP 404")
        return {"id": file_id, "name": self.files[file_id]}

    async def create_recipe(self, payload: dict) -> dict:
        self.created.append(("recipe", payload["name"]))
        self.payloads.append(copy.deepcopy(payload))
        if self.fail_create_recipe:
            raise TandoorError("Tandoor POST /api/recipe/: HTTP 400: {'steps': ['invalid']}")
        recipe = {"id": self._id(), "updated_at": "2026-11-01T10:00:00+01:00", "steps": []}
        self._write(recipe, copy.deepcopy(payload))
        self.recipes[recipe["id"]] = recipe
        return self._shown(recipe)

    async def update_recipe(self, recipe_id: int, payload: dict) -> dict:
        self.created.append(("update", payload.get("name", self.recipes[recipe_id]["name"])))
        self.payloads.append(copy.deepcopy(payload))
        if self.fail_update_recipe:
            raise TandoorError(f"Tandoor PATCH /api/recipe/{recipe_id}/: HTTP 500: server error")
        recipe = self.recipes[recipe_id]
        for ing in (i for s in payload.get("steps", []) for i in s.get("ingredients", [])):
            try:
                float(ing.get("amount", 0))  # values are checked up front, missing ones only when a row is written
            except ValueError:
                raise TandoorError("Tandoor: HTTP 400: {'amount': ['invalid']}") from None
        self._updates += 1
        recipe["updated_at"] = f"2026-11-01T11:00:00.{self._updates:06d}+01:00"
        self._write(recipe, copy.deepcopy(payload))
        return self._shown(recipe)

    # --- rows as Tandoor writes them (drf-writable-nested) ---------------------------------------
    # One after the other and without a transaction: an error leaves what was written before it.
    def _write(self, recipe: dict, payload: dict) -> None:
        steps = payload.pop("steps", None)
        keywords = payload.pop("keywords", None)
        recipe.update(payload)
        if keywords is not None:
            found = [self._resolve("keyword", k) for k in keywords]
            recipe["keywords"] = [_ref(k) for k in found if k is not None]  # an unknown id is silently dropped
        if steps is not None:
            recipe["steps"] = self._write_rows("step", steps)

    def _write_rows(self, table: str, payloads: list[dict]) -> list[dict]:
        write = self._write_step if table == "step" else self._write_ingredient
        rows = []
        for fields in payloads:
            if "id" not in fields:
                rows.append(write(None, fields))
            elif row := self._rows[table].get(fields.pop("id")):
                rows.append(write(row, fields))
            # an unknown id, or null, is silently dropped
        return rows

    def _write_step(self, row: dict | None, fields: dict) -> dict:
        if row is None:
            _require(fields, "ingredients")
            row = self._add_row("step", _STEP_DEFAULTS, {"ingredients": []})
        ingredients = fields.pop("ingredients", None)
        if fields.get("file") and fields["file"]["id"] not in self.files:
            del fields["file"]
        row.update(fields)
        if ingredients is not None:
            row["ingredients"] = self._write_rows("ingredient", ingredients)
        return row

    def _write_ingredient(self, row: dict | None, fields: dict) -> dict:
        new = row is None
        if new:
            _require(fields, "food", "unit", "amount")
        else:
            fields.pop("original_text", None)
        for kind in ("food", "unit"):
            if fields.get(kind):
                stored = self._resolve(kind, fields[kind])
                if stored is None and new:
                    raise TandoorError(f"Tandoor: HTTP 400: {{'{kind}': ['required']}}")
                fields[kind] = _ref(stored) if stored else row[kind]
        if new:
            return self._add_row("ingredient", _INGREDIENT_DEFAULTS, fields)
        row.update(fields)
        return row

    # --- foods, units and keywords as Tandoor treats them ---------------------------------------
    def _by_id(self, kind: str, object_id: int | None) -> Named | None:
        return next((o for o in self._objects[kind] if o.id == object_id), None)

    def _shown(self, recipe: dict) -> dict:
        """A GET: rows in their order, amounts rounded, and the objects a recipe refers to under the name they have
        now."""
        recipe = copy.deepcopy(recipe)
        recipe["steps"] = _in_order(recipe.get("steps", []))
        for step in recipe["steps"]:
            step["ingredients"] = _in_order(step["ingredients"])
            for ing in step["ingredients"]:
                ing["amount"] = round(float(ing["amount"]), 4)
        refs = [("keyword", k) for k in recipe.get("keywords", [])]
        refs += [(kind, ing[kind]) for step in recipe.get("steps", []) for ing in step["ingredients"]
                 for kind in ("food", "unit") if ing.get(kind)]
        for kind, ref in refs:
            if stored := self._by_id(kind, ref.get("id")):
                ref.update(_ref(stored))
        return recipe

    def _create(self, kind: str, name: str, plural_name: str | None = None) -> Named:
        # Tandoor sets plural_name = name for units.
        new = Named(self._id(), name.strip(), name.strip() if kind == "unit" else plural_name)
        self._objects[kind].append(new)
        return new

    def _get_or_create(self, kind: str, name: str, plural_name: str | None = None) -> tuple[Named, bool]:
        """Foods and units by name__iexact or plural_name__iexact, first hit; keywords by their exact name."""
        name = name.strip()
        for o in self._objects[kind]:
            if name == o.name or (kind != "keyword"
                                  and name.casefold() in (o.name.casefold(), (o.plural_name or "").casefold())):
                return o, False
        return self._create(kind, name, plural_name), True

    def _resolve(self, kind: str, ref: dict) -> Named | None:
        """What a reference in a recipe payload lands on. An id wins, and a differing name next to it renames the
        object; None if the id is unknown."""
        if "id" not in ref:
            stored, new = self._get_or_create(kind, ref["name"])
            if new and kind != "keyword":
                self.implicitly_created.append((kind, stored.name))
            return stored
        if (stored := self._by_id(kind, ref["id"])) is None or ref["name"] == stored.name:
            return stored
        if any(o.name == ref["name"] for o in self._objects[kind]):
            raise TandoorError("Tandoor: HTTP 500: duplicate key value violates unique constraint")
        self.renamed.append((kind, stored.name, ref["name"]))
        self.rename(kind, stored.name, ref["name"])
        return self._by_id(kind, ref["id"])
