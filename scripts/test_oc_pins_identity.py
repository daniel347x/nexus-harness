"""Unit 7 checkpoint 7e tests for U7-P13 oc_pins (Room.marks reads + I-3 writes).

Test fixture note (temporary until Unit 8 lands its MarkStore port):
`scripts/engine/mark/store.py` (Unit 8, outside Unit 7's write grant) still calls
`require_migrated()` and `tx.event(...)`, whereas Unit 2's `engine/store.py::Tx`
already removed `.event()`. The write-path test fixture therefore calls
`MarkStore.admit_fresh()` on its `tmp_path` store and monkeypatches `Tx.event` to
a no-op strictly inside the test; production `scripts/oc_pins.py` contains ZERO
migration-gate calls or shims.
"""
from __future__ import annotations

import hashlib
import inspect
import os
from pathlib import Path
from typing import Any

import pytest

from engine.identity import INIT_CGROUP_NS, IdentityRefused
from engine.mark import MarkStore
from engine.mark import schema as mark_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused
from engine.state import schema as state_schema
from engine.store import Store, Tx
import oc_pins as P


CLAUDE_SID = "cc-11111111-2222-3333-4444-555555555555"
OPENCODE_SID = "ses_abc12345"
AGY_SID = "agy-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    purge_schema.ensure(store)
    return store


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str,
    seat: str | None = None,
    binding_secret: str | None = None,
    generation: int | None = None,
) -> dict[str, str]:
    binding_sha = (
        hashlib.sha256(binding_secret.encode("utf-8")).hexdigest()
        if binding_secret is not None
        else None
    )
    holds = 1 if seat is not None else 0
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, ?, NULL, NULL, NULL, 'primary',
                'm', NULL, NULL, NULL,
                ?, ?, ?, ?, ?,
                NULL, NULL, ?, ?, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (
                sid,
                engine,
                generation,
                100 if generation is not None else None,
                200 if generation is not None else None,
                "boot-1" if generation is not None else None,
                binding_sha,
                seat,
                1 if seat is not None else None,
                holds,
            ),
        )
    if engine == "claude" and binding_secret is not None and generation is not None:
        return {
            "CC_CONTEXT_EXECUTION_ID": sid,
            "CC_CONTEXT_GENERATION": str(generation),
            "CC_CONTEXT_BINDING": binding_secret,
        }
    return {}


class _PagedFakeRoom:
    """Fake Room proving SessionPins reads strictly via paginated Room.marks + Room.session."""

    def __init__(
        self,
        *,
        star_pages: list[list[dict[str, Any]]],
        keep_pages: list[list[dict[str, Any]]],
        sessions: dict[str, dict[str, Any]],
        fail_marks: bool = False,
    ) -> None:
        self.star_pages = star_pages
        self.keep_pages = keep_pages
        self.sessions = sessions
        self.fail_marks = fail_marks
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def marks(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("marks", dict(kwargs)))
        if self.fail_marks:
            return {"ok": False, "code": "unknown_coverage", "error": "mark_marks missing"}
        pages = self.star_pages if kwargs.get("kind") == "star" else self.keep_pages
        subject = kwargs.get("subject")
        prefix = kwargs.get("subject_prefix")
        if subject is not None:
            flat = [row for page in pages for row in page if row["subject"] == subject]
            return {"ok": True, "items": flat, "has_more": False, "next_cursor": None}
        matching = [
            row for page in pages for row in page
            if prefix is None or row["subject"].startswith(prefix)
        ]
        idx = int(kwargs["cursor"]) if kwargs.get("cursor") is not None else 0
        page = matching[idx:idx + 1]
        has_more = idx + 1 < len(matching)
        return {
            "ok": True,
            "items": page,
            "has_more": has_more,
            "next_cursor": str(idx + 1) if has_more else None,
        }

    def session(self, sid: str, *, live: bool = False) -> dict[str, Any]:
        self.calls.append(("session", {"sid": sid, "live": live}))
        if sid not in self.sessions:
            return {"ok": False, "code": "not_found", "error": f"missing {sid}"}
        return {"ok": True, "data": dict(self.sessions[sid])}


def test_reads_go_through_room_marks_only() -> None:
    fake_room = _PagedFakeRoom(
        star_pages=[
            [
                {"subject": "program:[ap:PROG01]", "kind": "star", "set_at": 1000.0},
                {"subject": f"session:{OPENCODE_SID}", "kind": "star", "set_at": 1100.0},
            ],
            [
                {"subject": f"session:{CLAUDE_SID}", "kind": "star", "set_at": 1200.0},
                {"subject": f"turn:{OPENCODE_SID}@msg1", "kind": "star", "set_at": 1300.0},
            ],
        ],
        keep_pages=[
            [{"subject": "program:[ap:PROG01]", "kind": "keep", "set_at": 1050.0}],
        ],
        sessions={
            OPENCODE_SID: {"id": OPENCODE_SID, "engine": "opencode"},
            # CLAUDE_SID intentionally unrowed: must NOT infer 'claude' from cc- prefix!
        },
    )

    pins = P.SessionPins(room=fake_room)
    entries = pins.all()

    assert entries == {
        "program:PROG01": {"pinned_at": 1000.0, "mark": "keep"},
        f"session:opencode:{OPENCODE_SID}": {"pinned_at": 1100.0},
        f"session:{CLAUDE_SID}": {"pinned_at": 1200.0},
    }
    assert any(name == "marks" and kw.get("cursor") == "1" for name, kw in fake_room.calls)
    assert ("session", {"sid": OPENCODE_SID, "live": False}) in fake_room.calls
    assert ("session", {"sid": CLAUDE_SID, "live": False}) in fake_room.calls

    assert pins.get("program:PROG01") == {"pinned_at": 1000.0, "mark": "keep"}
    assert pins.get("program:[ap:PROG01]") == {"pinned_at": 1000.0, "mark": "keep"}
    assert pins.get(f"session:{CLAUDE_SID}") == {"pinned_at": 1200.0}
    assert pins.get("program:ABSENT") is None

    # Unreadable Room fails closed (never returns {} or None).
    broken = P.SessionPins(
        room=_PagedFakeRoom(star_pages=[], keep_pages=[], sessions={}, fail_marks=True)
    )
    with pytest.raises(P.PinsReadError, match="unknown_coverage"):
        broken.all()
    with pytest.raises(P.PinsReadError, match="unknown_coverage"):
        broken.get("program:PROG01")


def test_writes_require_i3_actor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Temporary test-only shim until Unit 8 removes legacy Tx.event calls from engine/mark/store.py.
    monkeypatch.setattr(Tx, "event", lambda self, *a, **kw: None, raising=False)

    store = _open_store(tmp_path)
    try:
        env = _seed_session(store, CLAUDE_SID, engine="claude", binding_secret="tok-1", generation=1)
        _seed_session(store, OPENCODE_SID, engine="opencode")
        pins = P.SessionPins(store=store, clock=lambda: 2000.0)

        # Unattested calls refuse before touching mark_marks.
        with pytest.raises(IdentityRefused) as err_no_id:
            pins.set("program:PROG01", True, environ={})
        assert err_no_id.value.code == "no_identity"

        with pytest.raises(StateRefused) as err_bad_secret:
            pins.mark("program:PROG01", "keep", environ={**env, "CC_CONTEXT_BINDING": "wrong"})
        assert err_bad_secret.value.code == "binding_mismatch"

        with pytest.raises(IdentityRefused):
            pins.apply_batch([("program:PROG01", lambda ms: ms.set_mark("program:[ap:PROG01]", "star"))], environ={})
        with pytest.raises(IdentityRefused):
            pins.remove_many(["program:PROG01"], environ={})
        with pytest.raises(IdentityRefused):
            pins.restore({"program:PROG01": {"pinned_at": 1500.0}}, environ={})

        assert pins.all() == {}

        # Attested session caller succeeds across set, mark, apply_batch, remove_many, and restore.
        assert pins.set("program:PROG01", True, environ=env) is True
        assert pins.mark("program:PROG01", "keep", environ=env) is True
        assert pins.get("program:PROG01") == {"pinned_at": 2000.0, "mark": "keep"}

        batch_res = pins.apply_batch(
            [(f"session:opencode:{OPENCODE_SID}", pins._set_change(f"session:opencode:{OPENCODE_SID}", True))],
            environ=env,
        )
        assert batch_res["published"] is True
        assert batch_res["actor"] == CLAUDE_SID
        assert f"session:opencode:{OPENCODE_SID}" in batch_res["entries"]
        assert batch_res["revision"] is not None

        removed = pins.remove_many(["program:PROG01"], environ=env)
        assert removed == {"program:PROG01": {"pinned_at": 2000.0, "mark": "keep"}}
        assert pins.get("program:PROG01") is None

        restored = pins.restore({"program:PROG01": {"pinned_at": 1700.0, "mark": "keep"}}, environ=env)
        assert restored == {"program:PROG01": {"pinned_at": 1700.0, "mark": "keep"}}
        assert pins.get("program:PROG01") == {"pinned_at": 1700.0, "mark": "keep"}

        # Attested app:* unit succeeds, while a job:* unit is refused.
        ns_link = tmp_path / "ns_cgroup"
        os.symlink(INIT_CGROUP_NS, ns_link)
        cg_app = tmp_path / "cg_app"
        cg_app.write_text("0::/system.slice/oc-manager-app.service\n", encoding="utf-8")
        cg_job = tmp_path / "cg_job"
        cg_job.write_text("0::/system.slice/oc-archive-daily.service\n", encoding="utf-8")
        cfg = tmp_path / "field_ownership.toml"
        cfg.write_text(
            '[[non_session_actors]]\n'
            'id = "app:oc-manager-app"\n'
            'kind = "app"\n'
            'unit = "oc-manager-app.service"\n'
            'acts = ["mark.write"]\n'
            '\n'
            '[[non_session_actors]]\n'
            'id = "job:oc-archive-daily"\n'
            'kind = "job"\n'
            'unit = "oc-archive-daily.service"\n'
            'acts = ["archive.daily"]\n',
            encoding="utf-8",
        )

        assert pins.set(
            "program:APP001",
            True,
            environ={},
            attested_actor=True,
            cgroup_file=cg_app,
            ns_link=ns_link,
            config_path=cfg,
        ) is True
        assert pins.get("program:APP001") == {"pinned_at": 2000.0}

        with pytest.raises(IdentityRefused) as err_job:
            pins.set(
                "program:JOB001",
                True,
                environ={},
                attested_actor=True,
                cgroup_file=cg_job,
                ns_link=ns_link,
                config_path=cfg,
            )
        assert err_job.value.code == "not_attested"
        assert pins.get("program:JOB001") is None
    finally:
        store.close()


def test_no_migration_gate_retained_or_json_paths() -> None:
    for removed in ("retained", "snapshot", "standing", "last_event_id", "_entry", "_entries"):
        assert not hasattr(P.SessionPins, removed), f"SessionPins must not retain {removed}"
    assert not hasattr(P, "star_new_program")

    sig = inspect.signature(P.SessionPins.__init__)
    assert "path" not in sig.parameters
    assert "lock_path" not in sig.parameters
    with pytest.raises(TypeError):
        P.SessionPins("/tmp/legacy.json")  # type: ignore[misc]
    with pytest.raises(TypeError):
        P.SessionPins(lock_path="/tmp/legacy.lock")  # type: ignore[call-arg]

    source = Path(P.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "Store.reader",
        "is_migrated(",
        "admit_fresh(",
        "MARK_STORAGE",
        "mark_path",
        "mark_lock",
        "backend_of(",
        "backend_of_sid",
        "last_tx_event_id",
        "star_new_program",
    ):
        assert forbidden not in source, f"forbidden token {forbidden!r} found in oc_pins.py"
