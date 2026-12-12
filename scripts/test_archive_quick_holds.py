"""The three daily-notice classes and bounded seal reads, entirely offline."""
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

import oc_archive_alerts as alerts
import oc_archive_schedule as schedule
import oc_seal as seal
from test_oc_seal import env  # noqa: F401


def retained(program, **fields):
    return {"program": program, "title": "Retained program", "outcome": "nothing_to_cut",
            "tree_bytes": 8 * alerts.MIB, "holds": [], "eligible": 0,
            "waiting": {"roots": 2, "bytes": 5 * alerts.MIB, "by": {"window": 2}},
            "freeze_facts": {"work_days": [], "release": None, "live": []}, **fields}


def test_notice_splits_faults_keep_and_paused_programs_without_repair_orders(tmp_path):
    report = {"apply": True, "archives": [], "programs": [
        retained("[ap:PAUSED]"),
        retained("[ap:FAULT1]", outcome="held", holds=["the freeze facts cannot be read"]),
        retained("[ap:GRACE1]", freeze_facts={"work_days": [], "release": {"released": True}, "live": []})],
        "quick_seals": [{"program": "[ap:KEPT01]", "outcome": "held", "hold_kind": "keep",
                         "why": "explicit Keep mark; no automatic seal"},
                        {"program": "[ap:YOUNG1]", "outcome": "held", "hold_kind": "age"}]}
    groups = schedule.report_issues(report, grouped=True)
    assert len(groups["needs_a_fix"]) == 1 and "[ap:FAULT1]" in groups["needs_a_fix"][0]
    assert len(groups["held_on_purpose"]) == 2
    assert "[ap:PAUSED]" in groups["waiting_on_dan"][0] and "Fix:" not in groups["waiting_on_dan"][0]
    text = schedule.notice_text({"day": "2026-12-02", "receipt": "fixture.json",
                                 "issues": schedule.report_issues(report), "groups": groups}, tmp_path / "notice.json")
    assert all(label + ":" in text for _, label in schedule.NOTICE_SECTIONS)
    assert "Fix only the Needs a fix section" in text
    assert "YOUNG1" not in text and "no pause, release or seal is inferred" in text   # U03 A4's words
    assert "[ap:KEPT01]" not in text.split("Held on purpose:")[0]


def test_a_notice_with_only_deliberate_holds_is_not_a_fault(tmp_path):
    groups = schedule.report_issues({"apply": True, "programs": [retained("[ap:PAUSED]")],
                                    "archives": []}, grouped=True)
    text = schedule.notice_text({"day": "2026-12-02", "receipt": "fixture.json", "issues": [], "groups": groups},
                                tmp_path / "notice.json")
    assert text.startswith("Daily archive report")
    assert "No faults need a repair" in text and "standing ruling" not in text


@pytest.mark.parametrize("eligible, clause", [
    (0, ""),
    (int(0.8 * alerts.MIB), "0.8 MiB ripe, under the 1 MiB cut line"),
    (alerts.MIB, ""),
])
def test_a_deliberate_hold_names_ripe_material_below_the_cut_line(eligible, clause):
    row = retained("[ap:DRAIN1]", eligible=eligible,
                   freeze_facts={"work_days": ["2026-12-03"], "live": [], "release": None})
    assert alerts.notice_class(row) == "held_on_purpose"
    text = alerts.program_issue(row)
    assert ("under the 1 MiB cut line" in text) is bool(clause)
    if clause:
        assert clause in text
    assert "frozen pages are waiting on window" in text and "Fix:" not in text
    assert "no repair or release is requested" in text


def test_scheduled_notice_persists_the_three_sections_without_running_an_archive(tmp_path, monkeypatch):
    report = {"apply": True, "archives": [], "programs": [retained("[ap:PAUSED]")],
              "quick_seals": [{"program": "[ap:KEPT01]", "outcome": "held", "hold_kind": "keep"}]}
    receipt = tmp_path / "daily-fixture.json"
    receipt.write_text(json.dumps(report))
    monkeypatch.setattr(schedule, "run_archive", lambda *, apply: (0, receipt, ""))
    sends = []
    monkeypatch.setattr(schedule, "commit_notice_to_mail", lambda path: sends.append(path) or 0)
    folder = tmp_path / "schedule"
    now = datetime(2026, 12, 2, 19, 0, 1, tzinfo=timezone.utc)
    assert schedule.scheduled_run(folder, now) == 0
    record = schedule.read_json(schedule.notice_path(folder, now.date()))
    assert record["groups"]["needs_a_fix"] == []
    assert len(record["groups"]["held_on_purpose"]) == len(record["groups"]["waiting_on_dan"]) == 1
    assert len(sends) == 1 and "Fix only" not in schedule.notice_text(record, folder / "notice.json")


@pytest.mark.parametrize("change", [
    {"freeze_facts": {}},
    {"outcome": "error", "error": "read failed"},
    {"waiting": {"roots": 2, "by": {"window": 1, "contested": 1}}},
    {"outcome": "held", "holds": ["the freeze register could not be read"]},
])
def test_missing_or_faulty_facts_never_become_an_intentional_hold(change):
    row = retained("[ap:FAULT1]", **change)
    assert alerts.notice_class(row) == "needs_a_fix"


def test_large_child_notes_travel_out_of_band_and_owned_files_are_removed(env):
    wf = env.wf
    huge = "large child note " * (1024 * 1024)
    wf.add("[ap:BIG001]", "A direct child", huge, "[ap:PRG001]")
    wf.add("[ap:DEEP01]", "A grandchild is not a seal input", huge, "[ap:BIG001]")
    original, receipts, files = wf.call, [], []

    async def call(family, verb, params):
        if (family, verb) == ("node", "scry"):
            assert params["depth"] == 1 and params.get("output_file")
            files.append(Path(params["output_file"]))
        reply = await original(family, verb, params)
        receipts.append(reply)
        return reply
    wf.call = call
    children = asyncio.run(seal.root_children(wf, "PRG001"))
    assert [c["id"] for c in children] == ["[ap:BIG001]"]
    assert children[0]["note"] == huge and len(huge) > 16 * alerts.MIB
    assert max(map(len, receipts)) < 1000 and all(not path.exists() for path in files)


def test_archived_and_completed_children_keep_the_daemon_supported_in_band_route(env):
    wf = env.wf
    wf.nodes[env.root]["archived"] = True
    wf.add("[ap:DONE01]", "Completed artifact list", "List bytes.", env.root, archived=True)
    wf.nodes["[ap:DONE01]"]["completed"] = True
    original = wf.call

    async def archive_read(family, verb, params):
        if (family, verb) == ("node", "scry") and params.get("output_file"):
            return json.dumps({"success": False, "error": {"code": "archived_node_read_only",
                              "message": "Archived material is never written to a file."}})
        return await original(family, verb, params)
    wf.call = archive_read
    assert asyncio.run(seal.root_children(wf, "PRG001")) == []
    children = asyncio.run(seal.root_children(wf, "PRG001", include_completed=True))
    assert children[0]["note"] == "List bytes."


def test_an_incomplete_file_inventory_refuses_without_writes_and_is_cleaned(env):
    original, paths = env.wf.call, []

    async def short_read(family, verb, params):
        reply = await original(family, verb, params)
        if (family, verb) == ("node", "scry") and params.get("output_file"):
            path = Path(params["output_file"])
            paths.append(path)
            body = json.loads(path.read_text())
            body["export_root_children_status"] = "truncated"
            path.write_text(json.dumps(body))
        return reply
    env.wf.call = short_read
    with pytest.raises(RuntimeError, match="incomplete"):
        asyncio.run(seal.root_children(env.wf, "PRG001"))
    assert not env.wf.writes and all(not path.exists() for path in paths)

@pytest.mark.parametrize("shape", ["missing", "running", "promoted"])
def test_daily_seal_itself_uses_the_shared_reader_before_any_write(env, shape):
    wf, args = env.wf, env.args
    root = wf.nodes["[ap:PRG001]"]
    if shape == "missing":
        root["note"] = "```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: done\n```"
    elif shape == "running":
        root["note"] = root["note"].replace("state: done", "state: running")
    else:
        root["note"] = "Promoted to the full procedure. INIT [ap:QE4RXD] governs.\n" + root["note"]
    parsed = args()
    parsed.core, parsed.via = "PRG001", "daily"
    reply = seal.Reply("seal", parsed.core, "daily", False)
    with pytest.raises(seal.Refusal, match="program_interface|not a done quick"):
        asyncio.run(seal.run_seal(parsed, reply, workflowy=wf))
    assert not wf.writes
