"""An App test's private, migrated ``engine.sqlite3``, prepared for the App's own per-request readers.

There is no process Hub and no RAM projection to bind any more: every App reader opens its own short-lived
``MarkStore`` (marks, pins, notes, stars, views, read state) or ``open_room`` Room (programs, sessions, messages)
over this private store, so a test needs only the store itself to exist and carry the cutover stamps it reads.
This module supplies:

* the **program records** schema ``Room.programs``/``ProgRecords`` reads (``program_records``) — no program,
  tenure or card row is written;
* the mark import gate when the fixture store has none (``mark_import``), exactly the empty-import admission a
  fresh store's first writer performs;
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

#: A fresh store with no legacy mark file has nothing to import; ``0`` is the W5-A fixture's own admission time.
MARK_AT = 0.0


def store_path():
    """This test's private ``engine.sqlite3`` (``OC_ENGINE_DIR``, set per test by the pane conftest)."""
    from engine.store import default_path
    return default_path()


def program_records(path=None):
    """Apply the prog-records schema this test's Room reads need; writes no program, tenure or card row.

    The gate-free ``ProgRecords`` surface reads that schema through ``Room.programs``, so a Room-reading test needs
    it applied before its first request."""
    from engine.prog import ProgRecords
    from engine.store import Store
    path = Path(path) if path is not None else store_path()
    with Store.open(path) as store:
        ProgRecords.ensure(store)


def mark_import(path=None, *, at=MARK_AT):
    """Record a fresh store's empty mark import (idempotent: a scenario fixture's own stamp is kept)."""
    from engine.mark import MarkStore
    path = Path(path) if path is not None else store_path()
    marks = MarkStore.open(path)
    try:
        if not marks.is_migrated():
            marks.admit_fresh(ts=at)
    finally:
        marks.close()
    return at


def bind(path=None, *, import_marks=True):
    """Stamp the private store this test's readers will open; returns nothing.

    ``import_marks=False`` keeps the mark gate closed, for a test of the pre-migration answers: every mark read
    then fails closed with ``MarkStore``'s own ``MarkMigrationPendingError``.
    """
    path = Path(path) if path is not None else store_path()
    program_records(path)
    if import_marks:
        mark_import(path)


def refresh(writer):
    """There is nothing to catch up: the next read opens the store and sees a committed write.

    Kept as a name for callers that still say ``refresh(writer)`` after a store write; it changes nothing and
    answers nothing."""
    return None
