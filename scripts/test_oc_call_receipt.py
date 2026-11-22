"""The Manager-side receipt of a background call (oc_call_receipt), offline: the call's own identity from its stdout
(Claude Code's task file) or its OpenCode shell; the receipt read from a Manager transcript written in Claude Code's
own record forms (a task notice opening a turn, one absorbed mid-turn as a queued_command attachment, queue-operation
lines), and from a faked OpenCode session history and inbox. No host, no network, no real Manager."""
import json
import os
import subprocess
import sys

import pytest

import oc_call_receipt as rc
from oc_doorbell import proc_start

NATIVE = "b52d60ef-bc16-4b76-acf4-4642e53041ed"
MGR = "cc-" + NATIVE
TASK = "bka05x5ui"
OUT = f"/tmp/claude-1000/-mnt-e---repos-manager-sessions/{NATIVE}/tasks/{TASK}.output"


def gone_pid():
    return int(subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True,
                              check=True).stdout)


def notice(task=TASK, status="completed"):
    return (f"<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>toolu_1</tool-use-id>\n"
            f"<output-file>/tmp/x/{task}.output</output-file>\n<status>{status}</status>\n"
            f"<summary>Background command \"Forklift\" completed (exit code 0)</summary>\n</task-notification>")


def user_notice(task=TASK, **kw):
    return {"type": "user", "uuid": "u-turn", "sessionId": NATIVE, "timestamp": "2026-11-22T09:05:17Z",
            "origin": {"kind": "task-notification", "producer": "session-task"}, "turnOrigin": "task_notification",
            "message": {"role": "user", "content": notice(task)}, **kw}


def absorbed(task=TASK):
    return {"type": "attachment", "uuid": "u-absorbed", "sessionId": NATIVE, "isSidechain": False,
            "attachment": {"type": "queued_command", "commandMode": "task-notification", "prompt": notice(task),
                           "origin": {"kind": "task-notification", "producer": "session-task"}}}


def queue(operation, task=TASK, reason=None):
    return {"type": "queue-operation", "operation": operation, "sessionId": NATIVE, "content": notice(task),
            **({"reason": reason} if reason else {})}


def chatter():
    return {"type": "assistant", "uuid": "a1", "sessionId": NATIVE, "message": {"content": [{"type": "text", "text": "…"}]}}


def transcript(tmp_path, *records, tail=b""):
    path = tmp_path / f"{NATIVE}.jsonl"
    path.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in records) + tail)
    return path


def call(path, *, offset=0, manager_pid=None):
    pid = os.getpid() if manager_pid is None else manager_pid
    return {"runtime": "claude", "manager": MGR, "task_id": TASK, "output_file": OUT, "transcript": str(path),
            "offset": offset, "manager_pid": pid, "manager_start": proc_start(os.getpid())}


# ----------------------------------------------------------------------------- the call's own identity

def claude_env(**kw):
    return {"CC_CONTEXT_EXECUTION_ID": MGR, "CLAUDE_PID": str(os.getpid()), **kw}


def test_a_claude_background_call_knows_its_task_from_its_own_stdout(tmp_path):
    path = transcript(tmp_path, chatter())
    got, why = rc.own_call(claude_env(), runtime="claude", readlink=lambda p: OUT, transcript_of=lambda eid: path)
    assert why == "" and got == {"runtime": "claude", "manager": MGR, "task_id": TASK, "output_file": OUT,
                                 "transcript": str(path), "offset": path.stat().st_size, "manager_pid": os.getpid(),
                                 "manager_start": proc_start(os.getpid())}


@pytest.mark.parametrize("env,link,found,why", [
    (claude_env(), "pipe:[123]", True, "not a background task of this Manager"),                 # a foreground call
    (claude_env(), OUT.replace(NATIVE, "00000000-0000-0000-0000-000000000000"), True, "not a background task"),
    (claude_env(CLAUDE_PID=""), OUT, True, "cannot be identified (CLAUDE_PID)"),
    (claude_env(), OUT, False, "transcript is not on disk")])
def test_anything_but_this_managers_own_background_task_is_refused_with_why(tmp_path, env, link, found, why):
    path = transcript(tmp_path, chatter())
    got, said = rc.own_call(env, runtime="claude", readlink=lambda p: link,
                            transcript_of=lambda eid: path if found else None)
    assert got is None and why in said


def test_an_opencode_call_is_its_shell_found_by_pid_ancestry():
    got, why = rc.own_call({"OPENCODE_SESSION_ID": "ses_mgr"}, runtime="opencode",
                           shell_of=lambda sid: ({"id": "sh_7", "file": "/tmp/o/sh_7.out"}, "/mnt/e/x"))
    assert why == "" and got == {"runtime": "opencode", "manager": "ses_mgr", "shell_id": "sh_7",
                                 "directory": "/mnt/e/x", "output_file": "/tmp/o/sh_7.out"}
    assert rc.own_call({"OPENCODE_SESSION_ID": "ses_mgr"}, runtime="opencode",
                       shell_of=lambda sid: (None, None))[0] is None
    assert rc.own_call({}, runtime=None)[0] is None


def test_the_probe_checks_the_transcripts_form_and_the_managers_process(tmp_path):
    path = transcript(tmp_path, chatter(), user_notice("bolder"))
    assert rc.probe(call(path)) is None
    odd = transcript(tmp_path, chatter(), {**user_notice(), "message": {"content": "<task-notification>new form"}})
    assert "not in the form this script reads" in rc.probe(call(odd))
    foreign = transcript(tmp_path, {**chatter(), "sessionId": "other"})
    assert "no record of this session" in rc.probe(call(foreign))
    moved = {**call(path), "manager_start": "0"}
    assert "not the one this call runs under" in rc.probe(moved)


# ----------------------------------------------------------------------------- Claude: the transcript decides

@pytest.mark.parametrize("record", [user_notice(), absorbed()])
def test_a_model_facing_notice_naming_its_task_is_the_receipt(tmp_path, record):
    path = transcript(tmp_path, chatter(), queue("enqueue"), record, chatter())
    got = rc.receipt(call(path), ended_for=5)
    assert got["verdict"] == "received" and got["evidence"]["status"] == "completed"
    assert got["evidence"]["uuid"] == record["uuid"]


@pytest.mark.parametrize("records,ended_for,verdict,why", [
    ([queue("enqueue")], 600, "pending", "queued in the live Manager"),
    ([queue("enqueue"), queue("remove", reason="absorbed_mid_turn")], 600, "pending", "queued"),   # record not yet flushed
    ([queue("enqueue"), queue("remove", reason="cancelled")], 5, "lost", "removed from the Manager's queue unread"),
    ([queue("enqueue"), queue("remove", reason="cancelled"), queue("enqueue")], 600, "pending", "queued"),   # a requeue
    ([], 5, "pending", "not queued yet"),
    ([], rc.NOTICE_GRACE, "lost", "no notice was queued for it"),                     # stopped or killed: none queued
    ([user_notice("bother"), absorbed("bother")], 600, "lost", "no notice was queued"),   # another task's notices
    ([user_notice(isSidechain=True)], 600, "lost", "no notice was queued")])        # a subagent's chain is not the Manager's
def test_queued_pending_dropped_and_never_queued_are_told_apart(tmp_path, records, ended_for, verdict, why):
    path = transcript(tmp_path, chatter(), *records)
    got = rc.receipt(call(path), ended_for=ended_for)
    assert (got["verdict"], why in got["why"]) == (verdict, True)


def test_a_notice_queued_in_a_manager_process_that_ended_is_lost(tmp_path):
    path = transcript(tmp_path, queue("enqueue"))
    got = rc.receipt(call(path, manager_pid=gone_pid()), ended_for=5)
    assert got["verdict"] == "lost" and "process ended before its notice reached the conversation" in got["why"]


def test_only_the_transcript_after_the_claim_counts_and_a_half_written_line_is_skipped(tmp_path):
    path = transcript(tmp_path, user_notice())            # an older call with the same id is no receipt for this one
    offset = path.stat().st_size
    with path.open("ab") as fh:
        fh.write(json.dumps(user_notice()).encode()[:40])  # Claude Code still writing the line
    got = rc.receipt(call(path, offset=offset), ended_for=5)
    assert got["verdict"] == "pending"
    with path.open("ab") as fh:
        fh.write(b"\n" + json.dumps(user_notice()).encode() + b"\n")
    assert rc.receipt(call(path, offset=offset), ended_for=5)["verdict"] == "received"


def test_an_unreadable_transcript_is_unknown_never_a_guess(tmp_path):
    got = rc.receipt(call(tmp_path / "missing.jsonl"), ended_for=10_000)
    assert got["verdict"] == "unknown" and "cannot be read" in got["why"]
    assert rc.receipt({"runtime": "?"})["verdict"] == "unknown"


# ----------------------------------------------------------------------------- OpenCode: the session history decides

@pytest.fixture
def opencode(monkeypatch):
    import oc_client
    world = {"history": [], "inbox": [], "shell": {"status": "completed"}, "fail": None}

    def messages(sid, type=None):
        if world["fail"]:
            raise RuntimeError(world["fail"])
        assert (sid, type) == ("ses_mgr", "synthetic")
        return list(world["history"])
    monkeypatch.setattr(oc_client, "oc_messages", messages)
    monkeypatch.setattr(oc_client, "oc_inbox", lambda sid: list(world["inbox"]))
    monkeypatch.setattr(oc_client, "oc_get", lambda path, **k: dict(world["shell"]))
    return world


OC = {"runtime": "opencode", "manager": "ses_mgr", "shell_id": "sh_7", "directory": "/mnt/e/x"}


def shell_notice(state="completed", shell="sh_7"):
    return {"id": "msg_n1", "type": "synthetic", "text": f'<shell id="{shell}" state="{state}" command="oc.sh …">',
            "metadata": {"source": "shell", "shellID": shell, "jobID": shell, "state": state, "exit": 0}}


@pytest.mark.parametrize("setup,ended_for,verdict", [
    ({"history": [shell_notice()]}, 5, "received"),
    ({"history": [shell_notice("cancelled")]}, 5, "lost"),                      # no output in that notice
    ({"history": [shell_notice(shell="sh_other")], "inbox": [{"payload": {"metadata": {"shellID": "sh_7"}}}]}, 600,
     "pending"),
    ({"shell": {"status": "running"}}, 600, "pending"),
    ({}, 5, "pending"),
    ({}, rc.NOTICE_GRACE, "lost"),
    ({"fail": "the server restarts"}, 10_000, "unknown")])
def test_the_opencode_receipt_is_the_completed_shell_notice_in_the_managers_history(opencode, setup, ended_for, verdict):
    opencode.update(setup)
    assert rc.receipt(OC, ended_for=ended_for)["verdict"] == verdict
