"""nexus-data phase 2: the checkpoint before every scripted delete (oc_freeze.archive_delete), plan [ap:UGRFST] §C.

Its three callers, the cut's archive step (export_pending → delete_one), the sealed heads (commit_staged) and old Manager
Sessions (carry_forward's archive_block), each with the fakes their own tests use: a failed checkpoint means no delete
is sent, a passing one is followed by exactly one, and with the export not set up the delete goes through as today.
Then what the checkpoint commits for an earlier-record Dock and a sealed root, on a real temporary repository.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_archive_cut as A
import oc_archive_daily as D
import oc_export as E
from oc_export_git import Repo
from test_oc_archive_now import FakeWorkflowy
from test_oc_archive_sealed import install_seal, ops, wf  # noqa: F401 — the sealed heads' fixture
from test_oc_archive_sealed import run as sealed_run
from test_oc_carry_forward import apply_after_dry_run, env  # noqa: F401 — carry_forward's fixture
from test_oc_export import FakeSource, program, uid, world  # noqa: F401 — the export's fixture


@pytest.fixture
def hook(monkeypatch):
    """oc_export.checkpoint replaced: 'pass' commits nothing and returns, 'fail' raises like a failed commit."""
    state = SimpleNamespace(mode="pass", calls=[])

    async def checkpoint(wf, handle, *, archive=None, reason=None):
        state.calls.append(handle)
        if state.mode == "fail":
            raise E.ExportFailed("the repository is locked")
        return []
    monkeypatch.setattr(E, "checkpoint", checkpoint)
    return state


# ----------------------------------------------------------------------------- path 1: the cut's archive step

@pytest.fixture
def cut_step(monkeypatch):
    library = Path(os.environ["OC_ARCHIVE_LEDGER"]).parent / "library"
    (library / "workflowy").mkdir(parents=True)
    monkeypatch.setattr(A.oc_history_settings, "load", lambda: SimpleNamespace(library_dir=str(library)))
    A.ledger_append({"event": "cut", "dock": "dock-1", "dock_ap": "[ap:DOCK1]", "program": "[ap:ROOT]",
                     "name": "Program · earlier record, cut at -003", "nodes": 4, "moved": 2, "bytes": 40,
                     "working_lane": 1, "file": "E:\\lib\\workflowy\\prog-ROOT-earlier-record-003.json"})


def test_cut_step_a_passing_checkpoint_is_followed_by_exactly_one_delete(cut_step, hook):
    fake = FakeWorkflowy(6)
    rows, _ = asyncio.run(D.export_pending(fake, True))
    assert [v for _, v, _ in fake.calls] == ["cache.refresh", "export", "delete", "archives.list"]
    assert hook.calls == ["dock-1"] and rows[0]["outcome"] == "archived"


def test_cut_step_a_failed_checkpoint_sends_no_delete(cut_step, hook):
    hook.mode = "fail"
    fake = FakeWorkflowy(6)
    rows, _ = asyncio.run(D.export_pending(fake, True))
    assert "delete" not in [v for _, v, _ in fake.calls]
    assert rows[0]["outcome"] == "exported_not_deleted" and "nexus-data checkpoint" in rows[0]["why"]
    assert len(D.pending_cuts(A.ledger_read())) == 1                   # the next run tries again


def test_cut_step_with_the_export_not_set_up_deletes_as_today(cut_step):
    assert not E.settings_path().exists()
    fake = FakeWorkflowy(6)
    rows, _ = asyncio.run(D.export_pending(fake, True))
    assert [v for _, v, _ in fake.calls] == ["cache.refresh", "export", "delete", "archives.list"]
    assert rows[0]["outcome"] == "archived"


# ----------------------------------------------------------------------------- path 2: the sealed heads

def test_sealed_head_a_passing_checkpoint_is_followed_by_exactly_one_delete(wf, hook):
    install_seal(wf)
    row = sealed_run(wf)["sealed_programs"][0]
    assert [p for _, v, p in wf.calls if v == "delete"] == [{"node_handle": "root"}]
    assert hook.calls == ["root"] and row["outcome"] == "archived"


def test_sealed_head_a_failed_checkpoint_sends_no_delete(wf, hook):
    install_seal(wf)
    hook.mode = "fail"
    row = sealed_run(wf)["sealed_programs"][0]
    assert "delete" not in ops(wf) and "root" in wf.nodes
    assert row["outcome"] == "exported_not_deleted" and "nexus-data checkpoint" in row["why"]


def test_sealed_head_with_the_export_not_set_up_deletes_as_today(wf):
    install_seal(wf)
    sealed_run(wf)
    assert [p for _, v, p in wf.calls if v == "delete"] == [{"node_handle": "root"}]


# ----------------------------------------------------------------------------- path 3: old Manager Sessions

def test_block_a_passing_checkpoint_is_followed_by_exactly_one_delete(env, hook):
    assert apply_after_dry_run(env) == 0
    assert [p for _, v, p in env.wf.calls if v == "delete"] == [{"node_handle": "block"}]
    assert hook.calls == ["block"] and "block" in env.wf.gone


def test_block_a_failed_checkpoint_sends_no_delete(env, hook):
    hook.mode = "fail"
    assert apply_after_dry_run(env) == 1
    assert "delete" not in env.wf.ops() and "block" not in env.wf.gone


def test_block_with_the_export_not_set_up_deletes_as_today(env):
    assert apply_after_dry_run(env) == 0
    assert [p for _, v, p in env.wf.calls if v == "delete"] == [{"node_handle": "block"}]


# ----------------------------------------------------------------------------- the checkpoint itself

def test_the_checkpoint_is_off_when_the_export_is_not_set_up():
    assert not E.settings_path().exists()
    assert asyncio.run(E.checkpoint(None, "[ap:ANY001]")) is None


def test_a_set_up_export_whose_repository_is_missing_refuses(tmp_path, monkeypatch):
    settings = tmp_path / "own" / "export.json"
    monkeypatch.setenv("OC_EXPORT_SETTINGS", str(settings))
    E.save_settings(E.Settings(repository=tmp_path / "gone" / "nexus-data"))
    with pytest.raises(E.ExportFailed, match="missing"):
        asyncio.run(E.checkpoint(None, "[ap:ANY001]"))


def test_a_set_up_export_runs_now_on_the_handle_with_the_archives_connection(tmp_path, monkeypatch):
    settings = tmp_path / "own" / "export.json"
    monkeypatch.setenv("OC_EXPORT_SETTINGS", str(settings))
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    E.save_settings(E.Settings(repository=repo.path))
    monkeypatch.setattr(E, "journal_folder", lambda: tmp_path / "state")
    seen = {}

    async def now(self, handle, reason, *, leaving=False, archive=None):
        seen.update(handle=handle, leaving=leaving, archive=archive, wf=self.source.wf)
        return []
    monkeypatch.setattr(E.Exporter, "now", now)
    asyncio.run(E.checkpoint("the-archives-wf", "dock-1", archive="E:\\lib\\workflowy\\x-earlier-record-003.json"))
    assert seen == {"handle": "dock-1", "leaving": True, "archive": "x-earlier-record-003.json",
                    "wf": "the-archives-wf"}


def cut_into_dock(src):
    """A cut: a frozen record (with a file) and a frozen page from inside another record (without one) move into
    the earlier-record Dock beside the program."""
    src.add(uid(40), "[ap:RESLT1] ⚖️ RESULT · leg 1 #prog-result", parent=uid(1), created=1795905000.0)
    src.add(uid(41), "[ap:QANDA1] 💬 Q&A · asked inside the result #frozen", parent=uid(40), note="an answer",
            created=1795905100.0)
    src.add(uid(42), "[ap:STEER1] 📨 Steer · done #frozen", parent=uid(1), note="steered", created=1795905200.0)


def test_an_earlier_record_docks_pages_land_in_their_programs_folder_and_are_marked_archived(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    cut_into_dock(src)
    ex.settings.cap = 10                                           # chapters
    first = asyncio.run(ex.export_unit(E.Unit("program", uid(1)), reason="test", journal_through=None))
    steer = next(f for f in repo.ls_files(first.folder) if "--STEER1--" in f)
    assert not any("--QANDA1--" in f for f in repo.ls_files(first.folder))   # inside the result's file
    src.add(uid(50), "⚡ QUICK PROGRAM · Program data on disk · earlier record, cut at -003 #wfy-ns--local",
            parent=uid(0), note="Moved out of [ap:EU5RD2] (Conductor -003, 2026-11-30)")
    for page in (uid(41), uid(42)):
        src.nodes[page]["parent_id"] = uid(50)                     # the cut's moves: no export, no commit
    A.ledger_append({"event": "cut", "dock": uid(50), "program": "[ap:EU5RD2]", "root": uid(1),
                     "file": "E:\\lib\\workflowy\\program-EU5RD2-earlier-record-003.json", "frozen_roots": []})
    before = int(repo.git("rev-list", "--count", "HEAD"))
    outcomes = asyncio.run(ex.now(uid(50), "before the archive deletes it", leaving=True))
    assert [o.error for o in outcomes] == [None]
    files = repo.ls_files(first.folder)
    assert steer in files                                           # the same file, found by its AP-ID
    qanda = next(f for f in files if "--QANDA1--" in f)              # a file of its own, beside the others
    assert "state: frozen" in (repo.path / qanda).read_text(encoding="utf-8")
    readme = (repo.path / first.folder / "README.md").read_text(encoding="utf-8")
    assert readme.count("archived to program-EU5RD2-earlier-record-003.json") == 2
    message = repo.head_message()
    assert int(repo.git("rev-list", "--count", "HEAD")) == before + 1
    assert "earlier record, cut at -003 · 2 pages archived to program-EU5RD2-earlier-record-003.json" in message
    assert "Archive: program-EU5RD2-earlier-record-003.json" in message and f"leaving  {steer}" in message
    # later, an ordinary export keeps the marks: the README is where they live
    src.nodes[uid(3)]["note"] = "the contract, edited"
    asyncio.run(ex.export_unit(E.Unit("program", uid(1)), paths=[[uid(0), uid(1), uid(3)]], reason="journal",
                               journal_through=None))
    assert (repo.path / first.folder / "README.md").read_text(encoding="utf-8").count("archived to") == 2


def test_a_retried_pieces_archive_line_names_the_file_its_delete_names(world):
    """A piece exported again as -retry-N (its first verified file kept): the Archive line and the README's
    archived-to lines name the file the delete names, not the cut receipt's first file."""
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    cut_into_dock(src)
    ex.settings.cap = 10                                           # chapters
    first = asyncio.run(ex.export_unit(E.Unit("program", uid(1)), reason="test", journal_through=None))
    src.add(uid(50), "⚡ QUICK PROGRAM · Program data on disk · earlier record, cut at -003 #wfy-ns--local",
            parent=uid(0), note="Moved out of [ap:EU5RD2] (Conductor -003, 2026-11-30)")
    for page in (uid(41), uid(42)):
        src.nodes[page]["parent_id"] = uid(50)
    A.ledger_append({"event": "cut", "dock": uid(50), "program": "[ap:EU5RD2]", "root": uid(1),
                     "file": "E:\\lib\\workflowy\\program-EU5RD2-earlier-record-003.json", "frozen_roots": []})
    retry ="program-EU5RD2-earlier-record-003-retry-1.json"
    outcomes = asyncio.run(ex.now(uid(50), "before the archive deletes it", leaving=True, archive=retry))
    assert [o.error for o in outcomes] == [None]
    readme = (repo.path / first.folder / "README.md").read_text(encoding="utf-8")
    assert readme.count(f"archived to {retry}") == 2
    assert f"Archive: {retry}" in repo.head_message()


def test_an_earlier_record_dock_is_tied_to_its_program_by_its_note_without_a_ledger(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    cut_into_dock(src)
    first = asyncio.run(ex.export_unit(E.Unit("program", uid(1)), reason="test", journal_through=None))
    src.add(uid(50), "⚡ QUICK PROGRAM · Program data on disk · earlier record, cut at -004 #wfy-ns--local",
            parent=uid(0), note="Moved out of [ap:EU5RD2] (Conductor -004, 2026-11-30), from Manager-Session-336")
    src.nodes[uid(42)]["parent_id"] = uid(50)
    outcomes = asyncio.run(ex.now(uid(50), "by hand", leaving=True))
    assert [o.error for o in outcomes] == [None]
    assert any("--STEER1--" in f for f in repo.ls_files(first.folder))   # a book's page gets a file of its own
    assert "Archive: an archive file" in repo.head_message()


def test_a_sealed_root_leaving_is_committed_with_an_archive_line_even_when_unchanged(world):
    src, repo, ex = world["src"], world["repo"], world["ex"]
    program(src)
    asyncio.run(ex.export_unit(E.Unit("program", uid(1)), reason="test", journal_through=None))
    before = int(repo.git("rev-list", "--count", "HEAD"))
    asyncio.run(ex.now(uid(1), "before the archive deletes it", leaving=True, archive="program-EU5RD2.json"))
    assert int(repo.git("rev-list", "--count", "HEAD")) == before + 1
    message = repo.head_message()
    assert message.startswith("EU5RD2 · Program data on disk · leaves Workflowy")
    assert "Archive: program-EU5RD2.json" in message


def test_the_hand_path_prints_the_export_line_before_the_delete(capsys, monkeypatch):
    monkeypatch.setattr(A.oc_history_settings, "load", lambda: SimpleNamespace(library_dir="/mnt/e/lib"))
    A.print_next_calls({"title": "Builder — stage 3", "ap_id": "[ap:ABC123]", "uuid": "u" * 36}, "dock-9",
                       "Builder · earlier record, cut at -007", 7, frozen=["f1"])
    lines = capsys.readouterr().out.splitlines()
    export = next(i for i, l in enumerate(lines) if "oc.sh export now" in l)
    delete = next(i for i, l in enumerate(lines) if "verb='delete'" in l)
    assert export < delete and 'export now "dock-9"' in lines[export]
    assert "exit 1 stops here, nothing deleted" in lines[export]
