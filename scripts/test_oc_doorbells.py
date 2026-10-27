"""Offline doorbell inventory checks. No native processes, real hosts, sends or waits."""
import json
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


def record(eid=M, role="Manager", **extra):
    return {"execution_id": eid, "native_uuid": eid[3:], "role": role,
            "owner": "host", "state": "ready", "generation": 1, "labels": {},
            "first_launched_at": 100, "last_input_uuid": "input", "native_session_state": "idle",
            "background_level_known": True, **extra}


def task(command, tool="tool1", **extra):
    return {"task_id": "t1", "run_id": "r1", "tool_use_id": tool, "started_at": 100,
            "task_type": "local_bash", "tool_input": {"name": "Bash", "command": command}, **extra}


def session(sid, **md):
    return {"id": sid, "title": "Work", "metadata": md, "time": {"created": 100000}}


def scopes(*rows):
    return db.manager_scopes(rows, {M[3:]: "Manager-Session-226", OTHER[3:]: "Manager-Session-225"})


class Host:
    socket_path = "/not-a-host/socket"
    health = {"seat_interface": 1}

    def __init__(self, rows=(), snapshot=None):
        self.rows, self.snapshot, self.calls = list(rows), snapshot, []

    def call(self, method, **params):
        # Any accidental launch, observer_inventory (which writes), register, send, or control fails.
        assert method in ("list", "state", "tool_snapshot", "health")
        self.calls.append((method, params))
        if method == "list":
            assert params == {"summary": True, "all": True}
            return self.rows
        if method == "state":
            return next(r for r in self.rows if r["execution_id"] == params["execution_id"])
        if method == "tool_snapshot":
            return self.snapshot
        return {"protocol_version": 1}


@pytest.mark.parametrize("command,kind,target", [
    ("bash /repo/scripts/oc.sh seat wait ses_quick --max 3000 2>&1 | tail -12", "seat wait", SEAT),
    ("timeout 3600 bash /repo/scripts/oc.sh seat wait --socket '[ap:JOB123]' --max 3000", "seat wait", "[ap:JOB123]"),
    (f"bash oc_seat.sh wait --forklift {LIFT} --doorbell program --max 3000", "forklift wait", LIFT),
    ("env TZ=UTC bash oc.sh timer 30m --label 'Quota check'", "timer", "30m --label Quota check"),
    ("bash -lc 'bash oc.sh seat wait ses_quick --max 3000'", "seat wait", SEAT),
    ("while true; do bash oc.sh seat wait ses_quick --max 3000; done", "seat wait", SEAT),
    ("python3 -X utf8 /repo/scripts/oc_seat.py wait ses_quick", "seat wait", SEAT),
])
def test_commands(command, kind, target):
    call, = db.command_calls(command)
    assert (call["kind"], call["target"]) == (kind, target)


@pytest.mark.parametrize("command", [
    "echo 'bash oc.sh seat wait ses_quick'", "printf '%s' 'oc.sh timer 1h'", "cat /tmp/oc.sh",
    "bash oc.sh seat quick --title 'example --fork-self'", "bash oc.sh timer 'unterminated",
])
def test_mentions_are_not_executed_calls(command):
    assert db.command_calls(command) == []


def test_scopes_use_own_names_not_other_sessions_stamps_or_shared_config():
    rows = [record(), record(OTHER), record(FORK, "worker", forked_from=M,
            labels={"kind": "fork", "manager_session": "226"})]
    actual = db.manager_scopes(rows, {M[3:]: "Manager-Session-226", OTHER[3:]: "Manager-Session-225"})
    assert actual[M]["numbers"] == {"226"} and actual[OTHER]["numbers"] == {"225"}
    assert db.manager_scopes(rows, {})[M]["numbers"] == set()  # a fork's shared current stamp proves no identity
    host = Host(rows)
    args = SimpleNamespace(all=False, session="0226", manager=None)
    assert db.select_managers(args, host, rows, actual, {}) == ([M], {"226"})
    args.session, args.manager = None, "cc-11111111"
    assert db.select_managers(args, host, rows, actual, {}) == ([M], {"226"})
    args.manager = None
    assert db.select_managers(args, host, rows, actual, {"CC_CONTEXT_EXECUTION_ID": M}) == ([M], {"226"})
    with pytest.raises(ValueError, match="no calling Claude Manager"):
        db.select_managers(args, host, rows, actual, {})


def test_renamed_manager_number_falls_back_to_own_first_human_token():
    r = record(native_transcript_path_expected="/host/manager.jsonl")
    actual = db.manager_scopes([r], {M[3:]: "A renamed conversation"}, lambda _: "Manager-Session-226")
    assert actual[M]["numbers"] == {"226"}
    assert actual[M]["title"] == "A renamed conversation"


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


def test_full_input_snapshot_recovers_truncated_command_without_writes():
    r = record()
    t = task("x" * 1024)
    h = Host(snapshot={"input": {"name": "Bash", "input_raw": json.dumps({
        "command": "bash oc.sh seat wait ses_quick --max 3000"})}})
    source, command, note = db.task_input(h, r, t)
    assert not note and source["name"] == "Bash"
    assert db.command_calls(command)[0]["target"] == SEAT
    assert h.calls[0][0] == "tool_snapshot"


def test_missing_snapshot_keeps_exposed_cropped_input_but_does_not_claim_coverage():
    command = "bash oc.sh seat wait ses_quick " + " " * 1024
    r = record(background_tasks={"t1": task(command)})
    bells, _ = db.live_tasks(Host(snapshot={"input": None}), [M], scopes(r), [r])
    assert bells[0]["command"] == command
    assert not bells[0]["targets"] and "not exposed" in bells[0]["note"]


def test_fork_call_joins_exact_tool_id_not_title_and_none_is_unwatched():
    fork = record(FORK, "worker", forked_from=M, labels={"kind": "fork", "fork_call": "tool1"})
    r = record(background_tasks={"task": task("bash oc.sh seat quick --fork-self --title X")})
    rows = [r, fork]
    bells, _ = db.live_tasks(Host(rows), [M], scopes(*rows), rows)
    assert bells[0]["targets"][0]["target"] == FORK
    fork["labels"]["fork_call"] = "some-other-call"
    bells, _ = db.live_tasks(Host(rows), [M], scopes(*rows), rows)
    assert not bells[0]["targets"] and "not yet exposed" in bells[0]["description"]
    fork["labels"]["fork_call"] = "tool1"
    r["background_tasks"]["task"]["tool_input"]["command"] += " --doorbell none"
    bells, _ = db.live_tasks(Host(rows), [M], scopes(*rows), rows)
    assert not bells[0]["targets"]


def test_forklift_program_coverage_never_follows_full_program_or_successor():
    s = session(COND, kind="conductor", program="[ap:PROG12]", launched_by=LIFT, quick_program=True)
    successor = session(NEXT, kind="conductor", program="[ap:PROG12]")
    bell = {"targets": [{"target": LIFT, "forklift": LIFT, "mode": "launch"}]}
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
    assert not db.covered(bell, s, [s])
    assert "UNKNOWN" in db.program_targets([bell], lambda _: (rows, "backend unavailable"))[0]


def test_started_both_backends_and_successors_excludes_program_workers_and_helpers():
    ss = [session(FORK, kind="fork", forked_from=M), session(LIFT, kind="fork", forked_from=M, forklift=True),
          session(COND, kind="conductor", launched_by=LIFT, program="[ap:PROG12]", quick_program=True),
          session(NEXT, kind="conductor", program="PROG12"),
          session(SEAT, kind="seat", quick=True, manager_session="226", socket="[ap:SOCK12]"),
          session("ses_old", kind="seat", quick=True, manager_session="225"),
          session("ses_helper", kind="helper", quick=True, manager_session="226", parent_seat=SEAT),
          session("ses_worker", kind="seat", quick=True, manager_session="226", program="[ap:PROG12]")]
    found = db.started_sessions(ss, [M], {"226"}, {s["id"] for s in ss} - {COND}, set())
    assert {i["session"]["id"] for i in found} == {FORK, LIFT, NEXT, SEAT}
    bell = {"manager": M, "id": "t1", "targets": [{"target": "[ap:SOCK12]", "socket": True}],
            "task": {"started_at": 100}, "kind": "seat wait", "label": "", "note": ""}
    output = db.render([M], scopes(record()), [bell], found, ss, [], 165)
    assert output.startswith("1 doorbells live · 3 started sessions unwatched")
    assert f"re-arm: oc.sh seat wait {FORK} --max 3000 --tail 20000" in output
    assert f"re-arm: oc.sh seat wait --forklift {LIFT} --max 3000" in output
    assert f"re-arm: oc.sh seat wait {NEXT} --max 3000" in output
    assert f"re-arm: oc.sh seat wait {SEAT}" not in output


def test_label_selector_keeps_forks_and_their_programs_without_a_mapped_manager():
    ss = [session(LIFT, kind="fork", forked_from=M, forklift=True, manager_session="226"),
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


def test_main_only_uses_read_rpc_and_gets(monkeypatch, capsys):
    rows = [record(background_tasks={"t1": task("bash oc.sh seat wait ses_quick")})]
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
    assert db.main([], environ={"CC_CONTEXT_EXECUTION_ID": M}) == 0
    output = capsys.readouterr().out
    assert "1 doorbells live · 0 started sessions unwatched" in output and f"{SEAT} · quick seat · watched" in output
    assert host.calls == [("list", {"summary": True, "all": True}), ("state", {"execution_id": M})]


def test_backend_failure_is_not_silently_empty(monkeypatch, capsys):
    rows = [record()]
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: Host(rows))
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    assert db.main(["--all"], environ={}) == 1
    assert "OpenCode sessions UNKNOWN: offline" in capsys.readouterr().out


def test_main_renamed_manager_uses_own_transcript_token_and_missing_token_is_unknown(monkeypatch, tmp_path, capsys):
    path = tmp_path / "manager.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"content": "This is Manager-Session-226"}}) + "\n")
    rows = [record(native_transcript_path_expected=str(path))]
    host = Host(rows)
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [session(SEAT, kind="seat", quick=True, manager_session="226")])
    monkeypatch.setattr(db, "oc_get", lambda *a, **k: {SEAT: {}})
    import sys
    sys.path.append(str(db.REPO / "transcription-pane"))
    from claude_launch import SessionNames
    monkeypatch.setattr(SessionNames, "all", lambda _: {M[3:]: "Renamed conversation"})
    assert db.main([], environ={"CC_CONTEXT_EXECUTION_ID": M}) == 0
    assert f"{SEAT} · quick seat · unwatched" in capsys.readouterr().out
    rows[0].pop("native_transcript_path_expected")
    assert db.main([], environ={"CC_CONTEXT_EXECUTION_ID": M}) == 1
    assert "Manager-Session attribution UNKNOWN" in capsys.readouterr().out


def test_main_label_fallback_and_old_host_show_known_data_not_a_refusal(monkeypatch, capsys):
    rows = [record(FORK, "worker", forked_from=M, native_session_state="running",
                   labels={"kind": "fork", "manager_session": "226"})]
    host = Host(rows)
    monkeypatch.setattr(db.oc_backend, "connect", lambda *a, **k: host)
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(db, "oc_get", lambda *a, **k: {})
    assert db.main(["--session", "226"], environ={}) == 1
    output = capsys.readouterr().out
    assert "Doorbell conversation mapping UNKNOWN" in output and f"{FORK} · fork · unwatched" in output
    host.health = {}
    assert db.main(["--session", "226"], environ={}) == 1
    output = capsys.readouterr().out
    assert "host does not expose the seat label interface" in output and f"{FORK} · fork · unwatched" in output
