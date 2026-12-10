"""W1-F2 cards-perf: the cards builder's Room.programs walk is one page and one seal-ledger read, never one per program."""
import scratch_settings  # noqa: F401 -- isolate the Library before App imports

from dataclasses import replace
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "transcription-pane")]

from engine.meta import index  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_history_settings  # noqa: E402
import oc_seal_ledger  # noqa: E402
import pane_program_cards  # noqa: E402


def _programs(count):
    return [{"handle": f"[ap:P{n:05d}]", "core": f"P{n:05d}", "name": f"Program {n}", "kind": "quick",
             "status": "running", "records": {}} for n in range(count)]


def test_drain_reads_750_programs_in_one_page_and_one_ledger_read(tmp_path, monkeypatch):
    settings = replace(oc_history_settings.load(), library_dir=str(tmp_path / "library"),
                       lock_dir=str(tmp_path / "locks"), archive_path=str(tmp_path / "archive.sqlite3"))
    monkeypatch.setattr(oc_history_settings, "load", lambda *a, **kw: settings)
    path = tmp_path / "engine.sqlite3"
    store = Store.open(path)
    index.ensure(store)
    with store.write("meta") as tx:
        for row in _programs(750):
            index.put_program(tx, {**row, "updated_at": 1_800_000_000.0, "version": 0})
    store.close()

    calls = {"programs": 0, "latest": 0}
    original_programs, original_latest = Room.programs, oc_seal_ledger.latest

    def programs(room, *args, **kwargs):
        calls["programs"] += 1
        return original_programs(room, *args, **kwargs)

    def latest():
        calls["latest"] += 1
        return original_latest()

    monkeypatch.setattr(Room, "programs", programs)
    monkeypatch.setattr(oc_seal_ledger, "latest", latest)
    room = Room.open(path)
    try:
        drained = pane_program_cards._drain_room_programs(room)
    finally:
        room.store.close()
    assert set(drained) == {f"P{n:05d}" for n in range(750)}
    assert calls["programs"] == 1        # one internal page for the whole listing: no 8-page rebuild loop
    assert calls["latest"] == 1          # one seal-index batch for the walk: no per-program latest() call
