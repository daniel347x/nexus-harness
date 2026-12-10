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


def test_the_same_manager_rearms_freely_and_disarm_removes_only_its_waiter(sleeper):
    a = D.arm("ses_T", caller(193, 200), pid=sleeper.pid)
    b = D.arm("ses_T", caller(193, 200))
    assert not b.refused and b.lines == [] and a.handed_over() is None
    b.disarm()
    assert [w["pid"] for w in live_bells("ses_T")] == [sleeper.pid]


def test_dead_or_reused_pids_are_never_live_waiters():
    p = subprocess.Popen(["true"])
    p.wait()
    D.arm("ses_T", caller(192, 100), pid=p.pid)
    new = D.arm("ses_T", caller(193, 200))
    assert new.lines == []                                                   # nothing live to close
    assert not D.alive({"pid": os.getpid(), "pid_start": "0"})               # same pid, another process start time
    assert D.alive({"pid": os.getpid(), "pid_start": D.proc_start(os.getpid())})


# ------------------------------------------------------------------------------------ the wait loops


# ------------------------------------------------------------------------------------ the CLI

def live_bells(target: str) -> list[dict]:
    """This target's live doorbell rows (P4 keeps one sb_watches row per waiter, never a JSON body)."""
    with D._store() as store:
        return [w for w in D._doorbells(D._rows(store, target)) if w.get("state") in ("open", "rang")]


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
