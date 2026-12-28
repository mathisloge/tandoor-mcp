import re
from datetime import UTC, datetime, timedelta

import pytest

from tandoor_mcp.snapshots import SnapshotStore

T0 = datetime(2026, 11, 1, 9, 30, 12, tzinfo=UTC)


def _store(root, times=(T0,)):
    ticks = iter(times)
    return SnapshotStore(root, clock=lambda: next(ticks))


def test_write_then_load(tmp_path):
    store = _store(tmp_path)
    sid = store.write({"id": 7, "name": "A"}, "update", "p1", "Soße geändert")
    snap = store.load(7, sid)
    assert snap["recipe"]["name"] == "A"
    assert snap == {"snapshot_id": sid, "taken_at": "2026-11-01T09:30:12+00:00", "recipe_id": 7, "kind": "update",
                    "plan_id": "p1", "summary": "Soße geändert", "recipe": {"id": 7, "name": "A"}}


def test_snapshot_id_format(tmp_path):
    sid = _store(tmp_path).write({"id": 7, "name": "A"}, "update", "p1", "")
    assert re.fullmatch(r"20261101T093012Z-[a-z0-9]{4}", sid)


def test_history_newest_first(tmp_path):
    store = _store(tmp_path, (T0, T0 + timedelta(seconds=1)))
    first = store.write({"id": 7, "name": "A"}, "update", "p1", "Portionen")
    second = store.write({"id": 7, "name": "B"}, "restore", "p2", "Soße geändert")
    history = store.history(7)
    assert [h["snapshot_id"] for h in history] == [second, first]
    assert history[0] == {"snapshot_id": second, "taken_at": "2026-11-01T09:30:13+00:00", "kind": "restore",
                          "name": "B", "summary": "Soße geändert"}


def test_history_of_unknown_recipe_is_empty(tmp_path):
    assert _store(tmp_path).history(99) == []


def test_load_unknown_or_foreign_snapshot_raises(tmp_path):
    store = _store(tmp_path)
    sid = store.write({"id": 7, "name": "A"}, "update", "p1", "")
    with pytest.raises(KeyError, match="Snapshot"):
        store.load(8, sid)
    with pytest.raises(KeyError, match="Snapshot"):
        store.load(7, "20261101T093012Z-zzzz")


def test_load_rejects_path_tricks(tmp_path):
    store = _store(tmp_path)
    store.write({"id": 7, "name": "A"}, "update", "p1", "")
    with pytest.raises(KeyError, match="Snapshot"):
        store.load(7, "../7/x")


def test_no_partial_file_left(tmp_path):
    _store(tmp_path).write({"id": 7, "name": "A"}, "update", "p1", "")
    assert [p.suffix for p in (tmp_path / "7").iterdir()] == [".json"]


def test_write_error_propagates(tmp_path):
    root = tmp_path / "blocked"
    root.write_text("a file, not a directory")
    with pytest.raises(OSError):
        _store(root).write({"id": 7, "name": "A"}, "update", "p1", "")


def test_history_skips_unreadable_files(tmp_path):
    store = _store(tmp_path)
    sid = store.write({"id": 7, "name": "A"}, "update", "p1", "")
    (tmp_path / "7" / "20261101T000000Z-zzzz.json").write_text("{kaputt")
    assert [h["snapshot_id"] for h in store.history(7)] == [sid]
