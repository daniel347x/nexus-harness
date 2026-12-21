"""Unit 2 F4 pairings, L1 provenance (CH-F4-1 + X14), indexed Room widenings, memory-job I-13,
ONE close/App-start/Manager-seating APIs, and U2-P18 oc_room session tests.

Runs strictly on tmp_path / Store.memory() with explicit private roots and zero fake sys.modules entries.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tomllib
from typing import Any

import pytest

import oc_backend
import oc_client
import oc_room
import oc_seat
from engine import identity
from engine import room as room_mod
from engine import store as store_mod
from engine.app import fillers as app_fillers, pairings as app_pairings, schema as app_schema
from engine.desk import schema as desk_schema
from engine.msg.store import Mail
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused, cutover, messages as state_messages, process as state_process, schema as state_schema, sessions as state_sessions
from engine.store import ALLOWED_MODULE_COMPOSITIONS, ALLOWED_MODULE_PAIRS, MODULES, SCHEMA_CODE_VERSIONS, Store, WriteRefused
from engine.supervision import schema as supervision_schema

WT_ROOT = Path(__file__).resolve().parent.parent
PROD_OWNERSHIP = WT_ROOT / "config" / "field_ownership.toml"
INIT_CGROUP_NS = "cgroup:[4026531835]"

U2_P18_SESSION_KEYS = frozenset({
    "id", "engine", "role", "row", "program", "socket", "parent", "model",
    "generation", "login", "login_dir", "process", "turn",
    "context_tokens", "context_window", "context_at", "shows",
    "live_state", "last_activity_at", "ended_by_act", "purge_state", "stop_kind", "stopped_at", "covered_seq",
})


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _setup_cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str) -> None:
    ns_link = tmp_path / f"ns_{unit}"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / f"cg_{unit}"
    cg.write_text(f"0::/system.slice/{unit}.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)


def _setup_fake_proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, boot_id: str = "boot-f4") -> Path:
    proc = tmp_path / "proc"
    boot_path = proc / "sys" / "kernel" / "random" / "boot_id"
    boot_path.parent.mkdir(parents=True, exist_ok=True)
    boot_path.write_text(boot_id + "\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_path)
    return proc


def _write_proc_stat(proc: Path, pid: int, start_ticks: int, *, state: str = "S") -> None:
    p = proc / str(pid) / "stat"
    p.parent.mkdir(parents=True, exist_ok=True)
    after = [state] + ["0"] * 18 + [str(start_ticks)] + ["0"] * 10
    p.write_text(f"{pid} (claude) " + " ".join(after) + "\n", encoding="utf-8")


def _write_test_ownership(
    tmp_path: Path,
    *,
    name: str = "f4_ownership.toml",
    include_f4: bool = True,
    include_f6: bool = False,
    app_acts: tuple[str, ...] = ("own_failure", "mail", "close", "seal", "reopen", "pause", "pairing", "new_manager"),
    extra_fillers: str = "",
) -> Path:
    fillers: list[str] = []
    if include_f6:
        fillers.append(
            '[[extension_fillers]]\n'
            'piece = "F6"\n'
            'factory = "engine.desk.fillers:build_f6_fillers"\n'
            'interfaces = ["X8", "X14", "X18"]\n'
            'store_modules = ["desk"]\n'
        )
    if include_f4:
        fillers.append(
            '[[extension_fillers]]\n'
            'piece = "F4"\n'
            'factory = "engine.app.fillers:build_f4_fillers"\n'
            'interfaces = ["X14"]\n'
            'store_modules = []\n'
        )
    if extra_fillers:
        fillers.append(extra_fillers)

    header = "message_key_families = []\n"
    if not fillers:
        header = "extension_fillers = []\n" + header
    acts_toml = ", ".join(f'"{a}"' for a in app_acts)
    actors = (
        '[[non_session_actors]]\n'
        'id = "app:oc-manager-app"\n'
        'kind = "app"\n'
        'unit = "oc-manager-app.service"\n'
        f'acts = [{acts_toml}]\n\n'
        '[[non_session_actors]]\n'
        'id = "job:oc-mem-claims"\n'
        'kind = "job"\n'
        'unit = "oc-mem-claims.service"\n'
        'acts = ["own_failure", "notice", "scheduled_start", "close"]\n\n'
        '[[non_session_actors]]\n'
        'id = "job:oc-mem-ingest"\n'
        'kind = "job"\n'
        'unit = "oc-mem-ingest.service"\n'
        'acts = ["own_failure"]\n'
    )
    path = tmp_path / name
    path.write_text(header + "\n" + "\n".join(fillers) + "\n" + actors, encoding="utf-8")
    return path


def _open_full_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    app_schema.ensure(store)
    desk_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    return store


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    socket: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    started_at: float = 100.0,
    started_by_job: str | None = None,
    close_requested_at: float | None = None,
    close_requested_by: str | None = None,
    live_state: str = "running",
    last_activity_at: float | None = None,
    generation: int | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    label: str | None = None,
    row: str | None = None,
    model: str | None = None,
    login: str | None = None,
    login_dir: str | None = None,
) -> None:
    if generation is None and engine in ("claude", "antigravity"):
        generation = 1
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, role, model, generation,
                pid, pid_start, boot_id, binding_sha256,
                seat, seat_number, holds_seat, covered_seq,
                started_at, started_by_job, close_requested_at, close_requested_by, live_state, last_activity_at,
                program_kind, close_on_done, label, row, login, login_dir
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, 0,
                ?, ?, ?, ?, ?, ?,
                ?, 0, ?, ?, ?, ?
            )""",
            (
                sid, engine, program, socket, role, model, generation,
                pid, pid_start, boot_id, _sha256("bind-" + sid) if engine != "opencode" else None,
                seat, seat_number, holds_seat,
                started_at, started_by_job, close_requested_at, close_requested_by, live_state, last_activity_at,
                "program" if program is not None else "freestanding",
                label, row, login, login_dir,
            ),
        )


def test_app_pairings_schema_module_cutover_and_ownership_rows(tmp_path: Path) -> None:
    """C1/C2 DDL, single-module 'app' prefix ownership, zero new ALLOWED_MODULE_PAIRS, cutover, and TOML rows."""
    assert "app" in MODULES
    assert SCHEMA_CODE_VERSIONS["app"] == (1, "kept")
    assert SCHEMA_CODE_VERSIONS["state"] == (16, "kept")
    assert len(ALLOWED_MODULE_PAIRS) == 5
    assert len(ALLOWED_MODULE_COMPOSITIONS) == 17
    assert any(name == "app" for name, _fn in cutover.KEPT_SCHEMA_ENSURERS)

    store = Store.memory()
    try:
        assert app_schema.ensure(store) == 1
        assert app_schema.ensure(store) == 1  # idempotent

        info = store.read("PRAGMA table_info(app_pairings)")
        assert [r["name"] for r in info] == [
            "id", "device_label", "state", "code_sha256",
            "credential_id", "credential_sha256",
            "requested_at", "requested_door",
            "approved_at", "approved_by",
            "issued_at", "revoked_at", "revoked_by",
        ]
        assert [r["name"] for r in info if r["dflt_value"] is not None] == []
        assert store.read("PRAGMA foreign_key_list(app_pairings)") == []
        assert store.read("SELECT name FROM sqlite_master WHERE type = 'trigger'") == []
        table_sql = store.table_sql("app_pairings") or ""
        assert "DEFAULT" not in table_sql.upper()
        assert "FOREIGN KEY" not in table_sql.upper()

        idx_rows = [r for r in store.read("PRAGMA index_list(app_pairings)") if r["origin"] == "c"]
        indexes = {
            r["name"]: (
                r["unique"],
                r["partial"],
                [c["name"] for c in store.read(f"PRAGMA index_info({r['name']})")],
            )
            for r in idx_rows
        }
        assert indexes == {
            "app_pairings_code_sha256": (1, 0, ["code_sha256"]),
            "app_pairings_credential_id": (1, 1, ["credential_id"]),
            "app_pairings_credential_sha256": (1, 1, ["credential_sha256"]),
            "app_pairings_state_requested_at": (0, 0, ["state", "requested_at"]),
        }

        # Single-module 'app' prefix ownership refuses non-app_* tables.
        with pytest.raises(WriteRefused):
            with store.write("app") as tx:
                tx.execute("CREATE TABLE other_table(id TEXT PRIMARY KEY)")
    finally:
        store.close()

    # cutover.apply_7a installs 'app' alongside all other kept schemas.
    db_path = tmp_path / "cutover_7a" / "engine.sqlite3"
    s7a = cutover.apply_7a(db_path)
    assert "app" in s7a["kept_schemas"]
    assert s7a["versions"]["app"] == 1
    with Store.open(db_path) as reopened:
        assert "app_pairings" in reopened.tables()

    # Verify production config/field_ownership.toml rows (C1/C2/C3).
    raw = tomllib.loads(PROD_OWNERSHIP.read_text(encoding="utf-8"))
    f4_fillers = [f for f in raw["extension_fillers"] if f["piece"] == "F4"]
    assert f4_fillers == [{
        "piece": "F4",
        "factory": "engine.app.fillers:build_f4_fillers",
        "interfaces": ["X14"],
        "store_modules": [],
    }]
    actors_by_id = {a["id"]: a for a in raw["non_session_actors"]}
    assert actors_by_id["app:oc-manager-app"] == {
        "id": "app:oc-manager-app",
        "kind": "app",
        "unit": "oc-manager-app.service",
        "acts": [
            "own_failure",
            "mail",
            "close",
            "seal",
            "reopen",
            "pause",
            "pairing",
            "new_manager",
            "interrupt",
            "account_default",
            "account_switch",
            "login_renewal",
            "chatgpt_switch",
            "effort",
            "resume",
            "note_writer",
            "open_neon_gate",
            "desk_escalate",
        ],
    }
    units_by_name = {u["unit"]: u for u in raw["units"]}
    assert units_by_name["oc-manager-app.service"] == {
        "unit": "oc-manager-app.service",
        "owner_unit": "unit9",
        "manager": "system",
        "class": "continuous_service",
    }
    assert actors_by_id["job:oc-mem-claims"]["acts"] == ["own_failure", "notice", "scheduled_start", "close", "desk_escalate"]
    assert actors_by_id["job:oc-mem-ingest"]["acts"] == ["own_failure"]

    app_fields = [f["column"] for f in raw["fields"] if f["block"] == "engine.app.app_pairings"]
    assert app_fields == [
        "id", "device_label", "state", "code_sha256",
        "credential_id", "credential_sha256",
        "requested_at", "requested_door",
        "approved_at", "approved_by",
        "issued_at", "revoked_at", "revoked_by",
    ]
    msg_f4_fields = {
        f["column"]: f["owner_script"]
        for f in raw["fields"]
        if f["block"] == "engine.state.messages"
        and f["column"] in ("door", "original_text", "reply_segments_json", "author_kind")
    }
    assert msg_f4_fields == {
        "door": "engine.app.fillers.x14_record_door_and_provenance",
        "original_text": "engine.app.fillers.x14_record_door_and_provenance",
        "reply_segments_json": "engine.app.fillers.x14_record_door_and_provenance",
        "author_kind": "engine.app.fillers.x14_record_door_and_provenance",
    }


def test_pairing_lifecycle_hash_only_constant_time_and_every_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All 4 pairing transitions, constant-time hash-only storage, unique-collision retry, and every refusal code."""
    cfg = _write_test_ownership(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    store = _open_full_store()
    try:
        # Attestation failures before cgroup is wired.
        monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", tmp_path / "missing_cg")
        with pytest.raises(StateRefused) as exc_na:
            app_pairings.request_pairing(store, device_label="Phone", door="loopback", env={})
        assert exc_na.value.code == "not_attested"

        # Job actor cannot invoke app pairing.
        _setup_cgroup(tmp_path, monkeypatch, "oc-mem-claims")
        with pytest.raises(StateRefused) as exc_job:
            app_pairings.request_pairing(store, device_label="Phone", door="loopback", env={})
        assert exc_job.value.code == "no_authority"

        # App actor without 'pairing' act refuses act_not_listed.
        cfg_no_pair = _write_test_ownership(tmp_path, name="no_pair.toml", app_acts=("mail", "close"))
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_no_pair)
        _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
        with pytest.raises(StateRefused) as exc_act:
            app_pairings.request_pairing(store, device_label="Phone", door="loopback", env={})
        assert exc_act.value.code == "act_not_listed"

        # Restore full app acts.
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

        # Validation refusals.
        with pytest.raises(StateRefused) as exc_lbl:
            app_pairings.request_pairing(store, device_label="   ", door="loopback", env={})
        assert exc_lbl.value.code == "invalid_argument"
        with pytest.raises(StateRefused) as exc_door:
            app_pairings.request_pairing(store, device_label="Phone", door="header:evil", env={})
        assert exc_door.value.code == "invalid_door"

        # 1. Request pairing -> raw code returned once, SQLite stores SHA-256 hash only.
        req = app_pairings.request_pairing(store, device_label="  Dan's iPhone  ", door="loopback", env={}, now=1000.0)
        assert req["state"] == "requested"
        assert req["device_label"] == "Dan's iPhone"
        assert req["requested_door"] == "loopback"
        assert "code_sha256" not in req and "credential_sha256" not in req
        raw_code = req["code"]
        raw_row = store.read("SELECT * FROM app_pairings WHERE id = ?", (req["id"],))[0]
        assert raw_row["code_sha256"] == app_pairings.sha256_hex(raw_code)
        assert raw_code not in dict(raw_row).values()

        # Finish before approve refuses pairing_not_approved.
        with pytest.raises(StateRefused) as exc_na2:
            app_pairings.finish_pairing(store, code=raw_code, pairing_id=req["id"], door="loopback", env={}, now=1001.0)
        assert exc_na2.value.code == "pairing_not_approved"

        # 2. Approve pairing: door 2 and loopback refuse cloudflare_access_required.
        for bad_door in ("paired:cred-1", "loopback", "cloudflare_access:", ""):
            with pytest.raises(StateRefused) as exc_cf:
                app_pairings.approve_pairing(store, code=raw_code, door=bad_door, env={}, now=1002.0)
            assert exc_cf.value.code == "cloudflare_access_required"

        # Unknown code refuses pairing_code_unknown.
        with pytest.raises(StateRefused) as exc_unk:
            app_pairings.approve_pairing(store, code="ZZZZ-ZZZZ", door="cloudflare_access:dan@example.com", env={}, now=1002.0)
        assert exc_unk.value.code == "pairing_code_unknown"

        # Valid door 1 approval normalizes lowercase + surrounding whitespace.
        appr = app_pairings.approve_pairing(
            store,
            code=f"  {raw_code.lower()}  ",
            door="cloudflare_access:dan@example.com",
            env={},
            now=1005.0,
        )
        assert appr["state"] == "approved"
        assert appr["approved_by"] == "cloudflare_access:dan@example.com"
        assert "code_sha256" not in appr and "credential_sha256" not in appr

        # Second approve refuses pairing_not_pending.
        with pytest.raises(StateRefused) as exc_np:
            app_pairings.approve_pairing(store, code=raw_code, door="cloudflare_access:dan@example.com", env={}, now=1006.0)
        assert exc_np.value.code == "pairing_not_pending"

        # 3. Finish pairing: mismatching code or pairing_id refuses pairing_request_mismatch.
        with pytest.raises(StateRefused) as exc_mm1:
            app_pairings.finish_pairing(store, code="0000-0000", pairing_id=req["id"], env={}, now=1007.0)
        assert exc_mm1.value.code == "pairing_request_mismatch"
        with pytest.raises(StateRefused) as exc_mm2:
            app_pairings.finish_pairing(store, code=raw_code, pairing_id="pair-other", env={}, now=1007.0)
        assert exc_mm2.value.code == "pairing_request_mismatch"
        with pytest.raises(StateRefused) as exc_fd:
            app_pairings.finish_pairing(store, code=raw_code, door="bad:door", env={}, now=1007.0)
        assert exc_fd.value.code == "invalid_door"

        fin = app_pairings.finish_pairing(store, code=raw_code.lower(), pairing_id=req["id"], door="loopback", env={}, now=1010.0)
        assert fin["state"] == "issued"
        assert fin["cookie_value"] == f"{fin['credential_id']}.{fin['credential']}"
        assert len(fin["credential"]) == 64
        assert "code_sha256" not in fin and "credential_sha256" not in fin
        issued_row = store.read("SELECT * FROM app_pairings WHERE id = ?", (req["id"],))[0]
        assert issued_row["credential_sha256"] == app_pairings.sha256_hex(fin["credential"])
        assert fin["credential"] not in dict(issued_row).values()
        assert app_pairings.verify_credential_secret(issued_row["credential_sha256"], fin["credential"]) is True
        assert app_pairings.verify_credential_secret(issued_row["credential_sha256"], "wrong-secret") is False

        # Replaying finish refuses pairing_already_issued.
        with pytest.raises(StateRefused) as exc_ai:
            app_pairings.finish_pairing(store, code=raw_code, env={}, now=1011.0)
        assert exc_ai.value.code == "pairing_already_issued"

        # 4. Revoke pairing: loopback refuses dan_door_required; missing refuses not_found.
        with pytest.raises(StateRefused) as exc_dd:
            app_pairings.revoke_pairing(store, pairing_id=req["id"], door="loopback", env={}, now=1020.0)
        assert exc_dd.value.code == "dan_door_required"
        with pytest.raises(StateRefused) as exc_nf:
            app_pairings.revoke_pairing(store, pairing_id="pair-missing", door="paired:cred-1", env={}, now=1020.0)
        assert exc_nf.value.code == "not_found"

        rev1 = app_pairings.revoke_pairing(store, pairing_id=req["id"], door=f"paired:{fin['credential_id']}", env={}, now=1025.0)
        assert rev1["state"] == "revoked" and rev1["changed"] is True
        assert rev1["revoked_by"] == f"paired:{fin['credential_id']}"
        # Idempotent re-revoke returns changed=False.
        rev2 = app_pairings.revoke_pairing(store, pairing_id=req["id"], door="cloudflare_access:dan@example.com", env={}, now=1026.0)
        assert rev2["state"] == "revoked" and rev2["changed"] is False and rev2["revoked_at"] == 1025.0

        # Finish on revoked row refuses pairing_revoked.
        with pytest.raises(StateRefused) as exc_rv:
            app_pairings.finish_pairing(store, code=raw_code, env={}, now=1027.0)
        assert exc_rv.value.code == "pairing_revoked"

        # Sole locked code_sha256 collision retry loop succeeds on second attempt.
        first_p1, first_p2 = raw_code.split("-")
        seq = iter([
            "aa" * 12, first_p1.lower(), first_p2.lower(),  # collides on code_sha256
            "bb" * 12, "1234", "5678",  # fresh code succeeds
        ])
        monkeypatch.setattr(app_pairings.secrets, "token_hex", lambda _n: next(seq))
        retried = app_pairings.request_pairing(store, device_label="iPad", door="loopback", env={}, now=1030.0)
        assert retried["id"] == "pair-" + "bb" * 12
        assert retried["code"] == "1234-5678"
    finally:
        store.close()


def test_room_app_pairing_readers_no_picker_no_hash_leak_and_eqp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Room.app_pairing* enforce Desk D-447 no-picker invariant, exact hash visibility, keyset paging, and indexes."""
    cfg = _write_test_ownership(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
    store = _open_full_store()
    room = Room.over(store)
    try:
        r_req = app_pairings.request_pairing(store, device_label="Pending Phone", door="loopback", env={}, now=100.0)
        r_appr = app_pairings.request_pairing(store, device_label="Approved Pad", door="loopback", env={}, now=200.0)
        app_pairings.approve_pairing(store, code=r_appr["code"], door="cloudflare_access:dan@example.com", env={}, now=201.0)
        r_iss = app_pairings.request_pairing(store, device_label="Issued Laptop", door="loopback", env={}, now=200.0)
        app_pairings.approve_pairing(store, code=r_iss["code"], door="cloudflare_access:dan@example.com", env={}, now=202.0)
        fin = app_pairings.finish_pairing(store, code=r_iss["code"], env={}, now=203.0)
        r_rev = app_pairings.request_pairing(store, device_label="Revoked Watch", door="loopback", env={}, now=300.0)
        app_pairings.revoke_pairing(store, pairing_id=r_rev["id"], door="cloudflare_access:dan@example.com", env={}, now=301.0)

        # 1. Room.app_pairing_by_credential returns exact 9 fields (with credential_sha256, NEVER code_sha256).
        by_cred = room.app_pairing_by_credential(fin["credential_id"])
        assert by_cred["ok"] is True
        assert set(by_cred["data"].keys()) == {
            "id", "device_label", "state", "credential_id", "credential_sha256",
            "approved_by", "issued_at", "revoked_at", "revoked_by",
        }
        assert "code_sha256" not in by_cred["data"]
        assert app_pairings.verify_credential_secret(by_cred["data"]["credential_sha256"], fin["credential"])
        assert room.app_pairing_by_credential("cred-absent")["code"] == "not_found"

        # 2. Room.app_pairing returns metadata only (zero hashes).
        one = room.app_pairing(r_iss["id"])
        assert one["ok"] is True
        assert "code_sha256" not in one["data"] and "credential_sha256" not in one["data"]
        assert one["data"]["credential_id"] == fin["credential_id"]
        assert room.app_pairing("pair-absent")["code"] == "not_found"

        # 3. Room.app_pairings refuses 'requested' (Desk D-447 no-picker invariant), empty/bad states, and limit>500.
        for bad_kwargs in (
            {"states": ("requested",)},
            {"states": ("approved", "requested")},
            {"states": ()},
            {"states": "issued"},
            {"states": ("bogus",)},
            {"limit": 501},
        ):
            ans = room.app_pairings(**bad_kwargs)  # type: ignore[arg-type]
            assert ans["ok"] is False and ans["code"] == "invalid_argument"

        # Keyset paging in (requested_at DESC, id DESC) across tied requested_at=200.0, excluding 'requested'.
        collected: list[dict[str, Any]] = []
        cursor: str | None = None
        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            while True:
                page = room.app_pairings(limit=1, cursor=cursor)
                assert page["ok"] is True
                for item in page["items"]:
                    assert "code_sha256" not in item and "credential_sha256" not in item
                    collected.append(item)
                if not page["has_more"]:
                    assert page["next_cursor"] is None
                    break
                cursor = page["next_cursor"]
        finally:
            store.db.set_trace_callback(None)

        got_ids = [item["id"] for item in collected]
        assert r_req["id"] not in got_ids
        expected_order = [r_rev["id"], *sorted([r_appr["id"], r_iss["id"]], reverse=True)]
        assert got_ids == expected_order

        # EXPLAIN QUERY PLAN: zero SCAN app_pairings.
        for sql in [q for q in traced if q.lstrip().upper().startswith("SELECT") and "app_pairings" in q]:
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + sql)]
            assert all("SCAN app_pairings" not in p for p in plans), f"unexpected scan: {sql} -> {plans}"
    finally:
        store.close()


def test_f4_x14_provenance_rules_carry_rule7_rule5_and_combined_f4_f6_multihook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F4 X14 sole writer, CH-F4-1 pass-through, carry nulling, Rule 7/Rule 5, and combined F4+F6 X14 multi-hook."""
    cfg = _write_test_ownership(tmp_path, include_f4=True, include_f6=True)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    store = _open_full_store()
    room = Room.over(store)
    mail = Mail(store)
    try:
        _seed_session(store, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
        _seed_session(store, "ses_worker", role="worker")
        _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")

        segs = json.dumps([{"kind": "quote", "text": "quoted"}, {"kind": "dan", "text": "my reply"}])
        # 1. Combined F4 + F6 X14 multi-hook on role:desk: F6 assigns clock-aligned wake AND F4 records Dan door + provenance!
        m_desk, created = mail.send(
            kind="steer",
            body="refined body",
            key="f4-f6-combo-1",
            to="role:desk",
            door="cloudflare_access:dan@example.com",
            original_text="raw dictation",
            reply_segments_json=segs,
            act="mail",
            env={},
            attested_actor=True,
            now=1700000010.0,
        )
        assert created is True
        assert m_desk["wake"] == "at:1700000100"  # F6 300s clock alignment
        assert m_desk["door"] == "cloudflare_access:dan@example.com"
        assert m_desk["original_text"] == "raw dictation"
        assert m_desk["reply_segments_json"] == segs
        assert m_desk["author_kind"] == "dan_app"

        # Room.message projects all 36 columns including all 4 F4 columns and D4-12 ref.
        rm = room.message(m_desk["id"])
        assert rm["ok"] is True and len(rm["data"]) == 36
        assert rm["data"]["door"] == "cloudflare_access:dan@example.com"
        assert rm["data"]["author_kind"] == "dan_app"

        # Paired door 2 also derives dan_app.
        m_paired, _ = mail.send(
            kind="steer",
            body="from phone",
            key="f4-paired-1",
            to="ses_mgr",
            door="paired:cred-abc",
            original_text="phone raw",
            act="mail",
            env={},
            attested_actor=True,
            now=1700000020.0,
        )
        assert m_paired["door"] == "paired:cred-abc" and m_paired["author_kind"] == "dan_app"

        # Malformed reply_segments_json refuses invalid_argument and rolls back.
        for bad_segs in ("not-json", '{"kind":"dan","text":"x"}', '[{"kind":"other","text":"x"}]', '[{"kind":"dan","text":123}]', '[{"kind":"dan","text":"x","extra":1}]'):
            with pytest.raises(StateRefused) as exc_seg:
                mail.send(
                    kind="steer",
                    body="bad",
                    key="f4-bad-segs",
                    to="ses_mgr",
                    door="cloudflare_access:dan@example.com",
                    reply_segments_json=bad_segs,
                    act="mail",
                    env={},
                    attested_actor=True,
                    now=1700000025.0,
                )
            assert exc_seg.value.code == "invalid_argument"
        assert room.message_by_key("f4-bad-segs")["code"] == "not_found"

        # 2. app: notice / explicit author_kind='app_notice' -> app_notice; refuses provenance.
        m_notice, _ = mail.send(
            kind="notice",
            body="app alert",
            key="f4-app-notice",
            to="ses_mgr",
            door="cloudflare_access:dan@example.com",
            act="mail",
            env={},
            attested_actor=True,
            now=1700000030.0,
        )
        assert m_notice["author_kind"] == "app_notice" and m_notice["original_text"] is None

        m_steer_notice, _ = mail.send(
            kind="steer",
            body="app automated steer",
            key="f4-app-steer-notice",
            to="ses_worker",
            door="paired:cred-abc",
            author_kind="app_notice",
            act="mail",
            env={},
            attested_actor=True,
            now=1700000031.0,
        )
        assert m_steer_notice["author_kind"] == "app_notice" and m_steer_notice["door"] == "paired:cred-abc"

        with pytest.raises(StateRefused) as exc_np:
            mail.send(
                kind="steer",
                body="bad",
                key="f4-notice-with-orig",
                to="ses_worker",
                door="paired:cred-abc",
                author_kind="app_notice",
                original_text="nope",
                act="mail",
                env={},
                attested_actor=True,
            )
        assert exc_np.value.code == "invalid_argument"

        # 3. app: loopback -> author_not_recorded; refuses dan_app / provenance; missing/bad door refuses invalid_door.
        m_lb, _ = mail.send(
            kind="steer",
            body="loopback note",
            key="f4-loopback",
            to="ses_mgr",
            door="loopback",
            act="mail",
            env={},
            attested_actor=True,
            now=1700000035.0,
        )
        assert m_lb["door"] == "loopback" and m_lb["author_kind"] == "author_not_recorded"

        for kwargs in (
            {"author_kind": "dan_app"},
            {"original_text": "spoof"},
            {"reply_segments_json": segs},
        ):
            with pytest.raises(StateRefused) as exc_lb:
                mail.send(
                    kind="steer",
                    body="spoof",
                    key="f4-loopback-spoof",
                    to="ses_mgr",
                    door="loopback",
                    act="mail",
                    env={},
                    attested_actor=True,
                    **kwargs,
                )
            assert exc_lb.value.code == "invalid_argument"

        for bad_door in (None, "", "tailscale:dan", "cloudflare_access:"):
            with pytest.raises(StateRefused) as exc_bd:
                mail.send(
                    kind="steer",
                    body="bad door",
                    key="f4-bad-door",
                    to="ses_mgr",
                    door=bad_door,
                    act="mail",
                    env={},
                    attested_actor=True,
                )
            assert exc_bd.value.code == "invalid_door"

        # 4. Non-app senders (job, engine, claude-host, agent session, None) derive exact author_kind and refuse provenance.
        _setup_cgroup(tmp_path, monkeypatch, "oc-mem-claims")
        m_job, _ = mail.send(
            kind="notice",
            body="claims notice",
            key="f4-job-notice",
            to="role:primary",
            act="notice",
            env={},
            attested_actor=True,
            now=1700000040.0,
        )
        assert m_job["sender"] == "job:oc-mem-claims" and m_job["author_kind"] == "job" and m_job["door"] is None

        with store.write("state") as tx:
            m_eng, _ = state_messages.send_message(
                tx,
                kind="notice",
                body="engine notice",
                key="f4-eng-notice",
                to="ses_mgr",
                system_sender="engine",
                now=1700000041.0,
            )
        assert m_eng["author_kind"] == "job" and m_eng["door"] is None

        m_agent, _ = mail.send(
            kind="steer",
            body="agent steer",
            key="f4-agent-steer",
            to="ses_worker",
            env={"OPENCODE_SESSION_ID": "ses_mgr"},
            now=1700000042.0,
        )
        assert m_agent["author_kind"] == "agent" and m_agent["door"] is None

        with pytest.raises(StateRefused) as exc_spoof:
            mail.send(
                kind="steer",
                body="spoofed",
                key="f4-agent-spoof",
                to="ses_worker",
                original_text="fake dan",
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
            )
        assert exc_spoof.value.code == "invalid_argument"

        with pytest.raises(StateRefused) as exc_spoof2:
            mail.send(
                kind="steer",
                body="spoofed",
                key="f4-agent-spoof2",
                to="ses_worker",
                author_kind="dan_app",
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
            )
        assert exc_spoof2.value.code == "invalid_argument"

        # 5. carry rows null all 4 F4 columns even when root was a Dan-door dan_app row!
        with store.write("state") as tx:
            carried, created_c = state_messages.carry(tx, m_desk["id"], now=1700000050.0)
            assert created_c is True
            assert carried["kind"] == "carry"
            assert carried["carry_of"] == m_desk["id"]
            assert carried["door"] is None
            assert carried["original_text"] is None
            assert carried["reply_segments_json"] is None
            assert carried["author_kind"] is None

        # 6. Rule 7: with 'app' kept, missing or broken F4 refuses required_piece_missing:F4.
        empty_cfg = _write_test_ownership(tmp_path, name="no_f4.toml", include_f4=False)
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", empty_cfg)
        with pytest.raises(StateRefused) as exc_r7a:
            mail.send(kind="notice", body="x", key="r7-miss", to="ses_mgr", env={"OPENCODE_SESSION_ID": "ses_mgr"})
        assert exc_r7a.value.code == "required_piece_missing:F4"

        broken_cfg = _write_test_ownership(
            tmp_path,
            name="broken_f4.toml",
            include_f4=False,
            extra_fillers=(
                '[[extension_fillers]]\n'
                'piece = "F4"\n'
                'factory = "nonexistent_f4_pkg_for_rule7_test:build"\n'
                'interfaces = ["X14"]\n'
                'store_modules = []\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", broken_cfg)
        with pytest.raises(StateRefused) as exc_r7b:
            mail.send(kind="notice", body="x", key="r7-broken", to="ses_mgr", env={"OPENCODE_SESSION_ID": "ses_mgr"})
        assert exc_r7b.value.code == "required_piece_missing:F4"

        # 7. Rule 5: core-only build ('app' absent from SCHEMA_CODE_VERSIONS & store) succeeds with empty TOML.
        no_app = {k: v for k, v in store_mod.SCHEMA_CODE_VERSIONS.items() if k != "app"}
        monkeypatch.setattr(store_mod, "SCHEMA_CODE_VERSIONS", no_app)
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", empty_cfg)
        core_store = Store.memory()
        try:
            state_schema.ensure(core_store)
            _seed_session(core_store, "ses_core_mgr", role="manager")
            core_mail = Mail(core_store)
            m_r5, _ = core_mail.send(
                kind="notice",
                body="core-only",
                key="r5-core",
                to="ses_core_mgr",
                env={"OPENCODE_SESSION_ID": "ses_core_mgr"},
                now=1700000060.0,
            )
            assert m_r5["door"] is None and m_r5["author_kind"] is None
        finally:
            core_store.close()
    finally:
        store.close()


def test_room_sessions_overlapping_and_seat_by_number_with_eqp() -> None:
    """Room.sessions_overlapping (disjoint UNION ALL + filters + paging) and Room.seat_by_number (O24) with zero scans."""
    store = _open_full_store()
    room = Room.over(store)
    try:
        # Closed before window [100, 200] -> excluded.
        _seed_session(store, "s-before", engine="claude", role="manager", started_at=10.0, live_state="stopped", last_activity_at=99.0)
        # Closed overlapping window (started before, closed inside) -> included.
        _seed_session(store, "s-closed-in", engine="claude", role="manager", program="[ap:PRG001]", started_at=50.0, live_state="stopped", last_activity_at=150.0)
        # Open started at 50.0 (tie on started_at!) -> included.
        _seed_session(store, "s-open-tie", engine="opencode", role="worker", program="[ap:PRG001]", started_at=50.0)
        # Open started inside window -> included.
        _seed_session(store, "s-open-in", engine="antigravity", role="manager", seat="role:primary", seat_number=2, holds_seat=1, socket="[ap:SOC002]", label="mgr-2", started_at=180.0)
        # Historical seat_number=1 -> for seat_by_number.
        _seed_session(store, "s-hist-seat1", engine="claude", role="manager", seat="role:primary", seat_number=1, holds_seat=0, socket="[ap:SOC001]", label="mgr-1", started_at=40.0, live_state="stopped", last_activity_at=90.0)
        # Started after window -> excluded.
        _seed_session(store, "s-after", engine="claude", role="worker", started_at=201.0)

        # Invalid arguments on sessions_overlapping.
        for args, kwargs in (
            ((200.0, 100.0), {}),
            ((float("nan"), 200.0), {}),
            ((True, 200.0), {}),
            ((100.0, 200.0), {"engine": "bogus"}),
            ((100.0, 200.0), {"limit": 501}),
        ):
            ans = room.sessions_overlapping(*args, **kwargs)
            assert ans["ok"] is False and ans["code"] == "invalid_argument"

        # Paginate across [100, 200] with limit=1 (exercises tie at started_at=50.0).
        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            got: list[str] = []
            cur: str | None = None
            while True:
                p = room.sessions_overlapping(100.0, 200.0, limit=1, cursor=cur)
                assert p["ok"] is True
                got.extend(item["id"] for item in p["items"])
                if not p["has_more"]:
                    assert p["next_cursor"] is None
                    break
                cur = p["next_cursor"]
            assert got == ["s-closed-in", "s-open-tie", "s-open-in"]

            # Filters: engine, role, program.
            f1 = room.sessions_overlapping(100.0, 200.0, role="manager")
            assert [i["id"] for i in f1["items"]] == ["s-closed-in", "s-open-in"]
            f2 = room.sessions_overlapping(100.0, 200.0, engine="opencode", program="[ap:PRG001]")
            assert [i["id"] for i in f2["items"]] == ["s-open-tie"]

            # Room.seat_by_number (O24).
            hit1 = room.seat_by_number("role:primary", 1)
            assert hit1["ok"] is True
            assert hit1["data"]["id"] == "s-hist-seat1"
            assert hit1["data"]["socket"] == "[ap:SOC001]"
            assert hit1["data"]["seat_number"] == 1
            assert hit1["data"]["holds_seat"] is False

            hit2 = room.seat_by_number("role:primary", 2)
            assert hit2["ok"] is True and hit2["data"]["id"] == "s-open-in" and hit2["data"]["holds_seat"] is True
            assert room.seat_by_number("role:primary", 99)["code"] == "not_found"
        finally:
            store.db.set_trace_callback(None)

        for bad_args in (("", 1), ("role:primary", 0), ("role:primary", -1), ("role:primary", True), ("role:primary", "1")):
            ans = room.seat_by_number(*bad_args)  # type: ignore[arg-type]
            assert ans["ok"] is False and ans["code"] == "invalid_argument"

        for sql in [q for q in traced if q.lstrip().upper().startswith("SELECT") and "sessions" in q]:
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + sql)]
            assert all("SCAN sessions" not in p for p in plans), f"table scan on sessions: {sql} -> {plans}"
    finally:
        store.close()


def test_memory_job_attestation_and_oc_seat_close_session_cmd_close(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production TOML memory-job attestation + the real claims terminal close across all 3 engines."""
    from memory import claims

    store = _open_full_store()
    room = Room.over(store)
    try:
        # 1. Production TOML attests job:oc-mem-claims (incl. 'notice'), job:oc-mem-ingest ('own_failure'),
        #    and app:oc-manager-app (registered in C0 after 9g cgroup exclusivity).
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", PROD_OWNERSHIP)
        _seed_session(store, "ses_primary", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
        _setup_cgroup(tmp_path, monkeypatch, "oc-mem-claims")
        mail = Mail(store)
        msg, _ = mail.send(kind="notice", body="claims alert", key="prod-claims-n1", to="role:primary", act="notice", env={}, attested_actor=True)
        assert msg["sender"] == "job:oc-mem-claims" and msg["author_kind"] == "job"

        _setup_cgroup(tmp_path, monkeypatch, "oc-mem-ingest")
        msg_ing, _ = mail.send(kind="notice", body="ingest failed", key="prod-ingest-n1", to="role:primary", act="own_failure", env={}, attested_actor=True)
        assert msg_ing["sender"] == "job:oc-mem-ingest"

        _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
        msg_app, _ = mail.send(kind="notice", body="app notice", key="prod-app-n1", to="role:primary", door="cloudflare_access:dan@example.com", act="mail", env={}, attested_actor=True)
        assert msg_app["sender"] == "app:oc-manager-app" and msg_app["author_kind"] == "app_notice" and msg_app["door"] == "cloudflare_access:dan@example.com"

        # 2. [ap:8A9S5O] rev 14, "Claims and terminal cutoffs": the actual claims timeout calls
        # close_session directly, never cmd_close (the everyday park door), and keeps its job authority.
        _setup_cgroup(tmp_path, monkeypatch, "oc-mem-claims")
        _seed_session(store, "cc-claims-1", engine="claude", generation=2, started_by_job="job:oc-mem-claims")
        _seed_session(store, "agy-claims-1", engine="antigravity", generation=3, started_by_job="job:oc-mem-claims")
        _seed_session(store, "oc-claims-1", engine="opencode", started_by_job="job:oc-mem-claims")
        _seed_session(store, "cc-other-1", engine="claude", generation=1, started_by_job="job:oc-optimizer")

        host_calls: list[tuple[str, dict[str, Any]]] = []
        oc_interrupts: list[str] = []

        class _Host:
            def call(self, method: str, **params: Any) -> dict[str, Any]:
                host_calls.append((method, dict(params)))
                return {
                    "status": "already_absent",
                    "code": None,
                    "reason": "close",
                    "pids": [],
                    "scope": "identity_carrying_only",
                    "detail": "already_absent (test fixture)",
                    "unknown_proc_entries": [],
                }

        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (oc_interrupts.append(sid), (200, {"ok": True}))[1])
        host = _Host()

        for sid in ("cc-claims-1", "agy-claims-1", "oc-claims-1"):
            closed = claims._close_claims_session(sid, store_handle=store, room=room, host=host, env={})
            assert closed == {
                "ok": True, "session": sid, "changed": True,
                "close_requested_at": room.session(sid, live=False)["data"]["close_requested_at"],
            }
            row = room.session(sid, live=False)["data"]
            assert row["close_requested_at"] is not None
            assert row["close_requested_by"] == "job:oc-mem-claims"
            assert row["parked_reason"] is None
        assert ("close_session", {"session_id": "cc-claims-1", "generation": 2}) in host_calls
        assert ("antigravity", {"operation": "close", "session_id": "agy-claims-1", "generation": 3}) in host_calls
        assert oc_interrupts == ["oc-claims-1"]
        assert room.session("cc-claims-1", live=False)["data"]["close_requested_by"] == "job:oc-mem-claims"

        # Closing another job's session refuses no_authority.
        refused = claims._close_claims_session("cc-other-1", store_handle=store, room=room, host=host, env={})
        assert refused["ok"] is False and refused["code"] == "no_authority"
        other = room.session("cc-other-1", live=False)["data"]
        assert other["close_requested_at"] is None and other["parked_reason"] is None

        # 3. app:oc-manager-app close requires Dan door 1 or 2 (refuses loopback and None).
        cfg = _write_test_ownership(tmp_path)
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
        _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
        for bad_door in (None, "loopback"):
            with pytest.raises(oc_backend.SeatError) as exc_dd:
                oc_seat.close_session("cc-other-1", store=store, room=room, host=host, env={}, attested_actor=True, door=bad_door)
            assert exc_dd.value.code == "dan_door_required"

        res = oc_seat.close_session(
            "cc-other-1",
            store=store,
            room=room,
            host=host,
            env={},
            attested_actor=True,
            door="paired:cred-9",
        )
        assert res["changed"] is True and res["engine"] == "claude" and res["generation"] == 1
        assert room.session("cc-other-1", live=False)["data"]["close_requested_by"] == "app:oc-manager-app"
    finally:
        store.close()


def test_oc_seat_dispatch_two_tx_app_mode_all_three_engines_and_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """oc_seat.dispatch_two_tx(..., attested_app_start=True, door=...) across Claude, OpenCode, and Neon + Tx 2 rollback."""
    cfg = _write_test_ownership(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
    store = _open_full_store()
    room = Room.over(store)
    try:
        # Mutual exclusion & invalid args.
        with pytest.raises(oc_backend.SeatError) as exc_both:
            oc_seat.dispatch_two_tx(
                store=store, room=room, engine="opencode", role="worker", program=None, socket=None,
                body="x", m1_key="k-both", attested_job_start=True, attested_app_start=True,
                door="cloudflare_access:dan@example.com", no_wait=True, env={},
            )
        assert exc_both.value.code == "invalid_argument"
        with pytest.raises(oc_backend.SeatError) as exc_par:
            oc_seat.dispatch_two_tx(
                store=store, room=room, engine="opencode", role="worker", program=None, socket=None,
                body="x", m1_key="k-par", parent="p1", attested_app_start=True,
                door="cloudflare_access:dan@example.com", no_wait=True, env={},
            )
        assert exc_par.value.code == "invalid_argument"
        with pytest.raises(oc_backend.SeatError) as exc_lb:
            oc_seat.dispatch_two_tx(
                store=store, room=room, engine="opencode", role="worker", program=None, socket=None,
                body="x", m1_key="k-lb", attested_app_start=True,
                door="loopback", no_wait=True, env={},
            )
        assert exc_lb.value.code == "dan_door_required"

        host_calls: list[tuple[str, dict[str, Any]]] = []
        oc_counter = [0]
        oc_interrupts: list[str] = []

        class _Host:
            def __init__(self) -> None:
                self.n = 0

            def call(self, method: str, **params: Any) -> dict[str, Any]:
                host_calls.append((method, dict(params)))
                if method == "launch":
                    self.n += 1
                    sid = f"cc-app-{self.n}"
                    _seed_session(store, sid, engine="claude", role=params["role"], row=(params.get("start_args") or {}).get("row"), generation=1)
                    return {"session": sid}
                if method == "antigravity" and params.get("operation") == "launch":
                    self.n += 1
                    sid = f"agy-app-{self.n}"
                    _seed_session(store, sid, engine="antigravity", role=params["role"], row=(params.get("start_args") or {}).get("row"), generation=1)
                    return {"session": sid}
                if method == "close_session" or (method == "antigravity" and params.get("operation") == "close"):
                    return {
                        "status": "already_absent",
                        "code": None,
                        "reason": "close",
                        "pids": [],
                        "scope": "identity_carrying_only",
                        "detail": "already_absent (test fixture)",
                        "unknown_proc_entries": [],
                    }
                return {"ok": True}

        def _fake_oc_create(**_kw: Any) -> dict[str, Any]:
            oc_counter[0] += 1
            return {"id": f"ses_app_{oc_counter[0]}"}

        monkeypatch.setattr(oc_client, "oc_create_session", _fake_oc_create)
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (oc_interrupts.append(sid), (200, {"ok": True}))[1])
        host = _Host()

        for engine, model_id in (
            ("claude", "anthropic/claude-opus-5-5"),
            ("opencode", "openai/gpt-5.4"),
            ("antigravity", "antigravity/gemini-4-neon"),
        ):
            res = oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine=engine,
                role="worker",
                program=None,
                socket=None,
                body=f"write note on {engine}",
                m1_key=f"m1-app-{engine}",
                model=model_id if engine != "opencode" else None,
                requested_model=model_id,
                row="NOTE.writer",
                close_on_done=1,
                no_wait=True,
                env={},
                attested_app_start=True,
                door="cloudflare_access:dan@example.com",
                host=host,
                now=2000.0,
            )
            assert res["deduped"] is False and res["ring_id"] is None and res["engine"] == engine
            msg = room.message(res["message_id"])["data"]
            assert msg["sender"] == "app:oc-manager-app"
            assert msg["door"] == "cloudflare_access:dan@example.com"
            assert msg["author_kind"] == "app_notice"

        # Tx 2 refusal triggers rollback close + engine stop.
        def _boom_send(*_args: Any, **_kwargs: Any) -> Any:
            raise StateRefused("forced_tx2_fail", "simulated tx2 failure")

        monkeypatch.setattr(state_messages, "send_message", _boom_send)
        with pytest.raises(oc_backend.SeatError) as exc_rb:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                body="will fail",
                m1_key="m1-app-rollback",
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
                no_wait=True,
                env={},
                attested_app_start=True,
                door="paired:cred-7",
                host=host,
                now=2010.0,
            )
        assert exc_rb.value.code == "forced_tx2_fail"
        orphan_id = f"cc-app-{host.n}"
        orphan = room.session(orphan_id, live=False)["data"]
        assert orphan["close_requested_at"] == 2010.0
        assert orphan["close_requested_by"] == "app:oc-manager-app"
        assert ("close_session", {"session_id": orphan_id, "generation": 1}) in host_calls
    finally:
        store.close()


def test_oc_seat_launch_manager_session_all_three_engines_and_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """oc_seat.launch_manager_session across Claude, OpenCode, and Neon: case 4 seating, the App's case-6 hand-over over a live holder, the terminal's live-holder guard, replacement, dedupe, rollback."""
    cfg = _write_test_ownership(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
    proc = _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-mgr")
    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
    monkeypatch.setattr(
        room_mod,
        "_read_opencode_live_state",
        lambda _sid, **_kw: {"idle_since": None, "tokens": None, "live_context": None, "last_turn_outcome": None},
    )

    store = _open_full_store()
    room = Room.over(store)
    try:
        host_calls: list[tuple[str, dict[str, Any]]] = []
        oc_counter = [0]
        oc_interrupts: list[str] = []

        class _Host:
            def __init__(self) -> None:
                self.n = 0

            def call(self, method: str, **params: Any) -> dict[str, Any]:
                host_calls.append((method, dict(params)))
                if method == "launch":
                    self.n += 1
                    sid = f"cc-mgr-{self.n}"
                    pid = 5000 + self.n
                    _write_proc_stat(proc, pid, 999)
                    _seed_session(store, sid, engine="claude", role="manager", generation=1, pid=pid, pid_start=999, boot_id="boot-mgr")
                    return {"session": sid}
                if method == "antigravity" and params.get("operation") == "launch":
                    self.n += 1
                    sid = f"agy-mgr-{self.n}"
                    pid = 6000 + self.n
                    _write_proc_stat(proc, pid, 888)
                    _seed_session(store, sid, engine="antigravity", role="manager", generation=1, pid=pid, pid_start=888, boot_id="boot-mgr")
                    return {"session": sid}
                if method == "close_session" or (method == "antigravity" and params.get("operation") == "close"):
                    return {
                        "status": "already_absent",
                        "code": None,
                        "reason": "close",
                        "pids": [],
                        "scope": "identity_carrying_only",
                        "detail": "already_absent (test fixture)",
                        "unknown_proc_entries": [],
                    }
                return {"ok": True}

        def _fake_oc_create(**_kw: Any) -> dict[str, Any]:
            oc_counter[0] += 1
            return {"id": f"ses_mgr_{oc_counter[0]}"}

        monkeypatch.setattr(oc_client, "oc_create_session", _fake_oc_create)
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (oc_interrupts.append(sid), (200, {"ok": True}))[1])
        host = _Host()

        # App mode on loopback refuses dan_door_required before any engine call.
        with pytest.raises(oc_backend.SeatError) as exc_lb:
            oc_seat.launch_manager_session(
                store=store, room=room, engine="claude", body="boot", m1_key="mgr-lb",
                number=1, no_wait=True, attested_app_start=True, door="loopback", env={}, host=host,
            )
        assert exc_lb.value.code == "dan_door_required"
        assert host_calls == []

        # Tx 2 rollback when number=None on brand-new seat (CLI mode uses close_failed_start + engine stop).
        with pytest.raises(oc_backend.SeatError) as exc_nr:
            oc_seat.launch_manager_session(
                store=store, room=room, engine="claude", body="boot", m1_key="mgr-no-num",
                model="anthropic/claude-opus-5-5", variant="high", cwd="/tmp/w",
                number=None, no_wait=True, attested_app_start=False, host=host, now=3000.0,
            )
        assert exc_nr.value.code == "number_required"
        assert room.session("cc-mgr-1", live=False)["data"]["close_requested_by"] == "claude-host"
        assert ("close_session", {"session_id": "cc-mgr-1", "generation": 1}) in host_calls

        # 1. Fresh Claude Manager seat via attested App start (seat_number=1).
        r1 = oc_seat.launch_manager_session(
            store=store, room=room, engine="claude", body="manager 1", m1_key="mgr-k1",
            model="anthropic/claude-opus-5-5", variant="high", cwd="/tmp/w", system_prompt="sys",
            number=1, no_wait=True, attested_app_start=True, door="cloudflare_access:dan@example.com",
            env={}, host=host, now=3010.0,
        )
        assert r1["seat"] == "role:primary" and r1["seat_number"] == 1 and r1["deduped"] is False and r1["engine"] == "claude"
        m1 = room.message(r1["message_id"])["data"]
        assert m1["sender"] == "app:oc-manager-app" and m1["author_kind"] == "app_notice" and m1["door"] == "cloudflare_access:dan@example.com"

        # M1 key dedupe does NOT launch a second process.
        calls_before = len(host_calls)
        r1_dup = oc_seat.launch_manager_session(
            store=store, room=room, engine="claude", body="manager 1", m1_key="mgr-k1",
            no_wait=True, attested_app_start=True, door="cloudflare_access:dan@example.com",
            env={}, host=host, now=3011.0,
        )
        assert r1_dup["deduped"] is True and r1_dup["session"] == r1["session"] and len(host_calls) == calls_before

        # A terminal launch (no attested identity) is the case-4 bootstrap only: a live holder refuses it
        # BEFORE any engine call.
        with pytest.raises(oc_backend.SeatError) as exc_live:
            oc_seat.launch_manager_session(
                store=store, room=room, engine="antigravity", body="manager 2", m1_key="mgr-k2-blocked",
                no_wait=True, attested_app_start=False, env={}, host=host, now=3012.0,
            )
        assert exc_live.value.code == "primary_already_seated"
        assert len(host_calls) == calls_before

        # Dan's attested New Manager press over a live holder is the hand-over (§3.5 case 6): the new session
        # takes role:primary from the holder it names; the outgoing Manager keeps its number and stays open.
        r_ho = oc_seat.launch_manager_session(
            store=store, room=room, engine="claude", body="manager 2 claude", m1_key="mgr-k2-handover",
            model="anthropic/claude-opus-5-5", variant="xhigh", cwd="/tmp/w",
            no_wait=True, attested_app_start=True, door="cloudflare_access:dan@example.com",
            env={}, host=host, now=3015.0,
        )
        assert r_ho["seat"] == "role:primary" and r_ho["seat_number"] == 2 and r_ho["engine"] == "claude"
        assert room.seat("role:primary")["data"]["holder"] == r_ho["session"]
        outgoing = room.session(r1["session"], live=False)["data"]
        assert outgoing["close_requested_at"] is None
        assert room.seat_by_number("role:primary", 1)["data"]["id"] == r1["session"]
        assert ("close_session", {"session_id": r1["session"], "generation": 1}) not in host_calls

        # The App's attested act binds role:primary only: any other seat refuses by name.
        from engine.state import seat_write_modules
        _seed_session(store, "ses-inbox-try", engine="opencode", role="inbox")
        with pytest.raises(StateRefused) as exc_seat:
            with store.write(seat_write_modules()) as tx:
                state_sessions.seat(
                    tx, seat="role:inbox", session="ses-inbox-try", expect_holder=None,
                    first_input={"key": "k-inbox-try", "kind": "steer", "sender": "app:oc-manager-app",
                                 "body": "x", "delivery": "steer"},
                    attested_actor=True, env={}, number=1, now=3016.0,
                )
        assert exc_seat.value.code == "no_authority"

        # 2. Simulate holder process gone (remove /proc/<pid>/stat) -> Neon replacement succeeds (seat_number=3).
        (proc / str(5000 + host.n) / "stat").unlink()
        r2 = oc_seat.launch_manager_session(
            store=store, room=room, engine="antigravity", body="manager 3 neon", m1_key="mgr-k2",
            model="antigravity/gemini-4-neon", variant="xhigh", cwd="/tmp/w",
            no_wait=True, attested_app_start=False, host=host, now=3020.0,
        )
        assert r2["seat"] == "role:primary" and r2["seat_number"] == 3 and r2["engine"] == "antigravity"
        m2 = room.message(r2["message_id"])["data"]
        assert m2["sender"] == "engine" and m2["author_kind"] == "job" and m2["door"] is None

        # 3. Close Neon holder via close_session -> OpenCode replacement succeeds (seat_number=4).
        oc_seat.close_session(r2["session"], store=store, room=room, host=host, env={}, attested_actor=True, door="paired:cred-1")
        r3 = oc_seat.launch_manager_session(
            store=store, room=room, engine="opencode", body="manager 3 oc", m1_key="mgr-k3",
            requested_model="openai/gpt-5.4",
            no_wait=True, attested_app_start=True, door="paired:cred-1",
            env={}, host=host, now=3030.0,
        )
        assert r3["seat"] == "role:primary" and r3["seat_number"] == 4 and r3["engine"] == "opencode"
        assert room.seat("role:primary")["data"]["holder"] == r3["session"]
        assert room.seat_by_number("role:primary", 4)["data"]["id"] == r3["session"]
    finally:
        store.close()


def test_oc_room_session_verb_u2_p18_json_and_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """oc_room.py U2-P18 session verb (--json, --index-only, --fresh refusal, not_found, human text)."""
    db_path = tmp_path / "u2p18" / "engine.sqlite3"
    store = Store.open(db_path, create=True)
    try:
        state_schema.ensure(store)
        app_schema.ensure(store)
        purge_schema.ensure(store)  # Locked §2.2: session projects the recorded purge state.
        _seed_session(
            store,
            "cc-p18-1",
            engine="claude",
            role="manager",
            row="MGR.primary",
            program="[ap:PRG180]",
            socket="[ap:SOC180]",
            model="anthropic/claude-opus-5-5",
            generation=2,
            login="max-a",
            login_dir="/tmp/login-a",
            started_at=500.0,
        )
    finally:
        store.close()

    # 1. --json --index-only returns all 21 locked U2-P18 keys cleanly with zero TypeError.
    rc = oc_room.main(["session", "cc-p18-1", "--json", "--index-only", "--db", str(db_path)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    data = payload["data"]
    assert U2_P18_SESSION_KEYS.issubset(set(data.keys()))
    assert data["id"] == "cc-p18-1"
    assert data["engine"] == "claude"
    assert data["role"] == "manager"
    assert data["row"] == "MGR.primary"
    assert data["model"] == "anthropic/claude-opus-5-5"
    assert data["generation"] == 2
    assert data["login"] == "max-a"
    assert data["context_tokens"] is None
    assert data["live_state"] == "running"  # Locked §2.2: current lifecycle projection.

    # 2. Missing session -> not_found envelope.
    rc_miss = oc_room.main(["session", "cc-absent", "--json", "--index-only", "--db", str(db_path)])
    assert rc_miss == 1
    miss_payload = json.loads(capsys.readouterr().out)
    assert miss_payload["ok"] is False and miss_payload["error"]["code"] == "not_found"

    # 3. --fresh -> refused with invalid_argument (exit 2).
    rc_fresh = oc_room.main(["session", "cc-p18-1", "--json", "--fresh", "--db", str(db_path)])
    assert rc_fresh == 2
    fresh_payload = json.loads(capsys.readouterr().out)
    assert fresh_payload["ok"] is False and fresh_payload["error"]["code"] == "invalid_argument"

    # 4. Human text render shows stored U2-P18 fields with zero legacy display/account fallback.
    rc_txt = oc_room.main(["session", "cc-p18-1", "--index-only", "--db", str(db_path)])
    assert rc_txt == 0
    txt = capsys.readouterr().out
    assert "session:cc-p18-1" in txt
    assert "engine claude" in txt
    assert "role manager" in txt
    assert "row MGR.primary" in txt
    assert "model anthropic/claude-opus-5-5" in txt
    assert "generation 2" in txt
    assert "login max-a" in txt

    # 5. End-to-end fresh-subprocess CLI proof against the private tmp_path store (zero live-store contact).
    env = dict(os.environ)
    env["OC_ENGINE_DIR"] = str(db_path.parent)
    proc_res = subprocess.run(
        [sys.executable, str(WT_ROOT / "scripts" / "oc_room.py"), "session", "cc-p18-1", "--json", "--index-only", "--db", str(db_path)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_res.returncode == 0, proc_res.stderr
    cli_payload = json.loads(proc_res.stdout)
    assert cli_payload["ok"] is True
    assert U2_P18_SESSION_KEYS.issubset(set(cli_payload["data"].keys()))
    assert cli_payload["data"]["id"] == "cc-p18-1" and cli_payload["data"]["row"] == "MGR.primary"
