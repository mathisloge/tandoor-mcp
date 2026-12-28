"""GitHub login for claude.ai, narrowed to one GitHub account.

Verified against fastmcp 4.2.11:
- GitHubProvider(client_id, client_secret, base_url, jwt_signing_key=…) runs fastmcp's OAuth proxy (dynamic
  client registration towards claude.ai); GitHub's OAuth app callback is <base_url>/auth/callback.
- Without client_storage the proxy keeps its state Fernet-encrypted in a FileTreeStore under
  $FASTMCP_HOME/oauth-proxy/, keyed off jwt_signing_key — FASTMCP_HOME=/data puts it on the volume.
- The access token seen by tools is the upstream GitHub verification result: claims["sub"] is the numeric
  GitHub user id (str), claims["login"] the renameable login.
"""

from fastmcp.exceptions import ToolError
from fastmcp.server.auth.providers.github import GitHubProvider
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware


def build_auth(client_id: str, client_secret: str, base_url: str, jwt_signing_key: str) -> GitHubProvider:
    # read:user is all the id check needs; fastmcp's default "user" would also grant profile write access.
    return GitHubProvider(client_id=client_id, client_secret=client_secret, base_url=base_url,
                          jwt_signing_key=jwt_signing_key, required_scopes=["read:user"])


class AllowedUserMiddleware(Middleware):
    """Any GitHub account can complete the OAuth login; only this one may see or call the tools."""

    def __init__(self, github_user_id: str):
        if not github_user_id.isdigit():
            raise ValueError("ALLOWED_GITHUB_USER_ID muss die numerische GitHub-User-ID sein, nicht der Login-Name")
        self._user_id = github_user_id

    def _check(self) -> None:
        token = get_access_token()
        if token is None or str(token.claims.get("sub")) != self._user_id:
            raise ToolError("Dieser GitHub-Account ist für den Tandoor-Connector nicht freigegeben")

    async def on_list_tools(self, context, call_next):
        self._check()
        return await call_next(context)

    async def on_call_tool(self, context, call_next):
        self._check()
        return await call_next(context)
