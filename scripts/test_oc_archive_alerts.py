"""Fixture tests for the daily archive's hold reasons, sizes, alert classes and health status. No live calls."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json

import pytest

import oc_archive_alerts as alerts
import oc_archive_daily as daily
import oc_archive_schedule as schedule
import oc_meta

MIB = alerts.MIB
NOW = datetime(2026, 11, 24, 19, 0, 5, tzinfo=timezone.utc)

PARSE_HOLD = ("quick program records do not parse (root note policy/quick_state: found unknown escape character 'w' "
              "at note line 17)")
RECORD_HOLD = ("the daemon has no node.freeze.status yet (Unit N is not live): nothing ripens before Dan's attended "
               "daemon restart")
FACTS_HOLD = "the freeze facts cannot be read: the register and journal did not answer"
PARSE_REC = alerts.hold_record("parse_error", PARSE_HOLD)
RECORD_REC = alerts.hold_record("freeze_unavailable", RECORD_HOLD)
FACTS_REC = alerts.hold_record("freeze_facts_unread", FACTS_HOLD)

BAD_QUICK_ROOT = """⚡ Quick program.

```yaml
program_interface:
  schema_version: 1
  seed:
    kind: quick
```

```yaml
policy:
  profile: quick
  job: "[ap:JOB001]"

quick_state:
  state: running
  record: "uploads AppData\\Local\\workflowy-mcp directly"
```
"""


def envelope(*, data=None, coverage=None, error=None, items=None):
    """One Room answer in the shape every production reader sees."""
    return {"ok": error is None, "as_of": 1000.0, "coverage": coverage or {"store": "ok"},
            "data": data, "items": items or [], "has_more": False, "next_cursor": None, "stale": [], "error": error}


class FakeRoom:
    """The Room answers a test needs, one call each; nothing here reads a store or a runtime."""

    def __init__(self, *, policy=None, program=None, holder=None, session=None):
        self.answers = {"policy": policy, "program": program, "holder": holder, "session": session}
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def _ask(self, name, value, default):
        self.calls.append((name, value))
        answer = self.answers[name]
        if answer is None:
            return default
        return answer(value) if callable(answer) else answer

    def policy(self, handle, **kwargs):
        self.calls.append(("policy", handle, kwargs))
        answer = self.answers["policy"]
        return answer(handle) if callable(answer) else answer

    def program(self, handle, **kwargs):
        return self._ask("program", handle, envelope(data={"kind": None, "pause": {}}))

    def holder(self, target, **kwargs):
        return self._ask("holder", target, envelope(data={"status": "no_row", "session": None}))

    def session(self, sid, **kwargs):
        return self._ask("session", sid, envelope(data={}))


def install(monkeypatch, room):
    """Patch the one Room opener the readers use, so no test reaches a live store."""
    @contextmanager
    def opened(*args, **kwargs):
        yield room
    monkeypatch.setattr(oc_meta, "open_room", opened)
    return room


def test_yaml_errors_name_the_problem_and_the_note_line():
    errors = alerts.yaml_errors(BAD_QUICK_ROOT, "policy")
    assert len(errors) == 1 and "unknown escape character 'w'" in errors[0]
    assert "at note line 17" in errors[0] and "record:" in errors[0]
    assert alerts.yaml_errors(BAD_QUICK_ROOT, "program_interface") == []


def test_a_quick_root_whose_policy_does_not_parse_is_named_from_room_never_read_as_full(monkeypatch):
    """The typed parse verdict is Room.policy's; the reader never guesses from the note's text again."""
    detail = "found unknown escape character 'w' at note line 17"
    malformed = envelope(data={"program": "[ap:QUICK1]", "kind": "quick", "policy": None,
                               "policy_coverage": "stage_config_unparseable", "policy_last_error": detail},
                         error={"code": "stage_config_unparseable", "message": detail})
    room = install(monkeypatch, FakeRoom(policy=malformed))
    reason = alerts.quick_records_error("[ap:QUICK1]", BAD_QUICK_ROOT, room=room)
    assert reason.startswith("quick program records do not parse") and "note line 17" in reason
    assert ("policy", "[ap:QUICK1]", {"fresh": True}) in room.calls
    healthy = install(monkeypatch, FakeRoom(policy=envelope(
        data={"program": "[ap:QUICK1]", "kind": "quick", "policy": {"profile": "quick"}, "policy_coverage": "ok"})))
    assert alerts.quick_records_error("[ap:QUICK1]", BAD_QUICK_ROOT, room=healthy) is None
    # A target that names no program asks no Room at all.
    assert alerts.quick_records_error({"seed": {"kind": "quick"}}, BAD_QUICK_ROOT.replace("\\", "/")) is None


def row(program, outcome="held", holds=(), hold_records=None, size=0, title="Program"):
    out = {"program": program, "title": title, "outcome": outcome, "holds": list(holds), "tree_bytes": size}
    if hold_records is not None:
        out["hold_records"] = list(hold_records)
    return out


def test_classes_summary_and_issue_lines():
    rows = [row("[ap:ERR001]", holds=[PARSE_HOLD], hold_records=[PARSE_REC], size=13 * MIB),
            row("[ap:REC001]", holds=[RECORD_HOLD], hold_records=[RECORD_REC], size=24 * MIB),
            row("[ap:FAIL01]", outcome="error", size=None) | {"error": "RuntimeError: scry failed"},
            row("[ap:CLEAN1]", outcome="nothing_to_cut")]
    report = {"programs": rows}
    assert [alerts.hold_class(r) for r in rows] == ["error", "record", "error", None]
    assert [r["program"] for r in alerts.held_rows(report)] == ["[ap:ERR001]", "[ap:FAIL01]", "[ap:REC001]"]
    assert alerts.held_summary(report) == "held at least 37.0 MiB in 3 programs (1 size not recorded) (2 need a fix)"
    line = alerts.program_issue(rows[0])
    assert ("[ap:ERR001] · archived 0.0 MiB · remaining 13.0 MiB · quick program records" in line
            and "records_check" in line)
    assert alerts.HINT not in line  # a parse repair is certain: records_check re-parses it
    assert alerts.HINT in alerts.program_issue(rows[1]) and "cause unknown" in alerts.program_issue(row("[ap:UNK001]"))


def test_standing_holds_alert_large_record_holds_after_about_a_day(tmp_path):
    report = {"programs": [row("[ap:BIG001]", holds=[RECORD_HOLD], hold_records=[RECORD_REC], size=23 * MIB),
                           row("[ap:SMALL1]", holds=[RECORD_HOLD], hold_records=[RECORD_REC], size=1 * MIB),
                           row("[ap:ERR001]", holds=[PARSE_HOLD], hold_records=[PARSE_REC], size=13 * MIB)]}
    assert alerts.standing_holds(report, tmp_path, NOW - timedelta(days=1)) == []
    issues = alerts.standing_holds(report, tmp_path, NOW)
    assert len(issues) == 1 and "[ap:BIG001] has been held since" in issues[0] and "(1 day)" in issues[0]
    state = json.loads((tmp_path / "holds.json").read_text())
    assert set(state) == {"[ap:BIG001]", "[ap:SMALL1]", "[ap:ERR001]"}
    assert alerts.standing_holds({"programs": [row("[ap:CLEAN1]", outcome="cut")]}, tmp_path, NOW) == []
    assert json.loads((tmp_path / "holds.json").read_text()) == {}  # bounded: only what is held now


@pytest.mark.parametrize("recorded_sizes", [False, True])
def test_status_counts_exported_sealed_roots_whose_delete_failed(tmp_path, recorded_sizes):
    folder = tmp_path / "daily" / "schedule"
    write_slot(folder, "2026-11-25")
    sealed = [{"program": f"[ap:{core}]", "title": f"Program · {core}",
               "outcome": "exported_not_deleted", "why": "node.delete refused: pinned_target",
               **({"bytes": 4 * MIB} if recorded_sizes else {})}
              for core in ("EYKTCP", "64F35O", "3CXB7C", "MOU3W0", "UCYLD5")]
    report = {"apply": True, "selected": [],
              "programs": [row("[ap:ERR001]", size=MIB, hold_records=[PARSE_REC]),
                           row("[ap:REC001]", size=2 * MIB, hold_records=[RECORD_REC])],
              "sealed_programs": sealed + [{"program": "[ap:CLEAN1]", "outcome": "archived", "bytes": 50 * MIB}]}
    receipt = tmp_path / "daily" / "daily-20261124T190002Z.json"
    receipt.write_text(json.dumps(report))
    state = alerts.status(folder, NOW + timedelta(hours=4), systemctl=fake_systemctl())
    summary = ("held 23.0 MiB in 7 programs (6 need a fix)" if recorded_sizes else
               "held at least 3.0 MiB in 7 programs (5 sizes not recorded) (6 need a fix)")
    assert summary in state["line"]
    assert len(state["fixes"]) == 6
    for sealed_row in sealed:
        line, = [line for line in state["fixes"] if sealed_row["program"] in line]
        assert ("4.0 MiB" if recorded_sizes else "size not recorded") in line
        assert "exported, delete failed" in line
    assert all("[ap:CLEAN1]" not in line for line in state["fixes"])
    assert state["receipt"] == str(receipt)


def test_report_issues_name_every_held_program_errors_first():
    report = {"apply": True, "archives": [],
              "programs": [row("[ap:ERR001]", holds=[PARSE_HOLD], hold_records=[PARSE_REC], size=4 * MIB, title="MCI"),
                           row("[ap:REC001]", holds=[RECORD_HOLD], hold_records=[RECORD_REC], size=24 * MIB)]}
    issues = schedule.report_issues(report)
    assert len(issues) == 2 and issues[0].startswith("MCI [ap:ERR001] · archived 0.0 MiB · remaining 4.0 MiB")
    assert "[ap:REC001]" in issues[1] and alerts.HINT in issues[1]  # every held program is named (ruling 32YZXP)


def test_the_notice_is_never_cropped_and_leads_with_the_pile_up(tmp_path):
    issues = [f"Program number {n} [ap:ERR{n:03}] · 13.0 MiB · ConductorState [ap:S{n:05}] does not parse: "
              f"expected <block end>, but found '<scalar>' at note line 71 → its Conductor repairs that YAML line"
              for n in range(12)]
    notice = {"day": "2026-11-24", "receipt": str(tmp_path / "daily-20261124T190001Z.json"),
              "summary": "held 63.2 MiB in 13 programs (5 need a fix)", "issues": issues}
    text = schedule.notice_text(notice, tmp_path / "notices" / "2026-11-24.json")
    assert "In Workflowy: held 63.2 MiB in 13 programs (5 need a fix)." in text
    assert all(f"[ap:ERR{n:03}]" in text for n in range(12)) and "more in the local notice" not in text
    assert len(text) > 3_000 and len(text) < schedule.NOTICE_BUDGET and "[ap:G5MLJR]" in text


def fake_systemctl(enabled="enabled", result="success", active="inactive"):
    def call(*args):
        if args[0] == "is-enabled":
            return enabled
        if args[0] == "is-active":
            return active
        if args[1].endswith(".timer"):
            return "NextElapseUSecRealtime=Tue 2026-11-25 14:00:00 EST"
        return f"Result={result}\nExecMainStatus={0 if result == 'success' else 1}\nExecMainExitTimestamp=Mon"
    return call


def write_slot(folder, next_due, **extra):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "slot.json").write_text(json.dumps({"next_due": next_due, **extra}))


def test_status_ok_when_the_newest_due_slot_ran(tmp_path):
    folder = tmp_path / "daily" / "schedule"
    write_slot(folder, "2026-11-25")
    (tmp_path / "daily" / "daily-20261124T190002Z.json").write_text(json.dumps(
        {"apply": True, "programs": [row("[ap:BIG001]", holds=["no keep list recorded"], size=23 * MIB)]}))
    state = alerts.status(folder, NOW + timedelta(hours=4), systemctl=fake_systemctl())
    assert state["ok"] and state["line"].startswith("✅ daily timer on")
    assert "next run Tue 2026-11-25" in state["line"] and "held 23.0 MiB in 1 programs" in state["line"]


@pytest.mark.parametrize("case, expect", [
    ("not installed", "is not-found"),
    ("slot missed", "2026-11-24 19:00 UTC slot did not run"),
    ("failed", "the last run failed"),
    ("no state", "no slot state"),
    ("stale running", "ended without a recorded result"),
    ("notice waiting", "never reached a Manager"),
])
def test_status_names_a_dead_or_failed_timer_plainly(tmp_path, case, expect):
    folder = tmp_path / "daily" / "schedule"
    if case != "no state":
        write_slot(folder, "2026-11-24" if case == "slot missed" else "2026-11-25",
                   **({"running": "2026-11-24"} if case == "stale running" else {}))
    if case == "notice waiting":
        (folder / "notices").mkdir()
        (folder / "notices" / "2026-11-24.json").write_text("{}")
    systemctl = fake_systemctl(enabled="not-found" if case == "not installed" else "enabled",
                               result="exit-code" if case == "failed" else "success")
    state = alerts.status(folder, NOW + timedelta(hours=4), systemctl=systemctl)
    assert not state["ok"] and state["line"].startswith("⚠️") and expect in state["line"]


def test_status_before_the_grace_does_not_call_todays_slot_missed(tmp_path):
    folder = tmp_path / "daily" / "schedule"
    write_slot(folder, "2026-11-24")  # today's slot not yet claimed at 19:30 UTC: still within its grace
    assert alerts.status(folder, NOW + timedelta(minutes=30), systemctl=fake_systemctl())["ok"]
    write_slot(folder, "2026-11-24", running="2026-11-24")
    assert alerts.status(folder, NOW + timedelta(minutes=30), systemctl=fake_systemctl(active="active"))["ok"]


def test_owner_states_say_whether_a_steer_reaches_the_conductor(monkeypatch):
    base = {"conductor": "-234", "backend": "claude", "session": "cc-x"}
    assert alerts.owner_short({**base, "reach": "open"}) == "owner -234 · alive"
    assert "a steer resumes it first" in alerts.owner_short({**base, "reach": "resume"})
    assert "NOT REACHABLE" in alerts.owner_short({**base, "reach": "refuse"})
    assert alerts.owner_short({"conductor": None, "reach": "none"}) == "owner: no Conductor bound"
    room = install(monkeypatch, FakeRoom(holder=envelope(data={"status": "no_row", "session": None})))
    assert alerts.owner_probe("[ap:NONE01]", room=room)["reach"] == "none"


def test_owner_probe_reads_room_and_never_calls_an_unreadable_session_gone(monkeypatch):
    """owner_probe asks Room.holder and Room.session only; unknown coverage or a refused send is named, never 'gone'."""
    def probe(row, *, coverage=None, sent=None, number=2):
        session = sent if sent is not None else envelope(data=row, coverage=coverage or {"store": "ok", "claude": "ok"})
        room = install(monkeypatch, FakeRoom(
            holder=envelope(data={"status": "live", "session": "cc-1", "number": number, "backend": "claude"}),
            session=session))
        return alerts.owner_probe("[ap:OWNER1]", room=room)

    def row(lifecycle="open", phase="done", send=None):
        return {"id": "cc-1", "backend": "claude", "phase": phase, "state": lifecycle,
                "assessment": {"observation": {"status": "current"}, "lifecycle": {"state": lifecycle},
                               "work": {"can_receive_now": send if send is not None else {"ok": True}}}}

    live = probe(row())
    assert (live["conductor"], live["backend"], live["session"], live["reach"]) == ("-002", "claude", "cc-1", "open")
    assert alerts.owner_short(live) == "owner -002 · alive"
    assert probe(row(send={"ok": False, "status": "refused: operator", "code": "operator_force_closed"}))["reach"] == "refuse"
    assert "NOT REACHABLE" in alerts.owner_short(probe(row(lifecycle="ended")))
    assert probe(row(phase="gone"))["reach"] == "gone"
    assert probe(row(send={"ok": True, "resume": True}))["reach"] == "resume"
    assert probe(row(phase="running", send={"ok": False, "code": "own_turn"}))["reach"] == "steer"
    assert probe(row(phase="waiting", send={"ok": False, "code": "not_ready"}))["reach"] == "wait"
    # Unreadable coverage, an unknown phase or a refused session read is unknown, NEVER gone.
    for unknown in (probe(row(), coverage={"store": "ok", "claude": "unknown"}),
                    probe(row(lifecycle="unknown", phase="unknown")),
                    probe(None, sent=envelope(error={"code": "unknown_coverage", "message": "no answer"}))):
        assert unknown["reach"] == "unknown" and "reach unknown" in alerts.owner_short(unknown)


def test_a_force_closed_session_assessed_from_its_real_card_refuses_never_reads_gone(monkeypatch):
    """session_card.assess always ends a force-closed session, so its refusal must be judged before that ending."""
    from fixtures.w1_fixtures import make_card1
    import session_card
    sid = "cc-11111111-1111-4111-8111-111111111111"
    card = make_card1(sid, operator_force_closed={"at": 1000.0, "decider": {"kind": "dan"}})
    assessment = session_card.assess(card, context={"coverage_state": "ok"}, now=1000.0)
    assert assessment["lifecycle"]["state"] == "ended"
    assert assessment["work"]["can_receive_now"]["code"] == "operator_force_closed"
    assert assessment["work"]["can_receive_now"]["status"] == "refused"
    room = install(monkeypatch, FakeRoom(
        holder=envelope(data={"status": "live", "session": sid, "number": 3, "backend": "claude"}),
        session=envelope(data={"id": sid, "backend": "claude", "phase": assessment["work"]["phase"],
                               "state": assessment["lifecycle"]["state"],
                               "socket_occupied": assessment["lifecycle"]["socket_occupied"],
                               "assessment": assessment},
                         coverage={"store": "ok", "claude": "ok"})))
    probe = alerts.owner_probe("[ap:OWNER1]", room=room)
    assert probe["reach"] == "refuse"
    assert "NOT REACHABLE" in alerts.owner_short(probe)


def test_repair_text_is_a_ready_to_send_instruction_for_the_owning_conductor():
    parse_msg = ("quick program records do not parse (root note policy/quick_state: expected <block end>, but found "
                 "'<scalar>' at note line 71 (x…))")
    held = row("[ap:6MU3WV]", size=13 * MIB, title="Conversation view", holds=[parse_msg, FACTS_HOLD],
               hold_records=[alerts.hold_record("parse_error", parse_msg), FACTS_REC])
    text = alerts.repair_text(held)
    assert ("quick program records do not parse" in text and "note line 71" in text
            and 'oc.sh records_check "[ap:6MU3WV]"' in text)
    assert "nothing in your records" in text and 'oc.sh archive_daily --program "[ap:6MU3WV]"' in text
    quick_msg = ("quick program records do not parse (root note policy/quick_state: found unknown escape character 'w' "
                 "at note line 53 (record: …))")
    quick = alerts.repair_text(row("[ap:XBGJFE]", size=MIB // 4, holds=[quick_msg],
                                   hold_records=[alerts.hold_record("parse_error", quick_msg)]))
    assert 'oc.sh records_check "[ap:XBGJFE]"' in quick and "exact replacement text" in quick


def test_show_repair_reads_the_newest_receipt_that_planned_the_program(tmp_path, capsys):
    folder = tmp_path / "daily" / "schedule"
    folder.mkdir(parents=True)
    held = row("[ap:XBGJFE]", size=MIB, holds=["quick program records do not parse (x at note line 53)"])
    held["owner"] = {"conductor": "-001", "reach": "open"}
    (tmp_path / "daily" / "daily-20261124T110000Z.json").write_text(json.dumps({"programs": [held]}))
    (tmp_path / "daily" / "daily-20261124T120000Z.json").write_text(json.dumps({"programs": [row("[ap:OTHER1]")]}))
    assert schedule.show_repair(folder, "XBGJFE") == 0
    out = capsys.readouterr()
    assert "[ap:XBGJFE]" in out.out and "owner -001 · alive" in out.err
    (tmp_path / "daily" / "daily-20261124T130000Z.json").write_text(json.dumps(
        {"programs": [row("[ap:XBGJFE]", outcome="quick")]}))
    assert schedule.show_repair(folder, "[ap:XBGJFE]") == 1  # repaired: the newest receipt no longer holds it
    assert schedule.show_repair(folder, "[ap:NOPE00]") == 1


def test_the_notice_carries_the_managers_standing_authority(tmp_path):
    notice = {"day": "2026-11-24", "receipt": None, "summary": "held 1.0 MiB in 1 programs (1 need a fix)",
              "issues": ["Backup build [ap:XBGJFE] · 0.3 MiB · quick program records do not parse → repair"]}
    text = schedule.notice_text(notice, tmp_path / "n.json")
    assert "standing ruling [ap:G5MLJR]" in text and "[ap:XBGJFE]" in text


class SizeOnlyWorkflowy:
    """one_program's only Workflowy call after the read is the size read."""

    async def call(self, family, verb, params):
        assert (family, verb) == ("node", "ancestors")
        return json.dumps({"rows": [{"metrics": {"subtree_bytes": 1234}}]})


@pytest.mark.parametrize("policy, outcome", [("profile: quick", "quick"), (None, "held")])
def test_one_program_reads_room_policy_and_never_calls_a_healthy_quick_program_a_state_failure(
        monkeypatch, policy, outcome):
    note = "```yaml\nprogram_interface:\n  seed:\n    kind: quick\n```\n" + (
        f"```yaml\npolicy:\n  {policy}\n\nquick_state:\n  state: running\n```\n" if policy else
        '```yaml\npolicy:\n  profile: quick\n\nquick_state:\n  record: "C:\\work"\n```\n')
    root = {"id": "root", "uuid": "root", "name": "[ap:QUICK1] ⚡ QUICK PROGRAM · X", "note": note}

    async def read_program(wf, program):
        return root, {"id": "parent"}, [], {"seed": {"kind": "quick"}, "sessions": []}

    monkeypatch.setattr(daily.cut, "read_program", read_program)
    monkeypatch.setattr(daily.cut, "plan_cut", lambda *a, **k: pytest.fail("a quick program is never planned"))
    broken = outcome == "held"
    detail = "found unknown escape character 'w' at note line 17"
    answer = envelope(data={"program": "[ap:QUICK1]", "kind": "quick", "policy": None,
                            "policy_coverage": "stage_config_unparseable" if broken else "ok",
                            "policy_last_error": detail if broken else None},
                      error={"code": "stage_config_unparseable", "message": detail} if broken else None)
    install(monkeypatch, FakeRoom(policy=answer, program=envelope(data={"kind": "quick", "pause": {}})))
    args = type("Args", (), {"min_mib": 1.0, "apply": False})()
    result = asyncio.run(daily.one_program(SizeOnlyWorkflowy(), "[ap:QUICK1]", args))
    assert result["outcome"] == outcome and result["tree_bytes"] == 1234
    assert not any("ConductorState" in h for h in result.get("holds") or [])
    if broken:
        assert result["holds"][0].startswith("quick program records do not parse") and alerts.hold_class(result) == "error"


def test_status_reads_the_newest_whole_run_never_a_chosen_program_run(tmp_path):
    folder = tmp_path / "daily" / "schedule"
    write_slot(folder, "2026-11-25")
    (tmp_path / "daily" / "daily-20261124T114105Z.json").write_text(json.dumps(
        {"apply": True, "programs": [row("[ap:BIG001]", holds=["no keep list recorded"], size=23 * MIB)]}))
    (tmp_path / "daily" / "daily-20261124T120815Z.json").write_text(json.dumps(
        {"apply": False, "selected": True, "programs": [row("[ap:ONE001]", holds=["x does not parse"], size=0)]}))
    state = alerts.status(folder, NOW + timedelta(hours=4), systemctl=fake_systemctl())
    assert "held 23.0 MiB in 1 programs" in state["line"] and "daily-20261124T114105Z" in state["details"][-1]


@pytest.mark.parametrize("case", ["error hold", "record hold", "unknown cause", "failed", "small cut, still large",
                                  "nothing to cut, still large"])
def test_every_failure_to_archive_is_named_with_both_sizes(case):
    rows = {"error hold": row("[ap:CASE01]", holds=["ConductorState [ap:S] does not parse: x at note line 3"], size=MIB),
            "record hold": row("[ap:CASE01]", holds=["no keep list recorded"], size=MIB // 2),
            "unknown cause": row("[ap:CASE01]", holds=[], size=MIB),
            "failed": row("[ap:CASE01]", outcome="error", size=None) | {"error": "RuntimeError: scry timed out"},
            "small cut, still large": row("[ap:CASE01]", outcome="cut", size=20 * MIB) | {
                "moved_bytes": MIB // 4, "moved": 1, "planned": 1},
            "nothing to cut, still large": row("[ap:CASE01]", outcome="nothing_to_cut", size=18 * MIB)}
    issues = schedule.report_issues({"apply": True, "archives": [], "programs": [rows[case]]})
    named = [line for line in issues if "[ap:CASE01]" in line]
    assert len(named) == 1 and "archived " in named[0] and "remaining " in named[0]
    assert ("cause unknown" in named[0]) == (case == "unknown cause")
    assert alerts.still_large(row("[ap:OK0001]", outcome="cut", size=20 * MIB) | {"moved_bytes": 6 * MIB}) is False


def test_a_dry_runs_would_cut_is_judged_by_what_it_would_move():
    # Conversation view's 11-24 dry run: 13.6 MiB, 2.2 MiB would move (a sixth): the apply would not leave it large.
    assert alerts.still_large(row("[ap:WC0001]", outcome="would_cut", size=14 * MIB) | {"eligible": 2 * MIB}) is False
    assert alerts.still_large(row("[ap:WC0002]", outcome="would_cut", size=14 * MIB) | {"eligible": MIB // 2}) is True
    assert alerts.still_large(row("[ap:WC0003]", outcome="would_cut", size=5 * MIB) | {"eligible": 2 * MIB}) is False



def sized_report(sizes):
    holds = [(PARSE_HOLD, PARSE_REC), (RECORD_HOLD, RECORD_REC), (FACTS_HOLD, FACTS_REC)]
    rows = []
    for n, size in enumerate(sizes):
        h, rec = holds[n % 3]
        r = row(f"[ap:SZ{n:04}]", holds=[h], hold_records=[rec], size=size, title=f"Program {n}")
        if size == "absent":
            del r["tree_bytes"]  # a receipt from before sizes were recorded
        rows.append(r)
    return {"apply": True, "programs": rows}


def status_for(tmp_path, report):
    folder = tmp_path / "daily" / "schedule"
    write_slot(folder, "2026-11-25")
    (tmp_path / "daily" / "daily-20261124T190002Z.json").write_text(json.dumps(report))
    return alerts.status(folder, NOW + timedelta(hours=4), systemctl=fake_systemctl())


def test_the_line_shows_real_sizes_and_names_each_program_that_needs_a_fix(tmp_path):
    state = status_for(tmp_path, sized_report([13 * MIB, 24 * MIB, 4 * MIB]))
    assert "held 41.0 MiB in 3 programs (2 need a fix)" in state["line"]
    assert state["fixes"] == ["Program 0 [ap:SZ0000] · 13.0 MiB · parse error",
                              "Program 2 [ap:SZ0002] · 4.0 MiB · freeze facts unread"]


def test_a_receipt_without_sizes_never_prints_zero(tmp_path):
    state = status_for(tmp_path, sized_report(["absent"] * 3))
    assert "3 programs held, size not recorded in this receipt (2 need a fix)" in state["line"]
    assert "0.0 MiB" not in state["line"] and all("size not recorded" in f for f in state["fixes"])


def test_one_program_missing_its_size_is_said_plainly(tmp_path):
    state = status_for(tmp_path, sized_report([13 * MIB, 24 * MIB, None]))
    assert "held at least 37.0 MiB in 3 programs (1 size not recorded)" in state["line"]
    assert "Program 2 [ap:SZ0002] · size not recorded · freeze facts unread" in state["fixes"]


def test_five_programs_needing_a_fix_are_all_named_on_status_and_managers(tmp_path, capsys):
    import oc_managers
    report = sized_report([MIB * (n + 1) for n in range(15)])  # 10 of 15 need a fix (two of every three)
    state = status_for(tmp_path, report)
    assert len(state["fixes"]) == 10 and all(f"[ap:SZ{n:04}]" in " ".join(state["fixes"]) for n in range(15) if n % 3 != 1)
    five = {"apply": True, "programs": [row(f"[ap:FX{n:04}]", holds=[PARSE_HOLD], hold_records=[PARSE_REC],
                                            size=(n + 1) * MIB) for n in range(5)]}
    folder = tmp_path / "daily" / "schedule"
    (tmp_path / "daily" / "daily-20261124T200000Z.json").write_text(json.dumps(five))
    state = alerts.status(folder, NOW + timedelta(hours=4), systemctl=fake_systemctl())
    assert len(state["fixes"]) == 5 and "held 15.0 MiB in 5 programs (5 need a fix)" in state["line"]
    assert schedule.show_status(folder, NOW + timedelta(hours=4)) in (0, 1)
    printed = capsys.readouterr().out
    assert all(f"needs a fix: Program [ap:FX{n:04}] · {n + 1}.0 MiB · parse error" in printed for n in range(5))
    text = oc_managers.render({"sessions": [], "notes": [], "programs_ask": {"id": None, "why": "x"},
                               "watch": {"id": None, "health": "unknown"}, "archive": state, "caller": {}})
    assert all(f"  needs a fix: Program [ap:FX{n:04}]" in text for n in range(5))



def test_a_promoted_program_whose_room_policy_reads_is_no_parse_error(monkeypatch):
    promoted = "```yaml\nprogram_interface:\n  seed:\n    kind: quick\n```\nPromoted to the full procedure.\n"
    room = install(monkeypatch, FakeRoom(policy=envelope(
        data={"program": "[ap:PROMO1]", "kind": "full", "policy": {"profile": "full"}, "policy_coverage": "ok"})))
    assert alerts.quick_records_error("[ap:PROMO1]", promoted, room=room) is None


def test_an_older_narrow_dry_run_never_stands_for_the_pile_up(tmp_path):
    folder = tmp_path / "daily" / "schedule"
    write_slot(folder, "2026-11-25")
    whole = {"apply": False, "programs": [row(f"[ap:W{n:05}]", holds=["no keep list recorded"], size=MIB)
                                          for n in range(12)]}
    (tmp_path / "daily" / "daily-20261124T113459Z.json").write_text(json.dumps(whole))
    narrow = {"apply": False, "programs": [row(f"[ap:N{n:05}]", holds=["no keep list recorded"], size=MIB)
                                           for n in range(3)]}
    (tmp_path / "daily" / "daily-20261124T115450Z.json").write_text(json.dumps(narrow))
    state = alerts.status(folder, NOW + timedelta(hours=4), systemctl=fake_systemctl())
    assert "held 12.0 MiB in 12 programs" in state["line"]


# ---------------------------------------------------- U03: Dan's pause never asks him again (§6.5, A4)


def paused_row(program="[ap:PAUSED]", **fields):
    """A full program's row Dan's pause holds, its freeze facts known and its work days empty."""
    return {"program": program, "title": "Program · Paused program", "outcome": "nothing_to_cut",
            "tree_bytes": 8 * MIB, "holds": [], "eligible": 0,
            "freeze_facts": {"work_days": [], "release": None, "live": []},
            "paused": {"since": NOW.timestamp(), "by": "Dan", "confirmed": True, "why": "paused since Nov 24"},
            **fields}


def test_u03_a_quick_seal_held_on_dans_pause_is_silent_like_the_age_hold(tmp_path):
    """§6.5, A4: an ordinary pause hold on a quick program is Dan's own mark, never a fault or a question: a held
    quick_seals row with hold_kind 'paused' appears in no section of the notice (as the age hold does), while a Keep
    still appears held on purpose."""
    report = {"apply": True, "archives": [], "programs": [],
              "quick_seals": [{"program": "[ap:PAUSED]", "title": "Paused quick", "outcome": "held",
                               "hold_kind": "paused", "paused": {"since": None},
                               "why": "paused since Nov 24: not sealed by age"},
                              {"program": "[ap:YOUNG1]", "title": "Young quick", "outcome": "held", "hold_kind": "age"},
                              {"program": "[ap:KEPT01]", "title": "Kept quick", "outcome": "held", "hold_kind": "keep",
                               "why": "explicit Keep mark; no automatic seal"}]}
    groups = schedule.report_issues(report, grouped=True)
    assert not any("[ap:PAUSED]" in line for lines in groups.values() for line in lines)
    assert not any("[ap:YOUNG1]" in line for lines in groups.values() for line in lines)
    assert len(groups["held_on_purpose"]) == 1 and "[ap:KEPT01]" in groups["held_on_purpose"][0]
    assert alerts.notice_class(report["quick_seals"][0], "quick_seals") is None


def test_u03_a_paused_full_program_is_held_on_purpose_and_no_seal_is_offered():
    """§6.5, A4: a full program's row carrying paused, with the freeze facts known and no work days, is held on purpose
    (never waiting on Dan, never a fault); its line says paused by Dan since …, Release stays his choice, and no seal is
    offered. The same row unpaused stays waiting on Dan, its Choice beginning 'leave it as it is'."""
    row = paused_row()
    assert alerts.notice_class(row) == "held_on_purpose"
    assert alerts.hold_class(row) is None
    line = alerts.program_issue(row)
    assert "paused by Dan since Nov 24" in line
    assert "Seal" not in line and "no seal is offered" in line
    assert "Release of its already-frozen pages stays his choice" in line
    assert "Fix:" not in line
    calm = paused_row()
    del calm["paused"]
    assert alerts.notice_class(calm) == "waiting_on_dan"
    choice = alerts.program_issue(calm)
    assert choice.endswith("Choice: leave it as it is, or ask Dan whether to ⏸ Pause it, Release its already-frozen pages "
                           "or Seal the program; no pause, release or seal is inferred")


def test_u03_a_paused_program_whose_own_fault_still_needs_a_fix():
    """§6.5, A4: Dan's pause answers no repair question: the same paused row is held on purpose when whole and
    needs_a_fix when its hold is a fault, so the fault is named and repaired whatever Dan's word is."""
    assert alerts.notice_class(paused_row()) == "held_on_purpose"                 # whole: his own mark
    row = paused_row(outcome="held", holds=[FACTS_HOLD], hold_records=[FACTS_REC])
    assert alerts.notice_class(row) == "needs_a_fix" and alerts.hold_class(row) == "error"
    assert "Fix:" in alerts.program_issue(row)
    record = paused_row(outcome="held", holds=["no keep list recorded"])
    assert alerts.notice_class(record) == "needs_a_fix" and alerts.hold_class(record) == "record"
    faulted = paused_row(outcome="held", holds=[PARSE_HOLD], hold_records=[PARSE_REC])
    assert alerts.notice_class(faulted) == "needs_a_fix" and "records_check" in alerts.program_issue(faulted)


def test_u03_the_daily_lines_paused_fact_reads_paused_since():
    """§6.5: one_program's row carries the pause and its printed line says ⏸ paused since …, Dan's, so no seal is
    offered."""
    row = {"program": "[ap:PAUSED]", "title": "Program · Paused", "outcome": "nothing_to_cut", "tree_bytes": 0,
           "eligible": 0, "holds": [], "paused": {"since": None, "why": "paused since Nov 24"}}
    line = daily.line_for(row)
    assert line.startswith("📦 Program · Paused [ap:PAUSED] · nothing to cut")
    assert " ⏸ paused since Nov 24 (Dan's: no seal is offered)" in line
    calm = {**row}
    del calm["paused"]
    assert "⏸" not in daily.line_for(calm)


def test_u03_one_program_records_dans_pause_on_a_full_program_the_notice_then_shows(monkeypatch):
    """§6.5, A4: one_program asks the shared pause_hold for a full program and keeps its paused fact on the row (the cut's
    own rules untouched); line_for then prints ⏸ paused since … (Dan's: no seal is offered). A dry run only."""
    from test_engine_meta import PAUSED
    note = "```yaml\nprogram_interface:\n  schema_version: 1\n  sessions: []\n```\n"
    install(monkeypatch, FakeRoom(
        policy=envelope(data={"program": "[ap:FULL01]", "kind": "full", "policy": {}, "policy_coverage": "ok"}),
        program=envelope(data={"program": "[ap:FULL01]", "kind": "full",
                               "pause": {"in_force": True, "since": PAUSED, "by": "Dan",
                                         "why": "coming back to it after the trial"}})))
    root = {"id": "root", "uuid": "root", "name": "[ap:FULL01] 🧰 PROGRAM · Full program", "note": note,
            "parent_id": "parent"}

    async def read_program(wf, program):
        return root, {"id": "parent"}, [], {"sessions": []}

    async def sweep(wf, program, root_, rows, args, log):
        return {}

    async def facts(wf, program, root_, rows, interface):
        return {"work_days": [], "live": []}

    monkeypatch.setattr(daily.cut, "read_program", read_program)
    monkeypatch.setattr(daily, "run_sweep", sweep)
    monkeypatch.setattr(daily.cut, "read_facts", facts)
    monkeypatch.setattr(daily.cut, "print_plan", lambda plan: None)
    monkeypatch.setattr(daily.cut, "plan_cut", lambda root_, rows, facts_, interface=None, **k: {
        "summary": {"eligible": {"bytes": 0}, "kept": {"bytes": 0}}, "program": [], "working": [],
        "candidates": [], "stays": [], "holds": [], "warnings": [], "facts": {"work_days": [], "live": []}})
    args = type("Args", (), {"min_mib": 1.0, "apply": False})()
    result = asyncio.run(daily.one_program(SizeOnlyWorkflowy(), "[ap:FULL01]", args))
    assert result["outcome"] == "nothing_to_cut" and result["paused"]["since"] == PAUSED
    assert result["paused"]["why"].startswith("paused since ")
    assert " ⏸ " + result["paused"]["why"] + " (Dan's: no seal is offered)" in daily.line_for(result)
    calm = {k: v for k, v in result.items() if k != "paused"}
    assert "⏸" not in daily.line_for(calm)


HOST_UNREACHABLE = ("live sessions unclear: the Claude host does not answer (❌ no Claude host at "
                    "/tmp/opencode/cc-1000/host.sock (ConnectionRefusedError)): its sessions are unclear; "
                    "Claude host unavailable; Claude sessions UNKNOWN")


def test_typed_host_unreachable_recheck_keep_is_not_needs_a_fix_and_reads_retries_next_run(tmp_path):
    """Regression (12-05 FEJ9TL): a partial cut whose unmoved subtrees were kept only because a session host did not
    answer lands in Held on purpose with 'retries at the next run', never Needs a fix; mixed or unlogged keeps stay
    Needs a fix. The decision is the cut's typed recheck_kept_codes, never the English log."""
    kept_log = "\n".join(f"KEPT NOW (program): [ap:LOG{i:03}] Conductor log · {i} — {HOST_UNREACHABLE}" for i in range(2))
    cut_row = {"program": "[ap:FEJ9TL]", "title": "PROGRAM · Build Fable's Conductor cost plan", "outcome": "cut",
               "dock": "[ap:TSV7HW]", "moved": 10, "planned": 12, "moved_bytes": 3 * MIB, "tree_bytes": 32 * MIB,
               "eligible": 3 * MIB, "holds": [], "waiting": {"roots": 4, "bytes": 19 * MIB, "by": {"window": 4}},
               "freeze_facts": {"work_days": ["2026-12-04"], "release": None, "live": []},
               "recheck_kept_codes": ["host_unreachable"], "log": kept_log}
    groups = schedule.report_issues({"apply": True, "archives": [], "programs": [cut_row]}, grouped=True)
    assert groups["needs_a_fix"] == []
    assert any("cut 10 of 12 planned subtrees" in line and "retries at the next run" in line
               for line in groups["held_on_purpose"])
    assert any("frozen pages are waiting on window" in line for line in groups["held_on_purpose"])
    text = schedule.notice_text({"day": "2026-12-05", "receipt": "fixture.json", "groups": groups, "issues": []},
                                tmp_path / "notice.json")
    assert text.startswith("Daily archive report") and "No faults need a repair" in text

    # Mixed typed keeps (one host hiccup, one other fault) or none typed at all stay Needs a fix.
    mixed = {**cut_row, "recheck_kept_codes": ["host_unreachable", "verify_failed"]}
    assert any("cut 10 of 12" in line for line in schedule.report_issues(
        {"apply": True, "archives": [], "programs": [mixed]}, grouped=True)["needs_a_fix"])
    untyped = {**cut_row, "recheck_kept_codes": []}
    assert any("cut 10 of 12" in line for line in schedule.report_issues(
        {"apply": True, "archives": [], "programs": [untyped]}, grouped=True)["needs_a_fix"])


@pytest.mark.parametrize("kinds, is_retry", [
    (["host_unreachable"], True),
    (["host_unreachable", "host_unreachable"], True),
    (["live_sessions_unclear"], False),
    (["host_unreachable", "live_sessions_unclear"], False),
    (["host_unreachable", "freeze_register_malformed"], False),
    (["live_socket_unclear"], False),
])
def test_typed_host_unreachable_holds_classify_without_masking_faults(kinds, is_retry, tmp_path):
    records = [alerts.hold_record(kind, f"typed detail {n}") for n, kind in enumerate(kinds)]
    held = row("[ap:HICCUP]", holds=[r["detail"] for r in records], hold_records=records,
               size=10 * MIB, title="Program · Hiccup")
    assert alerts.notice_class(held) == ("held_on_purpose" if is_retry else "needs_a_fix")
    line = alerts.program_issue(held)
    if is_retry:
        assert "retries at the next run" in line and "Fix:" not in line and alerts.HINT not in line
        assert alerts.hold_class(held) == "record"  # standing_holds still escalates if it persists past a day
        assert alerts.standing_holds({"programs": [held]}, tmp_path, NOW - timedelta(days=1)) == []
        assert len(alerts.standing_holds({"programs": [held]}, tmp_path, NOW)) == 1
    else:
        assert "Fix:" in line

    all_recheck = {**row("[ap:ALLKEP]", holds=["all planned frozen roots were kept by their recheck"], size=10 * MIB),
                   "moved": 0, "planned": 1, "recheck_kept_codes": sorted(set(kinds))}
    assert alerts.notice_class(all_recheck) == ("held_on_purpose" if is_retry else "needs_a_fix")


def test_day_one_sweep_freeze_on_released_program_is_held_on_purpose():
    fresh = {"program": "[ap:ZN65YR]", "title": "PROGRAM · Unified archiving", "outcome": "nothing_to_cut",
             "tree_bytes": 7 * MIB, "holds": [], "eligible": 0, "waiting": {"roots": 0, "bytes": 0, "by": {}},
             "freeze_facts": {"work_days": [], "release": {"released": True}, "live": []},
             "sweep": {"apply": True, "would_freeze": 196, "frozen": 196, "problems": []}}
    assert alerts.notice_class(fresh) == "held_on_purpose"
    line = alerts.program_issue(fresh)
    assert "sweep froze 196 pages this run" in line and "Fix:" not in line


def test_typed_hold_records_and_wait_codes_ignore_prose_rewording():
    """Typed holds, pause source, and waiting reason_codes decide classification even when prose is completely reworded."""
    reworded_parse = row("[ap:RW0001]", holds=["completely different wording"],
                         hold_records=[alerts.hold_record("parse_error", "completely different wording")],
                         size=5 * MIB)
    assert alerts.hold_class(reworded_parse) == "error"
    assert alerts.cause_class(reworded_parse) == "parse error"
    assert "records_check" in alerts.clears(reworded_parse)
    assert alerts.HINT not in alerts.program_issue(reworded_parse)
    reworded_rec = row("[ap:RW0002]", holds=["quick program records do not parse"],
                       hold_records=[alerts.hold_record("live_sessions_unclear", "quick program records do not parse")],
                       size=5 * MIB)
    assert alerts.hold_class(reworded_rec) == "record"
    assert alerts.cause_class(reworded_rec) == "record hold"
    assert "live sessions again" in alerts.clears(reworded_rec)
    # Pause source uses confirmed flag, never 'paused since' prefix matching.
    confirmed = paused_row(paused={"since": NOW.timestamp(), "by": "Dan", "confirmed": True, "why": "reworded text"})
    assert "paused by Dan since Nov 24" in alerts.program_issue(confirmed)
    unconfirmed = paused_row(paused={"since": None, "by": None, "confirmed": False, "why": "paused since unconfirmed"})
    assert "paused by Dan" not in alerts.program_issue(unconfirmed)
    assert "paused since unconfirmed" in alerts.program_issue(unconfirmed)
    # daily.waiting classifies strictly from reason_codes, never reasons text.
    w = daily.waiting({"stays": [
        {"bytes": 100, "reasons": ["window 0/2"], "reason_codes": ["live_socket"]},
        {"bytes": 200, "reasons": ["completely custom text"], "reason_codes": ["window"]},
    ]})
    assert w == {"roots": 2, "bytes": 300, "by": {"live socket": 1, "window": 1}}
