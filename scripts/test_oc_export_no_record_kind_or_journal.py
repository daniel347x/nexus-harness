"""Unit 9 9c acceptance tests for the rewritten Git export pipeline (U9-P4, U9-P12, U9H-4, U9I-1, U9J-2, U9K-3).

Exercises only isolated tmp_path repositories, explicit settings/status paths, FakeSource, and in-memory Room/Store;
never touches live nexus-data, live export.json, live engine.sqlite3, or the Workflowy daemon.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_archive_cut as A
import oc_export as E
import oc_export_git as G
import oc_export_layout as L
import oc_export_manifest as M
from oc_export_git import Busy, Repo
from engine.room import Room
from engine.store import Store

T0 = 1795904842.0


class FakeRoom:
    """Contract-faithful Room stand-in emitting SQLite int|None export_opt_out and has_more/next_cursor paging."""

    def __init__(self, programs: dict[str, dict] | None = None, *, cards: dict[str, dict] | None = None,
                 stars: set[str] | None = None, pins: set[str] | None = None,
                 reports: dict[str, dict] | None = None):
        self._programs = dict(programs or {})
        self._cards = dict(cards or {})
        self._stars = set(stars or ())
        self._pins = set(pins or ())
        self._reports = dict(reports or {})

    def report(self, handle: str):
        core = L.ap_of(handle) or handle
        if core not in self._reports:
            return {"ok": False, "code": "not_found", "message": f"report not found: {handle}"}
        return {"ok": True, "data": dict(self._reports[core])}

    def add_program(self, core: str, *, kind: str | None = "quick", export_opt_out: int | None | object = 0,
                    lifecycle: str = "open"):
        row = {"id": f"[ap:{core}]", "kind": kind, "lifecycle": lifecycle}
        if export_opt_out is not _OMIT:
            row["export_opt_out"] = export_opt_out
        self._programs[core] = row

    def programs(self, *, include_sealed=False, live=True, limit=100, cursor=None, **_kw):
        rows = [dict(self._programs[c]) for c in sorted(self._programs)
                if include_sealed or self._programs[c].get("lifecycle") != "sealed"]
        if cursor is not None:
            rows = [r for r in rows if r["id"] > cursor]
        has_more = len(rows) > limit
        items = rows[:limit]
        next_cursor = items[-1]["id"] if (has_more and items) else None
        return {"ok": True, "items": items, "has_more": has_more, "next_cursor": next_cursor}

    def program(self, handle: str, *, live=True, **_kw):
        core = L.ap_of(handle) or handle
        if core not in self._programs:
            return {"ok": False, "code": "not_found", "message": f"program not found: {handle}"}
        return {"ok": True, "data": dict(self._programs[core])}

    def program_kind(self, handle: str, **_kw):
        core = L.ap_of(handle) or handle
        if core not in self._programs:
            return {"ok": False, "code": "no_program", "message": f"{handle} has no program row"}
        kind = self._programs[core].get("kind")
        if kind is None:
            return {"ok": False, "code": "not_recorded", "message": f"the kind of {handle} is not recorded"}
        return {"ok": True, "data": {"program": f"[ap:{core}]", "kind": kind}}

    def card(self, handle: str):
        core = L.ap_of(handle) or handle
        if core not in self._cards:
            return {"ok": False, "code": "not_found", "message": f"program card not found: {handle}"}
        return {"ok": True, "data": dict(self._cards[core])}

    def marks(self, *, kind=None, subject_prefix=None, limit=100, cursor=None, **_kw):
        cores = self._stars if kind == "star" else (self._pins if kind == "showcase" else set())
        rows = [{"id": i + 1, "subject": f"program:[ap:{c}]", "kind": kind, "value": "", "meta": {}}
                for i, c in enumerate(sorted(cores))]
        if cursor is not None:
            after = int(cursor)
            rows = [r for r in rows if r["id"] > after]
        has_more = len(rows) > limit
        items = rows[:limit]
        next_cursor = str(items[-1]["id"]) if (has_more and items) else None
        return {"ok": True, "items": items, "has_more": has_more, "next_cursor": next_cursor}


_OMIT = object()


class FakeSource:
    def __init__(self):
        self.nodes: dict[str, dict] = {}
        self.render_calls: list[tuple[str, bool]] = []

    def add(self, node_id: str, name: str, parent: str | None = None, note: str = "",
            created: float = T0, priority: int | None = None, completed: bool = False) -> str:
        siblings = [n for n in self.nodes.values() if n["parent_id"] == parent]
        self.nodes[node_id] = {
            "id": node_id, "name": name, "note": note, "parent_id": parent,
            "priority": priority if priority is not None else 100 * (len(siblings) + 1),
            "createdAt": created, "modifiedAt": created, "completed": completed,
        }
        return node_id

    def _subtree(self, root: str) -> list[dict]:
        out, stack = [], [root]
        while stack:
            nid = stack.pop()
            out.append(self.nodes[nid])
            stack.extend(n["id"] for n in self.nodes.values() if n["parent_id"] == nid)
        return out

    async def records(self, handle: str) -> list[dict]:
        if handle.startswith("[ap:"):
            target = handle[4:-1].upper()
            match = next((n["id"] for n in self.nodes.values() if L.ap_of(n["name"]) == target), None)
            if match is None:
                raise E.ExportFailed(f"node.export {handle}: not found", code="not_found",
                                     error={"code": "not_found", "message": "not found"})
            handle = match
        if handle not in self.nodes:
            raise E.ExportFailed(f"node.export {handle}: not found", code="not_found",
                                 error={"code": "not_found", "message": "not found"})
        return [dict(n) for n in self._subtree(handle)]

    def _md(self, nid: str, depth: int = 1) -> str:
        node = self.nodes[nid]
        parts = [f"{'#' * min(depth, 6)} {node['name']}"]
        if node["note"]:
            parts.append(node["note"])
        kids = sorted((n for n in self.nodes.values() if n["parent_id"] == nid and not n["completed"]),
                      key=lambda n: n["priority"])
        for kid in kids:
            parts.append(self._md(kid["id"], depth + 1))
        return "\n\n".join(parts)

    async def render(self, node_id: str, *, alone: bool = False) -> str:
        self.render_calls.append((node_id, alone))
        node = self.nodes[node_id]
        if alone:
            return f"# {node['name']}" + (f"\n\n{node['note']}" if node["note"] else "")
        return self._md(node_id)

    async def ancestors(self, handle: str) -> list[dict]:
        if handle.startswith("[ap:"):
            target = handle[4:-1].upper()
            handle = next((n["id"] for n in self.nodes.values() if L.ap_of(n["name"]) == target), "")
        chain, nid = [], handle
        while nid in self.nodes:
            chain.append({"id": nid, "name": self.nodes[nid]["name"]})
            nid = self.nodes[nid]["parent_id"]
        return list(reversed(chain))


def _uid(n: int) -> str:
    return f"{n:08x}-0000-4000-8000-000000000000"


def test_zero_record_kind_zero_journal_zero_backfill_and_closed_manifest_schema(tmp_path):
    assert not hasattr(M, "infer_record_kind")
    assert not hasattr(M, "backfill_from_git")
    assert not hasattr(G.Repo, "latest_export_message")
    assert not hasattr(E, "Journal")
    assert not hasattr(E, "journal_folder")
    assert not hasattr(E, "JOURNAL_NAME")
    assert not hasattr(E.Source, "read_root")
    assert not hasattr(L, "OPT_OUT_TAG")
    assert not hasattr(L, "DOCK_TAG")
    assert not hasattr(L, "is_program_root")
    assert not hasattr(L, "is_unit_root")

    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    src = FakeSource()
    src.add(_uid(0), "Root")
    src.add(_uid(1), "[ap:PROG01] PROGRAM · Clean Export", parent=_uid(0))
    src.add(_uid(2), "[ap:REC001] Spec page #prog-spec", parent=_uid(1), note="body text", created=T0 + 60)
    room = FakeRoom(
        cards={"PROG01": {"program": "[ap:PROG01]", "purpose_text": "Clean Git export", "owed": {"items": []}, "reports": []}},
    )
    room.add_program("PROG01", kind="full", export_opt_out=0)
    ex = E.Exporter(repo, src, E.Settings(repository=repo.path, cap=10, configured=True),
                    room=room, cut_ledger_path=tmp_path / "cuts.jsonl", log=lambda *_: None)

    out = asyncio.run(ex.export_unit(E.Unit("program", _uid(1), "PROG01"), reason="clean export"))
    assert out.error is None and out.commits == 1
    assert "Journal-Through:" not in repo.head_message()

    unit_manifest = M.load_unit_manifest(repo, out.folder)
    assert len(unit_manifest["records"]) == 1
    rec = unit_manifest["records"][0]
    assert set(rec.keys()) == {"path", "node_uuid", "ap_id", "export_state", "created_at", "archived_to"}
    assert "record_kind" not in json.dumps(unit_manifest)

    card_md = (repo.path / out.folder / "CARD.md").read_text(encoding="utf-8")
    assert "Purpose: Clean Git export" in card_md


def test_settings_docks_add_remove_list_and_c7_manifest_carry(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    settings_file = tmp_path / "export.json"
    settings = E.Settings(repository=repo.path, configured=True)
    E.save_settings(settings, settings_file)

    src = FakeSource()
    src.add(_uid(0), "Root")
    src.add(_uid(10), "[ap:DOCK01] 📚 Standing Docs #wfy-ns", parent=_uid(0), note="dock desc")
    src.add(_uid(11), "[ap:PAGE01] Guide", parent=_uid(10), note="content")
    src.add(_uid(20), "[ap:PLAIN1] Not a dock", parent=_uid(0))
    src.add(_uid(30), "[ap:PROG01] PROGRAM · Real #wfy-ns--local", parent=_uid(0))

    room = FakeRoom()
    room.add_program("PROG01", kind="full", export_opt_out=0)
    ex = E.Exporter(repo, src, settings, room=room, cut_ledger_path=tmp_path / "cuts.jsonl", log=lambda *_: None)

    # Non-Dock refused
    with pytest.raises(E.ExportFailed, match="not an Anchor Dock"):
        asyncio.run(ex.dock_add("[ap:PLAIN1]", settings_file=settings_file))
    # Room program refused as standalone Dock
    with pytest.raises(E.ExportFailed, match="Room program"):
        asyncio.run(ex.dock_add("[ap:PROG01]", settings_file=settings_file))

    # Valid Dock opted in, persisted atomically to export.json, and exported
    entry, outcome = asyncio.run(ex.dock_add("[ap:DOCK01]", settings_file=settings_file))
    assert entry == {"core": "DOCK01", "root_id": _uid(10)}
    assert outcome.error is None and outcome.commits == 1
    reloaded = E.load_settings(settings_file)
    assert E.dock_list(reloaded) == [{"core": "DOCK01", "root_id": _uid(10)}]
    committed_before = repo.ls_files("docks")
    assert any("DOCK01" in p for p in committed_before)

    # dock remove drops opt-in from export.json while preserving committed docks/ history
    removed = E.dock_remove(reloaded, "[ap:DOCK01]", settings_file=settings_file)
    assert removed == {"core": "DOCK01", "root_id": _uid(10)}
    assert E.dock_list(E.load_settings(settings_file)) == []
    assert repo.ls_files("docks") == committed_before

    # C7 carry restores committed unit_kind == 'dock' entries from manifest.json once
    carried = E.carry_manifest_docks(repo, E.load_settings(settings_file), settings_file=settings_file)
    assert carried == [{"core": "DOCK01", "root_id": _uid(10)}]
    assert E.dock_list(E.load_settings(settings_file)) == [{"core": "DOCK01", "root_id": _uid(10)}]


def test_export_opt_out_single_shape_validation_and_real_room_null_zero_one(tmp_path):
    """F4 §3.14.6 single-shape contract: missing key fails by name, bool/invalid rejected, real Store NULL/0/1 work."""
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    src = FakeSource()
    src.add(_uid(0), "Root")
    src.add(_uid(1), "[ap:NULL01] PROGRAM · Birth Null", parent=_uid(0))
    src.add(_uid(2), "[ap:ZERO01] PROGRAM · Explicit Zero", parent=_uid(0))
    src.add(_uid(3), "[ap:ONE001] PROGRAM · Opted Out", parent=_uid(0))

    # Missing export_opt_out key -> export_opt_out_not_recorded
    room = FakeRoom()
    room.add_program("PROG01", kind="full", export_opt_out=_OMIT)
    ex = E.Exporter(repo, src, E.Settings(repository=repo.path, configured=True),
                    room=room, cut_ledger_path=tmp_path / "cuts.jsonl", log=lambda *_: None)
    with pytest.raises(E.ExportFailed) as exc_info:
        ex.exportable_units()
    assert exc_info.value.code == "export_opt_out_not_recorded"

    # Strict single-shape validation: bool (True/False), out-of-range ints, and strings are ALL rejected
    for bad_value in (True, False, 2, -1, "1", "0"):
        bad_room = FakeRoom()
        bad_room.add_program("BAD001", kind="full", export_opt_out=bad_value)
        bad_ex = E.Exporter(repo, src, E.Settings(repository=repo.path, configured=True),
                            room=bad_room, cut_ledger_path=tmp_path / "cuts.jsonl", log=lambda *_: None)
        with pytest.raises(E.ExportFailed) as bad_exc:
            bad_ex.exportable_units()
        assert bad_exc.value.code == "export_opt_out_invalid", f"expected invalid for {bad_value!r}"

    # Real in-memory Store + Room: NULL (C7/birth) and 0 are exportable; 1 is excluded from exportable_units
    # and skipped by prepare_unit, while ALL three remain in root_boundaries().
    from engine.prog import cards as prog_cards
    from engine.state import schema as state_schema

    store = Store.memory()
    try:
        state_schema.ensure(store)
        prog_cards.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle) VALUES (?, ?, ?, ?)",
                ("[ap:NULL01]", "full", "Birth Null", "open"),
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, export_opt_out) VALUES (?, ?, ?, ?, ?)",
                ("[ap:ZERO01]", "full", "Explicit Zero", "open", 0),
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, export_opt_out) VALUES (?, ?, ?, ?, ?)",
                ("[ap:ONE001]", "full", "Opted Out", "open", 1),
            )
        real_ex = E.Exporter(repo, src, E.Settings(repository=repo.path, configured=True),
                             room=Room.over(store), cut_ledger_path=tmp_path / "cuts.jsonl", log=lambda *_: None)
        assert [u.core for u in real_ex.exportable_units()] == ["NULL01", "ZERO01"]
        assert real_ex.root_boundaries().program_cores == frozenset({"NULL01", "ZERO01", "ONE001"})
        skipped = asyncio.run(real_ex.prepare_unit(E.Unit("program", _uid(3), "ONE001"), reason="opt-out check"))
        assert skipped.skipped == "export_opt_out"
        kept_null = asyncio.run(real_ex.prepare_unit(E.Unit("program", _uid(1), "NULL01"), reason="null check"))
        assert kept_null.skipped is None and kept_null.root is not None
        kept_zero = asyncio.run(real_ex.prepare_unit(E.Unit("program", _uid(2), "ZERO01"), reason="zero check"))
        assert kept_zero.skipped is None and kept_zero.root is not None
    finally:
        store.close()


def test_real_room_pagination_walks_past_first_100_programs_and_marks(tmp_path):
    """Real Room.programs() and Room.marks() paginate past 100 rows via has_more/next_cursor."""
    from engine.mark import schema as mark_schema
    from engine.state import schema as state_schema

    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    src = FakeSource()
    store = Store.memory()
    try:
        state_schema.ensure(store)
        mark_schema.ensure(store)
        with store.write("state") as tx:
            for i in range(105):
                core = f"PG{i:04d}"
                opt = 1 if i == 104 else (None if i == 103 else 0)
                tx.execute(
                    "INSERT INTO programs (id, kind, title, lifecycle, export_opt_out) VALUES (?, ?, ?, ?, ?)",
                    (f"[ap:{core}]", "full", f"Program {i}", "open", opt),
                )
        with store.write("mark") as tx:
            tx.execute(
                "INSERT OR REPLACE INTO mark_meta (key, value, updated_at) VALUES ('migrated_at', '1', ?)",
                (T0,),
            )
            for i in range(105):
                core = f"PG{i:04d}"
                tx.execute(
                    "INSERT INTO mark_marks (subject, kind, value, meta_json, set_at) VALUES (?, 'star', '', '{}', ?)",
                    (f"program:[ap:{core}]", T0 + i),
                )
        room = Room.over(store)
        ex = E.Exporter(repo, src, E.Settings(repository=repo.path, configured=True),
                        room=room, cut_ledger_path=tmp_path / "cuts.jsonl", log=lambda *_: None)
        exportable = [u.core for u in ex.exportable_units()]
        assert len(exportable) == 104
        assert "PG0103" in exportable and "PG0104" not in exportable
        boundaries = ex.root_boundaries().program_cores
        assert len(boundaries) == 105 and "PG0104" in boundaries

        stars = E._room_marked_program_cores(room, "star")
        assert len(stars) == 105 and "PG0000" in stars and "PG0104" in stars
    finally:
        store.close()


def test_unrecorded_program_kind_skips_and_names_current_kind_declaration(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    src = FakeSource()
    src.add(_uid(0), "Root")
    src.add(_uid(1), "[ap:UNK001] PROGRAM · Unrecorded Kind", parent=_uid(0))
    room = FakeRoom()
    room.add_program("UNK001", kind=None, export_opt_out=0)
    logs: list[str] = []
    ex = E.Exporter(repo, src, E.Settings(repository=repo.path, configured=True),
                    room=room, cut_ledger_path=tmp_path / "cuts.jsonl", log=logs.append)

    out = asyncio.run(ex.export_unit(E.Unit("program", _uid(1), "UNK001"), reason="test"))
    assert out.error is None and out.commits == 0
    assert out.skipped is not None
    assert "[ap:UNK001]" in out.skipped
    declaration = "oc.sh room program-meta set [ap:UNK001] --kind quick|full"
    assert declaration in out.skipped
    assert any(declaration in line for line in logs)
    assert "declare-kind" not in out.skipped
    assert all("declare-kind" not in line for line in logs)


def test_fail_closed_absence_removal_protects_frozen_archived_completed_and_failed_reads(tmp_path, monkeypatch):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    src = FakeSource()
    src.add(_uid(0), "Root")
    src.add(_uid(1), "[ap:PROG01] PROGRAM · Removals", parent=_uid(0))
    src.add(_uid(2), "[ap:LIVE01] Unfrozen page", parent=_uid(1), note="temporary", created=T0 + 60)
    src.add(_uid(3), "[ap:FROZ01] Frozen page #frozen", parent=_uid(1), note="keep frozen", created=T0 + 120)
    src.add(_uid(4), "[ap:ARCH01] Archived page", parent=_uid(1), note="keep archived", created=T0 + 180)
    src.add(_uid(5), "[ap:COMP01] Completed later", parent=_uid(1), note="will complete", created=T0 + 240)

    room = FakeRoom()
    room.add_program("PROG01", kind="full", export_opt_out=0)
    ex = E.Exporter(repo, src, E.Settings(repository=repo.path, cap=10, configured=True),
                    room=room, cut_ledger_path=tmp_path / "cuts.jsonl", log=lambda *_: None)

    first = asyncio.run(ex.export_unit(E.Unit("program", _uid(1), "PROG01"), reason="seed"))
    assert first.error is None and first.commits == 1
    # Mark ARCH01 archived_to in unit manifest (simulating an archive cut)
    um = M.load_unit_manifest(repo, first.folder)
    for rec in um["records"]:
        if rec["ap_id"] == "[ap:ARCH01]":
            rec["archived_to"] = "prog-PROG01-cut.json"
    with repo.bulk():
        M.atomic_write_manifest(repo, f"{first.folder}/manifest.json", um)
        repo.add([f"{first.folder}/manifest.json"])
        repo.commit("mark ARCH01 archived\n")

    # Delete LIVE01, FROZ01, ARCH01 from Workflowy; mark COMP01 completed (still in Source.records!).
    del src.nodes[_uid(2)]
    del src.nodes[_uid(3)]
    del src.nodes[_uid(4)]
    src.nodes[_uid(5)]["completed"] = True

    # Failed read/render aborts prepare_unit before apply_unit -> ZERO files removed!
    real_render = src.render

    async def boom_render(node_id, *, alone=False):
        raise E.ExportFailed("daemon glitch", code="temporarily_unavailable")

    monkeypatch.setattr(src, "render", boom_render)
    failed = asyncio.run(ex.export_unit(E.Unit("program", _uid(1), "PROG01"), reason="failed read"))
    assert failed.error is not None and failed.commits == 0
    files_after_fail = repo.ls_files(first.folder)
    assert any("LIVE01" in f for f in files_after_fail)
    assert any("FROZ01" in f for f in files_after_fail)
    assert any("ARCH01" in f for f in files_after_fail)
    assert any("COMP01" in f for f in files_after_fail)

    # Error-free complete read removes ONLY unfrozen, non-archived absent LIVE01
    monkeypatch.setattr(src, "render", real_render)
    ok = asyncio.run(ex.export_unit(E.Unit("program", _uid(1), "PROG01"), reason="clean sync"))
    assert ok.error is None and ok.commits == 1
    files_after_ok = repo.ls_files(first.folder)
    assert not any("LIVE01" in f for f in files_after_ok)
    assert any("FROZ01" in f for f in files_after_ok)
    assert any("ARCH01" in f for f in files_after_ok)
    assert any("COMP01" in f for f in files_after_ok)


def test_starred_md_reads_room_marks_and_cut_ledger_errors_propagate_loudly(tmp_path):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    src = FakeSource()
    src.add(_uid(0), "Root")
    src.add(_uid(1), "[ap:STAR01] PROGRAM · Starred One", parent=_uid(0))
    room = FakeRoom(stars={"STAR01"}, pins={"STAR01"})
    room.add_program("STAR01", kind="full", export_opt_out=0)
    bad_ledger = tmp_path / "cuts.jsonl"
    bad_ledger.write_text("{corrupt json line\n", encoding="utf-8")

    ex = E.Exporter(repo, src, E.Settings(repository=repo.path, configured=True),
                    room=room, cut_ledger_path=bad_ledger, log=lambda *_: None)
    assert asyncio.run(ex.export_unit(E.Unit("program", _uid(1), "STAR01"), reason="seed")).error is None

    star_out = ex.write_starred()
    assert star_out.error is None and star_out.commits == 1
    starred_md = (repo.path / "STARRED.md").read_text(encoding="utf-8")
    assert "★📌" in starred_md and "STAR01" in starred_md

    # Malformed cut ledger raises loudly in units_for (never swallowed into {})
    with pytest.raises(A.LedgerMalformedError):
        asyncio.run(ex.units_for(_uid(0)))


def test_cmd_run_sends_act2_failure_notice_on_error(tmp_path, monkeypatch):
    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    settings_file = tmp_path / "export.json"
    status_file = tmp_path / "status.json"
    E.save_settings(E.Settings(repository=repo.path, configured=True), settings_file)

    notices: list[dict] = []

    def fake_send(**kwargs):
        notices.append(kwargs)
        return ({"id": 1}, True)

    async def failing_with_source(repo_arg, settings_arg, body, **_kw):
        return [E.Outcome(unit="PROG01", error="ExportFailed: daemon down")]

    monkeypatch.setattr(E, "with_source", failing_with_source)
    rc = E.cmd_run(
        SimpleNamespace(sweep=False),
        settings_file=settings_file,
        status_file=status_file,
        memory_state_dir=tmp_path / "mem",
        send_notice=fake_send,
    )
    assert rc == 1
    assert len(notices) == 1
    assert notices[0]["kind"] == "notice"
    assert notices[0]["to"] == "role:inbox"
    assert notices[0]["attested_actor"] is True
    assert notices[0]["act"] == "notice"
    assert notices[0]["key"].startswith(E.EXPORT_FAIL_PREFIX)
    st = json.loads(status_file.read_text(encoding="utf-8"))
    assert st["outcome"] == "error" and st["ok"] is False and "daemon down" in st["error"]


def test_conftest_private_export_settings_redirects_defaults_under_tmp_path(tmp_path):
    """Proof for conftest _private_export_settings: no settings_file= resolves under tmp_path, never ~/.config."""
    live_default = Path.home() / ".config" / "opencode-companion" / "export.json"
    live_status = Path.home() / ".local" / "state" / "opencode-companion" / "export" / "status.json"
    sp = E.settings_path()
    stp = E.export_status_path()
    assert sp != live_default and sp.is_relative_to(tmp_path)
    assert stp != live_status and stp.is_relative_to(tmp_path)
    assert sp == tmp_path / "no-export" / "export.json"
    assert stp == tmp_path / "no-export" / "status.json"
    assert E.load_settings().configured is False
    assert asyncio.run(E.checkpoint(None, "[ap:PROG01]", reason="no export configured")) is None
