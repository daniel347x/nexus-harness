"""Destination 2 contract tests for scripts/oc_starred.py over private Room + MarkStore.

Covers core_of normalization, _classify_program / collect_starred across all 5 groups
(needs_you, active, paused, kept, forgettable), chronological set_at ordering, --keep /
--unkeep / --clear (forgettable-only default vs explicit cores), --json, text collapse vs
--all, and visible failure on Room errors. Zero live stores or HTTP pane calls.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_starred as cli
from engine.mark import schema as mark_schema
from engine.mark.store import MarkStore
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated engine.sqlite3 with state + mark schemas ready for oc_starred CLI and Room calls."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    store = Store.open(create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    store.close()

    def seed_program(
        core: str,
        *,
        title: str | None = None,
        kind: str = "full",
        lifecycle: str = "open",
        stance: str | None = None,
        paused_until: str | None = None,
        star: bool = True,
        keep: bool = False,
        set_at: float = 100.0,
    ) -> str:
        root = f"[ap:{core}]"
        with Store.open() as st:
            with st.write("state") as tx:
                tx.execute(
                    "INSERT OR REPLACE INTO programs "
                    "(id, kind, title, lifecycle, stance, paused_until) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (root, kind, title or f"Program {core}", lifecycle, stance, paused_until),
                )
            ms = MarkStore(st, clock=lambda: set_at)
            if star:
                ms.set_mark(f"program:{root}", "star", set_at=set_at)
            if keep:
                ms.set_mark(f"program:{root}", "keep", set_at=set_at)
        return root

    return seed_program


def _rows_by_core(payload: dict) -> dict[str, dict]:
    return {row["core"]: row for group in payload["groups"] for row in group["programs"]}


def test_core_of_normalizes_bracketed_and_bare_cores():
    assert cli.core_of("[ap:ABC123]") == "ABC123"
    assert cli.core_of("abc123") == "ABC123"
    with pytest.raises(ValueError, match="invalid program handle"):
        cli.core_of("not-a-core")


def test_classify_program_covers_all_five_groups():
    assert cli._classify_program(None, kept=False) == ("forgettable", "program row not found")
    assert cli._classify_program(None, kept=True) == ("kept", "program row not found")
    assert cli._classify_program({"lifecycle": "sealed", "shows": "done"}, kept=False) == ("forgettable", "sealed")
    assert cli._classify_program({"lifecycle": "sealed", "shows": "done"}, kept=True) == ("kept", "sealed")
    assert cli._classify_program(
        {"lifecycle": "open", "paused_until": "2099-01-01", "shows": "paused until 2099-01-01"}, kept=False
    ) == ("paused", "paused until 2099-01-01")
    assert cli._classify_program({"lifecycle": "open", "shows": "waiting (requires action)"}, kept=False)[0] == "needs_you"
    assert cli._classify_program({"lifecycle": "open", "shows": "idle", "stance": "halted"}, kept=False)[0] == "needs_you"
    assert cli._classify_program({"lifecycle": "open", "shows": "running"}, kept=False) == ("active", "running")
    assert cli._classify_program({"lifecycle": "open", "shows": "idle", "stance": "done"}, kept=False)[0] == "forgettable"
    assert cli._classify_program({"lifecycle": "open", "shows": "idle", "stance": "done"}, kept=True)[0] == "kept"


def test_collect_starred_orders_by_set_at_and_groups_programs(env, capsys):
    env("CCCCCC", stance="done", set_at=300.0)
    env("BBBBBB", stance="halted", set_at=100.0)
    env("AAAAAA", lifecycle="sealed", set_at=100.0)
    env("PAUS01", paused_until="2099-01-01T00:00:00Z", set_at=200.0)
    env("KEPT01", stance="done", keep=True, set_at=250.0)

    # Also star a missing program row (should land in forgettable, never crash).
    with Store.open() as st:
        MarkStore(st, clock=lambda: 350.0).set_mark("program:[ap:NOCARD]", "star", set_at=350.0)

    assert cli.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schemaVersion"] == 1
    assert [g["key"] for g in payload["groups"]] == list(cli.GROUPS)

    rows = _rows_by_core(payload)
    assert rows["BBBBBB"]["group"] == "needs_you"
    assert rows["PAUS01"]["group"] == "paused"
    assert rows["KEPT01"]["group"] == "kept" and rows["KEPT01"]["mark"] == "keep"
    assert rows["AAAAAA"]["group"] == "forgettable" and rows["AAAAAA"]["reason"] == "sealed"
    assert rows["CCCCCC"]["group"] == "forgettable"
    assert rows["NOCARD"]["group"] == "forgettable" and rows["NOCARD"]["shows"] == "not found"

    forgettable = next(g["programs"] for g in payload["groups"] if g["key"] == "forgettable")
    assert [r["core"] for r in forgettable] == ["AAAAAA", "CCCCCC", "NOCARD"]


def test_keep_unkeep_and_clear_default_vs_explicit_cores(env, capsys):
    env("DONE01", stance="done", set_at=100.0)
    env("HALT01", stance="halted", set_at=110.0)

    assert cli.main(["--keep", "DONE01", "--json"]) == 0
    rows = _rows_by_core(json.loads(capsys.readouterr().out))
    assert rows["DONE01"]["group"] == "kept" and rows["DONE01"]["mark"] == "keep"

    # Default --clear leaves kept and needs_you untouched.
    assert cli.main(["--clear", "--json"]) == 0
    cleared = json.loads(capsys.readouterr().out)
    assert cleared["cleared"] == []

    # --unkeep then --clear removes DONE01 (now forgettable) while preserving HALT01.
    assert cli.main(["--unkeep", "[ap:DONE01]", "--clear", "--json"]) == 0
    cleared2 = json.loads(capsys.readouterr().out)
    assert [r["core"] for r in cleared2["cleared"]] == ["DONE01"]
    assert set(_rows_by_core(cleared2)) == {"HALT01"}

    # Explicit --clear core removes even a needs_you star.
    assert cli.main(["--clear", "HALT01"]) == 0
    out = capsys.readouterr().out
    assert "Cleared HALT01" in out
    assert cli.main(["--json"]) == 0
    assert _rows_by_core(json.loads(capsys.readouterr().out)) == {}


def test_default_text_collapses_forgettable_and_all_shows_them(env, capsys):
    env("HALT01", stance="halted", set_at=100.0)
    env("DONE01", stance="done", set_at=110.0)
    env("DONE02", stance="done", set_at=120.0)

    assert cli.main([]) == 0
    text = capsys.readouterr().out
    assert "[ap:HALT01]" in text
    assert "+2 more finished · --all" in text
    assert "[ap:DONE01]" not in text and "[ap:DONE02]" not in text

    assert cli.main(["--all"]) == 0
    full = capsys.readouterr().out
    assert "[ap:DONE01]" in full and "[ap:DONE02]" in full and "+2 more finished" not in full


def test_room_error_fails_loudly_without_fallback(capsys):
    class _BrokenRoom:
        def marks(self, **kwargs):
            return {"ok": False, "error": {"code": "store_error", "message": "corrupt marks"}}

    with pytest.raises(RuntimeError, match="Room.marks.*corrupt marks"):
        cli.collect_starred(room=_BrokenRoom())

    # main() catches errors and returns exit code 1 with a stderr message.
    class _BrokenProgramRoom:
        def marks(self, *, kind=None, **kwargs):
            if kind == "star":
                return {"ok": True, "items": [{"subject": "program:[ap:ERR001]", "set_at": 1.0}], "has_more": False}
            return {"ok": True, "items": [], "has_more": False}

        def program(self, handle):
            return {"ok": False, "error": {"code": "store_error", "message": "db unreadable"}}

    with pytest.raises(RuntimeError, match="Room.program.*db unreadable"):
        cli.collect_starred(room=_BrokenProgramRoom())
