"""Unit 2 owed widenings leg 2 (C1–C4): refusals module, Dan-door unification, oc_common workflowy_endpoint, oc_room.main."""
from __future__ import annotations

import ast
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import threading
import tomllib
from typing import Any

import pytest

import oc_backend
import oc_common
import oc_room
import oc_seat
import workflowy_endpoint
from engine import identity
from engine.purge import schema as purge_schema
from engine.refusals import (
    REFUSALS_SCHEMA,
    RETENTION_DAYS,
    RETENTION_SECONDS,
    SCHEMA_NAME as REFUSALS_SCHEMA_NAME,
    ensure as ensure_refusals,
    prune_refusals,
    record_refusal,
    record_refusal_after_rollback,
)
from engine.room import Room
from engine.state import StateRefused, cutover
from engine.state.schema import ensure as ensure_state
from engine.store import ALLOWED_MODULE_PAIRS, MODULES, SCHEMA_CODE_VERSIONS, Store, StoreError, WriteRefused

REPO = Path(__file__).resolve().parent.parent
FIELD_OWNERSHIP_PATH = REPO / "config" / "field_ownership.toml"

_REFUSALS_COLS = (
    "id",
    "at",
    "act",
    "code",
    "engine",
    "provider",
    "pool",
    "login",
    "model",
    "program",
    "session",
    "caller",
    "detail",
)

_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "antigravity/gemini-4-neon": {"family": "gemini"},
        "deepseek/deepseek-v4-1": {"family": "deepseek"},
    }
}


def _setup_cgroup_attestation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit_base: str) -> None:
    ns_link = tmp_path / f"cgroup-ns-{unit_base}"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(identity.INIT_CGROUP_NS)
    cgroup_file = tmp_path / f"cgroup-{unit_base}"
    cgroup_file.write_text(f"0::/system.slice/{unit_base}.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cgroup_file)


def _open_state_and_refusals() -> tuple[Store, Room]:
    store = Store.memory()
    ensure_state(store)
    ensure_refusals(store)
    # [ap:40QKKD] rev 5 §2.2: Room.session projects purge_state with one primary-key read on purges.
    purge_schema.ensure(store)
    return store, Room.over(store)


# ------------------------------------------------------------------ C1 · O27 #9 refusals module, Room.refusals, retention, I-13


def test_c1_refusals_schema_ddl_prefix_isolation_and_cutover_7a(tmp_path: Path):
    assert REFUSALS_SCHEMA_NAME == "refusals"
    assert "refusals" in MODULES
    assert SCHEMA_CODE_VERSIONS["refusals"] == (1, "kept")
    assert all("refusals" not in pair for pair in ALLOWED_MODULE_PAIRS)

    store = Store.memory()
    try:
        assert ensure_state(store) == 9
        assert ensure_refusals(store) == 1
        assert ensure_refusals(store) == 1  # idempotent

        cols = store.read("PRAGMA table_info(refusals_events)")
        assert tuple(c["name"] for c in cols) == _REFUSALS_COLS
        assert all(c["dflt_value"] is None for c in cols)
        assert store.read("PRAGMA foreign_key_list(refusals_events)") == []
        assert store.read("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='refusals_events'") == []

        tbl_sql = store.read("SELECT sql FROM sqlite_master WHERE type='table' AND name='refusals_events'")[0]["sql"]
        assert "AUTOINCREMENT" in tbl_sql

        indexes = [
            r["name"]
            for r in store.read(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='refusals_events' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        ]
        assert indexes == ["refusals_events_at_id"]

        # Single-module isolation: refusals cannot write state tables, nor pair with state.
        with pytest.raises((WriteRefused, StoreError)):
            with store.write("refusals") as tx:
                tx.execute(
                    "INSERT INTO programs (id, kind, title, lifecycle, started_at, started_by) "
                    "VALUES ('[ap:REF001]', 'quick', 't', 'open', 1.0, 'engine')"
                )
        with pytest.raises(StoreError):
            with store.write(("refusals", "state")):
                pass
    finally:
        store.close()

    # cutover.apply_7a installs 'refusals' on a fresh tmp_path store.
    db_path = tmp_path / "cutover_7a.sqlite3"
    summary = cutover.apply_7a(db_path)
    assert "refusals" in summary["kept_schemas"]
    assert summary["versions"]["refusals"] == 1


def test_c1_field_ownership_toml_usage_db_and_refusals_rows_and_no_manager_app():
    raw = tomllib.loads(FIELD_OWNERSHIP_PATH.read_text(encoding="utf-8"))

    actors_by_id = {row["id"]: row for row in raw["non_session_actors"]}
    assert "app:oc-manager-app" in actors_by_id  # landed by C0 per locked 06-s6:126
    assert actors_by_id["app:oc-manager-app"]["kind"] == "app"
    assert actors_by_id["app:oc-manager-app"]["unit"] == "oc-manager-app.service"
    # [ap:40QKKD] rev 5 §5.6: the attested App unit files its unsettled-stop Desk item with act desk_escalate on its own row.
    assert actors_by_id["app:oc-manager-app"]["acts"] == [
        "own_failure", "mail", "close", "seal", "reopen", "pause", "pairing",
        "new_manager", "interrupt", "account_default", "account_switch",
        "login_renewal", "chatgpt_switch", "effort", "resume", "note_writer", "open_neon_gate",
        "desk_escalate",
    ]
    for aid, unit_name in (
        ("job:usage-db-sample", "usage-db-sample.service"),
        ("job:usage-db-backup", "usage-db-backup.service"),
    ):
        assert aid in actors_by_id
        assert actors_by_id[aid]["kind"] == "job"
        assert actors_by_id[aid]["unit"] == unit_name
        assert actors_by_id[aid]["acts"] == ["own_failure"]

    units_by_name = {row["unit"]: row for row in raw["units"]}
    for unit_name, timer_name, halt_class in (
        ("usage-db-sample.service", "usage-db-sample.timer", "run"),
        ("usage-db-backup.service", "usage-db-backup.timer", "pause"),
    ):
        u = units_by_name[unit_name]
        assert u["owner_unit"] == "unit9"
        assert u["manager"] == "system"
        assert u["class"] == "timer_job"
        assert u["timer"] == timer_name
        assert u["halt_class"] == halt_class

    refusal_fields = [row for row in raw["fields"] if row.get("block") == "engine.refusals.refusals_events"]
    assert len(refusal_fields) == 13
    assert tuple(row["column"] for row in refusal_fields) == _REFUSALS_COLS
    assert all(row["table"] == "refusals_events" and row["plane"] == "managed" for row in refusal_fields)
    assert all(row["owner_script"] == "engine.refusals.store.record_refusal" for row in refusal_fields)


def test_c1_record_refusal_post_rollback_and_stderr_on_write_failure(capsys: pytest.CaptureFixture[str]):
    store, room = _open_state_and_refusals()
    try:
        # Simulate a failing state transaction followed by post-rollback refusal recording.
        with pytest.raises(RuntimeError, match="boom"):
            with store.write("state") as tx:
                tx.execute(
                    "INSERT INTO programs (id, kind, title, lifecycle, started_at, started_by) "
                    "VALUES ('[ap:RB0001]', 'quick', 'rb', 'open', 1.0, 'engine')"
                )
                raise RuntimeError("boom")
        assert store.read("SELECT COUNT(*) AS n FROM programs")[0]["n"] == 0

        rec = record_refusal_after_rollback(
            store,
            act="dispatch",
            code="x11_refused",
            engine="claude",
            provider="anthropic",
            model="anthropic/claude-opus-5-5",
            program="[ap:RB0001]",
            caller="cc-lead-1",
            detail="excluded family",
            at=1000.5,
        )
        assert rec is not None
        assert rec["id"] == 1
        assert rec["act"] == "dispatch"
        assert rec["code"] == "x11_refused"
        assert rec["provider"] == "anthropic"
        assert rec["pool"] is None
        assert rec["login"] is None

        ans = room.refusals(since_id=0, limit=10)
        assert ans["ok"] is True
        assert ans["has_more"] is False
        assert ans["next_cursor"] is None
        assert len(ans["items"]) == 1
        assert ans["items"][0] == rec
        assert tuple(ans["items"][0].keys()) == _REFUSALS_COLS
    finally:
        store.close()

    # When refusals_events table is absent, record_refusal_after_rollback logs loudly to stderr and returns None.
    no_ref_store = Store.memory()
    try:
        ensure_state(no_ref_store)
        missing_ans = Room.over(no_ref_store).refusals()
        assert missing_ans["ok"] is False
        assert missing_ans["code"] == "unknown_coverage"

        out = record_refusal_after_rollback(no_ref_store, act="start", code="denied", detail="missing table")
        assert out is None
        err_text = capsys.readouterr().err
        assert "refusals_events write failed" in err_text
        assert "denied" in err_text
    finally:
        no_ref_store.close()


def test_c1_room_refusals_keyset_paging_and_validation():
    store, room = _open_state_and_refusals()
    try:
        ids = []
        for idx, ts in enumerate((100.0, 200.0, 200.0, 300.0, 400.0), start=1):
            row = record_refusal(
                store,
                act="dispatch",
                code=f"code_{idx}",
                engine="opencode",
                at=ts,
            )
            ids.append(row["id"])
        assert ids == [1, 2, 3, 4, 5]

        # 9d usage_db_refusals consumer paging shape: room.refusals(since_id=max_id, limit=2)
        p1 = room.refusals(since_id=0, limit=2)
        assert p1["ok"] is True
        assert [r["id"] for r in p1["items"]] == [1, 2]
        assert p1["has_more"] is True
        assert isinstance(p1["next_cursor"], str)

        p2 = room.refusals(since_id=p1["items"][-1]["id"], limit=2)
        assert [r["id"] for r in p2["items"]] == [3, 4]
        assert p2["has_more"] is True

        p3 = room.refusals(since_id=p2["items"][-1]["id"], limit=2)
        assert [r["id"] for r in p3["items"]] == [5]
        assert p3["has_more"] is False
        assert p3["next_cursor"] is None

        # since_at + since_id uses refusals_events_at_id cleanly
        at_page = room.refusals(since_id=2, since_at=200.0, limit=10)
        assert at_page["ok"] is True
        assert [r["id"] for r in at_page["items"]] == [3, 4, 5]

        # Validation refusals
        assert room.refusals(limit=501)["code"] == "invalid_argument"
        assert room.refusals(since_id=-1)["code"] == "invalid_argument"
        assert room.refusals(since_id=True)["code"] == "invalid_argument"
        assert room.refusals(since_at=float("nan"))["code"] == "invalid_argument"
    finally:
        store.close()


def test_c1_prune_refusals_30_day_limit_500_autoincrement_non_reuse_and_attestation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    assert RETENTION_DAYS == 30
    assert RETENTION_SECONDS == 30 * 86400

    store, room = _open_state_and_refusals()
    try:
        now = 10_000_000.0
        cutoff = now - RETENTION_SECONDS
        # Insert 505 old rows (< cutoff) and 2 fresh rows (>= cutoff)
        for i in range(505):
            record_refusal(store, act="dispatch", code="old", at=cutoff - 1000.0 + i)
        fresh1 = record_refusal(store, act="dispatch", code="boundary", at=cutoff)
        fresh2 = record_refusal(store, act="dispatch", code="fresh", at=cutoff + 60.0)

        # Unattested actor fails when attested_actor=True
        _setup_cgroup_attestation(tmp_path, monkeypatch, "usage-db-sample")
        with pytest.raises(StateRefused) as bad_actor:
            prune_refusals(store, now=now, attested_actor=True)
        assert bad_actor.value.code == "no_authority"

        # Attested job:oc-engine-retention deletes at most 500 in batch 1, then remaining 5 in batch 2
        _setup_cgroup_attestation(tmp_path, monkeypatch, "oc-engine-retention")
        step1 = prune_refusals(store, now=now, attested_actor=True)
        assert step1["deleted"] == 500
        assert step1["exhausted"] is False
        assert step1["cutoff"] == cutoff

        step2 = prune_refusals(store, now=now, after=step1["cursor"], attested_actor=True)
        assert step2["deleted"] == 5
        assert step2["exhausted"] is True

        remaining = room.refusals(since_id=0, limit=500)["items"]
        assert [r["id"] for r in remaining] == [fresh1["id"], fresh2["id"]]

        # Delete ALL rows past future cutoff and prove AUTOINCREMENT never reuses deleted ids (R38a-3)
        max_before_empty = fresh2["id"]
        step3 = prune_refusals(store, now=now + RETENTION_SECONDS + 3600.0, attested_actor=True)
        assert step3["deleted"] == 2
        assert room.refusals(since_id=0, limit=10)["items"] == []

        after_empty = record_refusal(store, act="dispatch", code="post_empty", at=now + RETENTION_SECONDS + 4000.0)
        assert after_empty["id"] > max_before_empty
    finally:
        store.close()


def test_c1_oc_seat_records_post_rollback_refusals_across_acts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = tmp_path / "ownership.toml"
    cfg.write_text(
        "extension_fillers = []\nmessage_key_families = []\n\n"
        '[[non_session_actors]]\nid = "app:oc-manager-app"\nkind = "app"\nunit = "oc-manager-app.service"\n'
        'acts = ["new_manager", "resume", "mail"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store, room = _open_state_and_refusals()
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:PRG001]', 'full', 'sealed prog', 'sealed', '[]', 1.0, 'engine')"
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    seat, seat_number, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES
                    ('ses_mgr_live', 'opencode', 'manager', 'anthropic/claude-opus-5-5', 1, 'b', 'sha', '/tmp/r', '/tmp/cwd', 'high',
                     'role:primary', 1, 1, 0, 'freestanding', 0, 100.0),
                    ('agy-w-ref', 'antigravity', 'worker', 'antigravity/gemini-4-neon', 2, 'b', 'sha', '/tmp/r', '/tmp/cwd', 'xhigh',
                     NULL, NULL, 0, 0, 'freestanding', 1, 100.0)"""
            )

        # 1. dispatch_two_tx refusal on sealed program -> recorded post-rollback
        with pytest.raises(oc_backend.SeatError) as exc_disp:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="claude",
                role="worker",
                program="[ap:PRG001]",
                socket="[ap:SOC001]",
                body="hi",
                m1_key="k-ref-1",
                requested_model="anthropic/claude-opus-5-5",
                env={"OPENCODE_SESSION_ID": "ses_mgr_live"},
                catalog=_CATALOG,
            )
        assert exc_disp.value.code == "program_not_open"

        # 2. launch_manager_session refusal on Dan door -> recorded post-rollback
        _setup_cgroup_attestation(tmp_path, monkeypatch, "oc-manager-app")
        with pytest.raises(oc_backend.SeatError) as exc_lm:
            oc_seat.launch_manager_session(
                store=store,
                room=room,
                engine="claude",
                body="hello",
                m1_key="k-ref-2",
                model="anthropic/claude-opus-5-5",
                attested_app_start=True,
                door="loopback",
                catalog=_CATALOG,
            )
        assert exc_lm.value.code == "dan_door_required"

        # 3. resume_session refusal on legacy door -> recorded post-rollback
        with pytest.raises(oc_backend.SeatError) as exc_res:
            oc_seat.resume_session(
                "agy-w-ref",
                attested_actor=True,
                door="door1",
                store=store,
                room=room,
                catalog=_CATALOG,
            )
        assert exc_res.value.code == "dan_door_required"

        items = room.refusals(since_id=0, limit=20)["items"]
        assert [(r["act"], r["code"]) for r in items] == [
            ("dispatch", "program_not_open"),
            ("launch_manager", "dan_door_required"),
            ("resume", "dan_door_required"),
        ]
        assert items[0]["program"] == "[ap:PRG001]"
        assert items[0]["provider"] == "anthropic"
        assert items[2]["session"] == "agy-w-ref"
        assert items[2]["engine"] == "antigravity"
    finally:
        store.close()


# ------------------------------------------------------------------ C2 · One Dan-door check (is_dan_door)


def test_c2_valid_dan_doors_retired_and_resume_uses_f4_is_dan_door(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    seat_src = (REPO / "scripts" / "oc_seat.py").read_text(encoding="utf-8")
    tree = ast.parse(seat_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            assert node.id != "_VALID_DAN_DOORS"
    assert not hasattr(oc_seat, "_VALID_DAN_DOORS")

    cfg = tmp_path / "ownership.toml"
    cfg.write_text(
        "extension_fillers = []\nmessage_key_families = []\n\n"
        '[[non_session_actors]]\nid = "app:oc-manager-app"\nkind = "app"\nunit = "oc-manager-app.service"\nacts = ["resume"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    _setup_cgroup_attestation(tmp_path, monkeypatch, "oc-manager-app")

    store, room = _open_state_and_refusals()
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'agy-door-1', 'antigravity', 'worker', 'antigravity/gemini-4-neon', 1, 'b', 'sha',
                    '/tmp/r', '/tmp/cwd', 'xhigh', 0, 0, 'freestanding', 1, 100.0
                )"""
            )

        calls: list[tuple[str, dict[str, Any]]] = []

        class _Host:
            def call(self, method: str, **params):
                calls.append((method, dict(params)))
                return {"generation": 2}

        for bad_door in (
            None,
            "",
            "loopback",
            "door1",
            "door2",
            "cloudflare_access",
            "paired_device",
            "cloudflare_access:",
            "paired:",
            "cloudflare_access: ",
            "paired: ",
        ):
            with pytest.raises(oc_backend.SeatError) as err:
                oc_seat.resume_session(
                    "agy-door-1", attested_actor=True, door=bad_door, store=store, room=room, host=_Host(), catalog=_CATALOG
                )
            assert err.value.code == "dan_door_required"
        assert calls == []

        for good_door in ("cloudflare_access:dan@example.com", "paired:cred-xyz-123"):
            out = oc_seat.resume_session(
                "agy-door-1", attested_actor=True, door=good_door, store=store, room=room, host=_Host(), catalog=_CATALOG
            )
            assert out["generation"] == 2
        assert len(calls) == 2
    finally:
        store.close()


# ------------------------------------------------------------------ C3 · oc_common.WorkflowyHTTP over workflowy_endpoint


def test_c3_oc_common_workflowy_http_real_loopback_server_and_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    received: list[dict[str, Any]] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            body = json.loads(raw)
            received.append(
                {
                    "method": "POST",
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": body,
                }
            )
            if body.get("method") == "initialize":
                reply = {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"protocolVersion": "2025-03-26", "capabilities": {}},
                }
                payload = json.dumps(reply).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "sess-c3-proof")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            elif body.get("method") == "notifications/initialized":
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif body.get("method") == "tools/call":
                reply = {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"content": [{"type": "text", "text": "pong-from-c3"}]},
                }
                payload = json.dumps(reply).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        def do_DELETE(self) -> None:
            received.append(
                {
                    "method": "DELETE",
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "session": self.headers.get("Mcp-Session-Id"),
                }
            )
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        tok_file = tmp_path / "broker.token"
        tok_file.write_text("secret-token-c3\n", encoding="utf-8")
        cfg_file = tmp_path / "opencode.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "mcp": {
                        "servers": {
                            "workflowy": {
                                "url": f"http://127.0.0.1:{port}/mcp?mode=test",
                                "headers": {"Authorization": f"Bearer {{file:{tok_file}}}"},
                            }
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        # Even if WORKFLOWY_MCP_URL is set, WorkflowyHTTP() without config_path still fails closed under conftest.
        monkeypatch.setenv("WORKFLOWY_MCP_URL", f"http://127.0.0.1:{port}/mcp")
        with pytest.raises(workflowy_endpoint.WorkflowyEndpointError) as exc_fail:
            asyncio.run(oc_common.WorkflowyHTTP()._open_once())
        assert exc_fail.value.code == "workflowy_endpoint_not_declared"

        async def _roundtrip() -> str:
            async with oc_common.WorkflowyHTTP(config_path=cfg_file) as wf:
                assert isinstance(wf, oc_common.Workflowy)
                assert hasattr(wf, "_call_lock")
                assert not hasattr(wf, "_deadline")
                return await wf.call("system", "ping", {})

        out = asyncio.run(_roundtrip())
        assert out == "pong-from-c3"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

    assert [r["method"] for r in received] == ["POST", "POST", "POST", "DELETE"]
    assert all(r["auth"] == "Bearer secret-token-c3" for r in received)
    assert all(r["path"] == "/mcp?mode=test" for r in received)
    assert received[2]["body"]["params"] == {"name": "system", "arguments": {"verb": "ping", "params": {}}}
    assert received[3]["session"] == "sess-c3-proof"


# ------------------------------------------------------------------ C4 · oc_room.main() legacy-import cleanup


def test_c4_oc_room_main_clean_ast_and_surviving_verbs(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    room_src = (REPO / "scripts" / "oc_room.py").read_text(encoding="utf-8")
    tree = ast.parse(room_src)
    main_fn = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"
    )
    forbidden_modules = {"engine.prog.cards_migrate", "engine.seats.forks_migrate", "engine.seats.tenures"}
    forbidden_names = {
        "CardsNotMigrated",
        "UnparseableOwedItem",
        "ForkSourceUnavailable",
        "ForkStillRunning",
        "UnparseableForkReceipt",
        "TenureConflict",
        "TenureNotFound",
    }
    for node in ast.walk(main_fn):
        if isinstance(node, ast.ImportFrom):
            assert node.module not in forbidden_modules
            for alias in node.names:
                assert alias.name not in forbidden_names
        elif isinstance(node, ast.Name):
            assert node.id not in forbidden_names

    # Kept shape: no retired CutoverBlocked handler; the cutover branch handles
    # (CutoverRefused, BatonPublishRefused) in one tuple handler.
    cutover_blocked_handlers = [
        node
        for node in ast.walk(main_fn)
        if isinstance(node, ast.ExceptHandler)
        and isinstance(node.type, ast.Name)
        and node.type.id == "CutoverBlocked"
    ]
    assert cutover_blocked_handlers == []
    cutover_refused_handlers = [
        node
        for node in ast.walk(main_fn)
        if isinstance(node, ast.ExceptHandler)
        and isinstance(node.type, ast.Tuple)
        and {elt.id for elt in node.type.elts if isinstance(elt, ast.Name)}
        >= {"CutoverRefused", "BatonPublishRefused"}
    ]
    assert len(cutover_refused_handlers) == 1

    # Run surviving verbs through oc_room.main() against a private tmp_path store (zero ImportError).
    from engine.prog import reports as prog_reports
    from engine.relay import schema as relay_schema

    db_path = tmp_path / "room_c4.sqlite3"
    with Store.open(db_path, create=True) as store:
        ensure_state(store)
        relay_schema.ensure(store)
        prog_reports.ensure(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session projects purge_state with one primary-key read on purges.
        purge_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES ('[ap:RM0001]', 'quick', 'Room C4 Prog', 'open', '[]', 10.0, 'engine')"
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                    program, holds_seat, covered_seq, program_kind, close_on_done, started_at
                ) VALUES (
                    'cc-rm-1', 'claude', 'worker', 'anthropic/claude-opus-5-5', 1, 'b', 'sha',
                    '/tmp/r', '/tmp/cwd', 'high', '[ap:RM0001]', 0, 0, 'program', 1, 10.0
                )"""
            )

    # Exercises the cleaned main() import block (:3638-3695) -> Room.open() -> dispatch() directly.
    rc_series = oc_room.main(["relay", "series", "--db", str(db_path), "--json"])
    assert rc_series == 0
    series_out = json.loads(capsys.readouterr().out)
    assert series_out["ok"] is True
    assert series_out["items"] == []

    rc_reports = oc_room.main(["reports", "list", "--db", str(db_path), "--json"])
    assert rc_reports == 0
    reports_out = json.loads(capsys.readouterr().out)
    assert reports_out["ok"] is True
    assert reports_out["items"] == []

    rc_sess = oc_room.main(["session", "cc-rm-1", "--db", str(db_path), "--json"])
    assert rc_sess == 0
    sess_out = json.loads(capsys.readouterr().out)
    assert sess_out["ok"] is True
    assert sess_out["data"]["id"] == "cc-rm-1"
