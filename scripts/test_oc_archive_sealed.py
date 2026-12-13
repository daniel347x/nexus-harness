"""Fixtures for the daily sealed heads path: no live runtimes, Workflowy or Library."""
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
import asyncio
import json
from pathlib import Path, PureWindowsPath
import time
from types import SimpleNamespace

import pytest

import oc_archive_daily as daily
import oc_archive_sealed as archive
import oc_dev_artifacts
from oc_dev_artifacts import cleanup_program
from test_oc_seal import root_note


CORE, JOB, SEAL, DOCK = "PRG001", "JOB001", "SEAL01", "DOCK00"
ROOT = "[ap:PRG001]"


def node(ident, name, parent=None, note="", *, modified=None):
    return {"id": ident, "name": name, "parent_id": parent, "note": note,
            "modifiedAt": modified if modified is not None else int(time.time()) - 3 * 86400}


def sealed_entry(core):
    return {"core": core, "sealed_at": 80, "at": 80, "seal": f"[ap:{SEAL}]", "outcome": "completed"}


class Workflowy:
    def __init__(self, folder):
        self.folder = folder
        self.nodes, self.entries, self.cards, self.stars, self.keeps = {}, {}, {}, {}, set()
        self.calls, self.locks, self.quiet_checks, self.registry_checks, self.archives = [], set(), [], [], []
        self.after_export = lambda: None
        self.refresh = {"success": True}
        self.short = self.unverified = self.unconfirmed_delete = False
        self.pending = []

    def resolve(self, handle):
        return handle if handle in self.nodes else next(
            (key for key, n in self.nodes.items() if n["name"].startswith(handle + " ")), handle)

    def tree(self, root):
        frontier, rows = [root], []
        while frontier:
            key = frontier.pop()
            if key in self.nodes:
                rows.append(deepcopy(self.nodes[key]))
                frontier.extend(n for n, r in self.nodes.items() if r["parent_id"] == key)
        return rows

    async def read_note(self, handle):
        row = self.nodes[self.resolve(handle)]
        return row["name"], row["note"]

    async def read_note_text(self, handle):
        name, note = await self.read_note(handle)
        return f"[name: not editable] {name}\n{note}"

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if verb == "scry":
            key = self.resolve(params["root_handle"])
            if key in self.nodes:
                children = [row for row in self.nodes.values() if row["parent_id"] == key and params["depth"] == 1]
                if params.get("output_file"):
                    Path(params["output_file"]).write_text(json.dumps({
                        "export_root_id": key, "export_root_children_status": "complete", "nodes": children}))
                    return json.dumps({"success": True, "mode": "file", "node_count": len(children) + 1})
                return json.dumps({"success": True, "root": self.nodes[key], "children": children})
            return json.dumps({"success": False, "error": {"message": "did not resolve"}})
        if verb == "read":
            assert params["as_raw_node"] is False
            return json.dumps(self.nodes[self.resolve(params["node_handle"])])
        if verb == "point.capture":
            assert CORE in self.locks
            root = self.resolve(params["parent_handle"])
            assert root == "root"
            self.nodes["seal"] = node("seal", f"[ap:{SEAL}] " + params["name"], root, params["content"])
            return json.dumps({"success": True, "ap_id": f"[ap:{SEAL}]"})
        if verb == "edit":
            root = self.nodes[self.resolve(params["node_handle"])]
            root["note"] = root["note"].replace(params["note_search"], params["note_replace"], 1)
            return '{"success":true}'
        if verb == "export":
            key = self.resolve(params["node_handle"])
            rows = self.tree(key)
            if "output_file" not in params:
                return json.dumps({"archive": {"name": params.get("archive_name")}, "nodes": rows})
            target = PureWindowsPath(params["output_file"])
            parts = target.parts[target.parts.index("workflowy") + 1:]
            path = self.folder.joinpath(*parts)
            if key == "root":
                assert CORE in self.locks
                if self.short:
                    rows = rows[:1]
            path.write_text(json.dumps({"archive": {"name": params.get("archive_name")}, "nodes": rows}),
                            encoding="utf-8")
            return json.dumps({"success": True, "verified": not self.unverified, "node_id": key,
                               "node_count": len(rows), "bytes_written": path.stat().st_size, "nodes_sha256": "hash"})
        if verb == "cache.refresh":
            assert CORE in self.locks
            self.after_export()
            return json.dumps(self.refresh)
        if verb == "delete":
            key = params["node_handle"]
            if key == "root":
                assert CORE in self.locks
                assert list(self.folder.glob("program-*.json"))
                if self.unconfirmed_delete:
                    return '{"success":false,"error":"reply not confirmed"}'
            for row in self.tree(key):
                del self.nodes[row["id"]]
            return json.dumps({"success": True, "operation": "node.delete", "changed": True,
                               "warnings": [], "detail": {"success": True, "deleted_id": key}})
        if verb == "archives.list":
            return "\n".join(f"{f.name} · active" for f in self.folder.glob("*.json"))
        raise AssertionError((family, verb))


def room_now(wf):
    """A real Room over this fake daemon as it is NOW: the unsealed inventory carries the fixture's program (the set a
    known_cores patch used to name), the seal ledger is its seal index, and a fresh program read answers for every
    AP-cored node the daemon holds."""
    from engine.meta import Meta
    from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
    from engine.room import Room
    from fixtures.w1_fixtures import T0, make_meta_store
    records = MemoryRecords()
    for ident, row in wf.nodes.items():
        core = archive.core_of(row)
        if not core:
            continue
        records.roots[f"[ap:{core}]"] = {
            "id": ident, "name": row["name"], "note": row["note"], "registry": [],
            "children": [dict(child) for child in wf.nodes.values() if child["parent_id"] == ident]}
    records.seals = {f"[ap:{core}]": entry for core, entry in archive.ledger.read().items()}
    store = make_meta_store(programs=[{"handle": f"[ap:{CORE}]", "kind": "quick", "status": "running",
                                       "records": {}}])
    from engine.mark import MarkStore, schema as mark_schema
    mark_schema.ensure(store)
    marks = MarkStore(store, clock=lambda: T0)
    marks.mark_migrated_for_test(ts=T0)
    for subject in sorted(wf.keeps):   # a Keep mark rides on the star it was set from
        marks.set_mark(subject, "star")
        marks.set_mark(subject, "keep")
    meta = Meta(store, None, feeds={"records": records, "claude": MemoryClaude(),
                                    "opencode": MemoryOpenCode(), "journal": MemoryJournal()},
                clock=lambda: T0)
    return Room.over(store, meta=meta, clock=lambda: T0)


@contextmanager
def opened_room(wf):
    """oc_meta.open_room over this fake daemon, so the batch's Keep marks come from Room."""
    yield room_now(wf)


def room_down(monkeypatch):
    """Program Core cannot answer: Room refuses to open, the conftest fence's fail-closed witness made explicit."""
    from engine.room import Room

    def refuse(cls):
        raise RuntimeError('the fixture Room could not answer')
    monkeypatch.setattr(Room, "open", classmethod(refuse))


@pytest.fixture
def wf(tmp_path, monkeypatch):
    folder = tmp_path / "workflowy"
    folder.mkdir()
    wf = Workflowy(folder)
    monkeypatch.setattr(archive.cut.oc_history_settings, "load",
                        lambda: SimpleNamespace(library_dir=str(tmp_path), seals_dock=DOCK, seal_board=None))
    monkeypatch.setattr(archive.cut, "workflowy_folder", lambda: PureWindowsPath("E:/library/workflowy"))
    monkeypatch.setattr(archive.cut, "ledger_read", lambda: wf.pending)
    monkeypatch.setattr(archive.cut, "ledger_append", wf.pending.append)
    monkeypatch.setattr(archive.ledger, "read", lambda: {k: v for k, v in wf.entries.items()
                                                         if v.get("state") != "reopened"})
    monkeypatch.setattr(archive.ledger, "latest", lambda: wf.entries.copy())
    monkeypatch.setattr(archive.ledger, "append", lambda core, *args, **kwargs:
                        wf.entries.update({core: sealed_entry(core)}))

    def open_prog_records(store):
        """The real seal route writes its index through ProgRecords.seal in the engine store (W4-B); this fixture's
        ledger is the entries dict above, so that write lands there and the batch's post-seal ledger.read sees it."""
        class _LedgerSeal:
            def seal(self, program, **kwargs):
                core = program[len("[ap:"):-1] if program.startswith("[ap:") else str(program)
                wf.entries[core] = sealed_entry(core)
        return _LedgerSeal()
    monkeypatch.setattr(archive.seal, "_open_prog_records", open_prog_records)
    from engine.room import Room
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: room_now(wf)))

    async def sealed_now(core, note, read_note):
        """The seal lifecycle from this fixture's ledger, the index the old reader consulted (Room reads it live
        now; no test here may reach the live store or Workflowy)."""
        entry = wf.entries.get(core)
        if entry and entry.get("state") != "reopened":
            return "sealed", f"sealed {entry.get('sealed_at')} ({entry.get('seal')})"
        return "open", "the seal index holds no seal"
    monkeypatch.setattr(archive.status, "sealed_now", sealed_now)
    monkeypatch.setattr(archive, "carry_dir", lambda: tmp_path / "carry")   # never the live carry receipts
    monkeypatch.setenv("OC_ARCHIVE_CUT_SCRY_DIR", str(tmp_path / "scry"))
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(tmp_path / "keystones"))
    (tmp_path / "keystones").mkdir()
    import oc_meta
    monkeypatch.setattr(oc_meta, "open_room", lambda *a, **kw: opened_room(wf))
    monkeypatch.setattr(archive.ProgramCards, "__init__", lambda *a, **k: None)
    monkeypatch.setattr(archive.ProgramCards, "all", lambda self, cores: {k: wf.cards[k] for k in cores if k in wf.cards})
    monkeypatch.setattr(archive.ProgramCards, "load", lambda self, core: wf.cards.get(core))

    @asynccontextmanager
    async def lock(core):
        assert core not in wf.locks
        wf.locks.add(core)
        try:
            yield
        finally:
            wf.locks.remove(core)

    async def registry(_wf, program):
        wf.registry_checks.append(program)
        return [{"number": 1}, {"number": 2, "state": "closed"}]

    async def no_work(*args, **kw):
        pass

    def quiescence(rows, handle):
        assert [r["number"] for r in rows] == [1, 2]
        wf.quiet_checks.append(handle)
        return True, [], []

    monkeypatch.setattr(archive.seal, "program_lock", lock)
    monkeypatch.setattr(archive.seal, "registry_history", registry)
    monkeypatch.setattr(archive.seal, "quiescence", quiescence)
    monkeypatch.setattr(archive.seal, "archive_registry", no_work)
    monkeypatch.setattr(archive.seal, "start_archive_child", wf.archives.append)
    monkeypatch.setattr(archive.seal, "clear_star", lambda *a: pytest.fail("star must stay untouched"))
    monkeypatch.setattr(oc_dev_artifacts, "cleanup_program", no_work)
    wf.nodes.update(root=node("root", f"{ROOT} Quick program #prog-root", "session", root_note()),
                    job=node("job", f"[ap:{JOB}] Job", "root", "Result bytes"))
    return wf


def run(wf, *, apply=True, sealed_only=True, limit=None, program=None):
    args = SimpleNamespace(apply=apply, sealed_only=sealed_only, limit=limit, program=program, export_only=False)
    return asyncio.run(archive.archive_batch(wf, args, daily.export_pending))


def install_seal(wf):
    wf.entries[CORE] = sealed_entry(CORE)
    wf.nodes["root"]["note"] = root_note(seal=f"[ap:{SEAL}]")
    wf.nodes["seal"] = node("seal", f"[ap:{SEAL}] Program Seal", "root",
                            f"```yaml\nprogram_seal:\n  program: \"{ROOT}\"\n  state: sealed\n```\n")


def ops(wf):
    return [verb for _, verb, _ in wf.calls]


def test_sealed_and_unsealed_full_roots_with_pending_piece_share_one_refresh(wf):
    install_seal(wf)
    wf.nodes["root"]["note"] = root_note(seal=f"[ap:{SEAL}]", quick=None)
    wf.nodes["open"] = node("open", "[ap:OPEN00] Live full program #prog-root", "session", root_note(quick=None))
    wf.nodes["piece"] = node("piece", "Earlier record", "session")
    wf.pending.append({"event": "cut", "dock": "piece", "program": ROOT, "name": "Earlier record",
                       "nodes": 0, "moved": 1, "bytes": 40, "file": "E:\\library\\workflowy\\piece.json"})
    report = run(wf, sealed_only=False)
    assert ops(wf).count("cache.refresh") == ops(wf).count("archives.list") == 1
    assert [p["node_handle"] for _, v, p in wf.calls if v == "delete"] == ["piece", "root"]
    assert "open" in wf.nodes
    assert report["sealed_programs"][0]["outcome"] == report["archives"][0]["outcome"] == "archived"
    assert wf.quiet_checks == [ROOT] and wf.registry_checks == [ROOT] and wf.locks == set()


def test_quiet_reads_the_registry_by_program_handle_never_the_root_note(wf):
    """W4-B regression: registry_history reads Room.tenures by a program handle, so quiet() must pass
    program_handle(core) even when the root's note is the multi-line quick-program text it still receives."""
    note = root_note()
    assert "\n" in note and note != ROOT          # the note a caller holds, never a handle
    asyncio.run(archive.quiet(wf, CORE, note))
    assert wf.registry_checks == [ROOT] and wf.quiet_checks == [ROOT]


def test_dry_run_previews_existing_seal_without_archive_file_or_refresh(wf):
    install_seal(wf)
    report = run(wf, apply=False)
    assert report["sealed_programs"][0]["outcome"] == "would_archive"
    assert report["sealed_programs"][0]["nodes"] == 3
    assert "cache.refresh" not in ops(wf) and "delete" not in ops(wf)
    assert list(wf.folder.iterdir()) == []


@pytest.mark.parametrize("name,ident", [
    ("[ap:LIVE00] Nested live program #prog-root", "nested"),
    ("Manager-Session-320 #wfy-ns--local", "manager"),
    ("🔒 Seals of archived programs", DOCK),
])
def test_nested_live_program_or_protected_dock_does_not_export(wf, name, ident):
    install_seal(wf)
    wf.nodes[ident] = node(ident, name, "job")
    row, = run(wf)["sealed_programs"]
    assert row["outcome"] == "held"
    assert "Nested live program" in row["why"] or "protected Dock" in row["why"]
    assert not any("output_file" in p for _, _, p in wf.calls)
    assert "delete" not in ops(wf)


@pytest.mark.parametrize("short,verified", [(True, True), (False, False)])
def test_short_or_unverified_export_never_installs_or_deletes(wf, short, verified):
    install_seal(wf)
    wf.short, wf.unverified = short, not verified
    row, = run(wf)["sealed_programs"]
    assert row["outcome"] == "held"
    assert "delete" not in ops(wf) and list(wf.folder.iterdir()) == []


@pytest.mark.parametrize("change", ["clock", "note", "child"])
def test_intervening_edit_holds_and_removes_only_its_export(wf, change):
    install_seal(wf)
    existing = wf.folder / "older.json"
    existing.write_text("older archive")

    def edit():
        assert list(wf.folder.glob("program-*.json")) and CORE in wf.locks
        if change == "clock":
            wf.nodes["job"]["modifiedAt"] += 1
        elif change == "note":
            wf.nodes["job"]["note"] += " changed in the same second"
        else:
            wf.nodes["new"] = node("new", "A new child", "job")

    wf.after_export = edit
    row, = run(wf)["sealed_programs"]
    assert row["outcome"] == "held" and "differs" in row["why"]
    assert "delete" not in ops(wf) and list(wf.folder.iterdir()) == [existing]


def test_refresh_drops_nonsemantic_cache_patch_aliases_without_holding_the_root(wf):
    install_seal(wf)
    wf.nodes["job"].update(nm=wf.nodes["job"]["name"], no=wf.nodes["job"]["note"],
                           cp=False, ch=None, completed_flag=None, completedAt=None, parentId="root")

    def replace_patch():
        for key in ("nm", "no", "cp", "ch", "completed_flag", "completedAt", "parentId"):
            wf.nodes["job"].pop(key)
        wf.nodes["job"]["completed"] = False

    wf.after_export = replace_patch
    row, = run(wf)["sealed_programs"]
    assert row["outcome"] == "archived"


@pytest.mark.parametrize("refresh", [{"success": False, "error": "unavailable"},
                                     {"success": True, "deduplicated": True}])
def test_no_delete_without_a_post_export_refresh(wf, refresh):
    install_seal(wf)
    wf.refresh = refresh
    row, = run(wf)["sealed_programs"]
    assert row["outcome"] == "held" and "refresh" in row["why"]
    assert ops(wf).count("cache.refresh") == 1 and "delete" not in ops(wf)
    assert list(wf.folder.iterdir()) == [] and wf.locks == set()


def test_uncertain_delete_keeps_verified_file_and_the_next_attempt_never_reuses_it(wf):
    install_seal(wf)
    wf.unconfirmed_delete = True
    row, = run(wf)["sealed_programs"]
    assert row["outcome"] == "exported_not_deleted"
    prior, = wf.folder.glob("program-*.json")
    before = prior.read_bytes()
    wf.unconfirmed_delete = False
    row, = run(wf)["sealed_programs"]
    assert row["outcome"] == "archived" and prior.read_bytes() == before
    assert len(list(wf.folder.glob("program-*.json"))) == 2


def test_destination_created_after_staging_is_not_overwritten_or_removed(wf, monkeypatch):
    install_seal(wf)
    link = archive.os.link

    def collide(source, target):
        target.write_text("Somebody else's file")
        link(source, target)

    monkeypatch.setattr(archive.os, "link", collide)
    row, = run(wf)["sealed_programs"]
    assert row["outcome"] == "export_failed" and "delete" not in ops(wf)
    prior, = wf.folder.iterdir()
    assert prior.read_text() == "Somebody else's file"


def test_reopened_seal_note_vetoes_an_older_index_line(wf):
    install_seal(wf)
    wf.nodes["seal"]["note"] = wf.nodes["seal"]["note"].replace("state: sealed", "state: reopened")
    row, = run(wf)["sealed_programs"]
    assert row["outcome"] == "held" and "says reopened" in row["why"]
    assert "cache.refresh" not in ops(wf) and list(wf.folder.iterdir()) == []


def test_done_two_days_seals_via_real_seal_route_then_archives_without_clearing_star(wf):
    wf.nodes["root"]["modifiedAt"] = int(time.time()) - 2 * 86400
    wf.cards[CORE] = {"result": {"state": "done", "text": "Landed"}, "owed": {"items": ["Dan: try it."]}}
    wf.stars[f"program:{CORE}"] = {"pinned_at": 1}
    report = run(wf, limit=1)
    row, = report["quick_seals"]
    assert row["outcome"] == "sealed" and row["seal_outcome"] == "stopped"
    assert wf.archives == [CORE] and wf.stars == {f"program:{CORE}": {"pinned_at": 1}}
    assert report["sealed_programs"][0]["outcome"] == "archived"
    assert ops(wf).count("cache.refresh") == ops(wf).count("archives.list") == 1
    path, = wf.folder.glob("program-*.json")
    seal_note = next(r["note"] for r in json.loads(path.read_bytes())["nodes"] if r["id"] == "seal")
    assert "human_present: false" in seal_note and archive.AUTHORITY in seal_note
    assert "daily archive sealed" in seal_note and "Dan: try it." in seal_note


def test_daily_seal_reports_kept_and_handed_on_roots_without_deleting_them(wf, tmp_path, monkeypatch):
    monkeypatch.setattr(oc_dev_artifacts, "cleanup_program", cleanup_program)
    roots = [tmp_path / name for name in ("missing", "empty", "unreadable", "handed", "keep")]
    for root in roots:
        root.mkdir()
        (root / "receipt.txt").write_text("Evidence still needed.")
    wf.nodes["artifacts"] = node("artifacts", oc_dev_artifacts.LIST_NAME, "root", "\n".join([
        f"{roots[0]} · receipt",
        f"{roots[1]} · receipt · ",
        f"{roots[2]} · receipt · after seal",
        f"{roots[3]} · receipt · handed on to [ap:OTHER1]",
        f"{roots[4]} · receipt · keep",
    ]))
    wf.cards[CORE] = {"result": {"state": "done", "text": "Landed"}, "owed": {"items": []}}
    report = run(wf, limit=1)
    row, = report["quick_seals"]
    assert row["outcome"] == "sealed"
    reply = row["seal_reply"]
    paths = reply["development_artifacts"]["paths"]
    assert reply["development_artifacts"]["status"] == "accounted"
    assert [path["status"] for path in paths] == ["kept", "kept", "kept", "handed_on", "kept"]
    assert all((root / "receipt.txt").exists() for root in roots)
    assert paths[2]["detail"] == "release not readable: after seal"
    assert any(f"{roots[3]} · handed on" in line for line in reply["notes"])
    path, = wf.folder.glob("program-*.json")
    seal_note = next(r["note"] for r in json.loads(path.read_bytes())["nodes"] if r["id"] == "seal")
    assert f"`{roots[0]}` · kept · release not readable:" in seal_note
    assert f"`{roots[3]}` · handed on" in seal_note


def test_one_day_old_and_kept_quick_programs_are_not_sealed(wf):
    wf.nodes["root"]["modifiedAt"] = int(time.time()) - 86400
    row, = run(wf)["quick_seals"]
    assert row["outcome"] == "held" and "two days" in row["why"]
    wf.keeps.add(f"program:[ap:{CORE}]")
    row, = run(wf)["quick_seals"]
    assert row["outcome"] == "held" and "Keep" in row["why"]
    assert "point.capture" not in ops(wf) and "cache.refresh" not in ops(wf)


def carry_receipt(wf, name, *moves):
    folder = wf.folder.parent / "carry"
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(json.dumps({"apply": not name.endswith("-dry.json"), "moves": [
        {"id": ident, "label": "x", "bytes": 1, "outcome": outcome, "modified_before": before, "moved_at": moved}
        for ident, outcome, before, moved in moves]}), encoding="utf-8")


def test_a_carry_forward_move_is_not_activity_for_the_two_quiet_days(wf):
    """Workflowy stamps a moved root's modifiedAt: 11-24's carry_forward made three quiet quick programs wait two
    more days. The receipt's pre-move clock is the root's clock; an edit after the move still counts."""
    now = time.time()
    moved = now - 3600                                                   # the carry_forward move, an hour ago
    wf.nodes["root"]["modifiedAt"] = int(moved) + 20                     # Workflowy's stamp of that move
    carry_receipt(wf, "carry-20261124T145219Z-dry.json", ("root", "moved", now - 3 * 86400, moved))
    assert run(wf, apply=False)["quick_seals"][0]["outcome"] == "held"  # a dry run's plan is never a move
    carry_receipt(wf, "carry-20261124T145219Z.json", ("root", "moved", now - 3 * 86400, moved))
    assert run(wf, apply=False)["quick_seals"][0]["outcome"] == "would_seal"
    wf.nodes["root"]["modifiedAt"] = int(now) - 1200                     # an edit 40 minutes after the move
    row, = run(wf, apply=False)["quick_seals"]
    assert row["outcome"] == "held" and row.get("hold_kind") == "age"


def test_moves_chain_back_to_the_last_real_activity_and_a_young_clock_still_holds(wf):
    now = time.time()
    wf.nodes["root"]["modifiedAt"] = int(now) - 10
    carry_receipt(wf, "carry-20261120T100000Z.json", ("root", "moved", now - 5 * 86400, now - 4 * 86400))
    carry_receipt(wf, "carry-20261124T145219Z.json", ("root", "moved", now - 4 * 86400, now - 12),
                  ("other", "gone (no longer live): nothing to move", now - 9 * 86400, None))
    assert run(wf, apply=False)["quick_seals"][0]["outcome"] == "would_seal"
    assert archive.quiet_clock(now, [(now - 60, now - 86400)]) == now - 86400       # within the slack: peeled
    assert archive.quiet_clock(now, [(now - 3600, now - 86400)]) == now             # an edit after it: stands
    carry_receipt(wf, "carry-20261124T145219Z.json", ("root", "moved", now - 86400, now - 12))
    row, = run(wf, apply=False)["quick_seals"]                       # moved a day after its last activity
    assert row["outcome"] == "held" and "two days" in row["why"]


def test_follow_up_needs_the_reference_in_a_decision_before_automatic_seal(wf):
    wf.nodes["followup"] = node("followup", "[ap:FOLLOW] ↪ Follow-up · More work", "job")
    wf.nodes["stray"] = node("stray", "An ordinary mention", "root", "[ap:FOLLOW]")
    row, = run(wf)["quick_seals"]
    assert row["outcome"] == "held" and "follow-up still owed" in row["why"]
    assert "point.capture" not in ops(wf)
    wf.nodes["decision"] = node("decision", "⚖️ DECISION · follow-up · on [ap:FOLLOW] #prog-decision--expand", "root")
    report = run(wf, apply=False)
    assert report["quick_seals"][0]["outcome"] == "would_seal"
    assert report["sealed_programs"][0]["outcome"] == "would_archive"
    assert "cache.refresh" not in ops(wf)


def test_promoted_quick_program_is_never_automatically_sealed(wf):
    wf.nodes["root"]["note"] = "Promoted to the full procedure. INIT [ap:QE4RXD] governs.\n" + root_note()
    report = run(wf)
    assert not report["quick_seals"] and not report["sealed_programs"]
    assert "point.capture" not in ops(wf) and "cache.refresh" not in ops(wf)


@pytest.mark.parametrize("shape", ["missing", "malformed", "minimum legacy", "ordinary", "escaped"])
def test_pick_admit_and_daily_seal_share_the_root_reading_without_repairing_the_fixture(wf, shape):
    original = root_note(escaped=shape == "escaped")
    policy = original[original.index("```yaml\npolicy:"):]
    if shape == "missing":
        note = policy
    elif shape == "malformed":
        note = "```yaml\nprogram_interface: [broken\n```\n" + policy
    elif shape == "minimum legacy":
        note = "```yaml\nprogram_interface: {}\n```\n" + policy
    else:
        note = original
    wf.nodes["root"]["note"] = note
    parsed = archive.status.parse_root(note)
    row, = run(wf, apply=False)["quick_seals"]
    if shape in ("missing", "malformed"):
        assert not parsed["done_quick"] and row["outcome"] == "held"
        assert parsed["quick_error"] == row["why"] and "program_interface" in row["why"]
        assert "read" not in ops(wf)  # refused by pick, before a live admission or seal attempt
        with pytest.raises(archive.Hold, match="program_interface"):
            asyncio.run(archive.quick_evidence(wf, CORE, "root", DOCK, time.time(), {}))
    else:
        assert parsed["done_quick"] and row["outcome"] == "would_seal"
    assert wf.nodes["root"]["note"] == note and "point.capture" not in ops(wf)


def test_a_record_changed_after_pick_is_held_with_its_specific_live_problem(wf):
    original = wf.call

    async def change(family, verb, params):
        if verb == "read":
            wf.nodes["root"]["note"] = wf.nodes["root"]["note"].split("```yaml\npolicy:")[1]
            wf.nodes["root"]["note"] = "```yaml\npolicy:" + wf.nodes["root"]["note"]
        return await original(family, verb, params)
    wf.call = change
    row, = run(wf)["quick_seals"]
    assert row["outcome"] == "held" and "missing program_interface" in row["why"]
    assert row["seal_reply"]["message"] == row["why"]
    assert row["seal_reply"]["refusal"]["message"] == row["why"]
    assert "point.capture" not in ops(wf)


def test_seal_refusal_class_and_text_reach_the_daily_receipt(wf, monkeypatch):
    async def refuse(*args, **kwargs):
        raise archive.seal.Refusal("account", "Account writes are blocked; nothing was written.")
    monkeypatch.setattr(archive.seal, "run_seal", refuse)
    row, = run(wf)["quick_seals"]
    assert row["seal_reply"]["refusal"] == {
        "class": "account", "message": "Account writes are blocked; nothing was written."}
    assert row["why"] == row["seal_reply"]["message"] and "point.capture" not in ops(wf)


def test_carry_forward_keeps_its_policy_view_without_admitting_a_missing_identity_to_seal():
    note = root_note().split("```yaml\npolicy:")[1]
    note = "```yaml\npolicy:" + note
    assert archive.done_quick(note)["job"] == "[ap:JOB001]"
    assert not archive.status.parse_root(note)["done_quick"]


@pytest.mark.parametrize("wrote, refusal", [(False, "transient"), (True, "uncertain")])
def test_unexpected_seal_failure_uses_the_seal_owners_existing_reply_rule(wf, monkeypatch, wrote, refusal):
    async def fail(args, reply, **kwargs):
        if wrote:
            reply.wrote("capture")
        raise OSError("Injected transport failure")
    monkeypatch.setattr(archive.seal, "run_seal", fail)
    row, = run(wf)["quick_seals"]
    assert row["seal_reply"]["refusal"]["class"] == refusal
    assert "Injected transport failure" in row["seal_reply"]["message"]
    assert row["outcome"] == "seal_failed" and "delete" not in ops(wf)


# MasterSpec [ap:NMAS6N] §4.8, rev 2 ruling 4: a sealed head holding a frozen root is deleted only after
# freeze.verify answers equal, naming its verified export; with none it is deleted exactly as before (rule 2).
def frozen_daemon(wf, *, answer="equal", known=True, delete_code=None):
    original = wf.call

    async def call(family, verb, params):
        if verb == "freeze.verify":
            wf.calls.append((family, verb, params))
            if not known:
                return json.dumps({"success": False, "operation": None,
                                   "error": {"code": "unknown_operation", "message": "Unknown node operation"}})
            return json.dumps({"success": True, "results": [{"handle": h, "root": h, "answer": answer}
                                                            for h in params["handles"]]})
        if verb == "delete" and delete_code:
            wf.calls.append((family, verb, params))
            return json.dumps({"success": False, "error": {"code": delete_code, "message": "refused"}})
        return await original(family, verb, params)
    wf.call = call


def test_a_sealed_head_without_a_frozen_root_is_deleted_exactly_as_before(wf):
    install_seal(wf)
    run(wf)
    assert [p for _, v, p in wf.calls if v == "delete"] == [{"node_handle": "root"}]
    assert "freeze.verify" not in ops(wf)


def test_a_sealed_head_holding_a_frozen_root_is_verified_then_deleted_naming_its_export(wf):
    install_seal(wf)
    wf.nodes["job"]["name"] += " #frozen"
    frozen_daemon(wf)
    report = run(wf)
    row = report["sealed_programs"][0]
    assert ops(wf).index("cache.refresh") < ops(wf).index("freeze.verify") < ops(wf).index("delete")
    assert [p for _, v, p in wf.calls if v == "freeze.verify"] == [{"handles": ["job"]}]
    assert [p for _, v, p in wf.calls if v == "delete"] == [{"node_handle": "root", "verified_export": row["file"]}]
    assert row["outcome"] == "archived"


@pytest.mark.parametrize("answer, known", [("changed", True), ("unknown", True), (None, False)])
def test_a_frozen_root_that_does_not_verify_equal_keeps_the_sealed_head(wf, answer, known):
    install_seal(wf)
    wf.nodes["job"]["name"] += " #frozen"
    frozen_daemon(wf, answer=answer, known=known)
    row = run(wf)["sealed_programs"][0]
    assert "delete" not in ops(wf) and "root" in wf.nodes
    assert row["outcome"] == "held" and "nothing deleted" in row["why"]
    assert ("the daemon has no node.freeze.verify yet" in row["why"]) == (not known)
    assert list(wf.folder.glob("program-*.json")) == []  # its own export removed: nothing was deleted


def test_a_daemon_refusing_verified_export_deletes_nothing_and_keeps_the_verified_file(wf):
    install_seal(wf)
    wf.nodes["job"]["name"] += " #frozen"
    frozen_daemon(wf, delete_code="forbidden_parameter")
    row = run(wf)["sealed_programs"][0]
    assert [p.get("verified_export") is not None for _, v, p in wf.calls if v == "delete"] == [True]  # never retried
    assert row["outcome"] == "exported_not_deleted" and "verified_export" in row["why"]
    assert "root" in wf.nodes and len(list(wf.folder.glob("program-*.json"))) == 1


# ------------------------------------------------ U03: Dan's pause in the quick-seal evidence (§6.5, §5.4)


@pytest.fixture(autouse=True)
def typed_store(tmp_path_factory, monkeypatch):
    """Dan's pause authority here is the typed engine store (W6-Engine-Typed): every test runs on an isolated store
    stamped past both cutover gates, so a program with no typed pause row reads 'no pause' — never an unmigrated
    store, which fails closed as a pause in force (oc_seal_status._typed_pause_probe)."""
    engine = tmp_path_factory.mktemp('engine')
    monkeypatch.setenv('OC_ENGINE_DIR', str(engine))
    import engine.prog as prog
    from engine.store import Store
    with Store.open() as store:
        prog.ensure(store)
        owner = prog.ProgRecords(store)
        owner.mark_migrated()
        owner.mark_engine_typed_migrated()


@pytest.fixture
def engine():
    """This test's own handle on the isolated engine store (the typed pause authority pause_hold probes)."""
    from engine.store import Store
    store = Store.open()
    yield store
    store.close()


def seed_typed_pause(store, **kw):
    """Dan's pause as the typed authority: prog_records(kind='pause') on this test's isolated store, past both gates
    (the pattern of test_oc_seal_status's U03 fixtures)."""
    import engine.prog as prog
    from test_engine_meta import PAUSED
    values = {'by': 'Dan', 'via': 'app:desktop', 'paused_at': PAUSED,
              'why': 'coming back to it after the trial', **kw}
    return prog.ProgRecords(store, clock=lambda: PAUSED).set_pause(f'[ap:{CORE}]', **values)


def clear_typed_pause(store):
    """Dan's unpause on the typed row: the record Program Core reads as ended."""
    import engine.prog as prog
    from test_engine_meta import PAUSED
    return prog.ProgRecords(store, clock=lambda: PAUSED + 120).clear_pause(
        f'[ap:{CORE}]', by='Dan', via='app:desktop', unpaused_at=PAUSED + 60)


def core_over(wf, monkeypatch, claude=(), store=None):
    """The real Program Core (Meta) whose records read this fake daemon's root as it is NOW, handed to the daily path
    through oc_meta.open_meta and to program_core's Room.open (the conftest fence refuses the live ones); a caller's
    own store (the isolated engine) keeps the typed pause authority and Program Core on the same bytes."""
    import oc_meta
    from engine.room import Room
    from types import SimpleNamespace
    from test_engine_meta import meta_indexed
    meta = meta_indexed(roots={ROOT: {'name': 'Test program', 'note': wf.nodes['root']['note'], 'registry': []}},
                        claude=list(claude), store=store)

    def root(handle):
        node = wf.nodes.get('root')
        return None if node is None else {'name': node['name'], 'note': node['note'], 'id': 'root-uuid'}
    meta.feeds['records'].root = root
    monkeypatch.setattr(oc_meta, 'open_meta', lambda **_: meta)

    def program(handle, **kwargs):
        return Room.over(meta.store, meta=oc_meta.open_meta()).program(handle, **kwargs)
    monkeypatch.setattr(Room, 'open', classmethod(lambda cls: SimpleNamespace(
        program=program,
        programs=lambda **kw: Room.over(meta.store, meta=meta).programs(**kw),
        marks=lambda **kw: room_now(wf).marks(**kw),
        store=SimpleNamespace(close=lambda: None))))
    return meta


def evidence(wf):
    return asyncio.run(archive.quick_evidence(wf, CORE, 'root', DOCK, time.time(), {}))


def test_u03_quick_evidence_holds_a_paused_done_quick_program_as_a_pause_hold(wf, monkeypatch, engine):
    """§6.5: on an otherwise sealable done quick program (three quiet days, nothing owed), Dan's typed pause in force
    raises PauseHold — an ordinary quiet Hold, never an AgeHold — whose words say 'paused since', carrying since."""
    from test_engine_meta import C1, PAUSED, card
    seed_typed_pause(engine)
    core_over(wf, monkeypatch, store=engine,
              claude=[card(C1, program=ROOT, title=f'{ROOT}-001 · Demo', created=PAUSED - 3600)])
    with pytest.raises(archive.PauseHold) as held:
        evidence(wf)
    assert isinstance(held.value, archive.Hold) and not isinstance(held.value, archive.AgeHold)
    assert held.value.since == PAUSED
    assert str(held.value).startswith('paused since ') and 'not sealed by age' in str(held.value)
    assert "point.capture" not in ops(wf)


@pytest.mark.parametrize('ended', ['unpause', 'resume'])
def test_u03_a_pause_that_ended_leaves_the_program_a_candidate_again(wf, monkeypatch, engine, ended):
    """§6.5: a typed pause ended by the unpause its record holds, or by a resume in a later whole second, no longer
    holds it — while the same typed row in force raises the hold — and quick_evidence returns the live root and its
    records as for an unpaused program."""
    from test_engine_meta import C1, PAUSED, card
    seed_typed_pause(engine)
    meta = core_over(wf, monkeypatch, store=engine,
                     claude=[card(C1, program=ROOT, title=f'{ROOT}-001 · Demo', created=PAUSED - 3600)])
    with pytest.raises(archive.PauseHold):
        evidence(wf)                                                  # in force: held
    if ended == 'unpause':
        clear_typed_pause(engine)                                     # Dan's unpause on the typed row
    else:
        meta.feeds['records'].cards[ROOT] = {'owed': {'items': []}, 'resumed_at': PAUSED + 30}
    live, records = evidence(wf)
    assert live['id'] == 'root' and records['root']['id'] == 'root'


def test_u03_a_typed_pause_program_core_cannot_answer_for_is_counted_in_force(wf, monkeypatch, engine):
    """§5.4's fail-closed rule in quick_evidence: a root whose typed pause row Program Core cannot answer (this test's
    Room is fenced shut; the conftest fence keeps the live Meta shut) raises PauseHold 'paused as far as can be told',
    since None."""
    seed_typed_pause(engine)
    room_down(monkeypatch)
    with pytest.raises(archive.PauseHold) as held:
        evidence(wf)
    assert held.value.since is None
    assert str(held.value).startswith('paused as far as can be told: Program Core could not answer')
    assert 'not sealed by age' in str(held.value)


def test_u03_quick_evidence_never_asks_program_core_without_a_typed_pause_row(wf, monkeypatch, engine):
    """§5.4: no typed pause row, nothing asked: quick_evidence passes its ordinary way and Program Core is never
    reached — while the same program holding a typed row is held instead (the ask that is not reached here)."""
    from engine.room import Room
    asked = []

    def refuse(cls):
        asked.append(True)
        raise RuntimeError('Program Core cannot answer')
    monkeypatch.setattr(Room, 'open', classmethod(refuse))
    live, records = evidence(wf)
    assert asked == []                            # no typed pause row asks nothing
    assert live['id'] == 'root' and records['root']['id'] == 'root'
    seed_typed_pause(engine)
    with pytest.raises(archive.PauseHold):
        evidence(wf)                              # a typed pause row: Program Core is asked and cannot answer
    assert asked == [True]


@pytest.mark.parametrize('apply', [False, True])
def test_u03_archive_batch_reports_a_paused_program_as_held_on_dans_pause(wf, monkeypatch, engine, apply):
    """§6.5, A4: the batch's row for a paused done quick program is held with hold_kind 'paused', paused {since} and the
    summary counts it — on a dry run, and on an apply whose seal route rechecks the pause under its lock (nothing
    sealed, no seal note, no export)."""
    from test_engine_meta import C1, PAUSED, card
    seed_typed_pause(engine)
    core_over(wf, monkeypatch, store=engine,
              claude=[card(C1, program=ROOT, title=f'{ROOT}-001 · Demo', created=PAUSED - 3600)])
    report = run(wf, apply=apply)
    row, = report['quick_seals']
    assert row['outcome'] == 'held' and row['hold_kind'] == 'paused' and row['paused'] == {'since': PAUSED}
    assert str(row['why']).startswith('paused since ') and 'not sealed by age' in row['why']
    assert '1 paused by Dan, not sealed by age · ' in report['sealed_summary']
    assert 'point.capture' not in ops(wf) and list(wf.folder.glob('program-*.json')) == []
    assert not [c for c in wf.calls if c[1] == 'delete']


def test_u03_self_seal_maps_the_seal_owners_pause_refusal_to_a_pause_hold(wf, monkeypatch):
    """§6.5: self_seal's own lock recheck route (seal.run_seal raising seal.Paused) becomes PauseHold with the same
    since, its exact refusal kept on the row's seal_reply and the row held as Dan's pause (never seal_failed)."""
    from test_engine_meta import PAUSED

    async def refuse(args, reply, **kwargs):
        raise archive.seal.Paused(f'{ROOT}: paused since then: not sealed by age; Dan\'s own seal still works. Nothing '
                                  'written.', {'since': PAUSED, 'why': 'paused since then'})
    monkeypatch.setattr(archive.seal, 'run_seal', refuse)
    row, = run(wf)['quick_seals']
    assert row['outcome'] == 'held' and row['hold_kind'] == 'paused' and row['paused'] == {'since': PAUSED}
    assert row['seal_reply']['refusal']['class'] == 'conflict'
    assert "Dan's own seal still works" in row['why'] and row['why'] == row['seal_reply']['message']


def test_the_archive_reads_room_programs_and_never_needs_known_cores(wf):
    """W1-F2 residual: the deleted oc_seal_status.known_cores() is not revived; the batch's open-program inventory is
    Room's paginated read, and a plain daily pass still seals and archives the fixture's done quick root."""
    import oc_seal_status
    assert hasattr(oc_seal_status, 'known_cores') is False
    assert asyncio.run(oc_seal_status.program_cores()) == {CORE}
    report = run(wf)
    assert [row['outcome'] for row in report['quick_seals']] == ['sealed']
    assert report['sealed_programs'][0]['outcome'] == 'archived'


def test_print_rows_writes_typed_owed_items_as_owner_and_text(capsys):
    archive.print_rows([{'outcome': 'sealed', 'seal_outcome': 'stopped', 'title': 'T', 'program': '[ap:X]',
                         'owed': [{'owed_id': 'o1', 'text': 'Reload the App', 'owners': ['manager']}]}])
    out = capsys.readouterr().out
    assert 'Card Owed: Manager: Reload the App' in out and 'owed_id' not in out
