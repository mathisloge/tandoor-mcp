"""The MCP server claude.ai connects to: nine tools over Tandoor, behind GitHub OAuth."""

import os
import sys
from pathlib import Path
from typing import Awaitable
from urllib.parse import urlsplit
from dataclasses import dataclass, fields

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AuthProvider

from tandoor_mcp.auth import AllowedUserMiddleware, build_auth
from tandoor_mcp.draft import Draft
from tandoor_mcp.matching import Decision, Named
from tandoor_mcp.planner import Plan, PlanStore, build_plan, build_restore
from tandoor_mcp.recipe import NotEditable, editable_draft, parse_recipe
from tandoor_mcp.saver import SaveError, save_plan
from tandoor_mcp.snapshots import SnapshotStore
from tandoor_mcp.tandoor import TandoorClient, TandoorError, TandoorNotFound

INSTRUCTIONS = """\
Rezepte in Tandoor anlegen. Rezepte sind Grundrezepte (Schlagwort „Grundrezept“, z. B.
Bolognese, Béchamel) oder Kombinationen, die Grundrezepte mit einem Faktor einbinden (Lasagne = Bolognese ×1
+ Béchamel ×2). Ablauf:
1. Bei einer neuen Rezeptidee zuerst list_base_recipes: vorhandene Grundrezepte wiederverwenden.
2. Rezept im Gespräch ausarbeiten. Nichts speichern, bevor der Nutzer ausdrücklich zustimmt.
3. Dann plan_recipe. Nur die Punkte unter „unsure“ mit dem Nutzer klären; „new“ kurz nennen.
4. save_recipe mit plan_id und den Entscheidungen; den Link und alle „warnings“ an den Nutzer geben.
Neue Grundrezepte zuerst speichern, dann die Kombination mit deren id.
Ändern: get_recipe, nur den draft anpassen, plan_recipe mit recipe_id; „changes“ knapp zeigen, erst nach Zustimmung
save_recipe. Rückgängig: recipe_history, restore_recipe, „changes“ und „warnings“ zeigen, „unsure“ klären (auch hier
möglich), nach Zustimmung save_recipe.
Schlagwörter: mit list_keywords die vorhandenen holen und 2–4 passende in deren Schreibweise vorschlagen (Gang,
Küche, Eigenschaft wie gesund oder Comfort-Food). Neue nur, wenn nichts passt; „new_keywords“ im Plan nennen.
"""


@dataclass(frozen=True)
class Settings:
    tandoor_url: str
    tandoor_token: str
    github_client_id: str
    github_client_secret: str
    allowed_github_user_id: str
    jwt_signing_key: str
    base_url: str
    public_recipe_url: str

    @classmethod
    def from_env(cls) -> "Settings":
        names = {f.name: f.name.upper() for f in fields(cls)}
        if missing := [env for env in names.values() if not os.environ.get(env)]:
            raise SystemExit(f"fehlende Umgebungsvariablen: {', '.join(missing)}")
        return cls(**{name: os.environ[env] for name, env in names.items()})


def _named(n: Named) -> dict:
    return {"id": n.id, "name": n.name, "plural_name": n.plural_name}


def _message(e: Exception) -> str:
    return str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)


def create_app(client: TandoorClient, public_recipe_url: str, auth: AuthProvider | None = None,
               allowed_user: str | None = None, snapshots: SnapshotStore | None = None) -> FastMCP:
    if auth is not None and not allowed_user:
        raise ValueError("Mit GitHub-Login muss allowed_user gesetzt sein, sonst käme jeder GitHub-Account herein")
    middleware = [AllowedUserMiddleware(allowed_user)] if allowed_user else []
    app = FastMCP("Tandoor", instructions=INSTRUCTIONS, auth=auth, middleware=middleware)
    plans = PlanStore()
    snapshots = snapshots or SnapshotStore(Path("/data/snapshots"))

    async def keep(planning: Awaitable[Plan]) -> dict:
        try:
            plan = await planning
        except TandoorError as e:
            raise ToolError(str(e)) from None
        plans.put(plan)
        return plan.summary()

    @app.tool
    async def list_base_recipes(query: str | None = None) -> list[dict]:
        """Grundrezepte (Schlagwort „Grundrezept“) mit id, Portionen und Zutaten. Optional nach Namen filtern."""
        try:
            recipes = [parse_recipe(r) for r in await client.base_recipes(query)]
        except TandoorError as e:
            raise ToolError(str(e)) from None
        return [{"id": r.id, "name": r.name, "servings": r.servings,
                 "ingredients": [i.readable() for s in r.steps for i in s.ingredients]}
                for r in recipes]

    @app.tool
    async def get_recipe(id: int) -> dict:
        """Ein Rezept vollständig lesen, als Entwurf im Format von plan_recipe: {"id", "updated_at", "draft",
        "warnings"}. Zum Ändern den draft anpassen und mit plan_recipe(draft, recipe_id=id) planen. Kopierte
        Grundrezept-Schritte erscheinen als base_recipe-Verweis und werden beim Speichern neu aus dem Grundrezept
        aufgebaut. draft ist null, wenn sich das Rezept nicht ändern lässt (Grund unter warnings); dann steht es
        nur zum Lesen unter recipe."""
        try:
            recipe = parse_recipe(await client.recipe(id))
            try:
                draft, warnings = await editable_draft(recipe, client)
            except NotEditable as e:
                draft, warnings = None, [str(e)]
        except TandoorNotFound:
            raise ToolError(f"Rezept {id} nicht gefunden") from None
        except TandoorError as e:
            raise ToolError(str(e)) from None
        out = {"id": recipe.id, "updated_at": recipe.updated_at, "draft": draft, "warnings": warnings}
        return out if draft is not None else {**out, "recipe": recipe.readable()}

    @app.tool
    async def search_foods(text: str) -> list[dict]:
        """Lebensmittel in Tandoor suchen, z. B. um bei einer Rückfrage die passende id zu finden."""
        try:
            return [_named(f) for f in await client.search_foods(text)]
        except TandoorError as e:
            raise ToolError(str(e)) from None

    @app.tool
    async def search_units(text: str) -> list[dict]:
        """Einheiten in Tandoor suchen."""
        try:
            return [_named(u) for u in await client.search_units(text)]
        except TandoorError as e:
            raise ToolError(str(e)) from None

    @app.tool
    async def list_keywords() -> list[dict]:
        """Alle Schlagwörter in Tandoor mit der Zahl der Rezepte, die sie tragen, meistbenutzte zuerst. Vor dem
        Vorschlagen von Schlagwörtern aufrufen und vorhandene in genau dieser Schreibweise verwenden."""
        try:
            return await client.keyword_usage()
        except TandoorError as e:
            raise ToolError(str(e)) from None

    @app.tool
    async def plan_recipe(draft: Draft, recipe_id: int | None = None) -> dict:
        """Entwurf gegen Tandoor prüfen, OHNE etwas anzulegen oder zu ändern. Erst aufrufen, wenn der Nutzer dem
        Rezept zugestimmt hat. Liefert plan_id, kind und die Gruppen sure (wird übernommen), unsure (mit Kandidaten —
        den Nutzer fragen), new (wird angelegt), errors (muss behoben werden) und warnings. new_keywords: Schlagwörter,
        die beim Speichern neu entstehen, mit ähnlichen vorhandenen unter similar — dem Nutzer nennen, bei einem
        passenden similar lieber das vorhandene nehmen.

        Mit recipe_id wird das bestehende Rezept geändert statt ein neues angelegt (draft vorher mit get_recipe
        holen). Dann kommt changes dazu: was sich gegenüber dem Stand in Tandoor ändern würde — dem Nutzer knapp
        zeigen, bevor gespeichert wird. Alles andere bleibt, auch was der draft nicht enthält (Dateianhänge,
        ausgeblendete Zutatentabellen); was doch verloren geht, steht unter warnings. base_recipe in changes: das
        kopierte Grundrezept heißt inzwischen anders [alt, neu].

        draft: {"name", "servings", "description"?, "servings_text"?, "working_time"?, "waiting_time"?,
        "keywords"?, "is_base_recipe"?, "steps": [ {"name"?, "instruction"?, "time"?, "ingredients": [{"food",
        "amount"?, "unit"?, "note"?, "plural"?, "is_header"?}]} | {"base_recipe": {"id"} | {"name"}, "factor"?,
        "name"?} ]}. Mengen als Zahl oder „0,5“/„1/2“; Zeiten in Minuten."""
        return await keep(build_plan(draft, client, recipe_id))

    @app.tool
    async def save_recipe(plan_id: str, decisions: dict[str, Decision]) -> dict:
        """Den geprüften Plan in Tandoor anlegen bzw. das Rezept ändern oder wiederherstellen. decisions: je
        Schlüssel eines unsicheren Punkts {"use": <id>}, {"create": true}, {"rename": "<Name>"} oder
        {"abort": true}. Für den Rezeptnamen ("recipe_name") nur rename oder abort. Neue Einheiten nur mit
        {"create": true}. Beim Ändern wird vorher ein Snapshot des alten Stands gespeichert (snapshot_id). Alle
        warnings dem Nutzer nennen, z. B. wenn Tandoor etwas anders gespeichert hat als geplant."""
        try:
            plan = plans.get(plan_id)
        except KeyError as e:
            raise ToolError(_message(e)) from None
        try:
            result = await save_plan(plan, decisions, client, public_recipe_url, snapshots)
        except (SaveError, TandoorError) as e:
            raise ToolError(str(e)) from None
        return {"recipe_id": result.recipe_id, "url": result.url,
                "created_foods": result.created_foods, "created_units": result.created_units,
                "warnings": result.warnings, "snapshot_id": result.snapshot_id}

    @app.tool
    async def recipe_history(recipe_id: int) -> list[dict]:
        """Gespeicherte Stände eines Rezepts vor jeder Änderung durch den Connector, neueste zuerst:
        snapshot_id, Zeitpunkt, Rezeptname und was die Änderung danach umfasste."""
        try:
            return snapshots.history(recipe_id)
        except OSError as e:
            raise ToolError(f"Snapshots von Rezept {recipe_id} nicht lesbar: {e}") from None

    @app.tool
    async def restore_recipe(recipe_id: int, snapshot_id: str) -> dict:
        """Einen Stand aus recipe_history zurückholen. Schreibt NICHTS: liefert einen Plan wie plan_recipe (mit
        changes). Zurück kommen Name, Texte, Zeiten, Portionen, Schlagwörter und alle Schritte mit Zutaten, Dateianhang
        (in changes: file) und Anzeige-Einstellungen (show_ingredients_table: Zutatentabelle, show_as_header:
        Überschrift); Freigaben, Nährwerte, Bild u. Ä. bleiben, wie sie sind. Was sich nicht zurückholen lässt, steht
        unter warnings. Lebensmittel, Einheiten und Schlagwörter, die inzwischen anders heißen, werden wiedererkannt.
        Unter unsure können Punkte stehen, etwa wenn ein Lebensmittel inzwischen gelöscht wurde: wie bei plan_recipe
        mit dem Nutzer klären. Erst nach Zustimmung des Nutzers save_recipe mit plan_id und den Entscheidungen
        aufrufen ({} ohne unsichere Punkte); dabei wird der aktuelle Stand vorher selbst gesichert."""
        try:
            snapshot = snapshots.load(recipe_id, snapshot_id)
        except KeyError as e:
            raise ToolError(_message(e)) from None
        except (OSError, ValueError) as e:  # ValueError: the file is not valid JSON
            raise ToolError(f"Snapshot {snapshot_id} ist nicht lesbar: {e}") from None
        try:
            return await keep(build_restore(parse_recipe(snapshot["recipe"]), client, recipe_id))
        except (KeyError, TypeError, ValueError) as e:  # ValueError covers NotEditable and pydantic's ValidationError
            raise ToolError(f"Snapshot {snapshot_id} lässt sich nicht wiederherstellen: {e}") from None

    return app


def main() -> None:
    settings = Settings.from_env()
    client = TandoorClient(settings.tandoor_url, settings.tandoor_token, host=urlsplit(settings.public_recipe_url).hostname)
    auth = build_auth(settings.github_client_id, settings.github_client_secret, settings.base_url,
                      settings.jwt_signing_key)
    snapshots = SnapshotStore(Path(os.environ.get("FASTMCP_HOME", "/data")) / "snapshots")
    app = create_app(client, settings.public_recipe_url.rstrip("/"), auth=auth,
                     allowed_user=settings.allowed_github_user_id, snapshots=snapshots)
    app.run(transport="http", host="0.0.0.0", port=8000)


if __name__ == "__main__":
    sys.exit(main())
