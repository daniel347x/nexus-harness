"""An App test's private ``engine.sqlite3``, prepared for the App's own per-request readers.

There is no process Hub and no RAM projection to bind any more: every App reader opens its own short-lived
``MarkStore`` (marks, pins, notes, stars, views, read state) or ``Room`` (programs, sessions, messages,
pairings) over this private store, so a test needs only the store itself to exist with its landed D2 schemas.
This module supplies:

* the core ``state`` and ``app`` schemas (``program_records``) — no program or session row is written;
* the ``mark`` schema (``mark_import``) — O4 removed all mark migration gates;
* ``bind(path)`` — apply both, once, and answer nothing: the caller's next read is the store. A raw SQL seed needs
  no re-bind, because the next request reads the store rather than an event-fed copy of it.

``refresh(writer)`` stays as a name for callers that still say it: with no projection left there is nothing to
catch up, and a mark write is visible to the next read the moment it commits.
"""
from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
PANE = TESTS.parent
SCRIPTS = PANE.parent / "scripts"
for _path in (str(PANE), str(SCRIPTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

#: Kept as a constant for callers that reference the historical admission stamp.
MARK_AT = 0.0


def store_path():
    """This test's private ``engine.sqlite3`` (``OC_ENGINE_DIR``, set per test by the pane conftest)."""
    from engine.store import default_path
    return default_path()


def program_records(path=None):
    """Apply the core ``state`` and ``app`` schemas this test's Room readers need; writes no rows."""
    from engine.app import schema as app_schema
    from engine.state import schema as state_schema
    from engine.store import Store
    path = Path(path) if path is not None else store_path()
    with Store.open(path, create=True) as store:
        state_schema.ensure(store)
        app_schema.ensure(store)


def mark_import(path=None, *, at=MARK_AT):
    """Ensure the ``mark`` schema on this test's private store (O4 has no migration gate)."""
    from engine.mark import schema as mark_schema
    from engine.store import Store
    path = Path(path) if path is not None else store_path()
    with Store.open(path, create=True) as store:
        mark_schema.ensure(store)
    return at


def bind(path=None, *, import_marks=True):
    """Ensure the private store schemas this test's readers will open; returns nothing."""
    path = Path(path) if path is not None else store_path()
    program_records(path)
    if import_marks:
        mark_import(path)


def refresh(writer):
    """There is nothing to catch up: the next read opens the store and sees a committed write.

    Kept as a name for callers that still say ``refresh(writer)`` after a store write; it changes nothing and
    answers nothing."""
    return None
