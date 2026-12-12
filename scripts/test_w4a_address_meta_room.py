"""Immutable W4-A acceptance, P3 and P8: read authority, CLI and Keeper integration."""
from __future__ import annotations

import ast
import functools
import inspect
import json
from types import SimpleNamespace

import pytest

from engine.meta import Meta, index, rules
from engine.room import Room
from engine.seats import address, tenures
from engine.store import Store, StoreError
from test_w4a_backfill_mirror import plain
from test_w4a_seats_tenures_schema import (
    ADMIN, AUTH, BRIEFS, C, ENVELOPE, N, NOW, O, P, REPO, REPORT, SCOPE,
    all_rows, legacy_row, no_legacy, production_module, raw_interface, required, root_note, run, world,
)


FIELDS = set((
    "scope role number sub_ordinal session backend title page dock_ap record_dock_uuid tenure_state "
    "state phase started_at ended_at ending successor_of agent source version report_ap briefs "
    "authority entry_action human_present model variant").split())


def test_meta_tenures_dropped_and_meta_guards_preserved(tmp_path, monkeypatch):
    """P3.1: the migration removes the duplicate authority and Meta stays an observer."""
    from test_engine_guards import meta_imports_control, meta_writes_workflowy, seats_imports_meta_or_switchboard
    engine = REPO / "scripts" / "engine"
    with world(tmp_path, monkeypatch) as w:
        assert not w.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_tenures'"), (
            "W4-A missing: Meta's duplicate tenure table has not been dropped")
        assert not hasattr(index, "tenures") and not hasattr(index, "put_tenures")
        assert "meta_tenures" not in index.TABLES
        assert meta_imports_control(engine) == []
        assert meta_writes_workflowy(engine) == []
        assert seats_imports_meta_or_switchboard(engine) == []
        w.session(C)
        w.bind(expect=0, report_ap=REPORT)
        statements = []
        w.store.db.set_trace_callback(statements.append)
        view = w.meta.program(P, index_only=True)
        session = w.meta.session(C, index_only=True)
        w.store.db.set_trace_callback(None)
        assert view.tenures[0]["report_ap"] == REPORT
        assert session.is_conductor is True and session.conductor_n == 1
        assert not any(sql.lstrip().upper().startswith(
            ("BEGIN", "CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP")) for sql in statements)
        no_legacy(("scripts/engine/meta/feeds.py", "scripts/engine/meta/__init__.py",
                   "scripts/engine/meta/rules.py"))


def test_address_resolve_and_conductor_now_read_open_seats_tenures(tmp_path, monkeypatch):
    """P3.2 / F11: open tenure state wins over number, YAML, timestamps and runtime phase."""
    open_row = {"number": 2, "session": C, "state": "open", "tenure_state": "open",
                "lifecycle_state": "closed", "phase": "done", "live": True}
    ended_newer = {"number": 99, "session": O, "state": "ended", "tenure_state": "ended",
                   "lifecycle_state": "open", "phase": "running", "live": True}
    reading = rules.conductor_now([open_row, ended_newer])
    assert reading.tenure is open_row, "W4-A missing: conductor_now chooses an ended higher-numbered tenure"
    assert reading.status == rules.ConductorStatus.LIVE
    selected, reason = reading
    assert selected is open_row and reason == reading.why
    assert rules.conductor_now([ended_newer]).status == rules.ConductorStatus.NO_ROW
    with world(tmp_path, monkeypatch) as w:
        for number, sid in enumerate((C, O, N), 1):
            w.session(sid)
            w.bind(sid, expect=number - 1)
            for state in ("starting", "open", "closed", "ended"):
                w.session(sid, state=state)
                resolved = w.seats.resolve(SCOPE, meta=w.meta, index_only=True)
                assert resolved.status.value == ("not_live" if state == "ended" else "live")
                assert resolved.session == (None if state == "ended" else sid)
                assert resolved.holder_state == state
                assert resolved.canonical == SCOPE
            w.session(sid)
        # Legacy YAML and its cached index copy disagree deliberately with SQLite.
        with w.store.write("meta") as tx:
            row = index.program(w.store, P)
            index.put_program(tx, {**row, "registry": [legacy_row(900, C)],
                                   "conductor": C, "conductor_n": 900})
        assert w.seats.resolve(SCOPE, meta=w.meta, index_only=True).session == N
        for cause in ("backend_unreadable", "session_not_indexed", "card_missing", "lifecycle_unknown"):
            saved = index.session(w.store, N)
            with w.store.write("meta") as tx:
                if cause == "backend_unreadable":
                    index.set_silent(tx, "antigravity", "The fixture backend is unreadable", now=NOW)
                elif cause == "session_not_indexed":
                    tx.execute("DELETE FROM meta_sessions WHERE id=?", (N,))
                else:
                    changes = dict(saved)
                    changes["facts"] = {} if cause == "card_missing" else {
                        **saved["facts"], "card1": {**saved["facts"]["card1"],
                                                   "process": {"state": "unknown"},
                                                   "turn": {"state": "unknown"}}}
                    changes["state"] = None
                    index.put_sessions(tx, [changes])
            pview = w.meta.program(P, index_only=True)
            current = rules.acting_conductor(pview)
            assert current.status == rules.ConductorStatus.UNKNOWN
            assert current.unknown_reason == cause
            resolved = w.seats.resolve(SCOPE, meta=w.meta, index_only=True)
            assert resolved.status == address.ResolveStatus.UNKNOWN and resolved.session is None
            held = w.room.holds(P, session=N, index_only=True)
            assert held["data"]["ok"] is None and held["error"]["code"] == "unknown_coverage"
            with w.store.write("meta") as tx:
                index.put_sessions(tx, [saved])
                index.set_cursor(tx, "antigravity", "0", now=NOW)
        # An unreadable Store cannot fall back to either YAML or the Manager pointer.
        real_read = w.store.read

        def unreadable(sql, *args, **kwargs):
            if "seats_tenures" in sql:
                raise StoreError("The fixture tenure store is unreadable")
            return real_read(sql, *args, **kwargs)

        monkeypatch.setattr(w.store, "read", unreadable)
        assert w.room.holds(P, session=N, index_only=True)["data"]["ok"] is None
        history = w.room.tenures(P, index_only=True)
        assert history["error"]["code"] == "unknown_coverage"
        resolved = w.seats.resolve(SCOPE, meta=w.meta, index_only=True)
        assert resolved.status == address.ResolveStatus.UNKNOWN and resolved.session is None
        assert w.wf.reads == [] and w.wf.writes == []


def test_address_resolve_redirects_retired_session_and_never_revives(tmp_path, monkeypatch):
    """P3.2 / F4: an ended actor is an address for its successor, never an actor to restart."""
    required(tenures, "bind")
    with world(tmp_path, monkeypatch) as w:
        for sid in (C, O, N):
            w.session(sid)
        w.bind(C, expect=0)
        w.bind(O, expect=1)
        with w.store.write("seats") as tx:
            tx.execute("UPDATE seats_tenures SET started_at=NULL, ended_at=NULL WHERE scope=?", (SCOPE,))
        for target in (C, f"session:{C}"):
            resolved = w.seats.resolve(target, meta=w.meta, index_only=True)
            assert (resolved.status.value, resolved.session, resolved.canonical) == ("live", O, SCOPE)
            assert resolved.redirect == (
                f"{C} is retired Conductor -001 of {P}; routed to current Conductor -002 ({O}).")
        assert address.tenure_of(w.store, C).number == 1
        tenures.end(w.store, w.roles, scope=SCOPE, role="conductor", expect=2, ending="ended")
        for target in (SCOPE, C, O):
            resolved = w.seats.resolve(target, meta=w.meta, index_only=True)
            assert resolved.status.value in ("unheld", "no_row", "not_live")
            assert resolved.session is None
        assert tenures.holder(w.store, w.roles, "conductor", scope=SCOPE) is None
        # The same session's open row wins across scopes despite NULL start times.
        w.bind(C, expect=0, number=3)
        assert address.tenure_of(w.store, C).number == 3


def test_room_tenures_and_holds_unified_over_seats_tenures(tmp_path, monkeypatch):
    """P3.4: full typed root Conductor history is read-only and shared by all callers."""
    required(Room, "tenure")
    with world(tmp_path, monkeypatch) as w:
        for sid in (C, O, N):
            w.session(sid)
        w.bind(C, expect=0, report_ap=REPORT, dock_ap="[ap:COND01]", record_dock_uuid="record-one")
        w.bind(O, expect=1, number=2)
        w.bind(N, expect=2, number=3)
        tenures.bind(w.store, w.roles, scope="", role="inbox", to=ADMIN, expect=0)
        statements = []
        with Store.reader(w.path) as reader:
            reader.db.set_trace_callback(statements.append)
            room = Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: NOW), clock=lambda: NOW)
            history = all_rows(room, P, limit=1)
            assert [(r["number"], r["sub_ordinal"]) for r in history] == [(3, ""), (2, ""), (1, "")]
            for item in history:
                assert FIELDS <= item.keys(), FIELDS - item.keys()
                assert item["scope"] == SCOPE and item["role"] == "conductor"
                assert item["briefs"] == BRIEFS and item["authority"] == AUTH
                assert item["entry_action"] == "resume" and item["human_present"] is False
                assert (item["model"], item["variant"]) == ("openai/gpt-6.1-sol", "high")
            first = room.tenure(P, 1)["data"]
            assert first["report_ap"] == REPORT and first["dock_ap"] == "[ap:COND01]"
            assert first["record_dock_uuid"] == "record-one" and first["version"] == 2
            assert room.tenure(P, 2)["data"]["session"] == O
            assert room.tenure(SCOPE, 3, role="conductor")["data"]["session"] == N
            assert room.holds(P, session=N, index_only=True)["data"]["ok"] is True
            retired = room.holds(SCOPE, session=C, index_only=True)
            assert retired["data"]["ok"] is False
            assert retired["data"]["refusal"] == f"You are retired: Conductor -003 holds {P}; end your turn."
            assert room.holds("role:inbox", session=ADMIN)["data"]["ok"] is True
            assert room.holder("inbox")["data"]["session"] == ADMIN
            assert room.holder(SCOPE, index_only=True)["data"]["session"] == N
            standing = room.tenures("inbox")["items"]
            assert len(standing) == 1 and standing[0]["scope"] == ""
            assert room.tenure(P, 900)["error"]["code"] == "not_found"
        assert not any(sql.lstrip().upper().startswith(
            ("BEGIN", "CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP")) for sql in statements)
        assert not any("json_extract" in sql.lower() for sql in statements)


def test_room_session_data_and_primary_holder_from_seats_tenures(tmp_path, monkeypatch):
    """P3.4: ownership projection changes source without changing session classification."""
    required(Room, "tenure")
    with world(tmp_path, monkeypatch) as w:
        w.session(C)
        w.session(O)
        w.session(ADMIN, program=None, kind="manager", title="Manager-Session-381-a")
        w.bind(C, expect=0, dock_ap="[ap:COND01]")
        w.bind(O, expect=1)
        tenures.bind(w.store, w.roles, scope="", role="primary", to=ADMIN, title="Manager-Session-380",
                     number=380, dock_ap="[ap:MGR380]", expect=0, source="backfill")
        tenures.bind(w.store, w.roles, scope="", role="primary", to=ADMIN, title="Manager-Session-381-a",
                     number=381, sub_ordinal="a", dock_ap="[ap:MGR381]", expect=0, source="backfill")
        inherited_keys = {
            "accounting_owner", "kind", "lifetime_class", "tenure", "conductor_n", "is_conductor",
            "generation", "account", "manager_session", "display", "prompt_drift", "context",
        }
        for sid, number, current in ((C, 1, False), (O, 2, True)):
            view = w.meta.session(sid, index_only=True)
            answer = w.room.session(sid, index_only=True)
            data = answer["data"]
            assert inherited_keys <= data.keys(), inherited_keys - data.keys()
            assert data["accounting_owner"] == view.accounting_owner
            assert data["kind"] == view.kind and data["lifetime_class"] == view.lifetime_class
            assert data["conductor_n"] == number and data["is_conductor"] is True
            assert data["tenure"] == {
                "scope": SCOPE, "role": "conductor", "number": number, "sub_ordinal": "", "current": current}
        holder = w.room.holder("primary")["data"]
        assert holder["session"] == ADMIN and holder["title"] == "Manager-Session-380"
        assert holder["number"] == 380 and holder["sub_ordinal"] == "" and holder["dock_ap"] == "[ap:MGR380]"
        manager = w.room.session(ADMIN, index_only=True)["data"]
        assert manager["manager_session"] is not None
        # A Conductor-shaped display title cannot reclassify an ordinary worker.
        worker = "ses_w4a_titled_worker"
        w.session(worker, kind="seat", title=f"{P}-999 Conductor")
        data = w.room.session(worker, index_only=True)["data"]
        assert data["kind"] == "seat" and data["is_conductor"] is False and data["tenure"] is None


def test_room_cli_tenure_verbs_and_holder_parity(tmp_path, monkeypatch, capsys):
    """P3.5 / F10: actual CLI dispatch, outbox snapshot and the post-commit close admission."""
    import oc_common
    import oc_room
    commands = oc_room.parser()._subparsers._group_actions[0].choices
    assert "tenure" in commands and "hand-over" in commands, "W4-A missing: Room tenure CLI verbs"
    with world(tmp_path, monkeypatch) as w:
        for sid in (C, O, ADMIN):
            w.session(sid, program=None if sid == ADMIN else P, kind="manager" if sid == ADMIN else "conductor")
        w.install_room(monkeypatch)
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *a, **k: w.wf)
        monkeypatch.setattr(oc_common, "Workflowy", lambda *a, **k: w.wf)

        def cli(*words, expected=0):
            code = oc_room.main([*words, "--json"])
            output = capsys.readouterr().out
            payloads = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
            assert payloads, output
            answer = payloads[-1]
            assert set(answer) == ENVELOPE and code == expected, (code, answer, output)
            return answer

        cli("tenure", "bind", SCOPE, C, "--expect", "0", "--authority", AUTH,
            "--brief", BRIEFS[0], "--no-human-present", "--model", "openai/gpt-6.1-sol",
            "--variant", "high", "--entry-action", "resume", "--dock-ap", "[ap:COND01]")
        assert w.store.read("SELECT COUNT(*) FROM msg_messages WHERE kind='notice'")[0][0] == 0
        ask = w.mail.send(key="w4a-cli-open-ask", kind="ask", sender="manager", recipient=SCOPE,
                          body="An actual handover snapshot must include this open ask.", authority="manager",
                          sender_actor="manager", sender_class="standing_role", author_kind="agent_steer",
                          when="now", program=P)
        assert not w.store.read("SELECT 1 FROM sqlite_master WHERE name='dk_decisions'")
        cli("tenure", "bind", SCOPE, O, "--expect", "1", "--expect-session", C)
        notice = w.store.read("SELECT * FROM msg_messages WHERE key=?", (f"handover:{SCOPE}:2",))
        assert len(notice) == 1 and str(ask["id"]) in notice[0]["body"]
        assert (notice[0]["recipient"], notice[0]["sender"], notice[0]["kind"]) == (SCOPE, SCOPE, "notice")
        assert "room program" in notice[0]["body"].splitlines()[-1] and P in notice[0]["body"].splitlines()[-1]
        closes = w.room.closes(session=C)["items"]
        assert closes and closes[-1]["mode"] == "handover", "Teardown must be admitted immediately after bind"
        holder = cli("holder", SCOPE, "--index-only")["data"]
        assert holder["session"] == O and holder["number"] == 2
        assert cli("tenure", SCOPE, "1")["data"]["session"] == C
        cli("tenure", "set-report", SCOPE, "--number", "1", "--report", REPORT, "--expected-version", "2")
        assert w.room.tenure(P, 1)["data"]["report_ap"] == REPORT
        cli("tenure", "set-report", SCOPE, "--number", "1", "--report", "[ap:NEWREP]",
            "--expected-version", "1", expected=5)
        cli("tenure", SCOPE, "900", expected=4)
        cli("tenure", "bind", SCOPE, N, "--expect", "1", expected=5)
        cli("tenure", "bind", "not a scope", N, expected=2)
        cli("tenure", "set-report", SCOPE, "--number", "1", "--report", "bad handle", expected=2)
        cli("tenure", "end", SCOPE, "--expect", "2", "--expect-session", O, "--ending", "sealed")
        assert w.room.tenure(P, 2)["data"]["ending"] == "sealed"
        cli("hand-over", "inbox", "--to", ADMIN, "--expect", "0")
        assert cli("holder", "inbox")["data"]["session"] == ADMIN
        cli("tenure", "backfill", "--dry-run")
        cli("tenure", "backfill", "--apply")


def test_keeper_invokes_mirror_reconcile_without_meta_writes(tmp_path, monkeypatch):
    """P8.5 / F6: a real pass repairs the root, then adopts a forward observation exactly once."""
    import oc_common
    import engine.keeper as keeper_module
    from engine.meta.feeds import MemoryClaude, MemoryHistory, MemoryJournal, MemoryOpenCode, MemoryRecords
    source = inspect.getsource(keeper_module)
    assert "reconcile_mirror" in source, "W4-A missing: Keeper has no mirror reconciliation hook"
    mirror_module = production_module("engine.seats.mirror")
    real_reconcile = required(mirror_module, "reconcile_mirror")
    with world(tmp_path, monkeypatch) as w:
        w.session(C)
        w.session(O)
        w.bind(C, expect=0)
        events, inside_meta = [], {"value": False}

        class Records(MemoryRecords):
            def root(self, handle):
                value = super().root(handle)
                if handle == P:
                    return {**(value or {}), "id": "program-root", "name": w.wf.names[P],
                            "note": w.wf.notes[P], "children": []}
                return value

            def registry(self, *args, **kwargs):
                raise AssertionError("Meta must observe raw root rows without a legacy registry reader")

        records = Records()
        records.roots[P] = {"id": "program-root", "name": w.wf.names[P], "note": w.wf.notes[P]}
        claude = MemoryClaude([{
            "id": C, "program": P, "role": "conductor", "owner": "host", "state": "ready",
            "busy": False, "generation": 1, "created": NOW - 100, "recency": NOW,
            "labels": {"kind": "conductor", "program": P, "lifetime_class": "conductor"}}])
        opencode = MemoryOpenCode([{
            "id": O, "agent": "conductor", "title": f"{P}-002 · successor",
            "metadata": {"kind": "conductor", "program": P, "lifetime_class": "conductor"},
            "time": {"created": (NOW - 50) * 1000, "updated": NOW * 1000}}])
        feeds = {"claude": claude, "opencode": opencode,
                 "journal": MemoryJournal(), "records": records, "history": MemoryHistory()}
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *a, **k: w.wf)
        monkeypatch.setattr(oc_common, "Workflowy", lambda *a, **k: w.wf)
        w.wf.before_write = lambda: (
            pytest.fail("Meta wrote Workflowy") if inside_meta["value"] else events.append("mirror write"))
        real_step = Meta.step

        @functools.wraps(real_step)
        def meta_step(instance, *args, **kwargs):
            events.append("Meta step")
            before = w.rows()
            inside_meta["value"] = True
            try:
                return real_step(instance, *args, **kwargs)
            finally:
                inside_meta["value"] = False
                assert w.rows() == before, "Meta must never write Seats"
                events.append("Meta returned")

        @functools.wraps(real_reconcile)
        def observed(*args, **kwargs):
            assert not inside_meta["value"]
            events.append("reconcile")
            return real_reconcile(*args, **kwargs)

        monkeypatch.setattr(Meta, "step", meta_step)
        monkeypatch.setattr(mirror_module, "reconcile_mirror", observed)
        for name, value in vars(keeper_module).copy().items():
            if value is real_reconcile:
                monkeypatch.setattr(keeper_module, name, observed)
        keeper = keeper_module.Keeper(
            w.store, w.seats, boot_at=None, clock=lambda: NOW,
            world={"meta": {"feeds": feeds, "snapshot": lambda: (None, [])}, "wf": w.wf,
                   "workflowy": w.wf, "ready": lambda: "Offline fixture: no recovery",
                   "gone": lambda sid: False,
                   "seats": {"holder_live": lambda sid: True,
                             "recover": {"alive": lambda sid: (True, "Fixture session", None),
                                         "wall": lambda *a: None}}})
        monkeypatch.setattr(keeper.mail, "spawn", lambda *a, **k: None)
        first = keeper.run_pass(NOW)
        assert events.count("reconcile") == 1, first
        assert events.index("Meta returned") < events.index("reconcile")
        assert [r["number"] for r in raw_interface(w.wf.notes[P])["sessions"]] == [1]
        events.clear()
        w.wf.notes[P] = root_note([legacy_row(2, O)])
        keeper.run_pass(NOW + 5)
        assert events.count("reconcile") == 1
        current = tenures.holder(w.store, w.roles, "conductor", scope=SCOPE)
        assert (current.number, current.session, current.source) == (2, O, "workflowy_adopted")
        assert len(raw_interface(w.wf.notes[P])["sessions"]) <= 2
        assert w.wf.writes and all(params["node_handle"] == P for _, _, params in w.wf.writes)
        retired = w.room.closes(session=C)["items"]
        assert any(row["mode"] == "handover" for row in retired), (
            "Keeper must recover a committed tenure whose immediate teardown did not run")
        before = w.rows()
        w.wf.notes[P] = root_note([legacy_row(1, C)])
        conflict_pass = keeper.run_pass(NOW + 10)
        assert w.rows() == before and "mirror_conflict" in json.dumps(conflict_pass, default=str)


def test_socket_partition_and_leg_provenance_are_preserved(tmp_path, monkeypatch):
    """Preservation: W2-A's three socket dispositions remain disjoint after the tenure cutover."""
    from test_w2a_worker_crash import Facts, PROGRAM, SOCKET
    with world(tmp_path, monkeypatch) as w:
        facts = Facts(store=w.store)
        facts.socket_bound, facts.program_owned, facts.open_leg = True, False, True
        live = address.resolve(w.seats, f"socket:{SOCKET}", meta=facts, index_only=True)
        assert live.status.value == "live" and live.session == facts.sid and live.leg_id == "P5 line:7"
        facts.open_leg = False
        landed = address.resolve(w.seats, f"socket:{SOCKET}", meta=facts, index_only=True)
        assert landed.status.value == "landed" and landed.session is None
        facts.unknown = True
        unknown = address.resolve(w.seats, f"socket:{SOCKET}", meta=facts, index_only=True)
        assert unknown.status.value == "unknown" and unknown.session is None
        facts.unknown = False
        # Explicit no-redirect and wake flags do not make a landed worker an actor.
        no_redirect = address.resolve(w.seats, f"socket:{SOCKET}", meta=facts, index_only=True,
                                      no_redirect=True, wake_landed=False)
        assert no_redirect.status.value == "landed" and no_redirect.session is None


def test_engine_isolation_guards_still_bite_on_planted_violations(tmp_path, monkeypatch):
    """Preservation: the existing guards themselves must reject actual counterexamples."""
    from engine.store import WriteRefused
    from test_engine_guards import (
        foreign_writes, meta_imports_control, meta_writes_workflowy, seats_imports_meta_or_switchboard,
    )
    engine = tmp_path / "planted-engine"
    (engine / "seats").mkdir(parents=True)
    (engine / "meta").mkdir()
    (engine / "seats" / "planted.py").write_text("import engine.msg\n", encoding="utf-8")
    (engine / "meta" / "planted.py").write_text(
        "from engine.seats import Seats\n"
        "async def mutate(wf, store):\n"
        "    await wf.call('node', 'edit', {'node_handle': '[ap:P]'},)\n"
        "    with store.write('seats') as tx:\n"
        "        tx.execute('DELETE FROM seats_tenures')\n", encoding="utf-8")
    assert seats_imports_meta_or_switchboard(engine)
    assert meta_imports_control(engine) and meta_writes_workflowy(engine) and foreign_writes(engine)
    with world(tmp_path, monkeypatch) as w:
        with pytest.raises(WriteRefused):
            with w.store.write("meta") as tx:
                tx.execute("DELETE FROM seats_tenures")
