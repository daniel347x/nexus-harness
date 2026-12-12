"""Offline doorbell inventory checks for both Manager kinds. No native processes, real hosts, sends or waits."""
import json
import os
from types import SimpleNamespace

import pytest

import oc_doorbells as db


M = "cc-11111111-1111-4111-8111-111111111111"
OTHER = "cc-22222222-2222-4222-8222-222222222222"
FORK = "cc-33333333-3333-4333-8333-333333333333"
LIFT = "cc-44444444-4444-4444-8444-444444444444"
COND = "cc-55555555-5555-4555-8555-555555555555"
NEXT = "ses_successor"
SEAT = "ses_quick"

# OpenCode Managers, their forks and a non-Manager session.
OP = "ses_99999999"
OP2 = "ses_88888888"
OP_FORK = "ses_aaaaaaa1"
OP_SECOND = "ses_aaaaaaa2"


def record(eid=M, role="Manager", **extra):
    return {"execution_id": eid, "native_uuid": eid[3:], "role": role,
            "owner": "host", "state": "ready", "generation": 1, "labels": {},
            "first_launched_at": 100, "last_input_uuid": "input", "native_session_state": "idle",
            "background_level_known": True, **extra}

@pytest.mark.parametrize("phase,expected", [("done", False), ("running", True), ("waiting", True), ("unknown", None)])
def test_doorbell_window_uses_canonical_work_not_process_or_admission(phase, expected):
    from fixtures.w1_fixtures import make_card1
    row = record(FORK)
    row.update(id=FORK, version=1, record_rowid=2, session_rowid=2, resident=True,
               card1=make_card1(FORK, phase=phase))
    assert db._work_live(row) is expected
    row["session_rowid"] = 3
    assert db._work_live(row) is None


def task(command, tool="tool1", **extra):
    return {"task_id": "t1", "run_id": "r1", "tool_use_id": tool, "started_at": 100,
            "task_type": "local_bash", "tool_input": {"name": "Bash", "command": command}, **extra}


def session(sid, **md):
    return {"id": sid, "title": "Work", "metadata": md, "time": {"created": 100000}}


def oc_session(sid, title="Manager-Session-225-a", agent="manager", parent=None, created=100000,
               directory="/mnt/e/x/manager-sessions", metadata=None):
    """One OpenCode session as the API lists it: a root Manager unless a test says otherwise."""
    return {"id": sid, "title": title, "agent": agent, "parentID": parent,
            "metadata": {} if metadata is None else metadata,
            "location": {"directory": directory}, "time": {"created": created}}


def oc_fork(sid=OP_FORK, title="Fix the doorbell", source=OP, created=100050, **md):
    """One OpenCode Manager fork: the labels the one-call path stamps."""
    return {"id": sid, "title": f"Manager-Session-225-a ▸ ⚡ quick fork worker · {title}",
            "agent": "quick-ds41-flash",
            "metadata": {"kind": "fork", "quick": True, "fork_source": "manager", "forked_from": source,
                         "fork_mode": "background", **md},
            "time": {"created": created}}


def shell_info(session_id, shell_id="sh_1", command="bash oc.sh seat wait ses_fork --max 540", started=1000100,
               status="running"):
    return {"id": shell_id, "status": status, "command": command, "cwd": "/mnt/e/x", "metadata": {"sessionID": session_id},
            "time": {"started": started}}


def scopes(*rows):
    return db.manager_scopes(rows, {M[3:]: "Manager-Session-226", OTHER[3:]: "Manager-Session-225"})


class Host:
    socket_path = "/not-a-host/socket"
    health = {"seat_interface": 1, "antigravity_interface": 1, "antigravity_operations": ["select"]}

    def __init__(self, rows=(), full=None):
        self.rows, self.calls = list(rows), []
        self.full = dict(full or {})     # tool_use_id → the host's own background_task_input answer

    def retained(self, params):
        """The host's table answer: an explicit ``full`` row, else a row the double builds from the task's exposed
        command (the real host reads only its own table; this fake keeps the command under ``tool_input``)."""
        if params.get("tool_use_id") in self.full:
            return self.full[params["tool_use_id"]]
        for row in self.rows:
            for tid, item in (row.get("background_tasks") or {}).items():
                if params.get("tool_use_id"):
                    if item.get("tool_use_id") != params["tool_use_id"]:
                        continue
                elif (params.get("task_id"), params.get("run_id")) != (tid, item.get("run_id")):
                    continue
                lean = item.get("tool_input") or {}
                if not isinstance(lean.get("command"), str):
                    return {"available": False, "input": None, "oversize": False}
                return {"available": True, "oversize": False, "input": {
                    "sid": row["native_uuid"], "generation": row.get("generation"),
                    "tool_use_id": item.get("tool_use_id"), "task_id": tid, "run_id": item.get("run_id"),
                    "tool_name": lean.get("name") or "Bash", "oversize": 0, "created_at": 0,
                    "input_raw": json.dumps({"command": lean["command"]})}}
        return {"available": False, "input": None, "oversize": False}

    def call(self, method, *, wait=None, **params):
        if method == "antigravity":
            assert params == {"operation": "select", "by": "role", "value": "Manager"}
            return {"store": "fixture store", "rows": []}
        # Any accidental launch, observer_inventory (which writes), register, send, or control fails. The question
        # verbs are answered as an older host does (items 55-56), so the client helpers take their old way.
        if method in ("session", "live", "inventory", "changes", "quota", "seat_facts"):
            assert wait is False
            from claude_headless.client import HostError
            raise HostError("ValueError: unknown method", code="unknown_method")
        assert method in ("list", "state", "background_task_input", "health")
        if method in ("list", "background_task_input"):
            assert wait is False          # read-only inventory calls: one fast attempt, never a host restart's wait
        self.calls.append((method, params))
        if method == "list":
            # The selection it is asked, as the host's own list_view answers it; paged summaries only, and never every
            # record (`all` only narrowed by role: the inventory-by-role question's old-host answer).
            from claude_headless.host import list_view
            assert params.get("summary") is True and params.get("paged") is True
            assert not params.get("all") or params.get("role"), "a whole-inventory read"
            return list_view(self.rows, params)
        if method == "state":
            return next(r for r in self.rows if r["execution_id"] == params["execution_id"])
        if method == "background_task_input":
            return self.retained(params)
        return {"protocol_version": 1}

@pytest.fixture(autouse=True)
def room_work_for_legacy_render_fixtures(monkeypatch):
    """Main-render fixtures supply Room truth explicitly; they never open the real engine or another service."""
    import oc_view_now
    def inventory(*args, **kwargs):
        active, coverage = {}, {b: "ok" for b in ("claude", "opencode", "antigravity")}
        try:
            host = db.oc_backend.connect()
            for row in getattr(host, "rows", ()):
                if row.get("primary_turn_open") or row.get("native_session_state") == "running" or row.get("background_tasks"):
                    active[row["execution_id"]] = {"id": row["execution_id"]}
        except Exception:
            coverage["claude"] = "silent"
        try:
            for sid in db.oc_get("/api/session/active", timeout=20) or ():
                active[sid] = {"id": sid}
        except Exception:
            coverage["opencode"] = "silent"
        return {"ok": True, "active": active, "coverage": coverage, "notes": []}
    monkeypatch.setattr(oc_view_now, "room_inventory", inventory)


def _room_evidence(monkeypatch, records=(), sessions=(), active=()):
    """Publish isolated real indexed cards beside native task and provenance transports."""
    import oc_meta
    from engine.meta import Meta, rules
    from engine.seats import Seats
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store

    def open_meta(**kwargs):
        rows = []
        for rec in records:
            sid = rec["execution_id"]
            phase = ("running" if rec.get("native_session_state") == "running" else
                     "waiting" if rec.get("background_tasks") else "done")
            labels = rec.get("labels") or {}
            rows.append({"id": sid, "backend": rules.backend_of(sid), "program": rec.get("program"),
                "created": rec.get("first_launched_at") or T0, "recency": rec.get("first_launched_at") or T0,
                "facts": {**rec, "card1": make_card1(sid, phase=phase, program=rec.get("program"),
                                                   parent=rec.get("parent"), labels=labels)}})
        for s in sessions:
            sid = s["id"]
            md = s.get("metadata") or {}
            rows.append({"id": sid, "backend": "opencode", "program": md.get("program"),
                "created": (s.get("time") or {}).get("created", 0) / 1000, "recency": T0,
                "facts": {**s, "card1": make_card1(sid, phase="running" if sid in active else "done",
                                                 program=md.get("program"), labels=md)}})
        store = make_meta_store(sessions=rows)
        return Meta(store, Seats(store), feeds={}, clock=lambda: T0)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)


@pytest.mark.parametrize("command,kind,target", [
    ("bash /repo/scripts/oc.sh seat wait ses_quick --max 3000 2>&1 | tail -12", "seat wait", SEAT),
    ("timeout 3600 bash /repo/scripts/oc.sh seat wait --socket '[ap:JOB123]' --max 3000", "seat wait", "[ap:JOB123]"),
    (f"bash oc_seat.sh wait --forklift {LIFT} --doorbell program --max 3000", "fork wait", LIFT),
    # F1's re-arm for every fork: --fork (the flag may also follow the id).
    (f"bash oc.sh seat wait --fork {LIFT} --max 3000", "fork wait", LIFT),
    (f"bash oc.sh seat wait {LIFT} --fork --max 3000", "fork wait", LIFT),
    ("env TZ=UTC bash oc.sh timer 30m --label 'Quota check'", "timer", "30m --label Quota check"),
    ("bash -lc 'bash oc.sh seat wait ses_quick --max 3000'", "seat wait", SEAT),
    ("while true; do bash oc.sh seat wait ses_quick --max 3000; done", "seat wait", SEAT),
    ("python3 -X utf8 /repo/scripts/oc_seat.py wait ses_quick", "seat wait", SEAT),
    # A seat's own --session stamp may precede its subcommand (before and after the seat script mapping).
    ("bash oc.sh seat --session 227-a wait ses_quick --max 3000", "seat wait", SEAT),
    ("timeout 3600 bash oc.sh seat --session=227-a wait --forklift " + LIFT, "fork wait", LIFT),
    ("python3 oc_seat.py --session 227-a wait ses_quick", "seat wait", SEAT),
    ("bash oc.sh seat --session 227-a wait --socket '[ap:JOB123]'", "seat wait", "[ap:JOB123]"),
])
def test_commands(command, kind, target):
    call, = db.command_calls(command)
    assert (call["kind"], call["target"]) == (kind, target)
    assert call.get("fork") == (target if kind == "fork wait" else None)


def test_session_stamped_fork_call_and_timer_are_recognized():
    call, = db.command_calls("bash oc.sh seat --session 227-a quick --fork-self --forklift --title 'Fix it'")
    assert (call["kind"], call["title"], call["fork_self"]) == ("fork call", "Fix it", True)   # the hint is no kind
    # An example inside quotes stays a mention, stamped or not.
    assert db.command_calls("echo 'oc.sh seat --session 227-a wait ses_x'") == []


@pytest.mark.parametrize("command", [
    "echo 'bash oc.sh seat wait ses_quick'", "printf '%s' 'oc.sh timer 1h'", "cat /tmp/oc.sh",
    "bash oc.sh seat quick --title 'example --fork-self'", "bash oc.sh timer 'unterminated",
    "bash oc.sh seat --session 227-a --title 'wait ses_x'",
])
def test_mentions_are_not_executed_calls(command):
    assert db.command_calls(command) == []


def test_scopes_use_own_stamps_not_names_or_other_sessions_stamps_or_shared_config():
    rows = [record(labels={"manager_session": "226"}), record(OTHER, labels={"manager_session": "225"}),
            record(FORK, "worker", forked_from=M, labels={"kind": "fork", "manager_session": "226"})]
    actual = db.manager_scopes(rows, {M[3:]: "Renamed Manager", OTHER[3:]: "Other Manager"})
    assert actual[M]["numbers"] == {"226"} and actual[OTHER]["numbers"] == {"225"}
    # An unstamped Manager with only a Manager-Session-N display name stays unknown (never parsed from title/name).
    unstamped = [record(), record(FORK, "worker", forked_from=M, labels={"kind": "fork", "manager_session": "226"})]
    assert db.manager_scopes(unstamped, {M[3:]: "Manager-Session-226"})[M]["numbers"] == set()
    host = Host(rows)
    args = SimpleNamespace(all=False, session="0226", manager=None)
    assert db.select_managers(args, host, rows, actual, {}) == ([M], {"226"})
    args.session, args.manager = None, "cc-11111111"
    assert db.select_managers(args, host, rows, actual, {}) == ([M], {"226"})
    args.manager = None
    assert db.select_managers(args, host, rows, actual, {"CC_CONTEXT_EXECUTION_ID": M}) == ([M], {"226"})
    with pytest.raises(ValueError, match="no calling Manager"):
        db.select_managers(args, host, rows, actual, {})


def test_renamed_manager_number_uses_typed_stamp_never_transcript_prose():
    r = record(native_transcript_path_expected="/host/manager.jsonl", labels={"manager_session": "226"})
    actual = db.manager_scopes([r], {M[3:]: "A renamed conversation"}, lambda _: "Manager-Session-999")
    assert actual[M]["numbers"] == {"226"}
    assert actual[M]["title"] == "A renamed conversation"
    # Without a typed stamp, transcript prose does not invent a number.
    bare = record(native_transcript_path_expected="/host/manager.jsonl")
    assert db.manager_scopes([bare], {M[3:]: "A renamed conversation"}, lambda _: "Manager-Session-226")[M]["numbers"] == set()


def test_manager_scopes_read_typed_session_numbers_without_parsing_display_names(monkeypatch, capsys):
    # App-launched Manager: host record has labels=None, typed number lives in SessionNames.manager_sessions().
    app_row = record(labels=None)
    actual = db.manager_scopes([app_row], {M[3:]: "Renamed display title"}, session_numbers={M[3:]: "0363"})
    assert actual[M]["numbers"] == {"363"} and actual[M]["title"] == "Renamed display title"
    # Sub-session letters normalize too; host labels.manager_session still wins over SessionNames.
    sub_row = record(OTHER, labels=None)
    stamped_row = record(labels={"manager_session": "364"})
    both = db.manager_scopes([stamped_row, sub_row], {}, session_numbers={M[3:]: "363", OTHER[3:]: "363-A"})
    assert both[M]["numbers"] == {"364"} and both[OTHER]["numbers"] == {"363-a"}
    # A display name alone with no typed entry stays unknown (no title regex).
    assert db.manager_scopes([app_row], {M[3:]: "Manager-Session-363"}, session_numbers={})[M]["numbers"] == set()
    # End-to-end through db.main(): SessionNames().manager_sessions() wires into --session lookup.
    host = Host([record(labels=None)])
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(db, "oc_list", lambda path, **kw: [])
    monkeypatch.setattr(db, "oc_get", lambda path, **kw: {})
    import sys
    sys.path.append(str(db.REPO / "transcription-pane"))
    from claude_launch import SessionNames
    monkeypatch.setattr(SessionNames, "all", lambda _: {M[3:]: "Manager-Session-363"})
    monkeypatch.setattr(SessionNames, "manager_sessions", lambda _: {M[3:]: "363"})
    _room_evidence(monkeypatch, host.rows)
    assert db.main(["--session", "363"], environ={}) == 0
    assert M in capsys.readouterr().out


def test_only_selected_live_host_tasks_count_and_unknown_input_is_visible():
    rows = [record(background_tasks={"t1": task("bash oc.sh seat wait ses_quick"),
                                     "mystery": {"task_type": "local_bash", "description": "opaque task"}}),
            record(OTHER, background_tasks={"t2": task("bash oc.sh timer 1h")})]
    bells, notes = db.live_tasks(Host(rows), [M], scopes(*rows), rows)
    assert len(bells) == 2 and not notes
    output = db.render([M], scopes(*rows), bells, [], [], notes, 165)
    assert output.startswith("2 doorbells live · 0 started sessions unwatched")
    assert "ses_quick" in output and "age 1m05s" in output and "target unavailable" in output
    assert "t2" not in output and "no confirmed matching doorbell" in output
    rows[0]["owner"] = "gone"
    bells, notes = db.live_tasks(Host(rows), [M], scopes(*rows), rows)
    assert not bells and "not counted live" in notes[0]


def test_the_hosts_retained_input_classifies_and_the_lean_projection_never_does():
    r = record()
    t = task("x" * 1024)
    h = Host([r], full={"tool1": {"available": True, "oversize": False, "input": {
        "sid": M[3:], "generation": 1, "tool_use_id": "tool1", "task_id": "t1", "run_id": "r1",
        "tool_name": "Bash", "oversize": 0, "created_at": 0,
        "input_raw": json.dumps({"command": "bash oc.sh seat wait ses_quick --max 3000"})}}})
    source, command, note = db.task_input(h, r, t)
    assert not note and source["name"] == "Bash"
    assert db.command_calls(command)[0]["target"] == SEAT
    assert h.calls[0][0] == "background_task_input" and h.calls[0][1]["tool_use_id"] == "tool1"


def test_no_retained_input_claims_no_coverage_never_a_cropped_command():
    command = "bash oc.sh seat wait ses_quick " + " " * 1024
    r = record(background_tasks={"t1": task(command)})
    bells, _ = db.live_tasks(Host([r], full={"tool1": {"available": False, "input": None, "oversize": False}}),
                             [M], scopes(r), [r])
    assert bells[0]["command"] is None and not bells[0]["targets"] and "not exposed" in bells[0]["note"]


def test_an_oversize_input_is_explicitly_unavailable_never_a_cropped_command():
    r = record(background_tasks={"t1": task("bash oc.sh seat wait ses_quick")})
    oversize = {"available": False, "oversize": True,
                "input": {"tool_name": "Bash", "input_raw": None, "oversize": 1}}
    bells, _ = db.live_tasks(Host([r], full={"tool1": oversize}), [M], scopes(r), [r])
    assert bells[0]["command"] is None and not bells[0]["targets"] and "oversize" in bells[0]["note"]


def test_fork_call_joins_exact_tool_id_not_title_and_none_is_unwatched():
    fork = record(FORK, "worker", forked_from=M, labels={"kind": "fork", "fork_call": "tool1"})
    r = record(background_tasks={"task": task("bash oc.sh seat quick --fork-self --title X")})
    rows = [r, fork]
    bells, _ = db.live_tasks(Host(rows), [M], scopes(*rows), rows)
    assert bells[0]["targets"][0]["target"] == bells[0]["targets"][0]["fork"] == FORK   # a fork's bell, no hint needed
    fork["labels"]["fork_call"] = "some-other-call"
    bells, _ = db.live_tasks(Host(rows), [M], scopes(*rows), rows)
    assert not bells[0]["targets"] and "not yet exposed" in bells[0]["description"]
    fork["labels"]["fork_call"] = "tool1"
    r["background_tasks"]["task"]["tool_input"]["command"] += " --doorbell none"
    bells, _ = db.live_tasks(Host(rows), [M], scopes(*rows), rows)
    assert not bells[0]["targets"]


def test_fork_program_coverage_never_follows_full_program_or_successor():
    s = session(COND, kind="conductor", program="[ap:PROG12]", launched_by=LIFT, quick_program=True)
    successor = session(NEXT, kind="conductor", program="[ap:PROG12]")
    bell = {"targets": [{"target": LIFT, "fork": LIFT, "mode": "launch"}]}
    assert not db.covered(bell, s, [s, successor])
    bell["targets"][0]["mode"] = "program"
    rows = [{"id": COND, "quick": True, "ignited": False}]
    assert db.program_targets([bell], lambda _: (rows, None)) == []
    assert not db.covered(bell, s, [s])
    rows[0]["ignited"] = True
    db.program_targets([bell], lambda _: (rows, None))
    assert db.covered(bell, s, [s, successor])
    assert not db.covered(bell, successor, [s, successor])
    bell["targets"][0].pop("program_target")
    rows[0]["quick"] = False
    db.program_targets([bell], lambda _: (rows, None))
    assert not db.covered(bell, s, [s])
    rows[0]["quick"] = True
    db.program_targets([bell], lambda _: ([*rows, {"id": "ses_second", "quick": True, "ignited": True}], None))
    assert not db.covered(bell, s, [s])   # two launches ring at the fork's end: no program coverage
    db.program_targets([bell], lambda _: ([*rows, {"id": "ses_second", "quick": True, "ignited": False}], None))
    assert db.covered(bell, s, [s])       # fork_wait counts ignited Conductors only
    assert "UNKNOWN" in db.program_targets([bell], lambda _: (rows, "backend unavailable"))[0]


def test_program_coverage_asks_the_host_only_about_forks_the_listing_shows_launched():
    """The doorbell listing joins launched_by over the sessions it holds first: a fork no Conductor names costs no
    launched_conductors call (one host lookup per fork would be one per row)."""
    ss = [session(FORK, kind="fork", forked_from=M),
          session(COND, kind="conductor", program="[ap:PROG12]", launched_by=LIFT, quick_program=True),
          session(SEAT, kind="seat", launched_by=FORK)]          # only a Conductor's launched_by counts
    assert db.launched_by(ss) == {LIFT}
    bells = [{"targets": [{"target": FORK, "fork": FORK, "mode": "auto"}]},
             {"targets": [{"target": LIFT, "fork": LIFT, "mode": "auto"}]}]
    asked = []
    db.program_targets(bells, lambda fork: (asked.append(fork), ([{"id": COND, "quick": True, "ignited": True}], None))[1],
                       db.launched_by(ss))
    assert asked == [LIFT]
    assert "program_target" not in bells[0]["targets"][0] and bells[1]["targets"][0]["program_target"] == COND


def test_a_programs_sessions_are_metas_members_asked_of_the_host_by_id(monkeypatch, capsys):
    """M9 (spec VXED27 §5): the sessions a named program adds to the listing are Meta's members (the real Meta,
    meta_over), asked of the host by id in one indexed question, never by the host's own program column: an unstamped
    session the program's registry binds is in; a program Meta cannot answer whole is said, never read as none."""
    import oc_meta
    from test_engine_meta import card, meta_over
    p, worker, bound = "[ap:PROG12]", "cc-66666666-6666-4666-8666-666666666666", "cc-77777777-7777-4777-8777-777777777777"
    rows = [record(COND, role="conductor", program=p), record(worker, role="seat", program=p),
            record(bound, role="seat", labels={"title": "an unstamped Conductor"})]
    registry = [{"number": n, "execution": {"backend": "claude", "id": sid}} for n, sid in ((1, COND), (2, bound))]
    meta = meta_over(roots={p: {"name": f"{p} Demo", "note": "", "registry": registry}},
                     claude=[card(COND, program=p), card(worker, program=p), card(bound, program=None)])
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta)
    from oc_claude_view import observer_call
    host = Host(rows)
    found = db.related_records(observer_call(host), [rows[0]], programs=["PROG12"])
    assert [r["execution_id"] for r in found] == [COND, worker, bound]
    assert [m for m, _ in host.calls] == ["list"]                     # one indexed question, by id
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta_over(claude=[card(COND, program=p)], silent=("claude",)))
    assert [r["execution_id"] for r in db.related_records(observer_call(Host(rows)), [rows[0]], programs=[p])] == [COND]
    assert "Meta could not answer [ap:PROG12] whole" in capsys.readouterr().err


@pytest.mark.parametrize("command,mode", [(f"bash oc.sh seat wait --forklift {LIFT} --max 3000", "auto"),
                                          (f"bash oc.sh seat wait --fork {LIFT} --max 3000", "auto"),
                                          (f"bash oc.sh seat wait --fork {LIFT} --doorbell launch", "launch"),
                                          ("bash oc.sh seat quick --fork-self --forklift --title X", "auto"),
                                          ("bash oc.sh seat quick --fork-self --title X", "auto")])
def test_any_fork_doorbell_defaults_to_auto_which_may_wait_for_its_quick_program(command, mode):
    """Since F1 every fork's bell may wait on the one quick program it launched, with or without the hint."""
    (call,) = db.command_calls(command)
    assert call["mode"] == mode
    s = session(COND, kind="conductor", program="[ap:PROG12]", launched_by=LIFT, quick_program=True)
    bell = {"targets": [{"target": LIFT, "fork": LIFT, "mode": mode}]}
    db.program_targets([bell], lambda _: ([{"id": COND, "quick": True, "ignited": True}], None))
    assert db.covered(bell, s, [s]) is (mode == "auto")


def test_a_watch_whose_stop_a_fork_doorbell_claimed_says_so():
    s = session(FORK, kind="fork", forked_from=M)
    inbox = {"keeper": {"live": True, "pid": 4242, "why": ""},
             "watches": [{"key": COND, "program": "[ap:PROGQ1]", "target": COND, "state": "open", "waiting": True,
                          "claimed_by": LIFT}]}
    output = db.render([M], scopes(record()), [], [], [s], [], 165, [], inbox=inbox)
    assert (f"  [ap:PROGQ1] · {COND} · open · the keeper looks at it · its stop goes to fork {LIFT}'s doorbell"
            in output)


def test_started_both_backends_and_successors_excludes_program_workers_and_helpers():
    # The hint decides nothing ([ap:NO3P6I] §2.2): FORK carries it and launched nothing; LIFT launched without it.
    ss = [session(FORK, kind="fork", forked_from=M, forklift=True), session(LIFT, kind="fork", forked_from=M),
          session(COND, kind="conductor", launched_by=LIFT, program="[ap:PROG12]", quick_program=True),
          session(NEXT, kind="conductor", program="PROG12"),
          session(SEAT, kind="seat", quick=True, manager_session="226", socket="[ap:SOCK12]"),
          session("ses_old", kind="seat", quick=True, manager_session="225"),
          session("ses_helper", kind="helper", quick=True, manager_session="226", parent_seat=SEAT),
          session("ses_worker", kind="seat", quick=True, manager_session="226", program="[ap:PROG12]")]
    found = db.started_sessions(ss, [M], {"226"}, {s["id"] for s in ss} - {COND}, set())
    assert {i["session"]["id"] for i in found} == {FORK, LIFT, NEXT, SEAT}
    kinds = {i["session"]["id"]: i["kind"] for i in found}
    assert (kinds[FORK], kinds[LIFT]) == ("fork", "forklift")
    bell = {"manager": M, "id": "t1", "targets": [{"target": "[ap:SOCK12]", "socket": True}],
            "task": {"started_at": 100}, "kind": "seat wait", "label": "", "note": ""}
    output = db.render([M], scopes(record()), [bell], found, ss, [], 165)
    assert output.startswith("1 doorbells live · 3 started sessions unwatched")
    assert f"re-arm: oc.sh seat wait --fork {FORK} --max 3000" in output
    assert f"re-arm: oc.sh seat wait --fork {LIFT} --max 3000" in output
    assert f"re-arm: oc.sh seat wait {NEXT} --max 3000" in output
    assert f"re-arm: oc.sh seat wait {SEAT}" not in output


def test_label_selector_keeps_forks_and_their_programs_without_a_mapped_manager():
    ss = [session(LIFT, kind="fork", forked_from=M, manager_session="226"),
          session(COND, kind="conductor", launched_by=LIFT, program="[ap:PROG12]", quick_program=True)]
    found = db.started_sessions(ss, [], {"226"}, {LIFT, COND}, set(), label_scope=True)
    assert {i["session"]["id"] for i in found} == {LIFT, COND}


def test_wait_targets_resolve_prefixes_bare_uuid_and_socket_aliases():
    r = record(FORK, "worker")
    ss = [session(FORK), session(SEAT, socket="[ap:job123]")]
    bells = [{"targets": [{"target": "cc-33333333"}], "note": ""},
             {"targets": [{"target": FORK[3:]}], "note": ""},
             {"targets": [{"target": "ap:job123", "socket": True}], "note": ""},
             {"targets": [{"target": "ses_qui"}], "note": ""}]
    db.normalize_targets(bells, Host([r]), [r], ss)
    assert db.covered(bells[0], ss[0], ss) and db.covered(bells[1], ss[0], ss)
    assert db.covered(bells[2], ss[1], ss) and db.covered(bells[3], ss[1], ss)


def test_unknown_ownership_is_labelled_not_claimed_running():
    r = record(FORK, "worker", owner="unknown", state="ownership_unknown", forked_from=M,
               labels={"kind": "fork"})
    ss = db.sessions_from([r], [])
    found = db.started_sessions(ss, [M], set(), {FORK}, set())
    output = db.render([M], scopes(record()), [], found, ss, [], 165)
    assert "liveness unknown" in output and "· unknown" in output


def test_queued_inbox_starts_and_unreadable_inbox_are_not_silently_idle():
    ss = [session(SEAT), session("ses_idle"), session("ses_unreadable"), session(FORK)]
    def inbox(sid):
        if sid == "ses_unreadable":
            raise OSError("offline")
        return [{"id": "msg_pending"}] if sid == SEAT else []
    pending, notes = db.queued_starts(ss, set(), inbox)
    assert pending == {SEAT, "ses_unreadable"}
    assert ss[0]["doorbell_activity"] == "queued" and ss[2]["doorbell_activity"] == "unknown"
    assert "inbox UNKNOWN" in notes[0]


def test_empty_inventory_is_explicit():
    output = db.render([M], scopes(record()), [], [], [], [], 165)
    assert output.startswith("0 doorbells live · 0 started sessions unwatched")
    assert output.count("(none)") == 2


def test_another_managers_doorbell_counts_as_watched_without_showing_it_as_ours():
    s = session(FORK, kind="fork", forked_from=M)
    item = {"session": s, "kind": "fork", "via": M}
    bell = {"manager": OTHER, "id": "other-task", "targets": [{"target": FORK}]}
    output = db.render([M], scopes(record()), [], [item], [s], [], 165, [bell])
    assert output.startswith("0 doorbells live · 0 started sessions unwatched")
    assert f"watched · {OTHER}/other-task" in output and "re-arm:" not in output


def test_the_engines_watches_are_listed_never_registered_and_what_it_watches_counts_as_watched():
    s = session(FORK, kind="fork", forked_from=M)
    item = {"session": s, "kind": "fork", "via": M}
    rang = 1_795_000_000
    inbox = {"keeper": {"live": True, "pid": 4242, "why": ""},
             "watches": [{"key": FORK, "program": "[ap:PROGQ1]", "target": FORK, "state": "open", "waiting": True},
                         {"key": "PROGF1", "program": "[ap:PROGF1]", "target": "ses_full1", "state": "rang",
                          "waiting": False, "rang_at": rang, "kind": "finished"}]}
    output = db.render([M], scopes(record()), [], [item], [s], [], 165, [], inbox=inbox)
    assert output.startswith("0 doorbells live · 0 started sessions unwatched · the engine watches 2")
    assert ("The engine's watches (for the Manager on duty: a change of state reaches it, the inbox's batch while "
            "it covers, else the primary at once):") in output
    assert "  keeper · live · pid 4242" in output and "  [ap:PROGQ1] · " + FORK in output
    assert "[ap:PROGF1]" not in output
    assert "  +1 more rang/idle watch · oc.sh inbox_agent watches" in output
    assert "watched · engine/watch" in output and "re-arm:" not in output
    quiet = {"keeper": {"live": False, "pid": None, "why": ""}, "watches": []}
    assert db.render([M], scopes(record()), [], [], [], [], 165, inbox=quiet) == \
        db.render([M], scopes(record()), [], [], [], [], 165)


def test_main_only_uses_read_rpc_and_gets(monkeypatch, capsys):
    rows = [record(labels={"manager_session": "226"}, background_tasks={"t1": task("bash oc.sh seat wait ses_quick")})]
    host = Host(rows)
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(db, "oc_list", lambda path, **kw: [session(SEAT, kind="seat", quick=True, manager_session="226")]
                        if path == "/api/session" else pytest.fail(path))
    monkeypatch.setattr(db, "oc_get", lambda path, **kw: {SEAT: {}} if path == "/api/session/active" else pytest.fail(path))
    import oc_seat
    monkeypatch.setattr(oc_seat, "live_manager_forks", lambda *a: [])
    # main uses the same pane names class as production; replace its read only.
    import sys
    sys.path.append(str(db.REPO / "transcription-pane"))
    from claude_launch import SessionNames
    monkeypatch.setattr(SessionNames, "all", lambda _: {M[3:]: "Manager-Session-226"})
    _room_evidence(monkeypatch, rows, [session(SEAT, kind="seat", quick=True, manager_session="226")], {SEAT})
    assert db.main([], environ={"CC_CONTEXT_EXECUTION_ID": M}) == 0
    output = capsys.readouterr().out
    assert "1 doorbells live · 0 started sessions unwatched" in output and f"{SEAT} · quick seat · watched" in output
    # Only read methods, no health or retry, and never every record (Conductor ruling 54).
    assert {method for method, _ in host.calls} <= {"list", "state", "background_task_input"}
    assert all(not params.get("all") or params.get("role") for method, params in host.calls if method == "list")


def test_backend_failure_is_not_silently_empty(monkeypatch, capsys):
    rows = [record()]
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: Host(rows))
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    assert db.main(["--all"], environ={}) == 1
    assert "OpenCode sessions UNKNOWN: offline" in capsys.readouterr().out


def test_main_renamed_manager_uses_typed_stamp_and_missing_stamp_is_unknown(monkeypatch, tmp_path, capsys):
    path = tmp_path / "manager.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"content": "This is Manager-Session-226"}}) + "\n")
    rows = [record(native_transcript_path_expected=str(path), labels={"manager_session": "226"})]
    host = Host(rows)
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [session(SEAT, kind="seat", quick=True, manager_session="226")])
    monkeypatch.setattr(db, "oc_get", lambda *a, **k: {SEAT: {}})
    import sys
    sys.path.append(str(db.REPO / "transcription-pane"))
    from claude_launch import SessionNames
    monkeypatch.setattr(SessionNames, "all", lambda _: {M[3:]: "Renamed conversation"})
    _room_evidence(monkeypatch, rows, [session(SEAT, kind="seat", quick=True, manager_session="226")], {SEAT})
    assert db.main([], environ={"CC_CONTEXT_EXECUTION_ID": M}) == 0
    assert f"{SEAT} · quick seat · unwatched" in capsys.readouterr().out
    rows[0]["labels"] = {}
    assert db.main([], environ={"CC_CONTEXT_EXECUTION_ID": M}) == 1
    assert "Manager-Session attribution UNKNOWN" in capsys.readouterr().out


def test_main_label_fallback_and_old_host_show_known_data_not_a_refusal(monkeypatch, capsys):
    rows = [record(FORK, "worker", forked_from=M, native_session_state="running",
                   labels={"kind": "fork", "manager_session": "226"})]
    host = Host(rows)
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(db, "oc_get", lambda *a, **k: {})
    _room_evidence(monkeypatch, rows)
    assert db.main(["--session", "226"], environ={}) == 1
    output = capsys.readouterr().out
    assert "Doorbell conversation mapping UNKNOWN" in output and f"{FORK} · fork · unwatched" in output
    host.health = {}
    assert db.main(["--session", "226"], environ={}) == 1
    output = capsys.readouterr().out
    assert "host does not expose the seat label interface" in output and f"{FORK} · fork · unwatched" in output


# ------------------------------------------------------------------------------------ OpenCode Managers

def test_opencode_managers_require_a_root_actual_manager_agent_with_no_seat_stamp():
    rows = [oc_session(OP, metadata={"kind": "manager", "manager_session": "225-a"}),
            oc_session("ses_gpt", title="Renamed GPT Manager", agent="manager-gpt",
                       metadata={"kind": "manager", "manager_session": "224"}),
            oc_session("ses_child", parent=OP),
            oc_session("ses_worker", agent="quick-ds41-flash", metadata={"quick": True, "kind": "seat"}),
            oc_session("ses_fork", metadata={"kind": "fork", "quick": True, "forked_from": OP}),
            oc_session("ses_conductor", agent="conductor", metadata={"kind": "conductor"}),
            oc_session("ses_stamped", title="Manager-Session-225-b", metadata={"kind": "manager", "manager_session": "225-b"}),
            oc_session("ses_plain", agent="plan")]
    scopes = db.opencode_managers(rows)
    assert set(scopes) == {OP, "ses_gpt", "ses_stamped"}
    assert scopes[OP]["numbers"] == {"225-a"} and scopes[OP]["backend"] == "opencode"
    assert scopes["ses_stamped"]["numbers"] == {"225-b"}
    # A title alone proves nothing (neither Manager agent nor typed manager_session).
    assert db.opencode_managers([oc_session("ses_plain", title="Manager-Session-157-a", agent="planner")]) == {}
    assert db.opencode_managers([oc_session("ses_old", title="Manager-Session-157-a")])["ses_old"]["numbers"] == set()


def test_select_opencode_manager_by_handle_label_all_and_calling_session():
    claude_row = record(labels={"manager_session": "226"})
    claude = db.manager_scopes([claude_row], {M[3:]: "Renamed"})
    opened = db.opencode_managers([
        oc_session(OP, metadata={"kind": "manager", "manager_session": "225-a"}),
        oc_session("ses_gpt", title="Renamed", agent="manager-gpt",
                   metadata={"kind": "manager", "manager_session": "224"}),
    ])
    host = Host([claude_row])
    args = SimpleNamespace(all=False, session=None, manager="ses_9999")
    assert db.select_managers(args, host, [claude_row], claude, {}, opencode=opened) == ([OP], {"225-a"})
    args.manager = "ses_gpt"
    assert db.select_managers(args, host, [claude_row], claude, {}, opencode=opened) == (["ses_gpt"], {"224"})
    args.manager, args.session = None, "224"
    assert db.select_managers(args, host, [claude_row], claude, {}, opencode=opened) == (["ses_gpt"], {"224"})
    args.session, args.all = None, True
    managers, numbers = db.select_managers(args, host, [claude_row], claude, {}, opencode=opened)
    assert set(managers) == {M, OP, "ses_gpt"} and numbers == {"226", "225-a", "224"}
    args.all = False
    # The calling conversation: its own runtime decides, so an inherited variable from the other cannot pick it.
    both = {"OPENCODE_SESSION_ID": OP, "CC_CONTEXT_EXECUTION_ID": M}
    assert db.select_managers(args, host, [claude_row], claude, both, opencode=opened, runtime="opencode") == ([OP], {"225-a"})
    assert db.select_managers(args, host, [claude_row], claude, both, opencode=opened, runtime="claude") == ([M], {"226"})
    with pytest.raises(ValueError, match="is not an OpenCode Manager session"):
        db.select_managers(args, host, [claude_row], claude, {"OPENCODE_SESSION_ID": "ses_worker"},
                           opencode=opened, runtime="opencode")
    with pytest.raises(ValueError, match="is not an OpenCode Manager session"):
        db.select_managers(SimpleNamespace(all=False, session=None, manager="ses_worker"), host, [claude_row], claude,
                           {}, opencode=opened)


def test_opencode_shells_are_location_scoped_and_attributed_by_session():
    opened = db.opencode_managers([oc_session(OP), oc_session(OP2, title="Manager-Session-224", directory="/mnt/e/y")])
    seen = []

    def get(path, **kw):
        seen.append(path)
        if "manager-sessions" in path:
            return [shell_info(OP, "sh_op"), shell_info(OP2, "sh_op2"), shell_info("ses_other", "sh_other"),
                    shell_info(OP, "sh_exited", status="exited")]
        return [shell_info(OP2, "sh_op2")]

    found, notes = db.opencode_shells([OP, OP2], opened, get=get)
    assert [(sid, sh["id"]) for sid, sh in found] == [(OP, "sh_op"), (OP2, "sh_op2")]
    assert not notes and len(seen) == 2
    assert "location%5Bdirectory%5D=%2Fmnt%2Fe%2Fx%2Fmanager-sessions" in seen[0]
    found, notes = db.opencode_shells([OP], opened, get=lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    assert not found and "OpenCode shells UNKNOWN" in notes[0]


def test_opencode_bells_only_recognize_doorbell_shells_and_keep_their_age():
    shells = [(OP, shell_info(OP, "sh_wait", "bash oc.sh seat wait ses_quick --max 540", started=1000100)),
              (OP, shell_info(OP, "sh_build", "npm run dev", started=1000200))]
    bells = db.opencode_bells([OP], shells, [])
    assert [b["id"] for b in bells] == ["sh_wait"]
    bell = bells[0]
    assert bell["kind"] == "seat wait" and bell["targets"][0]["target"] == "ses_quick"
    assert bell["task"]["started_at"] == 1000.1 and bell["manager"] == OP and bell["source"] == "shell"
    output = db.render([OP], db.opencode_managers([oc_session(OP)]), bells, [], [], [], 1120)
    assert "age 1m59s" in output


def test_opencode_fork_call_joins_by_exact_fork_call_id_not_title():
    fork = oc_fork(fork_call="call_abc")
    shells = [(OP, shell_info(OP, "sh_fork", "bash oc.sh seat quick --fork-self --title 'Fix the doorbell'",
                              started=100040))]
    bells = db.opencode_bells([OP], shells, [fork], tool_ids={"sh_fork": "call_abc"})
    assert bells[0]["targets"][0]["target"] == OP_FORK
    # The shell id itself may be what a path stamps; both are exact identities.
    fork["metadata"]["fork_call"] = "sh_fork"
    assert db.opencode_bells([OP], shells, [fork])[0]["targets"][0]["target"] == OP_FORK
    # A different exact id does not suppress the title: the title is the call's own proof key, so a unique
    # exact title still joins.
    fork["metadata"].pop("fork_call")
    fork["metadata"]["fork_call"] = "call_other"
    assert db.opencode_bells([OP], shells, [fork])[0]["targets"][0]["target"] == OP_FORK


def test_opencode_fork_call_title_join_is_unique_exact_and_never_a_guess():
    shells = [(OP, shell_info(OP, "sh_fork", "bash oc.sh seat quick --fork-self --title 'Fix the doorbell'",
                              started=100000))]
    one = oc_fork(created=100050)
    assert db.opencode_bells([OP], shells, [one])[0]["targets"][0]["target"] == OP_FORK
    # A same-title fork created BEFORE this shell belongs to an earlier call.
    old = oc_fork(sid="ses_oldfork", created=99900)
    assert db.opencode_bells([OP], shells, [one, old])[0]["targets"][0]["target"] == OP_FORK
    # Two candidates after the shell: no id is claimed.
    second = oc_fork(sid=OP_SECOND, created=100070)
    bells = db.opencode_bells([OP], shells, [one, second])
    assert not bells[0]["targets"] and "not yet exposed" in bells[0]["description"]


def test_opencode_foreground_fork_without_a_live_shell_is_unwatched_with_exact_rearm():
    manager = oc_session(OP)
    fork = oc_fork(fork_mode="foreground")
    sessions = db.sessions_from([], [manager, fork])
    started = db.started_sessions(sessions, [OP], {"225-a"}, {OP_FORK}, set())
    output = db.render([OP], db.opencode_managers([manager]), [], started, sessions, [], 200)
    assert f"{OP_FORK} · fork · unwatched" in output
    assert f"re-arm: oc.sh seat wait --fork {OP_FORK} --max 3000" in output
    assert "fork_mode foreground" in output


def test_registry_confirms_a_live_waiter_and_a_dead_one_never_counts(tmp_path):
    fork = oc_fork()
    waiter = {"pid": os.getpid(), "pid_start": db.oc_doorbell.proc_start(os.getpid()),
              "conversation": M, "started": 100.0}
    (tmp_path / "ses_aaaaaaa1.json").write_text(json.dumps({"target": OP_FORK, "waiters": [waiter]}))
    waiters = db.resolved_waiters(db.registered_waiters(tmp_path), [fork])
    assert waiters and db.registry_watchers(fork, waiters) == waiters
    opened = db.opencode_managers([oc_session(OP)])
    sessions = db.sessions_from([], [oc_session(OP), fork])
    started = db.started_sessions(sessions, [OP], {"225-a"}, {OP_FORK}, set())
    output = db.render([OP], opened, [], started, sessions, [], 200, [], waiters)
    assert "0 doorbells live · 0 started sessions unwatched" in output
    assert "watched · registry/cc-11111111…" in output
    output = db.render([OP], opened, [], started, sessions, [], 200, [], [])
    assert "0 doorbells live · 1 started session unwatched" in output and "re-arm:" in output
    (tmp_path / "ses_aaaaaaa1.json").write_text(json.dumps({"target": OP_FORK,
                                                           "waiters": [{**waiter, "pid_start": "gone"}]}))
    assert db.registered_waiters(tmp_path) == []


def test_registry_prefix_and_socket_forms_name_the_same_session():
    fork = oc_fork()
    socket_fork = {"id": "ses_ccccccc3", "metadata": {"socket": "[ap:job123]"}, "time": {"created": 100}}
    waiters = db.resolved_waiters([{"target": "ses_aaaaaa", "conversation": M},
                                   {"target": "ap:job123", "conversation": OTHER}], [fork, socket_fork])
    assert db.registry_watchers(fork, waiters)[0]["target"] == OP_FORK
    assert db.registry_watchers(socket_fork, waiters)[0]["conversation"] == OTHER


def test_render_puts_opencode_forks_under_their_source_manager_and_counts_watchers():
    manager = oc_session(OP)
    fork = oc_fork(fork_call="call_abc")
    shell = shell_info(OP, "sh_fork", "bash oc.sh seat quick --fork-self --title 'Fix the doorbell'",
                       started=100000)
    opened = db.opencode_managers([manager])
    bells = db.opencode_bells([OP], [(OP, shell)], [fork], tool_ids={"sh_fork": "call_abc"})
    sessions = db.sessions_from([], [manager, fork])
    started = db.started_sessions(sessions, [OP], {"225-a"}, {OP_FORK}, set())
    output = db.render([OP], opened, bells, started, sessions, [], 1120, bells)
    assert f"{OP} · Manager-Session-225-a (OpenCode)" in output
    assert "1 doorbells live · 0 started sessions unwatched" in output
    assert f"watched · {OP}/sh_fork" in output and "re-arm:" not in output
    assert f"via Manager-Session-225-a ({OP})" in output
    assert f"sh_fork · fork call · {OP_FORK} · Manager-Session-225-a ▸ ⚡ quick fork worker · Fix the doorbell" in output


def test_unreadable_active_map_bounds_opencode_starts_and_calls_none_running():
    old = oc_fork(sid="ses_old", created=100000)
    new = oc_fork(sid=OP_SECOND, created=999_000_000)
    sessions = db.sessions_from([], [old, new])
    found = db.started_sessions(sessions, [OP], set(), set(), set(), unknown=("opencode",), now=1_000_000)
    assert [item["session"]["id"] for item in found] == [OP_SECOND]
    assert found[0]["phase"] == "liveness unknown"


def _server(sessions, shells=(), active=None):
    def get(path, **kw):
        if path == "/api/session/active":
            return {} if active is None else active
        if path.startswith("/api/shell"):
            return list(shells)
        if path.endswith("/inbox"):
            return []
        raise AssertionError(path)
    return get


def test_main_lists_opencode_bells_when_the_claude_host_is_unavailable(monkeypatch, capsys):
    manager, fork = oc_session(OP), oc_fork()
    shell = shell_info(OP, "sh_wait", f"bash oc.sh seat wait {OP_FORK} --max 540", started=100000)
    monkeypatch.setattr(db.oc_backend, "connect",
                        lambda *a, **k: (_ for _ in ()).throw(db.oc_backend.SeatError("no host", 8)))
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [manager, fork])
    monkeypatch.setattr(db, "oc_get", _server([manager, fork], [shell], {OP_FORK: {}}))
    monkeypatch.setattr(db, "shell_tool_ids", lambda *a, **k: {})
    _room_evidence(monkeypatch, sessions=[manager, fork], active={OP_FORK})
    assert db.main([], environ={"OPENCODE_SESSION_ID": OP}) == 1
    output = capsys.readouterr().out
    assert "Claude host UNKNOWN" in output and "Claude Managers and their doorbells are not listed" in output
    assert f"{OP} · Manager-Session-225-a (OpenCode)" in output
    assert "1 doorbells live · 0 started sessions unwatched" in output
    assert f"watched · {OP}/sh_wait" in output


def test_main_selects_an_opencode_manager_by_handle(monkeypatch, capsys):
    manager = oc_session(OP)
    shell = shell_info(OP, "sh_wait", "bash oc.sh seat wait --socket '[ap:JOB123]' --max 540")
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: Host([]))
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [manager])
    monkeypatch.setattr(db, "oc_get", _server([manager], [shell], {}))
    monkeypatch.setattr(db, "shell_tool_ids", lambda *a, **k: {})
    _room_evidence(monkeypatch, sessions=[manager])
    assert db.main(["--manager", OP], environ={}) == 0
    output = capsys.readouterr().out
    assert "1 doorbells live · 0 started sessions unwatched" in output
    assert f"sh_wait · seat wait · [ap:JOB123]" in output


def test_main_refuses_a_calling_opencode_session_that_is_not_a_manager(monkeypatch, capsys):
    worker = oc_session("ses_worker", agent="quick-ds41-flash", metadata={"quick": True, "kind": "seat"})
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: Host([]))
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [worker])
    monkeypatch.setattr(db, "oc_get", _server([worker], [], {}))
    assert db.main([], environ={"OPENCODE_SESSION_ID": "ses_worker"}) == 1
    assert "is not an OpenCode Manager session" in capsys.readouterr().err


def test_unjoined_fork_call_leaves_the_fork_unwatched_with_the_exact_rearm():
    manager, fork = oc_session(OP), oc_fork(title="Some other job")
    shell = shell_info(OP, "sh_fork", "bash oc.sh seat quick --fork-self --title 'Fix the doorbell'",
                       started=100000)
    opened = db.opencode_managers([manager])
    bells = db.opencode_bells([OP], [(OP, shell)], [fork])
    sessions = db.sessions_from([], [manager, fork])
    started = db.started_sessions(sessions, [OP], {"225-a"}, {OP_FORK}, set())
    output = db.render([OP], opened, bells, started, sessions, [], 200, bells)
    assert "1 doorbells live · 1 started session unwatched" in output
    assert f"{OP_FORK} · fork · unwatched" in output
    assert "fork id not yet exposed" in output
    assert f"re-arm: oc.sh seat wait --fork {OP_FORK} --max 3000" in output


def test_main_shows_an_opencode_fork_watched_by_its_background_call(monkeypatch, capsys):
    manager, fork = oc_session(OP), oc_fork(fork_call="call_abc")
    shell = shell_info(OP, "sh_fork", "bash oc.sh seat quick --fork-self --title 'Fix the doorbell'",
                       started=100000)
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: Host([]))
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [manager, fork])
    monkeypatch.setattr(db, "oc_get", _server([manager, fork], [shell], {OP_FORK: {}}))
    monkeypatch.setattr(db, "shell_tool_ids", lambda *a, **k: {"sh_fork": "call_abc"})
    _room_evidence(monkeypatch, sessions=[manager, fork], active={OP_FORK})
    assert db.main(["--manager", OP], environ={}) == 0
    output = capsys.readouterr().out
    assert "1 doorbells live · 0 started sessions unwatched" in output
    assert f"watched · {OP}/sh_fork" in output
    assert f"via Manager-Session-225-a ({OP})" in output


def test_foreground_fork_call_shell_is_not_a_bell_even_while_it_runs():
    """A foreground call returns after the start (the Manager rings its own doorbell), so it watches nothing."""
    manager, fork = oc_session(OP), oc_fork(fork_mode="foreground", fork_call="call_abc")
    shell = shell_info(OP, "sh_fork", "bash oc.sh seat quick --fork-self --title 'Fix the doorbell'",
                       started=100000)
    opened = db.opencode_managers([manager])
    bells = db.opencode_bells([OP], [(OP, shell)], [fork], tool_ids={"sh_fork": "call_abc"})
    assert not bells[0]["targets"] and OP_FORK in bells[0]["description"]
    sessions = db.sessions_from([], [manager, fork])
    started = db.started_sessions(sessions, [OP], {"225-a"}, {OP_FORK}, set())
    output = db.render([OP], opened, bells, started, sessions, [], 200, bells)
    assert "1 doorbells live · 1 started session unwatched" in output
    assert f"re-arm: oc.sh seat wait --fork {OP_FORK} --max 3000" in output


def test_unsent_fork_launch_marker_has_the_same_grace_as_the_cap():
    fork = oc_fork(fork_launch_pending=True, created=100)
    rows = [oc_session(OP), fork]
    assert db.opencode_live_forks([OP], rows, now=1_000_000) == set()
    assert db.opencode_live_forks([OP], rows, now=0.2) == {OP_FORK}
    started = db.started_sessions(db.sessions_from([], rows), [OP], {"225-a"}, set(), {OP_FORK})
    assert started[0]["phase"] == "starting"


def test_main_refuses_a_calling_opencode_manager_when_the_session_list_is_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: Host([]))
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    assert db.main([], environ={"OPENCODE_SESSION_ID": OP}) == 1
    assert "OpenCode sessions UNKNOWN" in capsys.readouterr().err


def test_session_and_manager_modes_collapse_engine_watches_to_one_cap_line(monkeypatch, capsys):
    import sys
    import oc_inbox_agent
    import oc_seat
    sys.path.append(str(db.REPO / "transcription-pane"))
    from claude_launch import SessionNames

    watched_prog = "cc-66666666-6666-4666-8666-666666666666"
    rows = [
        record(M, labels={"manager_session": "375"},
               background_tasks={"t1": task(f"bash oc.sh seat wait --fork {FORK} --max 3000")}),
        record(FORK, "worker", forked_from=M, native_session_state="running",
               labels={"kind": "fork", "manager_session": "375"}),
        record(LIFT, "worker", forked_from=M, native_session_state="running",
               labels={"kind": "fork", "manager_session": "375"}),
        record(watched_prog, "conductor", native_session_state="running", program="[ap:ACTV01]",
               labels={"kind": "conductor", "launched_by": LIFT, "quick_program": True}),
    ]
    inbox = {
        "keeper": {"live": True, "pid": 4242, "why": "the engine's keeper runs (pass 99)"},
        "watches": [
            {"key": "ACTV01", "program": "[ap:ACTV01]", "target": watched_prog, "state": "open", "waiting": True},
            {"key": "OLD001", "program": "[ap:OLD001]", "target": "ses_old1", "state": "open", "waiting": True,
             "rang_at": 1_795_000_000, "kind": "finished"},
            {"key": "RANG01", "program": "[ap:RANG01]", "target": "ses_rang1", "state": "rang", "waiting": False,
             "rang_at": 1_795_000_100, "kind": "result"},
        ],
    }
    host = Host(rows)
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(db, "oc_get", lambda *a, **k: {})
    monkeypatch.setattr(oc_seat, "live_manager_forks", lambda *a: [])
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda *a, **k: ([], None))
    monkeypatch.setattr(oc_inbox_agent, "watch_report", lambda: inbox)
    monkeypatch.setattr(SessionNames, "all", lambda _: {M[3:]: "Manager-Session-375"})
    monkeypatch.setattr(SessionNames, "manager_sessions", lambda _: {M[3:]: "375"})
    _room_evidence(monkeypatch, rows)

    for argv in (["--session", "375"], ["--manager", M]):
        assert db.main(argv, environ={}) == 0
        out = capsys.readouterr().out
        assert out.startswith("1 doorbells live · 1 started session unwatched · the engine watches 3")
        assert f"  {M} · Manager-Session-375" in out
        assert "  keeper · live · pid 4242 · the engine's keeper runs (pass 99)" in out
        assert "  +3 more engine watches (1 active) · oc.sh inbox_agent watches" in out
        assert "[ap:OLD001]" not in out and "[ap:RANG01]" not in out
        # Engine watch still marks started session covered without dumping watch rows.
        assert f"{watched_prog} · quick program · watched · engine/watch" in out
        assert f"{LIFT} · forklift · unwatched" in out
        assert f"re-arm: oc.sh seat wait --fork {LIFT} --max 3000" in out
        assert "each one's re-arm line above" in out


def test_bare_doorbells_shows_active_watches_and_collapses_rang_and_idle_watches(monkeypatch, capsys):
    import sys
    import oc_inbox_agent
    import oc_seat
    sys.path.append(str(db.REPO / "transcription-pane"))
    from claude_launch import SessionNames

    resumed_cond = "cc-66666666-6666-4666-8666-666666666666"
    rows = [
        record(M, labels={"manager_session": "376"}),
        record(resumed_cond, "conductor", native_session_state="running", program="[ap:RESUM1]",
               labels={"kind": "conductor"}),
    ]
    inbox = {
        "keeper": {"live": True, "pid": 4242, "why": "running"},
        "watches": [
            {"key": "FRESH1", "program": "[ap:FRESH1]", "target": "agy-fresh", "state": "open", "waiting": True},
            {"key": "CLAIM1", "program": "[ap:CLAIM1]", "target": "cc-claim", "state": "open", "waiting": True,
             "rang_at": 1_795_000_000, "kind": "result", "claimed_by": LIFT},
            {"key": "RESUM1", "program": "[ap:RESUM1]", "target": resumed_cond, "state": "open", "waiting": True,
             "rang_at": 1_795_000_000, "kind": "result"},
            {"key": "IDLE01", "program": "[ap:IDLE01]", "target": "ses_idle1", "state": "open", "waiting": True,
             "rang_at": 1_795_000_000, "kind": "finished"},
            {"key": "RANG01", "program": "[ap:RANG01]", "target": "ses_rang1", "state": "rang", "waiting": False,
             "rang_at": 1_795_000_100, "kind": "result"},
        ],
    }
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: Host(rows))
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(db, "oc_get", lambda *a, **k: {})
    monkeypatch.setattr(oc_seat, "live_manager_forks", lambda *a: [])
    monkeypatch.setattr(oc_inbox_agent, "watch_report", lambda: inbox)
    monkeypatch.setattr(SessionNames, "all", lambda _: {M[3:]: "Manager-Session-376"})
    monkeypatch.setattr(SessionNames, "manager_sessions", lambda _: {M[3:]: "376"})
    _room_evidence(monkeypatch, rows)

    assert db.main([], environ={"CC_CONTEXT_EXECUTION_ID": M}) == 0
    out = capsys.readouterr().out
    assert "  [ap:FRESH1] · agy-fresh · open · the keeper looks at it" in out
    assert f"  [ap:CLAIM1] · cc-claim · open · the keeper looks at it" in out and f"fork {LIFT}'s doorbell" in out
    assert f"  [ap:RESUM1] · {resumed_cond}" in out
    assert "[ap:IDLE01]" not in out and "[ap:RANG01]" not in out
    assert "  +2 more rang/idle watches · oc.sh inbox_agent watches" in out


def test_all_mode_collapses_quiet_managers_with_cap_line(monkeypatch, capsys):
    import sys
    import oc_inbox_agent
    import oc_seat
    sys.path.append(str(db.REPO / "transcription-pane"))
    from claude_launch import SessionNames

    third = "cc-99999999-9999-4999-8999-999999999999"
    rows = [
        record(M, labels={"manager_session": "376"},
               background_tasks={"t1": task(f"bash oc.sh seat wait {SEAT} --max 3000")}),
        record(OTHER, labels={"manager_session": "375"}),
        record(third, labels={"manager_session": "374"}),
    ]
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: Host(rows))
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(db, "oc_get", lambda *a, **k: {})
    monkeypatch.setattr(oc_seat, "live_manager_forks", lambda *a: [])
    monkeypatch.setattr(oc_inbox_agent, "watch_report", lambda: {})
    monkeypatch.setattr(SessionNames, "all", lambda _: {M[3:]: "Manager-Session-376",
                                                        OTHER[3:]: "Manager-Session-375",
                                                        third[3:]: "Manager-Session-374"})
    monkeypatch.setattr(SessionNames, "manager_sessions", lambda _: {})
    _room_evidence(monkeypatch, rows)

    assert db.main(["--all"], environ={}) == 0
    out = capsys.readouterr().out
    assert f"  {M} · Manager-Session-376" in out
    assert OTHER not in out and third not in out
    assert "  +2 more quiet managers" in out

    # When zero Managers have live doorbells under --all, keep explicit (none) plus the count line.
    rows[0]["background_tasks"] = {}
    assert db.main(["--all"], environ={}) == 0
    out = capsys.readouterr().out
    assert "Live doorbells:\n  (none)\n  +3 more quiet managers" in out
