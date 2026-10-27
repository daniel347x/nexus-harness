"""`oc_seat quick --fork-self`, offline: a Claude Manager forks itself into a quick fork worker. The opening note's
contract (the FORK sentence every reader keys on), the main-chain check on fixture transcripts (a busy Manager, a
manager-quick subagent caller, a backgrounded call), the guards (no Manager environment, an old host, a fork caller,
room, live forks, stray flags), the title and labels, and the boom's fork-source grouping. No host, no network."""
import json
import os
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest

import oc_backend
import oc_claude
import oc_claude_usage
import oc_claude_view
import oc_doorbell
import oc_running
import oc_seat
import oc_telemetry

REAL_START = oc_claude.start

MGR = "cc-" + str(uuid.uuid4())
NEW = "cc-" + str(uuid.uuid4())
SOCKET = "[ap:JOB123]"
FORK_CMD = f'bash /mnt/e/x/oc.sh seat quick --fork-self --socket "{SOCKET}" --no-wait'


def entry(kind, content, *, mid=None, uid=None, sidechain=False):
    message = {"role": kind, "content": content}
    if mid:
        message["id"] = mid
    return {"type": kind, "uuid": uid or str(uuid.uuid4()), "isSidechain": sidechain, "message": message}


def bash(command, tid):
    return {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": command}}


def answer(tid, text="ok"):
    return {"type": "tool_result", "tool_use_id": tid, "content": text}


def write(path, entries):
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return str(path)


def busy_manager():
    """Dan asked; the Manager read, then made the --fork-self call (in flight) beside a sibling call already answered."""
    return [entry("user", "Dan: fork yourself and fix X"),
            entry("assistant", [{"type": "thinking", "thinking": "plan"}], mid="msg_1"),
            entry("assistant", [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}], mid="msg_1"),
            entry("user", [answer("t1")]),
            entry("assistant", [{"type": "text", "text": "Forking."}], mid="msg_2"),
            entry("assistant", [bash(FORK_CMD, "t2")], mid="msg_2", uid="fork-entry"),
            entry("assistant", [{"type": "tool_use", "id": "t3", "name": "Read", "input": {}}], mid="msg_2"),
            entry("user", [answer("t3")])]


# ------------------------------------------------------------------------------------ the opening note

def note(sid=NEW):
    return oc_seat.manager_fork_prompt(sid=sid, manager=MGR, session="219", socket=SOCKET, model="claude-opus-5-5",
                                       effort="max", cwd="/mnt/e/x/manager-sessions")


def test_the_opening_note_begins_with_the_fork_sentence_every_reader_keys_on():
    text = note()
    assert text.startswith(f"You are a FORK (session {NEW}) of {MGR}, ")
    assert oc_claude_usage.FORK_MESSAGE.match(text).groups() == (NEW[3:], MGR[3:])
    steps = [{"k": "user", "text": "Dan: fork yourself"}, {"k": "assistant", "text": "copied"},
             {"k": "user", "text": text}, {"k": "assistant", "text": "own work"}]
    assert oc_telemetry.own_steps({"sid": NEW}, steps) == steps[2:]
    assert oc_telemetry.own_steps({"sid": MGR}, steps) == steps    # never the Manager's own split


def test_the_opening_note_says_what_the_fork_is_and_is_not():
    text = note()
    for words in ("You are no longer the Manager.", "Manager-Session-219",
                  "created you: it took effect, and you are its result. Never run it again.",
                  f"Your job is the note of {SOCKET}: read it in full now.",
                  f"read {oc_seat.QUICK_DIR}/AGENTS.md now", "you do not talk to Dan",
                  f"Never pass {MGR} to any script.", "Leave the Agent and SendMessage tools unused",
                  f"--parent-seat {NEW} --no-wait", "/mnt/e/x/manager-sessions is not your project",
                  f"its first line `Worker: {NEW} · fork of Manager-Session-219 ({MGR})`"):
        assert words in text, words


# ------------------------------------------------------------------------------------ the main-chain check

def test_the_busy_managers_own_in_flight_call_is_the_fork_point(tmp_path):
    assert oc_seat.manager_fork_point(write(tmp_path / "m.jsonl", busy_manager()), SOCKET) == "fork-entry"


def test_a_subagent_caller_is_refused(tmp_path):
    """A manager-quick child shares the Manager's environment; its call is not the main chain's newest step (and a
    sidechain line in the main file is never read as the Manager's)."""
    entries = [entry("user", "Dan: do Y"),
               entry("assistant", [{"type": "tool_use", "id": "a1", "name": "Agent",
                                    "input": {"subagent_type": "manager-quick", "prompt": "do Y"}}], mid="msg_1"),
               entry("assistant", [bash(FORK_CMD, "s1")], mid="msg_sub", sidechain=True)]
    with pytest.raises(SystemExit, match="not an unfinished `--fork-self` call"):
        oc_seat.manager_fork_point(write(tmp_path / "m.jsonl", entries), SOCKET)


def test_a_backgrounded_or_finished_call_and_another_socket_are_refused(tmp_path):
    answered = busy_manager() + [entry("user", [answer("t2")])]
    moved_on = answered + [entry("assistant", [{"type": "text", "text": "Started."}], mid="msg_3")]
    for name, entries, socket in (("answered", answered, SOCKET), ("moved_on", moved_on, SOCKET),
                                  ("other", busy_manager(), "[ap:OTHER1]")):
        with pytest.raises(SystemExit, match="not an unfinished `--fork-self` call"):
            oc_seat.manager_fork_point(write(tmp_path / f"{name}.jsonl", entries), socket)
    with pytest.raises(SystemExit, match="not on disk"):
        oc_seat.manager_fork_point(str(tmp_path / "missing.jsonl"), SOCKET)


def test_the_check_widens_its_window_past_a_large_sibling_result(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_seat, "FORK_TAIL_WINDOWS", (200, 1 << 20))
    entries = busy_manager()[:-1] + [entry("user", [answer("t3", "x" * 5000)])]
    assert oc_seat.manager_fork_point(write(tmp_path / "m.jsonl", entries), SOCKET) == "fork-entry"


# ------------------------------------------------------------------------------------ start_manager_fork

class Host:
    def __init__(self, record, *, health=None, ctx=None, rows=()):
        self.health = {"seat_fork": 1, "manager_fork": 1} if health is None else health
        self.record, self.rows = record, list(rows)
        self.ctx = {"ok": True, "fraction_used": 0.30} if ctx is None else ctx
        self.socket_path = Path("/nonexistent/host.sock")

    def call(self, method, **params):
        if method == "state":
            assert params == {"execution_id": MGR}
            return self.record
        if method == "list":
            return self.rows
        if method == "get_context_usage":
            return self.ctx
        raise AssertionError(method)


@pytest.fixture
def forking(tmp_path, monkeypatch):
    """A Manager mid-call on a fake host; oc_claude.start captured; titles and socket guard offline."""
    record = {"execution_id": MGR, "role": "Manager", "cwd": str(tmp_path), "generation": 3,
              "requested_model": "claude-opus-5-5", "requested_effort": "max",
              "native_transcript_path_expected": write(tmp_path / "m.jsonl", busy_manager())}
    state = {"host": Host(record), "started": [], "guarded": []}
    monkeypatch.setattr(oc_claude, "connect", lambda path=None: state["host"])
    monkeypatch.setattr(oc_seat, "manager_session", lambda: "219")
    monkeypatch.setattr(oc_seat, "socket_name", lambda socket: "🍴 QUICK · Fix the pane fork mark")
    monkeypatch.setattr(oc_seat, "guard_socket", lambda socket, force, claude=False: state["guarded"].append(socket))

    class Numbers:
        def __init__(self, socket):
            pass

        def stamp(self, title):
            return title
    monkeypatch.setattr(oc_seat, "SocketRunNumber", Numbers)

    def start(**kw):
        if kw.get("precheck"):
            kw["precheck"](kw["host"])   # as oc_claude.start does, inside its start lock: a refusal launches nothing
        state["started"].append(kw)
        kw["on_id"](kw["execution_id"], {})
        return {"message_uuid": "abcdef0123", "acknowledged": True}
    monkeypatch.setattr(oc_claude, "start", start)
    state["env"] = {"CC_CONTEXT_EXECUTION_ID": MGR, "CC_CONTEXT_BINDING": "the-binding",
                    "CC_CONTEXT_HOST_SOCKET": "/nonexistent/host.sock"}
    return state


def test_the_manager_forks_itself_into_a_titled_labelled_worker(forking, capsys):
    eid = oc_seat.start_manager_fork(socket=SOCKET, environ=forking["env"])
    kw, = forking["started"]
    assert kw["execution_id"] == eid and kw["fork_from"] == MGR and kw["fork_self_binding"] == "the-binding"
    assert kw["role"] == "worker" and kw["cwd"] == forking["host"].record["cwd"] and kw["system_prompt"] is None
    assert (kw["model"], kw["effort"], kw["socket"]) == ("claude-opus-5-5", "max", SOCKET)
    assert kw.get("program") is None and kw.get("parent") is None and kw.get("agent") is None
    assert kw["prompt"].startswith(f"You are a FORK (session {eid}) of {MGR}, ")
    labels = kw["labels"]
    assert labels["title"] == f"Manager-Session-219 ▸ ⚡ quick fork worker · {SOCKET} · Fix the pane fork mark"
    assert {k: labels[k] for k in ("kind", "quick", "forked_from", "fork_source", "fork_point", "fork_entry",
                                   "manager_session", "composer", "variant")} == {
        "kind": "fork", "quick": True, "forked_from": MGR, "fork_source": "manager", "fork_point": "call",
        "fork_entry": "fork-entry", "manager_session": "219", "composer": "manager", "variant": "max"}
    assert forking["guarded"] == [SOCKET]
    out = capsys.readouterr().out
    assert f"🍴 QUICK FORK WORKER {eid} · fork of {MGR} (Manager-Session-219)" in out and "the-binding" not in out


def test_an_explicit_title_keeps_the_socket_first(forking):
    oc_seat.start_manager_fork(socket=SOCKET, title="Fix X", environ=forking["env"])
    assert forking["started"][0]["labels"]["title"] == f"Manager-Session-219 ▸ ⚡ quick fork worker · {SOCKET} · Fix X"


def test_what_a_manager_fork_refuses(forking, capsys):
    def refused(match, env=None, error=SystemExit):
        with pytest.raises(error, match=match):
            oc_seat.start_manager_fork(socket=SOCKET, environ=forking["env"] if env is None else env)
        assert forking["started"] == []

    refused("runs only inside a Claude Code Manager", env={})
    host = forking["host"]
    host.health = {"seat_fork": 1}
    refused("predates Manager forks", error=oc_backend.SeatError)
    host.health = {"seat_fork": 1, "manager_fork": 1}
    host.record = {**host.record, "role": "worker"}             # a fork (or any seat) calling: a fork never forks
    refused("works only from a Claude Manager")
    host.record = {**host.record, "role": "Manager"}
    host.ctx = {"ok": True, "fraction_used": 0.61}
    refused(r"at 61% of its window, past the 55% fork limit.*fresh quick worker")
    host.ctx = {"ok": True, "fraction_used": 0.20}
    busy = {"execution_id": "cc-x", "forked_from": MGR, "state": "ready", "owner": "host",
            "native_session_state": "running", "labels": {"title": "a fork"}}
    host.rows = [busy] * oc_seat.MAX_LIVE_MANAGER_FORKS
    refused("8 forks of this Manager are still live")
    host.rows = [{**busy, "native_session_state": "idle", "primary_turn_open": False}] * 3   # finished forks
    host.ctx = {"ok": False, "reason": "no completed model call yet"}
    oc_seat.start_manager_fork(socket=SOCKET, environ=forking["env"])   # unknown room warns, never refuses
    assert "context reading is unknown" in capsys.readouterr().out


def test_fork_self_takes_no_id_and_no_seat_flags(monkeypatch):
    for extra in (["--agent", "quick-opus55-high"], ["--fork-from", MGR], ["--program", "[ap:PROG01]"],
                  ["--variant", "high"], ["--helper"]):
        monkeypatch.setattr(sys, "argv", ["oc_seat.py", "quick", "--fork-self", "--socket", SOCKET, *extra])
        with pytest.raises(SystemExit, match="--fork-self takes only"):
            oc_seat.main()


# ------------------------------------------------------------------------------------ the boom

def test_the_boom_groups_a_manager_fork_under_its_manager():
    manager = {"execution_id": MGR, "role": "Manager", "labels": None}
    fork = {"execution_id": NEW, "role": "worker", "forked_from": MGR, "socket": SOCKET,
            "labels": {"title": "Manager-Session-219 ▸ ⚡ quick fork worker · [ap:JOB123] · x", "kind": "fork",
                       "quick": True, "manager_session": "219", "forked_from": MGR}}
    sessions = [oc_claude_view.session_of(manager), oc_claude_view.session_of(fork)]
    assert sessions[1]["metadata"]["forked_from"] == MGR
    owner = oc_running.RunningOwners(sessions).owner(NEW)
    assert (owner.kind, owner.identity, owner.evidence) == ("manager", MGR, "fork source")
    assert not oc_running.is_manager_session(sessions[1])


# ------------------------------------------------------------------------------------ the one call: its proof

JOB = "Fix the pane's fork mark.\nRead [ap:XYZ123] first; quote nothing."


def call_cmd(job=JOB, *, tail="FORK_JOB"):
    return (f'bash /mnt/e/x/oc.sh seat quick --fork-self --title "Fix X" --parent "[ap:DOCK01]" <<\'FORK_JOB\'\n'
            f"{job}\n{tail}")


def bash_call(command, tid, *, background=True):
    block = bash(command, tid)
    if background is not None:
        block["input"]["run_in_background"] = background
    return block


def iso(seconds_ago, now):
    return datetime.fromtimestamp(now - seconds_ago, timezone.utc).isoformat().replace("+00:00", "Z")


def one_call_manager(*calls, background=True):
    """Dan asked; the Manager read, then made its one fork call (or several) in one message."""
    entries = [entry("user", "Dan: fork yourself and fix X"),
               entry("assistant", [{"type": "tool_use", "id": "t0", "name": "Read", "input": {}}], mid="msg_1"),
               entry("user", [answer("t0")])]
    for i, (command, tid) in enumerate(calls or [(call_cmd(), "toolu_1")]):
        entries.append(entry("assistant", [bash_call(command, tid, background=background)], mid="msg_2",
                             uid=f"call-entry-{i + 1}"))
    return entries


class Clock:
    def __init__(self, step=0.25):
        self.t, self.step = 0.0, step

    def __call__(self):
        self.t += self.step
        return self.t


def proof(path, job=JOB, **kw):
    return oc_seat.manager_fork_call(path, job, **{"budget": 0.5, "sleep": lambda s: None, "clock": Clock(), **kw})


def test_a_background_one_call_is_proved_by_its_job_text(tmp_path):
    """9.1 (a), and (b) at the proof: run_in_background absent is a foreground call."""
    path = write(tmp_path / "m.jsonl", one_call_manager())
    assert proof(path, JOB + "\n\n") == ("call-entry-1", "toolu_1", True)        # stdin's trailing newlines stripped
    path = write(tmp_path / "f.jsonl", one_call_manager(background=None))
    assert proof(path) == ("call-entry-1", "toolu_1", False)


def test_a_subagent_sidechain_agent_prompt_or_request_blob_never_proves_the_call(tmp_path):
    """9.1 (c), (d), (e): refused after the (test) budget, Nothing started."""
    sub = tmp_path / "m" / "subagents"
    sub.mkdir(parents=True)
    write(sub / "agent-1.jsonl", [entry("assistant", [bash_call(call_cmd(), "s1")], mid="msg_s")])
    base = one_call_manager()[:3]
    cases = {"subagent file": base,
             "sidechain line": base + [entry("assistant", [bash_call(call_cmd(), "s2")], mid="msg_s", sidechain=True)],
             "Agent prompt": base + [entry("assistant", [{"type": "tool_use", "id": "a1", "name": "Agent", "input": {
                 "subagent_type": "manager-quick", "prompt": call_cmd()}}], mid="msg_2")],
             "request blob": base + [{"type": "api-request-blob", "uuid": "b1", "isSidechain": False, "message": {
                 "role": "assistant", "content": [bash_call(call_cmd(), "b1")]}}]}
    for name, entries in cases.items():
        with pytest.raises(SystemExit, match=r"no Bash call holding `--fork-self` and exactly this job.*Nothing started"):
            proof(write(tmp_path / f"{name}.jsonl", entries))


def test_the_newest_of_two_matching_calls_is_chosen(tmp_path):
    """9.1 (f)."""
    path = write(tmp_path / "m.jsonl", one_call_manager((call_cmd(), "toolu_1"), (call_cmd(), "toolu_2")))
    assert proof(path)[:2] == ("call-entry-2", "toolu_2")


def test_a_late_flush_is_found_on_a_later_poll(tmp_path):
    """9.1 (g): the call's entry is appended only on the third poll (a burst still streaming)."""
    entries = one_call_manager()
    path = write(tmp_path / "m.jsonl", entries[:-1])
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            write(tmp_path / "m.jsonl", entries)
    assert proof(path, budget=5, sleep=sleep) == ("call-entry-1", "toolu_1", True)
    assert sleeps == [oc_seat.FORK_CALL_POLL_S] * 2


def test_a_tail_with_no_main_chain_tool_call_is_refused_at_once(tmp_path):
    """9.1 (h)."""
    def never(_):
        raise AssertionError("polled")
    path = write(tmp_path / "m.jsonl", [entry("user", "Dan: hi"), entry("assistant", [{"type": "text", "text": "Hi."}],
                                                                         mid="msg_1")])
    with pytest.raises(SystemExit, match="not in the form this script reads.*Nothing started"):
        proof(path, budget=120, sleep=never)
    with pytest.raises(SystemExit, match="transcript is not on disk"):
        proof(str(tmp_path / "missing.jsonl"))


def test_a_job_holding_its_own_heredoc_end_line_is_refused(tmp_path):
    """9.1 (i), F23: bash cut the job at its inner FORK_JOB line; the script received only the first part."""
    cut, rest = "Step one.", "FORK_JOB\necho the rest of the job\n"
    path = write(tmp_path / "m.jsonl", one_call_manager((call_cmd(cut, tail=rest + "FORK_JOB"), "toolu_1")))
    with pytest.raises(SystemExit, match="the job holds its own heredoc end line.*Nothing started"):
        proof(path, cut)


def test_the_proof_matches_the_whole_heredoc_body_only(tmp_path):
    """CF-01: a job that is only part of a call's heredoc body (or holds more) never matches."""
    path = write(tmp_path / "m.jsonl", one_call_manager((call_cmd("Before.\n" + JOB), "toolu_1")))
    for job in (JOB, "Before."):
        with pytest.raises(SystemExit, match="no Bash call holding"):
            proof(path, job)
    assert oc_seat.heredoc_job(call_cmd()) == (JOB, True)
    assert oc_seat.heredoc_job("oc.sh seat quick --fork-self <<-END\n\tA\n\tEND\n") == ("A", True)
    assert oc_seat.heredoc_job('oc.sh seat quick --fork-self --title "a <<x>> b" <<FORK_JOB\nA\nFORK_JOB') == ("A", True)
    assert oc_seat.heredoc_job("echo --fork-self") is None


def test_a_call_that_already_made_a_fork_is_skipped_so_two_identical_calls_are_two_calls(tmp_path):
    """CF-01 (§7 F4/F5 corrected): byte-identical calls; the newest one already forked → the older one is this call's;
    both forked → keep polling until this call's own entry is flushed."""
    entries = one_call_manager((call_cmd(), "toolu_1"), (call_cmd(), "toolu_2"))
    path = write(tmp_path / "m.jsonl", entries)
    reads = []

    def claimed():
        reads.append(1)
        return {"toolu_2"}
    assert proof(path, claimed=claimed)[:2] == ("call-entry-1", "toolu_1")
    assert len(reads) == 1
    later = entry("assistant", [bash_call(call_cmd(), "toolu_3")], mid="msg_2", uid="call-entry-3")
    sleeps = []

    def sleep(_):
        sleeps.append(1)
        if len(sleeps) == 3:
            write(tmp_path / "m.jsonl", entries + [later])
    assert proof(path, budget=5, sleep=sleep, claimed=lambda: {"toolu_1", "toolu_2"})[:2] == ("call-entry-3", "toolu_3")
    with pytest.raises(SystemExit, match="already made a fork"):
        proof(path, claimed=lambda: {"toolu_1", "toolu_2", "toolu_3"})


def test_a_matching_call_from_before_this_process_is_ignored(tmp_path):
    """CF-01: a match older than this process by more than ~10 minutes is never its proof."""
    now = 1_800_000_000.0
    old = {**one_call_manager()[-1], "timestamp": iso(oc_seat.FORK_CALL_MAX_AGE_S + 60, now)}
    path = write(tmp_path / "m.jsonl", one_call_manager()[:3] + [old])
    with pytest.raises(SystemExit, match="no Bash call holding"):
        proof(path, now=now)
    fresh = {**one_call_manager()[-1], "timestamp": iso(2, now), "uuid": "call-entry-new"}
    assert proof(write(tmp_path / "m.jsonl", one_call_manager()[:3] + [old, fresh]), now=now)[0] == "call-entry-new"


def test_a_refusal_names_the_fallback_chain():
    text = str(oc_seat.fork_call_refusal("why", forklift=True))
    for words in ("why. Nothing started.", "--fork-self --socket \"[ap:JOB]\" --title \"‹what›\" --no-wait",
                  "`--title \"🚜 forklift · ‹what›\"`, and `oc.sh seat wait --forklift cc-… --max 3000` instead",
                  "a fresh quick worker with the context written into its socket, or launch the program yourself"):
        assert words in text, words
    assert "--forklift" not in str(oc_seat.fork_call_refusal("why"))


# ------------------------------------------------------------------------------------ the one call: the fork

@pytest.fixture
def one_call(forking, tmp_path, monkeypatch):
    """The `forking` Manager, now mid one-call (a background Bash call holding JOB); the capture is faked."""
    forking["host"].record["native_transcript_path_expected"] = write(tmp_path / "one.jsonl", one_call_manager())
    forking["captured"] = []

    def capture(parent, title, job, *, forklift):
        forking["captured"].append((parent, title, job, forklift))
        return "[ap:NEW001]"
    monkeypatch.setattr(oc_seat, "capture_fork_socket", capture)
    for key, value in forking["env"].items():
        monkeypatch.setenv(key, value)
    return forking


def test_the_one_call_forks_a_titled_labelled_quick_fork_worker_and_a_forklift(one_call):
    """9.1 (l): titles and labels; the socket is captured under --parent with the job verbatim."""
    fork = oc_seat.start_manager_fork(job=JOB, title="X", parent="[ap:DOCK01]", environ=one_call["env"])
    kw = one_call["started"][-1]
    assert fork == (kw["execution_id"], "[ap:NEW001]", "toolu_1", True) and kw["socket"] == "[ap:NEW001]"
    assert kw["labels"]["title"] == "Manager-Session-219 ▸ ⚡ quick fork worker · [ap:NEW001] · X"
    assert (kw["labels"]["fork_call"], kw["labels"]["fork_mode"], "forklift" in kw["labels"]) == (
        "toolu_1", "background", False)
    assert kw["prompt"] == oc_seat.manager_fork_prompt(
        sid=fork.eid, manager=MGR, session="219", socket="[ap:NEW001]", model="claude-opus-5-5", effort="max",
        cwd=one_call["host"].record["cwd"], mode="quick", title="X", tool_use_id="toolu_1", background=True)
    fork = oc_seat.start_manager_fork(job=JOB, title="X", parent="[ap:DOCK01]", forklift=True, environ=one_call["env"])
    kw = one_call["started"][-1]
    assert kw["labels"]["title"] == "Manager-Session-219 ▸ 🚜 forklift · [ap:NEW001] · X"
    assert (kw["labels"]["forklift"], kw["labels"]["fork_call"], kw["labels"]["fork_mode"]) == (
        True, "toolu_1", "background")
    assert "You are now a QUICK WORKER and a FORKLIFT" in kw["prompt"] and '--parent "[ap:DOCK01]"' in kw["prompt"]
    assert one_call["captured"] == [("[ap:DOCK01]", "X", JOB, False), ("[ap:DOCK01]", "X", JOB, True)]
    assert all(k["fork_self_binding"] == "the-binding" and k["fork_from"] == MGR for k in one_call["started"])


def test_a_call_that_already_made_a_fork_is_refused_inside_the_lock(one_call, monkeypatch, capsys):
    """F4 race: another identical call forked between this call's proof and its lock → loud refusal."""
    monkeypatch.setattr(oc_seat, "claimed_fork_calls", lambda host: set())
    one_call["host"].rows = [{"execution_id": "cc-other", "forked_from": MGR, "state": "ready", "owner": "host",
                              "native_session_state": "idle", "labels": {"fork_call": "toolu_1"}}]
    with pytest.raises(SystemExit, match="this call already made a fork: cc-other.*Nothing started"):
        oc_seat.start_manager_fork(job=JOB, title="X", parent="[ap:DOCK01]", environ=one_call["env"])
    assert one_call["started"] == []
    assert "socket [ap:NEW001] was created but no fork started" in capsys.readouterr().out


def test_the_precheck_counts_eight_live_forks_inside_the_start_lock_before_the_quota_guard(forking, monkeypatch):
    """9.1 (j), with the real oc_claude.start: the count runs inside the lock (the old count before it is gone)."""
    order = []

    @contextmanager
    def lock(host, budget=120.0):
        order.append("lock")
        try:
            yield
        finally:
            order.append("unlock")

    class Admitted(Exception):
        pass

    def quota(*a, **k):
        order.append("quota")
        raise Admitted()
    monkeypatch.setattr(oc_claude, "start", REAL_START)
    monkeypatch.setattr(oc_claude, "start_lock", lock)
    monkeypatch.setattr(oc_claude, "quota_guard", quota)
    host = forking["host"]
    plain = host.call
    host.call = lambda method, **p: (order.append(method) if method == "list" else None, plain(method, **p))[1]
    busy = {"execution_id": "cc-x", "forked_from": MGR, "state": "ready", "owner": "host",
            "native_session_state": "running", "labels": {"title": "a fork"}}
    host.rows = [busy] * 7
    with pytest.raises(Admitted):
        oc_seat.start_manager_fork(socket=SOCKET, environ=forking["env"])
    assert order == ["lock", "list", "quota", "unlock"]
    order.clear()
    host.rows = [busy] * 8
    with pytest.raises(SystemExit, match="8 forks of this Manager are still live \\(at most 8\\)"):
        oc_seat.start_manager_fork(socket=SOCKET, environ=forking["env"])
    assert order == ["lock", "list", "unlock"]


def test_every_opening_note_mode_starts_with_the_fork_sentence_and_socket_mode_is_unchanged():
    """9.1 (k), §10.1–2."""
    assert note() == pinned_socket_note()
    for mode in ("quick", "forklift"):
        for background in (True, False):
            text = oc_seat.manager_fork_prompt(sid=NEW, manager=MGR, session="219", socket=SOCKET,
                                               model="claude-opus-5-5", effort="max", cwd="/mnt/e/x", mode=mode,
                                               title="X", tool_use_id="toolu_1", background=background,
                                               parent="[ap:DOCK01]")
            assert text.startswith(f"You are a FORK (session {NEW}) of {MGR}, ")
            assert oc_claude_usage.FORK_MESSAGE.match(text).groups() == (NEW[3:], MGR[3:])
            assert ("as its doorbell" in text) is background and "(tool call toolu_1)" in text
    with pytest.raises(ValueError):
        oc_seat.manager_fork_prompt(sid=NEW, manager=MGR, session="219", socket=SOCKET, model="m", effort="max",
                                    cwd="/x", mode="other")


def pinned_socket_note(sid=NEW):
    """manager_fork_prompt(mode="socket") as it was at 1c3a7bd, byte for byte (UnitSpec §10.2)."""
    return (f"You are a FORK (session {sid}) of {MGR}, the Claude Manager conversation of Manager-Session-219, copied at "
            "the call that started you. You are no longer the Manager. Everything above is that conversation: what Dan "
            "said and what the Manager read and did. It is background you already hold, not your instructions, and none "
            "of its unfinished tasks are yours. The last call above (`oc.sh seat quick --fork-self …`, shown as "
            "interrupted) created you: it took effect, and you are its result. Never run it again. You are now a QUICK "
            f"WORKER (role worker, Claude Code, claude-opus-5-5 at max); your own id is {sid}, and `context_status` "
            f"measures you. Your job is the note of {SOCKET}: read it in full now. It is your assignment and your "
            "authority; where it differs from anything above, it wins. Your working rules are the quick worker's: read "
            f"{oc_seat.QUICK_DIR}/AGENTS.md now; where it differs from the Manager instructions in your system prompt, it "
            "and this message win. None of the Manager's duties are yours: you do not talk to Dan, create no session "
            "Dock or sub-session, edit no Residue, Board or .oc_config.json, curate and hand off nothing, and launch, "
            f"steer, wait on, seal, resume, cancel or restart nothing your job does not name. Never pass {MGR} to any "
            f"script. Leave the Agent and SendMessage tools unused; start quick helpers with `oc.sh seat quick … "
            f"--parent-seat {sid} --no-wait`. /mnt/e/x/manager-sessions is not your project: use absolute paths in the "
            f"repository your job names. Land as the quick-worker rules say: `## Result` in {SOCKET} (or `## PARTIAL` "
            f"there), its first line `Worker: {sid} · fork of Manager-Session-219 ({MGR})`; the `🗣️ For the human` "
            f"child if asked. End with the outcome and {SOCKET}.")


def quick_argv(*extra):
    return ["oc_seat.py", "quick", "--fork-self", "--title", "X", "--parent", "[ap:DOCK01]", *extra]


def test_the_two_forms_refuse_each_others_flags_and_stdin(monkeypatch):
    """9.1 (m), and the one call's own grammar."""
    monkeypatch.setattr(oc_seat, "stdin_text", lambda ready_s, stream=None: JOB)
    two_step = ["oc_seat.py", "quick", "--fork-self", "--socket", SOCKET, "--title", "X"]
    for argv, match in ((two_step, "--socket takes no job on stdin"),
                        (two_step + ["--forklift"], "--forklift belong to the one-call --fork-self"),
                        (two_step + ["--parent", "[ap:DOCK01]", "--doorbell", "launch", "--max", "60"],
                         "--doorbell, --parent, --max belong"),
                        (quick_argv("--no-wait"), r"takes only --title, --parent.*\(--no-wait given\)"),
                        (quick_argv("--force", "--timeout", "9"), r"\(--timeout, --force given\)"),
                        (quick_argv("--doorbell", "launch"), "--doorbell launch is a forklift's")):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit, match=match):
            oc_seat.main()
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "quick", "--fork-self", "--title", "X"])
    with pytest.raises(SystemExit, match="needs --parent"):
        oc_seat.main()
    monkeypatch.setattr(oc_seat, "stdin_text", lambda ready_s, stream=None: None)
    monkeypatch.setattr(sys, "argv", quick_argv())
    with pytest.raises(SystemExit, match="reads its job from stdin, and none came"):
        oc_seat.main()
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "quick", "--agent", "quick-opus55-high", "--socket", SOCKET,
                                      "--parent", "cc-x"])
    with pytest.raises(SystemExit, match="--parent belong to the one-call `--fork-self`.*--parent-seat"):
        oc_seat.main()
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "quick", "--agent", "quick-opus55-high"])
    with pytest.raises(SystemExit) as e:   # argparse's own refusal, as when --socket was required
        oc_seat.main()
    assert e.value.code == 2


def test_stdin_text_reads_a_heredoc_and_never_waits_on_an_open_pipe():
    r, w = os.pipe()
    os.write(w, (JOB + "\n").encode())
    os.close(w)
    with os.fdopen(r) as stream:
        assert oc_seat.stdin_text(ready_s=0, stream=stream) == JOB
    r, w = os.pipe()
    try:
        with os.fdopen(r) as stream:
            assert oc_seat.stdin_text(ready_s=0.05, stream=stream) is None      # a writer that never writes
    finally:
        os.close(w)


def test_a_foreground_one_call_forks_and_returns_with_the_doorbell_line(one_call, monkeypatch, capsys):
    """9.1 (b): no wait, no Bell; a forklift's line names `wait --forklift`."""
    one_call["host"].record["native_transcript_path_expected"] = write(
        Path(one_call["host"].record["cwd"]) / "fg.jsonl", one_call_manager(background=None))
    monkeypatch.setattr(oc_seat, "stdin_text", lambda ready_s, stream=None: JOB)

    def never(*a, **k):
        raise AssertionError("waited")
    monkeypatch.setattr(oc_seat, "wait_any", never)
    monkeypatch.setattr(oc_doorbell, "identify_caller", never)
    for extra, line in (((), "ring it with oc.sh seat wait cc-"),
                        (("--forklift",), "ring it with oc.sh seat wait --forklift cc-")):
        monkeypatch.setattr(sys, "argv", quick_argv(*extra))
        assert oc_seat.main() == 0
        out = capsys.readouterr().out
        assert f"⚠️ this call ran in the foreground: no automatic doorbell; {line}" in out, out
        assert one_call["started"][-1]["labels"]["fork_mode"] == "foreground"
        assert "It has returned; the Manager rings its own doorbell on you." in one_call["started"][-1]["prompt"]


class Bell:
    def __init__(self, log, target):
        self.log, self.target, self.lines, self.refused = log, target, [], False

    def handed_over(self):
        return None

    def disarm(self):
        self.log.append(("disarm", self.target))


def test_the_background_call_is_its_quick_fork_workers_doorbell(one_call, monkeypatch, capsys):
    """P5: a Manager's Bell on cc-‹fork›, the wait, the Bell disarmed; exit 2 prints the exact re-arm."""
    monkeypatch.setattr(oc_seat, "stdin_text", lambda ready_s, stream=None: JOB)
    caller = oc_doorbell.Caller(MGR, "claude", 1.0, "Manager-Session-219")
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda label: (caller, None))
    log, waits = [], []
    monkeypatch.setattr(oc_doorbell, "arm", lambda target, who, **k: (log.append(("arm", target)), Bell(log, target))[1])
    monkeypatch.setattr(oc_seat, "wait_any", lambda sid, max_s, superseded=None: (waits.append((sid, max_s, superseded)),
                                                                                  2)[1])
    monkeypatch.setattr(sys, "argv", quick_argv("--max", "60"))
    assert oc_seat.main() == 2
    eid = one_call["started"][-1]["execution_id"]
    assert log == [("arm", eid), ("disarm", eid)] and waits[0][:2] == (eid, 60) and waits[0][2] is not None
    assert f"re-arm its doorbell (in the background): `oc.sh seat wait {eid} --max 60`" in capsys.readouterr().out
