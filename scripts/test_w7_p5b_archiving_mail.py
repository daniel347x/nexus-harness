"""Immutable W7-P5b tests: rev 4 §4.5.1–2, §4.5.4 and §9.6.

The mail crash uses two real interpreters and the real SQLite Mail owner.
Race hooks surround Mail.send or flock, never replace the protected RMW path.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import copy
from datetime import date, datetime, timezone
import fcntl
import hashlib
import inspect
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tomllib
from types import SimpleNamespace

import pytest

import oc_archive_alerts as alerts
import oc_archive_daily as daily
import oc_archive_schedule as schedule
import oc_wfsize as wfsize
from engine.msg import Mail
from engine.room import Room
from engine.store import Store


SCRIPTS = Path(__file__).resolve().parent
PROGRAM = "[ap:W7MAIL]"
DAY = "2026-12-11"
NOW = datetime(2026, 12, 11, 19, 0, tzinfo=timezone.utc)
HOLD_CODES = {
    "parse_error", "parent_cycle", "freeze_register_malformed", "freeze_facts_unread",
    "verify_failed", "freeze_unavailable", "host_unreachable", "live_sessions_unclear",
    "live_socket_unclear", "offline", "recheck_kept_all",
}


def require(name):
    function = getattr(schedule, name, None)
    assert callable(function), f"W7 requires production oc_archive_schedule.{name}"
    return function


def run_result(value):
    return asyncio.run(value) if inspect.isawaitable(value) else value


def mailbox(tmp_path, monkeypatch, *, live=True):
    folder = tmp_path / "engine"
    monkeypatch.setenv("OC_ENGINE_DIR", str(folder))
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    path = folder / "engine.sqlite3"
    with Store.open(path) as store:
        Mail.ensure(store)
        if live:
            with store.write("msg") as tx:
                tx.execute("UPDATE msg_counters SET value=1,text_value='live' WHERE key='cutover_state'")
    return path


def mail_rows(path):
    with Store.reader(path) as store:
        return [dict(row) for row in store.read("SELECT * FROM msg_messages ORDER BY id")]


def payload(*, text="The archive needs a repair", size=False, day=DAY):
    if size:
        return {"kind": "workflowy_size", "notice_kind": "workflowy_size", "day": day,
                "report": "/fixture/report.json", "text": text}
    groups = {"needs_a_fix": [text], "held_on_purpose": [], "waiting_on_dan": []}
    return {"notice_kind": "archive_daily", "day": day, "receipt": None, "summary": "A retained report",
            "groups": groups, "sections": copy.deepcopy(groups), "issues": [text]}


def notice(tmp_path, *, text="The archive needs a repair", size=False, day=DAY):
    path = tmp_path / "notices" / (f"{day}-wfsize.json" if size else f"{day}.json")
    require("write_notice")(path, payload(text=text, size=size, day=day))
    return path


def no_sidecars(path):
    assert not any(path.with_suffix(suffix).exists() for suffix in (".admitted", ".dispatched", ".seen"))


def assert_phase_b_is_unlocked(path):
    lock = path.parent / ".notices.lock"
    assert lock.is_file(), "all notice writers use the one permanent directory lock"
    with lock.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pytest.fail("the directory lock must never be held across SQLite Mail.send")
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


MAIL_CHILD = r'''
import asyncio
import inspect
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
import oc_archive_schedule as schedule
from engine.msg import Mail
original = Mail.send
def sent(self, *args, **kwargs):
    row = original(self, *args, **kwargs)
    if sys.argv[3] == "crash":
        os._exit(99)
    return row
Mail.send = sent
answer = schedule.deliver_notice(Path(sys.argv[2]))
code = asyncio.run(answer) if inspect.isawaitable(answer) else answer
raise SystemExit(code)
'''


def mail_child(path, mode="retry"):
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    return subprocess.run([sys.executable, "-I", "-c", MAIL_CHILD, str(SCRIPTS), str(path), mode],
                          capture_output=True, text=True, env=environment, cwd=path.parent)


@pytest.mark.exclusive
def test_real_process_crash_after_mail_commit_retries_same_row_before_json_stamp(tmp_path, monkeypatch):
    database = mailbox(tmp_path, monkeypatch)
    path = notice(tmp_path / "schedule")
    frozen = json.loads(path.read_text())["delivery"]["mail_key"]
    first = mail_child(path, "crash")
    assert first.returncode == 99, first.stdout + first.stderr
    [committed] = mail_rows(database)
    assert committed["key"] == frozen and schedule.pending(path) is True
    assert json.loads(path.read_text())["delivery"]["mail_id"] is None
    second = mail_child(path)
    assert second.returncode == 0, second.stdout + second.stderr
    [retried] = mail_rows(database)
    assert retried["id"] == committed["id"] and retried["key"] == frozen
    delivery = json.loads(path.read_text())["delivery"]
    assert delivery["mail_id"] == f"M-{committed['id']}" and delivery["mail_key"] == frozen
    assert delivery["committed_at"] and schedule.pending(path) is False
    no_sidecars(path)


def test_notice_frozen_key_matches_pre_w7_grammar_and_delivery_is_not_semantic_content(tmp_path, monkeypatch):
    mailbox(tmp_path, monkeypatch)
    path = notice(tmp_path / "schedule")
    saved = json.loads(path.read_text())
    text = schedule.notice_text(saved, path)
    expected = "archive-notice:" + path.name + ":" + hashlib.sha256(text.encode()).hexdigest()[:12]
    assert saved["schema"] == "archive-notice/1" and saved["delivery"]["mail_key"] == expected
    saved["delivery"].update(mail_id="M-999", committed_at="A later commit", acked_at="A later acknowledgement")
    assert schedule.notice_text(saved, path) == text
    assert require("commit_notice_to_mail")(path) == 0
    data = json.loads(path.read_text())
    unchanged = copy.deepcopy(data["delivery"])
    require("write_notice")(path, payload())
    assert json.loads(path.read_text())["delivery"] == unchanged


def test_direct_size_sender_uses_shared_commit_and_archive_actor(tmp_path, monkeypatch):
    database = mailbox(tmp_path, monkeypatch)
    path = notice(tmp_path / "schedule", size=True)
    actors = tomllib.loads((SCRIPTS.parent / "config/actors.toml").read_text())
    assert "archive" in actors["actors"]["values"]
    assert "system_notice" in actors["author_kinds"]["values"]
    monkeypatch.setattr(wfsize.subprocess, "run", lambda *a, **kw: pytest.fail("the retired subprocess hop ran"))
    run_result(wfsize.deliver_notice(path))
    [row] = mail_rows(database)
    assert (row["sender"], row["sender_actor"], row["sender_class"], row["author_kind"]) == (
        "archive", "archive", "system", "system_notice")
    assert (row["kind"], row["recipient"], row["when"]) == ("notice", "manager", "now")
    assert schedule.pending(path) is False
    no_sidecars(path)


def test_pre_w7_committed_mail_key_deduplicates_across_upgrade(tmp_path, monkeypatch):
    from engine.seats import Seats
    database = mailbox(tmp_path, monkeypatch)
    path = tmp_path / "schedule/notices" / f"{DAY}.json"
    old = payload()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(old))
    key = f"archive-notice:{path.name}:" + hashlib.sha256(schedule.notice_text(old, path).encode()).hexdigest()[:12]
    with Store.open(database) as store:
        old_row = Mail(store, Seats(store)).send(
            key=key, kind="notice", when="now", sender="engine", recipient="manager",
            body=schedule.notice_text(old, path), authority="system", sender_actor="engine",
            sender_class="system", author_kind="system_notice", wake_landed=False)
    require("write_notice")(path, old)
    assert require("commit_notice_to_mail")(path) == 0
    assert [row["id"] for row in mail_rows(database)] == [old_row["id"]]
    assert json.loads(path.read_text())["delivery"]["mail_key"] == key


def test_send_vs_cli_ack_preserves_ack_and_merges_mail_id(tmp_path, monkeypatch):
    database = mailbox(tmp_path, monkeypatch)
    folder = tmp_path / "schedule"
    path = notice(folder)
    monkeypatch.setattr(schedule, "schedule_dir", lambda: folder)
    original = Mail.send
    stamped = []

    def after_send(self, *args, **kwargs):
        assert_phase_b_is_unlocked(path)
        row = original(self, *args, **kwargs)
        assert schedule.main(["--ack", DAY]) == 0
        stamped.append(json.loads(path.read_text())["delivery"]["acked_at"])
        return row

    monkeypatch.setattr(Mail, "send", after_send)
    assert require("commit_notice_to_mail")(path) == 0
    delivery = json.loads(path.read_text())["delivery"]
    assert delivery["acked_at"] == stamped[0] and stamped[0]
    assert delivery["mail_id"] == f"M-{mail_rows(database)[0]['id']}"
    no_sidecars(path)


def test_late_sender_cannot_overwrite_same_day_replacement(tmp_path, monkeypatch):
    database = mailbox(tmp_path, monkeypatch)
    path = notice(tmp_path / "schedule", text="First content")
    old_key = json.loads(path.read_text())["delivery"]["mail_key"]
    original = Mail.send

    def replacement(self, *args, **kwargs):
        assert_phase_b_is_unlocked(path)
        row = original(self, *args, **kwargs)
        require("write_notice")(path, payload(text="Second content"))
        return row

    monkeypatch.setattr(Mail, "send", replacement)
    assert require("commit_notice_to_mail")(path) == 0
    saved = json.loads(path.read_text())
    assert saved["issues"] == ["Second content"] and schedule.pending(path) is True
    assert saved["delivery"]["mail_id"] is None and saved["delivery"]["mail_key"] != old_key
    assert mail_rows(database)[0]["key"] == old_key


def expired_pair(tmp_path, monkeypatch):
    state, folder = tmp_path / "wfsize", tmp_path / "schedule"
    path = notice(folder, size=True, day="2026-10-01")
    night, report = state / "nights/2026-10-01.json.gz", state / "reports/2026-10-01.json"
    night.parent.mkdir(parents=True)
    report.parent.mkdir(parents=True)
    night.write_bytes(b"A retained night")
    report.write_text("{}")
    monkeypatch.setattr(schedule, "schedule_dir", lambda: folder)
    return state, folder, path, night, report


def test_prune_during_phase_b_skips_pending_notice_and_its_report_pair(tmp_path, monkeypatch):
    mailbox(tmp_path, monkeypatch)
    state, folder, path, night, report = expired_pair(tmp_path, monkeypatch)
    inode = (path.parent / ".notices.lock").stat().st_ino
    original = Mail.send

    def while_sending(self, *args, **kwargs):
        assert_phase_b_is_unlocked(path)
        wfsize.prune(state, folder, NOW.date())
        assert path.exists() and night.exists() and report.exists()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Mail, "send", while_sending)
    assert require("commit_notice_to_mail")(path) == 0
    assert (path.parent / ".notices.lock").stat().st_ino == inode


def test_display_ack_and_prune_during_phase_b_never_resurrect_notice_or_lock(tmp_path, monkeypatch):
    mailbox(tmp_path, monkeypatch)
    state, folder, path, night, report = expired_pair(tmp_path, monkeypatch)
    lock = path.parent / ".notices.lock"
    inode = lock.stat().st_ino
    original = Mail.send

    def ack_then_prune(self, *args, **kwargs):
        assert_phase_b_is_unlocked(path)
        row = original(self, *args, **kwargs)
        assert schedule.main(["--pending"]) == 0
        assert json.loads(path.read_text())["delivery"]["acked_at"]
        wfsize.prune(state, folder, NOW.date())
        assert not path.exists() and not night.exists() and not report.exists()
        assert lock.stat().st_ino == inode
        return row

    monkeypatch.setattr(Mail, "send", ack_then_prune)
    assert require("commit_notice_to_mail")(path) == 0
    assert not path.exists() and lock.stat().st_ino == inode
    no_sidecars(path)


LOCK_CHILD = r'''
import fcntl
import json
import os
from pathlib import Path
import sys
from datetime import date
sys.path.insert(0, sys.argv[1])
import oc_archive_schedule as schedule
import oc_wfsize as wfsize
original = fcntl.flock
first = [True]
def barrier(fd, operation):
    if first[0] and operation & fcntl.LOCK_EX:
        first[0] = False
        number = fd if isinstance(fd, int) else fd.fileno()
        inode = os.fstat(number).st_ino
        blocked = False
        try:
            original(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            blocked = True
        print(json.dumps({"event": "opened", "inode": inode, "blocked": blocked}), flush=True)
        original(fd, operation)
        print(json.dumps({"event": "acquired", "inode": inode}), flush=True)
        assert sys.stdin.buffer.read(1) == b"x"
        return None
    return original(fd, operation)
fcntl.flock = barrier
if sys.argv[2] == "prune":
    wfsize.prune(Path(sys.argv[3]), Path(sys.argv[4]), date(2026, 12, 11))
else:
    target = Path(sys.argv[4]) / "notices" / (sys.argv[2] + "-wfsize.json")
    schedule.write_notice(target, {"kind": "workflowy_size", "notice_kind": "workflowy_size",
                                  "day": "2026-12-11", "report": "/fixture", "text": sys.argv[2]})
'''


def event(child):
    line = child.stdout.readline()
    assert line, "a production lock trigger did not execute: " + child.stderr.read()
    return json.loads(line)


@pytest.mark.exclusive
def test_prune_waiting_actor_and_new_actor_share_one_permanent_flock_inode(tmp_path, monkeypatch):
    state, folder, path, _, _ = expired_pair(tmp_path, monkeypatch)
    require("write_notice")
    # Display is the production acknowledgement for a size notice.
    schedule.show_pending(folder)
    inode = (path.parent / ".notices.lock").stat().st_ino
    children = []

    def start(mode):
        child = subprocess.Popen([sys.executable, "-I", "-c", LOCK_CHILD, str(SCRIPTS), mode, str(state), str(folder)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, cwd=tmp_path)
        children.append(child)
        return child

    try:
        pruning = start("prune")
        assert event(pruning)["inode"] == inode
        assert event(pruning)["event"] == "acquired"
        waiting = start("waiting actor")
        opened = event(waiting)
        assert opened["inode"] == inode and opened["blocked"] is True
        pruning.stdin.write("x")
        pruning.stdin.flush()
        assert pruning.wait() == 0, pruning.stderr.read()
        assert event(waiting) == {"event": "acquired", "inode": inode}
        assert (path.parent / ".notices.lock").stat().st_ino == inode
        newcomer = start("new actor")
        opened = event(newcomer)
        assert opened["inode"] == inode and opened["blocked"] is True, "there must not be two flock domains"
        waiting.stdin.write("x")
        waiting.stdin.flush()
        assert waiting.wait() == 0, waiting.stderr.read()
        assert event(newcomer) == {"event": "acquired", "inode": inode}
        newcomer.stdin.write("x")
        newcomer.stdin.flush()
        assert newcomer.wait() == 0, newcomer.stderr.read()
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait()
            for stream in (child.stdin, child.stdout, child.stderr):
                stream.close()


@pytest.mark.parametrize("pre_slot", [True, False])
def test_exit_75_pending_notice_retries_on_clean_apply_even_when_slot_claimed(tmp_path, monkeypatch, pre_slot):
    database = mailbox(tmp_path, monkeypatch, live=False)
    folder = tmp_path / "schedule"
    path = notice(folder, day="2026-12-10")
    before = path.read_bytes()
    assert require("commit_notice_to_mail")(path) == 75
    assert path.read_bytes() == before and schedule.pending(path)
    with Store.open(database) as store:
        with store.write("msg") as tx:
            tx.execute("UPDATE msg_counters SET value=1,text_value='live' WHERE key='cutover_state'")
    schedule.write_json(folder / "slot.json", {"next_due": "2026-12-12"})
    monkeypatch.setattr(schedule, "run_archive", lambda **kw: pytest.fail("today's slot was already claimed"))
    monkeypatch.setattr(schedule, "start_size_check", lambda *a: pytest.fail("no new archive traffic is due"))
    now = NOW.replace(hour=6) if pre_slot else NOW
    assert schedule.scheduled_run(folder, now) == 0
    assert schedule.pending(path) is False and len(mail_rows(database)) == 1
    no_sidecars(path)


@pytest.mark.parametrize("suffix", [".admitted", ".seen", ".dispatched"])
def test_same_day_new_generation_unlinks_legacy_sidecars_and_commits(tmp_path, monkeypatch, suffix):
    database = mailbox(tmp_path, monkeypatch)
    path = tmp_path / "schedule/notices" / f"{DAY}-wfsize.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(payload(text="First content", size=True)))
    path.with_suffix(suffix).write_text(json.dumps({"mail_id": "M-900"}))
    if suffix != ".dispatched":
        assert schedule.pending(path) is False
    require("write_notice")(path, payload(text="Second content", size=True))
    assert schedule.pending(path) is True
    no_sidecars(path)
    assert require("commit_notice_to_mail")(path) == 0
    assert len(mail_rows(database)) == 1 and schedule.pending(path) is False


@pytest.mark.parametrize("suffix", [".admitted", ".seen"])
def test_same_content_legacy_admission_or_ack_is_absorbed_not_resent(tmp_path, monkeypatch, suffix):
    database = mailbox(tmp_path, monkeypatch)
    path = tmp_path / "schedule/notices" / f"{DAY}.json"
    path.parent.mkdir(parents=True)
    old = payload()
    path.write_text(json.dumps(old))
    path.with_suffix(suffix).write_text(json.dumps({"mail_id": "M-123"}))
    require("write_notice")(path, old)
    delivery = json.loads(path.read_text())["delivery"]
    assert delivery["mail_id"] == "M-123" if suffix == ".admitted" else bool(delivery["acked_at"])
    assert schedule.pending(path) is False
    assert require("commit_notice_to_mail")(path) == 0 and mail_rows(database) == []
    no_sidecars(path)


def test_dispatched_only_legacy_size_notice_never_resends_and_displays_once(tmp_path, monkeypatch, capsys):
    database = mailbox(tmp_path, monkeypatch)
    folder = tmp_path / "schedule"
    path = folder / "notices" / f"{DAY}-wfsize.json"
    path.parent.mkdir(parents=True)
    old = payload(text="The legacy retained size notice", size=True)
    path.write_text(json.dumps(old))
    path.with_suffix(".dispatched").write_text("{}")
    assert require("commit_notice_to_mail")(path) == 1 and mail_rows(database) == []
    require("write_notice")(path, old)
    assert json.loads(path.read_text())["delivery"]["legacy_dispatched"] is True
    no_sidecars(path)
    assert require("commit_notice_to_mail")(path) == 1 and mail_rows(database) == []
    assert schedule.show_pending(folder) == 0
    assert "The legacy retained size notice" in capsys.readouterr().out
    assert json.loads(path.read_text())["delivery"]["acked_at"] and not schedule.pending(path)
    schedule.show_pending(folder)
    assert "The legacy retained size notice" not in capsys.readouterr().out
    no_sidecars(path)


def test_w7_delivery_is_sole_authority_even_if_stale_sidecars_reappear(tmp_path, monkeypatch):
    database = mailbox(tmp_path, monkeypatch)
    path = notice(tmp_path / "schedule", size=True)
    for suffix in (".admitted", ".seen", ".dispatched"):
        path.with_suffix(suffix).write_text("{}")
    assert schedule.pending(path) is True
    assert require("commit_notice_to_mail")(path) == 0
    assert len(mail_rows(database)) == 1
    no_sidecars(path)


def test_deliver_pending_cli_and_missing_ack_are_clean_local_operations(tmp_path, monkeypatch):
    database = mailbox(tmp_path, monkeypatch)
    folder = tmp_path / "schedule"
    first = notice(folder, day="2026-12-09")
    second = notice(folder, day="2026-12-10")
    monkeypatch.setattr(schedule, "schedule_dir", lambda: folder)
    require("retry_pending_notices")
    assert schedule.main(["--deliver-pending"]) == 0
    assert not schedule.pending(first) and not schedule.pending(second) and len(mail_rows(database)) == 2
    assert schedule.main(["--ack", "2026-01-01"]) == 0
    assert not (folder / "notices/2026-01-01.json").exists()


def test_hold_codes_are_closed_and_host_unreachable_never_reads_english():
    assert getattr(alerts, "HOLD_CODES", None) == frozenset(HOLD_CODES)
    assert set(alerts.HOLD_CLASSES) == HOLD_CODES
    assert alerts.hold_record("host_unreachable", "A localized diagnostic")["class"] == "record"
    with pytest.raises(ValueError):
        alerts.hold_record("an unregistered hold", "No new hold vocabulary is authorized")
    assert alerts.host_unreachable({"hold_records": [{"kind": "host_unreachable"}]}) is True
    assert alerts.host_unreachable({"recheck_kept_codes": ["host_unreachable"]}) is True
    assert alerts.host_unreachable({"recheck_kept_codes": ["host_unreachable", "live_sessions_unclear"]}) is False
    assert alerts.host_unreachable({"holds": ["the Claude host does not answer"],
                                    "log": "KEPT NOW (program): the Claude host does not answer"}) is False


def envelope(*, data=None, items=(), error=None, cursor=None, coverage=None):
    return {"ok": error is None, "as_of": 1000.0, "coverage": coverage or {
        "store": "ok", "index": "ok", "workflowy": "ok",
        "claude": "ok", "antigravity": "ok", "opencode": "ok"},
        "data": data, "items": list(items), "has_more": cursor is not None, "next_cursor": cursor,
        "stale": [], "error": error}


def install_room(monkeypatch, room):
    import oc_meta
    @contextmanager
    def opened(*args, **kwargs):
        yield room
    monkeypatch.setattr(oc_meta, "open_room", opened)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls, *args, **kwargs: room))


class ProgramRoom:
    def __init__(self):
        self.calls = []
        self.store = SimpleNamespace(close=lambda: None)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def programs(self, **kwargs):
        self.calls.append(("programs", kwargs))
        if kwargs.get("cursor"):
            return envelope(items=[{"program": "[ap:W7BAD1]", "kind": None, "status": "UNKNOWN"}])
        return envelope(items=[{"program": "[ap:W7FULL]", "kind": "full", "status": "running"},
                               {"program": "[ap:W7FAST]", "kind": "quick", "status": "done"}], cursor="second")

    def policy(self, handle, **kwargs):
        self.calls.append(("policy", handle, kwargs))
        # These are the actual baseline Room.policy fields. The root parse error
        # is typed policy_coverage, not an invented English message.
        return envelope(data={"program": handle, "kind": None, "policy": None,
                              "policy_coverage": "stage_config_unparseable",
                              "policy_last_error": "A malformed policy block"},
                        error={"code": "stage_config_unparseable", "message": "A malformed policy block"})

    def program(self, handle, **kwargs):
        self.calls.append(("program", handle, kwargs))
        return envelope(data={"program": handle, "kind": None, "pause": {}})


def test_daily_discovery_keeps_unknown_roots_until_fresh_policy_parse_error(monkeypatch):
    room = ProgramRoom()
    install_room(monkeypatch, room)
    # If a legacy call accidentally survives, it may only return a local fixture.
    import oc_seal_status
    async def legacy(*args, **kwargs):
        return {"programs": []}
    monkeypatch.setattr(oc_seal_status, "unsealed", legacy)
    failures = []
    found = asyncio.run(daily.discover(None, failures))
    assert set(found) == {"[ap:W7FULL]", "[ap:W7BAD1]"} and failures == []
    pages = [call[1] for call in room.calls if call[0] == "programs"]
    assert len(pages) == 2
    assert all(page.get("include_sealed") is False and page.get("limit") == 500 and "kind" not in page for page in pages)

    async def root(*args, **kwargs):
        return ({"id": "root", "uuid": "root", "name": "[ap:W7BAD1] Bad policy",
                 "note": "```yaml\npolicy: [\n```"}, {}, [], {})
    async def tree(*args, **kwargs):
        return 1
    monkeypatch.setattr(daily.cut, "read_program", root)
    monkeypatch.setattr(alerts, "tree_bytes", tree)
    monkeypatch.setattr(alerts, "owner_probe", lambda *a, **kw: {"reach": "unknown"})
    result = asyncio.run(daily.one_program(None, "[ap:W7BAD1]", argparse.Namespace(apply=False, min_mib=1)))
    assert result["outcome"] == "held"
    assert "parse_error" in {row["kind"] for row in result["hold_records"]}
    assert any(call[0] == "policy" and call[2].get("fresh") is True for call in room.calls)


def test_daily_unreadable_discovery_is_reported_not_silently_empty(monkeypatch):
    room = ProgramRoom()
    room.programs = lambda **kw: envelope(
        coverage={"store": "ok", "index": "absent", "workflowy": "unknown"},
        error={"code": "unknown_coverage", "message": "The index cannot answer"})
    install_room(monkeypatch, room)
    import oc_seal_status
    async def legacy(*args, **kwargs):
        return {"programs": []}
    monkeypatch.setattr(oc_seal_status, "unsealed", legacy)
    failures = []
    assert asyncio.run(daily.discover(None, failures)) == []
    assert failures and failures[0]["outcome"] == "error"


def test_real_recheck_host_hold_becomes_structured_daily_recheck_codes(monkeypatch):
    import oc_freeze
    from test_oc_archive_frozen import ROOT, ROOT_ID, node, ripe_facts, uid
    root = copy.deepcopy(ROOT)
    root["name"] = PROGRAM + " Program #prog-root"
    rows = [node(1, "An old record #frozen", parent=ROOT_ID)]
    initial = ripe_facts([uid(1)])
    room = ProgramRoom()
    room.policy = lambda handle, **kw: room.calls.append(("policy", handle, kw)) or envelope(
        data={"program": handle, "kind": "full", "policy": {}, "policy_coverage": "ok"})
    room.program = lambda handle, **kw: envelope(data={"program": handle, "kind": "full", "pause": {}})
    install_room(monkeypatch, room)

    async def read_program(*args, **kwargs):
        return root, {}, rows, {}
    async def initial_facts(*args, **kwargs):
        return initial
    async def fresh_facts(*args, **kwargs):
        return initial["freeze"]
    async def sockets(*args, **kwargs):
        return {"ids": {}, "unresolved": []}
    async def verify(*args, **kwargs):
        return {"success": True, "results": [{"root": uid(1), "answer": "equal"}]}
    async def ancestors(wf, family, verb, params):
        assert verb == "ancestors", "an ineligible recheck must never reach a mutation"
        return {"rows": [{"id": ROOT_ID}, {"id": uid(1), "parent_id": ROOT_ID}]}
    async def sweep(*args, **kwargs):
        return {}
    async def tree(*args, **kwargs):
        return 100
    monkeypatch.setattr(daily.cut, "read_program", read_program)
    monkeypatch.setattr(daily.cut, "read_facts", initial_facts)
    monkeypatch.setattr(daily.cut, "jcall", ancestors)
    monkeypatch.setattr(oc_freeze, "program_facts", fresh_facts)
    monkeypatch.setattr(oc_freeze, "verify", verify)
    monkeypatch.setattr(oc_freeze, "live_sessions", lambda *a, **kw: {
        "readable": False, "sessions": [], "notes": ["A translated host diagnostic"],
        "hold_codes": {"host_unreachable"}})
    monkeypatch.setattr(oc_freeze, "live_sockets", sockets)
    monkeypatch.setattr(daily, "run_sweep", sweep)
    monkeypatch.setattr(alerts, "tree_bytes", tree)
    monkeypatch.setattr(alerts, "owner_probe", lambda *a, **kw: {"reach": "unknown"})
    result = asyncio.run(daily.one_program(
        None, PROGRAM, argparse.Namespace(apply=True, min_mib=0, sweep_apply=False)))
    assert result["outcome"] == "held"
    assert result["recheck_kept_codes"] == ["host_unreachable"]
    assert alerts.host_unreachable(result) is True


@pytest.mark.parametrize("reach", ["open", "steer", "wait", "resume", "refuse", "gone", "none", "unknown"])
def test_owner_probe_uses_holder_session_and_maps_the_eight_reach_states(reach):
    from fixtures.w1_fixtures import make_card1
    import session_card
    sid = "cc-11111111-1111-4111-8111-111111111111"
    phase = "running" if reach == "steer" else "starting" if reach == "wait" else "done"
    card = make_card1(sid, phase=phase, owner_gone=reach == "resume", forgotten=reach == "gone")
    if reach == "refuse":
        card["operator_force_closed"] = {"at": 1000.0, "decider": {"kind": "dan"}}
    assessment = session_card.assess(card, context={"coverage_state": "unknown" if reach == "unknown" else "ok"},
                                     now=1000.0)
    lifecycle = assessment["lifecycle"]
    row = {"id": sid, "backend": "claude", "phase": assessment["work"]["phase"],
           "state": lifecycle["state"] or "unknown", "socket_occupied": lifecycle["socket_occupied"],
           "assessment": assessment}

    class Owner(ProgramRoom):
        def holder(self, target, **kwargs):
            self.calls.append(("holder", target))
            return envelope(data={"status": "no_row" if reach == "none" else "live",
                                  "session": None if reach == "none" else sid, "number": 12, "backend": "claude"})

        def session(self, value, **kwargs):
            self.calls.append(("session", value))
            return envelope(data=row, coverage={"store": "ok", "claude": "unknown" if reach == "unknown" else "ok"})

    owner = Owner()
    assert "room" in inspect.signature(alerts.owner_probe).parameters, "the Room injection is a locked public seam"
    result = alerts.owner_probe(PROGRAM, room=owner)
    assert result["reach"] == reach
    assert ("holder", "program:W7MAIL") in owner.calls or ("holder", "program:" + PROGRAM) in owner.calls
    if reach != "none":
        assert ("session", sid) in owner.calls


def test_local_duty_preserves_signature_and_uses_primary_holder(monkeypatch):
    import oc_managers
    room = ProgramRoom()
    def holder(target, **kwargs):
        room.calls.append(("holder", target))
        return envelope(data={"number": 412, "session": "cc-22222222-2222-4222-8222-222222222222"})
    room.holder = holder
    install_room(monkeypatch, room)
    import oc_common
    monkeypatch.setattr(oc_common, "load_config", lambda: pytest.fail("local duty read the retired manager stamp"))
    state = {"current": None, "programs_ask": {"id": None}, "notes": ["Workflowy UNKNOWN in fixture"],
             "conversations": {"cc-22222222-2222-4222-8222-222222222222": {"numbers": ["412"]}}, "reads": {}, "caller": {},
             "inbox_agent": None}
    assembled = []
    monkeypatch.setattr(oc_managers, "assemble", lambda *args, **kw: assembled.append(args) or {"assembled": True})
    assert schedule.local_duty(state) == {"assembled": True}
    assert assembled[0][0][0] == 412 and ("holder", "primary") in room.calls


def test_sealed_batch_queries_room_keep_marks_before_any_automatic_seal(tmp_path, monkeypatch):
    import oc_archive_sealed as sealed
    from engine.mark import MarkStore, schema
    from engine.meta import Meta
    from fixtures.w1_fixtures import make_meta_store
    from test_oc_seal import root_note
    seeded = make_meta_store(now=1000.0)
    schema.ensure(seeded)
    marks = MarkStore(seeded, clock=lambda: 1000.0)
    marks.mark_migrated_for_test(ts=1000.0)
    marks.set_mark("program:" + PROGRAM, "star")
    marks.set_mark("program:" + PROGRAM, "keep")
    path = seeded.backup(tmp_path / "marked-engine.sqlite3")
    seeded.close()
    with Store.open(path) as store:
        room = Room.over(store, meta=Meta(store, feeds={}), clock=lambda: 1000.0)
        install_room(monkeypatch, room)
        queried = []
        original = room.marks
        monkeypatch.setattr(room, "marks", lambda **kwargs: queried.append(kwargs) or original(**kwargs))
        monkeypatch.setattr(sealed.cut.oc_history_settings, "load", lambda: SimpleNamespace(
            library_dir=str(tmp_path), seals_dock="fixture seals"))
        monkeypatch.setattr(sealed.ledger, "read", lambda: {})
        monkeypatch.setattr(sealed.ProgramCards, "__init__", lambda *args, **kwargs: None)
        monkeypatch.setattr(sealed.ProgramCards, "all", lambda *args: {})
        if hasattr(sealed, "SessionPins"):
            monkeypatch.setattr(sealed, "SessionPins", lambda *args, **kwargs: pytest.fail(
                "sealed archiving must query Room.marks, not the retired SessionPins reader"))
        monkeypatch.setattr(sealed, "carry_moves", lambda: {})
        async def read_root(*args, **kwargs):
            return {"id": "root", "name": PROGRAM + " Program", "note": root_note(), "error": None, "archived": False}
        async def no_export(*args, **kwargs):
            return [], {}
        async def forbidden(*args, **kwargs):
            pytest.fail("a kept program reached automatic seal")
        monkeypatch.setattr(sealed.status, "read_root", read_root)
        monkeypatch.setattr(sealed, "self_seal", forbidden)
        args = argparse.Namespace(export_only=False, program=[PROGRAM], apply=False, limit=None, sealed_only=False)
        result = asyncio.run(sealed.archive_batch(None, args, no_export))
        assert any(query.get("kind") == "keep" for query in queried)
        assert result["quick_seals"][0]["hold_kind"] == "keep"


def test_carry_primary_uses_holder_tenures_and_live_blockers_use_freeze_room(monkeypatch):
    import oc_carry_forward as carry
    import oc_freeze
    room = ProgramRoom()
    room.holder = lambda target, **kw: room.calls.append(("holder", target)) or envelope(
        data={"status": "live", "number": 412, "session": "cc-22222222-2222-4222-8222-222222222222"})
    room.tenures = lambda target, **kw: room.calls.append(("tenures", target)) or envelope(items=[
        {"number": 412, "session": "cc-22222222-2222-4222-8222-222222222222", "record_dock_uuid": "primary-dock", "sub_ordinal": None, "ended_at": None},
        {"number": 412, "session": "cc-33333333-3333-4333-8333-333333333333", "record_dock_uuid": "sub-dock", "sub_ordinal": 1, "ended_at": None},
        {"number": 411, "session": "cc-44444444-4444-4444-8444-444444444444", "record_dock_uuid": "old-dock", "sub_ordinal": 2, "ended_at": 900.0},
    ])
    install_room(monkeypatch, room)
    number, dock, pages = asyncio.run(carry.primary_dock())
    assert number == "412" and dock == "primary-dock"
    assert "sub-dock" in str(pages) and "old-dock" not in str(pages)
    assert ("holder", "primary") in room.calls and ("tenures", "primary") in room.calls
    calls = []
    monkeypatch.setattr(oc_freeze, "live_sessions", lambda program: calls.append(program) or {
        "readable": True, "sessions": [], "notes": [], "hold_codes": set()})
    assert asyncio.run(carry.live_blockers(None, "W7MAIL", "")) == [] and calls == [PROGRAM]
    monkeypatch.setattr(oc_freeze, "live_sessions", lambda program: {
        "readable": False, "sessions": [], "notes": ["The Room coverage is incomplete"],
        "hold_codes": {"live_sessions_unclear"}})
    assert asyncio.run(carry.live_blockers(None, "W7MAIL", ""))


def test_run_archive_keeps_contract_c_file_receipt_not_stdout_decoy(tmp_path, monkeypatch):
    import oc_receipt
    assert callable(getattr(oc_receipt, "read_receipt_file", None)), "W6 Contract C v2 is a merge prerequisite"
    actual = tmp_path / "actual report.json"
    body = {**oc_receipt.build_receipt("dry_run", report={"path": str(actual)}), "schema_version": 2}
    fake = tmp_path / "producer.py"
    fake.write_text(
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "path = args[args.index('--receipt-file') + 1]\n"
        f"data = {body!r}\n"
        "target = pathlib.Path(path)\n"
        "temporary = target.with_name(target.name + '.tmp')\n"
        "temporary.write_text(json.dumps(data))\n"
        "os.replace(temporary, target)\n"
        "print('{\"report\": {\"path\": \"/wrong/stdout/report.json\"}}')\n"
        "print('Human progress after the decoy')\n"
        "raise SystemExit(18)\n")
    launcher = tmp_path / "oc.sh"
    launcher.write_text("#!/bin/bash\nexec " + shlex.quote(sys.executable) + " " + shlex.quote(str(fake)) + ' "$@"\n')
    monkeypatch.setattr(schedule, "LAUNCHER", launcher)
    code, path, last = schedule.run_archive(False)
    assert code == 18 and path == actual.resolve() and last == "Human progress after the decoy"


def test_daily_main_publishes_typed_daily_and_contract_c_file_receipts(tmp_path, monkeypatch):
    import oc_receipt
    assert callable(getattr(oc_receipt, "read_receipt_file", None)), "W6 Contract C v2 is a merge prerequisite"
    class OfflineWorkflowy:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
    async def empty_archives(*args, **kwargs):
        return {"archives": [], "archive_states": {}, "sealed_summary": ""}
    monkeypatch.setattr(daily, "Workflowy", OfflineWorkflowy)
    monkeypatch.setattr(daily, "archive_batch", empty_archives)
    monkeypatch.setattr(daily, "report_dir", lambda: tmp_path / "daily")
    target = tmp_path / "contract-c.json"
    assert daily.main(["--export-only", "--json", "--receipt-file", str(target)]) == 0
    rec = oc_receipt.read_receipt_file(target)
    assert rec["schema_version"] == 2
    report = json.loads(Path(rec["report"]["path"]).read_text())
    assert report["schema"] == "archive-daily-receipt/1"
