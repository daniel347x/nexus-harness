"""Unit 7 checkpoint 7c+7d tests for U7-P5 / U7-P14 oc_archive_daily and systemd units."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
from typing import Any

import pytest

from engine import identity
from engine.mark import schema as mark_schema
from engine.operations import schema as operations_schema
from engine.operations.store import record_program_archive, set_archive_target
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused, schema as state_schema
from engine.store import Store
import oc_archive_cut as C
import oc_archive_daily as D
import oc_census as census
import oc_export
import oc_freeze


def run(coro):
    return asyncio.run(coro)


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.running_sessions/program read purges.
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    operations_schema.ensure(store)
    return store


def _attest_unit_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit_name: str) -> None:
    """Point kernel cgroup/ns paths at tmp_path fixtures while keeping real config/field_ownership.toml."""
    ns_link = tmp_path / f"ns_{unit_name}"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(identity.INIT_CGROUP_NS)
    cg_file = tmp_path / f"cg_{unit_name}"
    cg_file.write_text(f"0::/system.slice/{unit_name}\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg_file)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)


def _write_archive_config(tmp_path: Path, body: str, name: str = "archive.toml") -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def _seed_program(
    store: Store,
    pid: str,
    *,
    kind: str | None = "full",
    title: str = "Prog",
    lifecycle: str = "open",
    sealed_at: float | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, ?, ?, 100.0, 'ses_init', NULL,
                NULL, NULL, NULL, NULL, NULL, NULL,
                ?, ?, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, kind, title, lifecycle, sealed_at),
        )


def _seed_open_session(
    store: Store,
    sid: str,
    *,
    engine: str,
    program: str,
    socket: str | None,
) -> None:
    with store.write("state") as tx:
        # [ap:40QKKD] rev 5 §2.1: live_state='running' replaces retired close_requested_at IS NULL.
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, live_state,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, ?, ?, ?, NULL, 'worker',
                'm', NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, 0, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, 'running',
                NULL, 'program', NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid, engine, program, socket),
        )


class FakeWF:
    def __init__(self, handlers: dict[tuple[str, str], Any]) -> None:
        self.handlers = handlers
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        spec = self.handlers.get((family, verb))
        if callable(spec):
            spec = spec(params)
        return json.dumps(spec if spec is not None else {"success": True})


class FakeMail:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send(self, **kwargs):
        self.sent.append(dict(kwargs))
        return {"id": len(self.sent), "key": kwargs["key"]}, True


class ReceiptRoom:
    """Isolated Room inputs for the real daily writer and census reader."""

    def __init__(self, programs):
        self.rows = programs
        self.kept = set()

    def programs(self, **kwargs):
        return {"ok": True, "items": [dict(row) for row in self.rows],
                "has_more": False, "next_cursor": None}

    def marks(self, **kwargs):
        return {"ok": True, "items": [{"subject": f"program:{p}"} for p in self.kept],
                "has_more": False, "next_cursor": None}

    def running_sessions(self, **kwargs):
        return {"ok": True, "items": [], "has_more": False, "next_cursor": None}

    def archive_target(self, program):
        return {"ok": True, "data": {"dock": "u-archive"}}


def _receipt_workflowy(program, state):
    def freeze_status(params):
        if state.get("failed"):
            return {"success": False, "error": {"message": "Fixture register unavailable"}}
        handle = params["handle"]
        roots = state.get("roots", [])
        return {
            "success": True,
            "register": {"readable": state.get("readable", True)},
            "release": state.get("release"),
            "enclosing_frozen_roots": [handle] if handle in {r["root"] for r in roots} else [],
            "frozen_roots": [dict(r) for r in roots if handle in (program, r["root"])],
            "registered_without_mark": ["u-anomaly"] if state.get("mismatch") else [],
            "pins": [{"node": "u-pin"}] if state.get("pin") and handle != "u-free" else [],
        }

    def ancestors(params):
        handle = params["node_handle"]
        chain = ["u-root", "u-program"]
        if handle == "u-pin":
            chain.append("u-held")
        return {"success": True, "rows": [{"id": uid} for uid in [*chain, handle]]}

    return FakeWF({
        ("system", "cache.refresh"): {"success": True, "deduplicated": False},
        ("node", "freeze.status"): freeze_status,
        ("node", "freeze.verify"): lambda p: {
            "success": True,
            "results": [{"root": rid, "answer": "equal"} for rid in p["handles"]],
        },
        ("node", "ancestors"): ancestors,
        ("node", "scry"): {
            "success": True,
            "root": {"id": "u-archive", "name": "Earlier record", "note": "", "parent_id": "u-root"},
        },
    })


def _run_receipt(tmp_path, room, wf, clock, *, apply=True, keep=30, cut_fn=None, sealed_fn=None):
    async def no_live_cut(wf_, program, pages, **kwargs):
        return {"dock": "u-archive", "moved": []}

    async def no_live_export(wf_, dock, **kwargs):
        return {"outcome": "archived", "dock": dock}

    async def held_sealed(wf_, program, **kwargs):
        raise D.sealed.SealedArchiveRefused(
            "cache_refresh_deduplicated", "Fixture refresh was not confirmed",
        )

    return run(D.run_daily(
        wf, apply=apply, room=room, mail=FakeMail(),
        ledger=tmp_path / "cuts.jsonl", daily_dir=tmp_path / "daily",
        keep_reports=keep, now_fn=lambda: clock[0],
        cut_fn=cut_fn or no_live_cut, export_cut_fn=no_live_export,
        export_sealed_fn=sealed_fn or held_sealed,
        clean_dev_fn=lambda *args, **kwargs: {"ok": True},
        attested_actor="job:oc-archive-daily" if apply else None,
    ))


def _receipt_census(tmp_path, room, now, *, previous=None):
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps({
        "programs": [{"handle": row["id"], "id": row["id"], "title": "Receipt fixture",
                      "bytes": 4_000_001} for row in room.rows],
        "manager_sessions": [],
    }), encoding="utf-8")
    status_path = tmp_path / "status.json"
    status_path.write_text(json.dumps({"report": str(inventory)}), encoding="utf-8")
    config = census.load_table()
    lines = []
    for original in config["lines"]:
        if original["id"] in {"workflowy:finished", "workflowy:held"}:
            line = {**original, "source": {**original["source"], "path": str(status_path),
                                          "daily_path": str(tmp_path / "daily")}}
            lines.append(line)
    config = {**config, "roots": [], "lines": lines}
    measured = census.measure(config, home=tmp_path, now=now, room=room)
    assert measured["source_errors"] == {}
    return census.judge(config, measured, now=now, previous=previous)


def test_daily_receipt_roundtrip_release_partial_hold_preview_and_retention(tmp_path):
    program = "[ap:RCPT01]"
    room = ReceiptRoom([{"id": program, "kind": "full", "lifecycle": "open", "stance": "done"}])
    state = {"roots": [], "release": None}
    wf = _receipt_workflowy(program, state)
    clock = [1_800_000_000.0]
    initial = _run_receipt(tmp_path, room, wf, clock)
    assert initial["cuts"][0]["register_readable"] is True
    assert initial["cuts"][0]["release"] is None

    async def partial_cut(wf_, prog, pages, **kwargs):
        assert pages == ["u-free"]
        clock[0] += 11  # Later work must not move the first holding act's timestamp.
        return {"dock": "u-archive", "moved": list(pages)}

    clock[0] += 60
    first_start = clock[0]
    state["roots"] = [{"root": "u-held", "contested": True}, {"root": "u-free"}]
    first = _run_receipt(tmp_path, room, wf, clock, cut_fn=partial_cut)
    cut = first["cuts"][0]
    assert cut["outcome"] == "archived" and cut["moved_roots"] == ["u-free"]
    assert cut["held_roots"][0]["reason"] == "contested_freeze"
    assert census.epoch(cut["first_held"]) == first_start
    first_path = Path(first["report_path"])

    clock[0] = first_start + 100
    state["roots"] = []
    state["release"] = {"at": census.stamp(clock[0])}
    preview = _run_receipt(tmp_path, room, wf, clock, apply=False)
    assert preview["apply"] is False
    selected = census._latest_archive_daily_receipt(tmp_path / "daily")
    assert selected["started"] == first["started"], "A preview is not an applied predecessor"

    clock[0] = first_start + 4 * 86400
    state.update(roots=[{"root": "u-held"}, {"root": "u-free"}], pin=True, release=None)
    continued = _run_receipt(tmp_path, room, wf, clock, keep=1, cut_fn=partial_cut)
    assert continued["cuts"][0]["first_held"] == cut["first_held"]
    assert continued["cuts"][0]["held_roots"][0]["reason"] == "pin"
    assert not first_path.exists(), "Continuity must not depend on retaining the first report"
    alarms = _receipt_census(tmp_path, room, clock[0])
    assert {item["key"][0] for item in alarms["items"]} == {"workflowy:finished", "workflowy:held"}

    clock[0] += 60
    state.update(roots=[], pin=False, release={"at": census.stamp(clock[0])})
    cleared = _run_receipt(tmp_path, room, wf, clock)
    assert cleared["cuts"][0]["release"] == state["release"]
    healthy = _receipt_census(tmp_path, room, clock[0], previous=alarms)
    assert healthy["items"] == [] and len(healthy["cleared"]) == 2

    clock[0] += 60
    new_start = clock[0]
    state.update(roots=[{"root": "u-held", "contested": True}], release=None)
    restarted = _run_receipt(tmp_path, room, wf, clock)
    assert census.epoch(restarted["cuts"][0]["first_held"]) == new_start


def test_daily_receipt_sealed_keep_not_due_then_old_hold_raises_real_alarm(tmp_path):
    program = "[ap:RCPT02]"
    start = 1_800_000_000.0
    room = ReceiptRoom([{"id": program, "kind": "full", "lifecycle": "sealed",
                         "stance": "done", "sealed_at": start}])
    room.kept.add(program)
    clock = [start + 10]
    kept = _run_receipt(tmp_path, room, FakeWF({}), clock)
    assert kept["sealed"] == [{"program": program, "outcome": "skipped", "reason": "keep"}]
    room.kept.clear()
    clock[0] += 60
    young = _run_receipt(tmp_path, room, FakeWF({}), clock)
    assert young["sealed"] == [{"program": program, "outcome": "skipped", "reason": "not_due"}]

    clock[0] = start + 86401
    first_start = clock[0]
    first = _run_receipt(tmp_path, room, FakeWF({}), clock)
    held = first["sealed"][0]
    assert held["outcome"] == "held" and held["reason"] == "cache_refresh_deduplicated"
    assert census.epoch(held["first_held"]) == first_start
    clock[0] = first_start + 3 * 86400 + 1
    continued = _run_receipt(tmp_path, room, FakeWF({}), clock, keep=1)
    assert continued["sealed"][0]["first_held"] == held["first_held"]
    assert "hold_clock_initialized" not in continued
    alarms = _receipt_census(tmp_path, room, clock[0])
    assert {item["key"][0] for item in alarms["items"]} == {"workflowy:held"}


def test_daily_receipt_read_failure_publishes_sticky_null_until_real_clear(tmp_path, monkeypatch):
    program = "[ap:RCPT03]"
    room = ReceiptRoom([{"id": program, "kind": "full", "lifecycle": "open", "stance": "done"}])
    state = {"roots": [], "release": None}
    wf = _receipt_workflowy(program, state)
    clock = [1_800_000_000.0]
    _run_receipt(tmp_path, room, wf, clock)
    clock[0] += 60
    state["roots"] = [{"root": "u-held", "contested": True}]
    _run_receipt(tmp_path, room, wf, clock)
    clock[0] += 4 * 86400
    old = _run_receipt(tmp_path, room, wf, clock)
    alarms = _receipt_census(tmp_path, room, clock[0])
    old_path = Path(old["report_path"])
    real_open = Path.open

    def denied(path, *args, **kwargs):
        if path == old_path:
            raise PermissionError("Fixture applied receipt is unreadable")
        return real_open(path, *args, **kwargs)

    clock[0] += 60
    with monkeypatch.context() as changes:
        changes.setattr(Path, "open", denied)
        with pytest.raises(census.SourceError, match="json_unreadable"):
            census._latest_archive_daily_receipt(tmp_path / "daily")
        failed = _run_receipt(tmp_path, room, wf, clock)
    assert failed["continuity_error"]
    assert failed["cuts"][0]["first_held"] is None
    clock[0] += 60
    next_day = _run_receipt(tmp_path, room, wf, clock)
    assert "first_held" in next_day["cuts"][0]
    assert next_day["cuts"][0]["first_held"] is None
    unknown = _receipt_census(tmp_path, room, clock[0], previous=alarms)
    assert next(line for line in unknown["lines"] if line["id"] == "workflowy:held")["judgment"] == "unknown"
    assert ["workflowy:held", unknown["revision"], "over_line"] not in unknown["cleared"]
    assert any(item["key"][0] == "workflowy:held" for item in unknown["items"])

    clock[0] += 60
    state["roots"] = []
    _run_receipt(tmp_path, room, wf, clock)
    healthy = _receipt_census(tmp_path, room, clock[0], previous=unknown)
    assert not any(item["key"][0] == "workflowy:held" for item in healthy["items"])
    clock[0] += 60
    state["roots"] = [{"root": "u-held", "contested": True}]
    fresh = _run_receipt(tmp_path, room, wf, clock)
    assert census.epoch(fresh["cuts"][0]["first_held"]) == clock[0]


@pytest.mark.parametrize("case", ["no_roots", "mismatch", "failed", "unreadable", "room_failure"])
def test_daily_receipt_release_is_observed_before_early_returns(tmp_path, case):
    program = "[ap:RCPT04]"
    room = ReceiptRoom([{"id": program, "kind": "full", "lifecycle": "open", "stance": "done"}])
    clock = [1_800_000_000.0]
    state = {"roots": [], "release": None if case == "no_roots" else {"at": "2026-12-01T00:00:00Z"}}
    if case in {"failed", "unreadable", "room_failure"}:
        known = _run_receipt(tmp_path, room, _receipt_workflowy(program, state), clock)
        assert known["cuts"][0]["release"] == state["release"]
        clock[0] += 60
    if case == "room_failure":
        room.running_sessions = lambda **kwargs: {
            "ok": False, "error": {"code": "room_unavailable", "message": "Fixture Room unavailable"},
        }
    state.update(mismatch=case == "mismatch", failed=case == "failed", readable=case != "unreadable")
    report = _run_receipt(tmp_path, room, _receipt_workflowy(program, state), clock)
    observed = case in {"no_roots", "mismatch"}
    assert report["cuts"][0]["register_readable"] is observed
    receipt = census._latest_archive_daily_receipt(tmp_path / "daily")
    releases = census._receipt_releases(receipt)
    if observed:
        assert report["cuts"][0]["release"] == state["release"]
        assert releases[program] is (case == "mismatch")
    else:
        assert program not in releases


@pytest.mark.parametrize("record", ["absent", "legacy", "null", "timestamp"])
def test_daily_receipt_first_recording_reads_only_the_existing_clock_slot(tmp_path, record):
    program = "[ap:RCPT05]"
    room = ReceiptRoom([{"id": program, "kind": "full", "lifecycle": "open", "stance": "done"}])
    clock = [1_800_000_000.0]
    older_start = census.stamp(clock[0] - 4 * 86400)
    if record != "absent":
        old_row = {"program": program, "outcome": "held",
                   "held_roots": [{"root": "u-held", "reason": "contested_freeze"}]}
        if record != "legacy":
            old_row["first_held"] = None if record == "null" else older_start
        old = {"schema": "archive-daily-receipt/2", "apply": True,
               "started": census.stamp(clock[0] - 60), "finished": census.stamp(clock[0] - 60),
               "cuts": [old_row], "sealed": []}
        D.write_daily_report(
            datetime.fromtimestamp(clock[0] - 60, tz=timezone.utc),
            old, folder=tmp_path / "daily",
        )
    state = {"roots": [{"root": "u-held", "contested": True}], "release": None}
    report = _run_receipt(tmp_path, room, _receipt_workflowy(program, state), clock)
    row = report["cuts"][0]
    assert "first_held" in row
    if record in {"absent", "null"}:
        assert row["first_held"] is None
    elif record == "legacy":
        assert census.epoch(row["first_held"]) == clock[0]
    else:
        assert row["first_held"] == older_start


def test_dry_run_default_and_apply_runs_cut_then_due_sealed_then_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _attest_unit_in_tmp(tmp_path, monkeypatch, "oc-archive-daily.service")
    store = _open_store(tmp_path)
    try:
        now = 1_800_000_000.0
        _seed_program(store, "[ap:OPEN01]", title="OpenProg", lifecycle="open")
        _seed_program(store, "[ap:SEAL01]", kind="quick", title="DueSealed", lifecycle="sealed", sealed_at=now - 3 * 86400)
        _seed_program(store, "[ap:YONG01]", kind="quick", title="TooYoung", lifecycle="sealed", sealed_at=now - 100.0)
        room = Room.over(store)

        wf = FakeWF({
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": "u-frz-1"}],
            },
            ("node", "ancestors"): lambda p: {
                "success": True,
                "rows": [{"id": "u-prog-open"}, {"id": p["node_handle"]}],
            },
            ("node", "freeze.verify"): {"success": True, "results": [{"root": "u-frz-1", "answer": "equal"}]},
            ("node", "scry"): {
                "success": True,
                "root": {"id": "u-prog-open", "name": "[ap:OPEN01] OpenProg", "note": "", "parent_id": "u-ms"},
            },
        })

        steps: list[str] = []

        async def fake_cut(wf_, prog, pages, **kwargs):
            steps.append(f"cut:{prog}")
            return {"dock": "u-cut-dock", "moved": list(pages)}

        async def fake_export_cut(wf_, dock, **kwargs):
            steps.append(f"export_cut:{dock}")
            return {"outcome": "archived", "dock": dock}

        async def fake_export_sealed(wf_, prog, *, apply=False, **kwargs):
            steps.append(f"sealed:{prog}:apply={apply}")
            return {"program": prog, "outcome": "archived" if apply else "would_archive", "file": "sealed.json"}

        def fake_clean(prog, *, apply=False):
            steps.append(f"clean:{prog}:apply={apply}")
            return {
                "ok": True,
                "mode": "program",
                "program": prog,
                "apply": apply,
                "removed": [] if not apply else [{"root_path": "/tmp/sc-1", "kind": "scratch"}],
                "would_remove": [{"root_path": "/tmp/sc-1", "kind": "scratch"}] if not apply else [],
                "held": [],
                "held_by_reason": {},
            }

        mail = FakeMail()
        ledger = tmp_path / "cuts.jsonl"
        daily_dir = tmp_path / "daily"
        archive_cfg = _write_archive_config(
            tmp_path,
            "[archive_sealed_after_days]\nfull = 7\nquick = 2\n",
        )

        # Dry run default: executes zero cut/export mutations and sends zero Mail!
        dry = run(D.run_daily(
            wf,
            apply=False,
            room=room,
            mail=mail,
            ledger=ledger,
            daily_dir=daily_dir,
            archive_config=archive_cfg,
            now_fn=lambda: now,
            cut_fn=fake_cut,
            export_cut_fn=fake_export_cut,
            export_sealed_fn=fake_export_sealed,
            clean_dev_fn=fake_clean,
        ))
        assert dry["apply"] is False
        assert dry["cuts"][0]["outcome"] == "would_cut"
        assert [s["program"] for s in dry["sealed"]] == ["[ap:SEAL01]", "[ap:YONG01]"]
        assert dry["sealed"][1] == {
            "program": "[ap:YONG01]", "outcome": "skipped", "reason": "not_due",
        }
        assert dry["dev_clean"][0]["status"] == "would_clean"
        assert dry["dev_clean"][0]["result"]["would_remove"][0]["root_path"] == "/tmp/sc-1"
        assert mail.sent == []

        # Apply mode: runs cut -> export_cut -> due sealed -> clean -> Mail.send receipt.
        steps.clear()
        applied = run(D.run_daily(
            wf,
            apply=True,
            room=room,
            mail=mail,
            ledger=ledger,
            daily_dir=daily_dir,
            archive_config=archive_cfg,
            now_fn=lambda: now + 10.0,
            cut_fn=fake_cut,
            export_cut_fn=fake_export_cut,
            export_sealed_fn=fake_export_sealed,
            clean_dev_fn=fake_clean,
            attested_actor="job:oc-archive-daily",
        ))
        assert applied["apply"] is True
        assert applied["dev_clean"][0]["status"] == "cleaned"
        assert steps == [
            "cut:[ap:OPEN01]",
            "export_cut:u-cut-dock",
            "sealed:[ap:SEAL01]:apply=True",
            "clean:[ap:SEAL01]:apply=True",
        ]
        assert len(mail.sent) == 1
        assert mail.sent[0]["to"] == "role:inbox"
        assert mail.sent[0]["act"] == "notice"
        assert mail.sent[0]["attested_actor"] is True
        assert mail.sent[0]["key"].startswith("archive-daily:")
        assert room.archive_target("[ap:OPEN01]")["data"]["dock"] == "u-cut-dock"
    finally:
        store.close()


def test_dev_clean_failures_propagate_loudly(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        now = 1_800_000_000.0
        _seed_program(
            store,
            "[ap:SEAL03]",
            kind="quick",
            lifecycle="sealed",
            sealed_at=now - 3 * 86400,
        )
        error = RuntimeError("dev_artifacts clean failure must propagate loudly")
        error.code = "room_unavailable"  # type: ignore[attr-defined]

        async def fake_export_sealed(wf, prog, **kwargs):
            return {"program": prog, "outcome": "archived"}

        def fake_clean(prog, **kwargs):
            raise error

        mail = FakeMail()
        archive_cfg = _write_archive_config(
            tmp_path,
            "[archive_sealed_after_days]\nquick = 2\n",
        )
        with pytest.raises(RuntimeError) as raised:
            run(D.run_daily(
                FakeWF({}),
                apply=True,
                room=Room.over(store),
                mail=mail,
                ledger=tmp_path / "cuts.jsonl",
                daily_dir=tmp_path / "daily",
                archive_config=archive_cfg,
                now_fn=lambda: now,
                export_sealed_fn=fake_export_sealed,
                clean_dev_fn=fake_clean,
                attested_actor="job:oc-archive-daily",
            ))
        assert raised.value is error
        assert mail.sent == []
    finally:
        store.close()


def test_receipt_names_each_held_root_with_its_open_session_and_judges_nothing(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:OPEN02]", title="OpenCodeProg", lifecycle="open")
        # OpenCode session has process == "not known" in Room.running_sessions -> MUST still hold!
        _seed_open_session(
            store,
            "ses_oc_live_1",
            engine="opencode",
            program="[ap:OPEN02]",
            socket="[ap:SOCK01]",
        )
        room = Room.over(store)

        wf = FakeWF({
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": "u-frz-held"}],
            },
            ("node", "ancestors"): lambda p: {
                "success": True,
                "rows": (
                    [{"id": "u-prog"}, {"id": "u-frz-held"}, {"id": "u-sock-1"}]
                    if p["node_handle"] == "[ap:SOCK01]"
                    else [{"id": "u-prog"}, {"id": "u-frz-held"}]
                ),
            },
        })
        mail = FakeMail()
        res = run(D.run_daily(
            wf,
            apply=True,
            room=room,
            mail=mail,
            ledger=tmp_path / "cuts.jsonl",
            daily_dir=tmp_path / "daily",
            now_fn=lambda: 1_800_000_100.0,
            attested_actor="job:oc-archive-daily",
        ))
        assert res["cuts"][0]["outcome"] == "held"
        held = res["cuts"][0]["held_roots"]
        assert len(held) == 1
        assert held[0]["root"] == "u-frz-held"
        assert held[0]["reason"] == "open_session"
        assert held[0]["session_id"] == "ses_oc_live_1"
        assert held[0]["socket"] == "[ap:SOCK01]"
        assert held[0]["process"] == "not known"

        body = mail.sent[0]["body"]
        assert "u-frz-held" in body
        assert "ses_oc_live_1" in body
        assert "[ap:SOCK01]" in body
        assert "not known" in body
        assert "stuck" not in body.lower()
    finally:
        store.close()


def _daily_program_seat_case(
    tmp_path: Path,
    sessions: list[dict[str, Any]],
    *,
    roots: tuple[str, ...] = ("u-frozen-a",),
    socket_chains: dict[str, list[str]] | None = None,
    cut_fn=None,
) -> tuple[dict[str, Any], list[list[str]], FakeWF, list[dict[str, Any]]]:
    """Exercise the daily consumer with real Room facts and the pre-deployment status shape."""
    program = "[ap:PROG01]"
    store = _open_store(tmp_path)
    try:
        _seed_program(store, program, title="Running program")
        for sess in sessions:
            _seed_open_session(
                store, sess["id"], engine="opencode", program=program, socket=sess.get("socket"),
            )
            with store.write("state") as tx:
                tx.execute(
                    'UPDATE sessions SET seat = ?, holds_seat = ?, role = ?, row = ? WHERE id = ?',
                    (sess.get("seat"), int(sess.get("holds_seat", False)),
                     sess.get("role", "worker"), sess.get("row"), sess["id"]),
                )
        with store.write("operations") as tx:
            tx.execute(
                "INSERT INTO archive_targets (program, dock, set_by, set_at) VALUES (?, ?, ?, ?)",
                (program, "u-archive", "job:oc-archive-daily", 100.0),
            )
        room = Room.over(store)
        # [ap:40QKKD] rev 5 §2.2: Room.running_sessions replaces deleted Room.open_sessions.
        open_reply = room.running_sessions(program=program, live=False)
        assert open_reply["ok"] is True
        open_items = open_reply["items"]
        chains = {rid: ["u-root", "u-program", rid] for rid in roots}
        chains.update(socket_chains or {})

        def freeze_status(params):
            handle = params["handle"]
            return {
                "success": True,
                "register": {"readable": True},
                # Live NEXUS before lane A includes a standalone frozen root itself.
                "enclosing_frozen_roots": [handle] if handle in roots else [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": rid} for rid in roots if handle in (program, rid)],
            }

        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "freeze.status"): freeze_status,
            ("node", "freeze.verify"): lambda p: {
                "success": True,
                "results": [{"root": rid, "answer": "equal"} for rid in p["handles"]],
            },
            ("node", "ancestors"): lambda p: {
                "success": True, "rows": [{"id": uid} for uid in chains[p["node_handle"]]],
            },
            ("node", "scry"): {
                "success": True,
                "root": {"id": "u-archive", "name": "Earlier record", "note": "", "parent_id": "u-root"},
            },
        })
        cut_calls: list[list[str]] = []

        async def recording_cut(wf_, prog, pages, **kwargs):
            assert prog == program
            assert kwargs["target"] == "u-archive"
            cut_calls.append(list(pages))
            # This proves admission to the cut, not freeze validation or any live move.
            return {"dock": "u-archive", "moved": []}

        report = run(D.run_daily(
            wf, apply=True, room=room, store=store, mail=FakeMail(),
            ledger=tmp_path / "cuts.jsonl", daily_dir=tmp_path / "daily",
            now_fn=lambda: 1_800_000_100.0, cut_fn=cut_fn or recording_cut,
            attested_actor="job:oc-archive-daily",
        ))
        return report, cut_calls, wf, open_items
    finally:
        store.close()


def _program_seat_holder(**changes) -> dict[str, Any]:
    return {
        "id": "ses_a_conductor", "seat": "program:[ap:PROG01]", "holds_seat": True,
        "socket": None, "role": "conductor", "row": "CONDUCTOR", **changes,
    }


@pytest.mark.parametrize(
    "changes",
    [{}, {"socket": ""}, {"socket": " \t"}, {"role": "worker", "row": "WORKER"}],
)
def test_daily_program_seat_holder_without_socket_does_not_hold_p4(tmp_path: Path, changes) -> None:
    report, calls, wf, items = _daily_program_seat_case(tmp_path, [_program_seat_holder(**changes)])
    assert items[0]["seat"] == "program:[ap:PROG01]" and items[0]["holds_seat"] is True
    assert items[0]["role"] == changes.get("role", "conductor")
    assert items[0]["row"] == changes.get("row", "CONDUCTOR")
    row = report["cuts"][0]
    assert row["eligible_roots"] == ["u-frozen-a"]
    assert row["held_roots"] == []
    assert calls == [["u-frozen-a"]]
    assert not any(verb == "move" for _, verb, _ in wf.calls)


@pytest.mark.parametrize("socket_above_root", [False, True])
def test_daily_writer_overlap_still_holds_after_program_seat_exemption_p5(
    tmp_path: Path, socket_above_root: bool,
) -> None:
    socket = "u-program" if socket_above_root else "u-writer-socket"
    chain = ["u-root", "u-program"] if socket_above_root else [
        "u-root", "u-program", "u-frozen-a", socket,
    ]
    report, calls, _, _ = _daily_program_seat_case(
        tmp_path,
        [_program_seat_holder(), {"id": "ses_z_writer", "socket": socket}],
        socket_chains={socket: chain},
    )
    row = report["cuts"][0]
    assert row["eligible_roots"] == [] and calls == []
    assert row["held_roots"] == [{
        "root": "u-frozen-a", "reason": "open_session",
        "session_id": "ses_z_writer", "socket": socket, "process": "not known",
    }]


@pytest.mark.parametrize(
    "changes",
    [{"holds_seat": False}, {"seat": None}, {"seat": "program:[ap:OTHER]"}],
)
def test_daily_other_socketless_session_holds_every_outer_root_p6(tmp_path: Path, changes) -> None:
    report, calls, _, _ = _daily_program_seat_case(
        tmp_path, [_program_seat_holder(**changes)], roots=("u-frozen-a", "u-frozen-b"),
    )
    row = report["cuts"][0]
    assert row["eligible_roots"] == [] and calls == []
    assert [item["root"] for item in row["held_roots"]] == ["u-frozen-a", "u-frozen-b"]
    assert all(
        item["reason"] == "open_session"
        and item["detail"] == "open session has no recorded socket"
        for item in row["held_roots"]
    )


def test_daily_nonoverlapping_unknown_process_writer_does_not_hold_p7(tmp_path: Path) -> None:
    report, calls, _, items = _daily_program_seat_case(
        tmp_path,
        [_program_seat_holder(), {"id": "ses_z_writer", "socket": "u-other-socket"}],
        socket_chains={"u-other-socket": ["u-root", "u-program", "u-other-socket"]},
    )
    assert next(item for item in items if item["id"] == "ses_z_writer")["process"] == "not known"
    row = report["cuts"][0]
    assert row["eligible_roots"] == ["u-frozen-a"] and row["held_roots"] == []
    assert calls == [["u-frozen-a"]]


def test_daily_program_seat_holder_recorded_socket_with_unreadable_ancestry_still_holds(tmp_path: Path) -> None:
    report, calls, _, _ = _daily_program_seat_case(
        tmp_path, [_program_seat_holder(socket="u-unreadable")],
    )
    row = report["cuts"][0]
    assert calls == [] and row["eligible_roots"] == []
    held = row["held_roots"][0]
    assert held["reason"] == "open_session"
    assert held["session_id"] == "ses_a_conductor" and held["socket"] == "u-unreadable"
    assert "u-unreadable" in held["detail"]


def test_daily_refusal_receipt_distinguishes_refused_and_validated_unmoved_roots(tmp_path: Path) -> None:
    message = "handle u-frozen-a lies inside an enclosing frozen root"

    async def refusing_cut(wf, program, pages, **kwargs):
        assert pages == ["u-frozen-a", "u-frozen-b"]
        error = C.CutRefused("enclosed_by_frozen_root", message)
        # The stub tests only the consumer; production collection is proved separately.
        error.refusals = [{"uuid": "u-frozen-a", "code": error.code, "message": message}]
        raise error

    report, _, wf, _ = _daily_program_seat_case(
        tmp_path, [], roots=("u-frozen-a", "u-frozen-b"), cut_fn=refusing_cut,
    )
    row = report["cuts"][0]
    assert row["moved_roots"] == [] and row["outcome"] == "held"
    first, second = row["held_roots"]
    assert first == {"root": "u-frozen-a", "reason": "enclosed_by_frozen_root", "detail": message}
    assert second["root"] == "u-frozen-b" and second["reason"] == "cut_stopped"
    assert "enclosed_by_frozen_root" in second["detail"]
    assert message not in second["detail"] and "u-frozen-a" not in second["detail"]
    assert message in report["receipt_body"] and second["detail"] in report["receipt_body"]
    assert not any(verb == "move" for _, verb, _ in wf.calls)


def test_daily_batch_refusal_without_per_handle_judgments_is_cut_stopped(tmp_path: Path) -> None:
    async def refusing_cut(wf, program, pages, **kwargs):
        raise C.CutRefused("overlapping_cut_handles", "cut handles overlap")

    report, _, _, _ = _daily_program_seat_case(
        tmp_path, [], roots=("u-frozen-a", "u-frozen-b"), cut_fn=refusing_cut,
    )
    assert report["cuts"][0]["held_roots"] == [
        {"root": rid, "reason": "cut_stopped", "detail": "overlapping_cut_handles: cut handles overlap"}
        for rid in ("u-frozen-a", "u-frozen-b")
    ]


def test_status_prints_systemd_facts_only() -> None:
    sample = (
        "Id=oc-archive-daily.timer\n"
        "ActiveState=active\n"
        "SubState=waiting\n"
        "Result=success\n"
        "NextElapseUSecRealtime=Wed 2026-12-16 19:00:00 UTC\n"
        "LastTriggerUSec=Tue 2026-12-15 19:00:00 UTC\n\n"
        "Id=oc-archive-daily.service\n"
        "ActiveState=inactive\n"
        "SubState=dead\n"
        "Result=success\n"
        "NextElapseUSecRealtime=\n"
        "LastTriggerUSec=\n"
    )
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        assert "timeout" not in kwargs
        seen_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout=sample, stderr="")

    facts = D.systemd_status(runner=fake_run)
    assert len(seen_cmds) == 1
    assert seen_cmds[0][:2] == ["systemctl", "show"]
    assert facts["oc-archive-daily.timer"]["ActiveState"] == "active"
    assert facts["oc-archive-daily.service"]["Result"] == "success"
    text = D.format_systemd_status(facts)
    assert "oc-archive-daily.timer:" in text
    assert "oc-archive-daily.service:" in text


def test_no_freeze_sweep_no_ripeness_no_ledger_pending_scan() -> None:
    source = Path(D.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "oc_freeze_sweep",
        "oc_archive_schedule",
        "oc_archive_alerts",
        "pending_cuts",
        "pause_fact",
        "slot.json",
        "holds.json",
        "st_mtime",
        "oc_archive_cut.lock",
        "fcntl",
        "dev_roots_pending_design_rev",
        "ledger-repair",
        "DEFAULT_SEALED_RETENTION_SECONDS",
        "archive_cut_dock",
    ):
        assert forbidden not in source, f"forbidden token {forbidden!r} found in oc_archive_daily.py"

    # Also verify systemd unit templates match U7-P5 / U7-P14 / F5+F8.
    unit_dir = Path(D.__file__).resolve().parent / "systemd"
    svc = (unit_dir / "oc-archive-daily.service").read_text(encoding="utf-8")
    assert "Type=exec" in svc
    assert "ExecStart=/bin/bash \"@OC_SH@\" archive_daily --apply" in svc
    assert "ExecStopPost=/bin/bash \"@OC_SH@\" engine stopped" in svc
    assert "RuntimeMaxSec=72000" in svc
    assert "# deadline basis:" in svc
    assert "ExitType=" not in svc


def test_daily_reports_count_retention_no_mtime_heuristic(tmp_path: Path) -> None:
    folder = tmp_path / "daily"
    folder.mkdir()
    # Create 4 published reports whose mtimes are deliberately inverted relative to filename order.
    names = [
        "daily-20261210T190000Z.json",
        "daily-20261211T190000Z.json",
        "daily-20261212T190000Z.json",
        "daily-20261213T190000Z.json",
    ]
    for idx, name in enumerate(names):
        p = folder / name
        p.write_text("{}", encoding="utf-8")
        # Give OLDER filename a NEWER mtime to prove retention ignores st_mtime!
        inverted_ts = 1_700_000_000 + (len(names) - idx) * 1000
        os.utime(p, (inverted_ts, inverted_ts))
    unrelated = folder / "keep-me-forever.json"
    unrelated.write_text("{}", encoding="utf-8")

    started = datetime(2026, 12, 14, 19, 0, 0, tzinfo=timezone.utc)
    written, pruned = D.write_daily_report(started, {"ok": True}, folder=folder, keep=3)
    assert written.name == "daily-20261214T190000Z.json"
    assert pruned == ["daily-20261210T190000Z.json", "daily-20261211T190000Z.json"]

    remaining = sorted(p.name for p in folder.iterdir())
    assert remaining == [
        "daily-20261212T190000Z.json",
        "daily-20261213T190000Z.json",
        "daily-20261214T190000Z.json",
        "keep-me-forever.json",
    ]


def test_sealed_retention_no_code_default_and_no_kind_coercion(tmp_path: Path) -> None:
    """WO-14 (F6) + Desk D-922: repo config/archive.toml declares exact horizons (full=1, quick=2);
    empty/missing table/key/file, unknown/null kind, and malformed values hold cleanly with zero
    archival; declared exact-kind horizon archives on time."""
    import tomllib

    # Repository config/archive.toml must parse and declare exact Desk D-922 positive integers (full=1, quick=2).
    assert D.DEFAULT_ARCHIVE_CONFIG_PATH.is_file()
    repo_parsed = tomllib.loads(D.DEFAULT_ARCHIVE_CONFIG_PATH.read_text(encoding="utf-8"))
    assert repo_parsed == {"archive_sealed_after_days": {"full": 1, "quick": 2}}
    assert type(repo_parsed["archive_sealed_after_days"]["full"]) is int
    assert type(repo_parsed["archive_sealed_after_days"]["quick"]) is int
    assert D.read_sealed_retention_window("full") == (1 * 86400.0, None, None)
    assert D.read_sealed_retention_window("quick") == (2 * 86400.0, None, None)
    assert not hasattr(D, "DEFAULT_SEALED_RETENTION_SECONDS")

    store = _open_store(tmp_path)
    try:
        now = 1_800_000_000.0
        _seed_program(store, "[ap:NOKD01]", kind=None, title="KindNull", lifecycle="sealed", sealed_at=now - 30 * 86400)
        _seed_program(store, "[ap:FULL01]", kind="full", title="FullSealed", lifecycle="sealed", sealed_at=now - 5 * 86400)
        _seed_program(store, "[ap:QCK001]", kind="quick", title="QuickSealed", lifecycle="sealed", sealed_at=now - 4 * 86400)
        room = Room.over(store)

        archived_calls: list[str] = []

        async def fake_export_sealed(wf, prog, *, apply=False, **kwargs):
            archived_calls.append(prog)
            return {"program": prog, "outcome": "archived" if apply else "would_archive", "file": f"{prog}.json"}

        def fake_clean(prog, *, apply=False):
            return {"ok": True, "program": prog, "apply": apply}

        # 1) Empty [archive_sealed_after_days] in a private archive.toml: every sealed program holds with zero exports.
        empty_cfg = _write_archive_config(tmp_path, "[archive_sealed_after_days]\n", name="empty.toml")
        mail_empty = FakeMail()
        res_empty = run(D.run_daily(
            FakeWF({}),
            apply=True,
            room=room,
            mail=mail_empty,
            ledger=tmp_path / "cuts.jsonl",
            daily_dir=tmp_path / "daily-empty",
            archive_config=empty_cfg,
            now_fn=lambda: now,
            export_sealed_fn=fake_export_sealed,
            clean_dev_fn=fake_clean,
            attested_actor="job:oc-archive-daily",
        ))
        assert archived_calls == []
        by_prog = {row["program"]: row for row in res_empty["sealed"]}
        assert by_prog["[ap:NOKD01]"]["outcome"] == "held"
        assert by_prog["[ap:NOKD01]"]["reason"] == "program_kind_not_recorded"
        assert by_prog["[ap:FULL01]"]["outcome"] == "held"
        assert by_prog["[ap:FULL01]"]["reason"] == "sealed_retention_not_recorded:full"
        assert by_prog["[ap:QCK001]"]["outcome"] == "held"
        assert by_prog["[ap:QCK001]"]["reason"] == "sealed_retention_not_recorded:quick"
        body_empty = mail_empty.sent[0]["body"]
        assert "program_kind_not_recorded" in body_empty
        assert "sealed_retention_not_recorded:full" in body_empty
        assert "sealed_retention_not_recorded:quick" in body_empty

        # 2) Missing config file & missing table hold by name; unknown kind holds program_kind_not_recorded.
        assert D.read_sealed_retention_window("other", archive_config=tmp_path / "missing.toml")[:2] == (
            None,
            "program_kind_not_recorded",
        )
        assert D.read_sealed_retention_window("quick", archive_config=tmp_path / "missing.toml")[:2] == (
            None,
            "sealed_retention_not_recorded:quick",
        )
        no_table_cfg = _write_archive_config(tmp_path, "# empty\n", name="no-table.toml")
        assert D.read_sealed_retention_window("full", archive_config=no_table_cfg)[:2] == (
            None,
            "sealed_retention_not_recorded:full",
        )

        # 3) Malformed values (0, negative, bool, float, string) hold by name with zero archival.
        for bad_literal in ("0", "-3", "true", "2.5", '"7"'):
            bad_cfg = _write_archive_config(
                tmp_path,
                f"[archive_sealed_after_days]\nfull = {bad_literal}\n",
                name="bad.toml",
            )
            win, reason, _detail = D.read_sealed_retention_window("full", archive_config=bad_cfg)
            assert win is None and reason == "sealed_retention_malformed:full"

        # 4) Declared horizon for 'full' only: full archives strictly when elapsed, quick holds unrecorded,
        #    kind=None still holds program_kind_not_recorded (never coerced to full), and edits take effect live.
        live_cfg = _write_archive_config(
            tmp_path,
            "[archive_sealed_after_days]\nfull = 6\n",
            name="live.toml",
        )
        # At 5 days < 6 days: FULL01 is not yet due; NOKD01 & QCK001 hold.
        res_not_due = run(D.run_daily(
            FakeWF({}),
            apply=False,
            room=room,
            ledger=tmp_path / "cuts.jsonl",
            daily_dir=tmp_path / "daily-live-1",
            archive_config=live_cfg,
            now_fn=lambda: now,
            export_sealed_fn=fake_export_sealed,
            clean_dev_fn=fake_clean,
        ))
        assert archived_calls == []
        by_prog_1 = {row["program"]: row for row in res_not_due["sealed"]}
        assert by_prog_1["[ap:FULL01]"] == {
            "program": "[ap:FULL01]", "outcome": "skipped", "reason": "not_due",
        }
        assert by_prog_1["[ap:NOKD01]"]["reason"] == "program_kind_not_recorded"
        assert by_prog_1["[ap:QCK001]"]["reason"] == "sealed_retention_not_recorded:quick"

        # Rewrite the same file at the act (never cached at import): full = 5 -> FULL01 archives, NOKD01/QCK001 hold.
        live_cfg.write_text("[archive_sealed_after_days]\nfull = 5\n", encoding="utf-8")
        res_due = run(D.run_daily(
            FakeWF({}),
            apply=True,
            room=room,
            mail=FakeMail(),
            ledger=tmp_path / "cuts.jsonl",
            daily_dir=tmp_path / "daily-live-2",
            archive_config=live_cfg,
            now_fn=lambda: now,
            export_sealed_fn=fake_export_sealed,
            clean_dev_fn=fake_clean,
            attested_actor="job:oc-archive-daily",
        ))
        assert archived_calls == ["[ap:FULL01]"]
        by_prog_2 = {row["program"]: row for row in res_due["sealed"]}
        assert by_prog_2["[ap:FULL01]"]["outcome"] == "archived"
        assert by_prog_2["[ap:NOKD01]"]["reason"] == "program_kind_not_recorded"
        assert by_prog_2["[ap:QCK001]"]["reason"] == "sealed_retention_not_recorded:quick"
    finally:
        store.close()


def test_daily_step2_holds_sealed_program_with_open_session_or_room_error(tmp_path: Path) -> None:
    """WO-15 (F9): run_daily Step 2 (using real oc_archive_sealed.export_sealed_root) holds a due
    sealed unkept program when Room.running_sessions returns a running session (including OpenCode
    process == 'not known') or a Room error, with zero NEXUS calls and zero dev clean."""
    store = _open_store(tmp_path)
    try:
        now = 1_800_000_000.0
        _seed_program(
            store,
            "[ap:SEALOP]",
            kind="full",
            title="SealedWithOpenSession",
            lifecycle="sealed",
            sealed_at=now - 10 * 86400,
        )
        _seed_open_session(
            store,
            "ses_oc_sealed_open",
            engine="opencode",
            program="[ap:SEALOP]",
            socket="[ap:SK9901]",
        )
        room = Room.over(store)
        archive_cfg = _write_archive_config(tmp_path, "[archive_sealed_after_days]\nfull = 7\n")

        wf = FakeWF({})
        mail_open = FakeMail()
        cleaned: list[str] = []

        def fake_clean(prog, *, apply=False):
            cleaned.append(prog)
            return {"ok": True, "program": prog, "apply": apply}

        res_open = run(D.run_daily(
            wf,
            apply=True,
            room=room,
            mail=mail_open,
            ledger=tmp_path / "cuts.jsonl",
            daily_dir=tmp_path / "daily-open-sess",
            archive_config=archive_cfg,
            now_fn=lambda: now,
            clean_dev_fn=fake_clean,
            attested_actor="job:oc-archive-daily",
        ))
        assert wf.calls == []
        assert cleaned == []
        assert len(res_open["sealed"]) == 1
        assert res_open["sealed"][0]["program"] == "[ap:SEALOP]"
        assert res_open["sealed"][0]["outcome"] == "held"
        assert res_open["sealed"][0]["reason"] == "program_has_open_sessions"
        assert "program_has_open_sessions" in mail_open.sent[0]["body"]

        # Now prove Step 2 also holds cleanly when Room.running_sessions returns a Room error.
        class FailingOpenSessionsRoom:
            def programs(self, **kwargs):
                return room.programs(**kwargs)

            def program(self, handle, *, live=False):
                return room.program(handle, live=live)

            def marks(self, **kwargs):
                return room.marks(**kwargs)

            # [ap:40QKKD] rev 5 §2.2: Room.running_sessions replaces deleted Room.open_sessions.
            def running_sessions(self, **kwargs):
                return {"ok": False, "code": "unknown_coverage", "message": "coverage unknown"}

        mail_err = FakeMail()
        res_err = run(D.run_daily(
            wf,
            apply=True,
            room=FailingOpenSessionsRoom(),
            mail=mail_err,
            ledger=tmp_path / "cuts.jsonl",
            daily_dir=tmp_path / "daily-err-sess",
            archive_config=archive_cfg,
            now_fn=lambda: now,
            clean_dev_fn=fake_clean,
            attested_actor="job:oc-archive-daily",
        ))
        assert wf.calls == []
        assert cleaned == []
        assert len(res_err["sealed"]) == 1
        assert res_err["sealed"][0]["program"] == "[ap:SEALOP]"
        assert res_err["sealed"][0]["outcome"] == "held"
        assert res_err["sealed"][0]["reason"] == "unknown_coverage"
        assert "unknown_coverage" in mail_err.sent[0]["body"]
    finally:
        store.close()


def test_daily_cut_uses_room_archive_target_records_created_dock_and_reuses_after_export_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WO-16 (F5) + Conductor [ap:8UYF5Z]:
    - attested job:oc-archive-daily with act='archive_target' is admitted; unit without the act is refused;
    - oc_archive_daily reads Room.archive_target(P) and holds fail-closed on unreadable Room;
    - uncertain dock.create moves nothing and records no target;
    - acknowledged dock.create records its handle in operations.archive_targets outside NEXUS I/O
      and reuses that exact handle on a subsequent run after an export refusal (zero duplicate Dock creation)."""
    store = _open_store(tmp_path)
    try:
        now = 1_800_000_000.0
        _seed_program(store, "[ap:OPEN16]", title="PresetTarget", lifecycle="open")
        _seed_program(store, "[ap:OPEN17]", title="CreatedTarget", lifecycle="open")
        room = Room.over(store)

        # 1) Attested branch proof against REAL config/field_ownership.toml:
        #    unit without 'archive_target' act is refused; job:oc-archive-daily is admitted.
        _attest_unit_in_tmp(tmp_path, monkeypatch, "oc-phone-links.service")
        with pytest.raises(StateRefused) as exc_unlisted:
            set_archive_target(
                store,
                program="[ap:OPEN16]",
                dock="[ap:DK0016]",
                attested_actor=True,
                act="archive_target",
                env={},
                now=now,
            )
        assert exc_unlisted.value.code == "act_not_listed"

        _attest_unit_in_tmp(tmp_path, monkeypatch, "oc-archive-daily.service")
        rec16 = set_archive_target(
            store,
            program="[ap:OPEN16]",
            dock="[ap:DK0016]",
            attested_actor=True,
            act="archive_target",
            env={},
            now=now,
        )
        assert rec16["dock"] == "[ap:DK0016]"
        assert rec16["set_by"] == "job:oc-archive-daily"
        assert room.archive_target("[ap:OPEN16]")["data"]["dock"] == "[ap:DK0016]"

        # 2) Daily job reads recorded Room.archive_target(P) for OPEN16 (zero create_target).
        cut_kwargs_seen: list[dict[str, Any]] = []

        async def recording_cut(wf_, prog, pages, **kwargs):
            cut_kwargs_seen.append({"program": prog, **kwargs})
            return {"dock": kwargs.get("target") or "u-unexpected", "moved": list(pages)}

        async def ok_export(wf_, dock, **kwargs):
            return {"outcome": "archived", "dock": dock}

        wf_16 = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): lambda p: {
                "success": True,
                "root": {"id": "u-dk-16", "name": f"{p['root_handle']} Preset Dock", "note": "", "parent_id": "u-ms"},
            } if p["root_handle"] == "[ap:DK0016]" else {
                "success": False,
                "error": {"code": "not_found", "message": f"missing {p['root_handle']}"},
            },
            ("node", "freeze.status"): lambda p: {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": "u-frz-16"}] if p["handle"] == "[ap:OPEN16]" else [],
            },
            ("node", "ancestors"): lambda p: {
                "success": True,
                "rows": [{"id": "u-prog-16"}, {"id": p["node_handle"]}],
            },
            ("node", "freeze.verify"): {"success": True, "results": [{"root": "u-frz-16", "answer": "equal"}]},
        })
        res_preset = run(D.run_daily(
            wf_16,
            apply=True,
            room=room,
            store=store,
            mail=FakeMail(),
            ledger=tmp_path / "cuts-16.jsonl",
            daily_dir=tmp_path / "daily-16",
            now_fn=lambda: now,
            cut_fn=recording_cut,
            export_cut_fn=ok_export,
            attested_actor="job:oc-archive-daily",
        ))
        assert len(cut_kwargs_seen) == 1
        assert cut_kwargs_seen[0]["program"] == "[ap:OPEN16]"
        assert cut_kwargs_seen[0]["target"] == "[ap:DK0016]"
        assert not cut_kwargs_seen[0].get("create_target")
        assert next(r for r in res_preset["cuts"] if r["program"] == "[ap:OPEN16]")["outcome"] == "archived"

        # 3) Unreadable Room.archive_target holds fail-closed with zero cut/create calls.
        class FailingTargetRoom:
            def programs(self, **kwargs):
                return room.programs(**kwargs)

            def marks(self, **kwargs):
                return room.marks(**kwargs)

            # [ap:40QKKD] rev 5 §2.2: Room.running_sessions replaces deleted Room.open_sessions.
            def running_sessions(self, **kwargs):
                return room.running_sessions(**kwargs)

            def archive_target(self, program, **kwargs):
                return {"ok": False, "code": "unknown_coverage", "message": "operations coverage unknown"}

        cut_kwargs_seen.clear()
        mail_unreadable = FakeMail()
        res_unreadable = run(D.run_daily(
            wf_16,
            apply=True,
            room=FailingTargetRoom(),
            store=store,
            mail=mail_unreadable,
            ledger=tmp_path / "cuts-16.jsonl",
            daily_dir=tmp_path / "daily-unreadable",
            now_fn=lambda: now,
            cut_fn=recording_cut,
            export_cut_fn=ok_export,
            attested_actor="job:oc-archive-daily",
        ))
        assert cut_kwargs_seen == []
        row_16_err = next(r for r in res_unreadable["cuts"] if r["program"] == "[ap:OPEN16]")
        assert row_16_err["outcome"] == "held"
        assert row_16_err["held_roots"][0]["reason"] == "unknown_coverage"
        assert "unknown_coverage" in mail_unreadable.sent[0]["body"]

        # 4) Real oc_archive_cut.apply_cut on OPEN17 (absent target):
        #    4a) Uncertain dock.create moves nothing, records no target, and holds by name.
        nodes_17: dict[str, tuple[str, str | None]] = {
            "[ap:OPEN17]": ("u-prog-17", "u-ms"),
            "u-ms": ("u-ms", "u-root"),
            "u-frz-17a": ("u-frz-17a", "u-prog-17"),
            "u-frz-17b": ("u-frz-17b", "u-prog-17"),
        }
        chains_17: dict[str, list[str]] = {
            "[ap:OPEN17]": ["u-root", "u-ms", "u-prog-17"],
            "u-ms": ["u-root", "u-ms"],
            "u-frz-17a": ["u-root", "u-ms", "u-prog-17", "u-frz-17a"],
            "u-frz-17b": ["u-root", "u-ms", "u-prog-17", "u-frz-17b"],
        }

        def _scry_17(params: dict[str, Any]) -> dict[str, Any]:
            h = params["root_handle"]
            if h not in nodes_17:
                return {"success": False, "error": {"code": "not_found", "message": f"missing {h}"}}
            uid, parent = nodes_17[h]
            return {"success": True, "root": {"id": uid, "name": h, "note": "", "parent_id": parent}}

        def _anc_17(params: dict[str, Any]) -> dict[str, Any]:
            h = params.get("node_handle") or params.get("root_handle")
            chain = chains_17.get(str(h))
            if not chain:
                return {"success": False, "error": {"code": "not_found", "message": f"missing {h}"}}
            return {"success": True, "rows": [{"id": x, "name": x} for x in chain]}

        def _make_wf_17(*, frozen_for_17: list[str], create_handler) -> FakeWF:
            def _fstatus(p: dict[str, Any]) -> dict[str, Any]:
                h = p["handle"]
                if h == "[ap:OPEN17]":
                    roots = [{"root": r} for r in frozen_for_17]
                elif h in frozen_for_17:
                    roots = [{"root": h}]
                else:
                    roots = []
                return {
                    "success": True,
                    "register": {"readable": True},
                    "enclosing_frozen_roots": [],
                    "pins": [],
                    "registered_without_mark": [],
                    "frozen_roots": roots,
                }

            return FakeWF({
                ("system", "cache.refresh"): {"success": True, "deduplicated": False},
                ("node", "scry"): _scry_17,
                ("node", "ancestors"): _anc_17,
                ("node", "freeze.status"): _fstatus,
                ("node", "freeze.verify"): lambda p: {
                    "success": True,
                    "results": [{"root": h, "answer": "equal"} for h in p["handles"]],
                },
                ("anchor", "dock.create"): create_handler,
                ("node", "move"): {"success": True},
            })

        wf_uncertain = _make_wf_17(
            frozen_for_17=["u-frz-17a"],
            create_handler={"success": False, "error": {"code": "lost_reply", "message": "create lost"}},
        )
        res_uncertain = run(D.run_daily(
            wf_uncertain,
            apply=True,
            room=room,
            store=store,
            mail=FakeMail(),
            ledger=tmp_path / "cuts-17.jsonl",
            daily_dir=tmp_path / "daily-17-unc",
            now_fn=lambda: now + 1.0,
            cut_fn=C.apply_cut,
            export_cut_fn=ok_export,
            attested_actor="job:oc-archive-daily",
        ))
        row_unc = next(r for r in res_uncertain["cuts"] if r["program"] == "[ap:OPEN17]")
        assert row_unc["outcome"] == "held"
        assert row_unc["held_roots"][0]["reason"] == "cut_stopped"
        assert "container_create_uncertain" in row_unc["held_roots"][0]["detail"]
        assert not any(verb == "move" for _, verb, _ in wf_uncertain.calls)
        assert room.archive_target("[ap:OPEN17]")["code"] == "not_found"

        # 4b) Run 1: dock.create succeeds, page moves, then export_cut_fn refuses delete.
        #     The acknowledged Dock handle MUST already be recorded in operations.archive_targets!
        create_calls_total = 0

        def _create_ack(_params: dict[str, Any]) -> dict[str, Any]:
            nonlocal create_calls_total
            create_calls_total += 1
            nodes_17["[ap:DK0017]"] = ("u-dock-17", "u-ms")
            chains_17["[ap:DK0017]"] = ["u-root", "u-ms", "u-dock-17"]
            return {"success": True, "detail": {"uuid": "u-dock-17", "ap_id": "[ap:DK0017]"}}

        async def failing_export(wf_, dock, **kwargs):
            raise oc_freeze.ArchiveRefused("export/delete refused on run 1")

        wf_run1 = _make_wf_17(frozen_for_17=["u-frz-17a"], create_handler=_create_ack)
        res_run1 = run(D.run_daily(
            wf_run1,
            apply=True,
            room=room,
            store=store,
            mail=FakeMail(),
            ledger=tmp_path / "cuts-17.jsonl",
            daily_dir=tmp_path / "daily-17-r1",
            now_fn=lambda: now + 2.0,
            cut_fn=C.apply_cut,
            export_cut_fn=failing_export,
            attested_actor="job:oc-archive-daily",
        ))
        row_r1 = next(r for r in res_run1["cuts"] if r["program"] == "[ap:OPEN17]")
        assert row_r1["outcome"] == "held"
        assert row_r1["moved_roots"] == ["u-frz-17a"]
        assert row_r1["target_dock"] == "[ap:DK0017]"
        assert create_calls_total == 1
        recorded_17 = room.archive_target("[ap:OPEN17]")
        assert recorded_17["ok"] is True
        assert recorded_17["data"]["dock"] == "[ap:DK0017]"
        assert recorded_17["data"]["set_by"] == "job:oc-archive-daily"

        # 4c) Run 2: subsequent daily run reuses [ap:DK0017] with ZERO duplicate dock.create!
        exported_docks: list[str] = []

        async def succeeding_export(wf_, dock, **kwargs):
            exported_docks.append(dock)
            return {"outcome": "archived", "dock": dock}

        wf_run2 = _make_wf_17(frozen_for_17=["u-frz-17b"], create_handler=_create_ack)
        res_run2 = run(D.run_daily(
            wf_run2,
            apply=True,
            room=room,
            store=store,
            mail=FakeMail(),
            ledger=tmp_path / "cuts-17.jsonl",
            daily_dir=tmp_path / "daily-17-r2",
            now_fn=lambda: now + 3.0,
            cut_fn=C.apply_cut,
            export_cut_fn=succeeding_export,
            attested_actor="job:oc-archive-daily",
        ))
        row_r2 = next(r for r in res_run2["cuts"] if r["program"] == "[ap:OPEN17]")
        assert row_r2["outcome"] == "archived"
        assert row_r2["target_dock"] == "[ap:DK0017]"
        assert row_r2["moved_roots"] == ["u-frz-17b"]
        assert create_calls_total == 1
        assert not any(verb == "dock.create" for _, verb, _ in wf_run2.calls)
        moves_r2 = [p for _, verb, p in wf_run2.calls if verb == "move"]
        assert moves_r2 == [{"node_handle": "u-frz-17b", "parent_handle": "u-dock-17", "position": "bottom"}]
        assert exported_docks == ["u-dock-17"]
    finally:
        store.close()


def test_daily_apply_default_room_open_store_none_records_created_target_without_write_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round-2 WO-1 ([ap:2ZT37W]): default CLI/systemd path run_daily(..., apply=True, room=None,
    store=None) opens Room.open() (Store.reader(), read_only=True). Recording a newly created target
    Dock via real apply_cut must open a dedicated writable Store, persist operations.archive_targets
    attested as job:oc-archive-daily with zero WriteRefused, move the frozen root, and export cleanly."""
    import engine.store as store_mod

    db_path = tmp_path / "engine.sqlite3"
    seed_store = _open_store(tmp_path)
    try:
        _seed_program(seed_store, "[ap:OPEN99]", title="DefaultReadOnlyPath", lifecycle="open")
    finally:
        seed_store.close()

    monkeypatch.setattr(store_mod, "default_path", lambda: db_path)
    _attest_unit_in_tmp(tmp_path, monkeypatch, "oc-archive-daily.service")

    nodes: dict[str, tuple[str, str | None]] = {
        "[ap:OPEN99]": ("u-prog-99", "u-ms"),
        "u-ms": ("u-ms", "u-root"),
        "u-frz-99": ("u-frz-99", "u-prog-99"),
    }
    chains: dict[str, list[str]] = {
        "[ap:OPEN99]": ["u-root", "u-ms", "u-prog-99"],
        "u-ms": ["u-root", "u-ms"],
        "u-frz-99": ["u-root", "u-ms", "u-prog-99", "u-frz-99"],
    }

    def _scry(params: dict[str, Any]) -> dict[str, Any]:
        h = params["root_handle"]
        if h not in nodes:
            return {"success": False, "error": {"code": "not_found", "message": f"missing {h}"}}
        uid, parent = nodes[h]
        return {"success": True, "root": {"id": uid, "name": h, "note": "", "parent_id": parent}}

    def _anc(params: dict[str, Any]) -> dict[str, Any]:
        h = params.get("node_handle") or params.get("root_handle")
        chain = chains.get(str(h))
        if not chain:
            return {"success": False, "error": {"code": "not_found", "message": f"missing {h}"}}
        return {"success": True, "rows": [{"id": x, "name": x} for x in chain]}

    def _fstatus(p: dict[str, Any]) -> dict[str, Any]:
        h = p["handle"]
        roots = [{"root": "u-frz-99"}] if h in ("[ap:OPEN99]", "u-frz-99") else []
        return {
            "success": True,
            "register": {"readable": True},
            "enclosing_frozen_roots": [],
            "pins": [],
            "registered_without_mark": [],
            "frozen_roots": roots,
        }

    wf = FakeWF({
        ("system", "cache.refresh"): {"success": True, "deduplicated": False},
        ("node", "scry"): _scry,
        ("node", "ancestors"): _anc,
        ("node", "freeze.status"): _fstatus,
        ("node", "freeze.verify"): lambda p: {
            "success": True,
            "results": [{"root": h, "answer": "equal"} for h in p["handles"]],
        },
        ("anchor", "dock.create"): {"success": True, "detail": {"uuid": "u-dock-99", "ap_id": "[ap:DK0099]"}},
        ("node", "move"): {"success": True},
    })

    exported: list[str] = []

    async def ok_export(wf_, dock, **kwargs):
        exported.append(dock)
        return {"outcome": "archived", "dock": dock}

    mail = FakeMail()
    now = 1_800_000_500.0
    res = run(D.run_daily(
        wf,
        apply=True,
        room=None,
        store=None,
        mail=mail,
        ledger=tmp_path / "cuts-99.jsonl",
        daily_dir=tmp_path / "daily-99",
        now_fn=lambda: now,
        export_cut_fn=ok_export,
    ))
    assert len(res["cuts"]) == 1
    row = res["cuts"][0]
    assert row["program"] == "[ap:OPEN99]"
    assert row["outcome"] == "archived"
    assert row["target_dock"] == "[ap:DK0099]"
    assert row["moved_roots"] == ["u-frz-99"]
    assert exported == ["u-dock-99"]
    assert len(mail.sent) == 1

    verify_room = Room.open(db_path)
    try:
        ans = verify_room.archive_target("[ap:OPEN99]")
        assert ans["ok"] is True
        assert ans["data"]["dock"] == "[ap:DK0099]"
        assert ans["data"]["set_by"] == "job:oc-archive-daily"
    finally:
        verify_room.store.close()


def test_daily_cut_creates_next_dock_after_positively_archived_target_and_holds_on_unreadable_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round-2 WO-2 ([ap:2ZT37W], [ap:QKZUOK]/R1):
    - Day 1 creates+records D1, moves F1, exports+deletes D1 (archived=True).
    - Day 2 dry run does not report archived D1 as live target_dock; Day 2 apply runs non-deduplicated
      cache_refresh + read_root(D1), sees archived=True, creates D2, updates operations.archive_targets
      to D2 (attested job:oc-archive-daily), moves F2 into D2, and exports D2.
    - Recorded target whose read_root returns error='unreadable' (not_found) or 'transient' holds
      fail-closed (source_not_found / source_transient_error) with zero dock.create and zero moves."""
    _attest_unit_in_tmp(tmp_path, monkeypatch, "oc-archive-daily.service")
    store = _open_store(tmp_path)
    try:
        now = 1_800_001_000.0
        _seed_program(store, "[ap:OPEN20]", title="MultiDayProg", lifecycle="open")
        room = Room.over(store)

        live_nodes: dict[str, tuple[str, str | None]] = {
            "[ap:OPEN20]": ("u-prog-20", "u-ms"),
            "u-ms": ("u-ms", "u-root"),
            "u-frz-d1": ("u-frz-d1", "u-prog-20"),
            "u-frz-d2": ("u-frz-d2", "u-prog-20"),
            "u-frz-d3": ("u-frz-d3", "u-prog-20"),
        }
        archived_docks: dict[str, str] = {}
        transient_handles: set[str] = set()
        chains: dict[str, list[str]] = {
            "[ap:OPEN20]": ["u-root", "u-ms", "u-prog-20"],
            "u-ms": ["u-root", "u-ms"],
            "u-frz-d1": ["u-root", "u-ms", "u-prog-20", "u-frz-d1"],
            "u-frz-d2": ["u-root", "u-ms", "u-prog-20", "u-frz-d2"],
            "u-frz-d3": ["u-root", "u-ms", "u-prog-20", "u-frz-d3"],
        }

        def _scry(params: dict[str, Any]) -> dict[str, Any]:
            h = params["root_handle"]
            if h in transient_handles:
                return {"success": False, "error": {"code": "daemon_timeout", "message": "transient error"}}
            if h in archived_docks:
                uid = archived_docks[h]
                return {
                    "success": True,
                    "root": {"id": uid, "name": h, "note": "", "parent_id": "u-ms"},
                    "archived": [{"handle": h, "uuid": uid, "archive_file": "E:\\Library\\workflowy\\d1.json", "archive_root": uid}],
                }
            if h in live_nodes:
                uid, parent = live_nodes[h]
                return {"success": True, "root": {"id": uid, "name": h, "note": "", "parent_id": parent}}
            return {"success": False, "error": {"code": "not_found", "message": f"missing {h}"}}

        def _anc(params: dict[str, Any]) -> dict[str, Any]:
            h = params.get("node_handle") or params.get("root_handle")
            chain = chains.get(str(h))
            if not chain:
                return {"success": False, "error": {"code": "not_found", "message": f"missing {h}"}}
            return {"success": True, "rows": [{"id": x, "name": x} for x in chain]}

        created_seq: list[tuple[str, str]] = []

        def _create_next_dock(_params: dict[str, Any]) -> dict[str, Any]:
            idx = len(created_seq) + 1
            uid = f"u-dock-d{idx}"
            ap = f"[ap:DKDAY{idx}]"
            created_seq.append((uid, ap))
            live_nodes[ap] = (uid, "u-ms")
            chains[ap] = ["u-root", "u-ms", uid]
            return {"success": True, "detail": {"uuid": uid, "ap_id": ap}}

        def _make_wf(frozen_roots: list[str]) -> FakeWF:
            def _fstatus(p: dict[str, Any]) -> dict[str, Any]:
                h = p["handle"]
                roots = [{"root": r} for r in frozen_roots] if h == "[ap:OPEN20]" else ([{"root": h}] if h in frozen_roots else [])
                return {
                    "success": True,
                    "register": {"readable": True},
                    "enclosing_frozen_roots": [],
                    "pins": [],
                    "registered_without_mark": [],
                    "frozen_roots": roots,
                }

            return FakeWF({
                ("system", "cache.refresh"): {"success": True, "deduplicated": False},
                ("node", "scry"): _scry,
                ("node", "ancestors"): _anc,
                ("node", "freeze.status"): _fstatus,
                ("node", "freeze.verify"): lambda p: {
                    "success": True,
                    "results": [{"root": h, "answer": "equal"} for h in p["handles"]],
                },
                ("anchor", "dock.create"): _create_next_dock,
                ("node", "move"): {"success": True},
            })

        exported: list[str] = []

        async def archiving_export(wf_, dock, **kwargs):
            exported.append(dock)
            # Mark exported Dock positively archived (simulating confirmed export_cut_dock deletion).
            for ap, (uid, _parent) in list(live_nodes.items()):
                if dock in (uid, ap):
                    del live_nodes[ap]
                    archived_docks[ap] = uid
            return {"outcome": "archived", "dock": dock}

        # Day 1: creates D1 ([ap:DKDAY1]), records it, moves u-frz-d1, exports+deletes D1 (now archived=True).
        wf_day1 = _make_wf(["u-frz-d1"])
        res_day1 = run(D.run_daily(
            wf_day1,
            apply=True,
            room=room,
            store=store,
            mail=FakeMail(),
            ledger=tmp_path / "cuts-20.jsonl",
            daily_dir=tmp_path / "daily-20-d1",
            now_fn=lambda: now,
            cut_fn=C.apply_cut,
            export_cut_fn=archiving_export,
            attested_actor="job:oc-archive-daily",
        ))
        row_d1 = res_day1["cuts"][0]
        assert row_d1["outcome"] == "archived"
        assert row_d1["target_dock"] == "[ap:DKDAY1]"
        assert row_d1["moved_roots"] == ["u-frz-d1"]
        assert room.archive_target("[ap:OPEN20]")["data"]["dock"] == "[ap:DKDAY1]"
        assert "[ap:DKDAY1]" in archived_docks

        # Day 2 dry run: must NOT report archived D1 as live target_dock (and zero cache.refresh on dry run).
        wf_day2_dry = _make_wf(["u-frz-d2"])
        res_day2_dry = run(D.run_daily(
            wf_day2_dry,
            apply=False,
            room=room,
            store=store,
            ledger=tmp_path / "cuts-20.jsonl",
            daily_dir=tmp_path / "daily-20-d2-dry",
            now_fn=lambda: now + 86400.0,
            cut_fn=C.apply_cut,
            export_cut_fn=archiving_export,
        ))
        row_d2_dry = res_day2_dry["cuts"][0]
        assert row_d2_dry["outcome"] == "would_cut"
        assert "target_dock" not in row_d2_dry
        assert not any((f, v) == ("system", "cache.refresh") for f, v, _ in wf_day2_dry.calls)

        # Day 2 apply: refreshes cache, reads D1 (archived=True), creates D2 ([ap:DKDAY2]), updates
        # operations.archive_targets(P) to D2 (attested job:oc-archive-daily), moves F2 into D2, exports D2.
        wf_day2 = _make_wf(["u-frz-d2"])
        res_day2 = run(D.run_daily(
            wf_day2,
            apply=True,
            room=room,
            store=store,
            mail=FakeMail(),
            ledger=tmp_path / "cuts-20.jsonl",
            daily_dir=tmp_path / "daily-20-d2",
            now_fn=lambda: now + 86401.0,
            cut_fn=C.apply_cut,
            export_cut_fn=archiving_export,
            attested_actor="job:oc-archive-daily",
        ))
        row_d2 = res_day2["cuts"][0]
        assert row_d2["outcome"] == "archived"
        assert row_d2["target_dock"] == "[ap:DKDAY2]"
        assert row_d2["moved_roots"] == ["u-frz-d2"]
        assert created_seq == [("u-dock-d1", "[ap:DKDAY1]"), ("u-dock-d2", "[ap:DKDAY2]")]
        assert exported == ["u-dock-d1", "u-dock-d2"]
        moves_d2 = [p for _, verb, p in wf_day2.calls if verb == "move"]
        assert moves_d2 == [{"node_handle": "u-frz-d2", "parent_handle": "u-dock-d2", "position": "bottom"}]
        rec_d2 = room.archive_target("[ap:OPEN20]")
        assert rec_d2["ok"] is True
        assert rec_d2["data"]["dock"] == "[ap:DKDAY2]"
        assert rec_d2["data"]["set_by"] == "job:oc-archive-daily"
        # Confirm non-deduplicated cache.refresh preceded read_root("[ap:DKDAY1]") on Day 2 apply.
        call_pairs_d2 = [(f, v, p.get("root_handle")) for f, v, p in wf_day2.calls]
        refresh_idx = next(i for i, (f, v, _) in enumerate(call_pairs_d2) if (f, v) == ("system", "cache.refresh"))
        scry_d1_idx = next(i for i, (f, v, h) in enumerate(call_pairs_d2) if (f, v, h) == ("node", "scry", "[ap:DKDAY1]"))
        assert refresh_idx < scry_d1_idx

        # Negative proof 1: recorded target D2 returns error='unreadable' (not_found) -> holds fail-closed
        # as source_not_found with zero dock.create and zero moves (never treats absence as archived).
        archived_docks.pop("[ap:DKDAY2]", None)
        live_nodes.pop("[ap:DKDAY2]", None)
        wf_missing = _make_wf(["u-frz-d3"])
        mail_missing = FakeMail()
        res_missing = run(D.run_daily(
            wf_missing,
            apply=True,
            room=room,
            store=store,
            mail=mail_missing,
            ledger=tmp_path / "cuts-20.jsonl",
            daily_dir=tmp_path / "daily-20-missing",
            now_fn=lambda: now + 2 * 86400.0,
            cut_fn=C.apply_cut,
            export_cut_fn=archiving_export,
            attested_actor="job:oc-archive-daily",
        ))
        row_miss = res_missing["cuts"][0]
        assert row_miss["outcome"] == "held"
        assert row_miss["moved_roots"] == []
        assert row_miss["held_roots"][0]["reason"] == "source_not_found"
        assert not any(verb == "dock.create" for _, verb, _ in wf_missing.calls)
        assert not any(verb == "move" for _, verb, _ in wf_missing.calls)
        assert room.archive_target("[ap:OPEN20]")["data"]["dock"] == "[ap:DKDAY2]"
        assert "source_not_found" in mail_missing.sent[0]["body"]

        # Negative proof 2: transient error on recorded target D2 holds fail-closed as source_transient_error.
        transient_handles.add("[ap:DKDAY2]")
        wf_transient = _make_wf(["u-frz-d3"])
        res_transient = run(D.run_daily(
            wf_transient,
            apply=True,
            room=room,
            store=store,
            mail=FakeMail(),
            ledger=tmp_path / "cuts-20.jsonl",
            daily_dir=tmp_path / "daily-20-transient",
            now_fn=lambda: now + 2 * 86400.0 + 10.0,
            cut_fn=C.apply_cut,
            export_cut_fn=archiving_export,
            attested_actor="job:oc-archive-daily",
        ))
        row_tr = res_transient["cuts"][0]
        assert row_tr["outcome"] == "held"
        assert row_tr["held_roots"][0]["reason"] == "source_transient_error"
        assert not any(verb == "dock.create" for _, verb, _ in wf_transient.calls)
        assert not any(verb == "move" for _, verb, _ in wf_transient.calls)
    finally:
        store.close()


def test_daily_apply_archives_due_sealed_program_and_publishes_program_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G1: production config/field_ownership.toml lists 'archive_program' on job:oc-archive-daily,
    and run_daily(..., apply=True) archives a due sealed program via real oc_archive_sealed.export_sealed_root
    and publishes operations.program_archives (basis='confirmed_delete', observed_by='job:oc-archive-daily'),
    readable via Room.program_archive(P) and reported in receipt_body — on both writable Store and default
    read-only Room.open() paths, while keeping narrow injected export_sealed_fn doubles working."""
    import engine.store as store_mod

    # 1) Production config/field_ownership.toml lists 'archive_program' on job:oc-archive-daily.
    actors = identity.load_non_session_actors()
    daily_actor = actors["oc-archive-daily.service"]
    assert daily_actor["id"] == "job:oc-archive-daily"
    assert "archive_program" in daily_actor["acts"]

    async def fake_checkpoint(wf, handle, *, archive=None, reason=None):
        return None

    monkeypatch.setattr(oc_export, "checkpoint", fake_checkpoint)

    def _make_sealed_wf(prog_handle: str, root_id: str, *, tx_probe_store: Store | None = None) -> FakeWF:
        tree_nodes = [
            {"id": root_id, "parent_id": "u-ms", "name": f"{prog_handle} Due Sealed", "note": "", "modifiedAt": 1700000100},
            {"id": f"{root_id}-c1", "parent_id": root_id, "name": "Child", "note": "body", "modifiedAt": 1700000101},
        ]

        def handle_export(params: dict[str, Any]) -> dict[str, Any]:
            if tx_probe_store is not None:
                assert tx_probe_store._tx is None, "Store write tx must never span node.export"
            if "output_file" not in params:
                return {"success": True, "nodes": tree_nodes}
            out_path = Path(str(params["output_file"]).replace("\\", "/"))
            raw = json.dumps({"archive": {"root_id": root_id, "format_version": 1}, "nodes": tree_nodes}).encode("utf-8")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(raw)
            return {
                "success": True,
                "verified": True,
                "node_id": root_id,
                "node_count": len(tree_nodes),
                "bytes_written": len(raw),
                "nodes_sha256": hashlib.sha256(raw).hexdigest(),
            }

        def handle_delete(_params: dict[str, Any]) -> dict[str, Any]:
            if tx_probe_store is not None:
                assert tx_probe_store._tx is None, "Store write tx must never span node.delete"
            return {"success": True, "detail": {"deleted_id": root_id}}

        return FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("system", "ping"): {
                "ok": True,
                "capabilities": {
                    "node.delete.verified_export": {
                        "version": 1,
                        "unconditional": True,
                        "rules": ["pinned_target", "export_mismatch"],
                    }
                },
            },
            ("system", "archives.list"): {"success": True, "files": []},
            ("node", "scry"): {
                "success": True,
                "root": {"id": root_id, "name": f"{prog_handle} Due Sealed", "note": "", "parent_id": "u-ms"},
            },
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [],
            },
            ("node", "export"): handle_export,
            ("node", "delete"): handle_delete,
        })

    now = 1_800_002_000.0
    archive_cfg = _write_archive_config(tmp_path, "[archive_sealed_after_days]\nquick = 2\n")
    lib = tmp_path / "lib"
    (lib / "workflowy").mkdir(parents=True)

    # 2) Unit without 'archive_program' is refused act_not_listed against real config/field_ownership.toml.
    store = _open_store(tmp_path)
    try:
        _seed_program(
            store,
            "[ap:SLDAY1]",
            kind="quick",
            title="DailySealedOne",
            lifecycle="sealed",
            sealed_at=now - 5 * 86400,
        )
        _attest_unit_in_tmp(tmp_path, monkeypatch, "oc-phone-links.service")
        with pytest.raises(StateRefused) as exc_unlisted:
            record_program_archive(
                store,
                program="[ap:SLDAY1]",
                archive_path="/tmp/fake.json",
                archive_sha256="a" * 64,
                basis="confirmed_delete",
                attested_actor=True,
                act="archive_program",
                env={},
                now=now,
            )
        assert exc_unlisted.value.code == "act_not_listed"

        # 3) Real run_daily(..., apply=True) with attested job:oc-archive-daily archives [ap:SLDAY1]
        #    and publishes operations.program_archives (basis='confirmed_delete').
        _attest_unit_in_tmp(tmp_path, monkeypatch, "oc-archive-daily.service")
        room = Room.over(store)
        wf = _make_sealed_wf("[ap:SLDAY1]", "u-slday-1", tx_probe_store=store)
        mail = FakeMail()

        def fake_clean(prog: str, *, apply: bool = False) -> dict[str, Any]:
            return {"ok": True, "program": prog, "apply": apply}

        res = run(D.run_daily(
            wf,
            apply=True,
            room=room,
            store=store,
            mail=mail,
            ledger=tmp_path / "cuts-sealed.jsonl",
            library_dir=lib,
            daily_dir=tmp_path / "daily-sealed",
            archive_config=archive_cfg,
            now_fn=lambda: now,
            clean_dev_fn=fake_clean,
            environ={},
        ))
        assert len(res["sealed"]) == 1
        entry = res["sealed"][0]
        assert entry["program"] == "[ap:SLDAY1]"
        assert entry["outcome"] == "archived"
        expected_sha = hashlib.sha256(Path(entry["local_file"]).read_bytes()).hexdigest()
        assert entry["archive_sha256"] == expected_sha
        assert entry["program_archive"]["basis"] == "confirmed_delete"
        assert entry["program_archive"]["observed_by"] == "job:oc-archive-daily"
        assert entry["program_archive"]["changed"] is True

        ans = room.program_archive("[ap:SLDAY1]")
        assert ans["ok"] is True
        assert ans["data"] == {
            "program": "[ap:SLDAY1]",
            "archive_path": entry["local_file"],
            "archive_sha256": expected_sha,
            "observed_by": "job:oc-archive-daily",
            "observed_at": now,
            "basis": "confirmed_delete",
        }
        assert expected_sha[:12] in res["receipt_body"]
        assert "basis=confirmed_delete" in res["receipt_body"]
        assert expected_sha[:12] in mail.sent[0]["body"]
        assert "basis=confirmed_delete" in mail.sent[0]["body"]

        # 4) Narrow custom export_sealed_fn double (without **kwargs) still works cleanly.
        narrow_seen: list[tuple[str, bool]] = []

        async def narrow_export_sealed(wf_, prog, *, apply=False, room=None, library_dir=None, actor=None):
            narrow_seen.append((prog, apply))
            return {"program": prog, "outcome": "already_archived", "by": actor}

        res_narrow = run(D.run_daily(
            FakeWF({}),
            apply=False,
            room=room,
            store=store,
            ledger=tmp_path / "cuts-sealed.jsonl",
            library_dir=lib,
            daily_dir=tmp_path / "daily-narrow",
            archive_config=archive_cfg,
            now_fn=lambda: now,
            export_sealed_fn=narrow_export_sealed,
            clean_dev_fn=fake_clean,
        ))
        assert narrow_seen == [("[ap:SLDAY1]", False)]
        assert res_narrow["sealed"][0]["outcome"] == "already_archived"
    finally:
        store.close()

    # 5) Default systemd path (room=None, store=None -> Room.open() read_only=True) publishes cleanly.
    ro_dir = tmp_path / "default-ro"
    ro_dir.mkdir()
    seed_ro = _open_store(ro_dir)
    try:
        _seed_program(
            seed_ro,
            "[ap:SLDAY2]",
            kind="quick",
            title="DailySealedDefaultRO",
            lifecycle="sealed",
            sealed_at=now - 5 * 86400,
        )
        ro_db_path = seed_ro.path
    finally:
        seed_ro.close()

    monkeypatch.setattr(store_mod, "default_path", lambda: ro_db_path)
    _attest_unit_in_tmp(tmp_path, monkeypatch, "oc-archive-daily.service")
    wf_ro = _make_sealed_wf("[ap:SLDAY2]", "u-slday-2")
    mail_ro = FakeMail()
    res_ro = run(D.run_daily(
        wf_ro,
        apply=True,
        room=None,
        store=None,
        mail=mail_ro,
        ledger=ro_dir / "cuts.jsonl",
        library_dir=lib,
        daily_dir=ro_dir / "daily",
        archive_config=archive_cfg,
        now_fn=lambda: now + 5.0,
        clean_dev_fn=lambda prog, *, apply=False: {"ok": True, "program": prog, "apply": apply},
        environ={},
    ))
    assert res_ro["sealed"][0]["outcome"] == "archived"
    expected_sha2 = hashlib.sha256(Path(res_ro["sealed"][0]["local_file"]).read_bytes()).hexdigest()
    verify_room = Room.open(ro_db_path)
    try:
        ans2 = verify_room.program_archive("[ap:SLDAY2]")
        assert ans2["ok"] is True
        assert ans2["data"]["archive_path"] == res_ro["sealed"][0]["local_file"]
        assert ans2["data"]["archive_sha256"] == expected_sha2
        assert ans2["data"]["basis"] == "confirmed_delete"
        assert ans2["data"]["observed_by"] == "job:oc-archive-daily"
    finally:
        verify_room.store.close()
