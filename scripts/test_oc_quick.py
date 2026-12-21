"""Unit 2 checkpoint 2e tests for rebuilt oc_quick.py (`seed_program_birth`, `skyview_declarations`, `check_runtimes`, birth).

Private temporary / in-memory SQLite stores only; zero live-store touches.

Honestly pending integration legs (recorded, never stubbed green):
- Live `Store.write` post-COMMIT `state.wake` inotify wakeup via `Room.open_state_watch()` (owned by `2c-hooks`).
- Live Claude/Neon host `start_session` IPC (owned by Unit 3 `U3-P1`).
"""
from __future__ import annotations

import os
import threading
from typing import Any

import pytest

import oc_backend
import oc_client
import oc_quick
import oc_seat
from engine.room import Room
from engine.state import schema
from engine.store import Store


_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "openai/gpt-6.1-sol": {"family": "openai"},
        "openai/gpt-6.1-sol-fast": {"family": "openai"},
        "deepseek/deepseek-4.1": {"family": "deepseek"},
        "antigravity/gemini-4-neon": {"family": "gemini"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
}


class _PipeWatch:
    def __init__(self, read_fd: int):
        self._rfd = read_fd
        self.closed = False

    def fileno(self) -> int:
        return self._rfd

    def drain(self) -> None:
        os.read(self._rfd, 4096)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            os.close(self._rfd)


class _WatchableRoom:
    def __init__(self, room: Room, watch_factory):
        self._room = room
        self._watch_factory = watch_factory
        self.armed_before_read = False
        self._seen_message_read = False

    def open_state_watch(self):
        if not self._seen_message_read:
            self.armed_before_read = True
        return self._watch_factory()

    def message(self, *args, **kwargs):
        self._seen_message_read = True
        return self._room.message(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._room, name)


def _setup_store() -> tuple[Store, Room]:
    store = Store.memory()
    schema.ensure(store)
    from engine.alloc.store import Allocator
    from engine.login import schema as login_schema
    from engine.operations import schema as operations_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    operations_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, seat, seat_number, holds_seat, covered_seq, started_at)
               VALUES ('ses_mgr', 'opencode', 'manager', 'freestanding', 0, 'role:primary', 1, 1, 0, 100.0)"""
        )
    return store, Room.over(store)


def test_seed_program_birth_writes_quick_or_full_and_refuses_errors():
    """seed_program_birth writes programs.birth directly with full=True->'full' else 'quick' and zero swallow."""
    store, room = _setup_store()
    try:
        env = {"OPENCODE_SESSION_ID": "ses_mgr"}
        q_row = oc_quick.seed_program_birth(
            "[ap:QCK001]",
            full=False,
            excluded_families="no-chinese",
            title="Quick Job",
            skyview_ap="[ap:SKY010]",
            project_map_ap="[ap:MAP010]",
            store=store,
            env=env,
            now=150.0,
        )
        assert q_row["kind"] == "quick"
        prog_q = room.program("[ap:QCK001]", live=False)["data"]
        assert prog_q["kind"] == "quick"
        assert prog_q["lifecycle"] == "open"
        assert prog_q["started_by"] == "ses_mgr"
        assert prog_q["excluded_families"] == ["rule:no_chinese"]
        assert prog_q["skyview"] == "[ap:SKY010]"
        assert prog_q["project_map"] == "[ap:MAP010]"

        f_row = oc_quick.seed_program_birth(
            "[ap:QCK002]",
            full=True,
            excluded_families="none",
            title="Full Seeded Job",
            brief_ap="[ap:BRF010]",
            store=store,
            env=env,
            now=155.0,
        )
        assert f_row["kind"] == "full"
        prog_f = room.program("[ap:QCK002]", live=False)["data"]
        assert prog_f["kind"] == "full"
        assert prog_f["excluded_families"] == []
        assert prog_f["brief"] == "[ap:BRF010]"

        # Duplicate birth refuses loudly (zero swallow).
        with pytest.raises(oc_backend.SeatError) as exc_dup:
            oc_quick.seed_program_birth(
                "[ap:QCK001]",
                full=False,
                excluded_families="none",
                store=store,
                env=env,
            )
        assert exc_dup.value.code == "already_exists"

        # Missing caller identity refuses loudly (zero swallow).
        with pytest.raises(oc_backend.SeatError) as exc_id:
            oc_quick.seed_program_birth(
                "[ap:QCK003]",
                full=False,
                excluded_families="none",
                store=store,
                env={},
            )
        assert exc_id.value.code == "no_identity"
    finally:
        store.close()


def test_skyview_declarations_reads_only_own_arguments():
    """skyview_declarations takes explicit handle arguments only and imports/reads zero landings."""
    assert oc_quick.skyview_declarations(None) == []
    assert oc_quick.skyview_declarations("none") == [{"index": 1, "value": "none", "handle": None}]
    assert oc_quick.skyview_declarations("[ap:GWFTUU]") == [
        {"index": 1, "value": "[ap:GWFTUU]", "handle": "[ap:GWFTUU]"}
    ]
    assert oc_quick.skyview_declarations(["[ap:GWFTUU]", "3f3754e2"]) == [
        {"index": 1, "value": "[ap:GWFTUU]", "handle": "[ap:GWFTUU]"},
        {"index": 2, "value": "3f3754e2", "handle": "3f3754e2"},
    ]
    with pytest.raises(ValueError, match="invalid SkyView handle"):
        oc_quick.skyview_declarations("not a handle")


def test_check_runtimes_takes_single_backend_for_answer(monkeypatch):
    """check_runtimes receives the start's single backend_for answer and never calls backend_for again."""
    monkeypatch.setattr(
        oc_backend,
        "backend_for",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("check_runtimes must not re-call backend_for")),
    )
    monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True, "ref": ref})

    # 1. Claude Conductor (dry_run skips live connect, validates via claude_launch_choice).
    res_cc = oc_quick.check_runtimes(
        None,
        "anthropic/claude-opus-5-5",
        "xhigh",
        conductor_backend="claude",
        conductor_directory=str(oc_quick.oc_launch.CONDUCTOR_CWD),
        worker_directory=str(oc_seat.QUICK_DIR),
        dry_run=True,
    )
    assert res_cc["conductor_backend"] == "claude"
    assert res_cc["conductor_choice"]["effort"] == "xhigh"
    assert res_cc["worker_choice"] is None

    # 2. Antigravity Conductor validates via agy_launch_choice and refuses unsupported variant loudly.
    res_ag = oc_quick.check_runtimes(
        None,
        "antigravity/gemini-4-neon",
        "xhigh",
        conductor_backend="antigravity",
        conductor_directory=str(oc_quick.oc_launch.CONDUCTOR_CWD),
        worker_directory=str(oc_seat.QUICK_DIR),
        dry_run=True,
    )
    assert res_ag["conductor_backend"] == "antigravity"
    with pytest.raises(oc_backend.SeatError) as exc_bad:
        oc_quick.check_runtimes(
            None,
            "antigravity/gemini-4-neon",
            "low",
            conductor_backend="antigravity",
            conductor_directory=str(oc_quick.oc_launch.CONDUCTOR_CWD),
            worker_directory=str(oc_seat.QUICK_DIR),
            dry_run=True,
        )
    assert exc_bad.value.code == "unsupported_variant"

    # 3. OpenCode Conductor + OpenCode worker validates both without re-routing.
    res_oc = oc_quick.check_runtimes(
        "quick-sol61-fast-high",
        "openai/gpt-6.1-sol",
        "high",
        conductor_backend="opencode",
        conductor_directory=str(oc_quick.oc_launch.CONDUCTOR_CWD),
        worker_directory=str(oc_seat.QUICK_DIR),
        worker_backend="opencode",
        dry_run=True,
    )
    assert res_oc["conductor_backend"] == "opencode"
    assert res_oc["worker_backend"] == "opencode"


def test_run_quick_full_and_quick_single_tx_birth_and_delivery_watch(tmp_path, monkeypatch):
    """End-to-end _run_quick calls backend_for once, commits birth before first seating, and watches M1."""
    job_file = tmp_path / "job.md"
    job_file.write_text("# Job\nDo bounded work.\n", encoding="utf-8")

    store, room = _setup_store()
    try:
        backend_calls: list[Any] = []
        orig_backend_for = oc_backend.backend_for

        def spy_backend_for(spec, **kw):
            backend_calls.append(spec)
            return orig_backend_for(spec, **kw)

        monkeypatch.setattr(oc_backend, "backend_for", spy_backend_for)
        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_qcond_1"})

        async def fake_check_handles(_a):
            return {"parent": {"uuid": "parent-uuid"}, "maps": ["[ap:MAP001]"], "skyview": "[ap:SKY001]"}

        async def fake_create_home(_a, _job_text):
            return "[ap:QPRG01]", "root-uuid-1", "[ap:QJOB01]"

        written_notes: list[tuple[str, str]] = []

        async def fake_write_root(root, note):
            written_notes.append((root, note))

        monkeypatch.setattr(oc_quick, "check_handles", fake_check_handles)
        monkeypatch.setattr(oc_quick, "create_home", fake_create_home)
        monkeypatch.setattr(oc_quick, "write_root", fake_write_root)

        rfd, wfd = os.pipe()
        wroom = _WatchableRoom(room, lambda: _PipeWatch(rfd))
        out_box: list[tuple[int, dict]] = []

        ap = oc_quick.build_parser()
        args = ap.parse_args(
            [
                "--parent", "[ap:PAR001]",
                "--title", "Smoke Quick",
                "--job", str(job_file),
                "--exclusions", "no-chinese",
                "--route", "scouted",
                "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol",
                "--variant", "high",
            ]
        )

        err_box: list[BaseException] = []

        def _launch():
            try:
                out_box.append(
                    oc_quick._run_quick(
                        ap,
                        args,
                        store=store,
                        room=wroom,
                        catalog=_CATALOG,
                        env={"OPENCODE_SESSION_ID": "ses_mgr"},
                    )
                )
            except BaseException as exc:  # noqa: BLE001 - surface thread failure instead of spinning forever
                err_box.append(exc)

        t = threading.Thread(target=_launch, daemon=True)
        t.start()
        while True:
            rows = store.read("SELECT id, \"to\" FROM messages WHERE key LIKE 'birth:[ap:QPRG01]:%'")
            if rows:
                mid = rows[0]["id"]
                sid = rows[0]["to"]
                break
            if err_box:
                os.close(wfd)
                raise err_box[0]
            if not t.is_alive():
                os.close(wfd)
                raise AssertionError("_launch exited without inserting birth message")
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to=?, native_id='nat_q1', passed_seq=1 WHERE id=?",
                (sid, mid),
            )
        os.write(wfd, b"q")
        t.join(timeout=5.0)
        os.close(wfd)

        assert not t.is_alive()
        assert wroom.armed_before_read is True
        rc, payload = out_box[0]
        assert rc == 0
        assert payload["kind"] == "quick"
        assert payload["conductor"]["delivery"]["state"] == "passed"
        # Conductor start called backend_for EXACTLY ONCE (zero duplicate call in oc_launch.birth_program).
        assert backend_calls == ["openai/gpt-6.1-sol"]
        prog = room.program("[ap:QPRG01]", live=False)["data"]
        assert prog["kind"] == "quick"
        assert prog["excluded_families"] == ["rule:no_chinese"]
        assert len(written_notes) == 1
    finally:
        store.close()


def test_run_quick_fresh_route_uses_one_chooser_and_pins_ladder_rung(tmp_path, monkeypatch):
    """C5 + D-2: _run_quick route='fresh' calls oc_seat_posture.choose_seat with neon_allowed and forwards ladder/rung."""
    import allocator_providers
    import oc_seat_posture
    from engine.alloc.store import Allocator

    job_file = tmp_path / "job_fresh.md"
    job_file.write_text("# Job\nFresh worker job.\n", encoding="utf-8")

    store, room = _setup_store()
    Allocator(store)
    try:
        alloc = Allocator(store)
        alloc.create_ladder(
            row={
                "ladder_id": "global-workers-quick",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "workers",
                "roles_json": ["worker"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "quick-ds41go-flash"},
                {"tier": "acceptable", "ordinal": 0, "agent": "quick-haiku55-high", "effort": "high"},
            ],
            caller="ses_mgr",
            env={},
        )

        choose_calls: list[dict[str, Any]] = []
        orig_choose = oc_seat_posture.choose_seat

        def spy_choose(*args, **kwargs):
            choose_calls.append({"args": args, "kwargs": kwargs})
            return orig_choose(*args, **kwargs)

        dispatch_calls: list[dict[str, Any]] = []

        def fake_dispatch_two_tx(**kwargs):
            dispatch_calls.append(kwargs)
            return {"session": "cc-fresh-w1", "message_id": 77}

        monkeypatch.setattr(oc_seat_posture, "choose_seat", spy_choose)
        monkeypatch.setattr(oc_seat, "dispatch_two_tx", fake_dispatch_two_tx)
        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_qcond_fresh"})

        async def fake_check_handles(_a):
            return {"parent": {"uuid": "parent-uuid"}, "maps": ["[ap:MAP001]"], "skyview": "[ap:SKY001]"}

        async def fake_create_home(_a, _job_text):
            return "[ap:QPRG02]", "root-uuid-2", "[ap:QJOB02]"

        async def fake_write_root(root, note):
            return None

        monkeypatch.setattr(oc_quick, "check_handles", fake_check_handles)
        monkeypatch.setattr(oc_quick, "create_home", fake_create_home)
        monkeypatch.setattr(oc_quick, "write_root", fake_write_root)

        real_catalog = allocator_providers.load_provider_data()
        ap = oc_quick.build_parser()
        args = ap.parse_args(
            [
                "--parent", "[ap:PAR001]",
                "--title", "Fresh Quick",
                "--job", str(job_file),
                "--exclusions", "no-chinese",
                "--route", "fresh",
                "--worker", "quick-ds41go-flash",
                "--row", "IMPL.primary",
                "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol",
                "--variant", "high",
                "--no-wait",
            ]
        )
        rc, payload = oc_quick._run_quick(
            ap,
            args,
            store=store,
            room=room,
            catalog=real_catalog,
            env={"OPENCODE_SESSION_ID": "ses_mgr"},
        )
        assert rc == 0
        assert payload["worker"]["session"] == "cc-fresh-w1"
        assert len(choose_calls) == 1
        # Pre-birth call: program=None, exclusions=['rule:no_chinese'], neon_allowed=True, concurrent_neon_allowed=False
        assert choose_calls[0]["args"][0] == "worker"
        assert choose_calls[0]["args"][1] is None
        assert choose_calls[0]["args"][5] is True
        assert choose_calls[0]["kwargs"]["exclusions"] == ["rule:no_chinese"]
        assert choose_calls[0]["kwargs"]["concurrent_neon_allowed"] is False
        # Chinese worker swapped by choose_seat onto non-Chinese rung; engine rerouted to claude!
        assert len(dispatch_calls) == 1
        dcall = dispatch_calls[0]
        assert dcall["engine"] == "claude"
        assert dcall["agent"] == "quick-haiku55-high"
        assert dcall["model"] == "anthropic/claude-haiku-5-5"
        assert dcall["requested_model"] == "anthropic/claude-haiku-5-5"
        assert dcall["requested_ladder"] == "global-workers-quick"
        assert dcall["requested_rung"] == "acceptable:0"
    finally:
        store.close()


def _patch_quick_workflowy(monkeypatch, *, root: str, job: str):
    async def fake_check_handles(_a):
        return {"parent": {"uuid": "parent-uuid"}, "maps": ["[ap:MAP001]"], "skyview": "[ap:SKY001]"}

    async def fake_create_home(_a, _job_text):
        return root, f"uuid-{root}", job

    async def fake_write_root(_root, _note):
        return None

    monkeypatch.setattr(oc_quick, "check_handles", fake_check_handles)
    monkeypatch.setattr(oc_quick, "create_home", fake_create_home)
    monkeypatch.setattr(oc_quick, "write_root", fake_write_root)


def test_run_quick_fresh_pooled_birth_persists_pool_and_pool_read_and_emits_meter_notice(tmp_path, monkeypatch):
    """WO-11: real-store pooled quick-worker birth persists sessions.pool & sessions.pool_read and sends one keyed pool-meter: notice."""
    import json
    import allocator_providers
    import oc_usage_api
    import oc_usage_ollama
    from engine.alloc.store import Allocator

    job_file = tmp_path / "job_pooled.md"
    job_file.write_text("# Job\nPooled worker job.\n", encoding="utf-8")

    store, room = _setup_store()
    try:
        alloc = Allocator(store)
        alloc.create_ladder(
            row={
                "ladder_id": "global-workers-pooled",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "workers",
                "roles_json": ["worker"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "quick-ds41go-flash"},
                {"tier": "preferred", "ordinal": 1, "agent": "quick-ds41ollama-flash"},
            ],
            caller="ses_mgr",
            env={},
        )

        ollama_parsed = oc_usage_ollama.parse_ollama(
            {
                "included": {
                    "allowance_usd": 100.0,
                    "balance_usd": 80.0,
                    "period": {"from": "2026-12-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"},
                }
            }
        )

        def fake_read_provider(name: str, **_kw):
            if name == "opencode-go":
                return {"ok": False, "status": "not_known", "stale": False, "error": "HTTP 503"}
            if name == "ollama":
                return {
                    "ok": True,
                    "status": "ok",
                    "stale": False,
                    "windows": ollama_parsed["windows"],
                    "balances": ollama_parsed["balances"],
                    "provider_data": ollama_parsed["provider_data"],
                }
            raise AssertionError(f"unexpected meter read: {name}")

        created_calls: list[dict[str, Any]] = []
        created_ids = iter(["ses_qworker_pooled", "ses_qcond_pooled"])

        def fake_create_session(**kw):
            sid = next(created_ids)
            created_calls.append({"sid": sid, **kw})
            return {"id": sid}

        monkeypatch.setattr(oc_usage_api, "read_provider", fake_read_provider)
        monkeypatch.setattr(oc_client, "oc_create_session", fake_create_session)
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})
        _patch_quick_workflowy(monkeypatch, root="[ap:QPRG10]", job="[ap:QJOB10]")

        real_catalog = allocator_providers.load_provider_data()
        ap = oc_quick.build_parser()
        args = ap.parse_args(
            [
                "--parent", "[ap:PAR001]",
                "--title", "Pooled Fresh Quick",
                "--job", str(job_file),
                "--exclusions", "none",
                "--route", "fresh",
                "--worker", "quick-ds41go-flash",
                "--row", "IMPL.primary",
                "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol",
                "--variant", "high",
                "--no-wait",
            ]
        )
        rc, payload = oc_quick._run_quick(
            ap,
            args,
            store=store,
            room=room,
            catalog=real_catalog,
            env={"OPENCODE_SESSION_ID": "ses_mgr"},
        )
        assert rc == 0
        assert payload["worker"]["session"] == "ses_qworker_pooled"

        wrow = store.read(
            "SELECT pool, pool_read, requested_model, requested_ladder, requested_rung FROM sessions WHERE id = ?",
            ("ses_qworker_pooled",),
        )[0]
        assert wrow["pool"] == "ollama"
        assert wrow["requested_model"] == "ollama-cloud/deepseek-v4.1-flash:1214"
        assert wrow["requested_ladder"] == "global-workers-pooled"
        assert wrow["requested_rung"] == "preferred:1"
        assert wrow["pool_read"] is not None
        pr = json.loads(wrow["pool_read"])
        assert pr["chosen_pool"] == "ollama"
        assert pr["pools"]["go"]["standing"] == "not known"
        assert pr["pools"]["ollama"]["standing"] == "eligible"

        notices = store.read(
            "SELECT key, kind, \"to\", body FROM messages WHERE key LIKE 'pool-meter:%'"
        )
        assert len(notices) == 1
        assert notices[0]["key"] == "pool-meter:go:http-503"
        assert notices[0]["kind"] == "notice"
        assert notices[0]["to"] == "role:primary"
    finally:
        store.close()


def test_run_quick_fresh_walks_past_kimi_pool_at_limit_and_openrouter_below_minimum(tmp_path, monkeypatch):
    """WO-11 (+ WO-9): real-store Kimi pool_at_limit and OpenRouter below_minimum walk to the next eligible rung."""
    import json
    import allocator_providers
    from engine.alloc.store import Allocator

    job_file = tmp_path / "job_walk.md"
    job_file.write_text("# Job\nWalk worker job.\n", encoding="utf-8")

    store, room = _setup_store()
    try:
        alloc = Allocator(store)
        alloc.create_ladder(
            row={
                "ladder_id": "global-workers-walk",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "workers",
                "roles_json": ["worker"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "quick-kimi31-max"},
                {"tier": "acceptable", "ordinal": 0, "agent": "quick-ds41-flash"},
                {"tier": "last_resort", "ordinal": 0, "agent": "quick-sol61-xhigh"},
            ],
            caller="ses_mgr",
            env={},
        )
        # [ap:40QKKD] rev 5 §2.1/§2.2: seed 4 running Kimi rows for the pool limit.
        with store.write("state") as tx:
            for idx in range(4):
                tx.execute(
                    """INSERT INTO sessions (id, engine, role, program_kind, holds_seat, close_on_done, pool, covered_seq, started_at, live_state)
                       VALUES (?, 'opencode', 'worker', 'freestanding', 0, 1, 'kimi', 0, 120.0, 'running')""",
                    (f"ses_kimi_open_{idx}",),
                )

        # Configure OpenRouter threshold $25 while preflight reports $10 -> rung 1 refuses openrouter_below_minimum.
        oc_cfg = tmp_path / ".oc_config.json"
        oc_cfg.write_text(json.dumps({"openrouter_min_remaining_usd": 25.0}), encoding="utf-8")
        preflight_calls: list[int] = []

        def fake_or_preflight():
            preflight_calls.append(1)
            return {
                "ok": True,
                "key_data": {"limit": None, "limit_remaining": None},
                "credits_data": {"total_credits": 20.0, "total_usage": 10.0},
                "observed_at": 1000.0,
            }

        created_calls: list[dict[str, Any]] = []
        created_ids = iter(["ses_qworker_walk", "ses_qcond_walk"])

        def fake_create_session(**kw):
            sid = next(created_ids)
            created_calls.append({"sid": sid, **kw})
            return {"id": sid}

        monkeypatch.setattr(oc_client, "oc_create_session", fake_create_session)
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})
        _patch_quick_workflowy(monkeypatch, root="[ap:QPRG11]", job="[ap:QJOB11]")

        real_catalog = allocator_providers.load_provider_data()
        ap = oc_quick.build_parser()
        args = ap.parse_args(
            [
                "--parent", "[ap:PAR001]",
                "--title", "Walk Fresh Quick",
                "--job", str(job_file),
                "--exclusions", "none",
                "--route", "fresh",
                "--worker", "quick-kimi31-max",
                "--row", "IMPL.primary",
                "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol",
                "--variant", "high",
                "--no-wait",
            ]
        )
        rc, payload = oc_quick._run_quick(
            ap,
            args,
            store=store,
            room=room,
            catalog=real_catalog,
            env={"OPENCODE_SESSION_ID": "ses_mgr"},
            config_path=oc_cfg,
            openrouter_preflight_reader=fake_or_preflight,
        )
        assert rc == 0
        assert payload["worker"]["session"] == "ses_qworker_walk"
        # OpenRouter preflight ran once (proving rung 1 reached F3 X1 after rung 0 Kimi pool_at_limit).
        assert len(preflight_calls) == 1
        # Final rung-2 worker first, then Conductor (zero native Kimi/OpenRouter worker session created).
        assert [c["sid"] for c in created_calls] == ["ses_qworker_walk", "ses_qcond_walk"]
        assert created_calls[0]["agent"] == "quick-sol61-xhigh"

        wrow = store.read(
            "SELECT pool, requested_model, requested_ladder, requested_rung FROM sessions WHERE id = ?",
            ("ses_qworker_walk",),
        )[0]
        assert wrow["pool"] == "chatgpt"
        assert wrow["requested_model"] == "openai/gpt-6.1-sol"
        assert wrow["requested_ladder"] == "global-workers-walk"
        assert wrow["requested_rung"] == "last_resort:0"
    finally:
        store.close()


def test_select_models_and_opencode_default_use_ordinary_sol_during_claude_freeze():
    """Keep-both 7300bae71: omitted quick Conductor and opencode.json default stay off Claude."""
    import json
    from pathlib import Path

    assert oc_quick.select_models() == ("quick-sol61-fast-xhigh", "openai/gpt-6.1-sol", "xhigh")
    assert oc_quick.select_models(conductor_speed="fast") == (
        "quick-sol61-fast-xhigh",
        "openai/gpt-6.1-sol-fast",
        "xhigh",
    )
    cfg = json.loads((Path(oc_quick.__file__).resolve().parent.parent / "config" / "opencode.json").read_text("utf-8"))
    assert cfg["model"] == "openai/gpt-6.1-sol#high"


# ==============================================================================
# [ap:AOSNVP] R3 · Concurrent-Neon pre-birth admission, effects, and dry-run
# ==============================================================================


def test_r3_explicit_neon_fresh_refuses_before_check_runtimes_and_background_takes_precedence(
    tmp_path, monkeypatch
):
    """R3(b): Explicit Neon --route fresh refuses BEFORE check_runtimes/oc_backend.connect; background ban wins."""
    job_file = tmp_path / "job_neon.md"
    job_file.write_text("# Job\nExplicit Neon.\n", encoding="utf-8")

    connect_calls: list[Any] = []
    check_calls: list[Any] = []
    orig_check = oc_quick.check_runtimes

    def spy_connect(*args, **kwargs):
        connect_calls.append((args, kwargs))
        raise AssertionError("oc_backend.connect must not be called before explicit Neon policy refusal")

    def spy_check(*args, **kwargs):
        check_calls.append((args, kwargs))
        return orig_check(*args, **kwargs)

    monkeypatch.setattr(oc_backend, "connect", spy_connect)
    monkeypatch.setattr(oc_quick, "check_runtimes", spy_check)

    ap = oc_quick.build_parser()
    # 1. Foreground row without --allow-concurrent-neon -> concurrent_neon_worker_requires_opt_in before check_runtimes
    args_fg = ap.parse_args(
        [
            "--parent", "[ap:PAR001]",
            "--title", "Neon Fresh",
            "--job", str(job_file),
            "--exclusions", "none",
            "--route", "fresh",
            "--worker", "quick-neon-xhigh",
            "--row", "IMPL.primary",
            "--authority", "[ap:AUTH01]",
            "--model", "openai/gpt-6.1-sol",
            "--variant", "high",
            "--no-wait",
        ]
    )
    with pytest.raises(oc_backend.SeatError) as exc_fg:
        oc_quick._run_quick(ap, args_fg)
    assert exc_fg.value.code == "concurrent_neon_worker_requires_opt_in"
    assert connect_calls == []
    assert check_calls == []

    # 2. Dry-run explicit Neon without opt-in ALSO refuses identically before check_runtimes
    args_dry = ap.parse_args(
        [
            "--parent", "[ap:PAR001]",
            "--title", "Neon Dry",
            "--job", str(job_file),
            "--exclusions", "none",
            "--route", "fresh",
            "--worker", "quick-neon-xhigh",
            "--row", "IMPL.primary",
            "--authority", "[ap:AUTH01]",
            "--model", "openai/gpt-6.1-sol",
            "--variant", "high",
            "--dry-run",
        ]
    )
    with pytest.raises(oc_backend.SeatError) as exc_dry:
        oc_quick._run_quick(ap, args_dry)
    assert exc_dry.value.code == "concurrent_neon_worker_requires_opt_in"
    assert connect_calls == []
    assert check_calls == []

    # 3. Background row -> neon_forbidden_for_background takes precedence before check_runtimes
    args_bg = ap.parse_args(
        [
            "--parent", "[ap:PAR001]",
            "--title", "Neon Bg",
            "--job", str(job_file),
            "--exclusions", "none",
            "--route", "fresh",
            "--worker", "quick-neon-xhigh",
            "--row", "MGR_TOOL.watch",
            "--authority", "[ap:AUTH01]",
            "--model", "openai/gpt-6.1-sol",
            "--variant", "high",
            "--no-wait",
        ]
    )
    with pytest.raises(oc_backend.SeatError) as exc_bg:
        oc_quick._run_quick(ap, args_bg)
    assert exc_bg.value.code == "neon_forbidden_for_background"
    assert connect_calls == []
    assert check_calls == []


def test_r3_prebirth_ladder_exhaustion_emits_effects_and_creates_no_orphan_root(
    tmp_path, monkeypatch, capsys
):
    """R3(c): Pre-birth ladder exhaustion runs oc_seat refusal/meter/stderr effects and prevents orphan create_home/birth_program."""
    import allocator_providers
    import oc_launch
    import oc_seat_posture
    import oc_usage_api
    from engine.alloc.store import Allocator
    from engine.refusals import schema as refusals_schema

    job_file = tmp_path / "job_exhaust.md"
    job_file.write_text("# Job\nPre-birth exhaustion.\n", encoding="utf-8")

    store, room = _setup_store()
    refusals_schema.ensure(store)
    try:
        alloc = Allocator(store)
        alloc.create_ladder(
            row={
                "ladder_id": "global-workers-exhaust",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "workers",
                "roles_json": ["worker"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "quick-ds41go-flash"},
                {"tier": "preferred", "ordinal": 1, "agent": "quick-ds41ollama-flash"},
                {"tier": "acceptable", "ordinal": 0, "agent": "quick-neon-xhigh"},
            ],
            caller="ses_mgr",
            env={},
        )

        def fake_read_provider(name: str, **_kw):
            return {"ok": False, "status": "not_known", "stale": False, "error": "HTTP 503"}

        create_home_calls: list[int] = []
        birth_calls: list[int] = []

        async def spy_check_handles(_a):
            return {"parent": {"uuid": "parent-uuid"}, "maps": ["[ap:MAP001]"], "skyview": "[ap:SKY001]"}

        async def spy_create_home(_a, _job_text):
            create_home_calls.append(1)
            return "[ap:ORPHAN]", "orphan-uuid", "[ap:OJOB01]"

        orig_birth = oc_launch.birth_program

        def spy_birth(*args, **kwargs):
            birth_calls.append(1)
            return orig_birth(*args, **kwargs)

        monkeypatch.setattr(oc_usage_api, "read_provider", fake_read_provider)
        monkeypatch.setattr(oc_quick, "check_handles", spy_check_handles)
        monkeypatch.setattr(oc_quick, "create_home", spy_create_home)
        monkeypatch.setattr(oc_launch, "birth_program", spy_birth)
        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_never"})

        real_catalog = allocator_providers.load_provider_data()
        ap = oc_quick.build_parser()
        args = ap.parse_args(
            [
                "--parent", "[ap:PAR001]",
                "--title", "Exhaust Prebirth",
                "--job", str(job_file),
                "--exclusions", "none",
                "--route", "fresh",
                "--worker", "quick-ds41go-flash",
                "--row", "IMPL.primary",
                "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol",
                "--variant", "high",
                "--no-wait",
            ]
        )
        with pytest.raises(oc_seat_posture.SeatChoiceError) as exc:
            oc_quick._run_quick(
                ap,
                args,
                store=store,
                room=room,
                catalog=real_catalog,
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
            )
        assert exc.value.code == "ladder_exhausted"
        assert create_home_calls == []
        assert birth_calls == []
        neon_po = [e for e in exc.value.passed_over if e.get("agent") == "quick-neon-xhigh"]
        assert len(neon_po) == 1
        assert neon_po[0]["reason"] == "concurrent_neon_worker_requires_opt_in"
        assert neon_po[0]["reason"] != "neon_forbidden_for_background"

        stderr = capsys.readouterr().err
        assert "passed over" in stderr
        assert "concurrent_neon_worker_requires_opt_in" in stderr

        ref_rows = store.read("SELECT act, code, program FROM refusals_events WHERE code = 'ladder_exhausted'")
        assert len(ref_rows) == 1
        assert ref_rows[0]["act"] == "start"
        assert ref_rows[0]["program"] is None

        meter_notices = store.read("SELECT key FROM messages WHERE key LIKE 'pool-meter:%'")
        assert len(meter_notices) >= 1
    finally:
        store.close()


def test_r3_prebirth_fork_neon_base_refuses_before_birth_and_missing_row_refuses(tmp_path, monkeypatch):
    """R3(c): Live --route fork checks actual base row engine and opt-in BEFORE create_home/birth_program."""
    import oc_launch

    job_file = tmp_path / "job_fork.md"
    job_file.write_text("# Job\nFork Neon.\n", encoding="utf-8")

    store, room = _setup_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at, row)
                   VALUES ('agy-base-1', 'antigravity', 'worker', 'freestanding', 0, 0, 0, 100.0, 'IMPL.primary')"""
            )

        create_home_calls: list[int] = []
        birth_calls: list[int] = []

        async def spy_check_handles(_a):
            return {"parent": {"uuid": "parent-uuid"}, "maps": ["[ap:MAP001]"], "skyview": "[ap:SKY001]"}

        async def spy_create_home(_a, _job_text):
            create_home_calls.append(1)
            return "[ap:ORPHF1]", "orphf-uuid", "[ap:OJOBF1]"

        orig_birth = oc_launch.birth_program

        def spy_birth(*args, **kwargs):
            birth_calls.append(1)
            return orig_birth(*args, **kwargs)

        monkeypatch.setattr(oc_quick, "check_handles", spy_check_handles)
        monkeypatch.setattr(oc_quick, "create_home", spy_create_home)
        monkeypatch.setattr(oc_launch, "birth_program", spy_birth)
        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_never"})

        ap = oc_quick.build_parser()
        # 1. Neon base without opt-in refuses pre-birth
        args_neon = ap.parse_args(
            [
                "--parent", "[ap:PAR001]",
                "--title", "Fork Neon",
                "--job", str(job_file),
                "--exclusions", "none",
                "--route", "fork",
                "--fork-from", "agy-base-1",
                "--row", "IMPL.primary",
                "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol",
                "--variant", "high",
                "--no-wait",
            ]
        )
        with pytest.raises(oc_backend.SeatError) as exc_neon:
            oc_quick._run_quick(ap, args_neon, store=store, room=room, env={"OPENCODE_SESSION_ID": "ses_mgr"})
        assert exc_neon.value.code == "concurrent_neon_worker_requires_opt_in"
        assert create_home_calls == []
        assert birth_calls == []

        # 2. Missing base session row refuses no_session_row pre-birth
        args_miss = ap.parse_args(
            [
                "--parent", "[ap:PAR001]",
                "--title", "Fork Missing",
                "--job", str(job_file),
                "--exclusions", "none",
                "--route", "fork",
                "--fork-from", "agy-no-such-row",
                "--row", "IMPL.primary",
                "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol",
                "--variant", "high",
                "--no-wait",
            ]
        )
        with pytest.raises(oc_backend.SeatError) as exc_miss:
            oc_quick._run_quick(ap, args_miss, store=store, room=room, env={"OPENCODE_SESSION_ID": "ses_mgr"})
        assert exc_miss.value.code == "no_session_row"
        assert create_home_calls == []
        assert birth_calls == []
    finally:
        store.close()


def test_r3_dry_run_fork_supplied_store_and_storeless_zero_io(tmp_path, monkeypatch):
    """R3(a): --dry-run --route fork checks supplied store/room truthfully; store-less dry-run opens zero store and guesses nothing."""
    job_file = tmp_path / "job_dry_fork.md"
    job_file.write_text("# Job\nDry fork.\n", encoding="utf-8")

    store, room = _setup_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at, row)
                   VALUES ('agy-dry-base', 'antigravity', 'worker', 'freestanding', 0, 0, 0, 100.0, 'IMPL.primary')"""
            )
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at, row)
                   VALUES ('ses-dry-oc', 'opencode', 'worker', 'freestanding', 0, 0, 0, 100.0, 'IMPL.primary')"""
            )

        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})

        ap = oc_quick.build_parser()
        # 1. Supplied store + Neon base without opt-in -> refuses concurrent_neon_worker_requires_opt_in
        args_neon = ap.parse_args(
            [
                "--parent", "[ap:PAR001]",
                "--title", "Dry Fork Neon",
                "--job", str(job_file),
                "--exclusions", "none",
                "--route", "fork",
                "--fork-from", "agy-dry-base",
                "--row", "IMPL.primary",
                "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol",
                "--variant", "high",
                "--dry-run",
            ]
        )
        with pytest.raises(oc_backend.SeatError) as exc_dn:
            oc_quick._run_quick(ap, args_neon, store=store, room=room)
        assert exc_dn.value.code == "concurrent_neon_worker_requires_opt_in"

        # 2. Supplied store + OpenCode base -> checked, fork_base_engine='opencode'
        args_oc = ap.parse_args(
            [
                "--parent", "[ap:PAR001]",
                "--title", "Dry Fork OC",
                "--job", str(job_file),
                "--exclusions", "none",
                "--route", "fork",
                "--fork-from", "ses-dry-oc",
                "--row", "IMPL.primary",
                "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol",
                "--variant", "high",
                "--dry-run",
            ]
        )
        rc_oc, plan_oc = oc_quick._run_quick(ap, args_oc, store=store, room=room)
        assert rc_oc == 0
        assert plan_oc["fork_base_engine"] == "opencode"
        assert plan_oc["concurrent_neon_check"] == "checked"

        # 3. Store-less dry-run (store=None, room=None) with agy- prefix opens ZERO store and guesses nothing!
        monkeypatch.setattr(Room, "open", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Room.open forbidden in store-less dry-run")))
        monkeypatch.setattr(Store, "reader", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Store.reader forbidden in store-less dry-run")))
        monkeypatch.setattr(Store, "open", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Store.open forbidden in store-less dry-run")))

        rc_sl, plan_sl = oc_quick._run_quick(ap, args_neon)
        assert rc_sl == 0
        assert plan_sl["fork_base_engine"] is None
        assert plan_sl["concurrent_neon_check"] == "deferred_no_store_in_dry_run"
        assert plan_sl["allow_concurrent_neon"] is False
    finally:
        store.close()


def test_r3_allow_concurrent_neon_opt_in_background_precedence_and_dry_run_modes(tmp_path, monkeypatch):
    """R3: --allow-concurrent-neon admits foreground fresh/fork Neon, never bypasses background ban, is not_applicable on full/scouted, and defers non-Neon fresh dry-run."""
    import oc_usage_api

    job_file = tmp_path / "job_optin.md"
    job_file.write_text("# Job\nOpt-in tests.\n", encoding="utf-8")

    store, room = _setup_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at, row)
                   VALUES ('agy-fg-base', 'antigravity', 'worker', 'freestanding', 0, 0, 0, 100.0, 'IMPL.primary')"""
            )
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at, row)
                   VALUES ('agy-bg-base', 'antigravity', 'worker', 'freestanding', 0, 0, 0, 100.0, 'MGR_TOOL.watch')"""
            )

        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})
        monkeypatch.setattr(
            oc_usage_api,
            "read_provider",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("dry-run must not query live provider meters")),
        )

        ap = oc_quick.build_parser()
        # 1. Explicit Neon fresh WITH --allow-concurrent-neon on foreground row -> dry-run ok & checked
        args_fg_ok = ap.parse_args(
            [
                "--parent", "[ap:PAR001]", "--title", "Neon OptIn", "--job", str(job_file),
                "--exclusions", "none", "--route", "fresh", "--worker", "quick-neon-xhigh",
                "--allow-concurrent-neon", "--row", "IMPL.primary", "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol", "--variant", "high", "--dry-run",
            ]
        )
        rc1, plan1 = oc_quick._run_quick(ap, args_fg_ok)
        assert rc1 == 0
        assert plan1["allow_concurrent_neon"] is True
        assert plan1["concurrent_neon_check"] == "checked"

        # 2. Explicit Neon fresh WITH --allow-concurrent-neon on background row -> STILL refuses neon_forbidden_for_background!
        args_bg_opt = ap.parse_args(
            [
                "--parent", "[ap:PAR001]", "--title", "Neon Bg OptIn", "--job", str(job_file),
                "--exclusions", "none", "--route", "fresh", "--worker", "quick-neon-xhigh",
                "--allow-concurrent-neon", "--row", "MGR_TOOL.watch", "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol", "--variant", "high", "--dry-run",
            ]
        )
        with pytest.raises(oc_backend.SeatError) as exc_bg:
            oc_quick._run_quick(ap, args_bg_opt)
        assert exc_bg.value.code == "neon_forbidden_for_background"

        # 3. Non-Neon fresh dry-run -> zero live meter read, ladder_deferred_in_dry_run
        args_non_neon = ap.parse_args(
            [
                "--parent", "[ap:PAR001]", "--title", "NonNeon Dry", "--job", str(job_file),
                "--exclusions", "none", "--route", "fresh", "--worker", "quick-ds41go-flash",
                "--row", "IMPL.primary", "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol", "--variant", "high", "--dry-run",
            ]
        )
        rc3, plan3 = oc_quick._run_quick(ap, args_non_neon)
        assert rc3 == 0
        assert plan3["concurrent_neon_check"] == "ladder_deferred_in_dry_run"

        # 4. --full and --route scouted with --allow-concurrent-neon -> not_applicable (unused, not refused)
        args_full = ap.parse_args(
            [
                "--parent", "[ap:PAR001]", "--title", "Full OptIn", "--job", str(job_file),
                "--exclusions", "none", "--full", "--allow-concurrent-neon",
                "--authority", "[ap:AUTH01]", "--model", "openai/gpt-6.1-sol", "--variant", "high", "--dry-run",
            ]
        )
        rc4, plan4 = oc_quick._run_quick(ap, args_full)
        assert rc4 == 0
        assert plan4["allow_concurrent_neon"] is True
        assert plan4["concurrent_neon_check"] == "not_applicable"

        args_scout = ap.parse_args(
            [
                "--parent", "[ap:PAR001]", "--title", "Scout OptIn", "--job", str(job_file),
                "--exclusions", "none", "--route", "scouted", "--allow-concurrent-neon",
                "--authority", "[ap:AUTH01]", "--model", "openai/gpt-6.1-sol", "--variant", "high", "--dry-run",
            ]
        )
        rc5, plan5 = oc_quick._run_quick(ap, args_scout)
        assert rc5 == 0
        assert plan5["concurrent_neon_check"] == "not_applicable"

        # 5. Fork dry-run with supplied store: foreground Neon + opt-in succeeds; background source_row still refuses!
        args_fk_ok = ap.parse_args(
            [
                "--parent", "[ap:PAR001]", "--title", "Fork OptIn", "--job", str(job_file),
                "--exclusions", "none", "--route", "fork", "--fork-from", "agy-fg-base",
                "--allow-concurrent-neon", "--row", "IMPL.primary", "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol", "--variant", "high", "--dry-run",
            ]
        )
        rc6, plan6 = oc_quick._run_quick(ap, args_fk_ok, store=store, room=room)
        assert rc6 == 0
        assert plan6["fork_base_engine"] == "antigravity"
        assert plan6["concurrent_neon_check"] == "checked"

        args_fk_bg = ap.parse_args(
            [
                "--parent", "[ap:PAR001]", "--title", "Fork Bg Source", "--job", str(job_file),
                "--exclusions", "none", "--route", "fork", "--fork-from", "agy-bg-base",
                "--allow-concurrent-neon", "--row", "IMPL.primary", "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol", "--variant", "high", "--dry-run",
            ]
        )
        with pytest.raises(oc_backend.SeatError) as exc_fk_bg:
            oc_quick._run_quick(ap, args_fk_bg, store=store, room=room)
        assert exc_fk_bg.value.code == "neon_forbidden_for_background"

        # 6. Supplied store StoreError (e.g., store_maintenance) is NEVER swallowed in dry-run fork!
        from engine.store import StoreError

        class _BrokenRoom:
            def session(self, *_a, **_k):
                raise StoreError("store_maintenance: db locked for maintenance")

        with pytest.raises(StoreError, match="store_maintenance"):
            oc_quick._run_quick(ap, args_fk_ok, room=_BrokenRoom())  # type: ignore[arg-type]
    finally:
        store.close()


def test_r3_pooled_fresh_runs_provider_read_once_with_no_duplicate_notices(tmp_path, monkeypatch, capsys):
    """R3(c): Pooled fresh launch calls choose_seat and read_provider ONCE (initial_choice reused, zero duplicate notices/stderr)."""
    import allocator_providers
    import oc_seat_posture
    import oc_usage_api
    import oc_usage_ollama
    from engine.alloc.store import Allocator

    job_file = tmp_path / "job_once.md"
    job_file.write_text("# Job\nSingle read.\n", encoding="utf-8")

    store, room = _setup_store()
    try:
        alloc = Allocator(store)
        alloc.create_ladder(
            row={
                "ladder_id": "global-workers-once",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "workers",
                "roles_json": ["worker"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "quick-ds41go-flash"},
                {"tier": "preferred", "ordinal": 1, "agent": "quick-ds41ollama-flash"},
            ],
            caller="ses_mgr",
            env={},
        )

        ollama_parsed = oc_usage_ollama.parse_ollama(
            {
                "included": {
                    "allowance_usd": 100.0,
                    "balance_usd": 80.0,
                    "period": {"from": "2026-12-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"},
                }
            }
        )
        meter_reads: list[str] = []

        def fake_read_provider(name: str, **_kw):
            meter_reads.append(name)
            if name == "opencode-go":
                return {"ok": False, "status": "not_known", "stale": False, "error": "HTTP 503"}
            return {
                "ok": True,
                "status": "ok",
                "stale": False,
                "windows": ollama_parsed["windows"],
                "balances": ollama_parsed["balances"],
                "provider_data": ollama_parsed["provider_data"],
            }

        choose_count = 0
        orig_choose = oc_seat_posture.choose_seat

        def spy_choose(*args, **kwargs):
            nonlocal choose_count
            choose_count += 1
            return orig_choose(*args, **kwargs)

        created_ids = iter(["ses_qwk_once", "ses_qcond_once"])
        monkeypatch.setattr(oc_usage_api, "read_provider", fake_read_provider)
        monkeypatch.setattr(oc_seat_posture, "choose_seat", spy_choose)
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": next(created_ids)})
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})
        _patch_quick_workflowy(monkeypatch, root="[ap:QPRG19]", job="[ap:QJOB19]")

        real_catalog = allocator_providers.load_provider_data()
        ap = oc_quick.build_parser()
        args = ap.parse_args(
            [
                "--parent", "[ap:PAR001]", "--title", "Single Read", "--job", str(job_file),
                "--exclusions", "none", "--route", "fresh", "--worker", "quick-ds41go-flash",
                "--row", "IMPL.primary", "--authority", "[ap:AUTH01]",
                "--model", "openai/gpt-6.1-sol", "--variant", "high", "--no-wait",
            ]
        )
        rc, payload = oc_quick._run_quick(
            ap, args, store=store, room=room, catalog=real_catalog, env={"OPENCODE_SESSION_ID": "ses_mgr"}
        )
        assert rc == 0
        assert payload["worker"]["session"] == "ses_qwk_once"
        assert choose_count == 1
        assert meter_reads == ["opencode-go", "ollama"]
        stderr_lines = [ln for ln in capsys.readouterr().err.splitlines() if "passed over" in ln]
        assert len(stderr_lines) == 1
        notices = store.read("SELECT key FROM messages WHERE key LIKE 'pool-meter:%'")
        assert len(notices) == 1
    finally:
        store.close()


# ==============================================================================
# [ap:H1K5DB] rev 2 · Worker-first on fresh/fork, one write_root before Conductor
# ==============================================================================


def test_run_quick_writes_root_before_conductor_and_aborts_conductor_on_write_root_failure(
    tmp_path, monkeypatch, capsys
):
    """[ap:H1K5DB] rev 2 proof (red on 319114a2f, green after fix):

    1. fresh & fork: create_home -> seed_program_birth -> worker dispatch -> ONE write_root
       carrying worker_res['session'] and state='running' -> Conductor launch_seeded,
       with single backend_for per role and Room already holding the running worker.
    2. scouted & --full: create_home -> ONE write_root -> Conductor birth_program.
    3. write_root failure: on scouted aborts all births; on fresh aborts Conductor birth
       while reporting via oc_quick.main's existing SeatError path (stderr and --json).
    4. Pre-effect Conductor X11 exclusion on fresh refuses before create_home/worker birth.
    """
    import json
    import allocator_providers
    import oc_common

    job_file = tmp_path / "job_root_first.md"
    job_file.write_text("# Job\nBounded task.\n", encoding="utf-8")
    brief_file = tmp_path / "brief_root_first.md"
    brief_file.write_text("Written by Manager, for the Conductor only.\n", encoding="utf-8")

    real_catalog = allocator_providers.load_provider_data()
    monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})

    def _run_case(
        *,
        mode: str,
        root_ap: str,
        job_ap: str,
        brief_ap: str | None = None,
        fail_edit: bool = False,
        via_main: bool = False,
        as_json: bool = False,
        conductor_model: str = "openai/gpt-6.1-sol",
        exclusions: str = "none",
    ):
        store, room = _setup_store()
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, effort, program_kind, close_on_done, holds_seat, covered_seq, started_at
                ) VALUES (
                    'ses_fork_base', 'opencode', 'manager', 'openai/gpt-6.1-sol', 'high',
                    'freestanding', 0, 0, 0, 100.0
                )"""
            )

        events: list[tuple[str, ...]] = []
        wf_state: dict[str, Any] = {
            "root_note": "",
            "edit_calls": 0,
            "root_note_at_conductor": None,
            "worker_rows_at_conductor": None,
        }
        seq = {"worker": 0, "conductor": 0}
        backend_calls: list[Any] = []
        orig_backend_for = oc_backend.backend_for

        def spy_backend_for(spec, **kw):
            backend_calls.append(spec)
            return orig_backend_for(spec, **kw)

        class _FakeWorkflowy:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
                if (family, verb) == ("node", "resolve"):
                    return json.dumps({"match_count": 1, "uuid": "private-parent-uuid", "ap_id": "[ap:PAR001]"})
                if (family, verb) == ("anchor", "dock.create"):
                    events.append(("wf", "dock.create"))
                    wf_state["root_note"] = ""
                    return json.dumps({"detail": {"root_node_ids": [f"uuid-{root_ap}"]}})
                if (family, verb) == ("anchor", "point.assign_id"):
                    events.append(("wf", "point.assign_id"))
                    return json.dumps({"ap_id": root_ap})
                if (family, verb) == ("anchor", "point.capture"):
                    name = str(params.get("name") or "")
                    is_brief = "Brief" in name
                    events.append(("wf", "point.capture", "brief" if is_brief else "job"))
                    return json.dumps({"ap_id": brief_ap if is_brief else job_ap})
                if (family, verb) == ("node", "edit"):
                    wf_state["edit_calls"] += 1
                    events.append(("wf", "node.edit", str(params.get("node_handle"))))
                    if fail_edit:
                        return json.dumps(
                            {"success": False, "error": {"code": "wf_refused", "message": "edit refused"}}
                        )
                    wf_state["root_note"] = str(params.get("note") or "")
                    return json.dumps({"success": True})
                raise AssertionError(f"unexpected wf call: {(family, verb, params)}")

        def fake_create_session(**kw):
            title = str(kw.get("title") or "")
            if title.startswith(f"{root_ap}-001"):
                seq["conductor"] += 1
                sid = f"ses_cond_{mode}_{seq['conductor']}"
                wf_state["root_note_at_conductor"] = wf_state["root_note"]
                wf_state["worker_rows_at_conductor"] = [
                    r["id"]
                    for r in store.read(
                        "SELECT id FROM sessions WHERE program = ? AND role = 'worker'", (root_ap,)
                    )
                ]
                events.append(("conductor_create", sid))
                return {"id": sid}
            seq["worker"] += 1
            sid = f"ses_work_{mode}_{seq['worker']}"
            events.append(("worker_create", sid))
            return {"id": sid}

        def fake_fork(base_id: str, **kw):
            seq["worker"] += 1
            sid = f"ses_work_fork_{seq['worker']}"
            events.append(("worker_fork", sid, base_id))
            return {"id": sid}

        monkeypatch.setattr(oc_backend, "backend_for", spy_backend_for)
        monkeypatch.setattr(oc_common, "Workflowy", _FakeWorkflowy)
        monkeypatch.setattr(oc_client, "oc_create_session", fake_create_session)
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
        monkeypatch.setattr(oc_client, "oc_fork", fake_fork)

        argv = [
            "--parent", "[ap:PAR001]",
            "--title", f"Root First {mode}",
            "--job", str(job_file),
            "--exclusions", exclusions,
            "--authority", "[ap:AUTH01]",
            "--model", conductor_model,
            "--variant", "high",
            "--no-map",
            "--no-wait",
        ]
        if mode == "full":
            argv += ["--full", "--brief-file", str(brief_file)]
        else:
            argv += ["--route", mode]
            if mode == "fresh":
                argv += ["--worker", "quick-sol61-fast-high", "--row", "IMPL.primary"]
            elif mode == "fork":
                argv += ["--fork-from", "ses_fork_base", "--before", "msg_cut", "--row", "IMPL.primary"]
        if as_json:
            argv += ["--json"]

        env = {"OPENCODE_SESSION_ID": "ses_mgr"}
        if via_main:
            capsys.readouterr()
            rc = oc_quick.main(argv, store=store, room=room, catalog=real_catalog, env=env)
            captured = capsys.readouterr()
            return store, room, rc, captured, events, wf_state, backend_calls

        ap = oc_quick.build_parser()
        args = ap.parse_args(argv)
        rc, payload = oc_quick._run_quick(ap, args, store=store, room=room, catalog=real_catalog, env=env)
        return store, room, rc, payload, events, wf_state, backend_calls

    # 1a. fresh: create_home -> worker -> ONE write_root (running + worker_sid) -> Conductor
    store, room, rc, payload, events, wf_state, backend_calls = _run_case(
        mode="fresh", root_ap="[ap:RF0001]", job_ap="[ap:RFJ001]"
    )
    try:
        assert rc == 0
        wsid = payload["worker"]["session"]
        csid = payload["conductor"]["session"]
        assert wf_state["edit_calls"] == 1
        assert events.index(("wf", "point.capture", "job")) < events.index(("worker_create", wsid))
        assert events.index(("worker_create", wsid)) < events.index(("wf", "node.edit", "[ap:RF0001]"))
        assert events.index(("wf", "node.edit", "[ap:RF0001]")) < events.index(("conductor_create", csid))
        note_at_cond = wf_state["root_note_at_conductor"]
        assert note_at_cond and "program_interface:" in note_at_cond and "quick_state:" in note_at_cond
        assert 'state: "running"' in note_at_cond
        assert f'worker_sessions: ["{wsid}"]' in note_at_cond
        assert wf_state["worker_rows_at_conductor"] == [wsid]
        assert room.session(wsid, live=False)["data"]["live_state"] == "running"
        assert backend_calls.count("openai/gpt-6.1-sol") == 1
    finally:
        store.close()

    # 1b. fork: create_home -> worker fork -> ONE write_root (running + worker_sid) -> Conductor
    store, room, rc, payload, events, wf_state, backend_calls = _run_case(
        mode="fork", root_ap="[ap:RF0002]", job_ap="[ap:RFJ002]"
    )
    try:
        assert rc == 0
        wsid = payload["worker"]["session"]
        csid = payload["conductor"]["session"]
        assert wf_state["edit_calls"] == 1
        assert events.index(("worker_fork", wsid, "ses_fork_base")) < events.index(("wf", "node.edit", "[ap:RF0002]"))
        assert events.index(("wf", "node.edit", "[ap:RF0002]")) < events.index(("conductor_create", csid))
        note_at_cond = wf_state["root_note_at_conductor"]
        assert note_at_cond and 'state: "running"' in note_at_cond
        assert f'worker_sessions: ["{wsid}"]' in note_at_cond
        assert wf_state["worker_rows_at_conductor"] == [wsid]
        assert backend_calls == ["openai/gpt-6.1-sol"]
    finally:
        store.close()

    # 2a. scouted: create_home -> ONE write_root (seeded + []) -> Conductor birth_program
    store, room, rc, payload, events, wf_state, backend_calls = _run_case(
        mode="scouted", root_ap="[ap:RF0003]", job_ap="[ap:RFJ003]"
    )
    try:
        assert rc == 0
        csid = payload["conductor"]["session"]
        assert wf_state["edit_calls"] == 1
        assert events.index(("wf", "point.capture", "job")) < events.index(("wf", "node.edit", "[ap:RF0003]"))
        assert events.index(("wf", "node.edit", "[ap:RF0003]")) < events.index(("conductor_create", csid))
        note_at_cond = wf_state["root_note_at_conductor"]
        assert note_at_cond and 'state: "seeded"' in note_at_cond and "worker_sessions: []" in note_at_cond
        assert backend_calls == ["openai/gpt-6.1-sol"]
    finally:
        store.close()

    # 2b. --full: create_home (job + brief) -> ONE write_root -> Conductor birth_program
    store, room, rc, payload, events, wf_state, backend_calls = _run_case(
        mode="full", root_ap="[ap:RF0004]", job_ap="[ap:RFJ004]", brief_ap="[ap:RFB004]"
    )
    try:
        assert rc == 0
        csid = payload["conductor"]["session"]
        assert wf_state["edit_calls"] == 1
        assert events.index(("wf", "point.capture", "brief")) < events.index(("wf", "node.edit", "[ap:RF0004]"))
        assert events.index(("wf", "node.edit", "[ap:RF0004]")) < events.index(("conductor_create", csid))
        note_at_cond = wf_state["root_note_at_conductor"]
        assert note_at_cond and "kind: job" in note_at_cond and "[ap:RFB004]" in note_at_cond
        assert backend_calls == ["openai/gpt-6.1-sol"]
    finally:
        store.close()

    # 3a. write_root failure on scouted (stderr + --json): zero programs row, zero sessions, zero messages
    for as_json in (False, True):
        root_ap = "[ap:RF0005]" if not as_json else "[ap:RF0006]"
        store, room, rc, captured, events, wf_state, _ = _run_case(
            mode="scouted", root_ap=root_ap, job_ap="[ap:RFJ005]", fail_edit=True, via_main=True, as_json=as_json
        )
        try:
            assert rc == oc_backend.EXIT_ERROR
            if as_json:
                receipt = json.loads(captured.out)
                assert receipt["outcome"] == "failed"
                assert "node.edit failed" in receipt["error"]["message"]
            else:
                assert "node.edit failed" in captured.err
            assert room.program(root_ap, live=False)["ok"] is False
            assert store.read("SELECT id FROM sessions WHERE program = ?", (root_ap,)) == []
            assert store.read("SELECT id FROM messages WHERE key LIKE ?", (f"%{root_ap}%",)) == []
            assert not any(ev[0] == "conductor_create" for ev in events)
        finally:
            store.close()

    # 3b. write_root failure on fresh (stderr + --json): Conductor is NEVER created or seated
    for as_json in (False, True):
        root_ap = "[ap:RF0007]" if not as_json else "[ap:RF0008]"
        store, room, rc, captured, events, wf_state, _ = _run_case(
            mode="fresh", root_ap=root_ap, job_ap="[ap:RFJ007]", fail_edit=True, via_main=True, as_json=as_json
        )
        try:
            assert rc == oc_backend.EXIT_ERROR
            if as_json:
                receipt = json.loads(captured.out)
                assert receipt["outcome"] == "failed"
                assert "node.edit failed" in receipt["error"]["message"]
            else:
                assert "node.edit failed" in captured.err
            assert not any(ev[0] == "conductor_create" for ev in events)
            assert room.seat(f"program:{root_ap}")["data"]["holder"] is None
            assert store.read("SELECT id FROM sessions WHERE program = ? AND role = 'conductor'", (root_ap,)) == []
            worker_rows = store.read("SELECT id FROM sessions WHERE program = ? AND role = 'worker'", (root_ap,))
            assert len(worker_rows) == 1
        finally:
            store.close()

    # 4. Pre-effect Conductor X11 exclusion on fresh refuses BEFORE create_home, seed_program_birth, and worker birth
    store, room, rc, captured, events, wf_state, _ = _run_case(
        mode="fresh",
        root_ap="[ap:RF0009]",
        job_ap="[ap:RFJ009]",
        via_main=True,
        conductor_model="deepseek/deepseek-4.1",
        exclusions="no-chinese",
    )
    try:
        assert rc == oc_backend.EXIT_ERROR
        assert events == []
        assert room.program("[ap:RF0009]", live=False)["ok"] is False
        assert store.read("SELECT id FROM sessions WHERE program = '[ap:RF0009]'") == []
    finally:
        store.close()



