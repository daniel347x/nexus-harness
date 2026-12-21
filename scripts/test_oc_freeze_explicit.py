"""Unit 7 checkpoint 7b tests for U7-P2 explicit oc_freeze and sweep deletion."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
from typing import Any

import pytest

from engine.identity import IdentityRefused
from engine.room import Room
from engine.state import StateRefused, schema as state_schema
from engine.store import Store
import oc_export
import oc_freeze as F


PROG = "[ap:PROG01]"


def run(coro):
    return asyncio.run(coro)


class FakeWorkflowy:
    """Recorded NEXUS tool double returning configured JSON replies per (family, verb)."""

    def __init__(self, responses: dict[tuple[str, str], Any]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        spec = self.responses.get((family, verb))
        if callable(spec):
            spec = spec(params)
        if isinstance(spec, Exception):
            raise spec
        if isinstance(spec, str):
            return spec
        if spec is None:
            return json.dumps({"success": True})
        return json.dumps(spec)


def _ping_ok(version: int = 1, unconditional: bool = True) -> dict[str, Any]:
    return {
        "ok": True,
        "capabilities": {
            "node.delete.verified_export": {
                "version": version,
                "unconditional": unconditional,
                "rules": ["pinned_target", "export_mismatch"],
            }
        },
    }


def _status_clean(frozen_roots: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "success": True,
        "register": {"readable": True, "path": "/tmp/register.json"},
        "frozen_roots": list(frozen_roots or []),
        "registered_without_mark": [],
        "enclosing_frozen_roots": [],
        "pins": [],
        "release": None,
    }


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    return store


def _seed_program(store: Store, pid: str = PROG, *, title: str = "Demo Program", lifecycle: str = "open") -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, 'full', ?, 100.0, 'ses_init', NULL,
                NULL, NULL, NULL, NULL, NULL, NULL,
                ?, NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, title, lifecycle),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "claude",
    generation: int | None = 1,
    binding_secret: str | None = "sec-1",
    live_state: str = "running",
    stop_act_generation: int | None = None,
) -> None:
    binding_sha = hashlib.sha256(binding_secret.encode("utf-8")).hexdigest() if binding_secret else None
    # [ap:40QKKD] rev 5 §2.1: close_requested_at/close_requested_by retired; seed live_state and stop_act_generation.
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, live_state, stop_act_generation,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, ?, NULL, NULL, NULL, 'worker',
                NULL, NULL, NULL, NULL,
                ?, NULL, NULL, ?, ?,
                NULL, NULL, NULL, NULL, 0, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, ?, ?,
                NULL, 'freestanding', NULL, ?, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (
                sid,
                engine,
                generation,
                "boot-1" if engine != "opencode" else None,
                binding_sha,
                live_state,
                stop_act_generation,
                "/tmp/run" if engine != "opencode" else None,
            ),
        )


def test_no_sweep():
    scripts_dir = Path(F.__file__).resolve().parent
    assert not (scripts_dir / "oc_freeze_sweep.py").exists()
    assert not (scripts_dir / "test_oc_freeze_sweep.py").exists()
    assert not (scripts_dir / "test_oc_freeze.py").exists()
    for retired in (
        "mark_quietly",
        "placement",
        "activity",
        "work_days",
        "program_facts",
        "live_sockets",
        "socket_overlap",
        "default_by",
        "window_settings",
        "read_rows",
    ):
        assert not hasattr(F, retired), f"retired symbol {retired} must not exist on oc_freeze"


def test_loud_writer_freeze_node_reports_refusal_never_swallows():
    ok_freeze = {"success": True, "detail": {"frozen": [{"handle": "[ap:ITEM01]", "root": "u1"}], "refused": []}}
    ok_pin = {"success": True, "detail": {"pinned": [{"handle": "[ap:ITEM01]", "node": "u1"}], "refused": []}}
    wf_ok = FakeWorkflowy({("node", "freeze"): ok_freeze, ("node", "pin"): ok_pin})

    got_f = run(F.freeze_node(wf_ok, "[ap:ITEM01]", actor="cc-actor", reason="write_once", basis_ref="[ap:REF001]"))
    assert got_f == ok_freeze
    assert wf_ok.calls[0] == (
        "node",
        "freeze",
        {"handles": ["[ap:ITEM01]"], "basis": "write_once", "basis_ref": "[ap:REF001]", "by": "cc-actor"},
    )

    got_p = run(F.pin_node(wf_ok, "[ap:ITEM01]", actor="cc-actor", reason="active halt"))
    assert got_p == ok_pin
    assert wf_ok.calls[1] == (
        "node",
        "pin",
        {"handles": ["[ap:ITEM01]"], "reason": "active halt", "by": "cc-actor"},
    )

    # Daemon refusal in detail.refused raises FreezeRefused loudly.
    wf_refused = FakeWorkflowy({
        ("node", "freeze"): {
            "success": False,
            "detail": {"frozen": [], "refused": [{"handle": "[ap:ITEM01]", "reason": "pinned_target"}]},
        },
        ("node", "pin"): {
            "success": False,
            "detail": {"pinned": [], "refused": [{"handle": "[ap:ITEM01]", "reason": "frozen_target"}]},
        },
    })
    with pytest.raises(F.FreezeRefused, match="pinned_target"):
        run(F.freeze_node(wf_refused, "[ap:ITEM01]", actor="cc-actor", reason="write_once"))
    with pytest.raises(F.FreezeRefused, match="frozen_target"):
        run(F.pin_node(wf_refused, "[ap:ITEM01]", actor="cc-actor", reason="keep open"))

    # unknown_operation propagates FreezeUnavailable loudly.
    wf_unavail = FakeWorkflowy({
        ("node", "freeze"): {"success": False, "error": {"code": F.UNKNOWN_VERB, "message": "no verb"}},
        ("node", "pin"): {"success": False, "error": {"code": F.UNKNOWN_VERB, "message": "no verb"}},
    })
    with pytest.raises(F.FreezeUnavailable):
        run(F.freeze_node(wf_unavail, "[ap:ITEM01]", actor="cc-actor", reason="write_once"))
    with pytest.raises(F.FreezeUnavailable):
        run(F.pin_node(wf_unavail, "[ap:ITEM01]", actor="cc-actor", reason="keep open"))

    # Malformed reply and transport failure propagate loudly, never swallowed.
    wf_bad = FakeWorkflowy({
        ("node", "freeze"): "not-json",
        ("node", "pin"): OSError("connection dropped"),
    })
    with pytest.raises(RuntimeError, match="unreadable reply"):
        run(F.freeze_node(wf_bad, "[ap:ITEM01]", actor="cc-actor", reason="write_once"))
    with pytest.raises(OSError, match="connection dropped"):
        run(F.pin_node(wf_bad, "[ap:ITEM01]", actor="cc-actor", reason="keep open"))

    # Blank handle, actor, or reason refuses with ValueError before any call.
    wf_empty = FakeWorkflowy({})
    with pytest.raises(ValueError):
        run(F.freeze_node(wf_empty, "[ap:ITEM01]", actor="", reason="write_once"))
    with pytest.raises(ValueError):
        run(F.pin_node(wf_empty, "[ap:ITEM01]", actor="cc-actor", reason="   "))
    assert wf_empty.calls == []


def test_no_marked_ids_or_conductor_history_tag_title_parsing(tmp_path):
    for retired in (
        "marked_ids",
        "is_conductor_history",
        "CONDUCTOR_HISTORY",
        "is_working_notes",
        "fixture_marks",
        "control_records",
        "placement",
    ):
        assert not hasattr(F, retired), f"{retired} must be absent from oc_freeze"

    source = Path(F.__file__).resolve().read_text(encoding="utf-8")
    for token in ("marked_ids", "is_conductor_history", "CONDUCTOR_HISTORY", "is_working_notes"):
        assert token not in source

    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_ok", engine="opencode", generation=None, binding_secret=None)
        wf = FakeWorkflowy({
            ("node", "freeze"): {"success": True, "detail": {"frozen": [{"handle": "[ap:WNOTES]", "root": "u1"}], "refused": []}},
        })
        args = argparse.Namespace(command="freeze", handles=["[ap:WNOTES]"], basis="accepted", basis_ref=None)
        rc = run(F.run(args, wf, store=store, env={"OPENCODE_SESSION_ID": "ses_ok"}))
    finally:
        store.close()

    assert rc == 0
    assert [c[:2] for c in wf.calls] == [("node", "freeze")]
    assert wf.calls[0][2]["by"] == "ses_ok"


@pytest.mark.parametrize(
    "ping_reply",
    [
        {"ok": True},
        {"ok": True, "capabilities": {}},
        {"ok": True, "capabilities": {"node.delete.verified_export": {"version": 0, "unconditional": True}}},
        {"ok": True, "capabilities": {"node.delete.verified_export": {"version": True, "unconditional": True}}},
        {"ok": True, "capabilities": {"node.delete.verified_export": {"version": 1, "unconditional": False}}},
        {"ok": True, "capabilities": {"node.delete.verified_export": {"version": 1}}},
        {"ok": False, "capabilities": {"node.delete.verified_export": {"version": 1, "unconditional": True}}},
        "not-json",
    ],
)
def test_archive_delete_gates_on_system_ping_verified_export_capability_version_ge_1(
    monkeypatch, tmp_path, ping_reply
):
    export_file = tmp_path / "export.json"
    export_file.write_text("{}", encoding="utf-8")

    async def ok_checkpoint(wf, handle, *, archive=None, reason=None):
        return None

    monkeypatch.setattr(oc_export, "checkpoint", ok_checkpoint)

    wf = FakeWorkflowy({("system", "ping"): ping_reply})
    with pytest.raises(F.ArchiveRefused, match="nexus_unconditional_verified_export_required"):
        run(F.archive_delete(wf, "[ap:TARGET]", export=str(export_file)))
    assert all(verb != "delete" for _fam, verb, _p in wf.calls)
    assert export_file.exists()

    # Positive admission when version >= 1 and unconditional is True.
    wf_ok = FakeWorkflowy({
        ("system", "ping"): _ping_ok(version=1, unconditional=True),
        ("node", "freeze.status"): _status_clean(),
        ("node", "delete"): {"success": True},
    })
    reply = run(F.archive_delete(wf_ok, "[ap:TARGET]", export=str(export_file)))
    assert reply == {"success": True}
    assert [c[:2] for c in wf_ok.calls] == [
        ("system", "ping"),
        ("node", "freeze.status"),
        ("node", "delete"),
    ]
    assert wf_ok.calls[2][2] == {"node_handle": "[ap:TARGET]", "verified_export": str(export_file)}


@pytest.mark.parametrize(
    "code,extra",
    [
        ("frozen_target", {"rule": "export_mismatch"}),
        ("pinned_target", {"rule": "pinned_target"}),
        ("export_mismatch", {"rule": "export_mismatch"}),
        (F.UNKNOWN_PARAMETER, {}),
        (F.UNKNOWN_VERB, {}),
    ],
)
def test_archive_delete_maps_frozen_target_pinned_target_and_export_mismatch_to_refusal(
    monkeypatch, tmp_path, code, extra
):
    export_file = tmp_path / "verified.json"
    export_file.write_text('{"verified": true}', encoding="utf-8")

    async def ok_checkpoint(wf, handle, *, archive=None, reason=None):
        return None

    monkeypatch.setattr(oc_export, "checkpoint", ok_checkpoint)

    wf = FakeWorkflowy({
        ("system", "ping"): _ping_ok(),
        ("node", "freeze.status"): _status_clean(),
        ("node", "delete"): {
            "success": False,
            "error": {"code": code, "message": "daemon refused delete", "extra": extra},
        },
    })
    with pytest.raises(F.ArchiveRefused) as exc_info:
        run(F.archive_delete(wf, "[ap:TARGET]", export=str(export_file)))
    assert code in str(exc_info.value)
    if extra.get("rule"):
        assert extra["rule"] in str(exc_info.value)
    # Kept on disk and never retried without verified_export.
    assert export_file.exists()
    delete_calls = [p for fam, verb, p in wf.calls if (fam, verb) == ("node", "delete")]
    assert len(delete_calls) == 1
    assert delete_calls[0]["verified_export"] == str(export_file)


def test_archive_delete_refuses_pins_and_register_mismatch(monkeypatch, tmp_path):
    export_file = tmp_path / "verified.json"
    export_file.write_text("{}", encoding="utf-8")

    async def ok_checkpoint(wf, handle, *, archive=None, reason=None):
        return None

    monkeypatch.setattr(oc_export, "checkpoint", ok_checkpoint)

    cases = [
        (
            {
                ("system", "ping"): _ping_ok(),
                ("node", "freeze.status"): {**_status_clean(), "pins": [{"node": "u-pin"}]},
            },
            "pinned_target",
        ),
        (
            {
                ("system", "ping"): _ping_ok(),
                ("node", "freeze.status"): {**_status_clean(), "registered_without_mark": [{"root": "u-unmarked"}]},
            },
            "freeze_register_mismatch",
        ),
        (
            {
                ("system", "ping"): _ping_ok(),
                ("node", "freeze.status"): {**_status_clean(), "register": {"readable": False, "path": "/x"}},
            },
            "unreadable",
        ),
        (
            {
                ("system", "ping"): _ping_ok(),
                ("node", "freeze.status"): _status_clean(frozen_roots=[{"root": "root-1"}]),
                ("node", "freeze.verify"): {
                    "success": True,
                    "results": [{"root": "root-1", "answer": "changed"}],
                },
            },
            "freeze.verify",
        ),
    ]
    for responses, expected in cases:
        wf = FakeWorkflowy(responses)
        with pytest.raises(F.ArchiveRefused, match=expected):
            run(F.archive_delete(wf, "[ap:TARGET]", export=str(export_file)))
        assert all(verb != "delete" for _fam, verb, _p in wf.calls)

    # Checkpoint failure refuses before node.delete.
    async def fail_checkpoint(wf, handle, *, archive=None, reason=None):
        raise RuntimeError("git lock busy")

    monkeypatch.setattr(oc_export, "checkpoint", fail_checkpoint)
    wf_ckpt = FakeWorkflowy({
        ("system", "ping"): _ping_ok(),
        ("node", "freeze.status"): _status_clean(frozen_roots=[{"root": "root-1"}]),
        ("node", "freeze.verify"): {
            "success": True,
            "results": [{"root": "root-1", "answer": "equal"}],
        },
    })
    with pytest.raises(F.ArchiveRefused, match="checkpoint failed"):
        run(F.archive_delete(wf_ckpt, "[ap:TARGET]", export=str(export_file)))
    assert all(verb != "delete" for _fam, verb, _p in wf_ckpt.calls)


def test_archive_delete_requires_verified_export():
    wf = FakeWorkflowy({})
    with pytest.raises(TypeError):
        run(F.archive_delete(wf, "[ap:TARGET]"))  # type: ignore[call-arg]
    for bad in (None, "", "   "):
        with pytest.raises(F.ArchiveRefused, match="verified_export_required"):
            run(F.archive_delete(wf, "[ap:TARGET]", export=bad))
    assert wf.calls == []


def test_actor_from_identity_only(tmp_path):
    source = Path(F.__file__).resolve().read_text(encoding="utf-8")
    assert "--by" not in source
    assert "--via" not in source

    store = _open_store(tmp_path)
    try:
        _seed_session(store, "cc-open", engine="claude", generation=2, binding_secret="cc-secret")
        _seed_session(store, "agy-open", engine="antigravity", generation=3, binding_secret="agy-secret")
        _seed_session(store, "ses_open", engine="opencode", generation=None, binding_secret=None)
        _seed_session(
            store,
            "cc-stopped",
            engine="claude",
            generation=1,
            binding_secret="stopped-secret",
            live_state="stopped",
            stop_act_generation=1,
        )

        # Valid attested Claude, Neon, and OpenCode sessions succeed and supply exact actor as `by`.
        # [ap:40QKKD] rev 5 §1.1 B C1 / §2.1 / §4.1: close_requested retired from check_caller;
        # a stopped session with valid generation and binding remains an attested caller.
        wf = FakeWorkflowy({
            ("node", "freeze"): {"success": True, "detail": {"frozen": [], "refused": []}},
            ("node", "unfreeze"): {"success": True, "detail": {"thawed": [], "refused": []}},
            ("node", "pin"): {"success": True, "detail": {"pinned": [], "refused": []}},
            ("node", "unpin"): {"success": True, "detail": {"unpinned": [], "refused": []}},
            ("node", "freeze.release"): {"success": True, "event": "release", "program": PROG, "at": "2026-12-15T00:00:00Z"},
        })
        cc_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-open",
            "CC_CONTEXT_GENERATION": "2",
            "CC_CONTEXT_BINDING": "cc-secret",
        }
        agy_env = {
            "AGY_CONTEXT_EXECUTION_ID": "agy-open",
            "AGY_CONTEXT_GENERATION": "3",
            "AGY_CONTEXT_BINDING": "agy-secret",
        }
        oc_env = {"OPENCODE_SESSION_ID": "ses_open"}
        stopped_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-stopped",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "stopped-secret",
        }

        assert run(F.run(argparse.Namespace(command="freeze", handles=["[ap:A]"], basis="accepted", basis_ref=None), wf, store=store, env=cc_env)) == 0
        assert run(F.run(argparse.Namespace(command="unfreeze", handles=["[ap:A]"], reason="reopen"), wf, store=store, env=agy_env)) == 0
        assert run(F.run(argparse.Namespace(command="pin", handles=["[ap:A]"], reason="keep"), wf, store=store, env=oc_env)) == 0
        assert run(F.run(argparse.Namespace(command="unpin", handles=["[ap:A]"], reason="done"), wf, store=store, env=cc_env)) == 0
        assert run(F.run(argparse.Namespace(command="release", program="prog01", reason="parked", revoke=False, json=False), wf, store=store, env=agy_env)) == 0
        assert run(F.run(argparse.Namespace(command="freeze", handles=["[ap:A]"], basis="accepted", basis_ref=None), wf, store=store, env=stopped_env)) == 0

        assert [c[2]["by"] for c in wf.calls] == ["cc-open", "agy-open", "ses_open", "cc-open", "agy-open", "cc-stopped"]
        assert wf.calls[4][2]["program"] == PROG

        # Unattested callers refuse with ZERO NEXUS calls.
        wf_none = FakeWorkflowy({})
        args = argparse.Namespace(command="freeze", handles=["[ap:A]"], basis="accepted", basis_ref=None)

        with pytest.raises(IdentityRefused):
            run(F.run(args, wf_none, store=store, env={}))
        with pytest.raises(IdentityRefused):
            run(F.run(args, wf_none, store=store, env={"CC_CONTEXT_EXECUTION_ID": "cc-open", "OPENCODE_SESSION_ID": "ses_open"}))
        with pytest.raises(StateRefused, match="no_session_row"):
            run(F.run(args, wf_none, store=store, env={"OPENCODE_SESSION_ID": "ses_missing"}))
        with pytest.raises(StateRefused, match="stale_generation"):
            run(
                F.run(
                    args,
                    wf_none,
                    store=store,
                    env={
                        "CC_CONTEXT_EXECUTION_ID": "cc-open",
                        "CC_CONTEXT_GENERATION": "99",
                        "CC_CONTEXT_BINDING": "cc-secret",
                    },
                )
            )
        with pytest.raises(StateRefused, match="binding_mismatch"):
            run(
                F.run(
                    args,
                    wf_none,
                    store=store,
                    env={
                        "AGY_CONTEXT_EXECUTION_ID": "agy-open",
                        "AGY_CONTEXT_GENERATION": "3",
                        "AGY_CONTEXT_BINDING": "wrong-secret",
                    },
                )
            )
        assert wf_none.calls == []
    finally:
        store.close()


def test_frozen_report_uses_nexus_and_room_only(tmp_path, capsys):
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, title="Freeze Target", lifecycle="open")
        room = Room.over(store)
        wf = FakeWorkflowy({
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": True, "path": "/tmp/register.json"},
                "frozen_roots": [
                    {
                        "root": "u-normal",
                        "handle": "[ap:NORM01]",
                        "title": "Completed Unit",
                        "frozen_at": "2026-12-14T10:00:00Z",
                        "basis": "accepted",
                        "by": "cc-actor",
                    },
                    {
                        "root": "u-contested",
                        "handle": "[ap:CONT01]",
                        "title": "Contested Page",
                        "frozen_at": "2026-12-13T10:00:00Z",
                        "basis": "accepted",
                        "by": "cc-actor",
                        "contested": True,
                        "contest": {"event": "edit", "at": "2026-12-14T11:00:00Z", "verb": "node.edit"},
                    },
                ],
                "registered_without_mark": [
                    {
                        "root": "u-unmarked",
                        "handle": "[ap:UNMK01]",
                        "title": "Unmarked Root",
                        "frozen_at": "2026-12-12T10:00:00Z",
                        "basis": "accepted",
                        "by": "cc-actor",
                    }
                ],
                "pins": [{"handle": "[ap:PIN001]", "title": "Active Ledger"}],
                "release": None,
            }
        })
        data = run(F.frozen_report(wf, "prog01", room=room))
        assert [c[:2] for c in wf.calls] == [("node", "freeze.status")]
        assert data["program"] == PROG
        assert data["title"] == "Freeze Target"
        assert data["lifecycle"] == "open"
        assert data["problems"] == []
        assert len(data["roots"]) == 3
        assert any(r.get("unmarked") is True and r.get("handle") == "[ap:UNMK01]" for r in data["roots"])

        # Missing program in Room + unreadable register -> problems populated and CLI exits 1.
        wf_bad = FakeWorkflowy({
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": False, "path": "/tmp/bad.json"},
                "frozen_roots": [],
                "registered_without_mark": [],
                "pins": [],
                "release": None,
            }
        })
        args = argparse.Namespace(command="frozen", program="[ap:NOPE01]", all=False, json=True)
        rc = run(F.run(args, wf_bad, room=room))
        assert rc == 1
        out_json = json.loads(capsys.readouterr().out)
        assert len(out_json["problems"]) == 2
        assert [c[:2] for c in wf_bad.calls] == [("node", "freeze.status")]
    finally:
        store.close()


def test_oc_sh_routes_six_subcommands_to_oc_freeze(tmp_path):
    from test_published_source_fixture import write_bound_snapshot_manifest

    here = Path(F.__file__).resolve().parent
    snap = tmp_path / "snap"
    scripts = snap / "scripts"
    scripts.mkdir(parents=True)
    write_bound_snapshot_manifest(snap)
    (scripts / "oc.sh").write_text((here / "oc.sh").read_text(encoding="utf-8"), encoding="utf-8")
    (scripts / "_oc_cli_run.py").write_text((here / "_oc_cli_run.py").read_text(encoding="utf-8"), encoding="utf-8")
    (scripts / "_oc_wsl_env.sh").write_text("PY=python3\n", encoding="utf-8")
    (scripts / "oc_freeze.py").write_text("import sys, json\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    for name in ("freeze", "unfreeze", "frozen", "pin", "unpin", "release"):
        done = subprocess.run(
            ["bash", str(scripts / "oc.sh"), name, "[ap:X]", "--reason", "r"],
            capture_output=True,
            text=True,
            env={**os.environ, "OC_PY": "python3"},
        )
        assert json.loads(done.stdout) == [name, "[ap:X]", "--reason", "r"], done.stderr
    listing = subprocess.run(["bash", str(scripts / "oc.sh")], capture_output=True, text=True)
    assert "freeze also answers as: unfreeze, frozen, pin, unpin, release" in listing.stdout


def test_parser_rejects_by_and_via_and_keeps_prose_flags(tmp_path):
    """Calls oc_freeze.parser() -> oc_common.prose_flag (upstream blocked on Unit 9 oc_claude_view -> engine.meta)."""
    p = F.parser()
    for bad_argv in (
        ["freeze", "[ap:X]", "--basis", "b", "--by", "me"],
        ["unfreeze", "[ap:X]", "--reason", "r", "--by", "me"],
        ["pin", "[ap:X]", "--reason", "r", "--by", "me"],
        ["unpin", "[ap:X]", "--reason", "r", "--by", "me"],
        ["release", PROG, "--reason", "r", "--by", "Dan"],
        ["release", PROG, "--reason", "r", "--via", "app:desktop"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            p.parse_args(bad_argv)
        assert exc_info.value.code == 2

    reason_file = tmp_path / "reason.txt"
    reason_file.write_text("quoted $reason with `ticks`\n", encoding="utf-8")
    parsed = p.parse_args(["unfreeze", "[ap:X]", "--reason-file", str(reason_file)])
    assert parsed.reason == "quoted $reason with `ticks`"


def test_print_frozen_formats_anomalies_and_caps_without_work_days():
    """Calls oc_freeze.print_frozen() -> oc_common.cap_list (upstream blocked on Unit 9 oc_claude_view -> engine.meta)."""
    data = {
        "program": PROG,
        "title": "Freeze Target",
        "lifecycle": "open",
        "roots": [
            {
                "root": "u-normal",
                "handle": "[ap:NORM01]",
                "title": "Completed Unit",
                "frozen_at": "2026-12-14T10:00:00Z",
                "basis": "accepted",
                "by": "cc-actor",
            },
            {
                "root": "u-contested",
                "handle": "[ap:CONT01]",
                "title": "Contested Page",
                "frozen_at": "2026-12-13T10:00:00Z",
                "basis": "accepted",
                "by": "cc-actor",
                "contested": True,
                "contest": {"event": "edit", "at": "2026-12-14T11:00:00Z", "verb": "node.edit"},
            },
            {
                "root": "u-unmarked",
                "handle": "[ap:UNMK01]",
                "title": "Unmarked Root",
                "frozen_at": "2026-12-12T10:00:00Z",
                "basis": "accepted",
                "by": "cc-actor",
                "unmarked": True,
            },
        ],
        "pins": [{"handle": "[ap:PIN001]", "title": "Active Ledger"}],
        "release": None,
        "problems": [],
    }
    lines: list[str] = []
    F.print_frozen(data, out=lines.append)
    rendered = "\n".join(lines)
    assert "Freeze Target" in rendered
    assert "3 total · 1 normal · 2 need attention" in rendered
    assert "work days" not in rendered.lower()
    assert "[ap:PIN001]" in rendered
    assert rendered.index("[ap:CONT01]") < rendered.index("[ap:NORM01]")
    assert rendered.index("[ap:UNMK01]") < rendered.index("[ap:NORM01]")


def test_release_json_reply_uses_oc_seal_reply_and_attested_actor(tmp_path, capsys):
    """Calls oc_freeze.release_reply() -> oc_seal.Reply (upstream blocked on 7e oc_seal -> oc_seal_ledger)."""
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_mgr", engine="opencode", generation=None, binding_secret=None)
        args = argparse.Namespace(command="release", program=PROG, reason="Dan parked it", revoke=False, json=True)
        wf = FakeWorkflowy({
            ("node", "freeze.release"): {
                "success": True,
                "event": "release",
                "program": PROG,
                "at": "2026-12-15T00:00:00Z",
            }
        })
        rc = run(F.run(args, wf, store=store, env={"OPENCODE_SESSION_ID": "ses_mgr"}))
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        assert payload["result"] == "released"
        assert payload["via"] == "ses_mgr"
        assert payload["via"] != "manager"

        wf_empty = FakeWorkflowy({})
        rc_unatt = run(F.run(args, wf_empty, store=store, env={}))
        assert rc_unatt == 1
        err_payload = json.loads(capsys.readouterr().out)
        assert err_payload["ok"] is False
        assert err_payload["via"] == "unattested"
        assert err_payload["refusal"]["class"] == "unattested"
        assert wf_empty.calls == []
    finally:
        store.close()
