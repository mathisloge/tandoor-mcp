import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken

from tandoor_mcp import auth
from tandoor_mcp.auth import AllowedUserMiddleware


def _app() -> FastMCP:
    app = FastMCP("t", middleware=[AllowedUserMiddleware("4242")])

    @app.tool
    def ping() -> str:
        return "pong"

    return app


def _token(sub: str) -> AccessToken:
    return AccessToken(token="x", client_id="c", scopes=[], claims={"sub": sub, "login": "someone"})


async def test_middleware_allows_configured_user(monkeypatch):
    monkeypatch.setattr(auth, "get_access_token", lambda: _token("4242"))
    async with Client(_app()) as c:
        assert [t.name for t in await c.list_tools()] == ["ping"]
        assert (await c.call_tool("ping", {})).data == "pong"


async def test_middleware_rejects_other_user(monkeypatch):
    monkeypatch.setattr(auth, "get_access_token", lambda: _token("1"))
    async with Client(_app()) as c:
        with pytest.raises(ToolError, match="nicht freigegeben"):
            await c.call_tool("ping", {})
        with pytest.raises(Exception):
            await c.list_tools()


async def test_middleware_rejects_missing_token(monkeypatch):
    monkeypatch.setattr(auth, "get_access_token", lambda: None)
    async with Client(_app()) as c:
        with pytest.raises(ToolError):
            await c.call_tool("ping", {})


def test_allowed_user_must_be_numeric():
    with pytest.raises(ValueError):
        AllowedUserMiddleware("octocat")
