"""One Manager holds a doorbell at a time (oc_doorbell) and the one wait interface on both backends, offline: who the
caller is (process ancestry, the host record, the OpenCode session), the registry (close an earlier Manager's waiter,
refuse an earlier Manager, --keep-others, --force, dead and reused pids), the handed-over exit 9 in both wait loops,
OpenCode's UNKNOWN (5) and gone (1), and that a non-Manager caller never touches the registry. The registry lives in
the per-test OC_DOORBELL_DIR (conftest); nothing reaches a live service."""
import io
import os
import subprocess
import urllib.error
from contextlib import redirect_stdout

import pytest

import oc_claude
import oc_doorbell as D
import oc_seat
from oc_client import OpenCodeError
from test_oc_claude import FakeHost, done_receipt, live

EID = "cc-00000000-0000-0000-0000-0000000000aa"


def caller(n, started, label=None):
    return D.Caller(f"cc-{n:08x}-0000-0000-0000-000000000000", "claude", float(started), label or f"Manager-Session-{n}")


@pytest.fixture
def sleeper():
    """A real live process standing in for an earlier Manager's waiter (its pid and start time are checked)."""
    p = subprocess.Popen(["sleep", "60"])
    yield p
    p.kill()
    p.wait()


def run(fn, *args, **kw):
    out = io.StringIO()
    with redirect_stdout(out):
        result = fn(*args, **kw)
    return result, out.getvalue()


# ------------------------------------------------------------------------------------ who is calling

def test_a_claude_manager_is_told_by_its_host_record_and_everyone_else_is_not():
    env = {"CC_CONTEXT_EXECUTION_ID": EID}
    rec = {"role": "Manager", "first_launched_at": 1000.0}
    c, note = D.identify_caller("Manager-Session-193", env, runtime="claude", claude_state=lambda e: rec)
    assert c == D.Caller(EID, "claude", 1000.0, "Manager-Session-193") and note is None
    for role in ("conductor", "worker", "helper", "base"):
        assert D.identify_caller("x", env, runtime="claude", claude_state=lambda e: {"role": role}) == (None, None)

    def unknown(e):
        from claude_headless.errors import EXECUTION_NOT_FOUND, coded
        raise coded(RuntimeError("❌ Claude host state: ValueError: unknown exact execution ID"), EXECUTION_NOT_FOUND)
    assert D.identify_caller("x", env, runtime="claude", claude_state=unknown) == (None, None)

    def down(e):
        raise RuntimeError("connection refused")
    c, note = D.identify_caller("x", env, runtime="claude", claude_state=down)
    assert c is None and "ordinary doorbell" in note
    assert D.identify_caller("x", {}, runtime="claude", claude_state=down) == (None, None)   # not a host launch


def test_an_opencode_manager_is_its_top_level_manager_session_only():
    env = {"OPENCODE_SESSION_ID": "ses_mgr"}
    s = {"id": "ses_mgr", "agent": "manager", "parentID": None, "time": {"created": 2_000_000}, "metadata": {}}
    c, _ = D.identify_caller("Manager-Session-193", env, runtime="opencode", opencode_session=lambda sid: s)
    assert c == D.Caller("ses_mgr", "opencode", 2000.0, "Manager-Session-193")
    for change in ({"parentID": "ses_p"}, {"agent": "quick-sol61-high"}, {"metadata": {"quick": True}},
                   {"metadata": {"kind": "seat"}}):
        assert D.identify_caller("x", env, runtime="opencode", opencode_session=lambda sid: {**s, **change}) == (None, None)
    assert D.identify_caller("x", {}, runtime=None) == (None, None)


def test_the_nearest_runtime_is_read_from_the_process_ancestry():
    assert D.nearest_runtime({"CLAUDE_PID": str(os.getppid())}) == "claude"
    assert D.nearest_runtime({"CLAUDE_PID": "1"}) in (None, "opencode", "antigravity")  # an unrelated pid is never matched


def test_native_ancestry_and_wake_wording_use_the_actual_runtime(monkeypatch):
    import oc_doorbells
    monkeypatch.setattr(D, "_parent", lambda _pid: 42)
    monkeypatch.setattr(D, "_comm", lambda _pid: "agy")
    assert D.nearest_runtime({}, pid=99) == "antigravity"
    assert oc_doorbells.calling_runtime({"AGY_CONTEXT_EXECUTION_ID": "agy-example"}) == "antigravity"
    assert "run_command" in D.background_how("antigravity")


# ------------------------------------------------------------------------------------ the registry

def test_a_newer_manager_closes_an_earlier_managers_waiter(sleeper):
    old = D.arm("ses_T", caller(192, 100), pid=sleeper.pid)
    assert not old.refused and old.lines == [] and old.handed_over() is None
    new = D.arm("ses_T", caller(193, 200))
    assert not new.refused and "closed Manager-Session-192" in new.lines[0] and str(sleeper.pid) in new.lines[0]
    line = old.handed_over()
    assert "HANDED OVER to Manager-Session-193" in line and "write nothing" in line and "exit 9" not in line
    assert new.handed_over() is None


def test_an_earlier_manager_is_refused_unless_forced_and_keep_others_leaves_it(sleeper):
    D.arm("ses_T", caller(193, 200))
    again = D.arm("ses_T", caller(192, 100), pid=sleeper.pid)                # the old one re-arming after exit 2
    assert again.refused and "HANDED OVER to Manager-Session-193" in again.lines[0] and "--force" in again.lines[0]
    forced = D.arm("ses_T", caller(192, 100), force=True, pid=sleeper.pid)
    assert not forced.refused
    data = D._load(D._path("ses_T"))
    assert data["claim"]["label"] == "Manager-Session-193"                   # forcing never takes a newer claim

    kept_old = D.arm("ses_K", caller(192, 100), pid=sleeper.pid)
    kept_new = D.arm("ses_K", caller(193, 200), keep_others=True)
    assert kept_new.lines == [] and kept_old.handed_over() is None
    assert not D.arm("ses_K", caller(192, 100), pid=sleeper.pid).refused     # the newer one kept others


def test_the_same_manager_rearms_freely_and_disarm_removes_only_its_waiter(sleeper):
    a = D.arm("ses_T", caller(193, 200), pid=sleeper.pid)
    b = D.arm("ses_T", caller(193, 200))
    assert not b.refused and b.lines == [] and a.handed_over() is None
    b.disarm()
    pids = [w["pid"] for w in D._load(D._path("ses_T"))["waiters"]]
    assert pids == [sleeper.pid]


def test_dead_or_reused_pids_are_never_live_waiters():
    p = subprocess.Popen(["true"])
    p.wait()
    D.arm("ses_T", caller(192, 100), pid=p.pid)
    new = D.arm("ses_T", caller(193, 200))
    assert new.lines == []                                                   # nothing live to close
    assert not D.alive({"pid": os.getpid(), "pid_start": "0"})               # same pid, another process start time
    assert D.alive({"pid": os.getpid(), "pid_start": D.proc_start(os.getpid())})


# ------------------------------------------------------------------------------------ the wait loops

def test_both_wait_loops_exit_9_with_the_handed_over_line(tmp_path, monkeypatch):
    host = FakeHost(tmp_path)
    rec = live(1, pending_message_uuids=["m"], native_session_state="running")
    host.records[rec["execution_id"]] = rec
    lines = []
    code = oc_claude.wait(rec["execution_id"], max_s=60, host=host, out=lines.append, sleep=lambda s: None,
                          superseded=lambda: "🔕 handed")
    assert code == 9 and lines == ["🔕 handed"]
    monkeypatch.setattr(oc_seat.time, "sleep", lambda s: None)
    monkeypatch.setattr(oc_seat, "wait_phase", lambda sid: ("running", [], ""))
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: None)
    code, out = run(oc_seat.do_wait, "ses_T", 60, superseded=lambda: "🔕 handed")
    assert code == 9 and out.splitlines()[0] == "🔕 handed"
    assert out.strip() == "🔕 handed"  # an unread proxy adds nothing to a wait return; seat info --relay has the list


def test_opencode_wait_says_unknown_never_still_running_and_gone_is_an_error(monkeypatch):
    monkeypatch.setattr(oc_seat.time, "sleep", lambda s: None)
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: None)
    monkeypatch.setattr(oc_seat, "wait_phase", lambda sid: ("unknown", [], "the OpenCode server is unreachable (x)"))
    code, out = run(oc_seat.do_wait, "ses_T", 0)
    assert code == 5 and out.count("unknown: the OpenCode server is unreachable") == 1 and "UNKNOWN after 0s" in out
    assert f"{oc_seat.SEAT_HINT} wait ses_T --max 0" in out
    monkeypatch.setattr(oc_seat, "wait_phase", lambda sid: ("running", [], ""))
    code, out = run(oc_seat.do_wait, "ses_T", 0)
    assert code == 2 and f"`{oc_seat.SEAT_HINT} wait ses_T --max 0` again" in out
    monkeypatch.setattr(oc_seat, "wait_phase", lambda sid: ("gone", [], "deleted"))
    with pytest.raises(SystemExit, match="ses_T: deleted"):
        run(oc_seat.do_wait, "ses_T", 0)


def test_wait_phase_reads_running_done_gone_and_unknown(monkeypatch):
    monkeypatch.setattr(oc_seat, "oc_get", lambda path, timeout=60: {"ses_busy": {}})
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda sid: [])
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [{"type": "idle"}])
    assert oc_seat.wait_phase("ses_busy")[0] == "running"
    assert oc_seat.wait_phase("ses_idle")[0] == "done"
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda sid: [{"id": "msg_1"}])
    assert oc_seat.wait_phase("ses_idle")[0] == "waiting"      # a pending input, no execution yet (E7O4O0 §2.2, U05)

    def missing(sid):
        raise OpenCodeError(404, "SessionNotFoundError", "Session not found")
    monkeypatch.setattr(oc_seat, "oc_inbox", missing)
    assert oc_seat.wait_phase("ses_idle")[0] == "gone"

    def down(path, timeout=60):
        raise urllib.error.URLError("Connection refused")
    monkeypatch.setattr(oc_seat, "oc_get", down)
    phase, _, why, _ = oc_seat.wait_phase("ses_idle")
    assert phase == "unknown" and "unreachable" in why


# ------------------------------------------------------------------------------------ the CLI

def cli(monkeypatch, *argv):
    monkeypatch.setattr(oc_seat.sys, "argv", ["oc_seat.py", *argv])
    return run(oc_seat.main)


def test_a_non_manager_wait_never_touches_the_registry(tmp_path, monkeypatch):
    host = FakeHost(tmp_path)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    rec = live(2)
    host.records[rec["execution_id"]] = rec
    done_receipt(host, rec["execution_id"], text="ALL DONE")
    code, out = cli(monkeypatch, "wait", rec["execution_id"])
    assert code == 0 and "ALL DONE" in out and not D.state_dir().exists()


def test_a_manager_wait_registers_closes_and_is_refused(tmp_path, monkeypatch, sleeper):
    host = FakeHost(tmp_path)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_seat, "manager_session", lambda: "193")
    rec = live(3)
    host.records[rec["execution_id"]] = rec
    done_receipt(host, rec["execution_id"], text="ALL DONE")
    D.arm(rec["execution_id"], caller(192, 100), pid=sleeper.pid)
    monkeypatch.setattr(oc_seat.oc_doorbell, "identify_caller",
                        lambda label, *a, **k: (caller(193, 200, label), None))
    code, out = cli(monkeypatch, "wait", rec["execution_id"])
    assert code == 0 and "closed Manager-Session-192" in out and "ALL DONE" in out
    assert [w["pid"] for w in D._load(D._path(rec["execution_id"]))["waiters"]] == []   # disarmed on exit
    monkeypatch.setattr(oc_seat.oc_doorbell, "identify_caller", lambda label, *a, **k: (caller(192, 100), None))
    code, out = cli(monkeypatch, "wait", rec["execution_id"])
    assert code == 0 and out.startswith("🔕 doorbell on") and "HANDED OVER to Manager-Session-193" in out
    assert "ALL DONE" not in out
    code, out = cli(monkeypatch, "wait", rec["execution_id"], "--force")
    assert code == 0 and "ALL DONE" in out



def test_the_claude_identity_read_waits_out_a_host_restart(monkeypatch):
    """A doorbell armed during a warm restart must register as its Manager's, not silently as an ordinary caller:
    the identity read is a required caller that waits (§10.2), never one fast attempt."""
    seen = {}

    class H:
        def call(self, method, **kw):
            seen["method"] = method
            seen.update(kw)
            return {"role": "Manager", "first_launched_at": 1000.0}

    def connect(*args, **kw):
        seen.update(kw)
        return H()

    monkeypatch.setattr(oc_claude, "connect", connect)
    c, note = D.identify_caller("Manager-Session-193", {"CC_CONTEXT_EXECUTION_ID": EID}, runtime="claude")
    assert c == D.Caller(EID, "claude", 1000.0, "Manager-Session-193") and note is None
    assert seen["require_seats"] is False and seen["wait"] is True and seen["method"] == "state"


# ------------------------------------------------------------------------------------ the wake line

@pytest.mark.parametrize("manager", [False, True])
@pytest.mark.parametrize("code", [0, 2, 4, 5, 9])
@pytest.mark.parametrize("socket", [False, True])
def test_manager_notifications_are_clean_but_internal_wait_codes_stay_numeric(monkeypatch, capsys, manager, code, socket):
    """A task notification is not the internal control protocol: only running and handed-over Manager calls change."""
    monkeypatch.setattr(D, "identify_caller", lambda *_: (caller(193, 200) if manager else None, None))
    monkeypatch.setattr(oc_seat, "resolve_sid", lambda sid: sid)
    monkeypatch.setattr(oc_seat, "quick_result", lambda *_: None)

    def observe(*args, **kwargs):
        print("Observation details.")
        if code == 9:
            print("🔕 doorbell on the job HANDED OVER to Manager-Session-194")
        return code

    monkeypatch.setattr(oc_seat, "do_wait", observe)
    monkeypatch.setattr(oc_seat, "socket_wait", observe)
    monkeypatch.setattr(oc_seat.oc_socket_wait, "canonical", lambda value: value)
    args = ["wait", "--socket", "[ap:JOB]"] if socket else ["wait", "ses_W"]
    monkeypatch.setattr("sys.argv", ["oc_seat.py", *args, "--max", "0"])
    assert oc_seat.main() == (0 if manager and code in (2, 9) else code)
    out = capsys.readouterr().out
    if manager and code == 2:
        assert out.startswith("⏳ still running:") and "re-arm with `bash " in out
        assert "exit 2" not in out and "failed" not in out and "failure" not in out
    if manager and code == 9:
        assert out.startswith("🔕 doorbell on the job HANDED OVER")
        assert "re-arm" not in out


def test_manager_notice_keeps_real_errors_and_their_output(capsys):
    def broken():
        print("The launch was refused. Nothing started.")
        raise SystemExit(7)
    with pytest.raises(SystemExit) as raised:
        D.manager_notice(broken, manager=True, target="the fork")
    assert raised.value.code == 7 and "Nothing started" in capsys.readouterr().out


@pytest.mark.parametrize("text,expected", [("[ap:REPORT]\nROUTE: STEERED → [ap:OTHER]", 0), ("", 4)])
def test_native_claude_fork_result_is_the_same_snapshot_used_by_the_doorbell(tmp_path, capsys, text, expected):
    host = FakeHost(tmp_path)
    record = live(6)
    record["labels"] = {"fork_source": "manager"}
    host.records[record["execution_id"]] = record
    done_receipt(host, record["execution_id"], text=text)
    result = []
    assert oc_claude.wait(record["execution_id"], host=host, max_s=0, result_text=result) == expected
    assert result == [text]
    if not text:
        assert "ended without a final Result" in capsys.readouterr().out


@pytest.mark.parametrize("text,expected", [("[ap:REPORT]\nROUTE: WAITING for the merge", 0), ("", 4)])
def test_native_opencode_fork_result_does_not_use_inherited_or_printed_text(monkeypatch, capsys, text, expected):
    own = {"type": "assistant", "content": [{"type": "text", "text": text}]}
    messages = [own, {"type": "idle", "outcome": "succeeded"}]
    monkeypatch.setattr(oc_seat.time, "sleep", lambda _: None)
    monkeypatch.setattr(oc_seat, "wait_phase", lambda _: ("done", messages, ""))
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda _: None)
    monkeypatch.setattr(oc_seat, "oc_request", lambda *a, **k: (200, {"metadata": {"fork_source": "manager"}}))
    monkeypatch.setattr(oc_seat, "split_session_turns", lambda *a: ([own], []))
    result = []
    assert oc_seat.do_wait("ses_fork", 0, result_text=result) == expected
    assert result == [text]
    if not text:
        assert "ended without a final Result" in capsys.readouterr().out


@pytest.mark.parametrize("manager", [False, True])
@pytest.mark.parametrize("code", [2, 4, 5])
def test_claude_cli_notification_does_not_change_the_native_wait(monkeypatch, capsys, manager, code):
    monkeypatch.setattr(D, "identify_caller", lambda *_: (caller(193, 200) if manager else None, None))
    monkeypatch.setattr(oc_claude, "wait", lambda *a, **k: code)
    assert oc_claude.main(["wait", EID, "--max", "0"]) == (0 if manager and code == 2 else code)
    if manager and code == 2:
        assert capsys.readouterr().out.startswith("⏳ still running:")

def test_the_wake_line_says_nothing_will_wake_you_and_names_the_background_form_for_each_runtime():
    claude = D.seat_wake_line("ses_W", D.NO_NOTICE, runtime="claude")
    opencode = D.seat_wake_line("ses_W", D.NO_NOTICE, runtime="opencode")
    terminal = D.seat_wake_line("ses_W", D.NO_NOTICE, runtime=None)
    agy = D.seat_wake_line("ses_W", D.NO_NOTICE, runtime="antigravity")
    for line in (claude, opencode, terminal, agy):
        assert line.startswith("🛎️ No doorbell (no auto-notice): ")
        assert f"`{D.SEAT} wait ses_W --max 3000`" in line and "\n" not in line
        assert line.endswith("exit 0 done · 2 running: re-arm · 4 attn · 5 UNKNOWN · 9 handed over")
        assert len(line.encode("utf-8")) < 320
    assert all(len(x.encode("utf-8")) < 275 for x in (claude, opencode, agy))
    assert "Bash run_in_background: true, timeout: 3600000" in claude and "shell" not in claude
    assert "shell background: true" in opencode and "run_in_background" not in opencode
    assert "run_command non-daemon, WaitMsBeforeAsync: 500" in agy
    assert ("Claude run_in_background/3600000" in terminal and "OpenCode background: true" in terminal
            and "Neon run_command/500" in terminal)
    assert D.SEAT.endswith("/opencode-companion/scripts/oc_seat.sh") and D.SEAT == oc_seat.SEAT_HINT
    socket = D.seat_wake_line("the job on [ap:S]", D.ONLY_LOOKS, wait='--socket "[ap:S]" --max 3000', runtime=None)
    assert "(read-only)" in socket and 'wait --socket "[ap:S]" --max 3000`' in socket
    non_cmd = D.wake_line("the 2 unwatched sessions above stop", D.ONLY_LOOKS, "each one's re-arm line above", runtime=None)
    assert non_cmd.startswith("🛎️ No doorbell when the 2 unwatched sessions above stop (read-only): each one's re-arm line above ")
    assert "-016 (ses_N)" in D.handoff_line("-016 (ses_N)") and "you need none" in D.handoff_line("x")


def test_rang_prints_the_wake_line_only_when_the_session_still_runs():
    for code in (2, 5):
        got, out = run(oc_seat.rang, "ses_R", code, wait="ses_R --max 60 --tail 20000")
        assert got == code and out.count("🛎️") == 1 and "(wait ended)" in out
        assert f"`{D.SEAT} wait ses_R --max 60 --tail 20000`" in out
    for code in (0, 1, 4, 9):
        assert run(oc_seat.rang, "ses_R", code) == (code, "")
    got, out = run(oc_seat.no_doorbell, "ses_N")
    assert got == 0 and out.startswith("🛎️ No doorbell (no auto-notice):") and "wait ses_N --max 3000`" in out


# ------------------------------------------------------------------------------------ an idle owner of a running shell

def shell_world(monkeypatch, *, shells, loaded=("/work",), directory="/work", fail=None):
    """wait_phase on an idle session whose last message is the idle marker, with its folder's live shells."""
    calls = []

    def get(path, timeout=60):
        calls.append(path)
        if path == "/api/session/active":
            return {}
        if path.startswith("/api/session/"):
            return {"id": "ses_I", "location": {"directory": directory} if directory else {}}
        if path == "/api/debug/location":
            return [{"directory": d} for d in loaded]
        if path.startswith("/api/shell?"):
            if fail:
                raise urllib.error.URLError(fail)
            return shells
        raise AssertionError(path)
    monkeypatch.setattr(oc_seat, "oc_get", get)
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda sid: [])
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [{"type": "idle"}])
    return calls


def test_an_idle_session_owning_a_running_background_shell_is_still_running(monkeypatch):
    mine = {"id": "sh_1", "status": "running", "command": "bash oc_seat.sh wait ses_W --max 3000",
            "metadata": {"sessionID": "ses_I"}}
    theirs = {"id": "sh_2", "status": "running", "command": "sleep 9", "metadata": {"sessionID": "ses_other"}}
    ended = {"id": "sh_3", "status": "completed", "command": "pytest", "metadata": {"sessionID": "ses_I"}}
    calls = shell_world(monkeypatch, shells=[mine, theirs, ended])
    phase, _, why, _ = oc_seat.wait_phase("ses_I")
    assert phase == "waiting" and why == "idle, waiting on its own background shell sh_1 `bash oc_seat.sh wait ses_W --max 3000`"
    assert "/api/shell?location%5Bdirectory%5D=%2Fwork" in calls
    shell_world(monkeypatch, shells=[theirs, ended])
    assert oc_seat.wait_phase("ses_I")[:3] == ("done", [{"type": "idle"}], "")


def test_shells_are_read_only_in_a_loaded_folder_and_an_unreadable_list_fails_closed_to_unknown(monkeypatch):
    mine = {"id": "sh_1", "status": "running", "command": "x", "metadata": {"sessionID": "ses_I"}}
    calls = shell_world(monkeypatch, shells=[mine], loaded=("/elsewhere",))
    assert oc_seat.wait_phase("ses_I")[0] == "done" and not any(c.startswith("/api/shell") for c in calls)
    calls = shell_world(monkeypatch, shells=[mine], directory=None)
    assert oc_seat.wait_phase("ses_I")[0] == "done" and "/api/debug/location" not in calls
    shell_world(monkeypatch, shells=[mine], fail="refused")
    phase, _, why, _ = oc_seat.wait_phase("ses_I")
    assert phase == "unknown" and why.startswith("its background shells could not be read") and "never assuming done" in why


def test_do_wait_names_the_shell_once_and_takes_one_settle_lap_before_done(monkeypatch):
    monkeypatch.setattr(oc_seat.time, "sleep", lambda s: None)
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: None)
    shell = "idle, waiting on its own background shell sh_1 `pytest -q`"
    laps = iter([("running", [], shell), ("running", [], shell), ("done", [], ""), ("done", [], "")])
    seen = []
    monkeypatch.setattr(oc_seat, "wait_phase", lambda sid: seen.append(sid) or next(laps))
    monkeypatch.setattr(oc_seat, "oc_request", lambda *a, **k: (503, None))
    with pytest.raises(SystemExit, match="session accounting is unavailable"):
        run(oc_seat.do_wait, "ses_S", 3000)
    assert len(seen) == 4                                   # two shell laps, the settle lap, then done


def test_do_wait_names_the_shell_on_a_still_running_return(monkeypatch):
    monkeypatch.setattr(oc_seat.time, "sleep", lambda s: None)
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: None)
    shell = "idle, waiting on its own background shell sh_1 `pytest -q`"
    monkeypatch.setattr(oc_seat, "wait_phase", lambda sid: ("waiting", [], shell, {"id": "ses_S"}))
    code, out = run(oc_seat.do_wait, "ses_S", 0)
    assert code == 2 and out.count(shell) == 2              # once when first seen, once on the ⏳ line
    assert f"⏳ ses_S still waiting after 0s ({shell}) — call `{oc_seat.SEAT_HINT} wait ses_S --max 0` again" in out
