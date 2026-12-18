"""Focused R3 tests for oc_seat._choose_seat_with_effects and _walk_choose_seat_and_start initial_choice handoff."""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import allocator_providers  # noqa: E402
import oc_backend  # noqa: E402
import oc_seat  # noqa: E402
import oc_seat_posture  # noqa: E402
import oc_usage_api  # noqa: E402
from engine.alloc.store import Allocator  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402


def _make_store(tmp_path: Path) -> tuple[Store, Room, Allocator]:
    store = Store.open(tmp_path / "seat_r3.sqlite3", create=True)
    state_schema.ensure(store)
    refusals_schema.ensure(store)
    alloc = Allocator(store)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions "
            "(id, engine, role, program_kind, seat, seat_number, holds_seat, covered_seq, close_on_done, started_at) "
            "VALUES ('ses_mgr', 'opencode', 'manager', 'freestanding', 'role:primary', 1, 1, 0, 0, 100.0)"
        )
        tx.execute(
            "INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle) "
            "VALUES ('[ap:R3SEAT]', 'quick', 'R3 Seat Test', 100.0, 'ses_mgr', '[]', 'open')"
        )
    return store, Room.over(store), alloc


def test_choose_seat_with_effects_records_refusal_meter_notice_and_stderr_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R3(c): _choose_seat_with_effects preserves pool-meter notices, passed-over stderr, and refusal record on SeatChoiceError."""
    store, room, alloc = _make_store(tmp_path)
    try:
        alloc.create_ladder(
            row={
                "ladder_id": "global:*:workers",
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
        monkeypatch.setattr(
            oc_usage_api,
            "read_provider",
            lambda name, **_k: {"ok": False, "status": "not_known", "stale": False, "error": "HTTP 503"},
        )
        catalog = allocator_providers.load_provider_data()
        seen_passed: set[tuple[Any, ...]] = set()
        sent_meter_keys: set[str] = set()

        with pytest.raises(oc_seat_posture.SeatChoiceError) as exc:
            oc_seat._choose_seat_with_effects(
                store=store,
                room=room,
                role="worker",
                program=None,
                agent="quick-ds41go-flash",
                model=None,
                variant=None,
                neon_allowed=True,
                concurrent_neon_allowed=False,
                exclusions=(),
                catalog=catalog,
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
                seen_passed=seen_passed,
                sent_meter_keys=sent_meter_keys,
            )
        assert exc.value.code == "ladder_exhausted"
        err = capsys.readouterr().err
        assert "passed over" in err
        assert "concurrent_neon_worker_requires_opt_in" in err
        assert len(seen_passed) >= 3
        assert "pool-meter:go:http-503" in sent_meter_keys
        assert store.read("SELECT code, program FROM refusals_events WHERE code = 'ladder_exhausted'") != []
        assert store.read("SELECT key FROM messages WHERE key = 'pool-meter:go:http-503'") != []
    finally:
        store.close()


def test_walk_consumes_initial_choice_once_then_walks_with_program_and_no_exclusions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R3(c) & Tower Q3: initial_choice is consumed exactly once; a later movable refusal calls choose_seat with program=root, exclusions=None, and shared dedup sets."""
    store, room, alloc = _make_store(tmp_path)
    try:
        alloc.create_ladder(
            row={
                "ladder_id": "global:*:workers",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "workers",
                "roles_json": ["worker"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "quick-kimi31-max"},
                {"tier": "acceptable", "ordinal": 0, "agent": "quick-neon-xhigh"},
                {"tier": "last_resort", "ordinal": 0, "agent": "quick-sol61-xhigh"},
            ],
            caller="ses_mgr",
            env={},
        )
        catalog = allocator_providers.load_provider_data()
        seen_passed: set[tuple[Any, ...]] = set()
        sent_meter_keys: set[str] = set()

        choose_calls: list[dict[str, Any]] = []
        orig_choose = oc_seat_posture.choose_seat

        def spy_choose(*args: Any, **kwargs: Any):
            choose_calls.append({"args": args, "kwargs": kwargs})
            return orig_choose(*args, **kwargs)

        monkeypatch.setattr(oc_seat_posture, "choose_seat", spy_choose)

        # Pre-birth call via single owner helper
        initial = oc_seat._choose_seat_with_effects(
            store=store,
            room=room,
            role="worker",
            program=None,
            agent="quick-kimi31-max",
            model=None,
            variant=None,
            neon_allowed=True,
            concurrent_neon_allowed=False,
            exclusions=(),
            catalog=catalog,
            env={"OPENCODE_SESSION_ID": "ses_mgr"},
            seen_passed=seen_passed,
            sent_meter_keys=sent_meter_keys,
        )
        assert initial.agent == "quick-kimi31-max"
        assert len(choose_calls) == 1

        # Post-birth walk: iter 1 uses initial_choice without re-calling choose_seat, hits movable pool_at_limit;
        # iter 2 calls _choose_seat_with_effects with program='[ap:R3SEAT]' and exclusions=None, skips Neon rung, picks sol61!
        attempts: list[str | None] = []

        def fake_start(choice: oc_seat_posture.SeatChoice, _pr: Any, _rec: bool) -> dict[str, Any]:
            attempts.append(choice.agent)
            if choice.agent == "quick-kimi31-max":
                raise oc_backend.SeatError("❌ pool_at_limit: kimi full", oc_backend.EXIT_ERROR, code="pool_at_limit")
            return {"session": "ses_w_sol"}

        final_choice, res = oc_seat._walk_choose_seat_and_start(
            store=store,
            room=room,
            role="worker",
            program="[ap:R3SEAT]",
            agent="quick-kimi31-max",
            model=None,
            variant=None,
            neon_allowed=True,
            concurrent_neon_allowed=False,
            catalog=catalog,
            env={"OPENCODE_SESSION_ID": "ses_mgr"},
            initial_choice=initial,
            seen_passed=seen_passed,
            sent_meter_keys=sent_meter_keys,
            start_fn=fake_start,
        )
        assert attempts == ["quick-kimi31-max", "quick-sol61-xhigh"]
        assert final_choice.agent == "quick-sol61-xhigh"
        assert res == {"session": "ses_w_sol"}
        # Exactly 2 total choose_seat calls: 1 pre-birth (program=None, exclusions=()), 1 post-refusal (program='[ap:R3SEAT]', exclusions=None)
        assert len(choose_calls) == 2
        assert choose_calls[0]["args"][1] is None
        assert choose_calls[0]["kwargs"]["exclusions"] == ()
        assert choose_calls[1]["args"][1] == "[ap:R3SEAT]"
        assert choose_calls[1]["kwargs"]["exclusions"] is None
        assert choose_calls[1]["kwargs"]["concurrent_neon_allowed"] is False

        err = capsys.readouterr().err
        assert "pool_at_limit" in err
        assert "concurrent_neon_worker_requires_opt_in" in err
    finally:
        store.close()
