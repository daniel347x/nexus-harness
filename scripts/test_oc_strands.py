"""The strand sweep (oc_strands): both kinds of OpenCode evidence, one notice per owner, exactly once.

No live OpenCode: the evidence readers run on fake API answers and a scratch SQLite file shaped like OpenCode 2.2.6's
`session_inbox`; the sweep runs on a fake OpenCode that records every send and can lose a reply.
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


class FakeOpenCode:
    def __init__(self, losses=(), busy=(), lose_reply=False):
        self._losses, self._busy = list(losses), set(busy)
        self.sent: list[tuple[str, str, str]] = []
        self.admitted: dict[str, str] = {}      # msg id -> session (the first admission wins)
        self.lose_reply = lose_reply

    def losses(self, now_ms, grace_s):
        return list(self._losses)

    def busy(self):
        return set(self._busy)

    def send(self, sid, text, mid):
        self.sent.append((sid, text, mid))
        self.admitted.setdefault(mid, sid)
        if self.lose_reply:
            self.lose_reply = False
            return "failed"
        return "delivered"

    def evidence(self, sid, mid):
        return "delivered" if mid in self.admitted else "missing"


def loss(key, sid, cause="reload", at_s_ago=60):
    return S.Loss(key, sid, cause, "bash oc_seat.sh wait ses_W --max 3000", int(NOW_MS - at_s_ago * 1000), "cancelled")


def run(fake, tmp_path, **kw):
    lines: list[str] = []
    report = S.sweep(opencode=fake, now=lambda: NOW, state=tmp_path / "state", out=lines.append, **kw)
    return report, lines


def seed(tmp_path):
    """An existing, empty ledger: the sweep is past its first run."""
    (tmp_path / "state").mkdir(exist_ok=True)
    S.Ledger(tmp_path / "state" / "ledger.json").save()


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


def test_message_ids_are_opencode_shaped_and_ascending():
    a, b = S.message_id(NOW_MS), S.message_id(NOW_MS + 1)
    assert a.startswith("msg_") and len(a) == 4 + 26 and a < b
    # OpenCode's own id sh_1bdf16e12001… (the throwaway repro, 11-08 20:34:38 EST) encodes 1794188078610 ms:
    assert S.message_id(1794188078610)[4:16] == "1bdf16e12001"


def test_the_sweep_mints_ids_from_the_current_millisecond(tmp_path):
    seed(tmp_path)
    fake = FakeOpenCode([loss("sh_1", "ses_A")])
    run(fake, tmp_path)
    assert fake.sent[0][2][4:16] == S.message_id(NOW_MS)[4:16]


# ---------------------------------------------------------------- the sweep

def test_report_mode_writes_nothing(tmp_path):
    report, lines = run(FakeOpenCode([loss("sh_1", "ses_A")]), tmp_path, wake=False)
    assert [l.key for l in report.losses] == ["sh_1"] and not (tmp_path / "state").exists() and lines == []


def test_one_notice_per_owner_naming_every_loss(tmp_path):
    seed(tmp_path)
    fake = FakeOpenCode([loss("sh_1", "ses_A"), loss("sh_2", "ses_A"), loss("sh_3", "ses_B", cause="restart")])
    report, lines = run(fake, tmp_path)
    assert sorted(sid for sid, _, _ in fake.sent) == ["ses_A", "ses_B"]
    text_a = next(text for sid, text, _ in fake.sent if sid == "ses_A")
    assert "sh_1" in text_a and "sh_2" in text_a and "reloaded its configuration" in text_a and "not Dan" in text_a
    text_b = next(text for sid, text, _ in fake.sent if sid == "ses_B")
    assert "restarted" in text_b and "just above" in text_b
    assert len(lines) == 2 and len(report.sent) == 2


def test_each_loss_is_notified_once_across_sweeps(tmp_path):
    seed(tmp_path)
    fake = FakeOpenCode([loss("sh_1", "ses_A")])
    run(fake, tmp_path)
    run(fake, tmp_path)
    assert len(fake.sent) == 1


def test_a_reload_loss_reannounced_after_the_next_restart_is_not_notified_again(tmp_path):
    """The same job id appears first in the job list (reload) and, after OpenCode's next boot, as a held notice."""
    seed(tmp_path)
    run(FakeOpenCode([loss("sh_1", "ses_A", cause="reload")]), tmp_path)
    later = FakeOpenCode([loss("sh_1", "ses_A", cause="restart")])
    run(later, tmp_path)
    assert later.sent == []


def test_a_busy_owner_gets_a_reload_notice_but_drains_a_held_restart_notice_itself(tmp_path):
    seed(tmp_path)
    fake = FakeOpenCode([loss("sh_1", "ses_A", cause="reload"), loss("sh_2", "ses_B", cause="restart")],
                        busy={"ses_A", "ses_B"})
    run(fake, tmp_path)
    assert [sid for sid, _, _ in fake.sent] == ["ses_A"]
    fake._busy = set()                                   # still held after it went idle: now it needs the wake
    run(fake, tmp_path)
    assert [sid for sid, _, _ in fake.sent] == ["ses_A", "ses_B"]


def test_a_lost_reply_is_resent_with_the_same_id_and_admitted_once(tmp_path):
    seed(tmp_path)
    fake = FakeOpenCode([loss("sh_1", "ses_A")], lose_reply=True)
    run(fake, tmp_path)                                  # admitted upstream, but our reply was lost
    fake.admitted.clear()                                # ... and say it never landed: the next sweep resends
    run(fake, tmp_path)
    ids = [mid for _, _, mid in fake.sent]
    assert len(ids) == 2 and ids[0] == ids[1]
    ledger = json.loads((tmp_path / "state" / "ledger.json").read_text())
    assert ledger["wakes"][ids[0]]["status"] == "delivered" and ledger["entries"]["sh_1"]["status"] == "woken"


def test_a_landed_send_whose_reply_was_lost_is_settled_without_a_resend(tmp_path):
    seed(tmp_path)
    fake = FakeOpenCode([loss("sh_1", "ses_A")], lose_reply=True)
    run(fake, tmp_path)
    run(fake, tmp_path)                                  # evidence finds our id: no second send
    assert len(fake.sent) == 1


def test_the_intent_is_on_disk_before_the_send(tmp_path):
    seed(tmp_path)
    seen = {}

    class Peek(FakeOpenCode):
        def send(self, sid, text, mid):
            seen["ledger"] = json.loads((tmp_path / "state" / "ledger.json").read_text())
            return super().send(sid, text, mid)

    run(Peek([loss("sh_1", "ses_A")]), tmp_path)
    assert seen["ledger"]["entries"]["sh_1"]["status"] == "pending" and seen["ledger"]["wakes"]


def test_a_first_run_acts_only_on_fresh_losses_and_install_records_everything(tmp_path):
    fake = FakeOpenCode([loss("sh_old", "ses_A", at_s_ago=3 * 3600), loss("sh_new", "ses_B", at_s_ago=60)])
    report, lines = run(fake, tmp_path)
    assert [sid for sid, _, _ in fake.sent] == ["ses_B"] and report.baseline == 1 and report.first_run
    assert any("recorded as found" in line for line in lines)
    other = tmp_path / "other"
    other.mkdir()
    fake2 = FakeOpenCode([loss("sh_new2", "ses_C", at_s_ago=60)])
    report2, _ = run(fake2, other, baseline_all=True)
    assert fake2.sent == [] and report2.baseline == 1


def test_a_gone_session_is_recorded_and_not_retried(tmp_path):
    seed(tmp_path)

    class Gone(FakeOpenCode):
        def send(self, sid, text, mid):
            self.sent.append((sid, text, mid))
            return "gone"

    fake = Gone([loss("sh_1", "ses_A")])
    run(fake, tmp_path)
    run(fake, tmp_path)
    assert len(fake.sent) == 1


def test_unreadable_evidence_changes_nothing(tmp_path):
    seed(tmp_path)

    class Down(FakeOpenCode):
        def losses(self, now_ms, grace_s):
            raise S.Unreadable("GET /api/experimental/job: Connection refused")

    before = (tmp_path / "state" / "ledger.json").read_text()
    with pytest.raises(S.Unreadable):
        run(Down(), tmp_path)
    assert (tmp_path / "state" / "ledger.json").read_text() == before


def test_a_damaged_ledger_stops_the_sweep_instead_of_starting_over(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "ledger.json").write_text("{not json")
    with pytest.raises(S.Unreadable):
        run(FakeOpenCode([loss("sh_1", "ses_A")]), tmp_path)
    (tmp_path / "state" / "ledger.json").write_text("[]")
    with pytest.raises(S.Unreadable):
        run(FakeOpenCode([loss("sh_1", "ses_A")]), tmp_path)


def test_entries_outlive_their_evidence_then_go(tmp_path):
    seed(tmp_path)
    run(FakeOpenCode([loss("sh_1", "ses_A")]), tmp_path)
    S.sweep(opencode=FakeOpenCode([]), now=lambda: NOW + S.KEEP_S + 10, state=tmp_path / "state", out=lambda _: None)
    ledger = json.loads((tmp_path / "state" / "ledger.json").read_text())
    assert ledger["entries"] == {} and ledger["wakes"] == {}


def test_after_lifecycle_never_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "STATE", tmp_path / "state")

    def boom(**kw):
        raise S.Unreadable("Connection refused")

    monkeypatch.setattr(S, "sweep", boom)
    lines: list[str] = []
    S.after_lifecycle("config reload", out=lines.append, sleep=lambda s: None)
    assert len(lines) == 1 and "did not run" in lines[0]
