"""nexus-data phase 2: the checkpoint before every scripted delete (oc_freeze.archive_delete), plan [ap:UGRFST] §C.

Tests the live oc_freeze.archive_delete -> oc_export.checkpoint seam (passing, failing, not set up) and what the
checkpoint commits for a cut-ledger earlier-record Dock and a sealed root on a real temporary repository.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import oc_archive_cut as A
import oc_export as E
import oc_freeze as F
from oc_export_git import Repo
from test_oc_export import FakeSource, program, uid, world  # noqa: F401


class FakeFreezeWF:
    """Minimal Workflowy fake for oc_freeze.archive_delete (no live daemon)."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []

    async def call(self, family: str, verb: str, params: dict) -> str:
        self.calls.append((family, verb, dict(params)))
        if (family, verb) == ("system", "ping"):
            return json.dumps({
                "ok": True,
                "capabilities": {
                    "node.delete.verified_export": {
                        "version": 1,
                        "unconditional": True,
                    }
                },
            })
        if (family, verb) == ("node", "freeze.status"):
            return json.dumps({
                "success": True,
                "register": {"readable": True},
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [],
            })
        if (family, verb) == ("node", "delete"):
            return json.dumps({"success": True, "deleted": params.get("node_handle")})
        raise AssertionError(f"unexpected call: {(family, verb, params)}")


@pytest.fixture
def hook(monkeypatch):
    """oc_export.checkpoint replaced: 'pass' commits nothing and returns, 'fail' raises like a failed commit."""
    state = SimpleNamespace(mode="pass", calls=[])

    async def checkpoint(wf, handle, *, archive=None, reason=None, **_kw):
        state.calls.append((handle, archive))
        if state.mode == "fail":
            raise E.ExportFailed("the repository is locked")
        return []

    monkeypatch.setattr(E, "checkpoint", checkpoint)
    return state


# ----------------------------------------------------------------------------- oc_freeze.archive_delete seam

def test_archive_delete_passing_checkpoint_is_followed_by_exactly_one_delete(hook):
    wf = FakeFreezeWF()
    reply = asyncio.run(F.archive_delete(wf, "dock-1", export="E:\\lib\\workflowy\\cut-003.json"))
    assert reply["success"] is True
    assert hook.calls == [("dock-1", "E:\\lib\\workflowy\\cut-003.json")]
    assert [v for _, v, _ in wf.calls if v == "delete"] == ["delete"]


def test_archive_delete_failed_checkpoint_sends_no_delete(hook):
    hook.mode = "fail"
    wf = FakeFreezeWF()
    with pytest.raises(F.ArchiveRefused, match="nexus-data checkpoint failed"):
        asyncio.run(F.archive_delete(wf, "dock-1", export="E:\\lib\\workflowy\\cut-003.json"))
    assert [v for _, v, _ in wf.calls if v == "delete"] == []


def test_archive_delete_with_export_not_set_up_deletes_normally(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "DEFAULT_SETTINGS_PATH", tmp_path / "no-export" / "export.json")
    assert not E.settings_path().exists()
    wf = FakeFreezeWF()
    reply = asyncio.run(F.archive_delete(wf, "dock-1", export="E:\\lib\\workflowy\\cut-003.json"))
    assert reply["success"] is True
    assert [v for _, v, _ in wf.calls if v == "delete"] == ["delete"]


# ----------------------------------------------------------------------------- the checkpoint itself

def test_the_checkpoint_is_off_when_the_export_is_not_set_up(tmp_path):
    absent = tmp_path / "absent" / "export.json"
    assert asyncio.run(E.checkpoint(None, "[ap:ANY001]", settings_file=absent)) is None


def test_a_set_up_export_whose_repository_is_missing_refuses(tmp_path):
    settings_file = tmp_path / "own" / "export.json"
    E.save_settings(E.Settings(repository=tmp_path / "gone" / "nexus-data"), settings_file)
    with pytest.raises(E.ExportFailed, match="missing"):
        asyncio.run(E.checkpoint(None, "[ap:ANY001]", settings_file=settings_file))


def test_a_set_up_export_runs_now_on_the_handle_with_the_archives_connection(tmp_path, monkeypatch):
    settings_file = tmp_path / "own" / "export.json"
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    E.save_settings(E.Settings(repository=repo.path), settings_file)
    seen = {}

    async def now(self, handle, reason, *, leaving=False, archive=None):
        seen.update(handle=handle, leaving=leaving, archive=archive, wf=self.source.wf)
        return []

    monkeypatch.setattr(E.Exporter, "now", now)
    asyncio.run(E.checkpoint(
        "the-archives-wf", "dock-1",
        archive="E:\\lib\\workflowy\\x-earlier-record-003.json",
        settings_file=settings_file,
        memory_state_dir=tmp_path / "mem",
    ))
    assert seen == {
        "handle": "dock-1",
        "leaving": True,
        "archive": "x-earlier-record-003.json",
        "wf": "the-archives-wf",
    }


def cut_into_dock(src):
    """A cut: a frozen record (with a file) and a frozen page from inside another record (without one) move into
    the earlier-record Dock beside the program."""
    src.add(uid(40), "[ap:RESLT1] ⚖️ RESULT · leg 1", parent=uid(1), created=1795905000.0)
    src.add(uid(41), "[ap:QANDA1] 💬 Q&A · asked inside the result #frozen", parent=uid(40), note="an answer",
            created=1795905100.0)
    src.add(uid(42), "[ap:STEER1] 📨 Steer · done #frozen", parent=uid(1), note="steered", created=1795905200.0)


def test_an_earlier_record_docks_pages_land_in_their_programs_folder_and_are_marked_archived(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    cut_into_dock(src)
    ex.settings.cap = 10
    first = asyncio.run(ex.export_unit(E.Unit("program", uid(1), "EU5RD2"), reason="test"))
    steer = next(f for f in repo.ls_files(first.folder) if "--STEER1--" in f)
    assert not any("--QANDA1--" in f for f in repo.ls_files(first.folder))
    src.add(uid(50), "⚡ QUICK PROGRAM · Program data on disk · earlier record, cut at -003 #wfy-ns--local",
            parent=uid(0), note="Moved out of [ap:EU5RD2] (Conductor -003, 2026-11-30)")
    for page in (uid(41), uid(42)):
        src.nodes[page]["parent_id"] = uid(50)
    A.ledger_append({"event": "cut", "dock": uid(50), "program": "[ap:EU5RD2]", "root": uid(1),
                     "name": "earlier record, cut at -003",
                     "file": "E:\\lib\\workflowy\\program-EU5RD2-earlier-record-003.json", "frozen_roots": []},
                    path=world["cut_ledger"])
    before = int(repo.git("rev-list", "--count", "HEAD"))
    outcomes = asyncio.run(ex.now(uid(50), "before the archive deletes it", leaving=True))
    assert [o.error for o in outcomes] == [None]
    files = repo.ls_files(first.folder)
    assert steer in files
    qanda = next(f for f in files if "--QANDA1--" in f)
    assert "state: frozen" in (repo.path / qanda).read_text(encoding="utf-8")
    readme = (repo.path / first.folder / "README.md").read_text(encoding="utf-8")
    assert readme.count("archived to program-EU5RD2-earlier-record-003.json") == 2
    message = repo.head_message()
    assert int(repo.git("rev-list", "--count", "HEAD")) == before + 1
    assert "earlier record, cut at -003 · 2 pages archived to program-EU5RD2-earlier-record-003.json" in message
    assert "Archive: program-EU5RD2-earlier-record-003.json" in message and f"leaving  {steer}" in message
    src.nodes[uid(3)]["note"] = "the contract, edited"
    asyncio.run(ex.export_unit(E.Unit("program", uid(1), "EU5RD2"), reason="ordinary sync"))
    assert (repo.path / first.folder / "README.md").read_text(encoding="utf-8").count("archived to") == 2


def test_a_retried_pieces_archive_line_names_the_file_its_delete_names(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    cut_into_dock(src)
    ex.settings.cap = 10
    asyncio.run(ex.export_unit(E.Unit("program", uid(1), "EU5RD2"), reason="test"))
    src.add(uid(50), "⚡ QUICK PROGRAM · Program data on disk · earlier record, cut at -003 #wfy-ns--local",
            parent=uid(0))
    for page in (uid(41), uid(42)):
        src.nodes[page]["parent_id"] = uid(50)
    A.ledger_append({"event": "cut", "dock": uid(50), "program": "[ap:EU5RD2]", "root": uid(1),
                     "name": "earlier record, cut at -003",
                     "file": "E:\\lib\\workflowy\\program-EU5RD2-earlier-record-003.json", "frozen_roots": []},
                    path=world["cut_ledger"])
    retry = "program-EU5RD2-earlier-record-003-retry-1.json"
    outcomes = asyncio.run(ex.now(uid(50), "before the archive deletes it", leaving=True, archive=retry))
    assert [o.error for o in outcomes] == [None]
    readme = (repo.path / outcomes[0].folder / "README.md").read_text(encoding="utf-8")
    assert readme.count(f"archived to {retry}") == 2
    assert f"Archive: {retry}" in repo.head_message()


def test_earlier_record_dock_without_cut_ledger_receipt_is_not_inferred_from_note_regex(world):
    src, ex = world["src"], world["ex"]
    program(src)
    cut_into_dock(src)
    src.add(uid(50), "⚡ QUICK PROGRAM · Program data on disk · earlier record, cut at -004 #wfy-ns--local",
            parent=uid(0), note="Moved out of [ap:EU5RD2] (Conductor -004, 2026-11-30)")
    src.nodes[uid(42)]["parent_id"] = uid(50)
    assert asyncio.run(ex.units_for(uid(50))) == []


def test_a_sealed_root_leaving_is_committed_with_an_archive_line_even_when_unchanged(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    asyncio.run(ex.export_unit(E.Unit("program", uid(1), "EU5RD2"), reason="test"))
    before = int(repo.git("rev-list", "--count", "HEAD"))
    asyncio.run(ex.now(uid(1), "before the archive deletes it", leaving=True, archive="program-EU5RD2.json"))
    assert int(repo.git("rev-list", "--count", "HEAD")) == before + 1
    message = repo.head_message()
    assert message.startswith("EU5RD2 · Program data on disk · leaves Workflowy")
    assert "Archive: program-EU5RD2.json" in message
