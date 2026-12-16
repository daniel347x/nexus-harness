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
        dry_run=True,
    )
    assert res_ag["conductor_backend"] == "antigravity"
    with pytest.raises(oc_backend.SeatError) as exc_bad:
        oc_quick.check_runtimes(
            None,
            "antigravity/gemini-4-neon",
            "low",
            conductor_backend="antigravity",
            dry_run=True,
        )
    assert exc_bad.value.code == "unsupported_variant"

    # 3. OpenCode Conductor + OpenCode worker validates both without re-routing.
    res_oc = oc_quick.check_runtimes(
        "quick-sol61-fast-high",
        "openai/gpt-6.1-sol",
        "high",
        conductor_backend="opencode",
        worker_backend="opencode",
        dry_run=True,
    )
    assert res_oc["conductor_backend"] == "opencode"
    assert res_oc["worker_backend"] == "opencode"


def test_run_quick_full_and_quick_single_tx_birth_and_delivery_watch(tmp_path, monkeypatch):
    """End-to-end _run_quick calls backend_for once, commits birth+seat in one tx, and watches M1."""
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
        # neon_allowed=True for foreground row IMPL.primary + launcher oc_quick.worker
        assert choose_calls[0]["args"][0] == "worker"
        assert choose_calls[0]["args"][1] == "[ap:QPRG02]"
        assert choose_calls[0]["args"][5] is True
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


def _patch_quick_workflowy(monkeypatch, *, root: str, job: str, store: Store, env: dict[str, str], cond_sid: str):
    import oc_launch

    async def fake_check_handles(_a):
        return {"parent": {"uuid": "parent-uuid"}, "maps": ["[ap:MAP001]"], "skyview": "[ap:SKY001]"}

    async def fake_create_home(_a, _job_text):
        return root, f"uuid-{root}", job

    async def fake_write_root(_root, _note):
        return None

    def fake_birth_program(**kw):
        # Seed the real open programs row via oc_quick.seed_program_birth so oc_quick._run_quick:774-831
        # exercises real oc_seat._walk_choose_seat_and_start + oc_seat.dispatch_two_tx + F3 X1 on Store.memory(),
        # decoupled from out-of-grant oc_launch.py:651's pre-existing missing_store_module write_scope.
        oc_quick.seed_program_birth(
            kw["program"],
            full=(kw.get("kind") == "full"),
            excluded_families="none" if not kw.get("exclusions") else ",".join(kw["exclusions"]),
            title=kw.get("title"),
            store=store,
            env=env,
        )
        return {
            "ok": True,
            "program": kw["program"],
            "kind": kw.get("kind", "quick"),
            "session": cond_sid,
            "seat_number": 1,
            "message_id": 1,
        }

    monkeypatch.setattr(oc_quick, "check_handles", fake_check_handles)
    monkeypatch.setattr(oc_quick, "create_home", fake_create_home)
    monkeypatch.setattr(oc_quick, "write_root", fake_write_root)
    monkeypatch.setattr(oc_launch, "birth_program", fake_birth_program)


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
        created_ids = iter(["ses_qworker_pooled"])

        def fake_create_session(**kw):
            sid = next(created_ids)
            created_calls.append({"sid": sid, **kw})
            return {"id": sid}

        env = {"OPENCODE_SESSION_ID": "ses_mgr"}
        monkeypatch.setattr(oc_usage_api, "read_provider", fake_read_provider)
        monkeypatch.setattr(oc_client, "oc_create_session", fake_create_session)
        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})
        _patch_quick_workflowy(
            monkeypatch, root="[ap:QPRG10]", job="[ap:QJOB10]", store=store, env=env, cond_sid="ses_qcond_pooled"
        )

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
        assert wrow["requested_model"] == "ollama-cloud/deepseek-v4.1-flash"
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
        # Seed 4 open Kimi sessions (Kimi concurrency_limit = 4) so rung 0 refuses pool_at_limit.
        with store.write("state") as tx:
            for idx in range(4):
                tx.execute(
                    """INSERT INTO sessions (id, engine, role, program_kind, holds_seat, close_on_done, pool, covered_seq, started_at)
                       VALUES (?, 'opencode', 'worker', 'freestanding', 0, 1, 'kimi', 0, 120.0)""",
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
        created_ids = iter(["ses_qworker_walk"])

        def fake_create_session(**kw):
            sid = next(created_ids)
            created_calls.append({"sid": sid, **kw})
            return {"id": sid}

        env = {"OPENCODE_SESSION_ID": "ses_mgr"}
        monkeypatch.setattr(oc_client, "oc_create_session", fake_create_session)
        monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda ref, **kw: {"ok": True})
        _patch_quick_workflowy(
            monkeypatch, root="[ap:QPRG11]", job="[ap:QJOB11]", store=store, env=env, cond_sid="ses_qcond_walk"
        )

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
        # Only final rung-2 worker created a native OpenCode session (zero native Kimi/OpenRouter session).
        assert [c["sid"] for c in created_calls] == ["ses_qworker_walk"]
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
