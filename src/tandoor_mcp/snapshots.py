"""Snapshots of a recipe as it was before the connector changed it: one JSON file per write, never cleaned up.

They are the undo for updates (restore_recipe) and live on the tandoor_mcp_data volume, which borgmatic backs up.
"""

import json
import os
import re
import secrets
import string
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable, Literal

_ID = re.compile(r"\d{8}T\d{6}Z-[a-z0-9]{4}")
_ALPHABET = string.ascii_lowercase + string.digits


class SnapshotStore:
    def __init__(self, root: Path, clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self._root = Path(root)
        self._clock = clock

    def write(self, recipe: dict, kind: Literal["update", "restore"], plan_id: str, summary: str) -> str:
        """Store `recipe` (the full JSON as Tandoor returns it) and return the snapshot id. OSError propagates."""
        now = self._clock()
        snapshot_id = f"{now:%Y%m%dT%H%M%SZ}-{''.join(secrets.choice(_ALPHABET) for _ in range(4))}"
        content = {"snapshot_id": snapshot_id, "taken_at": now.isoformat(), "recipe_id": recipe["id"],
                   "kind": kind, "plan_id": plan_id, "summary": summary, "recipe": recipe}
        directory = self._root / str(recipe["id"])
        directory.mkdir(parents=True, exist_ok=True)
        # Temp file + rename in the same directory: a crash never leaves half a snapshot behind.
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(content, f, ensure_ascii=False, indent=1)
            os.replace(tmp, directory / f"{snapshot_id}.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return snapshot_id

    def history(self, recipe_id: int) -> list[dict]:
        """Newest first. A file that cannot be read is left out rather than making the whole undo unusable."""
        directory = self._root / str(recipe_id)
        if not directory.is_dir():
            return []
        entries = []
        for path in directory.glob("*.json"):
            try:
                e = json.loads(path.read_text(encoding="utf-8"))
                entries.append({"snapshot_id": e["snapshot_id"], "taken_at": e["taken_at"], "kind": e["kind"],
                                "name": e["recipe"].get("name", ""), "summary": e["summary"]})
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        entries.sort(key=lambda e: (e["taken_at"], e["snapshot_id"]), reverse=True)
        return entries

    def load(self, recipe_id: int, snapshot_id: str) -> dict:
        path = self._root / str(recipe_id) / f"{snapshot_id}.json"
        if not _ID.fullmatch(snapshot_id) or not path.is_file():
            raise KeyError(f"Snapshot {snapshot_id} für Rezept {recipe_id} gibt es nicht; recipe_history zeigt die vorhandenen")
        return json.loads(path.read_text(encoding="utf-8"))
