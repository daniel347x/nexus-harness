"""One shared App-test fixture: a private, migrated engine.sqlite3 and nothing else.

Every App-side legacy mark test seeds its own store through this module, which reuses the immutable W5-A
acceptance fixture (``scripts/test_w5a_mark_core.scenario``): a private HOME/XDG state, ``OC_ENGINE_DIR``,
``OC_SESSION_HISTORY_CONFIG`` and ``OC_CLAUDE_HOST_SOCKET``, the literal scenario schema (production-identical
mark tables) and ``migrated_at``. The real migrated stores (SessionNotes, ItemStars, RoundReads, ViewRoots,
SessionPins, Showcase, Bookmarks) therefore run their real MarkStore paths against a private database with
zero JSON fallback. Nothing here reads the Manager Library, the live engine store, a JSON document or the
production schema initializer: the seeding fixture is the immutable W5-A acceptance one.
"""
from __future__ import annotations

from pathlib import Path
import sqlite3
import sys

TESTS = Path(__file__).resolve().parent
PANE = TESTS.parent
ROOT = PANE.parent
SCRIPTS = ROOT / "scripts"
for _path in (str(PANE), str(SCRIPTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from test_w5a_mark_core import (  # noqa: E402  (immutable W5-A acceptance fixture, reused by contract)
    AGY, CC, OC, T0, UUID, scenario as _w5a_scenario, seed_mark, seed_note, seed_view, sql_rows)
from engine.purge import schema as _purge_schema  # noqa: E402
from engine.state import schema as _state_schema  # noqa: E402
from engine.store import Store as _EngineStore  # noqa: E402


def scenario(tmp_path, monkeypatch, **kwargs):
    """Wrap the W5-A mark fixture and ensure core state/purge tables for F2 purge-fence hooks."""
    result = _w5a_scenario(tmp_path, monkeypatch, **kwargs)
    with _EngineStore.open(store_path(tmp_path)) as eng:
        _state_schema.ensure(eng)
        _purge_schema.ensure(eng)
    return result

__all__ = ["AGY", "CC", "OC", "T0", "UUID", "Clock", "scenario", "seed_mark", "seed_note",
           "seed_rows", "seed_view", "sql_rows", "store_path"]


class Clock:
    """A monotonic fake clock every migrated store accepts as ``clock=``."""

    def __init__(self, now=1000.0, step=1.0):
        self.now, self.step = float(now), float(step)

    def __call__(self):
        value = self.now
        self.now += self.step
        return value


def store_path(tmp_path):
    """The private ``engine.sqlite3`` the scenario fixture put under ``tmp_path``."""
    return Path(tmp_path) / "engine" / "engine.sqlite3"


def seed_rows(path, sql, args=()):
    """One direct fixture write in the migrated schema; never a production write path."""
    with sqlite3.connect(path) as db:
        return db.execute(sql, args).fetchall()
