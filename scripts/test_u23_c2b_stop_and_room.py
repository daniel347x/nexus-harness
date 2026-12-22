"""Units 2+3 Chain 2 Chunk b r1 forcing proofs (contract [ap:SZPRPA]):
- WO-1: oc_seat._stop_session_engine structured native stop_generation validation (`cmd_close`, `close_session`)
- WO-4: sessions.stop armed Room.open_state_watch() + Room.message() wait (zero time.sleep / direct store.read)
- WO-7: oc_seat.launch_manager_sub_session strict Room.session check in M1 dedupe (zero fabricated defaults)
- WO-8: Room.open_counted strictly follows seat_roles.concurrency_capped_roles() (matches fillers._counted_claude_roles)
- WO-3 (callers): Room._read_opencode_active & oc_seat.agent_installed omit explicit timeout=20

Private temporary / in-memory SQLite stores only; zero live-store, live-host, or network touches.
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
from pathlib import Path
import sys
import threading
import time
from typing import Any

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import oc_backend  # noqa: E402
import oc_client  # noqa: E402
import oc_seat  # noqa: E402
import seat_roles  # noqa: E402
from engine import room as room_mod  # noqa: E402
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.login import fillers as login_fillers, schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.neon_gate import schema as neon_gate_schema  # noqa: E402
from engine.operations import schema as operations_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room, RoomWatchError  # noqa: E402
from engine.state import StateRefused, messages as state_messages, schema as state_schema, sessions as state_sessions  # noqa: E402
from engine.store import Store  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402


def _open_store(db_path: Path | None = None) -> Store:
    store = Store.memory() if db_path is None else Store.open(db_path, create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    operations_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    mark_schema.ensure(store)
    app_schema.ensure(store)
    desk_schema.ensure(store)
    neon_gate_schema.ensure(store)
    refusals_schema.ensure(store)
    return store


def _stop_reply(
    *,
    status: str = "already_absent",
    code: str | None = None,
    pids: list[int] | None = None,
    detail: str | None = None,
    scope: str = "identity_carrying_only",
) -> dict[str, Any]:
    return {
        "status": status,
        "code": code,
        "reason": "close",
        "pids": list(pids or []),
        "scope": scope,
        "detail": detail if detail is not None else f"{status} (test)",
        "unknown_proc_entries": [],
    }


def _seed_session(
    store: Store,
    *,
    sid: str,
    engine: str = "claude",
    role: str = "worker",
    seat: str | None = None,
    holds_seat: int = 0,
    generation: int | None = 1,
    binding_sha: str | None = None,
    live_state: str = "running",
    stop_act_generation: int | None = None,
) -> None:
    if stop_act_generation is None and live_state == "stopped" and engine != "opencode":
        stop_act_generation = generation
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT INTO sessions (
                id, engine, program, program_kind, role, seat, holds_seat,
                generation, binding_sha256, covered_seq, close_on_done, started_at,
                live_state, last_activity_at, stop_act_generation
            ) VALUES (?, ?, NULL, 'freestanding', ?, ?, ?, ?, ?, 0, 0, 1000.0, ?, 1000.0, ?)
            """,
            (sid, engine, role, seat, holds_seat, generation, binding_sha, live_state, stop_act_generation),
        )


# ------------------------------------------------------------------ WO-1: _stop_session_engine & cmd_close


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize(
    "reply",
    [
        _stop_reply(status="already_absent", detail="already_absent (boot_id changed)"),
        _stop_reply(status="orphans_ended", pids=[101, 102], detail="orphans_ended (scope emptied)"),
    ],
)
def test_wo1_stop_session_engine_accepts_already_absent_and_orphans_ended(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], engine: str, reply: dict[str, Any]
) -> None:
    store = _open_store(tmp_path / "wo1_ok.sqlite3")
    room = Room.over(store)
    secret = "wo1-ok-secret"
    binding_sha = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    try:
        _seed_session(
            store,
            sid="cc-mgr",
            engine="claude",
            role="manager",
            seat="role:primary",
            holds_seat=1,
            binding_sha=binding_sha,
        )
        sid = "cc-w-ok" if engine == "claude" else "agy-w-ok"
        _seed_session(store, sid=sid, engine=engine, generation=3)

        calls: list[tuple[str, dict[str, Any]]] = []

        class _Host:
            def call(self, method: str, **params: Any) -> Any:
                calls.append((method, dict(params)))
                return dict(reply)

        env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-mgr",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": secret,
        }
        rc = oc_seat.cmd_close(argparse.Namespace(sid=sid), store=store, room=room, host=_Host(), env=env)
        captured = capsys.readouterr()
        assert rc == 0
        assert f"stopped {sid} ({engine})" in captured.out
        assert captured.err == ""
        data = room.session(sid, live=False)["data"]
        assert data["live_state"] == "stopped"
        assert data["ended_by_act"] is True
        assert data["stop_act_generation"] == 3
        if engine == "claude":
            assert calls == [("close_session", {
                "session_id": sid, "generation": 3,
                "stop_id": room.stop_receipts(sid)["items"][0]["stop_id"],
            })]
        else:
            assert calls == [("antigravity", {
                "operation": "close", "session_id": sid, "generation": 3,
                "stop_id": room.stop_receipts(sid)["items"][0]["stop_id"],
            })]
    finally:
        store.close()


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize(
    "reply,expected_tokens",
    [
        (
            _stop_reply(
                status="not_known",
                code="process_not_known",
                pids=[],
                detail="not known (frontend witness invalid)",
            ),
            ("not_known", "process_not_known", "pids=[]", "not known (frontend witness invalid)"),
        ),
        (
            _stop_reply(
                status="close_stuck",
                code="close_stuck",
                pids=[42],
                detail="close_stuck (1 pid(s) remaining)",
            ),
            ("close_stuck", "pids=[42]", "close_stuck (1 pid(s) remaining)"),
        ),
        (
            _stop_reply(
                status="scope_stop_failed",
                code="scope_kill_refused",
                pids=[77],
                detail="scope_stop_failed (unit still populated)",
            ),
            ("scope_stop_failed", "scope_kill_refused", "pids=[77]", "scope_stop_failed (unit still populated)"),
        ),
    ],
)
def test_wo1_cmd_close_reports_unsettled_native_stop_files_desk_ask_and_exits_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    engine: str,
    reply: dict[str, Any],
    expected_tokens: tuple[str, ...],
) -> None:
    store = _open_store(tmp_path / "wo1_unsettled.sqlite3")
    room = Room.over(store)
    secret = "wo1-unsettled-secret"
    binding_sha = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    try:
        _seed_session(
            store,
            sid="cc-mgr",
            engine="claude",
            role="manager",
            seat="role:primary",
            holds_seat=1,
            binding_sha=binding_sha,
        )
        sid = "cc-w-unsettled" if engine == "claude" else "agy-w-unsettled"
        _seed_session(store, sid=sid, engine=engine, generation=2)

        class _Host:
            def call(self, method: str, **params: Any) -> Any:
                return dict(reply)

        env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-mgr",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": secret,
        }
        rc = oc_seat.cmd_close(argparse.Namespace(sid=sid), store=store, room=room, host=_Host(), env=env)
        captured = capsys.readouterr()
        code = reply.get("code")
        suffix = f":{code}" if code and code != reply["status"] else ""
        expected_key = f"lifecycle-unsettled:{sid}:2:stop_{reply['status']}{suffix}"
        assert rc == 0
        assert captured.err == ""
        assert f"stopped {sid} ({engine})" in captured.out
        assert "unsettled" in captured.out
        assert expected_key in captured.out
        for token in expected_tokens:
            assert token in captured.out
        data = room.session(sid, live=False)["data"]
        assert data["live_state"] == "stopped"
        assert data["ended_by_act"] is True
        assert data["stop_act_generation"] == 2
        asks = store.read('SELECT key, kind, sender, "to" FROM messages WHERE "to" = ?', ("role:desk",))
        assert len(asks) == 1
        assert dict(asks[0]) == {
            "key": expected_key,
            "kind": "ask",
            "sender": "cc-mgr",
            "to": "role:desk",
        }
    finally:
        store.close()


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize(
    "reply,expected_tokens",
    [
        ({"ok": True}, ("status=None", "code=None", "pids=None", "detail=None")),
        ({"status": "unexpected", "code": "weird", "pids": [9], "detail": "bad state"}, ("unexpected", "weird", "pids=[9]", "bad state")),
        (None, ("status=invalid", "code=invalid_reply", "pids=[]", "None")),
        (["not-a-mapping"], ("status=invalid", "code=invalid_reply", "pids=[]", "not-a-mapping")),
    ],
)
def test_wo1_cmd_close_fails_loudly_without_printing_stopped_on_malformed_native_stop(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    engine: str,
    reply: Any,
    expected_tokens: tuple[str, ...],
) -> None:
    store = _open_store(tmp_path / "wo1_fail.sqlite3")
    room = Room.over(store)
    secret = "wo1-fail-secret"
    binding_sha = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    try:
        _seed_session(
            store,
            sid="cc-mgr",
            engine="claude",
            role="manager",
            seat="role:primary",
            holds_seat=1,
            binding_sha=binding_sha,
        )
        sid = "cc-w-fail" if engine == "claude" else "agy-w-fail"
        _seed_session(store, sid=sid, engine=engine, generation=2)

        class _Host:
            def call(self, method: str, **params: Any) -> Any:
                return reply

        env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-mgr",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": secret,
        }
        rc = oc_seat.cmd_close(argparse.Namespace(sid=sid), store=store, room=room, host=_Host(), env=env)
        captured = capsys.readouterr()
        assert rc == oc_backend.EXIT_ERROR
        assert "stopped" not in captured.out
        assert "engine_stop_failed" in captured.err
        for token in expected_tokens:
            assert token in captured.err
        # The act-stop mark stays durably committed despite the malformed engine stop, and no Desk ask is filed.
        data = room.session(sid, live=False)["data"]
        assert data["live_state"] == "stopped"
        assert data["ended_by_act"] is True
        assert data["stop_act_generation"] == 2
        assert store.read('SELECT id FROM messages WHERE "to" = ?', ("role:desk",)) == []
    finally:
        store.close()


# ------------------------------------------------------------------ WO-4: sessions.stop via open_state_watch()


def test_wo4_sessions_module_has_zero_time_sleep_and_stop_has_no_store_read() -> None:
    sessions_path = Path(state_sessions.__file__).resolve()
    full_src = sessions_path.read_text(encoding="utf-8")
    assert "time.sleep" not in full_src
    stop_src = inspect.getsource(state_sessions.stop)
    assert "store.read(" not in stop_src
    assert "open_state_watch" in stop_src
    assert "room.message(" in stop_src


def test_wo4_sessions_stop_wakes_via_open_state_watch_with_zero_sleep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real file-backed SQLite proof: sessions.stop arms open_state_watch before reading and wakes on Store.write('state')."""
    store = _open_store(tmp_path / "wo4_watch.sqlite3")
    try:
        with store.write("state") as tx:
            tx.execute(
                """
                INSERT INTO sessions (
                    id, engine, program, program_kind, role, covered_seq, close_on_done, holds_seat, started_at,
                    live_state, last_activity_at
                ) VALUES ('ses_w1', 'opencode', NULL, 'freestanding', 'worker', 0, 0, 0, 100.0, 'running', 100.0)
                """
            )
            m1, _ = state_messages.insert_message(
                tx,
                key="wo4:pass-wait",
                kind="steer",
                sender="ses_w1",
                to="ses_w1",
                body="work",
                delivery="steer",
                now=100.0,
            )
            tx.execute(
                "UPDATE messages SET state = 'passing', passed_to = 'ses_w1', claims = 1 WHERE id = ?",
                (m1["id"],),
            )
            mid = m1["id"]

        events: list[str] = []
        watch_armed = threading.Event()
        orig_open_watch = Room.open_state_watch
        orig_room_message = Room.message

        def _spy_open_watch(self: Room):
            events.append("open_state_watch")
            watch = orig_open_watch(self)
            watch_armed.set()
            return watch

        def _spy_room_message(self: Room, message_id: int | str, *, tx: Any = None) -> dict[str, Any]:
            events.append("room.message")
            return orig_room_message(self, message_id, tx=tx)

        monkeypatch.setattr(Room, "open_state_watch", _spy_open_watch)
        monkeypatch.setattr(Room, "message", _spy_room_message)

        # Ensure sessions.stop itself never calls time.sleep.
        real_sleep = time.sleep
        monkeypatch.setattr(
            state_sessions.time,
            "sleep",
            lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("sessions.stop must never call time.sleep")),
        )

        def _settle_passing() -> None:
            assert watch_armed.wait(timeout=5.0)
            real_sleep(0.03)
            with store.write("state") as wtx:
                wtx.execute(
                    "UPDATE messages SET state = 'passed', passed_seq = 1, passed_at = 110.0 WHERE id = ?",
                    (mid,),
                )

        t = threading.Thread(target=_settle_passing, daemon=True)
        t.start()
        res = state_sessions.stop(
            store,
            caller="ses_w1",
            covers=mid,
            kind="done",
            env={},
            now=120.0,
            poll_interval=0.01,
        )
        t.join(timeout=5.0)
        assert not t.is_alive()

        assert res == {"covered_seq": 1, "changed": True, "closes": [], "seal": None, "stop_receipts": []}
        # Watch MUST be armed before the first Room.message read.
        assert events[0] == "open_state_watch"
        assert events.count("room.message") >= 2
        row = Room.over(store).session("ses_w1", live=False)["data"]
        assert row["covered_seq"] == 1
        assert row["stop_kind"] == "done"
        assert row["stopped_at"] == 120.0
    finally:
        store.close()


def test_wo4_sessions_stop_in_memory_clear_vs_blocking_and_room_error(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _open_store(None)  # Store.memory()
    try:
        with store.write("state") as tx:
            tx.execute(
                """
                INSERT INTO sessions (
                    id, engine, program, program_kind, role, covered_seq, close_on_done, holds_seat, started_at,
                    live_state, last_activity_at
                ) VALUES ('ses_mem', 'opencode', NULL, 'freestanding', 'worker', 0, 0, 0, 100.0, 'running', 100.0)
                """
            )
            m_passed, _ = state_messages.insert_message(
                tx, key="wo4:mem-passed", kind="steer", sender="ses_mem", to="ses_mem", body="ok", delivery="steer", now=100.0
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'ses_mem', passed_seq = 1, claims = 1 WHERE id = ?",
                (m_passed["id"],),
            )
            m_passing, _ = state_messages.insert_message(
                tx, key="wo4:mem-passing", kind="steer", sender="ses_mem", to="ses_mem", body="wait", delivery="steer", now=101.0
            )
            tx.execute(
                "UPDATE messages SET state = 'passing', passed_to = 'ses_mem', claims = 1 WHERE id = ?",
                (m_passing["id"],),
            )

        # 1. In-memory store when covers is already clear succeeds immediately.
        res = state_sessions.stop(store, caller="ses_mem", covers=m_passed["id"], kind="done", env={}, now=120.0)
        assert res == {"covered_seq": 1, "changed": True, "closes": [], "seal": None, "stop_receipts": []}

        # 2. In-memory store when covers is not_found exits wait cleanly so tx raises normal covers_not_passed refusal.
        with pytest.raises(StateRefused) as exc_nf:
            state_sessions.stop(store, caller="ses_mem", covers=999999, kind="done", env={}, now=121.0)
        assert exc_nf.value.code == "covers_not_passed"

        # 3. In-memory store when covers is passing raises RoomWatchError via open_state_watch().
        with pytest.raises(RoomWatchError):
            state_sessions.stop(store, caller="ses_mem", covers=m_passing["id"], kind="done", env={}, now=122.0)

        # 4. Non-ok Room.message error (other than not_found) raises StateRefused visibly.
        monkeypatch.setattr(
            Room,
            "message",
            lambda self, mid, *, tx=None: {
                "ok": False,
                "code": "unknown_coverage",
                "message": "coverage missing",
                "error": {"code": "unknown_coverage", "message": "coverage missing"},
            },
        )
        with pytest.raises(StateRefused) as exc_room:
            state_sessions.stop(store, caller="ses_mem", covers=m_passed["id"], kind="done", env={}, now=123.0)
        assert exc_room.value.code == "unknown_coverage"
        assert "coverage missing" in exc_room.value.message
    finally:
        store.close()


# ------------------------------------------------------------------ WO-7: launch_manager_sub_session M1 dedupe


@pytest.mark.parametrize(
    "session_reply,expected_code",
    [
        ({"ok": False, "code": "unknown_coverage", "message": "coverage unreadable"}, "unknown_coverage"),
        (
            {
                "ok": False,
                "code": "unknown_coverage",
                "message": "coverage unreadable",
                "error": {"code": "unknown_coverage", "message": "coverage unreadable"},
            },
            "unknown_coverage",
        ),
        (
            {
                "ok": False,
                "code": "not_found",
                "message": "session not found: cc-sub-1",
                "error": {"code": "not_found", "message": "session not found: cc-sub-1"},
            },
            "no_session_row",
        ),
        ({"ok": True, "data": None}, "room_unreadable"),
    ],
)
def test_wo7_launch_manager_sub_session_dedupe_refuses_failed_room_session(
    session_reply: dict[str, Any], expected_code: str
) -> None:
    """WO-7 forcing proof: M1 dedupe raises SeatError with Room's error code instead of fabricating defaults."""
    store = _open_store(None)
    try:
        class _StubRoom:
            def message_by_key(self, key: str) -> dict[str, Any]:
                assert key == "mgr-sub:m1:key"
                return {"ok": True, "data": {"id": 77, "to": "cc-sub-1"}}

            def session(self, sid: str, *, live: bool = False) -> dict[str, Any]:
                assert sid == "cc-sub-1" and live is False
                return dict(session_reply)

        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.launch_manager_sub_session(
                store=store,
                room=_StubRoom(),  # type: ignore[arg-type]
                engine="claude",
                parent_number=220,
                body="hello sub",
                m1_key="mgr-sub:m1:key",
                no_wait=True,
            )
        assert exc.value.code == expected_code
    finally:
        store.close()


def test_wo7_launch_manager_sub_session_dedupe_returns_recorded_room_fields_strictly() -> None:
    """On successful Room.session, dedupe returns parent, role, and engine strictly from sess_data (never caller args)."""
    store = _open_store(None)
    try:
        class _StubRoom:
            def message_by_key(self, key: str) -> dict[str, Any]:
                return {"ok": True, "data": {"id": 88, "to": "agy-sub-9"}}

            def session(self, sid: str, *, live: bool = False) -> dict[str, Any]:
                assert sid == "agy-sub-9" and live is False
                return {
                    "ok": True,
                    "data": {
                        "id": "agy-sub-9",
                        "parent": "cc-primary-220",
                        "role": "manager_sub",
                        "engine": "antigravity",
                    },
                }

        res = oc_seat.launch_manager_sub_session(
            store=store,
            room=_StubRoom(),  # type: ignore[arg-type]
            engine="claude",  # Deliberately different from recorded engine to prove zero caller substitution.
            parent_number=220,
            body="hello sub",
            m1_key="mgr-sub:m1:ok",
            no_wait=True,
        )
        assert res == {
            "session": "agy-sub-9",
            "parent": "cc-primary-220",
            "role": "manager_sub",
            "message_id": 88,
            "key": "mgr-sub:m1:ok",
            "engine": "antigravity",
            "deduped": True,
        }
    finally:
        store.close()


# ------------------------------------------------------------------ WO-8: Room.open_counted


def test_wo8_room_open_counted_uses_strictly_seat_roles_and_matches_fillers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO-8 forcing proof: patching seat_roles.concurrency_capped_roles without manager_fork excludes manager_fork rows."""
    store = _open_store(None)
    room = Room.over(store)
    try:
        _seed_session(store, sid="cc-worker-1", engine="claude", role="worker")
        _seed_session(store, sid="cc-helper-1", engine="claude", role="helper")
        _seed_session(store, sid="cc-fork-1", engine="claude", role="manager_fork")
        _seed_session(store, sid="cc-mgr-1", engine="claude", role="manager")
        _seed_session(store, sid="cc-closed-worker", engine="claude", role="worker", live_state="stopped")

        # Default config includes manager_fork via config/seat_roles.toml (and matches fillers._counted_claude_roles).
        assert "manager_fork" in login_fillers._counted_claude_roles()
        default_ids = [item["id"] for item in room.open_counted("claude")["items"]]
        assert default_ids == ["cc-fork-1", "cc-helper-1", "cc-worker-1"]

        # Patch seat_roles.concurrency_capped_roles to omit manager_fork -> Room.open_counted excludes manager_fork!
        monkeypatch.setattr(seat_roles, "concurrency_capped_roles", lambda **_kw: ("worker", "helper"))
        assert login_fillers._counted_claude_roles() == ("worker", "helper")
        patched_ans = room.open_counted("claude")
        assert patched_ans["ok"] is True
        assert [item["id"] for item in patched_ans["items"]] == ["cc-helper-1", "cc-worker-1"]
        assert all(item["role"] in login_fillers._counted_claude_roles() for item in patched_ans["items"])

        # Empty concurrency_capped_roles cleanly returns empty list.
        monkeypatch.setattr(seat_roles, "concurrency_capped_roles", lambda **_kw: ())
        assert login_fillers._counted_claude_roles() == ()
        empty_ans = room.open_counted("claude")
        assert empty_ans["ok"] is True
        assert empty_ans["items"] == []
    finally:
        store.close()


# ------------------------------------------------------------------ WO-3 (callers): no explicit timeout=20


def test_wo3_callers_omit_explicit_timeout_kwarg(monkeypatch: pytest.MonkeyPatch) -> None:
    """WO-3 caller proof: Room._read_opencode_active and oc_seat.agent_installed pass no numeric timeout= kwarg."""
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    directory = "/private/Worker space + & catalog"
    agent_path = "/api/agent?location%5Bdirectory%5D=%2Fprivate%2FWorker+space+%2B+%26+catalog"

    def _spy_oc_get(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, dict(kwargs)))
        if args == ("/api/session/active",):
            return {"ses_active_1": {"busy": True}}
        if args == (agent_path,):
            return [{"name": "quick-sol61-high"}]
        raise AssertionError(f"unexpected path {args!r}")

    monkeypatch.setattr(oc_client, "oc_get", _spy_oc_get)

    active = room_mod._read_opencode_active()
    assert active == {"ses_active_1"}

    assert oc_seat.agent_installed("quick-sol61-high", directory=directory) is True
    assert oc_seat.agent_installed("missing-agent", directory=directory) is False

    assert calls == [
        (("/api/session/active",), {}),
        ((agent_path,), {}),
        ((agent_path,), {}),
    ]
    for _args, kwargs in calls:
        assert "timeout" not in kwargs
