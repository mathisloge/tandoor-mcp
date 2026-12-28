import copy

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from fake_client import FakeClient
from recipe_fixtures import BOLOGNESE
from tandoor_mcp.server import Settings, create_app
from tandoor_mcp.snapshots import SnapshotStore

URL = "https://cook.example.com"
TOOLS = {"list_base_recipes", "get_recipe", "search_foods", "search_units", "plan_recipe", "save_recipe", "list_keywords",
         "recipe_history", "restore_recipe"}


@pytest.fixture
def fake() -> FakeClient:
    c = FakeClient()
    c.add_recipe(copy.deepcopy(BOLOGNESE))
    return c


@pytest.fixture
async def mcp(fake, tmp_path):
    async with Client(create_app(fake, URL, snapshots=SnapshotStore(tmp_path))) as c:
        yield c


async def _call(mcp, tool: str, **args):
    return (await mcp.call_tool(tool, args)).structured_content


async def test_tools_registered(mcp):
    assert {t.name for t in await mcp.list_tools()} == TOOLS


async def test_plan_then_save_via_tools(mcp, fake):
    draft = {"name": "Testlasagne", "servings": 4, "steps": [
        {"base_recipe": {"id": 12}, "factor": 2},
        {"name": "Schichten", "ingredients": [{"food": "Zwiebel", "amount": 1}, {"food": "frische Zwiebel", "amount": 1}]},
    ]}
    plan = (await mcp.call_tool("plan_recipe", {"draft": draft})).structured_content
    [unsure] = plan["unsure"]
    assert unsure["input"] == "frische Zwiebel"
    zwiebel = fake.food("Zwiebel").id
    saved = (await mcp.call_tool("save_recipe", {"plan_id": plan["plan_id"],
                                                 "decisions": {unsure["key"]: {"use": zwiebel}}})).structured_content
    assert saved["url"] == f"https://cook.example.com/recipe/{saved['recipe_id']}"
    assert fake.payloads[-1]["steps"][0]["name"] == "Bolognese (2×)"


async def test_save_error_is_tool_error(mcp):
    plan = (await mcp.call_tool("plan_recipe", {"draft": {"name": "X", "steps": [
        {"ingredients": [{"food": "frische Zwiebel"}]}]}})).structured_content
    with pytest.raises(ToolError, match="fehlt eine Entscheidung"):
        await mcp.call_tool("save_recipe", {"plan_id": plan["plan_id"], "decisions": {}})


async def test_unknown_plan_is_tool_error_without_quotes(mcp):
    with pytest.raises(ToolError) as e:
        await mcp.call_tool("save_recipe", {"plan_id": "nope", "decisions": {}})
    assert str(e.value).startswith("Plan nope unbekannt")


async def test_invalid_draft_is_reported(mcp):
    with pytest.raises(ToolError, match="Milch"):
        await mcp.call_tool("plan_recipe", {"draft": {"name": "X", "steps": [
            {"ingredients": [{"food": "Milch", "amount": "etwas"}]}]}})


async def test_list_base_recipes_is_compact(mcp):
    [base] = (await mcp.call_tool("list_base_recipes", {})).structured_content["result"]
    assert base == {"id": 12, "name": "Bolognese", "servings": 4, "ingredients": ["500 g Hackfleisch"]}


async def test_get_recipe_returns_editable_draft(mcp):
    recipe = await _call(mcp, "get_recipe", id=12)
    assert recipe["id"] == 12 and recipe["updated_at"] and recipe["warnings"] == []
    assert recipe["draft"]["is_base_recipe"] is True
    assert recipe["draft"]["steps"][0]["ingredients"][0] == {"food": "Hackfleisch", "amount": "500", "unit": "g",
                                                             "note": "", "is_header": False}


async def test_get_recipe_not_editable_gives_warning(mcp, fake):
    fake.recipes[12]["steps"][0]["step_recipe"] = 5
    recipe = await _call(mcp, "get_recipe", id=12)
    assert recipe["draft"] is None and "step_recipe" in recipe["warnings"][0]
    assert recipe["recipe"]["name"] == "Bolognese" and recipe["recipe"]["steps"][0]["ingredients"] == ["500 g Hackfleisch"]


async def test_get_recipe_with_an_unusable_amount_gives_the_reason(mcp, fake):
    fake.recipes[12]["steps"][0]["ingredients"][0]["amount"] = -1
    recipe = await _call(mcp, "get_recipe", id=12)
    assert recipe["draft"] is None and "Hackfleisch" in recipe["warnings"][0]
    assert recipe["recipe"]["steps"][0]["ingredients"] == ["-1 g Hackfleisch"]


async def test_update_via_tools_returns_snapshot_id(mcp, fake):
    draft = (await _call(mcp, "get_recipe", id=12))["draft"]
    plan = await _call(mcp, "plan_recipe", draft={**draft, "servings": 6}, recipe_id=12)
    assert plan["kind"] == "update" and plan["changes"]["recipe"] == {"servings": [4, 6]}
    saved = await _call(mcp, "save_recipe", plan_id=plan["plan_id"], decisions={})
    assert saved["recipe_id"] == 12 and saved["snapshot_id"] and fake.recipes[12]["servings"] == 6


async def test_history_and_restore_via_tools(mcp, fake):
    draft = (await _call(mcp, "get_recipe", id=12))["draft"]
    plan = await _call(mcp, "plan_recipe", draft={**draft, "servings": 6}, recipe_id=12)
    saved = await _call(mcp, "save_recipe", plan_id=plan["plan_id"], decisions={})
    [entry] = (await _call(mcp, "recipe_history", recipe_id=12))["result"]
    assert entry["snapshot_id"] == saved["snapshot_id"] and entry["summary"] == "Portionen"
    restore = await _call(mcp, "restore_recipe", recipe_id=12, snapshot_id=entry["snapshot_id"])
    assert restore["kind"] == "restore" and restore["changes"]["recipe"] == {"servings": [6, 4]}
    await _call(mcp, "save_recipe", plan_id=restore["plan_id"], decisions={})
    assert fake.recipes[12]["servings"] == 4


async def test_restore_unknown_snapshot_is_tool_error(mcp):
    with pytest.raises(ToolError, match="Snapshot"):
        await mcp.call_tool("restore_recipe", {"recipe_id": 12, "snapshot_id": "20261101T093012Z-abcd"})


async def test_plan_unknown_recipe_id_is_tool_error(mcp):
    with pytest.raises(ToolError, match="Rezept 999 nicht gefunden"):
        await mcp.call_tool("plan_recipe", {"draft": {"name": "X", "steps": [{"ingredients": []}]}, "recipe_id": 999})


async def test_get_unknown_recipe_is_tool_error(mcp):
    with pytest.raises(ToolError, match="Rezept 999 nicht gefunden"):
        await mcp.call_tool("get_recipe", {"id": 999})

async def test_search_foods(mcp):
    hits = (await mcp.call_tool("search_foods", {"text": "zwiebel"})).structured_content["result"]
    assert {"id", "name", "plural_name"} == set(hits[0])


def test_settings_from_env_reports_missing(monkeypatch):
    for k in ("TANDOOR_URL", "TANDOOR_TOKEN", "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET",
              "ALLOWED_GITHUB_USER_ID", "JWT_SIGNING_KEY", "BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TANDOOR_URL", "http://tandoor_web")
    with pytest.raises(SystemExit, match="TANDOOR_TOKEN"):
        Settings.from_env()


def test_auth_without_allowed_user_is_refused(fake):
    with pytest.raises(ValueError):
        create_app(fake, URL, auth=object(), allowed_user=None)


async def test_production_wiring_installs_user_check(fake, monkeypatch):
    from fastmcp.server.auth import AccessToken

    from tandoor_mcp import auth

    monkeypatch.setattr(auth, "get_access_token",
                        lambda: AccessToken(token="x", client_id="c", scopes=[], claims={"sub": "2"}))
    async with Client(create_app(fake, URL, allowed_user="1")) as c:
        with pytest.raises(ToolError, match="nicht freigegeben"):
            await c.call_tool("search_foods", {"text": "zwiebel"})


def test_github_scope_is_read_user():
    from tandoor_mcp.auth import build_auth

    provider = build_auth("Ov23test", "secret", "https://cook-mcp.example.com", "k" * 64)
    assert provider.required_scopes == ["read:user"]


async def test_editable_recipe_has_no_read_only_view(mcp):
    assert "recipe" not in await _call(mcp, "get_recipe", id=12)


async def test_corrupt_snapshot_is_tool_error_and_skipped_in_history(mcp, tmp_path):
    (tmp_path / "12").mkdir()
    (tmp_path / "12" / "20261101T093012Z-abcd.json").write_text("{kaputt")
    assert (await _call(mcp, "recipe_history", recipe_id=12))["result"] == []
    with pytest.raises(ToolError, match="Snapshot"):
        await mcp.call_tool("restore_recipe", {"recipe_id": 12, "snapshot_id": "20261101T093012Z-abcd"})


async def test_list_keywords(mcp, fake):
    fake.add("keyword", "Nachtisch")
    assert (await _call(mcp, "list_keywords"))["result"] == [{"name": "Grundrezept", "recipes": 1},
                                                             {"name": "Nachtisch", "recipes": 0}]
