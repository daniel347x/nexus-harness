"""Fixture tests for the daily archive's hold reasons, sizes, alert classes and health status. No live calls."""
import asyncio
from datetime import datetime, timedelta, timezone
import json

import pytest

import oc_archive_alerts as alerts
import oc_archive_daily as daily
import oc_archive_schedule as schedule
import oc_steer

MIB = alerts.MIB
NOW = datetime(2026, 11, 24, 19, 0, 5, tzinfo=timezone.utc)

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

BAD_STATE = """```yaml
conductor_state:
  version: 2
  stage: implementation
  note_c228: 'LAUNCHED 00:58Z; the reviewed prompt's explicit list'
  keep_writable: null
```
"""


def test_yaml_errors_name_the_problem_and_the_note_line():
    errors = alerts.yaml_errors(BAD_QUICK_ROOT, "policy")
    assert len(errors) == 1 and "unknown escape character 'w'" in errors[0]
    assert "at note line 17" in errors[0] and "record:" in errors[0]
    assert alerts.yaml_errors(BAD_QUICK_ROOT, "program_interface") == []


def test_a_quick_root_whose_records_do_not_parse_is_named_not_read_as_full():
    reason = alerts.quick_records_error({"seed": {"kind": "quick"}}, BAD_QUICK_ROOT)
    assert reason.startswith("quick program records do not parse") and "note line 17" in reason
    assert alerts.quick_records_error({"seed": {"kind": "quick"}}, BAD_QUICK_ROOT.replace("\\", "/")) is None
    assert alerts.quick_records_error({"seed": {"kind": "full"}}, "no policy here") is None


def test_state_parse_reason_names_the_state_node_and_line():
    rows = [{"id": "s1", "parent_id": "root", "name": "[ap:STATE1] ⚙️ ConductorState · v2", "note": BAD_STATE},
            {"id": "h1", "parent_id": "root", "name": "history", "note": "conductor_state_v1:\n  a: 1\n"}]
    reason = alerts.state_parse_reason(rows, "root")
    assert reason.startswith("ConductorState [ap:STATE1] does not parse:") and "note line 5" in reason
    assert alerts.state_parse_reason(rows[1:], "root") == "no ConductorState record under the root"


@pytest.mark.parametrize("entry, token, prose", [
    ("[ap:5CFOXZ] W1-U2 Leg 5 RESULT (continues)", "RESULT", True),
    ("5d1f7f9a W1-U5; CLOSED: FINAL YV5HDF (SELECT ROE5YZ)", "SELECT", True),
    ("merge seat Job 2 (fix ae18201 on the branch)", "ae18201", True),          # can never be a handle
    ("URQYRN Working page", "URQYRN", False),                                    # the entry's leading atom
    ("[ap:5CFOXZ] and [ap:URQYRN]", "URQYRN", False),                            # spelled as a handle
    ("ABC123 URQYRN", "URQYRN", False),                                          # a compact handle list
    ("[ap:5CFOXZ] see URQYR1", "URQYR1", False),                                 # handle-shaped, with a digit
    ("Working notes RESULT", "RESULT", False),                                   # no handle before the word
])
def test_prose_keep_tokens(entry, token, prose):
    placed = {token: {"where": "nowhere"}}
    assert (token in alerts.prose_keep_tokens([entry], placed)) is prose


def test_a_word_that_is_a_live_node_somewhere_is_never_prose():
    entry = "[ap:5CFOXZ] W1-U2 RESULT"
    assert alerts.prose_keep_tokens([entry], {"RESULT": {"where": "outside"}}) == set()
    assert alerts.prose_keep_tokens([entry, "RESULT"], {"RESULT": {"where": "nowhere"}}) == set()


def test_plan_holds_drops_prose_words_and_keeps_typos():
    plan = {"warnings": ["conductor_state_missing_or_malformed",
                         "keep_writable: RESULT not found (outside the inventory or a typo)",
                         "keep_writable: URQYRN not found (outside the inventory or a typo)"],
            "keep_source": "live"}
    placed = {"RESULT": {"where": "nowhere"}, "URQYRN": {"where": "nowhere"}}
    holds = daily.plan_holds(plan, placed, prose={"RESULT"}, state_reason="ConductorState [ap:S] does not parse: x")
    assert holds[0] == "ConductorState [ap:S] does not parse: x"
    assert "URQYRN" in holds[1] and "RESULT" not in holds[1]


def row(program, outcome="held", holds=(), size=0, title="Program"):
    return {"program": program, "title": title, "outcome": outcome, "holds": list(holds), "tree_bytes": size}


def test_classes_summary_and_issue_lines():
    rows = [row("[ap:ERR001]", holds=["ConductorState [ap:S] does not parse: bad"], size=13 * MIB),
            row("[ap:REC001]", holds=["no keep list recorded (keep_writable absent or null)"], size=24 * MIB),
            row("[ap:FAIL01]", outcome="error", size=None) | {"error": "RuntimeError: scry failed"},
            row("[ap:CLEAN1]", outcome="nothing_to_cut")]
    report = {"programs": rows}
    assert [alerts.hold_class(r) for r in rows] == ["error", "record", "error", None]
    assert [r["program"] for r in alerts.held_rows(report)] == ["[ap:ERR001]", "[ap:FAIL01]", "[ap:REC001]"]
    assert alerts.held_summary(report) == "held at least 37.0 MiB in 3 programs (1 size not recorded) (2 need a fix)"
    line = alerts.program_issue(rows[0])
    assert "[ap:ERR001] · archived 0.0 MiB · remaining 13.0 MiB · ConductorState" in line and "records_check" in line
    assert alerts.HINT not in line  # a parse repair is certain: records_check re-parses it
    assert alerts.HINT in alerts.program_issue(rows[1]) and "cause unknown" in alerts.program_issue(row("[ap:UNK001]"))


def test_standing_holds_alert_large_record_holds_after_about_a_day(tmp_path):
    report = {"programs": [row("[ap:BIG001]", holds=["no keep list recorded (keep_writable absent or null)"],
                               size=23 * MIB),
                           row("[ap:SMALL1]", holds=["no keep list recorded"], size=1 * MIB),
                           row("[ap:ERR001]", holds=["ConductorState does not parse"], size=13 * MIB)]}
    assert alerts.standing_holds(report, tmp_path, NOW - timedelta(days=1)) == []
    issues = alerts.standing_holds(report, tmp_path, NOW)
    assert len(issues) == 1 and "[ap:BIG001] has been held since" in issues[0] and "(1 day)" in issues[0]
    state = json.loads((tmp_path / "holds.json").read_text())
    assert set(state) == {"[ap:BIG001]", "[ap:SMALL1]", "[ap:ERR001]"}
    assert alerts.standing_holds({"programs": [row("[ap:CLEAN1]", outcome="cut")]}, tmp_path, NOW) == []
    assert json.loads((tmp_path / "holds.json").read_text()) == {}  # bounded: only what is held now


def test_report_issues_name_every_held_program_errors_first():
    report = {"apply": True, "archives": [],
              "programs": [row("[ap:ERR001]", holds=["keep handles that do not resolve: URQYRN not found"],
                               size=4 * MIB, title="MCI"),
                           row("[ap:REC001]", holds=["no keep list recorded (keep_writable absent or null)"],
                               size=24 * MIB)]}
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
    assert len(text) > oc_steer.MANAGER_CAP and len(text) < oc_steer.ARCHIVE_CAP and "[ap:G5MLJR]" in text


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


def test_owner_states_say_whether_a_steer_reaches_the_conductor():
    base = {"conductor": "-234", "backend": "claude", "session": "cc-x"}
    assert alerts.owner_short({**base, "reach": "open"}) == "owner -234 · alive"
    assert "a steer resumes it first" in alerts.owner_short({**base, "reach": "resume"})
    assert "NOT REACHABLE" in alerts.owner_short({**base, "reach": "refuse"})
    assert alerts.owner_short({"conductor": None, "reach": "none"}) == "owner: no Conductor bound"
    assert alerts.owner_probe({"sessions": []})["reach"] == "none"


def test_repair_text_is_a_ready_to_send_instruction_for_the_owning_conductor():
    held = row("[ap:6MU3WV]", size=13 * MIB, title="Conversation view", holds=[
        "ConductorState [ap:VMBC0W] does not parse: expected <block end>, but found '<scalar>' at note line 71 (x…)",
        "no keep list recorded (keep_writable absent or null)"])
    text = alerts.repair_text(held)
    assert "[ap:VMBC0W]" in text and "note line 71" in text and 'oc.sh records_check "[ap:6MU3WV]"' in text
    assert "record keep_writable" in text and 'oc.sh archive_daily --program "[ap:6MU3WV]"' in text
    quick = alerts.repair_text(row("[ap:XBGJFE]", size=MIB // 4, holds=[
        "quick program records do not parse (root note policy/quick_state: found unknown escape character 'w' "
        "at note line 53 (record: …))"]))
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


def test_a_missing_conductor_state_is_a_record_hold_never_a_parse_failure():
    missing = row("[ap:FULL01]", holds=["no ConductorState record under the root",
                                        "no keep list recorded (keep_writable absent or null)"], size=5 * MIB)
    broken = row("[ap:FULL02]", holds=["ConductorState [ap:S] does not parse: x at note line 3"], size=MIB)
    assert alerts.hold_class(missing) == "record" and alerts.hold_class(broken) == "error"
    named, = schedule.report_issues({"apply": True, "archives": [], "programs": [missing]})
    assert "[ap:FULL01]" in named and "ConductorState does not parse" not in named


class SizeOnlyWorkflowy:
    """one_program's only Workflowy call after the read is the size read."""

    async def call(self, family, verb, params):
        assert (family, verb) == ("node", "ancestors")
        return json.dumps({"rows": [{"metrics": {"subtree_bytes": 1234}}]})


@pytest.mark.parametrize("policy, outcome", [("profile: quick\n  job: x", "quick"), (None, "held")])
def test_one_program_reads_a_healthy_quick_program_as_quick_never_as_a_state_failure(monkeypatch, policy, outcome):
    note = "```yaml\nprogram_interface:\n  seed:\n    kind: quick\n```\n" + (
        f"```yaml\npolicy:\n  {policy}\n\nquick_state:\n  state: running\n```\n" if policy else
        '```yaml\npolicy:\n  profile: quick\n\nquick_state:\n  record: "C:\\work"\n```\n')
    root = {"id": "root", "uuid": "root", "name": "[ap:QUICK1] ⚡ QUICK PROGRAM · X", "note": note}

    async def read_program(wf, program):
        return root, {"id": "parent"}, [], {"seed": {"kind": "quick"}, "sessions": []}, None

    monkeypatch.setattr(daily.cut, "read_program", read_program)
    monkeypatch.setattr(daily.cut, "plan_cut", lambda *a, **k: pytest.fail("a quick program is never planned"))
    args = type("Args", (), {"min_mib": 1.0, "apply": False})()
    result = asyncio.run(daily.one_program(SizeOnlyWorkflowy(), "[ap:QUICK1]", args))
    assert result["outcome"] == outcome and result["tree_bytes"] == 1234
    assert not any("ConductorState" in h for h in result.get("holds") or [])
    if outcome == "held":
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
    holds = ["ConductorState [ap:S] does not parse: x", "no keep list recorded", "keep handles that do not resolve: X"]
    rows = []
    for n, size in enumerate(sizes):
        r = row(f"[ap:SZ{n:04}]", holds=[holds[n % 3]], size=size, title=f"Program {n}")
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
                              "Program 2 [ap:SZ0002] · 4.0 MiB · unresolved keep handle"]


def test_a_receipt_without_sizes_never_prints_zero(tmp_path):
    state = status_for(tmp_path, sized_report(["absent"] * 3))
    assert "3 programs held, size not recorded in this receipt (2 need a fix)" in state["line"]
    assert "0.0 MiB" not in state["line"] and all("size not recorded" in f for f in state["fixes"])


def test_one_program_missing_its_size_is_said_plainly(tmp_path):
    state = status_for(tmp_path, sized_report([13 * MIB, 24 * MIB, None]))
    assert "held at least 37.0 MiB in 3 programs (1 size not recorded)" in state["line"]
    assert "Program 2 [ap:SZ0002] · size not recorded · unresolved keep handle" in state["fixes"]


def test_five_programs_needing_a_fix_are_all_named_on_status_and_managers(tmp_path, capsys):
    import oc_managers
    report = sized_report([MIB * (n + 1) for n in range(15)])  # 10 of 15 need a fix (two of every three)
    state = status_for(tmp_path, report)
    assert len(state["fixes"]) == 10 and all(f"[ap:SZ{n:04}]" in " ".join(state["fixes"]) for n in range(15) if n % 3 != 1)
    five = {"apply": True, "programs": [row(f"[ap:FX{n:04}]", holds=["ConductorState [ap:S] does not parse: x"],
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



def test_a_promoted_program_without_a_broken_policy_block_is_no_parse_error():
    promoted = "```yaml\nprogram_interface:\n  seed:\n    kind: quick\n```\nPromoted to the full procedure.\n"
    assert alerts.quick_records_error({"seed": {"kind": "quick"}}, promoted) is None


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
