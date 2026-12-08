"""Offline size-sentinel proofs. Only synthetic snapshots, state and Manager sends."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket
import subprocess
from types import SimpleNamespace

import pytest

import oc_archive
import oc_archive_schedule as schedule
import oc_common
import oc_inbox_agent
import oc_managers
import oc_steer
import oc_wfsize as size

NOW = datetime(2026, 12, 3, 19, tzinfo=timezone.utc)
ROOT = "00000001-0000-4000-8000-000000000001"
PROG = "00000002-0000-4000-8000-000000000002"
NESTED = "00000003-0000-4000-8000-000000000003"


def key(n):
    return f"{n:08x}-0000-4000-8000-{n:012x}"


def node(n, total, *, parent=PROG, name=None, **fields):
    name = name or f"Node {n}"
    return {"id": key(n), "parent_id": parent, "name": name,
            "note": "x" * (total - len(name.encode("utf-8"))), **fields}


def records(*nodes):
    return [{"id": ROOT, "parent_id": None, "name": "Root"},
            {"id": PROG, "parent_id": ROOT, "name": "[ap:PROG01] Program #prog-root"}, *nodes]


def measured(nodes, day=0):
    return {**size.measure_records(nodes), "snapshot_timestamp": size.stamp(NOW + timedelta(days=day)),
            "epoch_number": day + 1, "snapshot_path": f"/synthetic/snapshot-{day}.json", "cache_file_bytes": 123,
            "manifest_updated_at": size.stamp(NOW + timedelta(days=day))}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(size, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(tmp_path / "archive/cuts.jsonl"))
    # Measurement must not create even a local daemon/network connection.
    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("measurement connected to a socket"))
    # Old nightly fixtures must never invoke the real relay inventory.
    monkeypatch.setattr(size.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout='{"roots":[],"errors":[]}', stderr=""))


@pytest.fixture
def runtime(tmp_path):
    folder = tmp_path / "runtime"
    snapshot = folder / "nodes_export_cache/named.json"
    manifest = folder / "cartographer_jobs/.coherence" / ("a" * 32) / "manifest.json"

    def publish(nodes, day=0):
        size.write_json(snapshot, {"epoch_number": day + 1, "snapshot_timestamp": size.stamp(NOW + timedelta(days=day)),
                                   "nodes_export": {"nodes": nodes}})
        size.write_json(manifest, {"base_snapshot_path": str(snapshot), "epoch_number": day + 1,
                                   "updated_at": size.stamp(NOW + timedelta(days=day))})
        return folder
    return SimpleNamespace(folder=folder, snapshot=snapshot, manifest=manifest, publish=publish)


def test_manifest_named_snapshot_parsed_once_and_text_not_record_bytes(runtime, monkeypatch):
    nodes = records(node(4, 400_000, completed=True),
                    {"id": key(5), "parent_id": PROG, "nm": "é🧪", "no": "é🧪"})
    runtime.publish(nodes)
    size.write_json(runtime.snapshot.with_name("99999999-newest.json"), {"this": "must not be read"})
    opened = []
    original = oc_archive.read_json

    def read(path):
        opened.append(path)
        return original(path)
    monkeypatch.setattr(oc_archive, "read_json", read)
    actual = size.measure(runtime.folder)
    assert opened.count(runtime.snapshot) == 1
    assert actual["nodes"][key(5)] == 12  # 2 × (2 bytes + 4 bytes)
    assert actual["nodes"][key(4)] == 400_000
    assert actual["text_bytes"] == sum(len(n.get("name", n.get("nm", "")).encode("utf-8")) +
                                      len(n.get("note", n.get("no", "")).encode("utf-8")) for n in nodes)
    assert actual["cache_file_bytes"] == runtime.snapshot.stat().st_size
    assert actual["epoch_number"] == 1 and actual["snapshot_path"] == str(runtime.snapshot)
    assert actual["node_count"] == 4


def test_reader_reused_once_more_if_the_manifest_snapshot_disappears(runtime, monkeypatch):
    runtime.publish(records())
    original = oc_archive.measure_cache
    calls = []

    def read(folder, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return {"status": "changed_during_read", "source": {"snapshot": "vanished"}, "detail": "changed"}
        return original(folder, **kwargs)
    monkeypatch.setattr(oc_archive, "measure_cache", read)
    assert size.measure(runtime.folder)["node_count"] == 2
    assert calls == [{"include_nodes": True}] * 2
    size.write_json(runtime.manifest, {"base_snapshot_path": str(runtime.snapshot), "epoch_number": 999})
    with pytest.raises(ValueError, match="epoch_number differ"):
        size.measure(runtime.folder)


def test_nearest_program_counts_nested_roots_once_and_all_completed_nodes():
    inner = {"id": NESTED, "parent_id": PROG, "name": "[ap:INNER1] Nested #prog-root"}
    actual = measured(records(node(4, 500), inner, node(5, 700, parent=NESTED, completed=True)))
    assert actual["programs"][PROG]["bytes"] == len(records()[1]["name"]) + 500
    assert actual["programs"][NESTED]["bytes"] == len(inner["name"]) + 700
    assert sum(p["bytes"] for p in actual["programs"].values()) + len("Root") == actual["text_bytes"]


def test_measure_keeps_pure_seal_facts_and_every_program_for_the_census(monkeypatch):
    import oc_seal_status
    monkeypatch.setattr(oc_seal_status, "parse_root", lambda note: {
        "program": True, "kind": "full", "quick_state": None, "pointer": None, "pause": None})
    nodes = records(*(node(n, 100 + n, parent=ROOT, name=f"[ap:P{n:05d}] Program {n} #prog-root")
                      for n in range(10, 25)))
    current = measured(nodes)
    report, _ = size.compare(current, None, NOW)
    assert len(report["programs"]) == 16 and len(report["largest_programs"]) == 10
    assert current["programs"][PROG]["seal_facts"] == {
        "program": True, "kind": "full", "quick_state": None, "pointer": None, "pause": False}
    assert "note" not in json.dumps(report["programs"])


def test_manager_session_block_bytes_use_the_same_measure_and_do_not_double_count():
    dock = oc_common.MANAGER_SESSIONS_DOCK
    block, old_session, current_session = key(90), key(91), key(92)
    nodes = [{"id": dock, "parent_id": None, "name": "Manager Sessions"},
             {"id": block, "parent_id": dock, "name": "Earlier sessions"},
             node(91, 100, parent=block, name="Manager-Session-100"),
             node(93, 500, parent=old_session, completed=True),
             node(92, 100, parent=dock, name="Manager-Session-372")]
    reading = size.measure_records(nodes)
    blocks = {row["id"]: row for row in reading["manager_sessions"]}
    assert set(blocks) == {block, current_session}
    assert blocks[block]["bytes"] == len("Earlier sessions") + 100 + 500
    assert blocks[block]["newest_session"] == 100 and blocks[current_session]["newest_session"] == 372
    assert sum(row["bytes"] for row in blocks.values()) + len("Manager Sessions") == reading["text_bytes"]


def test_baseline_seeds_existing_large_nodes_without_alerting():
    current = measured(records(node(4, 800_000)))
    report, saved = size.compare(current, None, NOW)
    assert report["baseline"] and report["alerts"] == []
    assert report["added_bytes"] is report["net_bytes"] is None
    assert saved["anchors"][key(4)] == 800_000
    assert "baseline" in size.budget_line(report)
    assert "identities" not in saved["measurement"] and "note" not in json.dumps(saved)


@pytest.mark.parametrize("total,expected", [(size.NODE_STEP - 1, False), (size.NODE_STEP, True)])
def test_new_node_threshold_is_inclusive(total, expected):
    assert size.NODE_STEP == 102_400
    _, saved = size.compare(measured(records()), None, NOW)
    report, _ = size.compare(measured(records(node(4, total)), 1), saved, NOW + timedelta(days=1))
    assert any(row["kind"] == "node" for row in report["alerts"]) == expected


@pytest.mark.parametrize("which,threshold", [("program", size.PROGRAM_STEP), ("document", size.DOCUMENT_STEP)])
@pytest.mark.parametrize("extra", [0, 1])
def test_daily_additions_thresholds_are_strict(which, threshold, extra):
    _, saved = size.compare(measured(records()), None, NOW)
    # Small nodes prove the subtree/document detectors, independently of 100 KiB.
    nodes = [node(n + 10, 100_000) for n in range(threshold // 100_000)]
    if extra:
        nodes[0] = node(10, 100_001)
    report, _ = size.compare(measured(records(*nodes), 1), saved, NOW + timedelta(days=1))
    assert any(row["kind"] == which for row in report["alerts"]) == bool(extra)


def test_ledger_small_growth_is_quiet_until_an_accumulated_real_step():
    total = 630_000
    _, saved = size.compare(measured(records(node(4, total))), None, NOW)
    for day in range(1, 6):
        report, saved = size.compare(measured(records(node(4, total + 20_000 * day)), day),
                                     saved, NOW + timedelta(days=day))
        assert report["alerts"] == []
    report, saved = size.compare(measured(records(node(4, total + 120_000)), 6), saved, NOW + timedelta(days=6))
    assert len(report["alerts"]) == 1 and report["alerts"][0]["reason"] == "another 100 KiB of growth"
    report, _ = size.compare(measured(records(node(4, total + 120_001)), 7), saved, NOW + timedelta(days=7))
    assert report["alerts"] == []


def test_first_crossing_alerts_then_steady_and_shrinking_pages_stay_quiet():
    _, saved = size.compare(measured(records(node(4, size.NODE_STEP - 1))), None, NOW)
    report, saved = size.compare(measured(records(node(4, size.NODE_STEP)), 1), saved, NOW + timedelta(days=1))
    assert report["alerts"][0]["reason"] == "first 100 KiB crossing"
    report, saved = size.compare(measured(records(node(4, size.NODE_STEP)), 2), saved, NOW + timedelta(days=2))
    assert report["alerts"] == []
    report, _ = size.compare(measured(records(node(4, 100)), 3), saved, NOW + timedelta(days=3))
    assert report["alerts"] == [] and report["net_bytes"] < 0


def inbox(n, day, total=400_000):
    return node(n, total, name=f"📜 Inbox log · 2026-12-{day:02d}")


def test_inbox_daily_series_is_named_once_then_summarised_without_acknowledgement():
    old = [inbox(10, 3)]
    _, saved = size.compare(measured(records(*old)), None, NOW)
    report, saved = size.compare(measured(records(*old, inbox(11, 4)), 1), saved, NOW + timedelta(days=1))
    assert len(report["alerts"]) == 1 and report["alerts"][0]["reason"] == "daily inbox log first named"
    old.append(inbox(11, 4))
    report, saved = size.compare(measured(records(*old, inbox(12, 5)), 2), saved, NOW + timedelta(days=2))
    assert report["alerts"] == [] and report["repeat_nodes"] == 1 and report["repeat_bytes"] == 400_000
    assert "known inbox logs +0.40 MB (summary only)" in size.budget_line(report)
    old.append(inbox(12, 5))
    report, _ = size.compare(measured(records(*old, inbox(13, 6, 400_000 + size.NODE_STEP)), 3),
                             saved, NOW + timedelta(days=3))
    assert report["alerts"][0]["reason"] == "daily inbox log size step"


def test_other_dated_pages_and_other_inbox_parents_are_not_suppressed():
    _, saved = size.compare(measured(records(inbox(10, 3))), None, NOW)
    _, saved = size.compare(measured(records(inbox(10, 3), inbox(11, 4)), 1), saved, NOW + timedelta(days=1))
    other = inbox(12, 5)
    other["parent_id"] = ROOT
    report, _ = size.compare(measured(records(inbox(10, 3), inbox(11, 4), other,
                                              node(13, 400_000, name="Report · 2026-12-05")), 2),
                             saved, NOW + timedelta(days=2))
    assert sum(row["kind"] == "node" for row in report["alerts"]) == 2


def test_large_same_day_cut_cannot_cancel_new_and_grown_bytes():
    _, saved = size.compare(measured(records(node(4, 12_000_000))), None, NOW)
    current = measured(records(*(node(n, 100_000) for n in range(10, 40))), 1)
    report, _ = size.compare(current, saved, NOW + timedelta(days=1))
    assert report["added_bytes"] == 3_000_000 and report["net_bytes"] == -9_000_000
    assert report["removed_bytes"] == 12_000_000
    assert {row["kind"] for row in report["alerts"]} == {"document", "program"}
    text = size.report_text(report, Path("/synthetic/report.json"))
    assert "additions +3,000,000 bytes" in text and "net -9,000,000 bytes" in text
    assert "Addition source: 0000000a Node 10" in text


def test_document_growth_names_the_unknown_writer_outside_every_program():
    _, saved = size.compare(measured(records()), None, NOW)
    current = measured(records(*(node(n, 100_000, parent=ROOT) for n in range(10, 40))), 1)
    report, _ = size.compare(current, saved, NOW + timedelta(days=1))
    assert {row["kind"] for row in report["alerts"]} == {"document"}
    text = size.report_text(report, Path("/synthetic/report.json"))
    assert "Addition source: 0000000a Node 10" in text and "program outside a program" in text
    assert len(report["growth_sources"]) == 30


def test_first_report_keeps_both_node_counts_after_the_contract_change():
    report = size.first_report(measured(records(node(10, 102_399), node(11, 102_400),
                                                node(12, 262_144), node(13, 400_000))))
    assert report["nodes_at_least_100_kib"] == 3 and report["nodes_at_least_256_kib"] == 2


def test_same_snapshot_is_unknown_growth_not_zero():
    current = measured(records(node(4, 400_000)))
    _, saved = size.compare(current, None, NOW)
    report, _ = size.compare(current, saved, NOW + timedelta(days=1))
    assert report["same_snapshot"] and report["alerts"] == []
    assert report["added_bytes"] is report["net_bytes"] is None
    line = size.budget_line(report)
    assert "no new snapshot since 2026-12-03T19:00:00Z" in line and "0 growth" not in line


def test_gap_names_whole_interval_and_does_not_average_away_a_dump():
    _, saved = size.compare(measured(records()), None, NOW)
    current = measured(records(*(node(n, 100_000) for n in range(10, 31))), 4)
    report, _ = size.compare(current, saved, NOW + timedelta(days=4))
    assert report["interval_days"] == 4 and any(row["kind"] == "document" for row in report["alerts"])
    assert "peak day is unknown" in size.report_text(report, Path("/synthetic/report.json"))


def test_live_style_budget_is_plainly_more_than_three_times_over_budget():
    report = {**size.first_report(measured(records(node(4, 164_800_000)))), "baseline": True}
    line = size.budget_line(report)
    assert "164.8 MB of text against a 50 MB budget (3.30×; 114.8 MB over budget)" in line


def test_nightly_baseline_two_nights_notice_and_small_status(runtime, tmp_path, monkeypatch):
    folder, notices = tmp_path / "state", tmp_path / "schedule"
    runtime.publish(records())
    delivered = []
    assert size.run_nightly(folder, notices, NOW, runtime=runtime.folder, deliver=delivered.append) == 0
    assert delivered == []
    runtime.publish(records(node(4, 400_000)), day=1)
    assert size.run_nightly(folder, notices, NOW + timedelta(days=1), runtime=runtime.folder,
                            deliver=delivered.append) == 0
    assert len(delivered) == 1
    notice = size.read_json(delivered[0])
    assert notice["kind"] == "workflowy_size" and "400,000 bytes" in notice["text"]
    assert schedule.pending(delivered[0])
    # No snapshot/cache access is allowed on the managers status path.
    monkeypatch.setattr(size, "measure", lambda *a, **kw: pytest.fail("status measured the cache"))
    reading = size.status(folder, NOW + timedelta(days=1))
    assert reading["text_bytes"] == 400_000 + sum(len(n["name"]) for n in records())
    assert (folder / "status.json").stat().st_size < 4096
    assert "overdue" in size.status(folder, NOW + timedelta(days=4))["line"]


def test_measurement_failure_is_visible_but_does_not_replace_baseline_or_spam(tmp_path, monkeypatch):
    folder, notices = tmp_path / "state", tmp_path / "schedule"
    monkeypatch.setattr(size, "measure", lambda *a: measured(records()))
    size.run_nightly(folder, notices, NOW)
    before = (folder / "state.json.gz").read_bytes()

    def failed(*a):
        raise MemoryError("synthetic parse failure")
    monkeypatch.setattr(size, "measure", failed)
    sent = []
    assert size.run_nightly(folder, notices, NOW + timedelta(days=1), deliver=sent.append) == 0
    assert (folder / "state.json.gz").read_bytes() == before
    assert "MemoryError: synthetic parse failure" in size.status(folder, NOW + timedelta(days=1))["line"]
    assert len(sent) == 1
    assert size.run_nightly(folder, notices, NOW + timedelta(days=2), deliver=sent.append) == 0
    assert len(sent) == 1


def test_retention_is_thirty_calendar_nights_and_preserves_an_undelivered_report(tmp_path):
    folder, notices = tmp_path / "state", tmp_path / "schedule"
    for ago in range(40):
        day = (NOW - timedelta(days=ago)).date().isoformat()
        size.write_json(folder / "nights" / f"{day}.json.gz", {"nodes": {}})
        size.write_json(folder / "reports" / f"{day}.json", {})
    pending_day = (NOW - timedelta(days=38)).date().isoformat()
    path = size.retain_notice(notices, pending_day, "A retained size notice.", folder / "reports" / f"{pending_day}.json")
    size.prune(folder, notices, NOW.date())
    assert len(list((folder / "nights").glob("*"))) == 31  # 30 current nights and one pending report's measurement
    assert path.exists()
    path.with_suffix(".seen").touch()
    size.prune(folder, notices, NOW.date())
    assert len(list((folder / "nights").glob("*"))) == 30 and not path.exists()


def test_each_night_names_one_base_and_same_day_reruns_keep_it():
    base = measured(records(node(4, 200_000), node(5, 500_000)))
    _, state = size.compare(base, None, NOW)
    first = measured(records(node(4, 250_000), node(6, 100_000)), 1)
    report, state = size.compare(first, state, NOW + timedelta(days=1))
    identity = {k: base[k] for k in ("snapshot_path", "snapshot_timestamp", "epoch_number", "text_bytes", "node_count")}
    assert report["base"] == identity
    assert (report["added_bytes"], report["removed_bytes"], report["net_bytes"]) == (150_000, 500_000, -350_000)
    rerun = measured(records(node(4, 275_000), node(6, 100_000)), 1)
    rerun["snapshot_path"] = "/synthetic/later-same-day.json"
    rerun["snapshot_timestamp"] = size.stamp(NOW + timedelta(days=1, hours=1))
    report, state = size.compare(rerun, state, NOW + timedelta(days=1, hours=1))
    assert report["base"] == identity
    assert (report["added_bytes"], report["removed_bytes"], report["net_bytes"]) == (175_000, 500_000, -325_000)
    assert report["base"]["text_bytes"] + report["net_bytes"] == report["text_bytes"]
    assert report["added_bytes"] - report["removed_bytes"] == report["net_bytes"]
    text = size.report_text(report, Path("/synthetic/report.json"))
    assert base["snapshot_path"] in text and f"{base['text_bytes']:,} bytes" in text
    next_night = measured(records(node(4, 280_000), node(6, 100_000)), 2)
    report, _ = size.compare(next_night, state, NOW + timedelta(days=2))
    assert report["base"]["snapshot_path"] == rerun["snapshot_path"]
    assert report["added_bytes"] == 5_000


@pytest.mark.parametrize("reset", ["missing state", "unreadable state", "reset base"])
def test_nightly_rebaseline_is_explicit_and_never_claims_an_unjoined_trend(tmp_path, monkeypatch, reset):
    folder, notices = tmp_path / "state", tmp_path / "schedule"
    monkeypatch.setattr(size, "measure", lambda *a: measured(records(node(4, 100_000))))
    size.run_nightly(folder, notices, NOW)
    saved = folder / "state.json.gz"
    if reset == "missing state":
        saved.unlink()
    elif reset == "unreadable state":
        saved.write_bytes(b"not a gzip state")
    else:
        changed = measured(records(node(4, 900_000)))
        _, state = size.compare(changed, None, NOW)
        size.write_json(saved, state)  # A state reset that did not publish a matching report.
    monkeypatch.setattr(size, "measure", lambda *a: measured(records(node(4, 950_000)), 1))
    size.run_nightly(folder, notices, NOW + timedelta(days=1))
    report = size.read_json(folder / "reports" / "2026-12-04.json")
    assert report["baseline"] and report["rebaseline"] and report["rebaseline_reason"]
    assert report["added_bytes"] is report["removed_bytes"] is report["net_bytes"] is None
    assert report["base"]["text_bytes"] == report["text_bytes"]
    assert "rebaseline" in size.budget_line(report)
    reading = size.status(folder, NOW + timedelta(days=1))
    assert reading["rebaseline"] and reading["base"] == report["base"]


def test_notice_overflow_is_explicit_and_keeps_report_pointer():
    path = Path("/synthetic/whole-report.json")
    text = "\n".join(f"Program {n} · " + "details " * 30 for n in range(2000))
    message = size.notice_message(text, path)
    assert len(message) < size.MESSAGE_BUDGET
    assert "further report rows were not inlined" in message and str(path) in message


def test_pending_size_notice_is_consumed_on_display_without_ack(tmp_path, capsys):
    day = NOW.date().isoformat()
    path = size.retain_notice(tmp_path, day, "Size grew. No acknowledgement is needed.", tmp_path / "report.json")
    assert schedule.show_pending(tmp_path) == 0
    assert "Size grew." in capsys.readouterr().out and not schedule.pending(path)
    assert schedule.show_pending(tmp_path) == 0 and capsys.readouterr().out == ""


@pytest.mark.parametrize("route", ["primary", "inbox", "no Manager"])
def test_size_notice_uses_existing_transport_whole_without_any_workflowy_calls(tmp_path, monkeypatch, route):
    path = size.retain_notice(tmp_path, NOW.date().isoformat(), "Large size report.\n" + "Full row. " * 300,
                              tmp_path / "report.json")
    manager = "ses_primary"
    conv = {"id": manager, "numbers": ["353"], "backend": "opencode", "title": "Manager-Session-353",
            "active_at": 1}
    inbox = {"status": "covering", "session": "ses_inbox", "title": "Inbox fixture", "page": "[ap:INBOX1]"}
    calls = []
    monkeypatch.setattr(oc_managers, "read_conversations",
                        lambda: ({manager: conv}, {"opencode": True}, []))
    monkeypatch.setattr(oc_managers, "read_inbox_agent", lambda: inbox if route == "inbox" else None)
    monkeypatch.setattr(oc_managers, "adopt_primary",
                        lambda **kwargs: None if route == "no Manager" else SimpleNamespace(title="Manager-Session-353"))
    monkeypatch.setattr(oc_common, "load_config", lambda: {"manager_session": "352"})

    async def forbidden(*a, **kw):
        pytest.fail("size delivery called Workflowy")
    monkeypatch.setattr(oc_managers, "read_pages", forbidden)
    monkeypatch.setattr(oc_steer, "record_steer", forbidden)
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: [{"id": manager}, {"id": "ses_inbox"}])
    monkeypatch.setattr(oc_steer, "oc_status", lambda: (True, {}))

    def send(sid, message, **kwargs):
        calls.append((sid, message))
        return 200, {"id": "msg_size_fixture"}
    monkeypatch.setattr(oc_steer, "oc_prompt", send)
    monkeypatch.setattr(oc_steer, "confirm_prompt", lambda *a: ("delivered", "exact receipt"))
    monkeypatch.setattr(oc_inbox_agent, "STATE_DIR", tmp_path / "inbox")
    assert asyncio.run(schedule.deliver_notice(path)) == (1 if route == "no Manager" else 0)
    if route == "no Manager":
        assert calls == [] and schedule.pending(path)
    else:
        assert len(calls) == 1 and not schedule.pending(path)
        sid, message = calls[0]
        assert sid == ("ses_inbox" if route == "inbox" else manager)
        assert "Workflowy size writes:" in message and "Sentinel tripwire" not in message
        assert size.read_json(path)["text"] in message and len(message) > oc_steer.MANAGER_CAP
        assert asyncio.run(schedule.deliver_notice(path)) == 0 and len(calls) == 1


def test_uncertain_dispatch_stays_pending_but_is_never_blindly_resent(tmp_path, monkeypatch):
    path = size.retain_notice(tmp_path, NOW.date().isoformat(), "Size grew.", tmp_path / "report.json")
    size.write_json(path.with_suffix(".dispatched"), {"conversation": "ses_primary", "message_id": "msg_uncertain"})
    monkeypatch.setattr(oc_managers, "manager_state", lambda **kw: pytest.fail("possibly sent notice was retried"))
    assert asyncio.run(schedule.deliver_notice(path)) == 1 and schedule.pending(path)


def test_dry_run_writes_only_the_named_report_not_live_state(runtime, tmp_path, capsys):
    runtime.publish(records(node(4, 400_000)))
    output = tmp_path / "dry-report.json"
    assert size.main(["--runtime", str(runtime.folder), "--output", str(output)]) == 0
    assert output.is_file() and not size.state_dir().exists()
    text = capsys.readouterr().out
    assert "Workflowy:" in text and "Largest programs" in text and "Largest nodes" in text
    assert len(size.read_json(output)["largest_nodes"]) == 3

    assert size.main(["--runtime", str(runtime.folder), "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["largest_nodes"]) == 3


def test_dry_run_text_caps_programs_and_manager_sessions_with_all():
    nodes = [node(i, 1000, name=f"[ap:P{i:05d}] Program {i} #prog-root") for i in range(1, 20)]
    current = measured(nodes)
    current["manager_sessions"] = [
        {"id": f"ms{i}", "handle": f"ms{i:06d}", "title": f"Manager-Session-{300 + i}",
         "bytes": (i + 1) * 1_000_000, "newest_session": 300 + i} for i in range(8)
    ]
    report = size.first_report(current)
    out = size.dry_run_text(current, report)
    assert "+4 more programs · --all" in out
    assert "+3 more Manager Session blocks · --all" in out
    assert "Manager-Session-307" in out and "Manager-Session-300" not in out

    all_out = size.dry_run_text(current, report, show_all=True)
    assert "+4 more programs" not in all_out and "Manager-Session-300" in all_out


def relay_root(tmp_path, *, problem, listed=False, sealed="open", total=7, series="SERIES1"):
    """The actual oc_relay.retained_artifacts JSON row at base 4129f1cf."""
    return {"series": f"[ap:{series}]", "program": "[ap:PROG01]", "root": str(tmp_path / series),
            "bytes": total, "sealed": sealed, "listed": listed, "problem": problem}


def fake_relay_report(monkeypatch, payload, *, code=0):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=code, stdout=json.dumps(payload), stderr="")
    monkeypatch.setattr(size.subprocess, "run", run)
    return calls


def test_nightly_adds_named_relay_roots_from_real_report_shape(tmp_path, monkeypatch):
    rows = [
        relay_root(tmp_path, problem="root not listed on the program's Development artifacts list", total=1),
        relay_root(tmp_path, problem="root outlived the program's seal", listed=True, sealed="sealed",
                   total=0, series="SERIES2"),
        relay_root(tmp_path, problem="", listed=True, total=99_000_000, series="HEALTHY"),
    ]
    # Exit 1 is the report's ordinary result when it finds a root problem.
    calls = fake_relay_report(monkeypatch, {"roots": rows, "errors": []}, code=1)
    monkeypatch.setattr(size, "measure", lambda *a: measured(records()))
    folder, notices, delivered = tmp_path / "state", tmp_path / "schedule", []
    assert size.run_nightly(folder, notices, NOW, deliver=delivered.append) == 0
    assert len(calls) == 1, "The nightly pass must call the relay artifact report once."
    command, options = calls[0]
    assert command == ["/bin/bash", str(size.LAUNCHER), "relay", "artifacts", "--json"]
    assert options["timeout"] > 0 and options["capture_output"] is True
    assert len(delivered) == 1
    notice = size.read_json(delivered[0])
    text = notice["text"]
    assert notice["kind"] == "workflowy_size"
    for row in rows[:2]:
        assert row["root"] in text and row["program"] in text and row["problem"] in text
        assert f"{row['bytes']:,} bytes" in text
    assert rows[2]["root"] not in text and "report failed" not in text
    report = size.read_json(folder / "reports" / "2026-12-03.json")
    assert report["baseline"] and report["alerts"] == []  # The size baseline remains silent.
    assert size.NODE_STEP == 102_400 and size.DOCUMENT_STEP == 2_000_000 and size.PROGRAM_STEP == 1_000_000


@pytest.mark.parametrize("healthy_root", [False, True])
def test_nightly_relay_report_with_no_findings_stays_quiet(tmp_path, monkeypatch, healthy_root):
    rows = [relay_root(tmp_path, problem="", listed=True)] if healthy_root else []
    calls = fake_relay_report(monkeypatch, {"roots": rows, "errors": []})
    monkeypatch.setattr(size, "measure", lambda *a: measured(records()))
    delivered = []
    assert size.run_nightly(tmp_path / "state", tmp_path / "schedule", NOW, deliver=delivered.append) == 0
    assert len(calls) == 1, "An empty or healthy report must still be checked each night."
    assert delivered == [] and not (tmp_path / "schedule/notices").exists()
    assert size.read_json(tmp_path / "state/status.json")["text_bytes"] == measured(records())["text_bytes"]


@pytest.mark.parametrize("failure_kind", ["exit", "invalid JSON", "wrong shape", "timeout", "launch"])
def test_relay_report_failure_adds_one_line_without_failing_the_size_run(tmp_path, monkeypatch, failure_kind):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if failure_kind == "timeout":
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        if failure_kind == "launch":
            raise OSError("Synthetic relay launcher unavailable\nThe size pass must continue.")
        stdout = "not JSON" if failure_kind == "invalid JSON" else '{"roots":{},"errors":[]}'
        return SimpleNamespace(returncode=7 if failure_kind == "exit" else 0, stdout=stdout, stderr="fixture error")
    monkeypatch.setattr(size.subprocess, "run", run)
    monkeypatch.setattr(size, "measure", lambda *a: measured(records()))
    folder, notices, delivered = tmp_path / "state", tmp_path / "schedule", []
    assert size.run_nightly(folder, notices, NOW, deliver=delivered.append) == 0
    assert len(calls) == 1, "A failed relay report must be attempted once, not retried."
    assert len(delivered) == 1
    text = size.read_json(delivered[0])["text"]
    assert sum(line.startswith("Relay artifact report failed:") for line in text.splitlines()) == 1
    assert (folder / "state.json.gz").is_file()
    status = size.read_json(folder / "status.json")
    assert "error" not in status and status["text_bytes"] == measured(records())["text_bytes"]


def test_relay_findings_share_one_notice_with_size_growth_and_keep_unknown_facts(tmp_path, monkeypatch):
    monkeypatch.setattr(size, "measure", lambda *a: measured(records()))
    folder, notices = tmp_path / "state", tmp_path / "schedule"
    size.run_nightly(folder, notices, NOW)
    unknown = relay_root(tmp_path, problem="program seal status unknown: Fixture read unavailable",
                         listed=None, sealed="unknown", total=None)
    calls = fake_relay_report(monkeypatch, {"roots": [unknown], "errors": ["Fixture state could not be read."]}, code=1)
    monkeypatch.setattr(size, "measure", lambda *a: measured(records(node(4, 400_000)), day=1))
    delivered = []
    assert size.run_nightly(folder, notices, NOW + timedelta(days=1), deliver=delivered.append) == 0
    assert len(calls) == len(delivered) == 1
    text = size.read_json(delivered[0])["text"]
    assert "new node:" in text and unknown["root"] in text and unknown["problem"] in text
    assert "Fixture state could not be read." in text
    assert "None bytes" not in text and "report failed" not in text


def test_relay_findings_survive_a_separate_size_measurement_failure(tmp_path, monkeypatch):
    row = relay_root(tmp_path, problem="root not listed on the program's Development artifacts list")
    calls = fake_relay_report(monkeypatch, {"roots": [row], "errors": []}, code=1)

    def failed(*a):
        raise ValueError("Synthetic cache read failed")
    monkeypatch.setattr(size, "measure", failed)
    delivered = []
    assert size.run_nightly(tmp_path / "state", tmp_path / "schedule", NOW, deliver=delivered.append) == 0
    assert len(calls) == len(delivered) == 1
    text = size.read_json(delivered[0])["text"]
    assert "Synthetic cache read failed" in text and row["root"] in text and row["problem"] in text
