"""Real-owner failing-first regression suite for Context Split A ([ap:OTCZEW] rev 4, [ap:6H8PMU] §6.3 #1, #3, #4).

Exercises actual Store/Room, oc_seat, oc_standing, oc_claude, oc_ask, oc_steer, oc_room,
standing_agents, and claude_live owners in this worktree with strict native OpenCode v2.5.1
TokenUsage.Info / SessionMessage.Idle / Model.Info fixtures — zero live store, zero network,
zero fake owner doubles.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import tomllib
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
WORKTREE_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from engine import identity  # noqa: E402
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.login import schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.operations import ensure as operations_ensure  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
import engine.room as room_mod  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402
import oc_ask  # noqa: E402
import oc_claude  # noqa: E402
import oc_client  # noqa: E402
import oc_room  # noqa: E402
import oc_seat  # noqa: E402
from oc_seat_posture import SeatChoice  # noqa: E402
import oc_standing  # noqa: E402
import oc_steer  # noqa: E402

_NOW = 1_797_612_439.0
_BIND_SECRET = "split-a-test-secret"
_BIND_SHA = hashlib.sha256(_BIND_SECRET.encode("utf-8")).hexdigest()


@pytest.fixture(autouse=True)
def _native_context_location(monkeypatch):
    """Keep existing real extractor fixtures offline at an exact native Location."""
    monkeypatch.setattr(oc_client, "oc_session", lambda sid: {
        "id": sid, "location": {"directory": "/native/context-truth"},
    })


def _make_full_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    alloc_schema.ensure(store)
    refusals_schema.ensure(store)
    operations_ensure(store)
    return store


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    socket: str | None = None,
    parent: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    label: str | None = None,
    model: str | None = None,
    requested_model: str | None = "xai/grok-4.7",
    context_tokens: int | None = None,
    context_window: int | None = None,
    context_at: float | None = None,
    context_target: float | None = None,
    generation: int | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    # [ap:40QKKD] rev 5 §2.1/§2.2: close_requested_at retired; running rows require live_state='running'.
    live_state: str = "running",
) -> None:
    eff_gen = generation if generation is not None else (1 if engine in ("claude", "antigravity") else None)
    eff_boot = boot_id if boot_id is not None else ("boot-split-a" if engine in ("claude", "antigravity") else None)
    eff_bind = _BIND_SHA if engine in ("claude", "antigravity") else None
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, generation, pid, pid_start, boot_id, binding_sha256,
                seat, seat_number, holds_seat, covered_seq,
                context_tokens, context_window, context_at, context_target,
                started_at, live_state, program_kind, close_on_done, label
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (
                sid,
                engine,
                program,
                socket,
                parent,
                role,
                model,
                requested_model,
                eff_gen,
                pid,
                pid_start,
                eff_boot,
                eff_bind,
                seat,
                seat_number,
                holds_seat,
                context_tokens,
                context_window,
                context_at,
                context_target,
                _NOW,
                live_state,
                "program" if program else "freestanding",
                label,
            ),
        )


def _seed_message(
    store: Store,
    *,
    key: str,
    to: str,
    passed_to: str,
    generation: int = 1,
    state: str = "passed",
    replied_at: float | None = None,
    reply_error: str | None = None,
) -> int:
    with store.write("state") as tx:
        cur = tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, wake, delivery, created_at,
                state, claims, passed_to, generation, replied_at, reply_error
            ) VALUES (?, 'steer', 'cc-caller', ?, 'hi', 'now', 'steer', ?, ?, 1, ?, ?, ?, ?)""",
            (key, to, _NOW, state, passed_to, generation, replied_at, reply_error),
        )
        return int(cur.lastrowid)


def _attest_unit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unit_name: str) -> None:
    cg = tmp_path / f"{unit_name}.cgroup"
    cg.write_text(f"0::/system.slice/{unit_name}\n", encoding="utf-8")
    ns = tmp_path / f"{unit_name}.ns"
    if ns.exists() or ns.is_symlink():
        ns.unlink()
    ns.symlink_to(identity.INIT_CGROUP_NS)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)


def _valid_asst(
    mid: str,
    *,
    completed_ms: int,
    provider_id: str,
    model_id: str,
    inp: int,
    cread: int,
    cwrite: int,
    out: int = 120,
    reas: int = 15,
) -> dict[str, Any]:
    return {
        "id": mid,
        "type": "assistant",
        "time": {"created": completed_ms - 1000, "completed": completed_ms},
        "finish": "stop",
        "model": {"providerID": provider_id, "id": model_id},
        "tokens": {
            "input": inp,
            "output": out,
            "reasoning": reas,
            "cache": {"read": cread, "write": cwrite},
        },
    }


def _error_asst(mid: str, *, completed_ms: int, msg: str = "input_too_large") -> dict[str, Any]:
    return {
        "id": mid,
        "type": "assistant",
        "time": {"created": completed_ms - 500, "completed": completed_ms},
        "finish": "error",
        "model": {"providerID": "xai", "id": "grok-4.7"},
        "error": {
            "type": "provider.invalid-request",
            "message": msg,
            "status": 400,
        },
    }


# ------------------------------------------------------------------ 0. Worktree provenance


def test_imports_resolve_from_this_worktree() -> None:
    """Every imported owner module must load from this worktree, never published main or primary checkout."""
    for mod in (room_mod, oc_seat, oc_standing, oc_claude, oc_ask, oc_steer, oc_room):
        mod_path = Path(mod.__file__).resolve()
        assert WORKTREE_ROOT.resolve() in mod_path.parents, f"{mod.__name__} loaded from {mod_path}, expected under {WORKTREE_ROOT}"


# ------------------------------------------------------------------ 1. Room.session live OpenCode context & turn outcome (§6.3 #1)


def test_room_session_opencode_live_context_survives_seven_errors_includes_cache_write_and_never_fabricates_zeros(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real Store + Room.session with Inbox-115 / Conductor 010 sequence: cache.write included, 7 error frames skipped, stored cols stay NULL."""
    store = _make_full_store()
    try:
        sid = "ses_inbox115_witness"
        _seed_session(store, sid, engine="opencode", role="standing", seat="role:inbox", seat_number=115, holds_seat=1)

        asst_messages = [
            _error_asst(f"msg_err_{i}", completed_ms=1_797_606_610_000 + i * 1000)
            for i in range(7, 0, -1)
        ] + [
            _valid_asst(
                "msg_last_valid",
                completed_ms=1_797_606_600_000,
                provider_id="xai",
                model_id="grok-4.7",
                inp=1264,
                cread=497_792,
                cwrite=100,
                out=220,
                reas=40,
            )
        ]
        idle_messages = [
            {
                "id": "msg_idle_fail",
                "type": "idle",
                "time": {"created": 1_797_606_618_000},
                "outcome": "failed",
                "error": {
                    "type": "provider.invalid-request",
                    "message": "input_too_large: 500010 > 500000",
                    "status": 400,
                },
            }
        ]
        recent_calls: list[tuple[str, int, str | None]] = []

        def fake_recent(session_id: str, *, n: int = 20, type: str | None = None) -> list[dict[str, Any]]:  # noqa: A002
            recent_calls.append((session_id, n, type))
            if type == "assistant":
                return list(asst_messages[:n])
            if type == "idle":
                return list(idle_messages[:n])
            raise AssertionError(f"unexpected unfiltered oc_recent_messages call: n={n}, type={type}")

        monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
        monkeypatch.setattr(oc_client, "oc_recent_messages", fake_recent)
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "xai", "id": "grok-4.7", "limit": {"context": 500_000, "output": 32_000}}],
        )

        room = Room.over(store)
        ans = room.session(sid, live=True)
        assert ans["ok"] is True
        data = ans["data"]

        # Bounded native reads: n=10 assistant + n=1 idle (never unfiltered n=20).
        assert recent_calls == [(sid, 10, "assistant"), (sid, 1, "idle")]

        # Stored OpenCode columns stay strictly NULL in SQLite AND Room.session top-level keys.
        for col in ("model", "context_tokens", "context_window", "context_at"):
            assert data[col] is None
        row = store.read("SELECT model, context_tokens, context_window, context_at FROM sessions WHERE id = ?", (sid,))[0]
        assert (row["model"], row["context_tokens"], row["context_window"], row["context_at"]) == (None, None, None, None)

        # Exact live_context formula: 1264 + 497792 + 100 = 499156.
        lc = data["live_context"]
        assert lc == {
            "state": "measured",
            "source": "opencode_live",
            "message_id": "msg_last_valid",
            "model": "xai/grok-4.7",
            "provider_id": "xai",
            "model_id": "grok-4.7",
            "tokens": 499_156,
            "window": 500_000,
            "window_basis": "limit.context",
            "measured_at": 1_797_606_600.0,
            "reason": None,
        }
        assert data["tokens"] == {
            "input": 1264,
            "output": 220,
            "reasoning": 40,
            "cache": {"read": 497_792, "write": 100},
        }
        assert data["idle_since"] == 1_797_606_617.0
        assert data["last_turn_outcome"] == {
            "state": "observed",
            "source": "opencode_idle",
            "outcome": "failed",
            "id": "msg_idle_fail",
            "at": 1_797_606_618.0,
            "error": {
                "type": "provider.invalid-request",
                "message": "input_too_large: 500010 > 500000",
                "status": 400,
                "retry_after_ms": None,
            },
            "reason": None,
        }

        # oc_room text output surfaces live_context and last_turn_outcome.
        text_out = oc_room.present(ans, "session")
        assert "live_context 499156/500000" in text_out
        assert "last_turn_outcome failed (opencode_idle)" in text_out
        assert "provider.invalid-request" in text_out

        # Bulk Room.running_sessions(live=True) makes ZERO per-session oc_recent_messages / oc_models calls (C17).
        # [ap:40QKKD] rev 5 §2.2: Room.open_sessions deleted and replaced by Room.running_sessions.
        recent_calls.clear()
        monkeypatch.setattr(oc_client, "oc_models", lambda *, directory: (_ for _ in ()).throw(AssertionError("bulk must not call oc_models")))
        bulk = room.running_sessions(live=True)
        assert bulk["ok"] is True
        assert recent_calls == []
        by_id = {item["id"]: item for item in bulk["items"]}
        assert by_id[sid]["live_context"] is None
        assert by_id[sid]["last_turn_outcome"] is None
    finally:
        store.close()


def test_room_session_opencode_window_basis_invalid_payloads_and_error_only_never_fabricate_zeros(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exact limit.input vs limit.context selection, missing/invalid tokens -> None/not_known, missing model entry preserves partial facts."""
    store = _make_full_store()
    try:
        sid = "ses_oc_edges"
        _seed_session(store, sid, engine="opencode", role="worker")
        monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
        room = Room.over(store)

        # (a) limit.input < limit.context -> window_basis == "limit.input".
        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda _sid, *, n=20, type=None: (  # noqa: A002
                [_valid_asst("m1", completed_ms=1_797_610_000_000, provider_id="openai", model_id="gpt-6.2-sol", inp=100, cread=200, cwrite=50)]
                if type == "assistant"
                else []
            ),
        )
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "openai", "id": "gpt-6.2-sol", "limit": {"context": 1_000_000, "input": 922_000}}],
        )
        ans = room.session(sid, live=True)
        assert ans["data"]["live_context"]["window"] == 922_000
        assert ans["data"]["live_context"]["window_basis"] == "limit.input"
        assert ans["data"]["live_context"]["tokens"] == 350

        # (b) limit.input >= limit.context -> window_basis == "limit.context".
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "openai", "id": "gpt-6.2-sol", "limit": {"context": 500_000, "input": 600_000}}],
        )
        ans_ctx = room.session(sid, live=True)
        assert ans_ctx["data"]["live_context"]["window"] == 500_000
        assert ans_ctx["data"]["live_context"]["window_basis"] == "limit.context"

        # (c) Error-only frames (no valid tokens) + no idle message -> tokens is None, live_context not_known, assistant_error fallback.
        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda _sid, *, n=20, type=None: (  # noqa: A002
                [
                    _error_asst("m_err_only", completed_ms=1_797_610_100_000, msg="context_length_exceeded"),
                    {
                        "id": "m_bad_cache",
                        "type": "assistant",
                        "time": {"completed": 1_797_610_050_000},
                        "model": {"providerID": "xai", "id": "grok-4.7"},
                        "tokens": {"input": 100, "output": 10, "reasoning": 0},  # missing cache dict -> must reject!
                    },
                    {
                        "id": "m_bool_tok",
                        "type": "assistant",
                        "time": {"completed": 1_797_610_040_000},
                        "model": {"providerID": "xai", "id": "grok-4.7"},
                        "tokens": {"input": True, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                    },
                ]
                if type == "assistant"
                else []
            ),
        )
        ans_err = room.session(sid, live=True)
        assert ans_err["data"]["tokens"] is None
        assert ans_err["data"]["live_context"]["state"] == "not_known"
        assert ans_err["data"]["live_context"]["tokens"] is None
        assert ans_err["data"]["last_turn_outcome"]["source"] == "opencode_assistant_error"
        assert ans_err["data"]["last_turn_outcome"]["outcome"] == "failed"
        assert ans_err["data"]["last_turn_outcome"]["error"]["message"] == "context_length_exceeded"

        # (d) oc_models() omits exact (providerID, id) -> not_known with exact reason while preserving partial tokens/model/measured_at.
        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda _sid, *, n=20, type=None: (  # noqa: A002
                [_valid_asst("m2", completed_ms=1_797_610_200_000, provider_id="xai", model_id="grok-4.7", inp=1000, cread=2000, cwrite=300)]
                if type == "assistant"
                else []
            ),
        )
        monkeypatch.setattr(oc_client, "oc_models", lambda *, directory: [{"providerID": "other", "id": "grok-4.7", "limit": {"context": 500_000}}])
        ans_miss = room.session(sid, live=True)
        lc_miss = ans_miss["data"]["live_context"]
        assert lc_miss["state"] == "not_known"
        assert lc_miss["tokens"] == 3300
        assert lc_miss["model"] == "xai/grok-4.7"
        assert lc_miss["window"] is None
        assert "omits exact" in lc_miss["reason"]

        # (e) oc_recent_messages transport failure -> not_known on both live_context and last_turn_outcome.
        def boom(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("connection refused")

        monkeypatch.setattr(oc_client, "oc_recent_messages", boom)
        ans_down = room.session(sid, live=True)
        assert ans_down["data"]["tokens"] is None
        assert ans_down["data"]["live_context"]["state"] == "not_known"
        assert "connection refused" in ans_down["data"]["live_context"]["reason"]
        assert ans_down["data"]["last_turn_outcome"]["state"] == "not_known"
        assert "connection refused" in ans_down["data"]["last_turn_outcome"]["reason"]
    finally:
        store.close()


def test_room_session_neon_last_turn_outcome_projects_reply_error_and_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neon Room.session(live=True) projects last_turn_outcome from messages.reply_error (failed, succeeded, None)."""
    store = _make_full_store()
    try:
        monkeypatch.setattr(room_mod, "read_process", lambda *_a: "alive")
        _seed_session(store, "agy-ok", engine="antigravity", role="standing", generation=1, pid=4001, pid_start=1)
        _seed_session(store, "agy-fail", engine="antigravity", role="standing", generation=1, pid=4002, pid_start=2)
        _seed_session(store, "agy-none", engine="antigravity", role="worker", generation=1, pid=4003, pid_start=3)

        m_ok = _seed_message(store, key="k-ok", to="agy-ok", passed_to="agy-ok", generation=1, replied_at=1000.0, reply_error=None)
        _seed_message(store, key="k-old-ok", to="agy-fail", passed_to="agy-fail", generation=1, replied_at=1000.0, reply_error=None)
        m_fail = _seed_message(
            store,
            key="k-new-fail",
            to="agy-fail",
            passed_to="agy-fail",
            generation=1,
            replied_at=1010.0,
            reply_error="prompt_too_long: 498304",
        )

        room = Room.over(store)
        ok_data = room.session("agy-ok", live=True)["data"]
        assert ok_data["live_context"] is None
        assert ok_data["last_turn_outcome"] == {
            "state": "observed",
            "source": "neon_reply",
            "outcome": "succeeded",
            "id": f"M-{m_ok}",
            "at": 1000.0,
            "error": None,
            "reason": None,
        }

        fail_data = room.session("agy-fail", live=True)["data"]
        assert fail_data["last_turn_outcome"] == {
            "state": "observed",
            "source": "neon_reply",
            "outcome": "failed",
            "id": f"M-{m_fail}",
            "at": 1010.0,
            "error": {
                "type": "neon_reply_error",
                "message": "prompt_too_long: 498304",
                "status": None,
                "retry_after_ms": None,
            },
            "reason": None,
        }

        none_data = room.session("agy-none", live=True)["data"]
        assert none_data["last_turn_outcome"] is None
    finally:
        store.close()


# ------------------------------------------------------------------ 3. Self-fork preflight delegation & cache.write parity (§6.3 #3)


def test_self_fork_preflight_delegates_to_room_opencode_live_context_with_cache_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """oc_seat._read_opencode_self_fork_fill_detail delegates to Room.opencode_live_context and includes cache.write (450K / 500K = 90%)."""
    store = _make_full_store()
    try:
        room = Room.over(store)
        sid = "ses_sf_parent"
        delegated: list[tuple[str, str | None]] = []
        orig_method = Room.opencode_live_context

        def spy_live_context(self: Room, session_id: str, *, before: str | None = None) -> dict[str, Any]:
            delegated.append((session_id, before))
            return orig_method(self, session_id, before=before)

        monkeypatch.setattr(Room, "opencode_live_context", spy_live_context)
        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda _sid, *, n=20, type=None: [  # noqa: A002
                _valid_asst("msg_calling", completed_ms=1_797_612_100_000, provider_id="xai", model_id="grok-4.7", inp=1, cread=1, cwrite=1),
                _valid_asst("msg_prev", completed_ms=1_797_612_000_000, provider_id="xai", model_id="grok-4.7", inp=100_000, cread=200_000, cwrite=150_000),
            ],
        )
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "xai", "id": "grok-4.7", "limit": {"context": 500_000}}],
        )

        frac, why, used_tokens, window = oc_seat._read_opencode_self_fork_fill_detail(sid, before="msg_calling", room=room)
        assert delegated == [(sid, "msg_calling")]
        assert why is None
        assert used_tokens == 450_000
        assert window == 500_000
        assert frac == pytest.approx(0.90)

        frac2, why2 = oc_seat.read_opencode_self_fork_fill(sid, before="msg_calling", room=room)
        assert why2 is None
        assert frac2 == pytest.approx(0.90)

        # Also verify oc_seat.cmd_info exposes live_context and last_turn_outcome.
        _seed_session(store, sid, engine="opencode", role="worker")
        monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
        buf = io.StringIO()
        monkeypatch.setattr(sys, "stdout", buf)
        rc = oc_seat.cmd_info(argparse.Namespace(sid=sid, json=True, tail=0), store=store, room=room, live=True)
        assert rc == 0
        info_payload = json.loads(buf.getvalue())
        assert info_payload["live_context"]["state"] == "measured"
        assert info_payload["live_context"]["tokens"] == 3
        assert "last_turn_outcome" in info_payload
    finally:
        store.close()


# ------------------------------------------------------------------ 4. Standing context_target & Exact OpenCode G7 (§6.3 #4)


def test_standing_roles_config_validation_and_birth_context_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """config/standing_roles.toml stamps inbox context_target=0.30, rejects retired target & out-of-range values, and hand_over/recover write CH-F1-1."""
    roles = oc_standing.load_standing_roles()
    assert roles["inbox"].context_target == pytest.approx(0.30)
    assert roles["desk"].context_target is None
    assert roles["allocator"].context_target is None
    assert roles["primary"].context_target is None
    assert "oc.sh inbox_agent queue" in roles["inbox"].instructions
    assert "oc.sh inbox_agent relay" in roles["inbox"].instructions
    assert "oc.sh inbox`" not in roles["inbox"].instructions
    assert "oc.sh inbox relay" not in roles["inbox"].instructions

    base_toml = (WORKTREE_ROOT / "config" / "standing_roles.toml").read_text(encoding="utf-8")
    # Retired `target` key stays refused.
    retired_path = tmp_path / "retired.toml"
    retired_path.write_text(base_toml.replace("context_target = 0.30", "target = 0.30"), encoding="utf-8")
    with pytest.raises(oc_standing.StandingError) as exc_ret:
        oc_standing.load_standing_roles(retired_path)
    assert exc_ret.value.code == "invalid_standing_roles"

    # Invalid context_target values fail closed.
    for bad_val in ("0", "0.0", "-0.1", "1.5", "true", '"0.30"', "nan"):
        bad_path = tmp_path / f"bad_{bad_val.strip('\"')}.toml"
        bad_path.write_text(base_toml.replace("context_target = 0.30", f"context_target = {bad_val}"), encoding="utf-8")
        with pytest.raises(oc_standing.StandingError) as exc_bad:
            oc_standing.load_standing_roles(bad_path)
        assert exc_bad.value.code == "invalid_standing_roles", f"bad context_target={bad_val} was not refused"

    # Verify hand_over and recover forward target=cfg.context_target into real sessions.start (CH-F1-1).
    store = _make_full_store()
    try:
        _seed_session(store, "cc-prim-1", engine="claude", role="manager", seat="role:primary", seat_number=445, holds_seat=1, pid=1001, pid_start=10)
        monkeypatch.setattr(room_mod, "read_process", lambda *_a: "alive")
        monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda _sid, *, n=20, type=None: (  # noqa: A002
                [_valid_asst("m_h", completed_ms=1_797_612_000_000, provider_id="xai", model_id="grok-4.7", inp=100_000, cread=100_000, cwrite=0)]
                if type == "assistant"
                else [{"id": "m_i", "type": "idle", "time": {"created": 1_797_612_001_000}, "outcome": "failed", "error": {"type": "provider.invalid-request", "message": "wall", "status": 400}}]
            ),
        )
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "xai", "id": "grok-4.7", "limit": {"context": 500_000}}],
        )
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "ses_inbox_new_1"})
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))

        prim_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-prim-1",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": _BIND_SECRET,
        }
        catalog = {"models": {"xai/grok-4.7": {"family": "xai", "provider": "xai"}}, "ladders": {}}

        def fake_choose(*_a: Any, **_kw: Any) -> SeatChoice:
            return SeatChoice(agent=None, model="xai/grok-4.7", variant=None, pool=None, pool_read=None, passed_over=(), ladder="inbox_agent", rung="r1")

        res_ho = oc_standing.hand_over(
            "inbox",
            number=117,
            store=store,
            env=prim_env,
            catalog=catalog,
            choose_seat_fn=fake_choose,
            now=_NOW,
        )
        assert res_ho["session"] == "ses_inbox_new_1"
        row_ho = store.read("SELECT context_target FROM sessions WHERE id = ?", ("ses_inbox_new_1",))[0]
        assert row_ho["context_target"] == pytest.approx(0.30)

        # holder() projects live_context and last_turn_outcome on held role.
        held = oc_standing.holder("inbox", store=store, live=True)
        assert held["live_context"]["state"] == "measured"
        assert held["live_context"]["tokens"] == 200_000
        assert held["last_turn_outcome"]["outcome"] == "failed"

        # recover() still treats unclosed OpenCode holder as opencode_holder_unclosed (NEVER auto-replaces on failed turn!).
        _attest_unit(monkeypatch, tmp_path, "oc-standing-recover.service")
        rec_held = oc_standing.recover(role="inbox", store=store, catalog=catalog, choose_seat_fn=fake_choose, now=_NOW + 10)
        assert rec_held["outcomes"][0]["status"] == "held"
        assert rec_held["outcomes"][0]["detail"] == "opencode_holder_unclosed"

        # [ap:40QKKD] rev 5 §2.1/§4.1/§5.4: close_requested_at retired; an act-stopped OpenCode holder still
        # wakes on mail (recover() returns noop/stopped), and only a purged holder is replaced by recover().
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = ?", ("ses_inbox_new_1",))
        rec_stopped = oc_standing.recover(role="inbox", store=store, catalog=catalog, choose_seat_fn=fake_choose, now=_NOW + 20)
        assert rec_stopped["outcomes"][0]["status"] == "noop"
        assert rec_stopped["outcomes"][0]["reason"] == "stopped"

        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, state, members_json) VALUES (?, 'opencode', 'purged', '[]')",
                ("ses_inbox_new_1",),
            )
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "ses_inbox_new_2"})
        rec_ok = oc_standing.recover(role="inbox", store=store, catalog=catalog, choose_seat_fn=fake_choose, now=_NOW + 30)
        assert rec_ok["outcomes"][0]["status"] == "recovered"
        row_rec = store.read("SELECT context_target FROM sessions WHERE id = ?", ("ses_inbox_new_2",))[0]
        assert row_rec["context_target"] == pytest.approx(0.30)
    finally:
        store.close()


def test_opencode_g7_exact_native_window_no_profile_cap_and_preserved_claude_neon_policy() -> None:
    """OpenCode G7 uses fraction = tokens / live_context.window with NO min(window, prof_win) cap; Claude/Neon min cap preserved."""
    # OpenCode GPT-6.2 Sol: static profile window is 872_000, live_context.window is 922_000.
    # 620_000 / 922_000 = 0.67245 (between handoff 0.65 and land_by 0.70 -> WARN, NOT REFUSE!).
    # Under the old min(window, prof_win) bug: 620_000 / 872_000 = 0.7110 >= 0.70 -> WRONG REFUSE!
    oc_row = {
        "id": "ses_sol_worker",
        "engine": "opencode",
        "role": "worker",
        "model": None,
        "context_tokens": None,
        "context_window": None,
        "context_at": None,
        "context_target": None,
        "live_context": {
            "state": "measured",
            "source": "opencode_live",
            "message_id": "msg_1",
            "model": "openai/gpt-6.2-sol",
            "provider_id": "openai",
            "model_id": "gpt-6.2-sol",
            "tokens": 620_000,
            "window": 922_000,
            "window_basis": "limit.input",
            "measured_at": _NOW,
            "reason": None,
        },
    }
    ev = oc_claude.evaluate_context_guard(oc_row)
    assert ev["effective_window"] == 922_000
    assert ev["fraction"] == pytest.approx(620_000 / 922_000)
    assert ev["state"] == "warn"
    assert ev["crossed_line"] == 0.65

    rd = oc_ask.context_reading(session=oc_row)
    assert rd is not None
    assert rd["window"] == 922_000
    assert rd["fraction"] == pytest.approx(620_000 / 922_000)
    assert rd["state"] == "warn"

    # Every seat_roles.toml worker role is recognized in _WORKER_ROLES (land_by = context_target or prof_land_by).
    for role in ("seat", "relay-leg", "relay-auditor", "desk-run", "desk-explain", "desk-grill"):
        assert role in oc_claude._WORKER_ROLES
        r_ev = oc_claude.evaluate_context_guard({**oc_row, "role": role, "context_target": 0.50})
        assert r_ev["handoff"] == 0.65
        assert r_ev["land_by"] == 0.50
        assert r_ev["state"] == "refuse"

    # Standing role with birth context_target=0.30 on Grok (prof handoff=0.90, land_by=0.90): warns at 35%, refuses at 90%.
    standing_row = {
        **oc_row,
        "role": "standing",
        "context_target": 0.30,
        "live_context": {
            "state": "measured",
            "source": "opencode_live",
            "message_id": "msg_s",
            "model": "xai/grok-4.7",
            "provider_id": "xai",
            "model_id": "grok-4.7",
            "tokens": 180_000,
            "window": 500_000,
            "window_basis": "limit.context",
            "measured_at": _NOW,
            "reason": None,
        },
    }
    st_ev = oc_claude.evaluate_context_guard(standing_row)
    assert st_ev["handoff"] == pytest.approx(0.30)
    assert st_ev["land_by"] == pytest.approx(0.90)
    assert st_ev["state"] == "warn"

    # Unmeasured / absent live_context on OpenCode -> honest not_known (never static fallback or zero).
    nk_ev = oc_claude.evaluate_context_guard({**oc_row, "live_context": None})
    assert nk_ev["state"] == "not_known"
    assert nk_ev["effective_window"] is None
    assert "not known" in (nk_ev["reason"] or "")

    # Neon keeps min(recorded, profile window) with the supported 500,000 window, and refuse null
    # means every role crosses its advisory lines with warn only, never refuse.
    neon_base = {
        "engine": "antigravity",
        "model": "antigravity/gemini-4-neon",
        "role": "worker",
        "context_tokens": 475_000,
        "context_window": 1_048_576,
        "context_at": _NOW,
        "context_target": None,
    }
    neon_ev = oc_claude.evaluate_context_guard(neon_base)
    assert neon_ev["effective_window"] == 500_000
    assert neon_ev["profile_window"] == 500_000
    assert neon_ev["profile_name"] == "Gemini 4 Neon"
    assert neon_ev["fraction"] == pytest.approx(0.95)
    assert neon_ev["state"] == "warn"
    assert neon_ev["crossed_line"] == 0.95
    assert neon_ev["reason"] == "land_by_crossed"
    assert neon_ev["refusal_line"] is None
    assert neon_ev["refuse"] is None
    assert neon_ev["handoff"] == 0.9
    assert neon_ev["land_by"] == 0.95

    # Neon worker past 95% (96%) warns only.
    neon_worker_hi = oc_claude.evaluate_context_guard({**neon_base, "context_tokens": 480_000})
    assert neon_worker_hi["state"] == "warn"
    assert neon_worker_hi["crossed_line"] == 0.95
    assert neon_worker_hi["reason"] == "land_by_crossed"
    assert neon_worker_hi["refusal_line"] is None

    # Neon conductor at 91% warns at its 90% handoff line and never refuses.
    neon_cond_handoff = oc_claude.evaluate_context_guard({**neon_base, "role": "conductor", "context_tokens": 455_000})
    assert neon_cond_handoff["state"] == "warn"
    assert neon_cond_handoff["crossed_line"] == 0.9
    assert neon_cond_handoff["reason"] == "handoff_line_crossed"
    assert neon_cond_handoff["handoff"] == 0.9
    assert neon_cond_handoff["land_by"] == 0.95
    assert neon_cond_handoff["refusal_line"] is None

    # Neon conductor past 95%: null refuse keeps the 95% strong-landing line visible and warns only.
    neon_cond_hi = oc_claude.evaluate_context_guard({**neon_base, "role": "conductor", "context_tokens": 475_000})
    assert neon_cond_hi["state"] == "warn"
    assert neon_cond_hi["crossed_line"] == 0.95
    assert neon_cond_hi["reason"] == "land_by_crossed"
    assert neon_cond_hi["refusal_line"] is None

    # Neon worker with stamped target 0.6 at 70%: warn only, never refuse.
    neon_worker_tgt = oc_claude.evaluate_context_guard({**neon_base, "context_target": 0.6, "context_tokens": 350_000})
    assert neon_worker_tgt["fraction"] == pytest.approx(0.7)
    assert neon_worker_tgt["state"] == "warn"
    assert neon_worker_tgt["crossed_line"] == 0.6
    assert neon_worker_tgt["reason"] == "land_by_crossed"
    assert neon_worker_tgt["refusal_line"] is None

    # Neon conductor with stamped target 0.8 at 85%: warn at the target, reading land_by stays 0.95.
    neon_cond_tgt = oc_claude.evaluate_context_guard(
        {**neon_base, "role": "conductor", "context_target": 0.8, "context_tokens": 425_000}
    )
    assert neon_cond_tgt["fraction"] == pytest.approx(0.85)
    assert neon_cond_tgt["state"] == "warn"
    assert neon_cond_tgt["crossed_line"] == 0.8
    assert neon_cond_tgt["reason"] == "handoff_line_crossed"
    assert neon_cond_tgt["handoff"] == 0.8
    assert neon_cond_tgt["land_by"] == 0.95
    assert neon_cond_tgt["refusal_line"] is None

    # Numeric-refuse rows do not move: Claude conductor ok at 66% and refuses at 70%;
    # a stamped target still lowers a worker line and raises another role's line.
    claude_cond_66 = oc_claude.evaluate_context_guard(
        {
            "engine": "claude",
            "model": "claude-sonnet-5-5",
            "role": "conductor",
            "context_tokens": 660_000,
            "context_window": 1_000_000,
            "context_at": _NOW,
            "context_target": None,
        }
    )
    assert claude_cond_66["state"] == "ok"
    assert claude_cond_66["refusal_line"] == 0.7
    assert claude_cond_66["refuse"] == 0.65

    claude_cond_70 = oc_claude.evaluate_context_guard(
        {
            "engine": "claude",
            "model": "claude-sonnet-5-5",
            "role": "conductor",
            "context_tokens": 700_000,
            "context_window": 1_000_000,
            "context_at": _NOW,
            "context_target": None,
        }
    )
    assert claude_cond_70["state"] == "refuse"
    assert claude_cond_70["crossed_line"] == 0.7
    assert claude_cond_70["refusal_line"] == 0.7
    assert claude_cond_70["reason"] == "context_target_crossed"

    claude_worker_tgt = oc_claude.evaluate_context_guard(
        {
            "engine": "claude",
            "model": "claude-sonnet-5-5",
            "role": "worker",
            "context_tokens": 550_000,
            "context_window": 1_000_000,
            "context_at": _NOW,
            "context_target": 0.5,
        }
    )
    assert claude_worker_tgt["state"] == "refuse"
    assert claude_worker_tgt["crossed_line"] == 0.5
    assert claude_worker_tgt["refusal_line"] == 0.5

    claude_mgr_tgt = oc_claude.evaluate_context_guard(
        {
            "engine": "claude",
            "model": "claude-sonnet-5-5",
            "role": "manager",
            "context_tokens": 660_000,
            "context_window": 1_000_000,
            "context_at": _NOW,
            "context_target": 0.6,
        }
    )
    assert claude_mgr_tgt["state"] == "refuse"
    assert claude_mgr_tgt["crossed_line"] == 0.65
    assert claude_mgr_tgt["refusal_line"] == 0.65
    assert claude_mgr_tgt["handoff"] == 0.6


def test_all_six_direct_opencode_routes_in_ask_and_steer_upgrade_via_live_room_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """All 6 direct OpenCode routes (oc_ask: bare sid + socket; oc_steer: --sid, --manager NNN, NNN-x, <sid>) upgrade via Room.session(to, live=True)."""
    store = _make_full_store()
    try:
        # Caller: live Claude primary-adjacent session.
        _seed_session(store, "cc-caller", engine="claude", role="worker", socket="[ap:CALL01]", pid=2001, pid_start=1)
        caller_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-caller",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": _BIND_SECRET,
        }
        # OpenCode targets for all 6 routes:
        # 1) Bare sid & --sid & --manager <sid>
        _seed_session(store, "ses_direct_w", engine="opencode", role="worker", socket="[ap:SOCW01]")
        # 2) Primary OpenCode Manager #450 (--manager 450)
        _seed_session(store, "ses_mgr_450", engine="opencode", role="manager", seat="role:primary", seat_number=450, holds_seat=1, socket="[ap:SOCM01]")
        # 3) OpenCode manager_sub 450-a (--manager 450-a)
        _seed_session(store, "ses_sub_450a", engine="opencode", role="manager_sub", parent="ses_mgr_450", label="450-a", socket="[ap:SOCS01]")

        monkeypatch.setattr(room_mod, "read_process", lambda *_a: "alive")
        monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())

        # Live OpenCode reading: 650,000 / 922,000 = 70.5% >= 70% refusal line on openai/gpt-6.2-sol -> MUST REFUSE without --force-context!
        live_tokens = {"inp": 650_000, "fail": False}

        def fake_recent(_sid: str, *, n: int = 20, type: str | None = None) -> list[dict[str, Any]]:  # noqa: A002
            if live_tokens["fail"]:
                raise RuntimeError("opencode down")
            if type == "assistant":
                return [_valid_asst("m_hi", completed_ms=1_797_612_000_000, provider_id="openai", model_id="gpt-6.2-sol", inp=live_tokens["inp"], cread=0, cwrite=0)]
            return []

        monkeypatch.setattr(oc_client, "oc_recent_messages", fake_recent)
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "openai", "id": "gpt-6.2-sol", "limit": {"context": 1_000_000, "input": 922_000}}],
        )

        qfile = tmp_path / "q.txt"
        qfile.write_text("Status check?", encoding="utf-8")

        def ask_ns(target: str, *, force_context: bool = False) -> argparse.Namespace:
            return argparse.Namespace(
                target=target,
                manager=None,
                file=str(qfile),
                wait=False,
                wait_on=None,
                max=10,
                key=None,
                queue=False,
                socket=None,
                no_record=True,
                force_context=force_context,
            )

        # Route 1 & 2: oc_ask bare sid and socket [ap:SOCW01].
        for target in ("ses_direct_w", "[ap:SOCW01]"):
            with pytest.raises(oc_ask.Refused) as exc:
                oc_ask.ask(ask_ns(target), store=store, env=caller_env, out=lambda _m: None)
            assert "context_past_land_by" in str(exc.value)
            assert "922,000" in str(exc.value)
            assert "past its refusal line (70%)" in str(exc.value)
            assert "land-by" not in str(exc.value)
            # --force-context overrides cleanly.
            rc_force = oc_ask.ask(ask_ns(target, force_context=True), store=store, env=caller_env, out=lambda _m: None)
            assert rc_force == 0

        # Routes 3, 4, 5, 6: oc_steer --sid, --manager 450, --manager 450-a, --manager ses_direct_w.
        def steer_argv(route_args: list[str], *, force_context: bool = False, extra: list[str] | None = None) -> list[str]:
            argv = [*route_args, "--file", str(qfile), "--dry-run"]
            if force_context:
                argv.append("--force-context")
            if extra:
                argv.extend(extra)
            return argv

        for route_args, extra in (
            (["--sid", "ses_direct_w"], ["--writes"]),
            (["--manager", "450"], ["--asks"]),
            (["--manager", "450-a"], ["--asks"]),
            (["--manager", "ses_direct_w"], ["--writes"]),
        ):
            capsys.readouterr()
            ns_ref = oc_steer.build_parser().parse_args(steer_argv(route_args, extra=extra))
            rc = oc_steer.run(ns_ref, store=store, env=caller_env)
            captured = capsys.readouterr()
            assert rc == oc_steer.EXIT_ATTENTION, f"route {route_args} did not refuse past its refusal line: err={captured.err}"
            assert "context_past_land_by" in captured.err and "922,000" in captured.err, captured.err
            assert "past its refusal line (70%)" in captured.err and "land-by" not in captured.err, captured.err

            # --force-context passes cleanly.
            ns_ok = oc_steer.build_parser().parse_args(steer_argv(route_args, force_context=True, extra=extra))
            rc_ok = oc_steer.run(ns_ok, store=store, env=caller_env)
            capsys.readouterr()
            assert rc_ok == 0

        # Honest not_known when live OpenCode read fails -> never refuses, sends anyway.
        live_tokens["fail"] = True
        msgs_out: list[str] = []
        rc_nk = oc_ask.ask(ask_ns("ses_direct_w"), store=store, env=caller_env, out=msgs_out.append)
        assert rc_nk == 0
        assert any("not known" in m and "opencode down" in m for m in msgs_out), msgs_out
    finally:
        store.close()


# ------------------------------------------------------------------ 5. Turn-gated last_turn_outcome & idle_since ([ap:3DT500] rev 2)


def test_room_session_opencode_running_and_not_known_gate_outcome_and_idle_since(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenCode UP-04 gating ([ap:3DT500] rev 2):
    - turn=='running' -> last_turn_outcome is None, idle_since is None, live_context measured, type='idle' not called.
    - turn=='not known' -> idle_since is None, last_turn_outcome['state']=='not_known', type='idle' not called, preserves asst_err.
    - turn=='idle' -> newest SessionMessage.Idle and idle_since preserved unchanged."""
    store = _make_full_store()
    try:
        sid = "ses_3dt500_oc"
        _seed_session(store, sid, engine="opencode", role="worker")
        asst_msgs = [
            _valid_asst(
                "msg_run_step",
                completed_ms=1_797_904_500_000,
                provider_id="xai",
                model_id="grok-4.7",
                inp=5_000,
                cread=100_000,
                cwrite=500,
            )
        ]
        old_failed_idle = [
            {
                "id": "msg_old_idle_fail",
                "type": "idle",
                "time": {"created": 1_797_900_000_000},
                "outcome": "failed",
                "error": {"type": "provider.timeout", "message": "75 minutes ago", "status": 504},
            }
        ]
        recent_calls: list[tuple[str, int, str | None]] = []
        fail_asst = {"on": False}

        def fake_recent(session_id: str, *, n: int = 20, type: str | None = None) -> list[dict[str, Any]]:  # noqa: A002
            recent_calls.append((session_id, n, type))
            if type == "assistant":
                if fail_asst["on"]:
                    raise RuntimeError("assistant read down")
                return list(asst_msgs[:n])
            if type == "idle":
                return list(old_failed_idle[:n])
            raise AssertionError(f"unexpected type={type!r}")

        monkeypatch.setattr(oc_client, "oc_recent_messages", fake_recent)
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "xai", "id": "grok-4.7", "limit": {"context": 500_000}}],
        )
        room = Room.over(store)

        # (1) turn == 'running': suppresses stale idle(failed) & idle_since, skips type='idle', preserves live_context & tokens.
        monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: {sid})
        recent_calls.clear()
        run_data = room.session(sid, live=True)["data"]
        assert run_data["turn"] == "running"
        assert run_data["last_turn_outcome"] is None
        assert run_data["idle_since"] is None
        assert run_data["live_context"]["state"] == "measured"
        assert run_data["live_context"]["tokens"] == 105_500
        assert run_data["tokens"] is not None
        assert recent_calls == [(sid, 10, "assistant")], f"type='idle' must not be requested while running: {recent_calls}"

        # (2) turn == 'not known' (UP-04 unavailable): idle_since is None, last_turn_outcome is not_known, skips type='idle'.
        monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: None)
        recent_calls.clear()
        nk_data = room.session(sid, live=True)["data"]
        assert nk_data["turn"] == "not known"
        assert nk_data["idle_since"] is None
        assert nk_data["live_context"]["state"] == "measured"
        assert nk_data["last_turn_outcome"]["state"] == "not_known"
        assert nk_data["last_turn_outcome"]["source"] == "opencode_live"
        assert nk_data["last_turn_outcome"]["outcome"] is None
        assert recent_calls == [(sid, 10, "assistant")]

        # (2b) turn == 'not known' AND oc_recent_messages(type='assistant') fails -> preserves asst_err in reason.
        fail_asst["on"] = True
        recent_calls.clear()
        nk_err_data = room.session(sid, live=True)["data"]
        assert nk_err_data["turn"] == "not known"
        assert nk_err_data["idle_since"] is None
        assert nk_err_data["last_turn_outcome"]["state"] == "not_known"
        assert "assistant read down" in (nk_err_data["last_turn_outcome"]["reason"] or "")
        assert recent_calls == [(sid, 10, "assistant")]
        fail_asst["on"] = False

        # (3) turn == 'idle': preserves newest SessionMessage.Idle and idle_since unchanged.
        monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
        recent_calls.clear()
        idle_data = room.session(sid, live=True)["data"]
        assert idle_data["turn"] == "idle"
        assert idle_data["idle_since"] == 1_797_904_500.0
        assert idle_data["last_turn_outcome"]["state"] == "observed"
        assert idle_data["last_turn_outcome"]["outcome"] == "failed"
        assert idle_data["last_turn_outcome"]["id"] == "msg_old_idle_fail"
        assert recent_calls == [(sid, 10, "assistant"), (sid, 1, "idle")]
    finally:
        store.close()


def test_room_session_neon_turn_gates_last_turn_outcome_across_prompt_open_not_known_and_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neon Room._neon_turn gating ([ap:3DT500] rev 2):
    - prompt open -> last_turn_outcome is None
    - alive + uncertain passing/not known -> last_turn_outcome['state'] == 'not_known' (source='neon_live')
    - no prompt open -> preserves newest reply_error outcome
    - stopped/gone without open passed -> preserves post-crash reply_error outcome
    - stopped/gone with open passed -> last_turn_outcome is None."""
    store = _make_full_store()
    try:
        proc_map = {"agy-open": "alive", "agy-unc": "alive", "agy-idle": "alive", "agy-dead-clean": "gone", "agy-dead-open": "gone"}
        monkeypatch.setattr(room_mod, "read_process", lambda pid, _start, _boot: proc_map[pid])
        for name, fake_pid in (("agy-open", "agy-open"), ("agy-unc", "agy-unc"), ("agy-idle", "agy-idle"), ("agy-dead-clean", "agy-dead-clean"), ("agy-dead-open", "agy-dead-open")):
            _seed_session(store, name, engine="antigravity", role="worker", generation=1, pid=fake_pid, pid_start=1)  # type: ignore[arg-type]

        # Seed prior failed reply on all 5.
        for name in proc_map:
            _seed_message(
                store,
                key=f"k-fail-{name}",
                to=name,
                passed_to=name,
                generation=1,
                state="passed",
                replied_at=1000.0,
                reply_error="prior turn failed",
            )
        # Open passed prompt on agy-open and agy-dead-open.
        _seed_message(store, key="k-open-1", to="agy-open", passed_to="agy-open", generation=1, state="passed", replied_at=None)
        _seed_message(store, key="k-open-2", to="agy-dead-open", passed_to="agy-dead-open", generation=1, state="passed", replied_at=None)
        # Uncertain not known prompt on agy-unc.
        _seed_message(store, key="k-unc-1", to="agy-unc", passed_to="agy-unc", generation=1, state="not known", replied_at=None)

        room = Room.over(store)

        d_open = room.session("agy-open", live=True)["data"]
        assert d_open["turn"] == "prompt open"
        assert d_open["last_turn_outcome"] is None

        d_unc = room.session("agy-unc", live=True)["data"]
        assert d_unc["turn"] == "not known"
        assert d_unc["last_turn_outcome"]["state"] == "not_known"
        assert d_unc["last_turn_outcome"]["source"] == "neon_live"
        assert d_unc["last_turn_outcome"]["outcome"] is None

        d_idle = room.session("agy-idle", live=True)["data"]
        assert d_idle["turn"] == "no prompt open"
        assert d_idle["last_turn_outcome"]["state"] == "observed"
        assert d_idle["last_turn_outcome"]["outcome"] == "failed"

        d_dead_clean = room.session("agy-dead-clean", live=True)["data"]
        assert d_dead_clean["turn"] == "not known"
        assert d_dead_clean["last_turn_outcome"]["state"] == "observed"
        assert d_dead_clean["last_turn_outcome"]["outcome"] == "failed"

        d_dead_open = room.session("agy-dead-open", live=True)["data"]
        assert d_dead_open["turn"] == "not known"
        assert d_dead_open["last_turn_outcome"] is None
    finally:
        store.close()
