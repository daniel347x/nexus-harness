"""Immutable W2-C P2 census and pre-flip gates, contract 8VYPIQ rev 2.

Only external observations are injected. The injection records used by these
tests are deliberately explicit: unit_reader(scope) returns {ok, units, timers}
for scope "system" or "user"; resident_reader() returns loaded-source records;
runtime_inventories maps each runtime to {ok, live, resumable}; caller_witnesses
is keyed by the exact session id. These are test inputs to the locked public
keyword arguments, not substitute census, Room, Meta or cutover implementations.
Missing W2-C surfaces are asserted inside test bodies, never during collection.
"""
from __future__ import annotations

import ast
import builtins
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, is_dataclass
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from engine.meta import Meta, index
from engine.msg import Mail, MailError, MailNotLive
from engine.room import Room
from engine.seats import Seats, load
from engine.seats import tenures as seated
from engine.strand import Strand
from fixtures.w1_fixtures import make_card1, plant_heartbeat, put_tenures
import published_source
from test_w2c_store_retirement import (
    PROGRAM, RETIRED, SESSIONS, T0, legacy_schema, private_store, rows, snapshot, tables,
)


TARGET = "e0858e891337b4367da9e1a928152fecf8bac966"
SCRIPTS = Path(__file__).resolve().parent


def cutover_api():
    assert importlib.util.find_spec("engine.msg.cutover") is not None, (
        "W2-C P2 must provide engine.msg.cutover; no production module is faked by these tests"
    )
    module = importlib.import_module("engine.msg.cutover")
    import engine.msg as package
    assert issubclass(package.CutoverBlocked, MailError)
    for name in ("run_cutover_census", "import_and_flip", "cutover_status"):
        assert callable(getattr(module, name, None)), f"W2-C P2 must implement {name}"
        assert getattr(package, name) is getattr(module, name)
    return module


def data(value):
    return asdict(value) if is_dataclass(value) else dict(value)


class UnitObservations:
    def __init__(self):
        self.scopes = {name: {"ok": True, "units": [], "timers": []} for name in ("system", "user")}
        self.reads = []

    def __call__(self, scope="system", **kwargs):
        scope = "user" if kwargs.get("user") is True or scope in ("user", "--user") else "system"
        self.reads.append(scope)
        return deepcopy(self.scopes[scope])


@contextmanager
def cutover_world(tmp_path, monkeypatch, name="cutover"):
    with private_store(tmp_path, monkeypatch, name) as store:
        legacy_schema(store)
        Strand.ensure(store)
        index.ensure(store)
        plant_heartbeat(store, at=T0)
        # Coverage is factual input to the real Program Core read path.
        with store.write("meta") as tx:
            for source in ("claude", "opencode", "antigravity", "workflowy", "registry", "history"):
                index.set_cursor(tx, source, "fixture", now=T0)
        state = tmp_path / f"{name}-state"
        dirs = {key: state / value for key, value in (
            ("ask_dir", "asks"), ("strands_dir", "strands"),
            ("desk_wakes_dir", "desk-wakes"), ("inbox_dir", "inbox-agent"),
        )}
        for directory in dirs.values():
            directory.mkdir(parents=True)
        (state / "doorbells").mkdir()
        proc = state / "proc"
        proc.mkdir()
        (proc / "stat").write_text(f"btime {int(T0 - 10000)}\n", encoding="utf-8")
        (proc / "uptime").write_text("10000.00 10000.00\n", encoding="utf-8")
        clock = lambda: T0
        launcher = str(published_source.stable_entry("scripts/oc.sh", origin=SCRIPTS / "oc_room.py"))
        residents = {
            name: {"loaded_commit": TARGET, "commit": TARGET, "launcher": launcher, "installed": True}
            for name in ("oc-engine.service", "claude_host", "manager_app",
                         "oc-mail-claude.service", "oc-mail-opencode.service", "oc-mail-antigravity.service")
        }
        units = UnitObservations()
        inventories = {runtime: {"ok": True, "live": [], "resumable": []} for runtime in SESSIONS}
        proof_file = state / "opencode-q10-proof.json"
        proof = {"passed": True, "deployed_version": "2.4.5", "captured_at": T0,
                 "receipt": str(proof_file)}
        proof_file.write_text(json.dumps(proof), encoding="utf-8")
        guard_file = state / "guard-receipt.json"
        guard = {"passed": True, "commit": TARGET, "captured_at": T0, "receipt": str(guard_file)}
        guard_file.write_text(json.dumps(guard), encoding="utf-8")
        world = NS(store=store, state=state, dirs=dirs, proc=proc, clock=clock, units=units,
                   residents=residents, inventories=inventories, witnesses={}, launcher=launcher,
                   proof=proof, guard=guard, timers_disabled=[])
        monkeypatch.setenv("XDG_STATE_HOME", str(state / "xdg"))
        monkeypatch.setenv("OC_ASK_DIR", str(dirs["ask_dir"]))
        world.meta = Meta(store, feeds={}, clock=clock)
        world.seats = Seats(store, load())
        world.room = Room.over(store, meta=world.meta, seats=world.seats, clock=clock)
        world.mail = Mail(store, world.seats, meta=world.meta, clock=clock,
                          spawn=lambda *args, **kwargs: None)
        yield world


def census_kwargs(world):
    return dict(state_dir=world.state, proc_root=world.proc, target_commit=TARGET,
                caller_witnesses=world.witnesses, unit_reader=world.units,
                resident_reader=lambda: deepcopy(world.residents),
                runtime_inventories=world.inventories, clock=world.clock)


def closed_census(api, world):
    report = api.run_cutover_census(world.store, **census_kwargs(world))
    body = data(report)
    assert body["ok"] is True, body
    assert body["fd_reads_performed"] == 0
    assert not any(body[name] for name in (
        "blockers", "proc_blocking", "proc_unknown", "units_blocking",
        "callers_untransitioned", "engine_once_blocking",
    )), body
    return report


def flip_kwargs(api, world):
    return dict(**census_kwargs(world), **world.dirs,
                census_report=closed_census(api, world), opencode_proof=world.proof,
                guard_receipt=world.guard, timer_disabler=world.timers_disabled.append)


def flip_pair(store):
    return tuple(store.read("SELECT value,text_value FROM msg_counters WHERE key='cutover_state'")[0])


def process(world, pid, *, comm, argv, ppid=1, cgroup="/init.scope", uid=None,
            state="S", threads=1, start_ticks=100, unreadable=()):
    directory = world.proc / str(pid)
    directory.mkdir(exist_ok=True)
    fields = ["0"] * 49
    fields[0], fields[16], fields[18] = str(ppid), str(threads), str(start_ticks)
    (directory / "stat").write_text(f"{pid} ({comm}) {state} " + " ".join(fields), encoding="utf-8")
    (directory / "comm").write_text(comm + "\n", encoding="utf-8")
    raw = argv if isinstance(argv, bytes) else b"\0".join(str(v).encode() for v in argv) + b"\0"
    (directory / "cmdline").write_bytes(raw)
    (directory / "cgroup").write_text(f"0::{cgroup}\n", encoding="utf-8")
    (directory / "environ").write_bytes(b"PATH=/usr/bin\0")
    (directory / "maps").write_text("00400000-00401000 r-xp 0 00:00 0 /usr/bin/sleep\n", encoding="utf-8")
    for name, target in (("exe", "/usr/bin/sleep"), ("cwd", str(world.state))):
        path = directory / name
        if path.is_symlink():
            path.unlink()
        path.symlink_to(target)
    (directory / "fd").mkdir(exist_ok=True)
    (directory / "fdinfo").mkdir(exist_ok=True)
    return dict(pid=pid, uid=os.getuid() if uid is None else uid, unreadable=set(unreadable))


@contextmanager
def proc_fence(monkeypatch, world, records):
    """Deterministic permission failures even for a privileged test runner."""
    originals = {name: getattr(os, name) for name in ("open", "listdir", "scandir", "readlink", "lstat", "stat")}
    denied = {str(world.proc / str(row["pid"]) / field)
              for row in records for field in row["unreadable"]}
    uids = {str(world.proc / str(row["pid"])): row["uid"] for row in records}
    touched = []

    def check(path):
        if isinstance(path, int):
            return
        value = os.fsdecode(path)
        if value.startswith(str(world.proc) + os.sep):
            parts = Path(value).relative_to(world.proc).parts
            if any(part in ("fd", "fdinfo") for part in parts):
                touched.append(value)
                raise AssertionError("The W2-C census must never inspect process descriptors")
            if value in denied:
                raise PermissionError(f"Unreadable synthetic process identity: {value}")

    def wrap(function):
        def checked(path, *args, **kwargs):
            check(path)
            result = function(path, *args, **kwargs)
            if function in (originals["lstat"], originals["stat"]) and os.fsdecode(path) in uids:
                values = list(result)
                values[4] = uids[os.fsdecode(path)]
                return os.stat_result(values)
            return result
        return checked

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "open", wrap(builtins.open))
        patch.setattr(io, "open", wrap(io.open))
        for name, original in originals.items():
            patch.setattr(os, name, wrap(original))
        yield touched


def seed_callers(world, *, dormant_neon=True):
    with world.store.write("meta") as tx:
        session_rows = []
        for runtime, sid in SESSIONS.items():
            dormant = dormant_neon and runtime == "antigravity"
            card = make_card1(sid, runtime="neon" if runtime == "antigravity" else runtime,
                              phase="done", owner_gone=dormant,
                              program=PROGRAM, role="worker")
            session_rows.append(dict(id=sid, backend=runtime, program=PROGRAM, role="worker",
                                     place="PROGRAM", kind="quick", phase="done",
                                     state="closed" if dormant else "open",
                                     lifetime_class="job", created=T0 - 1000, recency=T0 - 10,
                                     state_at=T0 - 10, state_source={"source": "A private census fixture"},
                                     facts={"card1": card}, problems=[], updated_at=T0))
            witness = dict(session=sid, generation=1, input_id=f"input:{runtime}",
                           launcher=world.launcher, quiescent_at=T0 - 5, children=[],
                           transitioned_at=T0 - 5, old_commands=[])
            world.witnesses[sid] = witness
            world.inventories[runtime]["resumable" if dormant else "live"].append(
                dict(session=sid, id=sid, generation=1, input_id=f"input:{runtime}",
                     launcher=world.launcher, send_capable=True, children=[],
                     state="closed" if dormant else "open")
            )
        index.put_sessions(tx, session_rows)
        tx.execute("INSERT INTO meta_programs(handle,core,name,kind,status,conductor,conductor_n,"
                   "read_at,updated_at,records,registry) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (PROGRAM, "W2C001", "A census acceptance program", "full", "running",
                    SESSIONS["claude"], 1, T0, T0, "{}", "[]"))
    # W4-A: the one tenure authority is seats_tenures (the retired meta copy is never written).
    seated.ensure(world.store)
    with world.store.write("seats") as tx:
        put_tenures(tx, PROGRAM, [{"number": 1, "session": SESSIONS["claude"], "state": "running",
                                   "started_at": T0 - 1000, "ended_at": None}], now=T0 - 1000)
    world.seats.hand_over("primary", to=SESSIONS["claude"], title="Manager-Session-101",
                          tell=False, now=T0 - 100)


def test_f41_one_time_witness_no_fd_reads_and_no_shared_exemption(tmp_path, monkeypatch):
    with cutover_world(tmp_path, monkeypatch) as world:
        api = cutover_api()
        manager = process(world, 41001, comm="systemd",
                          argv=["/usr/lib/systemd/systemd", "--user"], ppid=1,
                          cgroup=f"/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/init.scope",
                          unreadable=("environ", "maps", "exe", "cwd"))
        pam = process(world, 41002, comm="(sd-pam)", argv=[ "(sd-pam)" ], ppid=41001,
                      cgroup="/init.scope", unreadable=("environ",))
        kernel = process(world, 41003, comm="kthreadd", argv=b"", ppid=2, uid=0,
                         cgroup="/", unreadable=("environ", "maps", "exe", "cwd"))
        with proc_fence(monkeypatch, world, [manager, pam, kernel]) as descriptor_reads:
            report = data(closed_census(api, world))
        assert descriptor_reads == []
        witnesses = {row["pid"]: row for row in report["proc_witnessed_set_aside"]}
        assert set(witnesses) == {41001, 41002, 41003}
        required = {"pid", "start_ticks", "uid", "ppid", "comm", "cmdline", "cgroup",
                    "unreadable_fields", "witness_rule"}
        assert all(required <= set(row) and row["witness_rule"] and row["unreadable_fields"]
                   for row in witnesses.values())

        # F-6: an interpreter is not a W1 witness, however harmless its prose.
        impostor = process(world, 41004, comm="python3", argv=["python3", "-c", "pass"],
                           ppid=41001, unreadable=("environ",))
        with proc_fence(monkeypatch, world, [manager, pam, kernel, impostor]):
            report = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert not report["ok"] and 41004 in {r["pid"] for r in report["proc_unknown"]}

        # F-7: the witnessed parent never hides a sender child.
        child = process(world, 41004, comm="python3",
                        argv=["python3", "/old/scripts/oc_steer.py", "--queue", PROGRAM],
                        ppid=41001, start_ticks=999900)
        with proc_fence(monkeypatch, world, [manager, pam, kernel, child]):
            report = data(api.run_cutover_census(world.store, **census_kwargs(world)))
        assert not report["ok"] and 41004 in {r["pid"] for r in report["proc_blocking"]}

        # F-5: each unreadable primary identity blocks, including on an OS name.
        for field in ("stat", "cmdline", "cgroup", "comm"):
            unreadable = {**manager, "unreadable": {field}}
            with proc_fence(monkeypatch, world, [unreadable, pam, kernel, child]):
                report = data(api.run_cutover_census(world.store, **census_kwargs(world)))
            assert not report["ok"] and 41001 in {r["pid"] for r in report["proc_unknown"]}, field

        tree = ast.parse(Path(api.__file__).read_text(encoding="utf-8"))
        imports = [ast.unparse(node) for node in ast.walk(tree)
                   if isinstance(node, (ast.Import, ast.ImportFrom))]
        assert not any("claude_headless.census" in item for item in imports)
        assert "_ONE_TIME_W2_WITNESS_ONLY" not in getattr(api, "__all__", ())
        import engine.msg as package
        assert not hasattr(package, "_ONE_TIME_W2_WITNESS_ONLY")
        native_census = (SCRIPTS / "claude_headless" / "census.py").read_text(encoding="utf-8")
        assert "engine.msg.cutover" not in native_census
        assert "_ONE_TIME_W2_WITNESS_ONLY" not in native_census


def test_census_reconciles_program_core_units_and_three_runtimes(tmp_path, monkeypatch):
    with cutover_world(tmp_path, monkeypatch) as world:
        seed_callers(world)
        assert len(world.room.sessions(limit=100)["items"]) == 3
        assert len(world.room.programs(limit=100)["items"]) == 1
        api = cutover_api()
        consulted = []
        for name in ("sessions", "programs"):
            original = getattr(Room, name)

            def observe(self, *args, _name=name, _original=original, **kwargs):
                consulted.append(_name)
                return _original(self, *args, **kwargs)

            monkeypatch.setattr(Room, name, observe)
        before = snapshot(world.store)
        one = data(closed_census(api, world))
        two = data(closed_census(api, world))
        assert {"sessions", "programs"} <= set(consulted)
        assert {"system", "user"} <= set(world.units.reads)
        assert one["census_sha256"] == two["census_sha256"]
        assert len(one["census_sha256"]) == 64
        assert snapshot(world.store) == before
        for scope in ("system", "user"):
            world.units.scopes[scope]["units"] = [
                {"unit": "oc-desk-sweep.service", "active": "active", "sub": "running"},
            ]
            blocked = data(api.run_cutover_census(world.store, **census_kwargs(world)))
            assert not blocked["ok"] and "oc-desk-sweep.service" in blocked["units_blocking"]
            world.units.scopes[scope]["units"] = []
        world.units.scopes["user"]["ok"] = False
        assert data(api.run_cutover_census(world.store, **census_kwargs(world)))["ok"] is False
        world.units.scopes["user"]["ok"] = True
        for runtime, sid in SESSIONS.items():
            witness = world.witnesses[sid]
            canonical = witness["launcher"]
            witness["launcher"] = f"/var/lib/opencode-companion/runtime/old/scripts/oc.sh"
            blocked = data(api.run_cutover_census(world.store, **census_kwargs(world)))
            assert not blocked["ok"] and sid in json.dumps(blocked["callers_untransitioned"]), runtime
            witness["launcher"] = canonical
            witness["input_id"] = "a stale input"
            assert data(api.run_cutover_census(world.store, **census_kwargs(world)))["ok"] is False
            witness["input_id"] = f"input:{runtime}"
        for resident in ("oc-engine.service", "claude_host", "manager_app"):
            saved = deepcopy(world.residents[resident])
            world.residents[resident] = {**saved, "loaded_commit": "0" * 40, "commit": "0" * 40}
            assert data(api.run_cutover_census(world.store, **census_kwargs(world)))["ok"] is False, resident
            world.residents[resident] = saved
        # A new child invalidates a formerly complete caller witness.
        caller = world.inventories["claude"]["live"][0]
        caller["children"] = [{"pid": 42001, "started_at": T0 - 1, "start_ticks": 999900}]
        assert data(api.run_cutover_census(world.store, **census_kwargs(world)))["ok"] is False
        caller["children"] = []
        closed_census(api, world)
        assert snapshot(world.store) == before


def test_unclosed_census_or_pending_engine_once_blocks_flip(tmp_path, monkeypatch):
    from engine.switchboard import actions
    from engine.switchboard import return_actions

    with cutover_world(tmp_path, monkeypatch) as world:
        api = cutover_api()
        clean = closed_census(api, world)
        with world.store.once("legacy:message:still-running") as act:
            act.intend({"session": SESSIONS["opencode"], "message_id": "msg_unknown"},
                       owner_module="msg", intent_kind="send", target_key="legacy:message:still-running")
        blocked = api.run_cutover_census(world.store, **census_kwargs(world))
        assert not data(blocked)["ok"]
        assert "legacy:message:still-running" in json.dumps(data(blocked)["engine_once_blocking"])
        for report in (blocked, clean):  # A supplied stale clean report cannot bypass the inside-tx check.
            before = snapshot(world.store)
            with pytest.raises(importlib.import_module("engine.msg").CutoverBlocked):
                api.import_and_flip(world.store, dry_run=False, **{
                    **flip_kwargs_without_census(world), "census_report": report,
                })
            assert snapshot(world.store) == before and flip_pair(world.store) == (0, "pre_cutover")
        with world.store.once("legacy:message:still-running") as act:
            act.release()
        retained = []
        for kind, rule in (("start_seat", "w2c-start"), ("route_return", "return_route:1")):
            action = actions.intend(world.store, kind, event=None, rule=rule, program=PROGRAM,
                                    target="[ap:W2CS01]", now=T0)
            retained.append(action["key"])
            with world.store.once(action["key"]) as act:
                act.intend({"kind": kind, "rule": rule},
                           owner_module="sb", intent_kind=kind, target_key=action["key"])
        assert return_actions.owned(world.store, retained[1]) is not None
        report = closed_census(api, world)
        assert data(report)["engine_once_blocking"] == []
        # F-11/F-12: an abandoned drain or failed transition changes no old authority.
        assert flip_pair(world.store) == (0, "pre_cutover") and RETIRED <= tables(world.store)
        changes = world.store.db.total_changes
        with pytest.raises(MailNotLive):
            world.mail.require_live()
        assert world.store.db.total_changes == changes
        assert not world.store.read("SELECT * FROM msg_messages")
        result = data(api.import_and_flip(world.store, dry_run=False, **{
            **flip_kwargs_without_census(world), "census_report": report,
        }))
        assert result["phase"] == "live" and flip_pair(world.store) == (1, "live")
        assert {row.key for row in world.store.intents_pending()} == set(retained)


def flip_kwargs_without_census(world):
    return dict(**census_kwargs(world), **world.dirs, opencode_proof=world.proof,
                guard_receipt=world.guard, timer_disabler=world.timers_disabled.append)


def test_opencode_once_per_id_proof_gate_required_before_flip(tmp_path, monkeypatch):
    with cutover_world(tmp_path, monkeypatch) as world:
        api = cutover_api()
        kwargs = flip_kwargs(api, world)
        exception = importlib.import_module("engine.msg").CutoverBlocked
        for name in ("opencode_proof", "guard_receipt"):
            for invalid in (None, {}, {"passed": False}):
                before, changes = snapshot(world.store), world.store.db.total_changes
                with pytest.raises(exception):
                    api.import_and_flip(world.store, dry_run=False, **{**kwargs, name: invalid})
                assert snapshot(world.store) == before
                assert world.store.db.total_changes == changes
                assert not world.timers_disabled
        # D-4 must already be live; no migration silently adopts an unflipped Desk.
        with world.store.write("desk") as tx:
            tx.execute("UPDATE desk_counters SET value=0,text_value='pre_cutover' WHERE key='cutover_state'")
        before = snapshot(world.store)
        with pytest.raises(exception):
            api.import_and_flip(world.store, dry_run=False, **kwargs)
        assert snapshot(world.store) == before
        with world.store.write("desk") as tx:
            tx.execute("UPDATE desk_counters SET value=1,text_value='live' WHERE key='cutover_state'")
        result = data(api.import_and_flip(world.store, dry_run=False, **kwargs))
        assert result["phase"] == "live" and flip_pair(world.store) == (1, "live")
