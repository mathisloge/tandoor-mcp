import json

import httpx
import pytest

from tandoor_mcp.matching import Named
from tandoor_mcp.tandoor import TandoorClient, TandoorError, TandoorNotFound


def _client(handler) -> TandoorClient:
    return TandoorClient("http://tandoor/", "secret", httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_sends_bearer_token_and_follows_pages():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.params.get("page") == "2":
            assert request.url.host == "tandoor"  # `next` points at the public host; the client stays internal
            return httpx.Response(200, json={"next": None, "results": [{"id": 2, "name": "Milch", "plural_name": None}]})
        return httpx.Response(200, json={"next": "http://cook.example.com/api/food/?page=2&page_size=200",
                                         "results": [{"id": 1, "name": "Zwiebel", "plural_name": "Zwiebeln"}]})

    foods = await _client(handler).foods()
    assert foods == [Named(1, "Zwiebel", "Zwiebeln"), Named(2, "Milch", None)]
    assert all(r.headers["Authorization"] == "Bearer secret" for r in seen)
    assert seen[0].url.params["page_size"] == "200"


async def test_aliases_name_their_targets():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/automation/"
        assert request.url.params["type"] == "FOOD_ALIAS"
        return httpx.Response(200, json={"next": None, "results": [
            {"param_1": "Hack", "param_2": "Hackfleisch", "disabled": False},
            {"param_1": "Gehacktes", "param_2": "", "disabled": False},
            {"param_1": "Faschiertes", "param_2": "Hackfleisch", "disabled": True},
        ]})

    assert await _client(handler).aliases("FOOD_ALIAS") == {"hack": "Hackfleisch"}


async def test_error_status_raises_tandoor_error():
    client = _client(lambda r: httpx.Response(403, text="Authentication credentials were not provided."))
    with pytest.raises(TandoorError, match="403"):
        await client.foods()


async def test_unreachable_raises_tandoor_error():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(TandoorError, match="nicht erreichbar"):
        await _client(handler).units()


async def test_base_recipes_filter_by_keyword_and_load_full_recipes():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/keyword/":
            return httpx.Response(200, json={"next": None, "results": [{"id": 3, "name": "Grundrezepte"}, {"id": 4, "name": "Grundrezept"}]})
        if path == "/api/recipe/":
            assert request.url.params["keywords"] == "4"
            return httpx.Response(200, json={"next": None, "results": [{"id": 12, "name": "Bolognese"}]})
        assert path == "/api/recipe/12/"
        return httpx.Response(200, json={"id": 12, "name": "Bolognese", "steps": []})

    assert await _client(handler).base_recipes() == [{"id": 12, "name": "Bolognese", "steps": []}]


async def test_keyword_id_prefers_the_exact_name():
    client = _client(lambda r: httpx.Response(200, json={"next": None, "results": [
        {"id": 3, "name": "grundrezept"}, {"id": 4, "name": "Grundrezept"}]}))
    assert await client.keyword_id("Grundrezept") == 4
    assert await client.keyword_id("GRUNDREZEPT") == 3


async def test_no_base_keyword_means_no_base_recipes():
    client = _client(lambda r: httpx.Response(200, json={"next": None, "results": []}))
    assert await client.base_recipes() == []


async def test_recipe_name_exists_compares_normalized():
    client = _client(lambda r: httpx.Response(200, json={"next": None, "results": [{"id": 1, "name": "Gemüse Lasagne"}]}))
    assert await client.recipe_name_exists("gemuese lasagne")
    assert not await client.recipe_name_exists("Lasagne")


async def test_create_food_posts_name_and_plural():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(201, json={"id": 9, "name": "Pastinake", "plural_name": "Pastinaken"})

    assert await _client(handler).create_food("Pastinake", "Pastinaken") == Named(9, "Pastinake", "Pastinaken")
    assert bodies == [{"name": "Pastinake", "plural_name": "Pastinaken"}]


async def test_404_raises_not_found():
    with pytest.raises(TandoorNotFound):
        await _client(lambda r: httpx.Response(404, text="Not found.")).recipe(5)


async def test_sends_host_header_when_given():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"next": None, "results": []})

    client = TandoorClient("http://tandoor_web", "secret", httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                           host="cook.example.com")
    await client.units()
    assert seen[0].headers["Host"] == "cook.example.com" and seen[0].url.host == "tandoor_web"


async def test_update_recipe_patches():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"id": 7, "name": "B"})

    payload = {"name": "B", "keywords": [], "steps": []}
    assert await _client(handler).update_recipe(7, payload) == {"id": 7, "name": "B"}
    assert seen == [("PATCH", "/api/recipe/7/", payload)]


async def test_all_recipes_loads_each_full_recipe():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/recipe/":
            return httpx.Response(200, json={"next": None, "results": [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}]})
        recipe_id = int(request.url.path.strip("/").rsplit("/", 1)[1])
        return httpx.Response(200, json={"id": recipe_id, "steps": []})

    assert [r["id"] for r in await _client(handler).all_recipes()] == [1, 2]


async def test_recipe_name_exists_ignores_excluded_id():
    client = _client(lambda r: httpx.Response(200, json={"next": None, "results": [{"id": 5, "name": "Lasagne"}]}))
    assert await client.recipe_name_exists("lasagne")
    assert not await client.recipe_name_exists("lasagne", exclude_id=5)


async def test_keyword_usage_counts_recipes_per_keyword():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/keyword/":
            return httpx.Response(200, json={"next": None, "results": [
                {"id": 1, "name": "vegetarisch"}, {"id": 2, "name": "Indisch"}, {"id": 3, "name": "Nachtisch"}]})
        assert request.url.path == "/api/recipe/"
        return httpx.Response(200, json={"next": None, "results": [
            {"id": 10, "keywords": [{"id": 1, "label": "vegetarisch"}, {"id": 2, "label": "Indisch"}]},
            {"id": 11, "keywords": [{"id": 1, "label": "vegetarisch"}]}]})

    assert await _client(handler).keyword_usage() == [
        {"name": "vegetarisch", "recipes": 2}, {"name": "Indisch", "recipes": 1}, {"name": "Nachtisch", "recipes": 0}]


async def test_missing_file_is_not_found():
    def handler(request: httpx.Request) -> httpx.Response:
        found = request.url.path == "/api/user-file/3/"
        return httpx.Response(200, json={"id": 3, "name": "skizze.pdf"}) if found else httpx.Response(404)

    assert (await _client(handler).file(3))["name"] == "skizze.pdf"
    with pytest.raises(TandoorNotFound):
        await _client(handler).file(4)
