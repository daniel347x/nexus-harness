"""One REAL ``AppRoomHub`` bound to an App test's private ``engine.sqlite3`` and warmed before the first GET.

The unified Hub is the App's only reader: every mark adapter (stars, showcase, bookmarks, session notes, views,
round reads, item stars, session names, the universe's membership) answers from its frozen RAM projection, and the
Hub's cold lap refuses to publish ``status='ready'`` until both cutover gates exist. A mark-only fixture therefore
needs three things this module supplies:

* the **program records** schema and an *unrelated* ``records_migrated_at`` stamp (``program_records``) — no
  program, tenure or card row is written, only the gate the Hub reads before ``Room.programs``/``ProgRecords``;
* the mark import gate when the fixture store has none (``mark_import``), exactly the empty-import admission a
  fresh store's first writer performs;
* ``bind(path)`` — construct ``AppRoomHub(path, cards=<private folder>)``, publish it through ``set_hub`` and run
  one cold lap, so ``status='ready'`` (and the marks projection) exist before the first GET. A fixture that seeds
  raw SQL *after* that lap cannot be seen by an incremental lap (raw rows emit no event), so call ``bind`` again
  after the seed: a second bind replaces the process Hub with a fresh cold lap over the same file.

Mutators refresh their own committed event (``mark_document.open_marks`` → ``refresh_domain_sync``); a writer that
does not (a direct ``SessionPins`` star/keep, or any other store object writing behind the adapters) is caught up
with ``refresh(writer.last_event_id)``. The conftest's autouse ``owned_app_room_hubs`` fixture records every
``AppRoomHub`` this module constructs and stops it after the test, and it resets the process hub per test.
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

#: An unrelated program-records stamp: the tests' programs are empty, only the Hub's cutover gate matters.
PROG_AT = 1_796_911_200.0
#: A fresh store with no legacy mark file has nothing to import; ``0`` is the W5-A fixture's own admission time.
MARK_AT = 0.0


def store_path():
    """This test's private ``engine.sqlite3`` (``OC_ENGINE_DIR``, set per test by the pane conftest)."""
    from engine.store import default_path
    return default_path()


def program_records(path=None, *, at=PROG_AT):
    """Apply the prog-records schema and record an UNRELATED migration stamp; writes no program rows."""
    from engine.prog import ProgRecords
    from engine.store import Store
    path = Path(path) if path is not None else store_path()
    with Store.open(path) as store:
        ProgRecords.ensure(store)
        ProgRecords(store).mark_migrated(at=at)
    return at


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


def cards(path):
    """A private ``ProgramCards`` for this test's folder tree, never the live Library's cards or lock folder."""
    from program_cards import ProgramCards
    root = Path(path).parent.parent
    return ProgramCards(root / "cards", root / "locks")


def bind(path=None, *, hub=None, cold=True, import_marks=True):
    """Bind (and by default warm) the process Hub over the private store; returns the hub.

    ``hub`` may be an already-constructed ``AppRoomHub`` (useful to keep a reference the caller created); a cold
    lap raises the Hub's own unavailable error instead of letting a later GET answer a misleading 503.
    ``import_marks=False`` keeps the mark gate closed for a test of the pre-migration answers.
    """
    import app_room_hub
    path = Path(path) if path is not None else store_path()
    program_records(path)
    if import_marks:
        mark_import(path)
    if hub is None:
        hub = app_room_hub.AppRoomHub(path, cards=cards(path))
    app_room_hub.set_hub(hub)
    if cold:
        hub.refresh_domain_sync(0)  # starts the one daemon and waits for its cold lap
    return hub


def refresh(writer, *, timeout=2.0):
    """Catch the Hub up after a writer that does not refresh itself (a store object's committed event).

    ``writer`` is a committed event id or any object carrying ``last_event_id`` (``SessionPins``,
    ``Showcase``, a store). ``None`` is the Hub's own no-op: the current snapshot is already current.
    """
    import app_room_hub
    event_id = writer if isinstance(writer, int) else getattr(writer, "last_event_id", None)
    return app_room_hub.get_hub().refresh_domain_sync(event_id, timeout=timeout)
