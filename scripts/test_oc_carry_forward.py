"""carry_forward against a fake Workflowy: no live daemon, Library, seat, timer or Seal all."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import json
from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest

import oc_carry_forward as cf
from oc_common import MANAGER_SESSIONS_DOCK
import oc_pins
import oc_view
import program_cards

_REAL_PRIMARY_DOCK = cf.primary_dock

ARCHIVES, SEALS = cf.ARCHIVES_DOCK, "seals-dock"
PRIMARY = "primary"
REAL_LIVE_BLOCKERS = cf.live_blockers          # the env fixture replaces cf.live_blockers; keep the real one


def seed_mark_store(when=0.0):
    """This test's own migrated engine mark store (W5-A): the stars and Keeps carry_forward plans from.
    Fixture admission records migrated_at through the engine's own test hook; production still admits only
    the one-time import."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open() as store:
        schema.ensure(store)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)


@pytest.fixture(autouse=True)
def typed_store(tmp_path_factory, monkeypatch):
    """Dan's pause authority here is the typed engine store (W6-Engine-Typed): every test runs on an isolated store
    stamped past both cutover gates, so a program with no typed pause row reads 'no pause' — never an unmigrated
    store, which fails closed as a pause in force (oc_seal_status._typed_pause_probe)."""
    engine = tmp_path_factory.mktemp("engine")
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine))
    import engine.prog as prog
    from engine.store import Store
    with Store.open() as store:
        prog.ensure(store)
        owner = prog.ProgRecords(store)
        owner.mark_migrated()
        owner.mark_engine_typed_migrated()


def program_note(job=None, quick="done"):
    note = ('```yaml\nprogram_interface:\n  schema_version: 1\n  seed:\n    kind: full\n  seal: null\n  sessions:\n'
            '    - number: 1\n      opencode_session_id: "ses_x"\n      report: null\n```\n')
    if job:
        note += (f'\n```yaml\npolicy:\n  profile: quick\n  job: "{job}"\n\nquick_state:\n  state: {quick}\n'
                 f'  result: "{job}"\n```\n')
    return note


STATE_NOTE = ('```yaml\nconductor_state:\n  version: 3\n  keep_writable:\n    written: "2026-11-20T10:00:00Z"\n'
              '    nodes:\n      - "[ap:TETHER]"\n```\n')
RESIDUE_NOTE = ("# 📌 Residue\n\n## Active\n- **📋 Parked for later [ap:RESPGE]** (Dan asked that it stay active)\n"
                "- **🧵 Older sessions, by their START HERE pages:** 300 [ap:RECORD]\n")
BOARD_NOTE = "## Programs\n- `[ap:DONE01]` PROGRAM · Finished program · DONE, the seal is Dan's\n"


class Workflowy:
    """Nodes by id; node.export writes real files; deleted nodes answer from 'the archive'."""

    def __init__(self, folder):
        self.folder = folder
        self.nodes, self.gone, self.calls, self.docks = {}, {}, [], set()
        self.promote_reply = None
        self.pages = {cf.RESIDUE: ("📌 RESIDUE", RESIDUE_NOTE), "[ap:QHUADA]": ("🎛️ BOARD", BOARD_NOTE)}
        self.on_capture = lambda: None
        self.on_archive_export = lambda: None
        self.unverified = self.lose_archive_export = False
        self.delete_reply = None
        self.refresh = {"success": True}

    def add(self, ident, name, parent, note="", created=1):
        self.nodes[ident] = {"id": ident, "name": name, "note": note, "parent_id": parent, "createdAt": created,
                             "modifiedAt": 100, "completed": False}

    def resolve(self, handle):
        if handle in self.nodes or handle in self.gone:
            return handle
        for store in (self.nodes, self.gone):
            for key, row in store.items():
                if row["name"].startswith(handle + " ") or key.startswith(handle):
                    return key
        return None

    def tree(self, root):
        rows, frontier = [], [root]
        while frontier:
            key = frontier.pop()
            rows.append(deepcopy(self.nodes[key]))
            frontier.extend(k for k, r in self.nodes.items() if r["parent_id"] == key)
        return rows

    async def read_note(self, handle):
        if handle in self.pages:
            return self.pages[handle]
        row = self.nodes[self.resolve(handle)]
        return row["name"], row["note"]

    def ops(self):
        return [verb for _, verb, _ in self.calls]

    async def call(self, family, verb, params):
        self.calls.append((family, verb, deepcopy(params)))
        if verb == "scry":
            key = self.resolve(params["root_handle"])
            if key in self.nodes:
                return json.dumps({"success": True, "root": self.nodes[key]})
            if key in self.gone:
                return json.dumps({"success": True, "root": self.gone[key], "archived": True})
            return json.dumps({"success": False, "error": {"message": "did not resolve"}})
        if verb == "run":
            key = self.resolve(params["root_handle"])
            rows = [{"depth": 0, "uuid": key, "name": self.nodes[key]["name"]}] + [
                {"depth": 1, "uuid": k, "name": r["name"]} for k, r in self.nodes.items() if r["parent_id"] == key]
            return json.dumps({"success": True, "rows": rows})
        if verb == "export":
            key = self.resolve(params["node_handle"])
            target = PureWindowsPath(params["output_file"])
            parts = target.parts[target.parts.index("workflowy") + 1:]
            archive = parts[0].startswith(".carry-export-")
            if archive:
                self.on_archive_export()
            rows = self.tree(key)
            path = self.folder.joinpath(*parts)
            path.write_text(json.dumps({"nodes": rows, "archive": {"name": params.get("archive_name")}}),
                            encoding="utf-8")
            if archive and self.lose_archive_export:
                raise RuntimeError("Workflowy SDK session closed before its reply")   # written, reply lost
            unverified = self.unverified == "all" or (self.unverified and archive)
            return json.dumps({"success": True, "verified": not unverified, "node_id": key,
                               "node_count": len(rows), "bytes_written": path.stat().st_size, "nodes_sha256": "abc"})
        if verb == "point.capture":
            self.add("box", f"[ap:CNTNR1] {params['name']}", self.resolve(params["parent_handle"]), params["content"])
            self.on_capture()
            return json.dumps({"success": True, "ap_id": "[ap:CNTNR1]"})
        if verb == "dock.promote":
            if self.promote_reply:
                return json.dumps(self.promote_reply)
            self.docks.add(self.resolve(params["node_handle"]))
            return json.dumps({"success": True, "operation": "anchor.dock.promote"})
        if verb == "move":
            self.nodes[params["node_handle"]]["parent_id"] = self.resolve(params["parent_handle"])
            return json.dumps({"success": True, "operation": "node.move"})
        if verb == "cache.refresh":
            return json.dumps(self.refresh)
        if verb == "delete":
            if self.delete_reply:
                return json.dumps(self.delete_reply)
            for row in self.tree(params["node_handle"]):
                self.gone[row["id"]] = self.nodes.pop(row["id"])
            return json.dumps({"success": True, "detail": {"success": True, "deleted_id": params["node_handle"]}})
        if verb == "archives.list":
            if (params or {}).get("detail") == "full":
                return json.dumps({"success": True, "files": [
                    {"file": f.name, "state": "active"} for f in sorted(self.folder.glob("*.json"))]})
            return "\n".join(f"{f.name} · active" for f in sorted(self.folder.glob("*.json")))
        raise AssertionError((family, verb))


def card(owed=(), state="done"):
    return {"purpose": {"text": "p"}, "result": {"state": state, "at": 1, "text": "r"},
            "owed": {"items": list(owed), "at": 1}}


def owed(text, *, kind="action", owners=("dan",), state="open"):
    return {"owed_id": "test-owed", "action_kind": kind, "text": text,
            "owners": list(owners), "state": state, "urgency": "batch"}


def room_now(state):
    """A real Room over this fake daemon as it is NOW: Room's inventory carries the fixture's known programs, its
    records read the current nodes and seal index, and a fresh program read answers for every AP-cored node."""
    from engine.meta import Meta
    from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
    from engine.room import Room
    from fixtures.w1_fixtures import T0, make_meta_store
    records = MemoryRecords()
    for ident, row in state.wf.nodes.items():
        core = cf.sealed.core_of(row)
        if not core:
            continue
        records.roots[f"[ap:{core}]"] = {
            "id": ident, "name": row["name"], "note": row["note"], "registry": [],
            "children": [dict(child) for child in state.wf.nodes.values() if child["parent_id"] == ident]}
    records.seals = {f"[ap:{core}]": entry for core, entry in cf.ledger.read().items()}
    records.cards = {f"[ap:{core}]": card for core, card in state.cards.items()}
    store = make_meta_store(programs=[
        {"handle": f"[ap:{core}]", "kind": "quick", "status": "running", "records": {}}
        for core in sorted(state.known)])
    from engine.prog.cards import CardsStore
    from engine.prog.reports import ReportsStore
    cs = CardsStore(store)
    ReportsStore(store)
    with store.write("prog") as tx:
        tx.execute("INSERT OR REPLACE INTO prog_cards_meta VALUES ('migrated_at', ?)", (str(T0),))
    for core, stored_card in state.cards.items():
        program = f"[ap:{core}]"
        cs.upsert_card(program, kind="full", purpose_text="Fixture", updated_at=T0)
        for item in (stored_card.get("owed") or {}).get("items") or []:
            cs.put_owed(program, item["owed_id"], action_kind=item["action_kind"], text=item["text"],
                        owners=item["owners"], state=item["state"], urgency=item["urgency"], now=T0)
    from engine.mark import MarkStore, schema as mark_schema
    mark_schema.ensure(store)
    MarkStore(store, clock=lambda: T0).mark_migrated_for_test(ts=T0)
    meta = Meta(store, None, feeds={"records": records, "claude": MemoryClaude(),
                                    "opencode": MemoryOpenCode(), "journal": MemoryJournal()},
                clock=lambda: T0)
    room = Room.over(store, meta=meta, clock=lambda: T0)
    # W5-A's carry_forward reads its stars and Keeps through Room.marks; those live in the engine FILE store the
    # env fixture migrates (seed_mark_store), while main's inventory patch serves programs from the in-memory Meta
    # store above. One Room.open fake serves both, so every plan sees both sides' inputs.
    from engine.store import Store as EngineStore
    marks_room = Room.over(EngineStore.reader(), meta=meta, clock=lambda: T0)

    class _RoomNow:
        def __init__(self):
            self.store = SimpleNamespace(close=lambda: (room.store.close(), marks_room.store.close()))

        def program(self, *args, **kwargs):
            return room.program(*args, **kwargs)

        def programs(self, *args, **kwargs):
            return room.programs(*args, **kwargs)

        def marks(self, *args, **kwargs):
            return marks_room.marks(*args, **kwargs)

        def owed(self, *args, **kwargs):
            return room.owed(*args, **kwargs)

        def seal_queue(self, *args, **kwargs):
            """The Seal Queue over this fixture's entries: the JSON these tests write (the file the retired
            oc_carry_forward.seal_queue_path used to name), served in Room.seal_queue's answer shape."""
            path = state.tmp / "seal-queue.json"
            rows = json.loads(path.read_text(encoding="utf-8")).get("entries") if path.exists() else []
            active = [row for row in (rows or []) if row.get("state") in ("queued", "running")]
            return {"ok": True, "items": active, "has_more": False, "next_cursor": None}

    return _RoomNow()


@pytest.fixture
def env(tmp_path, monkeypatch):
    folder = tmp_path / "workflowy"
    folder.mkdir()
    wf = Workflowy(folder)
    state = SimpleNamespace(wf=wf, tmp=tmp_path, cards={}, sealed={}, known=set(), pages=[], live={},
                            locks=[], held=set(), outside="2026-11-24")
    settings = SimpleNamespace(library_dir=str(tmp_path), seals_dock=SEALS, seal_board="[ap:QHUADA]",
                               app_marks_dir=str(tmp_path / "marks"), lock_dir=str(tmp_path / "locks"))
    monkeypatch.setattr(cf.cut.oc_history_settings, "load", lambda: settings)
    monkeypatch.setattr(cf.cut, "workflowy_folder", lambda: PureWindowsPath("E:/library/workflowy"))
    monkeypatch.setattr(cf, "receipt_dir", lambda: tmp_path / "carry")
    monkeypatch.setattr(cf, "daily_dir", lambda: tmp_path / "daily")
    monkeypatch.setattr(cf, "slot_state", lambda: {"next_due": "2999-01-01"})
    monkeypatch.setattr(cf, "service_active", lambda: False)
    monkeypatch.setattr(cf, "lock_paths", lambda: [str(tmp_path / "cut.lock")])
    from engine.room import Room
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: room_now(state)))

    monkeypatch.setattr(cf.ledger, "read", lambda: dict(state.sealed))
    monkeypatch.setattr(program_cards, "ProgramCards", lambda: SimpleNamespace(
        all=lambda cores: {c: state.cards[c] for c in cores if c in state.cards}))
    monkeypatch.setattr(oc_pins, "SessionPins", lambda: SimpleNamespace(all=lambda: {}))

    async def primary_dock():
        return "325", PRIMARY, state.pages

    async def outside(_wf, _from):
        return state.outside

    async def live(_wf, core, _note):
        return state.live.get(core, [])

    @asynccontextmanager
    async def lock(core):
        if core in state.held:
            raise cf.seal.Refusal("locked", "Still sealing elsewhere")
        state.locks.append(core)
        yield

    monkeypatch.setattr(cf, "primary_dock", primary_dock)
    monkeypatch.setattr(cf, "outside_checkpoint", outside)
    monkeypatch.setattr(cf, "live_blockers", live)
    monkeypatch.setattr(cf.seal, "program_lock", lock)

    class Client:
        async def __aenter__(self):
            return wf

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(oc_view, "Workflowy", Client)

    add = wf.add
    add(MANAGER_SESSIONS_DOCK, "🛰️ MANAGER SESSIONS", None)
    add(ARCHIVES, "ARCHIVES #wfy-ns--local", MANAGER_SESSIONS_DOCK)
    add(PRIMARY, "Manager-Session-325 #wfy-ns--local", MANAGER_SESSIONS_DOCK)
    add("block", "ARCHIVED Monday", ARCHIVES)
    add("s300", "Manager-Session-300 #wfy-ns--local", "block")
    add("s301", "Manager-Session-301 #wfy-ns--local", "block")
    add("live", "[ap:LIVE01] 🛠️ PROGRAM · Live program #prog-root", "s300", program_note())
    add("livest", "[ap:LIVEST] ⚙️ ConductorState", "live", STATE_NOTE)
    add("done", "[ap:DONE01] Finished program #prog-root", "s300", program_note())
    add("donework", "Finished work", "done", "x" * 5000)
    add("nested", "[ap:NEST01] Nested unfinished #prog-root", "done", program_note())
    add("owes", "[ap:OWES01] Owing program #prog-root", "s301", program_note())
    add("quick", "[ap:QUICK1] Quick done #prog-root", "s301", program_note("[ap:QJOB01]"))
    add("qjob", "[ap:QJOB01] Job", "quick", "Result")
    add("untagged", "[ap:UNTAG1] Untagged program", "s301", program_note())
    add("respage", "[ap:RESPGE] 📌 Parked for later", "s300", "page")
    add("record", "[ap:RECORD] START HERE 300", "s300", "records")
    add("tether", "[ap:TETHER] 📨 Tether page", "s301", "receipts land here")
    add("curated", "🔖 curated · 2026-11-20 · residue → [ap:3J7T4A] #curated", "s301", "checkpoint")
    state.cards.update(DONE01=card([owed("seal, in the App", kind="seal_only")]),
                       OWES01=card([owed("try it.")]))
    state.known.update({"LIVE01", "DONE01", "NEST01", "OWES01", "QUICK1"})
    seed_mark_store()   # the plan's stars and Keeps come only from the migrated mark store
    return state


def run(env, *extra, apply=False):
    argv = ["--from", "block", "--to", PRIMARY, *extra] + (["--apply"] if apply else [])
    return cf.main(argv)


def receipt(env, dry=None):
    paths = sorted((env.tmp / "carry").glob("carry-*.json"))
    if dry is not None:
        paths = [p for p in paths if p.name.endswith("-dry.json") == dry]
    return json.loads(paths[-1].read_text(encoding="utf-8"))


def sides(report):
    plan = report["plan"]
    return ({e["core"] or e["id"] for e in plan["forward"]}, {e["core"] or e["id"] for e in plan["archive"]})


def files(env):
    return sorted(p.name for p in env.wf.folder.glob("*.json"))


def apply_after_dry_run(env, capsys=None):
    assert run(env) == 0
    if capsys:
        capsys.readouterr()
    return run(env, apply=True)


# ----------------------------------------------------------------------------- the plan

def test_dry_run_plans_both_lists_with_reasons_and_writes_nothing(env, capsys):
    assert run(env) == 0
    text = capsys.readouterr().out
    forward, archived = sides(receipt(env))
    assert forward == {"LIVE01", "OWES01", "NEST01", "UNTAG1", "RESPGE", "TETHER"}
    assert archived == {"DONE01", "QUICK1"}
    assert "⚠️ ON THE BOARD" in text and "owes Dan: try it." in text
    assert "Residue line 4 points at [ap:RESPGE]" in text and "the keep list of" in text
    assert "not Finished: No result recorded" in text
    assert not {"move", "delete", "cache.refresh", "point.capture", "dock.promote"} & set(env.wf.ops())
    assert files(env) == [] and not list(env.wf.folder.iterdir())   # the witness export's folder is gone too


def test_record_lines_are_archived_and_reported_as_pointers(env):
    assert run(env) == 0
    plan = receipt(env)["plan"]
    pointer = next(p for p in plan["pointers"] if p["page"] == "Residue" and p["record_line"])
    assert pointer["archived"] == ["[ap:RECORD]"] and "record" not in plan["forward_ids"]
    board = next(p for p in plan["pointers"] if p["page"] == "Board")
    assert board["archived"] == ["[ap:DONE01]"]


def test_residue_pointing_into_a_finished_root_moves_it(env):
    env.wf.pages[cf.RESIDUE] = ("📌 RESIDUE", RESIDUE_NOTE + "- **Waiting on Dan:** the install [ap:DONE01]\n")
    assert run(env) == 0
    forward, archived = sides(receipt(env))
    assert "DONE01" in forward and "DONE01" not in archived
    travels = receipt(env)["plan"]["travels"]
    assert [t["core"] for t in travels] == ["NEST01"]   # the nested root rides along with it now


def test_seal_only_owed_archives_but_other_owed_live_session_or_keep_moves(env):
    env.cards["QUICK1"] = card([owed("seal", kind="seal_only")])
    env.live["DONE01"] = ["registry -001 cc-x (Claude Code) is busy"]
    assert run(env) == 0
    forward, archived = sides(receipt(env))
    assert "DONE01" in forward and "QUICK1" in archived
    assert not hasattr(cf, "seal_only") and not hasattr(cf, "SEAL_ONLY")


@pytest.mark.parametrize("owners,state,kind,blocked", [
    (("manager",), "open", "action", False),
    (("dan", "manager"), "open", "review", True),
    (("dan",), "done", "action", False),
    (("dan",), "withdrawn", "action", False),
    (("dan",), "open", "seal_only", False),
    (("dan",), "open", "action", True),
])
def test_typed_owed_blockers_use_owners_state_and_kind_not_wording(env, owners, state, kind, blocked):
    env.cards["DONE01"] = card([owed("seal", kind=kind, owners=owners, state=state)])
    assert run(env) == 0
    forward, archived = sides(receipt(env))
    assert ("DONE01" in forward) == blocked
    assert ("DONE01" in archived) != blocked


def test_board_named_tether_moves_forward(env):
    env.wf.add("receipts", "[ap:RCPTS1] 📨 Receipts page", "s301", "receipts land here")
    env.wf.pages["[ap:QHUADA]"] = ("🎛️ BOARD", BOARD_NOTE + "- `[ap:LIVE01]` PROGRAM · Live · tether [ap:RCPTS1]\n")
    assert run(env) == 0
    entry = next(e for e in receipt(env)["plan"]["forward"] if e["core"] == "RCPTS1")
    assert entry["reasons"] == ["the Board names it a tether (line 3)"]


def test_quick_follow_up_owed_moves_forward(env):
    env.wf.add("follow", "[ap:FOLLOW] ↪ Follow-up · more work", "qjob")
    assert run(env) == 0
    forward, _ = sides(receipt(env))
    assert "QUICK1" in forward


def test_root_without_an_ap_id_is_unsure_and_moves(env):
    env.wf.add("anon", "Program with no handle #prog-root", "s300", program_note())
    assert run(env) == 0
    entry = next(e for e in receipt(env)["plan"]["forward"] if e["id"] == "anon")
    assert entry["reasons"][0].startswith("unsure")


def test_sealed_root_archives_and_newest_checkpoint_moves_when_inside(env):
    env.sealed["OWES01"] = {"core": "OWES01", "sealed_at": 1, "seal": "[ap:SEAL01]"}
    env.outside = "2026-11-19"
    assert run(env) == 0
    forward, archived = sides(receipt(env))
    assert "OWES01" in archived and "curated" in forward


def test_forward_flag_moves_a_finished_root(env):
    assert run(env, "--forward", "[ap:QUICK1]") == 0
    forward, _ = sides(receipt(env))
    assert "QUICK1" in forward
    assert run(env, "--forward", "[ap:NOWHERE]") == 1


# ----------------------------------------------------------------------------- red flags (Dan, Manager-Session-325)

def daily_receipt(env, *rows, name="daily-20261124T190002Z.json", apply=True):
    folder = env.tmp / "daily"
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(json.dumps({"apply": apply, "selected": False, "programs": list(rows)}),
                               encoding="utf-8")


def live_row(**fields):
    return {"program": "[ap:LIVE01]", "title": "PROGRAM · Live program", "holds": [], "eligible": 0,
            "tree_bytes": 6 * 1048576, **fields}


@pytest.fixture
def large_live(env, monkeypatch):
    monkeypatch.setattr(cf.alerts, "LARGE_BYTES", 4096)          # LIVE01 is about 6.5 KB with this child
    env.wf.add("livework", "Live work", "live", "y" * 6000)
    return env


def test_large_program_the_daily_holds_is_a_red_flag_first_in_the_plan(large_live, capsys):
    daily_receipt(large_live, live_row(outcome="held", holds=["no keep list recorded (keep_writable absent or null)"]))
    assert run(large_live) == 0
    text = capsys.readouterr().out
    assert "🚩 RED FLAGS · 1 program" in text and text.index("🚩 RED FLAGS") < text.index("MOVES FORWARD")
    flag, = receipt(large_live)["plan"]["red_flags"]
    assert flag["core"] == "LIVE01" and "no keep list recorded" in flag["line"]
    assert "remaining 6.0 MiB" in flag["line"] and "daily-20261124T190002Z.json" in flag["line"]
    assert "red flags: 1" in text   # the totals line counts them too


@pytest.mark.parametrize("fields,flagged", [
    ({"outcome": "nothing_to_cut"}, True),                                             # nothing left it
    ({"outcome": "cut", "moved_bytes": 300_000}, True),                                # a cut that moved little
    ({"outcome": "cut", "moved_bytes": 2 * 1048576}, False),                           # the daily is slimming it
    ({"outcome": "would_cut", "eligible": 2 * 1048576}, False),                        # and will at its next apply
])
def test_red_flag_follows_the_dailys_own_still_large_rule(large_live, fields, flagged):
    daily_receipt(large_live, live_row(**fields))
    assert run(large_live) == 0
    assert [f["core"] for f in receipt(large_live)["plan"]["red_flags"]] == (["LIVE01"] if flagged else [])


def test_large_program_no_daily_run_planned_is_flagged_and_small_ones_never_are(large_live, capsys):
    assert run(large_live) == 0   # no daily receipt at all
    flag, = receipt(large_live)["plan"]["red_flags"]
    assert flag["core"] == "LIVE01" and "no daily run planned it" in flag["line"]
    daily_receipt(large_live, live_row(outcome="held", holds=["x"]) | {"program": "[ap:OWES01]"})
    assert run(large_live) == 0   # OWES01 is held in the daily but small: never a red flag
    assert [f["core"] for f in receipt(large_live)["plan"]["red_flags"]] == ["LIVE01"]


def test_no_red_flags_says_so(env, capsys):
    assert run(env) == 0
    assert "🚩 Red flags: none" in capsys.readouterr().out and receipt(env)["plan"]["red_flags"] == []


def test_each_move_keeps_the_roots_clock_from_before_the_move(env):
    assert apply_after_dry_run(env) == 0
    moves = receipt(env, dry=False)["moves"]
    assert {m["outcome"] for m in moves} == {"moved"}
    assert all(m["modified_before"] == 100 and isinstance(m["moved_at"], float) for m in moves)
    moved = cf.sealed.carry_moves(env.tmp / "carry")       # what the daily's quiet-days seal reads back
    live = next(m for m in moves if m["id"] == "live")
    assert moved["live"] == [(live["moved_at"], 100.0)] and "record" not in moved


# ----------------------------------------------------------------------------- preconditions

def test_to_must_be_the_current_primary(env):
    assert cf.main(["--from", "block", "--to", "s300"]) == 1
    assert "export" not in env.wf.ops()


@pytest.mark.parametrize("ident,name,parent", [
    (SEALS, "🔒 Seals of archived programs", "s300"),
    ("other", "Manager-Session-326 #wfy-ns--local", "block"),
    ("sub", "Manager-Session-300-a — a live sub-session", "s300"),
    ("residue", "[ap:3J7T4A] 📌 RESIDUE", "s301"),
])
def test_protected_node_inside_stops_before_any_write(env, ident, name, parent):
    env.pages.append({"id": "300-a", "uuid": "page-a", "state": "open"})
    env.wf.add(ident, name, parent)
    assert run(env) == 1
    assert not {"move", "delete", "point.capture", "dock.promote"} & set(env.wf.ops())


def test_to_inside_from_stops(env):
    env.wf.nodes[PRIMARY]["parent_id"] = "block"
    assert run(env) == 1


def test_from_holding_something_other_than_session_docks_stops(env):
    env.wf.add("stray", "A stray page", "block")
    assert run(env) == 1


def test_apply_needs_a_recent_dry_run(env):
    assert run(env, apply=True) == 1
    assert "move" not in env.wf.ops()


@pytest.mark.parametrize("entry_state,code", [("running", 2), ("queued", 2), ("done", 0)])
def test_seal_all_queued_or_running_refuses_apply(env, entry_state, code):
    assert run(env) == 0
    (env.tmp / "seal-queue.json").write_text(json.dumps({"entries": [{"id": "1", "state": entry_state}]}))
    assert run(env, apply=True) == code
    assert ("delete" in env.wf.ops()) == (code == 0)


def test_lock_held_is_not_now_and_window_is_checked_before_the_lock(env, monkeypatch):
    assert run(env) == 0
    with open(env.tmp / "cut.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert run(env, apply=True) == 2
    assert "move" not in env.wf.ops()
    monkeypatch.setattr(cf, "window_problem", lambda *a: "the daily archive is running now")
    monkeypatch.setattr(cf, "cut_locks", lambda *a, **k: pytest.fail("the lock must not be touched"))
    assert run(env, apply=True) == 2


def test_window_rule():
    at = lambda h, m=0: datetime(2026, 11, 24, h, m, tzinfo=timezone.utc)  # noqa: E731
    today, tomorrow = {"next_due": "2026-11-24"}, {"next_due": "2026-11-25"}
    assert cf.window_problem(at(17, 59), today) is None
    assert "has not run yet" in cf.window_problem(at(18, 0), today)
    assert "has not run yet" in cf.window_problem(at(20, 0), today)   # late: it may fire any moment
    assert cf.window_problem(at(19, 30), tomorrow) is None               # today's run has finished
    assert cf.window_problem(at(12), {"next_due": "2026-11-24", "running": "2026-11-24"}) is not None
    assert cf.window_problem(at(12), tomorrow, active=True) is not None
    assert cf.window_problem(at(18, 30), None) is not None and cf.window_problem(at(12), None) is None


# ----------------------------------------------------------------------------- apply

def test_apply_moves_into_one_container_then_archives_the_block(env, capsys):
    assert apply_after_dry_run(env, capsys) == 0
    wf = env.wf
    assert all(wf.nodes[i]["parent_id"] == "box" for i in ("live", "owes", "nested", "untagged", "respage", "tether"))
    assert wf.nodes["box"]["parent_id"] == PRIMARY and wf.nodes["livest"]["parent_id"] == "live"
    # The container is a local Anchor Dock before anything moves in: the daily cut peeks a root's parent as a Dock.
    assert wf.docks == {"box"} and ("anchor", "dock.promote", {"node_handle": "box", "local": True}) in wf.calls
    assert wf.ops().index("dock.promote") < wf.ops().index("move")
    assert "block" in wf.gone and "done" in wf.gone and "record" in wf.gone
    assert files(env) == ["manager-sessions-300-301.json"]
    exported = json.loads((wf.folder / "manager-sessions-300-301.json").read_text())["nodes"]
    assert {r["id"] for r in exported} >= {"block", "done", "donework", "quick", "record"}
    assert not {r["id"] for r in exported} & {"live", "respage", "tether"}
    assert wf.ops().count("cache.refresh") == 1 and set(env.locks) == {"DONE01", "QUICK1"}
    report = receipt(env, dry=False)
    assert report["outcome"] == "archived" and report["archive"]["nodes"] == len(exported)
    assert report["archive_counts"] == {"active": 1}
    assert [m["outcome"] for m in report["moves"]] == ["moved"] * 6
    assert [p.name for p in env.wf.folder.iterdir()] == ["manager-sessions-300-301.json"]  # no temp folders left
    assert run(env, apply=True) == 0 and receipt(env, dry=False)["outcome"] == "already archived"


def test_lost_export_reply_installs_and_deletes_nothing_then_a_rerun_finishes(env):
    env.wf.lose_archive_export = True
    assert apply_after_dry_run(env) == 1
    assert files(env) == [] and "block" in env.wf.nodes and "delete" not in env.wf.ops()
    assert receipt(env, dry=False)["outcome"] == "failed"
    env.wf.lose_archive_export = False
    assert run(env, apply=True) == 0
    assert "block" in env.wf.gone and files(env) == ["manager-sessions-300-301.json"]


def test_unverified_export_stops_with_nothing_installed(env):
    env.wf.unverified = True
    assert apply_after_dry_run(env) == 1
    assert files(env) == [] and "block" in env.wf.nodes and "delete" not in env.wf.ops()
    assert "not verified" in receipt(env, dry=False)["stop"]
    env.wf.unverified = "all"
    assert run(env) == 1 and receipt(env, dry=True)["outcome"] == "stopped"   # the inventory export too
    assert not list(env.wf.folder.iterdir())


@pytest.mark.parametrize("change", ["note", "child", "clock"])
def test_edit_between_export_and_delete_stops_and_removes_own_file(env, change):
    def edit():
        def later():
            if change == "note":
                env.wf.nodes["record"]["note"] += " edited in the GUI"
            elif change == "child":
                env.wf.add("late", "A late child", "record")
            else:
                env.wf.nodes["record"]["modifiedAt"] += 1
        env.wf.refresh_hook = later

    env.wf.on_archive_export = edit
    original = env.wf.call

    async def call(family, verb, params):
        if verb == "cache.refresh" and getattr(env.wf, "refresh_hook", None):
            env.wf.refresh_hook()
        return await original(family, verb, params)

    env.wf.call = call
    assert apply_after_dry_run(env) == 1
    report = receipt(env, dry=False)
    assert "changed between the export and the delete" in report["stop"]
    assert files(env) == [] and "block" in env.wf.nodes and "delete" not in env.wf.ops()


def test_refresh_without_a_witness_stops(env):
    env.wf.refresh = {"success": True, "deduplicated": True}
    assert apply_after_dry_run(env) == 1
    assert files(env) == [] and "delete" not in env.wf.ops()


def test_delete_failure_keeps_the_file_and_a_rerun_replaces_its_own_stale_copy(env):
    env.wf.delete_reply = {"success": False, "error": "403 WFB(3) account writes are blocked"}
    assert apply_after_dry_run(env) == 1
    report = receipt(env, dry=False)
    assert report["archive"]["outcome"] == "exported_not_deleted" and files(env) == ["manager-sessions-300-301.json"]
    env.wf.delete_reply = None
    env.wf.nodes["record"]["note"] += " (a later edit)"
    assert run(env, apply=True) == 0
    assert "block" in env.wf.gone and files(env) == ["manager-sessions-300-301.json"]
    exported = json.loads((env.wf.folder / "manager-sessions-300-301.json").read_text())["nodes"]
    assert any("(a later edit)" in r["note"] for r in exported)
    assert any("earlier export of this same block" in n for n in receipt(env, dry=False)["notes"])


def test_someone_elses_file_of_that_name_is_never_touched(env):
    (env.wf.folder / "manager-sessions-300-301.json").write_text("somebody else's archive")
    assert apply_after_dry_run(env) == 0
    assert (env.wf.folder / "manager-sessions-300-301.json").read_text() == "somebody else's archive"
    assert len(files(env)) == 2


def test_rerun_after_an_interruption_reuses_the_container_and_skips_done_moves(env):
    env.wf.refresh = {"success": False, "error": "unavailable"}
    assert apply_after_dry_run(env) == 1
    assert env.wf.nodes["live"]["parent_id"] == "box" and files(env) == []
    env.wf.refresh = {"success": True}
    captures = env.wf.ops().count("point.capture")
    assert run(env, apply=True) == 0
    assert env.wf.ops().count("point.capture") == captures and "block" in env.wf.gone and env.wf.docks == {"box"}


def test_a_container_left_by_a_lost_capture_reply_is_reused_and_made_a_dock(env):
    def lose_reply():
        env.wf.on_capture = lambda: None
        raise RuntimeError("Workflowy SDK session closed before its reply")   # made, reply lost

    env.wf.on_capture = lose_reply
    assert apply_after_dry_run(env) == 1
    assert "box" in env.wf.nodes and not env.wf.docks and "move" not in env.wf.ops()
    assert run(env, apply=True) == 0
    assert env.wf.ops().count("point.capture") == 1 and env.wf.docks == {"box"}
    assert env.wf.nodes["live"]["parent_id"] == "box" and "block" in env.wf.gone


def test_container_that_cannot_become_a_dock_stops_before_any_move(env):
    env.wf.promote_reply = {"success": False, "error": "refused"}
    assert apply_after_dry_run(env) == 1
    assert "move" not in env.wf.ops() and "delete" not in env.wf.ops() and "block" in env.wf.nodes
    assert "could not be made a local Anchor Dock" in receipt(env, dry=False)["stop"]


def test_root_gone_mid_run_is_a_normal_outcome(env):
    def vanish():
        env.wf.gone["owes"] = env.wf.nodes.pop("owes")
    env.wf.on_capture = vanish
    assert apply_after_dry_run(env) == 0
    moves = {m["id"]: m["outcome"] for m in receipt(env, dry=False)["moves"]}
    assert moves["owes"].startswith("gone") and moves["live"] == "moved"


def test_seal_all_starting_mid_run_stops_before_the_delete(env):
    def start():
        (env.tmp / "seal-queue.json").write_text(json.dumps({"entries": [{"id": "1", "state": "queued"}]}))
    env.wf.on_capture = start
    assert apply_after_dry_run(env) == 2
    report = receipt(env, dry=False)
    assert [m["outcome"] for m in report["moves"]] == ["moved"] * 6   # every confirmed move is reported
    assert "delete" not in env.wf.ops() and files(env) == [] and "block" in env.wf.nodes


def test_a_seal_holding_its_lock_stops_before_the_export(env):
    env.held.add("DONE01")
    assert apply_after_dry_run(env) == 2
    assert files(env) == [] and "block" in env.wf.nodes


def test_plan_drift_since_the_dry_run_refuses_apply(env):
    assert run(env) == 0
    env.cards["OWES01"] = card([owed("seal", kind="seal_only")])  # now archives instead of moving forward
    assert run(env, apply=True) == 1
    assert "plan changed" in receipt(env, dry=False)["stop"] and "move" not in env.wf.ops()


def test_new_root_after_the_moves_stops_before_install(env):
    def appear():
        env.wf.add("newroot", "[ap:NEWRT1] A new program #prog-root", "s300", program_note())
    env.wf.on_archive_export = appear
    assert apply_after_dry_run(env) == 1
    assert "did not show" in receipt(env, dry=False)["stop"] and files(env) == []


# ----------------------------------------------------------------------------- §4.8: a block holding a frozen root

def freeze_verbs(env, *, answer="equal", known=True):
    original = env.wf.call

    async def call(family, verb, params):
        if verb == "freeze.verify":
            env.wf.calls.append((family, verb, params))
            if not known:
                return json.dumps({"success": False, "operation": None,
                                   "error": {"code": "unknown_operation", "message": "Unknown node operation"}})
            return json.dumps({"success": True, "results": [{"handle": h, "root": h, "answer": answer}
                                                            for h in params["handles"]]})
        return await original(family, verb, params)
    env.wf.call = call


def test_a_block_without_a_frozen_root_is_deleted_exactly_as_before(env):
    assert apply_after_dry_run(env) == 0
    assert [p for _, v, p in env.wf.calls if v == "delete"] == [{"node_handle": "block"}]
    assert "freeze.verify" not in env.wf.ops()


def test_a_block_holding_a_frozen_root_is_verified_then_deleted_naming_its_export(env):
    env.wf.nodes["donework"]["name"] += " #frozen"
    freeze_verbs(env)
    assert apply_after_dry_run(env) == 0
    ops = env.wf.ops()
    assert ops.index("cache.refresh") < ops.index("freeze.verify") < ops.index("delete")
    assert [p for _, v, p in env.wf.calls if v == "freeze.verify"] == [{"handles": ["donework"]}]
    deletes = [p for _, v, p in env.wf.calls if v == "delete"]
    assert deletes == [{"node_handle": "block", "verified_export": "E:\\library\\workflowy\\manager-sessions-300-301.json"}]
    assert "block" in env.wf.gone and receipt(env, dry=False)["archive"]["frozen_roots"] == 1


@pytest.mark.parametrize("answer, known", [("changed", True), ("unknown", True), (None, False)])
def test_a_frozen_root_that_does_not_verify_equal_stops_with_nothing_deleted(env, answer, known):
    env.wf.nodes["donework"]["name"] += " #frozen"
    freeze_verbs(env, answer=answer, known=known)
    assert apply_after_dry_run(env) == 1
    assert "delete" not in env.wf.ops() and "block" in env.wf.nodes and files(env) == []
    stop = receipt(env, dry=False)["stop"]
    assert "nothing deleted" in stop and ("the daemon has no node.freeze.verify yet" in stop) == (not known)


def test_a_daemon_refusing_verified_export_stops_keeps_the_file_and_never_retries_without_it(env):
    env.wf.nodes["donework"]["name"] += " #frozen"
    freeze_verbs(env)
    env.wf.delete_reply = {"success": False, "error": {"code": "forbidden_parameter", "message": "verified_export"}}
    assert apply_after_dry_run(env) == 1
    assert [p.get("verified_export") is not None for _, v, p in env.wf.calls if v == "delete"] == [True]
    report = receipt(env, dry=False)
    assert report["archive"]["outcome"] == "exported_not_deleted" and "does not know node.delete verified_export" in report["stop"]
    assert files(env) == ["manager-sessions-300-301.json"] and "block" in env.wf.nodes


# ------------------------------------------ U03: Dan's pause keeps a silent program in the record (§6.5, §5.4)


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
    values = {"by": "Dan", "via": "app:desktop", "paused_at": PAUSED,
              "why": "coming back to it after the trial", **kw}
    return prog.ProgRecords(store, clock=lambda: PAUSED).set_pause("[ap:DONE01]", **values)


def clear_typed_pause(store):
    """Dan's unpause on the typed row: the record Program Core reads as ended."""
    import engine.prog as prog
    from test_engine_meta import PAUSED
    return prog.ProgRecords(store, clock=lambda: PAUSED + 120).clear_pause(
        "[ap:DONE01]", by="Dan", via="app:desktop", unpaused_at=PAUSED + 60)


def core_over(env, monkeypatch, *, handles=("done",), claude=(), store=None):
    """The real Program Core (Meta) whose records read this fake daemon's nodes as they are NOW, handed to the sweep
    and to program_core's Room.open, while Room's inventory stays the fixture's known programs; a caller's own store
    (the isolated engine) keeps the typed pause authority and Program Core on the same bytes."""
    import oc_meta
    from engine.meta import rules
    from engine.room import Room
    from types import SimpleNamespace
    from test_engine_meta import meta_indexed
    nodes = {}
    for node in env.wf.nodes.values():
        core = cf.sealed.core_of(node)
        if core:
            nodes[core] = node
    roots = {f"[ap:{core}]": {"name": nodes[core]["name"], "note": nodes[core]["note"], "registry": []}
             for core in env.known if core in nodes}
    for handle in handles:
        core = cf.sealed.core_of(env.wf.nodes[handle])
        roots[f"[ap:{core}]"] = {"name": env.wf.nodes[handle]["name"],
                                 "note": env.wf.nodes[handle]["note"], "registry": []}
    meta = meta_indexed(roots=roots, claude=list(claude), store=store)
    meta.feeds["records"].cards = {f"[ap:{core}]": card for core, card in env.cards.items()}

    def root(handle):
        for node in env.wf.nodes.values():
            if (rules.program_handle(handle) or handle) == f"[ap:{cf.sealed.core_of(node)}]":
                return {"name": node["name"], "note": node["note"], "id": node["id"]}
        return None
    meta.feeds["records"].root = root
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: SimpleNamespace(
        program=lambda handle, **kw: Room.over(meta.store, meta=meta).program(handle, **kw),
        programs=lambda **kw: room_now(env).programs(**kw),
        marks=lambda **kw: room_now(env).marks(**kw),
        owed=lambda **kw: room_now(env).owed(**kw),
        seal_queue=lambda **kw: {"ok": True, "items": [], "has_more": False, "next_cursor": None},
        store=SimpleNamespace(close=lambda: None))))

    async def program_core(core, *, fresh):
        """Program Core's one reading through this injected Meta (W5-A's own reader opens Room directly)."""
        import asyncio
        return await asyncio.to_thread(meta.program, f"[ap:{core}]", fresh=fresh)
    monkeypatch.setattr(cf.status, "program_core", program_core)
    return meta


def test_u03_a_paused_finished_program_moves_forward_not_into_the_archive(env, monkeypatch, engine):
    """§6.5: judge_root sees Dan's pause after the seal checks and before the Finished verdict; a typed pause in force
    moves a finished program forward with 'paused since …', never archives it as finished."""
    import program_cards
    from test_engine_meta import PAUSED
    seed_typed_pause(engine)
    core_over(env, monkeypatch, store=engine)
    assert run(env) == 0
    forward, archived = sides(receipt(env))
    assert "DONE01" in forward and "DONE01" not in archived
    entry = next(e for e in receipt(env)["plan"]["forward"] if e["core"] == "DONE01")
    assert entry["reasons"] == ["paused since " + program_cards.since_day(PAUSED)]


def test_u03_a_typed_pause_the_program_core_does_not_confirm_moves_forward(env, engine, monkeypatch):
    """§5.4's fail-closed rule in judge_root: SQLite holds a typed pause row while Program Core answers no pause for
    it, so the pause cannot be told and counts as in force — a finished program moves forward with 'paused as far as
    can be told', never archived as finished."""
    from types import SimpleNamespace
    seed_typed_pause(engine)

    async def answer(core, *, fresh):
        return SimpleNamespace(lifecycle={"sealed": None, "problems": []}, pause=None)
    monkeypatch.setattr(cf.status, "program_core", answer)
    assert run(env) == 0
    forward, archived = sides(receipt(env))
    assert "DONE01" in forward and "DONE01" not in archived
    entry = next(e for e in receipt(env)["plan"]["forward"] if e["core"] == "DONE01")
    assert entry["reasons"] == [
        "paused as far as can be told: Program Core read no pause despite a typed pause row in SQLite"]


def test_u03_a_pause_that_ended_judges_the_program_as_before(env, monkeypatch, engine):
    """§6.5: a typed pause Dan's unpause lifted holds nothing, while an in-force one moves the same finished program
    forward: the lifted one archives exactly as it did without one."""
    seed_typed_pause(engine)
    core_over(env, monkeypatch, store=engine)
    assert run(env) == 0
    forward, _ = sides(receipt(env))
    assert "DONE01" in forward
    clear_typed_pause(engine)                                         # Dan's unpause on the typed row
    core_over(env, monkeypatch, store=engine)                         # its index reread, as a later turn would
    assert run(env) == 0
    forward, archived = sides(receipt(env))
    assert "DONE01" in archived and "DONE01" not in forward
    entry = next(e for e in receipt(env)["plan"]["archive"] if e["core"] == "DONE01")
    assert entry["reasons"] == ["Finished: done, no open Dan obligations beyond sealing; its sessions are quiet"]


def test_u03_a_root_with_no_typed_pause_row_judges_as_before_and_a_typed_one_moves_it_forward(env, monkeypatch, engine):
    """§5.4: no typed pause row, nothing holds it; the finished program archives as before. The same program with a
    typed pause row — its note carrying no block at all — moves forward instead: SQLite, never the note, is the
    authority."""
    assert run(env) == 0
    forward, archived = sides(receipt(env))
    assert "DONE01" in archived and "QUICK1" in archived and "DONE01" not in forward
    seed_typed_pause(engine)
    core_over(env, monkeypatch, store=engine)
    assert run(env) == 0
    assert "DONE01" in sides(receipt(env))[0]                         # a typed row: the pause moves it forward


def test_the_carry_reads_room_programs_and_never_needs_known_cores(env):
    """W1-F2 residual: the deleted oc_seal_status.known_cores() is not revived; carry's known cores are Room's
    inventory unioned with the seal ledger, and a dry run still plans the block."""
    assert hasattr(cf.status, 'known_cores') is False
    assert asyncio.run(cf.status.program_cores()) == set(env.known)
    assert run(env) == 0
    assert receipt(env)["plan"]["forward"]


def test_live_blockers_reads_room_by_program_handle_never_the_root_note(monkeypatch):
    """The Room-backed live reader receives the program handle even when the planner carries a root note."""
    seen = []

    def live_sessions(program):
        seen.append(program)
        return {"readable": True, "sessions": []}

    monkeypatch.setattr(cf.oc_freeze, "live_sessions", live_sessions)
    note = program_note("[ap:QJOB01]")
    assert asyncio.run(REAL_LIVE_BLOCKERS(SimpleNamespace(), "DONE01", note)) == []
    assert seen == ["[ap:DONE01]"]                   # never the note text



# --------------------------------------------------------------------------- W7-Backup-Archive WO-2
# The real primary_dock() -> carry() path: Room.holder plus Room.tenures only (the env fixture patches
# Room.open for the planner's marks/cores, so only oc_meta.open_room needs this fixture's Room).

class _PrimaryRoom:
    """holder("primary") and one tenures page; enough for the unmocked primary_dock()."""

    def __init__(self, tenures, holder=None):
        self._tenures = [dict(row) for row in tenures]
        self._holder = holder or {"ok": True, "coverage": {"store": "ok"}, "error": None,
                                  "data": {"number": 325, "session": "cc-325"}}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def holder(self, target, **kwargs):
        assert target == "primary"
        return self._holder

    def tenures(self, target, **kwargs):
        assert target == "primary"
        return {"ok": True, "coverage": {"store": "ok"}, "error": None,
                "items": [dict(row) for row in self._tenures], "has_more": False, "next_cursor": None}


def real_primary(monkeypatch, tenures, holder=None):
    """Restore the unmocked primary_dock and give it one in-memory Room through oc_meta.open_room."""
    import oc_meta
    monkeypatch.setattr(cf, "primary_dock", _REAL_PRIMARY_DOCK)
    room = _PrimaryRoom(tenures, holder=holder)
    monkeypatch.setattr(oc_meta, "open_room", lambda *args, **kwargs: room)
    return room


def test_open_sub_session_of_current_primary_gets_an_id_and_uuid(env, monkeypatch, capsys):
    """The current primary's open sub-session is a page with canonical id/uuid, so the plan runs (no KeyError)
    and the same Dock inside --from is protected by its UUID."""
    real_primary(monkeypatch, [
        {"number": 325, "session": "cc-325", "record_dock_uuid": PRIMARY, "sub_ordinal": None, "ended_at": None},
        {"number": 325, "session": "cc-325-a", "record_dock_uuid": "sub-325a", "sub_ordinal": "a", "ended_at": None},
    ])
    assert run(env) == 0
    capsys.readouterr()
    env.wf.add("sub-325a", "Active sub-session working Dock", "s300")
    assert run(env) == 1
    assert "sub-325a" in receipt(env)["stop"]
    assert not {"move", "delete", "point.capture", "dock.promote"} & set(env.wf.ops())


def test_open_older_sub_session_is_protected_and_a_closed_one_is_not(env, monkeypatch, capsys):
    """Every open sub-session tenure, from any Manager Session number, blocks a move: by title through open_ids
    and by Dock UUID through protected; a closed one does not block."""
    real_primary(monkeypatch, [
        {"number": 325, "session": "cc-325", "record_dock_uuid": PRIMARY, "sub_ordinal": None, "ended_at": None},
        {"number": 300, "session": "cc-300-a", "record_dock_uuid": "sub-300a", "sub_ordinal": "a", "ended_at": None},
        {"number": 300, "session": "cc-300-b", "record_dock_uuid": "sub-300b", "sub_ordinal": "b", "ended_at": 1000.0},
    ])
    env.wf.add("other-id", "Manager-Session-300-a — still open", "s300")
    assert run(env) == 1
    assert "300-a" in receipt(env)["stop"]
    assert not {"move", "delete", "point.capture", "dock.promote"} & set(env.wf.ops())
    del env.wf.nodes["other-id"]
    capsys.readouterr()
    env.wf.add("sub-300a", "Older sub-session Dock", "s300")
    assert run(env) == 1
    assert "sub-300a" in receipt(env)["stop"]
    assert not {"move", "delete", "point.capture", "dock.promote"} & set(env.wf.ops())
    del env.wf.nodes["sub-300a"]
    capsys.readouterr()
    env.wf.add("sub-300b", "Manager-Session-300-b — closed", "s300")
    assert run(env) == 0


def test_primary_tenure_with_only_dock_ap_matches_to_and_applies(env, monkeypatch, capsys):
    """A tenure carrying only dock_ap matches --to's own leading AP-ID for the check, the re-check and the
    container's parent; a wrong --to and the primary itself in --from are still refused."""
    env.wf.nodes[PRIMARY]["name"] = "[ap:PRI325] Manager-Session-325 #wfy-ns--local"
    real_primary(monkeypatch, [
        {"number": 325, "session": "cc-325", "record_dock_uuid": None, "dock_ap": "[ap:PRI325]",
         "sub_ordinal": None, "ended_at": None},
    ])
    assert run(env) == 0
    assert cf.main(["--from", "block", "--to", "[ap:PRI325]"]) == 0
    assert cf.main(["--from", "block", "--to", "s300"]) == 1
    assert cf.main(["--from", PRIMARY, "--to", PRIMARY]) == 1
    capsys.readouterr()
    assert apply_after_dry_run(env) == 0
