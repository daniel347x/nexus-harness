"""The strand detectors (oc_strands): both kinds of OpenCode evidence, and the lifecycle hook that must never raise.

No live OpenCode: the readers run on fake API answers and a scratch SQLite file shaped like OpenCode 2.2.6's
`session_inbox`. The sweep's own send, its ledger.json and its message ids are retired (W2-B P6): a loss is enqueued on
the injected mailbox, and that half is covered by the immutable test_w2b_strands_alloc_misc.py.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_strands as S  # noqa: E402

NOW = 1_794_200_000.0          # seconds
NOW_MS = NOW * 1000


def job(jid, sid, status="cancelled", ended_s_ago=60, command="bash oc_seat.sh wait ses_W --max 3000"):
    t = {"started": NOW_MS - 600_000}
    if ended_s_ago is not None:
        t["completed"] = NOW_MS - ended_s_ago * 1000
    return {"kind": "shell", "id": jid, "shellID": jid, "sessionID": sid, "status": status, "command": command, "time": t}


def inbox_db(tmp_path, rows):
    db = tmp_path / "opencode.db"
    with sqlite3.connect(db) as con:
        con.execute("create table session_inbox (id text primary key, session_id text not null, type text not null, "
                    "payload text not null, delivery text not null, enqueued_seq integer not null, "
                    "time_created integer not null)")
        for i, (sid, kind, payload, age_s) in enumerate(rows):
            body = payload if isinstance(payload, dict) else {"text": payload}
            con.execute("insert into session_inbox values (?,?,?,?,?,?,?)",
                        (f"msg_{i}", sid, kind, json.dumps(body), "steer", i, int(NOW_MS - age_s * 1000)))
    return db


def notice(jid, command="bash oc_seat.sh wait ses_W --max 3000", state="cancelled"):
    return {
        "text": (f'<shell id="{jid}" state="{state}" command="{command}">\n'
                 "Command cancelled because the server restarted\n</shell>"),
        "description": command,
        "metadata": {"source": "shell", "jobID": jid, "shellID": jid, "state": state},
    }



# ---------------------------------------------------------------- the evidence readers

def test_lost_jobs_are_settled_shell_jobs_older_than_the_grace():
    items = [job("sh_dead", "ses_A"), job("sh_live", "ses_B", status="running", ended_s_ago=None),
             job("sh_just", "ses_C", ended_s_ago=2), {"kind": "subagent", "id": "j", "sessionID": "ses_D",
                                                       "status": "cancelled", "time": {"completed": 1}}]
    got = S.lost_jobs(lambda path, timeout: items, NOW_MS)
    assert [(l.key, l.session, l.cause, l.state) for l in got] == [("sh_dead", "ses_A", "reload", "cancelled")]


def test_an_unreadable_job_list_is_never_read_as_empty():
    def refused(path, timeout):
        raise OSError("Connection refused")
    with pytest.raises(S.Unreadable):
        S.lost_jobs(refused, NOW_MS)
    with pytest.raises(S.Unreadable):
        S.lost_jobs(lambda path, timeout: {"data": []}, NOW_MS)


def test_held_notices_are_background_shell_notices_in_the_inbox(tmp_path):
    db = inbox_db(tmp_path, [("ses_A", "synthetic", notice("sh_1", 'while pgrep -f "x" >/dev/null; do sleep 20; done'), 60),
                             ("ses_B", "user", "Dan rules: stop", 600),              # a stuck steer is not ours
                             ("ses_C", "synthetic", "some other synthetic text", 600),
                             ("ses_D", "synthetic", notice("sh_2"), 1)])            # inside the grace
    got = S.held_notices(db, NOW_MS)
    assert [(l.key, l.session, l.cause, l.command) for l in got] == [
        ("sh_1", "ses_A", "restart", 'while pgrep -f "x" >/dev/null; do sleep 20; done')]


def test_held_notices_read_opencode_2_4s_background_result_wrapper(tmp_path):
    """OpenCode 2.4 carries typed shell metadata (`source: 'shell'`) and `description`; a subagent's is not ours."""
    wrapped = {
        "text": ('<background-result kind="shell" id="sh_9" state="cancelled" command="bash oc_seat.sh wait ses_W">\n'
                 "Command cancelled because the server restarted\n</background-result>"),
        "description": "bash oc_seat.sh wait ses_W",
        "metadata": {"source": "shell", "jobID": "sh_9", "shellID": "sh_9", "state": "cancelled"},
    }
    subagent = {
        "text": ('<background-result kind="subagent" sessionID="ses_C1" state="cancelled" description="x">\n'
                 "Cancelled\n</background-result>"),
        "description": "x",
        "metadata": {"source": "subagent", "childID": "ses_C1", "state": "cancelled"},
    }
    db = inbox_db(tmp_path, [("ses_A", "synthetic", wrapped, 60), ("ses_B", "synthetic", subagent, 60)])
    got = S.held_notices(db, NOW_MS)
    assert [(l.key, l.session, l.cause, l.state, l.command) for l in got] == [
        ("sh_9", "ses_A", "restart", "cancelled", "bash oc_seat.sh wait ses_W")]


def test_a_missing_inbox_table_is_unreadable(tmp_path):
    db = tmp_path / "opencode.db"
    sqlite3.connect(db).close()
    with pytest.raises(S.Unreadable):
        S.held_notices(db, NOW_MS)
    with pytest.raises(S.Unreadable):
        S.held_notices(tmp_path / "absent.db", NOW_MS)



def test_after_lifecycle_never_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "STATE", tmp_path / "state")

    def boom(**kw):
        raise S.Unreadable("Connection refused")

    monkeypatch.setattr(S, "sweep", boom)
    lines: list[str] = []
    S.after_lifecycle("config reload", out=lines.append, sleep=lambda s: None)
    assert len(lines) == 1 and "did not run" in lines[0]
