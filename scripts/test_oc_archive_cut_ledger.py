"""Unit 7 checkpoint 7c+7d tests for U7-P3 strict cuts.jsonl ledger, 6-step crash-safe repair, and --record-receipt."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_archive_cut as C


PROG = "[ap:PROG01]"


def run(coro):
    return asyncio.run(coro)


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3")
    state_schema.ensure(store)
    return store


def _seed_primary(store: Store, sid: str = "cc-22222222-2222-2222-2222-222222222221") -> dict[str, str]:
    secret = "primary-secret"
    sha = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, 'full', 'Demo', 100.0, 'ses_init', NULL,
                NULL, NULL, NULL, NULL, NULL, NULL,
                'open', NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (PROG,),
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, 'claude', NULL, NULL, NULL, 'manager',
                'm', NULL, NULL, NULL,
                1, 100, 200, 'boot-1', ?,
                NULL, NULL, 'role:primary', 1, 1, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid, sha),
        )
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": "1",
        "CC_CONTEXT_BINDING": secret,
    }


class FakeWF:
    def __init__(self, handlers: dict[tuple[str, str], Any]) -> None:
        self.handlers = handlers
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        spec = self.handlers.get((family, verb))
        if callable(spec):
            spec = spec(params)
        if isinstance(spec, Exception):
            raise spec
        return json.dumps(spec if spec is not None else {"success": True})


def test_append_is_one_fsynced_line(tmp_path: Path, monkeypatch) -> None:
    ledger = tmp_path / "cuts.jsonl"
    writes: list[bytes] = []
    fsynced: list[int] = []

    orig_write = os.write
    orig_fsync = os.fsync

    def spy_write(fd, data):
        writes.append(bytes(data))
        return orig_write(fd, data)

    def spy_fsync(fd):
        fsynced.append(fd)
        return orig_fsync(fd)

    monkeypatch.setattr(os, "write", spy_write)
    monkeypatch.setattr(os, "fsync", spy_fsync)

    rec = C.ledger_append({"event": "cut", "dock": "u-d1", "frozen_roots": ["u-r1"]}, path=ledger)
    assert len(writes) == 1
    assert writes[0].endswith(b"\n")
    assert writes[0].count(b"\n") == 1
    assert len(fsynced) == 1
    assert json.loads(writes[0].decode("utf-8"))["dock"] == "u-d1"
    assert rec["event"] == "cut"


def test_absent_ledger_is_zero_receipts_and_oserror_is_loud(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.jsonl"
    assert C.ledger_read(missing) == []

    # A directory where a file is expected raises OSError loudly (never coerced to []).
    as_dir = tmp_path / "a-dir"
    as_dir.mkdir()
    with pytest.raises(OSError):
        C.ledger_read(as_dir)


def test_malformed_line_refuses_ledger_malformed(tmp_path: Path) -> None:
    ledger = tmp_path / "cuts.jsonl"
    line1 = b'{"event":"cut","dock":"d1"}\n'
    bad = b'["not-an-object"]\n'
    ledger.write_bytes(line1 + bad)

    with pytest.raises(C.LedgerMalformedError) as exc:
        C.ledger_read(ledger)
    assert exc.value.code == "ledger_malformed"
    assert exc.value.line == 2
    assert exc.value.offset == len(line1)


def test_torn_tail_refuses_ledger_torn_tail(tmp_path: Path) -> None:
    ledger = tmp_path / "cuts.jsonl"
    line1 = b'{"event":"cut","dock":"d1"}\n'
    torn = b'{"event":"cut","dock":"d2"'
    ledger.write_bytes(line1 + torn)

    with pytest.raises(C.LedgerTornTailError) as exc:
        C.ledger_read(ledger)
    assert exc.value.code == "ledger_torn_tail"
    assert exc.value.offset == len(line1)


def test_append_refuses_when_last_byte_is_not_newline(tmp_path: Path) -> None:
    ledger = tmp_path / "cuts.jsonl"
    before = b'{"event":"cut","dock":"d1"}'
    ledger.write_bytes(before)

    with pytest.raises(C.LedgerTornTailError) as exc:
        C.ledger_append({"event": "delete", "dock": "d1"}, path=ledger)
    assert exc.value.code == "ledger_torn_tail"
    assert ledger.read_bytes() == before


def test_append_bearing_acts_refuse_damage_before_any_effect(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        ledger = tmp_path / "cuts.jsonl"
        ledger.write_bytes(b'{"event":"cut"}\nbroken-json\n')

        wf = FakeWF({})
        # 1) apply_cut --apply refuses before any Workflowy call.
        with pytest.raises(C.LedgerMalformedError):
            run(C.apply_cut(
                wf, PROG, ["[ap:P1]"], target="u-dock",
                apply=True, room=room, store=store, env=env, ledger=ledger,
            ))
        assert wf.calls == []

        # 2) export_cut_dock --apply refuses before any Workflowy call.
        with pytest.raises(C.LedgerMalformedError):
            run(C.export_cut_dock(wf, "u-dock", apply=True, store=store, env=env, ledger=ledger))
        assert wf.calls == []

        # 3) record_receipt --apply refuses before any Workflowy call.
        with pytest.raises(C.LedgerMalformedError):
            run(C.record_receipt(wf, "u-dock", "cut.json", apply=True, store=store, env=env, ledger=ledger))
        assert wf.calls == []

        # 4) run_attestation refuses on damaged ledger.
        class Args:
            program = PROG
            attest_dock = "u-dock"
            attest_snapshot = str(tmp_path / "snap.json")
            attest_apply = True

        with pytest.raises(C.LedgerMalformedError):
            C.run_attestation(Args, ledger=ledger)
    finally:
        store.close()


def test_repair_moves_each_damaged_piece_to_its_named_side_file_and_records_repair(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        ledger = tmp_path / "cuts.jsonl"
        good = b'{"event":"cut","dock":"d1"}\n'
        bad = b'corrupt line\n'
        torn = b'{"event":"delete","dock":"d1"'
        ledger.write_bytes(good + bad + torn)

        dry = C.ledger_repair(apply=False, path=ledger)
        assert dry["repaired"] is False
        assert len(dry["damaged"]) == 2
        assert ledger.read_bytes() == good + bad + torn

        done = C.ledger_repair(apply=True, path=ledger, store=store, env=env)
        assert done["repaired"] is True

        bad_sha = hashlib.sha256(bad).hexdigest()
        torn_sha = hashlib.sha256(torn).hexdigest()
        side_bad = tmp_path / f"cuts.jsonl.malformed-{len(good)}-{bad_sha}"
        side_torn = tmp_path / f"cuts.jsonl.torn-{len(good) + len(bad)}-{torn_sha}"
        assert side_bad.read_bytes() == bad
        assert side_torn.read_bytes() == torn

        events = C.ledger_read(ledger)
        assert len(events) == 2
        assert events[0] == {"event": "cut", "dock": "d1"}
        assert events[1]["event"] == "repair"
        assert events[1]["by"] == env["CC_CONTEXT_EXECUTION_ID"]
        assert [p["file"] for p in events[1]["pieces"]] == [side_bad.name, side_torn.name]
    finally:
        store.close()


def test_repair_stopped_before_replace_keeps_ledger_and_retry_writes_no_second_copy(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        ledger = tmp_path / "cuts.jsonl"
        good = b'{"event":"cut","dock":"d1"}\n'
        torn = b'{"event":"broken"'
        original = good + torn
        ledger.write_bytes(original)

        def fail_after_step4(step: int) -> None:
            if step == 4:
                raise RuntimeError("simulated crash before replace")

        with pytest.raises(RuntimeError, match="simulated crash"):
            C.ledger_repair(apply=True, path=ledger, store=store, env=env, _step_hook=fail_after_step4)

        # Ledger still holds exact original bytes, and side file already exists durably.
        assert ledger.read_bytes() == original
        torn_sha = hashlib.sha256(torn).hexdigest()
        side = tmp_path / f"cuts.jsonl.torn-{len(good)}-{torn_sha}"
        assert side.read_bytes() == torn
        side_inode = side.stat().st_ino

        # Retry succeeds, reuses exact side file without creating any second copy.
        done = C.ledger_repair(apply=True, path=ledger, store=store, env=env)
        assert done["repaired"] is True
        assert side.stat().st_ino == side_inode
        side_files = [p.name for p in tmp_path.iterdir() if ".torn-" in p.name]
        assert side_files == [side.name]
    finally:
        store.close()


def test_repair_refuses_conflicting_side_file(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        ledger = tmp_path / "cuts.jsonl"
        good = b'{"event":"cut","dock":"d1"}\n'
        torn = b'{"event":"partial"'
        ledger.write_bytes(good + torn)

        torn_sha = hashlib.sha256(torn).hexdigest()
        side = tmp_path / f"cuts.jsonl.torn-{len(good)}-{torn_sha}"
        side.write_bytes(b"DIFFERENT BYTES")

        with pytest.raises(C.LedgerRepairConflictError) as exc:
            C.ledger_repair(apply=True, path=ledger, store=store, env=env)
        assert exc.value.code == "ledger_repair_conflict"
        assert ledger.read_bytes() == good + torn
        assert side.read_bytes() == b"DIFFERENT BYTES"
    finally:
        store.close()


def test_repair_fsyncs_directory_after_side_file_links_and_before_replace(tmp_path: Path, monkeypatch) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        ledger = tmp_path / "cuts.jsonl"
        ledger.write_bytes(b'{"event":"cut"}\nbroken\n')

        order: list[str] = []
        orig_link = os.link
        orig_replace = os.replace
        orig_fsync_dir = C._fsync_dir

        def spy_link(src, dst):
            order.append("link")
            return orig_link(src, dst)

        def spy_fsync_dir(d):
            order.append("fsync_dir")
            return orig_fsync_dir(d)

        def spy_replace(src, dst):
            order.append("replace")
            return orig_replace(src, dst)

        monkeypatch.setattr(os, "link", spy_link)
        monkeypatch.setattr(C, "_fsync_dir", spy_fsync_dir)
        monkeypatch.setattr(os, "replace", spy_replace)

        C.ledger_repair(apply=True, path=ledger, store=store, env=env)
        assert order == ["link", "fsync_dir", "replace", "fsync_dir"]
    finally:
        store.close()


def test_repair_interrupted_at_each_step_resumes_from_ledger_bytes_and_exact_names(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        good = b'{"event":"cut","dock":"d1"}\n'
        bad = b'bad-json\n'

        for crash_step in (1, 2, 3, 4, 5):
            sub = tmp_path / f"case-{crash_step}"
            sub.mkdir()
            ledger = sub / "cuts.jsonl"
            ledger.write_bytes(good + bad)

            def hook(step: int, target_step: int = crash_step) -> None:
                if step == target_step:
                    raise RuntimeError(f"crash at step {step}")

            with pytest.raises(RuntimeError, match=f"crash at step {crash_step}"):
                C.ledger_repair(apply=True, path=ledger, store=store, env=env, _step_hook=hook)

            # Next repair resumes cleanly from ledger bytes and exact side-file names.
            res = C.ledger_repair(apply=True, path=ledger, store=store, env=env)
            if crash_step == 5:
                # Replace already committed before crash at step 5 -> clean ledger, no-op!
                assert res["repaired"] is False
            else:
                assert res["repaired"] is True

            events = C.ledger_read(ledger)
            assert [e["event"] for e in events] == ["cut", "repair"]
            bad_sha = hashlib.sha256(bad).hexdigest()
            side = sub / f"cuts.jsonl.malformed-{len(good)}-{bad_sha}"
            assert side.read_bytes() == bad
            # No leftover temp files remain after clean completion.
            assert not any(".repair-tmp-" in p.name or p.name.endswith(".repair-new") for p in sub.iterdir())
    finally:
        store.close()


def test_record_receipt_requires_archived_and_archives_list_naming_the_file(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        ledger = tmp_path / "cuts.jsonl"

        # Live (not archived) dock refuses.
        wf_live = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): {"success": True, "root": {"id": "u-d1", "name": "Dock", "note": "", "parent_id": "p"}},
        })
        with pytest.raises(C.CutRefused) as exc1:
            run(C.record_receipt(wf_live, "[ap:DOCK01]", "cut.json", apply=True, store=store, env=env, ledger=ledger))
        assert exc1.value.code == "dock_not_archived"
        assert not ledger.exists()

        # Archived dock but archives.list does NOT name the file -> refuses.
        wf_missing_file = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): {
                "success": True,
                "root": {"id": "u-d1", "name": "Dock", "note": "", "parent_id": "p"},
                "archived": [{
                    "handle": "[ap:DOCK01]",
                    "uuid": "u-d1",
                    "archive_file": "E:\\Library\\workflowy\\other.json",
                    "archive_root": "u-d1",
                }],
            },
            ("system", "archives.list"): {
                "success": True,
                "files": [{"file": "other.json", "root_id": "u-d1", "state": "active"}],
            },
        })
        with pytest.raises(C.CutRefused) as exc2:
            run(C.record_receipt(wf_missing_file, "[ap:DOCK01]", "cut.json", apply=True, store=store, env=env, ledger=ledger))
        assert exc2.value.code == "archive_file_not_listed"
        assert not ledger.exists()
    finally:
        store.close()


def test_record_receipt_writes_delete_attested_pairing_only(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        ledger = tmp_path / "cuts.jsonl"
        entry = {"file": "cut-dock.json", "root_id": "u-d1", "state": "active"}
        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): {
                "success": True,
                "root": {"id": "u-d1", "name": "Dock", "note": "", "parent_id": "p"},
                "archived": [{
                    "handle": "[ap:DOCK01]",
                    "uuid": "u-d1",
                    "archive_file": "E:\\Library\\workflowy\\cut-dock.json",
                    "archive_root": "u-d1",
                }],
            },
            ("system", "archives.list"): {"success": True, "files": [entry]},
        })
        res = run(C.record_receipt(wf, "[ap:DOCK01]", "cut-dock.json", apply=True, store=store, env=env, ledger=ledger))
        assert res["apply"] is True
        events = C.ledger_read(ledger)
        assert len(events) == 1
        ev = events[0]
        assert ev["event"] == "delete-attested"
        assert ev["dock"] == "u-d1"
        assert ev["file"] == "cut-dock.json"
        assert ev["by"] == env["CC_CONTEXT_EXECUTION_ID"]
        assert ev["basis"] == {"archived": True, "archives_list": entry}
    finally:
        store.close()


def test_no_working_lane_and_no_tmp_lock() -> None:
    source = Path(C.__file__).read_text(encoding="utf-8")
    assert "working_lane" not in source
    assert "oc_archive_cut.lock" not in source
    assert "fcntl" not in source
