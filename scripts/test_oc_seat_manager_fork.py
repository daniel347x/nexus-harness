"""`oc_seat quick --fork-self`, offline: a Claude Manager forks itself into a quick fork worker. The opening note's
contract (the FORK sentence every reader keys on), the main-chain check on fixture transcripts (a busy Manager, a
manager-quick subagent caller, a backgrounded call), the guards (no Manager environment, an old host, a fork caller,
room, live forks, stray flags), the title and labels, and the boom's fork-source grouping. No host, no network."""
import json
import sys
import uuid
from pathlib import Path

import pytest

import oc_backend
import oc_claude
import oc_claude_usage
import oc_claude_view
import oc_running
import oc_seat
import oc_telemetry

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
    refused("3 forks of this Manager are still live")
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
