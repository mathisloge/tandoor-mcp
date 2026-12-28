"""Async client for the parts of Tandoor's REST API the connector uses. The only module that does HTTP.

It reads, creates foods, units and recipes, and updates a recipe only through save_recipe after a snapshot was
written. It never deletes: that is the connector's damage limit if the GitHub login behind it is ever compromised.
"""

import asyncio
from collections import Counter
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from tandoor_mcp.draft import BASE_KEYWORD
from tandoor_mcp.matching import Named
from tandoor_mcp.normalize import normalize

_PAGE_SIZE = 200  # Tandoor's max_page_size
_CONCURRENT_GETS = 8


class TandoorError(Exception):
    pass


class TandoorNotFound(TandoorError):
    """HTTP 404 — the object does not exist (as opposed to Tandoor being down or the token being refused)."""


def _named(r: dict) -> Named:
    return Named(r["id"], r["name"], r.get("plural_name") or None)


class TandoorClient:
    def __init__(self, base_url: str, token: str, http: httpx.AsyncClient | None = None, host: str | None = None):
        """`host`: Host header to send. Inside the stack Tandoor is reached as http://tandoor_web, a name Django
        rejects outright (underscore, DisallowedHost → 400) — so the request names Tandoor's public host, which
        its ALLOWED_HOSTS already contains, while still going straight to the container."""
        self._http = http or httpx.AsyncClient(timeout=20)
        self._base = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}", **({"Host": host} if host else {})}

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(self, method: str, path: str, **kw: Any) -> Any:
        url = f"{self._base}{path}"
        try:
            r = await self._http.request(method, url, headers=self._headers, **kw)
        except httpx.HTTPError as e:
            raise TandoorError(f"Tandoor nicht erreichbar: {e}") from e
        if r.status_code == 404:
            raise TandoorNotFound(f"Tandoor {method} {path}: HTTP 404")
        if r.is_error:
            raise TandoorError(f"Tandoor {method} {path}: HTTP {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else None

    async def _all(self, path: str, params: dict | None = None) -> list[dict]:
        data = await self._request("GET", path, params={"page_size": _PAGE_SIZE, **(params or {})})
        if isinstance(data, list):
            return data
        results = list(data["results"])
        while data.get("next"):
            # Tandoor builds `next` from the Host header, i.e. the public URL; keep only path and query.
            nxt = urlsplit(data["next"])
            data = await self._request("GET", f"{nxt.path}?{nxt.query}")
            results += data["results"]
        return results

    async def foods(self) -> list[Named]:
        return [_named(r) for r in await self._all("/api/food/")]

    async def units(self) -> list[Named]:
        return [_named(r) for r in await self._all("/api/unit/")]

    async def aliases(self, kind: Literal["FOOD_ALIAS", "UNIT_ALIAS"]) -> dict[str, int]:
        """normalized alias -> id. Tandoor stores alias (param_1) and target *name* (param_2)."""
        targets = await (self.foods() if kind == "FOOD_ALIAS" else self.units())
        by_name = {normalize(t.name): t.id for t in targets}
        aliases: dict[str, int] = {}
        for a in await self._all("/api/automation/", {"type": kind}):
            if a.get("disabled") or not a.get("param_1") or not a.get("param_2"):
                continue
            if (target := by_name.get(normalize(a["param_2"]))) is not None:
                aliases[normalize(a["param_1"])] = target
        return aliases

    async def _keyword(self, name: str) -> dict | None:
        for k in await self._all("/api/keyword/", {"query": name}):
            if normalize(k["name"]) == normalize(name):
                return k
        return None

    async def keyword_id(self, name: str) -> int | None:
        k = await self._keyword(name)
        return None if k is None else k["id"]

    async def keyword_name(self, name: str) -> str | None:
        """The stored spelling of a keyword. Tandoor's keyword get-or-create is case-sensitive."""
        k = await self._keyword(name)
        return None if k is None else k["name"]

    async def keywords(self) -> list[Named]:
        """All keywords, nested ones included (the list endpoint is flat unless asked for a tree)."""
        return [_named(k) for k in await self._all("/api/keyword/")]

    async def keyword_usage(self) -> list[dict]:
        """Every keyword with the number of recipes carrying it, most used first. The keyword list has no counts,
        but the recipe list carries each recipe's keywords, so two listings are enough."""
        keywords, recipes = await asyncio.gather(self.keywords(), self._all("/api/recipe/"))
        counts = Counter(k["id"] for r in recipes for k in r.get("keywords") or [])
        usage = [{"name": k.name, "recipes": counts[k.id]} for k in keywords]
        return sorted(usage, key=lambda u: (-u["recipes"], normalize(u["name"])))

    async def base_recipes(self, query: str | None = None) -> list[dict]:
        keyword = await self.keyword_id(BASE_KEYWORD)
        if keyword is None:
            return []
        params: dict[str, Any] = {"keywords": keyword}
        if query:
            params["query"] = query
        return [await self.recipe(r["id"]) for r in await self._all("/api/recipe/", params)]

    async def recipe(self, recipe_id: int) -> dict:
        return await self._request("GET", f"/api/recipe/{recipe_id}/")

    async def all_recipes(self) -> list[dict]:
        """Every recipe in full. The list endpoint carries no steps, so each one is fetched on its own."""
        limit = asyncio.Semaphore(_CONCURRENT_GETS)

        async def one(recipe_id: int) -> dict:
            async with limit:
                return await self.recipe(recipe_id)

        return list(await asyncio.gather(*(one(r["id"]) for r in await self._all("/api/recipe/"))))

    async def recipe_name_exists(self, name: str, exclude_id: int | None = None) -> bool:
        hits = await self._all("/api/recipe/", {"query": name})
        return any(normalize(r["name"]) == normalize(name) and r["id"] != exclude_id for r in hits)

    async def search_foods(self, text: str) -> list[Named]:
        data = await self._request("GET", "/api/food/", params={"query": text, "page_size": 20})
        return [_named(r) for r in data["results"]]

    async def search_units(self, text: str) -> list[Named]:
        data = await self._request("GET", "/api/unit/", params={"query": text, "page_size": 20})
        return [_named(r) for r in data["results"]]

    async def create_food(self, name: str, plural_name: str | None) -> Named:
        body = {"name": name, **({"plural_name": plural_name} if plural_name else {})}
        return _named(await self._request("POST", "/api/food/", json=body))

    async def create_unit(self, name: str) -> Named:
        return _named(await self._request("POST", "/api/unit/", json={"name": name}))

    async def create_recipe(self, payload: dict) -> dict:
        return await self._request("POST", "/api/recipe/", json=payload)

    async def update_recipe(self, recipe_id: int, payload: dict) -> dict:
        """PATCH: fields left out stay as they are. Steps without an id are created; steps left out are only
        detached from the recipe (drf-writable-nested), their rows stay until Tandoor's admin cleanup."""
        return await self._request("PATCH", f"/api/recipe/{recipe_id}/", json=payload)

    # Only the integration tests use these two, against the isolated test space.
    async def add_to_shopping(self, recipe_id: int, servings: int) -> None:
        # An empty "ingredients" means all of them. Tandoor 2.7.12 answers 500 when it is missing or lists ids.
        await self._request("PUT", f"/api/recipe/{recipe_id}/shopping/", json={"servings": servings, "ingredients": []})

    async def shopping_entries(self) -> list[dict]:
        return await self._all("/api/shopping-list-entry/")
