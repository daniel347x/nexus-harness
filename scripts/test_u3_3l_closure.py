"""Unit 3 · 3l closure tests: 7 deleted-whole files, OPENCODE_BASE CQ-1 Option B, oc_agy, oc_claude G7, and hygiene."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from engine.msg.store import Mail
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_agy
import oc_claude
import oc_client
import opencode_parts
import session_kinds
import transport_routes


REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"


def test_deleted_whole_files_absent() -> None:
    """All 7 CQ-G3-2 deleted-whole files and earlier Unit 3 deletions are absent (only 3k's supervision.py remains)."""
    deleted_3l = (
        "scripts/claude_catalog_compare.py",
        "scripts/oc_restart.py",
        "scripts/proxy_observation_legacy_fixture.py",
        "scripts/session_card.py",
        "scripts/adapters/agy_transcript.py",
        "scripts/lifecycle_probes/neon_read_load.py",
        "scripts/claude_headless/reader.py",
    )
    earlier_deleted = (
        "scripts/claude_headless/quota_wake.py",
        "scripts/claude_headless/annual_enrollment.py",
        "scripts/claude_headless/syncer.py",
        "scripts/seat_turn.py",
        "scripts/oc_claude_notices.py",
        "scripts/claude_manager_interim.sh",
        "plugins/billing-identity.ts",
        "plugins/retired-conductor-guard.ts",
        "config/session_metadata.schema.json",
    )
    for rel in (*deleted_3l, *earlier_deleted):
        assert not (REPO / rel).exists(), f"deleted-whole file still present: {rel}"


def test_opencode_base_cq1_option_b(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CQ-1 Option B: opencode_base lives in config/transport_routes.json, ambient OPENCODE_BASE is deleted everywhere."""
    assert not hasattr(oc_client, "OPENCODE_BASE")
    monkeypatch.setenv("OPENCODE_BASE", "http://127.0.0.1:9999")
    assert transport_routes.opencode_base() == "http://127.0.0.1:4096"
    assert oc_client._base_url() == "http://127.0.0.1:4096"
    assert oc_client._base_url(base_url="http://127.0.0.1:5555/") == "http://127.0.0.1:5555"

    with pytest.raises(ValueError, match="explicit OpenCode base_url"):
        oc_client._base_url(base_url="")

    # Corrupt/missing opencode_base in config fails closed.
    bad_cfg = tmp_path / "transport_routes.json"
    bad_cfg.write_text(json.dumps({"schema": "transport-routes/1", "opencode_base": "ftp://bad"}), encoding="utf-8")
    with pytest.raises(transport_routes.InvalidTransportRoutesConfig, match="opencode_base"):
        transport_routes.opencode_base(path=bad_cfg)

    good_cfg = tmp_path / "good_routes.json"
    good_cfg.write_text(
        json.dumps({"schema": "transport-routes/1", "opencode_base": "http://127.0.0.1:4199/"}),
        encoding="utf-8",
    )
    assert transport_routes.opencode_base(path=good_cfg) == "http://127.0.0.1:4199"

    # Zero production occurrences of OPENCODE_BASE in scripts/ (excluding test_*).
    hits: list[str] = []
    for path in sorted(SCRIPTS.rglob("*.py")):
        if path.name.startswith("test_") or "/tests/" in path.as_posix():
            continue
        if "OPENCODE_BASE" in path.read_text(encoding="utf-8"):
            hits.append(path.relative_to(REPO).as_posix())
    assert hits == [], f"Unexpected production OPENCODE_BASE references: {hits}"


def test_oc_agy_library_only_zero_seat_turn_and_room_reads() -> None:
    """oc_agy is library-only, drops seat_turn/CLI/direct fork/resume/load, and reads Room.session cleanly."""
    src = Path(oc_agy.__file__).read_text(encoding="utf-8")
    assert "seat_turn" not in src
    assert "session_card" not in src
    assert "card_writer" not in src
    assert "background_seat_policy" not in src
    assert "OC_CLAUDE_HOST_SOCKET" not in src
    for cut_attr in ("main", "fork", "resume", "load", "resume_frontend", "socket_occupied", "deliver", "wait_turn"):
        assert not hasattr(oc_agy, cut_attr), f"cut attribute still present on oc_agy: {cut_attr}"
    assert callable(oc_agy._host_resume_frontend)

    store = Store.memory()
    try:
        state_schema.ensure(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session reads purges for purge_state; running_sessions reads live_state='running'.
        purge_schema.ensure(store)
        eid = "agy-11111111-1111-1111-1111-111111111111"
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, socket, model, generation, holds_seat, covered_seq, "
                "close_on_done, live_state, context_tokens, context_window, context_at, context_target) "
                "VALUES (?, 'antigravity', 'worker', '[ap:SOCK01]', 'antigravity/gemini-4-neon', 1, 0, 0, 0, "
                "'running', 120000, 1048576, 1700000000.0, 0.90)",
                (eid,),
            )
        room = Room(store)
        ctx = oc_agy.context_of(eid, room=room)
        assert ctx["state"] == "measured"
        assert ctx["context_tokens"] == 120000
        assert ctx["context_window"] == 1048576

        lines: list[str] = []
        data = oc_agy.info(eid, room=room, out=lines.append)
        assert data["id"] == eid
        assert any(
            "context: 120,000 / 500,000 (24%)" in line
            and "supported window 500,000 (Gemini 4 Neon)" in line
            and "recorded engine size 1,048,576" in line
            for line in lines
        )
        assert [r["id"] for r in oc_agy.sessions_on_socket("[ap:SOCK01]", room=room)] == [eid]
    finally:
        store.close()


def test_oc_claude_g7_context_guard_strict_exact_ids_and_follow_up(tmp_path: Path) -> None:
    """Design §3.7 item 5 G7: strict exact-ids profile lookup (no match/fallback/defaults), never refuses not_known, --force overrides."""
    src = Path(oc_claude.__file__).read_text(encoding="utf-8")
    for forbidden in ("seat_turn", "session_card", "catalog.rules", "supervision", "fork_notice",
                      "OC_CLAUDE_HOST_SOCKET", "plan_switch", "apply_switch", "busy_on_socket"):
        assert forbidden not in src

    # Strict exact-ids lookup: declared exact ID resolves; regex-only/unknown model returns None (NEVER fallback row).
    exact = oc_claude.load_strict_context_profile("anthropic/claude-opus-5-5")
    assert exact is not None
    assert exact["land_by"] == 0.65
    assert exact["conductor"] == 0.7
    # A made-up model matching the 'claude-opus-5[-.]5' regex or catch-all fallback MUST NOT match.
    assert oc_claude.load_strict_context_profile("custom-claude-opus-5.5-experimental") is None
    assert oc_claude.load_strict_context_profile("totally-unknown-model") is None

    # Store-backed G7 follow_up test:
    store = Store.memory()
    try:
        state_schema.ensure(store)
        # [ap:40QKKD] rev 5 §2.2: Room.session reads purges for purge_state; running sessions carry live_state='running'.
        purge_schema.ensure(store)
        caller_id = "cc-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        worker_full = "cc-11111111-1111-1111-1111-111111111111"
        worker_unknown = "cc-22222222-2222-2222-2222-222222222222"
        conductor_ok = "cc-33333333-3333-3333-3333-333333333333"
        import hashlib

        caller_binding = "test-caller-binding"
        caller_binding_sha = hashlib.sha256(caller_binding.encode("utf-8")).hexdigest()
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, model, generation, binding_sha256, holds_seat, covered_seq, close_on_done, live_state) "
                "VALUES (?, 'claude', 'conductor', 'anthropic/claude-opus-5-5', 1, ?, 0, 0, 0, 'running')",
                (caller_id, caller_binding_sha),
            )
            # Worker at 70% (>= 65% land_by) with exact profile ID.
            tx.execute(
                "INSERT INTO sessions (id, engine, role, model, generation, holds_seat, covered_seq, close_on_done, live_state, "
                "context_tokens, context_window, context_at) "
                "VALUES (?, 'claude', 'worker', 'anthropic/claude-opus-5-5', 1, 0, 0, 0, 'running', 700000, 1000000, 1700000000.0)",
                (worker_full,),
            )
            # Worker with null context -> not known -> never refuses.
            tx.execute(
                "INSERT INTO sessions (id, engine, role, model, generation, holds_seat, covered_seq, close_on_done, live_state) "
                "VALUES (?, 'claude', 'worker', 'anthropic/claude-opus-5-5', 1, 0, 0, 0, 'running')",
                (worker_unknown,),
            )
            # Conductor at 68%: below conductor's 70% line even though above worker's 65% land_by!
            tx.execute(
                "INSERT INTO sessions (id, engine, role, model, generation, holds_seat, covered_seq, close_on_done, live_state, "
                "context_tokens, context_window, context_at) "
                "VALUES (?, 'claude', 'conductor', 'anthropic/claude-opus-5-5', 1, 0, 0, 0, 'running', 680000, 1000000, 1700000000.0)",
                (conductor_ok,),
            )

        env = {
            "CC_CONTEXT_EXECUTION_ID": caller_id,
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": caller_binding,
        }
        room = Room(store)
        mail = Mail(store)

        # 1. Worker at 70% refuses with EXIT_CONTEXT, stating fill, context_at, line, and --force.
        with pytest.raises(oc_claude.SeatError) as exc_info:
            oc_claude.follow_up(worker_full, "continue work", room=room, store=store, mail=mail, env=env)
        assert exc_info.value.exit_code == oc_claude.EXIT_CONTEXT
        assert exc_info.value.code == "context_target_crossed"
        msg = str(exc_info.value)
        assert "700,000 / 1,000,000" in msg
        assert "2023-11-14T22:13:20Z" in msg
        assert "65%" in msg
        assert "--force" in msg

        # 2. Same worker with force=True warns and sends one Mail message.
        warnings: list[str] = []
        sent = oc_claude.follow_up(
            worker_full, "forced follow-up", force=True, room=room, store=store, mail=mail, env=env, out=warnings.append
        )
        assert sent["created"] is True
        assert sent["message"]["to"] == worker_full
        assert any("--force" in w and "700,000 / 1,000,000" in w for w in warnings)

        # 3. Worker with null context prints not known and NEVER refuses.
        notes: list[str] = []
        sent_unk = oc_claude.follow_up(
            worker_unknown, "hello", room=room, store=store, mail=mail, env=env, out=notes.append
        )
        assert sent_unk["created"] is True
        assert any("not known" in n for n in notes)

        # 4. Conductor at 68% is NOT refused (conductor line is 70%, never inherits worker's 65%).
        sent_cond = oc_claude.follow_up(conductor_ok, "status check", room=room, store=store, mail=mail, env=env)
        assert sent_cond["created"] is True

        # 5. Public start delegates strictly to U2-P5 dispatcher & validates context_target.
        dispatched: list[dict[str, Any]] = []
        res = oc_claude.start(
            model="anthropic/claude-opus-5-5",
            role="worker",
            cwd=str(tmp_path),
            context_target=0.8,
            store=store,
            room=room,
            dispatcher=lambda **kw: (dispatched.append(kw) or {"ok": True}),
        )
        assert res == {"ok": True}
        assert dispatched[0]["target"] == 0.8

        with pytest.raises(oc_claude.SeatError) as bad_target:
            oc_claude.start(
                model="anthropic/claude-opus-5-5",
                role="worker",
                cwd=str(tmp_path),
                context_target=1.5,
                store=store,
                room=room,
                dispatcher=lambda **kw: {"ok": True},
            )
        assert bad_target.value.code == "invalid_argument"
    finally:
        store.close()


def test_session_kinds_controls_client_and_opencode_parts_clean() -> None:
    """session_kinds drops session_card, controls drops native_register, client drops catalog/OC_HOST_CALLER, opencode_parts raises visibly."""
    assert session_kinds.LIFETIME_CLASSES == ("job", "conductor", "manager", "standing", "base")
    assert "session_card" not in Path(session_kinds.__file__).read_text(encoding="utf-8")

    controls_src = (SCRIPTS / "claude_headless" / "controls.py").read_text(encoding="utf-8")
    assert "native_register" not in controls_src

    client_src = (SCRIPTS / "claude_headless" / "client.py").read_text(encoding="utf-8")
    assert "from .catalog" not in client_src
    assert "OC_HOST_CALLER" not in client_src

    con = sqlite3.connect(":memory:")
    try:
        with pytest.raises(sqlite3.OperationalError):
            opencode_parts.has_parts(con)
    finally:
        con.close()
