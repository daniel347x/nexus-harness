"""Targeted production-path tests for IPJAQ8 Stage 4 program-title declaration (rev 2 [ap:AG8RCT])."""
from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
import sys
from typing import Any

import pytest

import anchor_ids
import oc_program_titles
import oc_room
import oc_running
import workflowy_invocation
from engine.identity import IdentityRefused
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused, programs as state_programs, schema as state_schema
from engine.store import StateWakeSignalError, Store


def _make_state_db(tmp_path: Path, name: str = "stage4_titles.sqlite3") -> Path:
    db_path = tmp_path / name
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        # [ap:40QKKD] rev 5 §2.2: Room.programs/Room.seat read purges.
        purge_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_mgr_1', 'opencode', 'manager', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 'role:primary', 1, 1, 0, 'freestanding', 0, 100.0
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_former_mgr', 'opencode', 'manager', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 'role:primary', 0, 0, 0, 'freestanding', 0, 90.0
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_worker_1', 'opencode', 'worker', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, '[ap:OPEN01]', NULL, NULL, 0, 0, 'program', 1, 101.0
                )"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_lead_1', 'opencode', 'conductor', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, '[ap:OPEN01]', 'program:[ap:OPEN01]', 1, 1, 0, 'program', 0, 101.0
                )"""
            )
            # Carried (lifecycle=NULL), open, sealed, and pre-titled programs.
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:CARR01]', 'quick', NULL, NULL, NULL, NULL, NULL)"
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:OPEN01]', 'quick', NULL, 'open', '[]', 100.0, 'ses_mgr_1')"
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by, sealed_at, sealed_by) "
                "VALUES ('[ap:SEAL01]', 'quick', NULL, 'sealed', '[]', 100.0, 'ses_mgr_1', 120.0, 'ses_mgr_1')"
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:TITL01]', 'full', 'Already Named', 'open', '[]', 100.0, 'ses_mgr_1')"
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:EMPT01]', 'quick', '', 'open', '[]', 100.0, 'ses_mgr_1')"
            )
    return db_path


def _unique_resolve_payload(
    pid: str,
    name: str,
    *,
    uuid: str = "11111111-2222-3333-4444-555555555555",
    archived: bool = False,
    archive_name: str = "Manager Sessions 200-252",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    core = pid[4:-1]
    payload: dict[str, Any] = {
        "success": True,
        "match_count": 1,
        "candidates": [{"uuid": uuid, "name": name, "short": uuid[:8], "ap_id": pid}],
        "truncated": 0,
        "input_kind": "anchor_point",
        "resolved_ap_id": core,
        "resolved_uuid": uuid,
        "resolved_via": "anchor_point",
        "name": name,
        "short": uuid[:8],
        "uuid": uuid,
        "ap_id": pid,
    }
    if archived:
        payload["archive_warning"] = (
            f"⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY. Served read-only from export file ({archive_name})."
        )
        payload["archived"] = [
            {
                "handle": pid,
                "uuid": uuid,
                "archive_file": "manager-sessions-200-252.json",
                "archive_name": archive_name,
                "exported_at": "2026-11-01T00:00:00Z",
                "archive_root": "00000000-0000-0000-0000-000000000000",
            }
        ]
        payload["archive_elision"] = {"temporarily_loaded_notes": 0}
    if extra:
        payload.update(extra)
    return payload


class _FakeWorkflowy:
    """Async WorkflowyHTTP stub recording every (family, verb, params) call."""

    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True

    async def call(self, family: str, verb: str, params: dict[str, Any] | None = None):
        self.calls.append((family, verb, dict(params) if params is not None else None))
        result = self._handler(family, verb, params or {})
        if isinstance(result, BaseException):
            raise result
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 1. 0 / 1 / N anchor.point.resolve results (resolve_program_root)
# ---------------------------------------------------------------------------


def test_resolve_program_root_0_1_n_and_archive_provenance():
    pid_miss = "[ap:ZZZZZZ]"
    pid_dup = "[ap:0QN6MB]"
    pid_trunc = "[ap:TRNC01]"
    pid_live = "[ap:T9Z3NQ]"
    pid_arch = "[ap:7S7OUL]"
    pid_elided = "[ap:ELID01]"

    responses: dict[str, Any] = {
        pid_miss: {
            "success": True,
            "match_count": 0,
            "candidates": [],
            "truncated": 0,
            "input_kind": None,
            "resolved_ap_id": "ZZZZZZ",
            "hint": "no node carries [ap:ZZZZZZ]",
        },
        pid_dup: {
            "success": True,
            "match_count": 2,
            "candidates": [
                {"uuid": "08659ed2-0000-0000-0000-000000000001", "name": "[ap:0QN6MB] A", "short": "08659ed2", "ap_id": pid_dup},
                {"uuid": "f447d8b8-0000-0000-0000-000000000002", "name": "[ap:0QN6MB] B", "short": "f447d8b8", "ap_id": pid_dup},
            ],
            "truncated": 0,
            "input_kind": None,
            "resolved_ap_id": "0QN6MB",
            "candidates_via": "anchor_point",
        },
        pid_trunc: {
            "success": True,
            "match_count": 30,
            "candidates": [
                {"uuid": f"00000000-0000-0000-0000-{i:012d}", "short": f"{i:08x}", "ap_id": pid_trunc}
                for i in range(25)
            ],
            "truncated": 5,
            "candidates_via": "anchor_point",
        },
        pid_live: _unique_resolve_payload(
            pid_live,
            "[ap:T9Z3NQ] PROGRAM · Destination 2 #wfy-ns--local",
            uuid="21400791-0000-0000-0000-000000000001",
            archived=False,
        ),
        pid_arch: _unique_resolve_payload(
            pid_arch,
            "[ap:7S7OUL] 📦 ⚡ QUICK PROGRAM · Companion README #wfy-ns--local",
            uuid="50c8b8f8-0000-0000-0000-000000000001",
            archived=True,
            archive_name="Manager Sessions 200-252",
        ),
        pid_elided: _unique_resolve_payload(
            pid_elided,
            "[ap:ELID01] 📦 Live Box Program #wfy-ns--local",
            uuid="60c8b8f8-0000-0000-0000-000000000001",
            archived=False,
            extra={"archive_elision": {"temporarily_loaded_notes": 0}},
        ),
    }
    wf = _FakeWorkflowy(lambda _f, _v, p: responses[p["ap_id"]])

    async def _run():
        r_miss = await oc_program_titles.resolve_program_root(wf, pid_miss)
        r_dup = await oc_program_titles.resolve_program_root(wf, pid_dup)
        r_trunc = await oc_program_titles.resolve_program_root(wf, pid_trunc)
        r_live = await oc_program_titles.resolve_program_root(wf, pid_live)
        r_arch = await oc_program_titles.resolve_program_root(wf, pid_arch)
        r_elided = await oc_program_titles.resolve_program_root(wf, pid_elided)
        return r_miss, r_dup, r_trunc, r_live, r_arch, r_elided

    r_miss, r_dup, r_trunc, r_live, r_arch, r_elided = asyncio.run(_run())

    assert r_miss["status"] == "not_found"
    assert r_dup["status"] == "ambiguous"
    assert r_dup["match_count"] == 2
    assert r_dup["truncated"] == 0
    assert len(r_dup["candidates"]) == 2

    assert r_trunc["status"] == "ambiguous"
    assert r_trunc["match_count"] == 30
    assert len(r_trunc["candidates"]) == 25
    assert r_trunc["truncated"] == 5

    assert r_live == {
        "status": "ok",
        "uuid": "21400791-0000-0000-0000-000000000001",
        "name": "[ap:T9Z3NQ] PROGRAM · Destination 2 #wfy-ns--local",
        "archived": False,
        "ap_id": pid_live,
    }
    assert r_arch["status"] == "ok"
    assert r_arch["archived"] is True
    assert r_arch["name"] == "[ap:7S7OUL] 📦 ⚡ QUICK PROGRAM · Companion README #wfy-ns--local"
    assert "Manager Sessions 200-252" not in r_arch["name"]
    assert "ARCHIVED NODE" not in r_arch["name"]

    # View-wide archive_elision alone must NOT mark a live node archived.
    assert r_elided["status"] == "ok"
    assert r_elided["archived"] is False


# ---------------------------------------------------------------------------
# 2. Source-unavailable errors (zero fabrication of not_found / ambiguous)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_reply", "expected_code"),
    [
        (RuntimeError("connection refused"), None),
        (
            workflowy_invocation.WorkflowyErrorText(
                "daemon busy",
                error={"code": "coherence_barrier_active", "message": "ambiguous or not found"},
            ),
            "coherence_barrier_active",
        ),
        ("not json at all", None),
        ("[]", None),
        (
            {"success": False, "error": {"code": "operation_failed", "message": "ambiguous or not found"}},
            "operation_failed",
        ),
        (
            {"success": False, "error": {"code": "refresh_required", "message": "not found in cache"}},
            "refresh_required",
        ),
        ({"success": True, "match_count": None, "candidates": []}, None),
        ({"success": True, "match_count": "1", "candidates": []}, None),
        ({"success": True, "match_count": True, "candidates": []}, None),
        ({"success": True, "match_count": -1, "candidates": []}, None),
        ({"success": True, "match_count": 0, "candidates": [{"uuid": "u1"}]}, None),
        ({"success": True, "match_count": 2, "candidates": []}, None),
        ({"success": True, "match_count": 1, "candidates": []}, None),
        (
            {
                "success": True,
                "match_count": 1,
                "resolved_uuid": "u1",
                "uuid": "u2",
                "name": "[ap:ABC123] Hi",
                "resolved_via": "anchor_point",
                "ap_id": "[ap:ABC123]",
                "resolved_ap_id": "ABC123",
                "candidates": [{"uuid": "u1", "ap_id": "[ap:ABC123]"}],
            },
            None,
        ),
        (
            {
                "success": True,
                "match_count": 1,
                "resolved_uuid": "u1",
                "name": None,
                "resolved_via": "anchor_point",
                "ap_id": "[ap:ABC123]",
                "resolved_ap_id": "ABC123",
                "candidates": [{"uuid": "u1", "ap_id": "[ap:ABC123]"}],
            },
            None,
        ),
        (
            {
                "success": True,
                "match_count": 1,
                "resolved_uuid": "u1",
                "name": "[ap:ABC123] Hi",
                "resolved_via": None,
                "ap_id": "[ap:ABC123]",
                "resolved_ap_id": "ABC123",
                "candidates": [{"uuid": "u1", "ap_id": "[ap:ABC123]"}],
            },
            None,
        ),
        (
            {
                "success": True,
                "match_count": 1,
                "resolved_uuid": "u1",
                "name": "[ap:ABC123] Hi",
                "resolved_via": "anchor_point",
                "ap_id": None,
                "resolved_ap_id": "ABC123",
                "candidates": [{"uuid": "u1", "ap_id": "[ap:ABC123]"}],
            },
            None,
        ),
    ],
)
def test_resolve_program_root_source_unavailable_never_fabricates(raw_reply, expected_code):
    wf = _FakeWorkflowy(lambda _f, _v, _p: raw_reply)
    res = asyncio.run(oc_program_titles.resolve_program_root(wf, "[ap:ABC123]"))
    assert res["status"] == "source_unavailable"
    assert res["error_code"] == expected_code


# ---------------------------------------------------------------------------
# 3. Writer called ONLY for unique matching identity
# ---------------------------------------------------------------------------


def test_apply_titles_calls_writer_only_for_unique_matching_identity(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "identity_gate.sqlite3"
    pids = [
        "[ap:OK0001]",
        "[ap:VIAUID]",
        "[ap:NOAP01]",
        "[ap:WRNGAP]",
        "[ap:WRNGCR]",
        "[ap:OWNM01]",
        "[ap:MISS01]",
        "[ap:AMBG01]",
        "[ap:UNAV01]",
        "[ap:BANN01]",
        "[ap:MULT01]",
        "[ap:EMPT01]",
    ]
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        # [ap:40QKKD] rev 5 §2.2: Room.programs/Room.seat read purges.
        purge_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_mgr_1', 'opencode', 'manager', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 'role:primary', 1, 1, 0, 'freestanding', 0, 100.0
                )"""
            )
            for pid in pids:
                tx.execute(
                    "INSERT INTO programs (id, kind, title, lifecycle) VALUES (?, 'quick', NULL, NULL)",
                    (pid,),
                )

    payloads: dict[str, Any] = {
        "[ap:OK0001]": _unique_resolve_payload("[ap:OK0001]", "[ap:OK0001] ⚡ QUICK PROGRAM · Clean Winner #wfy-ns--local"),
        "[ap:VIAUID]": _unique_resolve_payload(
            "[ap:VIAUID]", "[ap:VIAUID] UUID Leg", extra={"resolved_via": "uuid"}
        ),
        "[ap:NOAP01]": _unique_resolve_payload(
            "[ap:NOAP01]", "[ap:NOAP01] Missing AP", extra={"ap_id": "no anchor point available"}
        ),
        "[ap:WRNGAP]": _unique_resolve_payload(
            "[ap:WRNGAP]", "[ap:WRNGAP] Wrong AP", extra={"ap_id": "[ap:OTHER1]"}
        ),
        "[ap:WRNGCR]": _unique_resolve_payload(
            "[ap:WRNGCR]", "[ap:WRNGCR] Wrong Core", extra={"resolved_ap_id": "OTHER1"}
        ),
        "[ap:OWNM01]": _unique_resolve_payload("[ap:OWNM01]", "[ap:DIFF99] Wrong Leading AP"),
        "[ap:MISS01]": {"success": True, "match_count": 0, "candidates": [], "truncated": 0},
        "[ap:AMBG01]": {
            "success": True,
            "match_count": 2,
            "candidates": [{"uuid": "u1"}, {"uuid": "u2"}],
            "candidates_via": "anchor_point",
        },
        "[ap:UNAV01]": {
            "success": False,
            "error": {"code": "operation_failed", "message": "not found / ambiguous"},
        },
        "[ap:BANN01]": _unique_resolve_payload(
            "[ap:BANN01]", "⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY. Served read-only from export file"
        ),
        "[ap:MULT01]": _unique_resolve_payload("[ap:MULT01]", "[ap:MULT01] Line 1\nLine 2"),
        "[ap:EMPT01]": _unique_resolve_payload("[ap:EMPT01]", "[ap:EMPT01] ⚡ QUICK PROGRAM ·   #wfy-ns--local"),
    }

    writer_calls: list[tuple[str, str]] = []
    real_declare_title = state_programs.declare_title

    def _spy_declare_title(tx, *, id, title, caller=None, env=None):
        writer_calls.append((id, title))
        return real_declare_title(tx, id=id, title=title, caller=caller, env=env)

    monkeypatch.setattr(state_programs, "declare_title", _spy_declare_title)
    fake_wf = _FakeWorkflowy(lambda _f, _v, p: payloads[p["ap_id"]])
    res = oc_program_titles.apply_titles(
        apply=True,
        db_path=db_path,
        env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
        wf_factory=lambda: fake_wf,
    )

    assert res["ok"] is True
    assert writer_calls == [("[ap:OK0001]", "Clean Winner")]
    assert res["counts"] == {
        "declared": 1,
        "already_same": 0,
        "skipped_not_found": 1,
        "skipped_ambiguous": 1,
        "skipped_source_unavailable": 1,
        "skipped_identity_mismatch": 5,
        "skipped_malformed_name": 2,
        "skipped_empty_title": 1,
        "skipped_conflict": 0,
        "skipped_program_not_found": 0,
    }
    assert fake_wf.closed is True

    with Store.reader(db_path) as rstore:
        room = Room.over(rstore)
        assert room.program("[ap:OK0001]", live=False)["data"]["title"] == "Clean Winner"
        for pid in pids:
            if pid != "[ap:OK0001]":
                assert room.program(pid, live=False)["data"]["title"] is None


# ---------------------------------------------------------------------------
# 4. Actual Manager CAS / authority / promotion / CLI paths
# ---------------------------------------------------------------------------


def test_declare_title_cohorts_cas_authority_and_promote(tmp_path: Path):
    db_path = _make_state_db(tmp_path)
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr_1"}
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead_1"}
    worker_env = {"OPENCODE_SESSION_ID": "ses_worker_1"}
    former_env = {"OPENCODE_SESSION_ID": "ses_former_mgr"}

    with Store.open(db_path, create=False) as store:
        # Lifecycle NULL (carried), open, and sealed all declare cleanly and mutate ONLY title.
        for pid, expected_title in (
            ("[ap:CARR01]", "Carried Program"),
            ("[ap:OPEN01]", "Open Program"),
            ("[ap:SEAL01]", "Sealed Program"),
        ):
            before = dict(store.read("SELECT * FROM programs WHERE id = ?", (pid,))[0])
            with store.write("state") as tx:
                res = state_programs.declare_title(tx, id=pid, title=expected_title, env=mgr_env)
            assert res == {"id": pid, "title": expected_title, "declared": True}
            after = dict(store.read("SELECT * FROM programs WHERE id = ?", (pid,))[0])
            before["title"] = expected_title
            assert after == before

        # Equal repeat is idempotent (declared=False).
        with store.write("state") as tx:
            repeat = state_programs.declare_title(tx, id="[ap:CARR01]", title="Carried Program", env=mgr_env)
        assert repeat == {"id": "[ap:CARR01]", "title": "Carried Program", "declared": False}

        # Different existing title (including empty string "") raises conflict with details.
        for pid, existing in (("[ap:CARR01]", "Carried Program"), ("[ap:EMPT01]", "")):
            with pytest.raises(StateRefused) as exc_info:
                with store.write("state") as tx:
                    state_programs.declare_title(tx, id=pid, title="Replacement", env=mgr_env)
            assert exc_info.value.code == "conflict"
            assert exc_info.value.details == {
                "id": pid,
                "title": existing,
                "requested_title": "Replacement",
            }

        # Non-Manager callers refused with no_authority / IdentityRefused.
        for bad_env in (lead_env, worker_env, former_env):
            with pytest.raises(StateRefused) as exc_info:
                with store.write("state") as tx:
                    state_programs.declare_title(tx, id="[ap:CARR01]", title="X", env=bad_env)
            assert exc_info.value.code == "no_authority"

        with pytest.raises(StateRefused) as id_exc:
            with store.write("state") as tx:
                state_programs.declare_title(tx, id="[ap:CARR01]", title="X", env={})
        assert id_exc.value.code == "no_identity"

        # Absent program -> not_found.
        with pytest.raises(StateRefused) as exc_info:
            with store.write("state") as tx:
                state_programs.declare_title(tx, id="[ap:NOPE99]", title="Valid Title", env=mgr_env)
        assert exc_info.value.code == "not_found"

        # Invalid AP / blank / untrimmed / multiline -> invalid_argument.
        for bad_id, bad_title in (
            ("not-an-ap", "Valid"),
            ("[ap:CARR01]", ""),
            ("[ap:CARR01]", "   "),
            ("[ap:CARR01]", " leading"),
            ("[ap:CARR01]", "trailing "),
            ("[ap:CARR01]", "line1\nline2"),
            ("[ap:CARR01]", "line1\rline2"),
        ):
            with pytest.raises(StateRefused) as exc_info:
                with store.write("state") as tx:
                    state_programs.declare_title(tx, id=bad_id, title=bad_title, env=mgr_env)
            assert exc_info.value.code == "invalid_argument"

        # Promote interaction (Order 1): declare_title then promote(title=...) updates title; promote(title=None) preserves.
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:PRMT01]', 'quick', NULL, 'open', '[]', 100.0, 'ses_mgr_1')"
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:PRMT02]', 'quick', NULL, 'open', '[]', 100.0, 'ses_mgr_1')"
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:PRMT03]', 'quick', NULL, 'open', '[]', 100.0, 'ses_mgr_1')"
            )
            for idx, pid in enumerate(("[ap:PRMT01]", "[ap:PRMT02]", "[ap:PRMT03]"), start=1):
                tx.execute(
                    """INSERT INTO sessions (
                        id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                        program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                    ) VALUES (?, 'opencode', 'conductor', 'm', 1, 'b', NULL, NULL, NULL, NULL, ?, ?, 1, 1, 0, 'program', 0, 100.0)""",
                    (f"ses_prmt_{idx}", pid, f"program:{pid}"),
                )

        with store.write("state") as tx:
            state_programs.declare_title(tx, id="[ap:PRMT01]", title="Declared First", env=mgr_env)
            state_programs.promote(tx, id="[ap:PRMT01]", title="Promoted Wins", env={"OPENCODE_SESSION_ID": "ses_prmt_1"})
        assert store.read("SELECT title, kind FROM programs WHERE id = '[ap:PRMT01]'")[0]["title"] == "Promoted Wins"

        with store.write("state") as tx:
            state_programs.declare_title(tx, id="[ap:PRMT02]", title="Keep Declared", env=mgr_env)
            state_programs.promote(tx, id="[ap:PRMT02]", title=None, env={"OPENCODE_SESSION_ID": "ses_prmt_2"})
        assert store.read("SELECT title, kind FROM programs WHERE id = '[ap:PRMT02]'")[0]["title"] == "Keep Declared"

        # Promote interaction (Order 2): promote(title=...) first, then declare_title("Other") refuses conflict.
        with store.write("state") as tx:
            state_programs.promote(tx, id="[ap:PRMT03]", title="Promoted First", env={"OPENCODE_SESSION_ID": "ses_prmt_3"})
        with pytest.raises(StateRefused) as exc_info:
            with store.write("state") as tx:
                state_programs.declare_title(tx, id="[ap:PRMT03]", title="Late Stale", env=mgr_env)
        assert exc_info.value.code == "conflict"


def test_oc_room_program_meta_set_title_cli_paths(tmp_path: Path, capsys, monkeypatch):
    db_path = _make_state_db(tmp_path)
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr_1"}
    worker_env = {"OPENCODE_SESSION_ID": "ses_worker_1"}

    # Mutually exclusive flags -> exit 2.
    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:CARR01]", "--title", "A", "--kind", "full", "--db", str(db_path), "--json"],
            env=mgr_env,
        )
        == 2
    )
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:CARR01]", "--title", "A", "--title-file", "-", "--db", str(db_path), "--json"],
            env=mgr_env,
        )
        == 2
    )
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

    # Missing --title-file -> exit 2 invalid_argument (not unknown_coverage).
    missing_file = tmp_path / "does_not_exist.txt"
    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:CARR01]", "--title-file", str(missing_file), "--db", str(db_path), "--json"],
            env=mgr_env,
        )
        == 2
    )
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

    # Invalid UTF-8 --title-file -> exit 2 invalid_argument.
    bad_utf8 = tmp_path / "bad_utf8.bin"
    bad_utf8.write_bytes(b"\xff\xfe\x00bad")
    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:CARR01]", "--title-file", str(bad_utf8), "--db", str(db_path), "--json"],
            env=mgr_env,
        )
        == 2
    )
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

    # --title (non-JSON present renders 'declared' then 'already recorded').
    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:CARR01]", "--title", "Human Name", "--db", str(db_path)],
            env=mgr_env,
        )
        == 0
    )
    out_decl = capsys.readouterr().out
    assert "title=Human Name · declared" in out_decl

    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:CARR01]", "--title", "Human Name", "--db", str(db_path)],
            env=mgr_env,
        )
        == 0
    )
    out_same = capsys.readouterr().out
    assert "title=Human Name · already recorded" in out_same

    # Conflict -> exit 5, and non-JSON must NOT print misleading 'already recorded'.
    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:CARR01]", "--title", "Different Name", "--db", str(db_path)],
            env=mgr_env,
        )
        == 5
    )
    out_conflict = capsys.readouterr().out
    assert "conflict:" in out_conflict
    assert "already recorded · as of" not in out_conflict

    # --title-file PATH with trailing newline.
    title_file = tmp_path / "title.txt"
    title_file.write_text("From File Title\n", encoding="utf-8")
    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:OPEN01]", "--title-file", str(title_file), "--db", str(db_path), "--json"],
            env=mgr_env,
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["data"] == {
        "id": "[ap:OPEN01]",
        "title": "From File Title",
        "declared": True,
    }

    # --title-file - (stdin with quotes, $VAR, backticks, trailing newline).
    special = """Dan's "$VAR" and `backticks` title\n"""
    monkeypatch.setattr(sys, "stdin", io.StringIO(special))
    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:SEAL01]", "--title-file", "-", "--db", str(db_path), "--json"],
            env=mgr_env,
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["data"] == {
        "id": "[ap:SEAL01]",
        "title": """Dan's "$VAR" and `backticks` title""",
        "declared": True,
    }

    # Embedded newline in --title-file -> exit 2 invalid_argument.
    multiline_file = tmp_path / "multiline.txt"
    multiline_file.write_text("Line 1\nLine 2\n", encoding="utf-8")
    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:CARR01]", "--title-file", str(multiline_file), "--db", str(db_path), "--json"],
            env=mgr_env,
        )
        == 2
    )
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

    # Non-Manager -> exit 3; absent program -> exit 1.
    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:CARR01]", "--title", "Denied", "--db", str(db_path), "--json"],
            env=worker_env,
        )
        == 3
    )
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "no_authority"

    assert (
        oc_room.main(
            ["program-meta", "set", "[ap:ABSENT]", "--title", "Missing Row", "--db", str(db_path), "--json"],
            env=mgr_env,
        )
        == 1
    )
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "not_found"


# ---------------------------------------------------------------------------
# 5. Parser regression (extract_program_title + anchor_ids.leading_ap + pane_tokens)
# ---------------------------------------------------------------------------


_MBUFBX_TEN_SAMPLES = [
    (
        "[ap:T9Z3NQ]",
        False,
        "[ap:T9Z3NQ] PROGRAM · Destination 2: first-class state only, the engine database design of allowed states and what sets them, then build it and switch onto it #wfy-ns--local #prog-root",
        "Destination 2: first-class state only, the engine database design of allowed states and what sets them, then build it and switch onto it",
    ),
    (
        "[ap:4WO61Y]",
        False,
        "[ap:4WO61Y] ⚡ QUICK PROGRAM · Verdict deciders and findings auditors beyond Claude and GPT: a bake-off on the 20 kept audit packets #wfy-ns--local",
        "Verdict deciders and findings auditors beyond Claude and GPT: a bake-off on the 20 kept audit packets",
    ),
    (
        "[ap:50B1FI]",
        False,
        "[ap:50B1FI] ⚡ QUICK PROGRAM · Look-back: did our Conductors start without the reading they needed, and did any decision depend on it? A sample across the last days, Opus and Neon #wfy-ns--local",
        "Look-back: did our Conductors start without the reading they needed, and did any decision depend on it? A sample across the last days, Opus and Neon",
    ),
    (
        "[ap:T10QLX]",
        False,
        "[ap:T10QLX] PROGRAM · Messages must get through: one state machine for programs and decisions #wfy-ns--local",
        "Messages must get through: one state machine for programs and decisions",
    ),
    (
        "[ap:002W70]",
        True,
        "[ap:002W70] 📦 ⚡ QUICK PROGRAM · Desk page and Manager Residue item: every decision serves the Engine Room Destination's program session state API #wfy-ns--local",
        "Desk page and Manager Residue item: every decision serves the Engine Room Destination's program session state API",
    ),
    (
        "[ap:7S7OUL]",
        True,
        "[ap:7S7OUL] 📦 ⚡ QUICK PROGRAM · Companion README: a Workflowy-centric first pass that can't be bad (Opus 5.5 max author) #wfy-ns--local",
        "Companion README: a Workflowy-centric first pass that can't be bad (Opus 5.5 max author)",
    ),
    (
        "[ap:G436TY]",
        True,
        "[ap:G436TY] 📦 ⚡ QUICK PROGRAM · Remove the Fable xhigh-not-max advice everywhere #wfy-ns--local",
        "Remove the Fable xhigh-not-max advice everywhere",
    ),
    (
        "[ap:NQM6E9]",
        True,
        "[ap:NQM6E9] 📦 ⚡ QUICK PROGRAM · GLM-5.3 on the z.ai Coding Plan in OpenCode: hookup #wfy-ns--local",
        "GLM-5.3 on the z.ai Coding Plan in OpenCode: hookup",
    ),
    (
        "[ap:V5J4VE]",
        True,
        '[ap:V5J4VE] 📦 ⚡ QUICK PROGRAM · Refine may also remove filler &quot;I know&quot; #wfy-ns--local',
        'Refine may also remove filler "I know"',
    ),
    (
        "[ap:LEH3OP]",
        True,
        "[ap:LEH3OP] 📦 ⚡ QUICK PROGRAM · Zombie Refining pill: a deleted desktop draft pill that comes back #wfy-ns--local",
        "Zombie Refining pill: a deleted desktop draft pill that comes back",
    ),
]


def test_extract_program_title_samples_and_edge_cases(tmp_path: Path, monkeypatch):
    for pid, archived, raw, expected in _MBUFBX_TEN_SAMPLES:
        title, err = oc_program_titles.extract_program_title(raw, expected_ap=pid, archived=archived)
        assert err is None and title == expected
        assert oc_running.program_handle(title) != pid

    # 🔬 PROGRAM ·, unprefixed — title, mid-title [ap:OTHER1] + #midtag.
    assert oc_program_titles.extract_program_title(
        "[ap:LAB001] 🔬 PROGRAM · Deep study #wfy-ns--local", expected_ap="[ap:LAB001]"
    ) == ("Deep study", None)
    assert oc_program_titles.extract_program_title(
        "[ap:DASH01] Unprefixed — real title #wfy-ns--local", expected_ap="[ap:DASH01]"
    ) == ("Unprefixed — real title", None)
    assert oc_program_titles.extract_program_title(
        "[ap:MID001] ⚡ QUICK PROGRAM · Fix [ap:OTHER1] #midtag edge #wfy-ns--local #prog-root",
        expected_ap="[ap:MID001]",
    ) == ("Fix [ap:OTHER1] #midtag edge", None)

    # Live root starting with 📦 keeps 📦 when archived=False; strips single 📦 when archived=True.
    assert oc_program_titles.extract_program_title(
        "[ap:BOX001] 📦 Archiving rollout #wfy-ns--local", expected_ap="[ap:BOX001]", archived=False
    ) == ("📦 Archiving rollout", None)
    assert oc_program_titles.extract_program_title(
        "[ap:BOX001] 📦 Archiving rollout #wfy-ns--local", expected_ap="[ap:BOX001]", archived=True
    ) == ("Archiving rollout", None)
    assert oc_program_titles.extract_program_title(
        "[ap:BOX001] 📦 📦 Double box #wfy-ns--local", expected_ap="[ap:BOX001]", archived=True
    ) == ("📦 Double box", None)

    # anchor_ids.leading_ap preserves exact original string offsets.
    decorated = "  1️⃣ ⚡ [ap:OFF001] Title"
    m = anchor_ids.leading_ap(decorated)
    assert m is not None
    assert m.start() == decorated.index("[ap:OFF001]")
    assert m.end() == decorated.index("[ap:OFF001]") + len("[ap:OFF001]")
    assert decorated[m.start():m.end()] == "[ap:OFF001]"
    assert anchor_ids.lstrip_leading_ws_and_emoji("  1️⃣ ⚡ PROGRAM · Hello") == "PROGRAM · Hello"

    # pane_tokens._fast_program_names accepts declared extracted titles via Room.
    pane_dir = Path(__file__).resolve().parents[1] / "transcription-pane"
    if str(pane_dir) not in sys.path:
        sys.path.insert(0, str(pane_dir))
    import pane_tokens

    db_path = tmp_path / "pane_tokens_check.sqlite3"
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        with store.write("state") as tx:
            for pid, _archived, _raw, expected in _MBUFBX_TEN_SAMPLES[:3]:
                tx.execute(
                    "INSERT INTO programs (id, kind, title, lifecycle) VALUES (?, 'quick', ?, NULL)",
                    (pid, expected),
                )
    real_reader = Store.reader
    monkeypatch.setattr(pane_tokens, "default_path", lambda: db_path)
    monkeypatch.setattr(pane_tokens.Store, "reader", staticmethod(lambda: real_reader(db_path)))
    resolved_names = pane_tokens._fast_program_names([p for p, _, _, _ in _MBUFBX_TEN_SAMPLES[:3]])
    assert resolved_names == {p: exp for p, _, _, exp in _MBUFBX_TEN_SAMPLES[:3]}


# ---------------------------------------------------------------------------
# 6. One-call-per-selected-root & C12 partial / wake-failure handling
# ---------------------------------------------------------------------------


def test_one_call_per_null_root_dry_run_conflict_authority_and_c12_wake_failure(tmp_path: Path, monkeypatch):
    db_path = _make_state_db(tmp_path)
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr_1"}
    worker_env = {"OPENCODE_SESSION_ID": "ses_worker_1"}

    # Non-Manager fast preflight aborts with exit 3 and makes ZERO Workflowy calls.
    wf_denied = _FakeWorkflowy(lambda *_args: pytest.fail("Workflowy must not be called when preflight denies"))
    denied = oc_program_titles.apply_titles(
        apply=True, db_path=db_path, env=worker_env, wf_factory=lambda: wf_denied
    )
    assert denied["ok"] is False and denied["error"] == "no_authority"
    assert oc_program_titles.exit_code(denied) == 3
    assert wf_denied.calls == []

    # Dry-run calls anchor.point.resolve once per null-title root (3 rows), 0 for titled/empty rows, 0 writes.
    def _resolve_map(family: str, verb: str, params: dict[str, Any]):
        assert (family, verb) == ("anchor", "point.resolve")
        pid = params["ap_id"]
        return _unique_resolve_payload(pid, f"{pid} ⚡ QUICK PROGRAM · Title for {pid[4:-1]} #wfy-ns--local")

    wf_dry = _FakeWorkflowy(_resolve_map)
    dry = oc_program_titles.apply_titles(apply=False, db_path=db_path, wf_factory=lambda: wf_dry)
    assert dry["ok"] is True and dry["mode"] == "dry_run"
    assert dry["scanned_null_titles"] == 3
    assert dry["counts"]["would_declare"] == 3
    assert [(f, v, p["ap_id"]) for f, v, p in wf_dry.calls] == [
        ("anchor", "point.resolve", "[ap:CARR01]"),
        ("anchor", "point.resolve", "[ap:OPEN01]"),
        ("anchor", "point.resolve", "[ap:SEAL01]"),
    ]
    with Store.reader(db_path) as rstore:
        room = Room.over(rstore)
        for pid in ("[ap:CARR01]", "[ap:OPEN01]", "[ap:SEAL01]"):
            assert room.program(pid, live=False)["data"]["title"] is None

    # --apply with concurrent title race on [ap:OPEN01] -> skipped_conflict, others declared.
    def _resolve_with_race(family: str, verb: str, params: dict[str, Any]):
        assert (family, verb) == ("anchor", "point.resolve")
        pid = params["ap_id"]
        if pid == "[ap:OPEN01]":
            # Simulate concurrent birth/promotion/Manager title written while Workflowy I/O was in flight.
            with Store.open(db_path, create=False) as race_store:
                with race_store.write("state") as tx:
                    state_programs.declare_title(tx, id="[ap:OPEN01]", title="Concurrent Winner", env=mgr_env)
        return _unique_resolve_payload(pid, f"{pid} ⚡ QUICK PROGRAM · Resolved {pid[4:-1]}")

    wf_race = _FakeWorkflowy(_resolve_with_race)
    res_race = oc_program_titles.apply_titles(
        apply=True, db_path=db_path, env=mgr_env, wf_factory=lambda: wf_race
    )
    assert res_race["ok"] is True
    assert res_race["counts"]["declared"] == 2
    assert res_race["counts"]["skipped_conflict"] == 1
    assert len(wf_race.calls) == 3
    with Store.reader(db_path) as rstore:
        room = Room.over(rstore)
        assert room.program("[ap:CARR01]", live=False)["data"]["title"] == "Resolved CARR01"
        assert room.program("[ap:OPEN01]", live=False)["data"]["title"] == "Concurrent Winner"
        assert room.program("[ap:SEAL01]", live=False)["data"]["title"] == "Resolved SEAL01"

    # C12: post-COMMIT StateWakeSignalError aborts immediately (exit 5), row IS committed in SQLite,
    # NOT counted in counts["declared"], and subsequent --apply skips committed rows with 0 calls for them.
    db_c12 = tmp_path / "c12_wake.sqlite3"
    with Store.open(db_c12, create=True) as store:
        state_schema.ensure(store)
        # [ap:40QKKD] rev 5 §2.2: Room.programs/Room.seat read purges.
        purge_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_mgr_1', 'opencode', 'manager', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 'role:primary', 1, 1, 0, 'freestanding', 0, 100.0
                )"""
            )
            for pid in ("[ap:AAA001]", "[ap:BBB002]", "[ap:CCC003]"):
                tx.execute(
                    "INSERT INTO programs (id, kind, title, lifecycle) VALUES (?, 'quick', NULL, NULL)",
                    (pid,),
                )

    real_utime = os.utime
    wake_calls = {"n": 0}

    def _fail_second_wake(path_or_fd, times=None, *args, **kwargs):
        wake_calls["n"] += 1
        if wake_calls["n"] == 2:
            raise OSError("simulated post-COMMIT wake failure")
        return real_utime(path_or_fd, times, *args, **kwargs)

    monkeypatch.setattr(os, "utime", _fail_second_wake)
    wf_c12 = _FakeWorkflowy(_resolve_map)
    c12_res = oc_program_titles.apply_titles(
        apply=True, db_path=db_c12, env=mgr_env, wf_factory=lambda: wf_c12
    )
    assert c12_res["ok"] is False
    assert c12_res["error"] == "state_wake_failed_after_commit"
    assert c12_res["committed_unacknowledged_program"] == "[ap:BBB002]"
    assert c12_res["aborted_at_program"] == "[ap:BBB002]"
    assert oc_program_titles.exit_code(c12_res) == 5
    # Row 1 acknowledged, row 2 committed-but-unacknowledged (NOT in declared), row 3 never reached.
    assert c12_res["counts"]["declared"] == 1
    assert len(wf_c12.calls) == 2

    with Store.reader(db_c12) as rstore:
        room = Room.over(rstore)
        assert room.program("[ap:AAA001]", live=False)["data"]["title"] == "Title for AAA001"
        assert room.program("[ap:BBB002]", live=False)["data"]["title"] == "Title for BBB002"
        assert room.program("[ap:CCC003]", live=False)["data"]["title"] is None

    # Restore os.utime; deliberate rerun makes ONLY 1 call for remaining null [ap:CCC003].
    monkeypatch.setattr(os, "utime", real_utime)
    wf_rerun = _FakeWorkflowy(_resolve_map)
    rerun = oc_program_titles.apply_titles(
        apply=True, db_path=db_c12, env=mgr_env, wf_factory=lambda: wf_rerun
    )
    assert rerun["ok"] is True
    assert rerun["scanned_null_titles"] == 1
    assert rerun["counts"]["declared"] == 1
    assert [(f, v, p["ap_id"]) for f, v, p in wf_rerun.calls] == [
        ("anchor", "point.resolve", "[ap:CCC003]"),
    ]


def test_apply_titles_midpass_authority_loss_aborts_preserving_earlier_commits(tmp_path: Path):
    db_path = tmp_path / "handover.sqlite3"
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr_1"}
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        # [ap:40QKKD] rev 5 §2.2: Room.programs/Room.seat read purges.
        purge_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_mgr_1', 'opencode', 'manager', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 'role:primary', 1, 1, 0, 'freestanding', 0, 100.0
                )"""
            )
            for pid in ("[ap:HND001]", "[ap:HND002]"):
                tx.execute(
                    "INSERT INTO programs (id, kind, title, lifecycle) VALUES (?, 'quick', NULL, NULL)",
                    (pid,),
                )

    def _handover_on_second(family: str, verb: str, params: dict[str, Any]):
        pid = params["ap_id"]
        if pid == "[ap:HND002]":
            with Store.open(db_path, create=False) as s2:
                with s2.write("state") as tx:
                    tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_mgr_1'")
        return _unique_resolve_payload(pid, f"{pid} ⚡ QUICK PROGRAM · Handover {pid[4:-1]}")

    wf = _FakeWorkflowy(_handover_on_second)
    res = oc_program_titles.apply_titles(apply=True, db_path=db_path, env=mgr_env, wf_factory=lambda: wf)
    assert res["ok"] is False
    assert res["error"] == "no_authority"
    assert res["aborted_at_program"] == "[ap:HND002]"
    assert res["counts"]["declared"] == 1
    assert oc_program_titles.exit_code(res) == 3

    with Store.reader(db_path) as rstore:
        room = Room.over(rstore)
        assert room.program("[ap:HND001]", live=False)["data"]["title"] == "Handover HND001"
        assert room.program("[ap:HND002]", live=False)["data"]["title"] is None


def test_program_titles_cli_main_and_multipage_drain(tmp_path: Path, capsys):
    db_path = tmp_path / "multipage.sqlite3"
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr_1"}
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)
        # [ap:40QKKD] rev 5 §2.2: Room.programs/Room.seat read purges.
        purge_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'ses_mgr_1', 'opencode', 'manager', 'openai/gpt-6-sol', 1, 'b', NULL,
                    NULL, NULL, NULL, NULL, 'role:primary', 1, 1, 0, 'freestanding', 0, 100.0
                )"""
            )
            # 205 rows forces >1 Room.programs(limit=200) keyset page: 203 titled + 2 null across page boundary.
            for idx in range(205):
                pid = f"[ap:P{idx:05d}]"
                title = None if idx in (0, 204) else f"Existing {idx}"
                tx.execute(
                    "INSERT INTO programs (id, kind, title, lifecycle) VALUES (?, 'quick', ?, NULL)",
                    (pid, title),
                )

    wf = _FakeWorkflowy(
        lambda _f, _v, p: _unique_resolve_payload(p["ap_id"], f"{p['ap_id']} ⚡ QUICK PROGRAM · Paged {p['ap_id'][4:-1]}")
    )
    rc = oc_program_titles.main(
        ["--apply", "--db", str(db_path), "--json"],
        env=mgr_env,
        wf_factory=lambda: wf,
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["scanned_null_titles"] == 2
    assert out["counts"]["declared"] == 2
    assert [(f, v, p["ap_id"]) for f, v, p in wf.calls] == [
        ("anchor", "point.resolve", "[ap:P00000]"),
        ("anchor", "point.resolve", "[ap:P00204]"),
    ]

    # Invalid arguments via CLI -> exit 2.
    assert oc_program_titles.main(["--limit", "0", "--db", str(db_path), "--json"], env=mgr_env) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "invalid_argument"
    assert oc_program_titles.main(["--program", "bad-handle", "--db", str(db_path), "--json"], env=mgr_env) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "invalid_argument"

    # Absent --program -> exit 1 not_found.
    assert oc_program_titles.main(["--program", "[ap:NONE99]", "--db", str(db_path), "--json"], env=mgr_env) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "not_found"

    # Already-titled --program -> exit 0 with 0 Workflowy calls.
    wf_none = _FakeWorkflowy(lambda *_args: pytest.fail("must not call Workflowy for already-titled row"))
    assert (
        oc_program_titles.main(
            ["--apply", "--program", "[ap:P00000]", "--db", str(db_path), "--json"],
            env=mgr_env,
            wf_factory=lambda: wf_none,
        )
        == 0
    )
    out_zero = json.loads(capsys.readouterr().out)
    assert out_zero["ok"] is True and out_zero["scanned_null_titles"] == 0 and wf_none.calls == []
