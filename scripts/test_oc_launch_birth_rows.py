"""Unit 2 checkpoint 2e tests for program birth, --seeded, --resume, zero swallowed failures, and Desk D-648 pt 2.

Private temporary / in-memory SQLite stores only; zero live-store touches.

Honestly pending integration legs (recorded, never stubbed green):
- Live `Store.write` post-COMMIT `state.wake` inotify wakeup via `Room.open_state_watch()` (owned by `2c-hooks`).
- Live Claude/Neon host `start_session` IPC (owned by Unit 3 `U3-P1`).
- Live `Allocator.create_queue_entry` / `release_on_resume` inside `("alloc", "state")` (owned by Unit 6 `U6-P8` / F3 R12).
"""
from __future__ import annotations

import os
import threading
from typing import Any

import pytest

import oc_backend
import oc_client
import oc_launch
from engine.room import Room
from engine.state import programs, schema
from engine.store import StaleBuildError, Store, WriteRefused


_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "openai/gpt-6.1-sol": {"family": "openai"},
        "deepseek/deepseek-4.1": {"family": "deepseek"},
        "antigravity/gemini-4-neon": {"family": "gemini"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
}


class _PipeWatch:
    """Selectable OS pipe watch matching CH-F3-1's fileno/drain/close interface (zero timer, zero sleep)."""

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
    """Thin delegate over a real core Room adding an OS-pipe-backed open_state_watch() for unit tests."""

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
        tx.execute(
            """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, seat, seat_number, holds_seat, covered_seq, started_at)
               VALUES ('ses_alloc', 'opencode', 'allocator', 'freestanding', 0, 'role:allocator', 1, 1, 0, 100.0)"""
        )
    return store, Room.over(store)


def test_birth_writes_programs_row(monkeypatch):
    """Birth commits programs.birth first, then sessions.seat(case 3, seat_number=1, first_input=M1)."""
    store, room = _setup_store()
    try:
        backend_calls: list[Any] = []
        orig_backend_for = oc_backend.backend_for

        def spy_backend_for(spec, **kw):
            backend_calls.append(spec)
            return orig_backend_for(spec, **kw)

        created_n = 0

        def fake_create(**kw):
            nonlocal created_n
            created_n += 1
            return (200, {"id": f"ses_cond_{created_n}"})

        monkeypatch.setattr(oc_backend, "backend_for", spy_backend_for)
        monkeypatch.setattr(oc_client, "oc_create_session", fake_create)

        # 1. Manager birth with --exclusions no-chinese stores literal ["rule:no_chinese"] unexpanded.
        mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr"}
        res = oc_launch.birth_program(
            program="[ap:BRTH01]",
            kind="full",
            exclusions="no-chinese",
            model="openai/gpt-6.1-sol",
            variant="high",
            title="Alpha Program",
            skyview="[ap:SKY001]",
            brief_ap="[ap:BRF001]",
            project_map="[ap:MAP001]",
            no_wait=True,
            store=store,
            room=room,
            catalog=_CATALOG,
            env=mgr_env,
            now=200.0,
        )
        assert len(backend_calls) == 1
        assert res["program"] == "[ap:BRTH01]"
        assert res["kind"] == "full"
        assert res["seat_number"] == 1
        assert res["session"] == "ses_cond_1"

        prog = room.program("[ap:BRTH01]", live=False)["data"]
        assert prog["kind"] == "full"
        assert prog["title"] == "Alpha Program"
        assert prog["started_by"] == "ses_mgr"
        assert prog["lifecycle"] == "open"
        # Literal rule:no_chinese stored, NEVER expanded at birth.
        assert prog["excluded_families"] == ["rule:no_chinese"]
        assert prog["skyview"] == "[ap:SKY001]"
        assert prog["brief"] == "[ap:BRF001]"
        assert prog["project_map"] == "[ap:MAP001]"

        seat = room.seat("program:[ap:BRTH01]")["data"]
        assert seat["status"] == "held"
        assert seat["holder"] == "ses_cond_1"
        assert seat["seat_number"] == 1
        assert seat["seat_input"] == res["message_id"]

        m1 = room.message(res["message_id"])["data"]
        assert m1["to"] == "ses_cond_1"
        assert m1["state"] == "waiting"
        assert "Registry session number 001" in m1["body"]

        # 2. Queued-program birth admits any I-3-attested caller including role:allocator (U6-P16)
        #    and commits optional queue_act inside birth_write_modules(queue=True) in the same transaction.
        alloc_env = {"OPENCODE_SESSION_ID": "ses_alloc"}
        queue_tx_modules: list[frozenset[str]] = []
        res_alloc = oc_launch.birth_program(
            program="[ap:BRTH02]",
            kind="quick",
            exclusions="none",
            model="openai/gpt-6.1-sol",
            variant="high",
            job="[ap:JOB002]",
            no_wait=True,
            queue_act=lambda tx: queue_tx_modules.append(tx.modules),
            store=store,
            room=room,
            catalog=_CATALOG,
            env=alloc_env,
            now=210.0,
        )
        assert len(queue_tx_modules) == 1 and "alloc" in queue_tx_modules[0]
        prog2 = room.program("[ap:BRTH02]", live=False)["data"]
        assert prog2["kind"] == "quick"
        assert prog2["started_by"] == "ses_alloc"
        assert prog2["excluded_families"] == []
        m1_q = room.message(res_alloc["message_id"])["data"]
        assert "[ap:JOB002]" in m1_q["body"]

        # 3. Missing --exclusions refuses loudly before any native create.
        with pytest.raises(oc_backend.SeatError) as exc_ex:
            oc_launch.birth_program(
                program="[ap:BRTH03]",
                kind="full",
                exclusions=None,
                model="openai/gpt-6.1-sol",
                variant="high",
                no_wait=True,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert exc_ex.value.code == "exclusions_required"
        assert created_n == 2

        # 4. Protected birth refuses excluded model via Core X11 before any native create.
        with pytest.raises(oc_backend.SeatError) as exc_x11:
            oc_launch.birth_program(
                program="[ap:BRTH04]",
                kind="full",
                exclusions="no-chinese",
                model="deepseek/deepseek-4.1",
                variant="high",
                no_wait=True,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert exc_x11.value.code == "not_proved"
        assert created_n == 2
    finally:
        store.close()


def test_seeded_needs_the_row(monkeypatch):
    """--seeded writes NO kind and refuses absent program row or null kind before any native effect."""
    store, room = _setup_store()
    try:
        created = 0

        def fake_create(**kw):
            nonlocal created
            created += 1
            return (200, {"id": f"ses_seed_{created}"})

        monkeypatch.setattr(oc_client, "oc_create_session", fake_create)
        mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr"}

        # Absent program row -> refused `no_program` before any native create.
        with pytest.raises(oc_backend.SeatError) as exc_abs:
            oc_launch.launch_seeded(
                program="[ap:NOPE01]",
                kind="quick",
                model="openai/gpt-6.1-sol",
                variant="high",
                no_wait=True,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert exc_abs.value.code == "no_program"
        assert created == 0

        # Existing program with NULL kind -> refused `not_recorded` naming declaring act.
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, lifecycle, excluded_families) VALUES ('[ap:NULLK1]', NULL, 'open', '[]')"
            )
        with pytest.raises(oc_backend.SeatError) as exc_null:
            oc_launch.launch_seeded(
                program="[ap:NULLK1]",
                kind="quick",
                model="openai/gpt-6.1-sol",
                variant="high",
                no_wait=True,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert exc_null.value.code == "not_recorded"
        assert "program-meta set" in str(exc_null.value)
        assert created == 0

        # Pre-born quick row -> admitted on matching --quick, seats case 3, leaves kind unchanged.
        oc_launch.seed_program_birth(
            "[ap:SEED01]",
            kind="quick",
            excluded_families="none",
            title="Seeded Quick",
            store=store,
            env=mgr_env,
            now=220.0,
        )
        res = oc_launch.launch_seeded(
            program="[ap:SEED01]",
            kind="quick",
            job="[ap:JOB901]",
            model="openai/gpt-6.1-sol",
            variant="high",
            no_wait=True,
            store=store,
            room=room,
            catalog=_CATALOG,
            env=mgr_env,
            now=221.0,
        )
        assert created == 1
        assert res["kind"] == "quick"
        assert res["seat_number"] == 1
        assert room.seat("program:[ap:SEED01]")["data"]["holder"] == "ses_seed_1"
        assert "[ap:JOB901]" in room.message(res["message_id"])["data"]["body"]
    finally:
        store.close()


def test_resume_refuses_sealed_and_not_recorded(monkeypatch):
    """--resume requires --model + --variant, refuses sealed/null lifecycle/unrecorded kind, else seats case 2."""
    store, room = _setup_store()
    try:
        created = 0

        def fake_create(**kw):
            nonlocal created
            created += 1
            return (200, {"id": f"ses_res_{created}"})

        monkeypatch.setattr(oc_client, "oc_create_session", fake_create)
        mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr"}

        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, lifecycle, excluded_families) VALUES ('[ap:SEAL01]', 'full', 'sealed', '[]')"
            )
            tx.execute(
                "INSERT INTO programs (id, kind, lifecycle, excluded_families) VALUES ('[ap:NULLLF]', 'full', NULL, '[]')"
            )
            tx.execute(
                "INSERT INTO programs (id, kind, lifecycle, excluded_families) VALUES ('[ap:NULLKD]', NULL, 'open', '[]')"
            )
            programs.birth(
                tx,
                id="[ap:OPEN01]",
                kind="full",
                title="Open Resumable",
                started_by="ses_mgr",
                excluded_families=[],
                env=mgr_env,
                now=100.0,
            )

        # Missing --model or --variant refuses before any store read or effect.
        with pytest.raises(oc_backend.SeatError) as exc_m:
            oc_launch.resume_program(
                program="[ap:OPEN01]",
                model="",
                variant="high",
                no_wait=True,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert exc_m.value.code == "model_required"

        with pytest.raises(oc_backend.SeatError) as exc_v:
            oc_launch.resume_program(
                program="[ap:OPEN01]",
                model="openai/gpt-6.1-sol",
                variant="",
                no_wait=True,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert exc_v.value.code == "variant_required"

        # Sealed program refused.
        with pytest.raises(oc_backend.SeatError) as exc_s:
            oc_launch.resume_program(
                program="[ap:SEAL01]",
                model="openai/gpt-6.1-sol",
                variant="high",
                no_wait=True,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert exc_s.value.code == "sealed"

        # Null lifecycle refused naming `oc.sh room reopen`.
        with pytest.raises(oc_backend.SeatError) as exc_nl:
            oc_launch.resume_program(
                program="[ap:NULLLF]",
                model="openai/gpt-6.1-sol",
                variant="high",
                no_wait=True,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert exc_nl.value.code == "lifecycle_not_recorded"
        assert "oc.sh room reopen" in str(exc_nl.value)

        # Unrecorded kind refused naming declaring act.
        with pytest.raises(oc_backend.SeatError) as exc_nk:
            oc_launch.resume_program(
                program="[ap:NULLKD]",
                model="openai/gpt-6.1-sol",
                variant="high",
                no_wait=True,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert exc_nk.value.code == "not_recorded"
        assert "program-meta set" in str(exc_nk.value)

        # Absent program refused `no_program`.
        with pytest.raises(oc_backend.SeatError) as exc_np:
            oc_launch.resume_program(
                program="[ap:NONE99]",
                model="openai/gpt-6.1-sol",
                variant="high",
                no_wait=True,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert exc_np.value.code == "no_program"
        assert created == 0

        # Open program with recorded kind resumes via I-6 case 2 with M1.
        res = oc_launch.resume_program(
            program="[ap:OPEN01]",
            model="openai/gpt-6.1-sol",
            variant="high",
            no_wait=True,
            store=store,
            room=room,
            catalog=_CATALOG,
            env=mgr_env,
            now=250.0,
        )
        assert created == 1
        assert res["seat_number"] == 1
        assert room.seat("program:[ap:OPEN01]")["data"]["holder"] == "ses_res_1"
        m1 = room.message(res["message_id"])["data"]
        assert "Resuming from [ap:OPEN01]" in m1["body"]
    finally:
        store.close()


def test_no_swallowed_failure(tmp_path, monkeypatch):
    """Store errors, stale floors, duplicate births, and seating failures raise loudly with zero swallow."""
    db_path = tmp_path / "launch_noswallow.sqlite3"
    disk_store = Store.open(db_path, create=True)
    try:
        schema.ensure(disk_store)
        with disk_store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, seat, seat_number, holds_seat, covered_seq, started_at)
                   VALUES ('ses_mgr', 'opencode', 'manager', 'freestanding', 0, 'role:primary', 1, 1, 0, 100.0)"""
            )
    finally:
        disk_store.close()

    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr"}

    # Read-only store raises WriteRefused (never swallowed).
    ro_store = Store.reader(db_path)
    try:
        with pytest.raises(WriteRefused):
            oc_launch.seed_program_birth(
                "[ap:NSW001]",
                kind="full",
                excluded_families="none",
                store=ro_store,
                env=mgr_env,
            )
    finally:
        ro_store.close()

    # Stale build floor raises StaleBuildError (never swallowed).
    stale_store = Store.open(db_path)
    try:
        with stale_store._own():
            stale_store._run("UPDATE engine_schema SET min_writer_version = 99 WHERE name = 'state'")
        with pytest.raises(StaleBuildError):
            oc_launch.seed_program_birth(
                "[ap:NSW002]",
                kind="full",
                excluded_families="none",
                store=stale_store,
                env=mgr_env,
            )
    finally:
        stale_store.close()

    # P3: a queue failure rolls back only seating; the already-born program remains open.
    store, room = _setup_store()
    try:
        interrupted: list[str] = []
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (200, {"id": "ses_rollback"}))
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (interrupted.append(sid), (200, {"ok": True}))[1])

        failure = RuntimeError("queue write boom")

        def boom_queue(_tx):
            raise failure

        with pytest.raises(RuntimeError, match="queue write boom") as caught:
            oc_launch.birth_program(
                program="[ap:ROLL01]",
                kind="full",
                exclusions="none",
                model="openai/gpt-6.1-sol",
                variant="high",
                no_wait=True,
                queue_act=boom_queue,
                store=store,
                room=room,
                catalog=_CATALOG,
                env=mgr_env,
            )
        assert caught.value is failure
        assert room.program("[ap:ROLL01]", live=False)["data"]["lifecycle"] == "open"
        assert room.seat("program:[ap:ROLL01]")["data"]["holder"] is None
        assert room.session("ses_rollback", live=False)["ok"] is False
        assert store.read("SELECT id FROM messages WHERE key = 'birth:[ap:ROLL01]:ses_rollback'") == []
        assert interrupted == ["ses_rollback"]
    finally:
        store.close()


def test_birth_and_resume_delivery_watch_reports_passed_without_timer(monkeypatch):
    """Desk D-648 pt 2: birth and --resume arm Room.open_state_watch() before reading M1 and return passed cleanly."""
    store, room = _setup_store()
    try:
        created = 0

        def fake_create(**kw):
            nonlocal created
            created += 1
            return (200, {"id": f"ses_watch_{created}"})

        monkeypatch.setattr(oc_client, "oc_create_session", fake_create)
        mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr"}

        # 1. Birth delivery watch via real OS pipe + selectors (zero timer, zero sleep).
        rfd1, wfd1 = os.pipe()
        wroom1 = _WatchableRoom(room, lambda: _PipeWatch(rfd1))
        birth_box: list[dict] = []

        def _do_birth():
            birth_box.append(
                oc_launch.birth_program(
                    program="[ap:WTCH01]",
                    kind="full",
                    exclusions="none",
                    model="openai/gpt-6.1-sol",
                    variant="high",
                    no_wait=False,
                    store=store,
                    room=wroom1,
                    catalog=_CATALOG,
                    env=mgr_env,
                    now=300.0,
                )
            )

        t1 = threading.Thread(target=_do_birth, daemon=True)
        t1.start()

        # Wait until birth committed M1, then transition M1 -> passed and wake the OS pipe.
        while True:
            rows = store.read("SELECT id, \"to\" FROM messages WHERE key LIKE 'birth:[ap:WTCH01]:%'")
            if rows:
                mid1 = rows[0]["id"]
                sid1 = rows[0]["to"]
                break
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to=?, native_id='nat_1', passed_seq=1 WHERE id=?",
                (sid1, mid1),
            )
        os.write(wfd1, b"1")
        t1.join(timeout=5.0)
        os.close(wfd1)
        assert not t1.is_alive()
        assert wroom1.armed_before_read is True
        assert birth_box[0]["delivery"] == {
            "ok": True,
            "state": "passed",
            "id": mid1,
            "passed_to": sid1,
            "native_id": "nat_1",
            "passed_seq": 1,
        }

        # 2. Resume delivery watch via real OS pipe + selectors (zero timer, zero sleep).
        rfd2, wfd2 = os.pipe()
        wroom2 = _WatchableRoom(room, lambda: _PipeWatch(rfd2))
        resume_box: list[dict] = []

        def _do_resume():
            resume_box.append(
                oc_launch.resume_program(
                    program="[ap:WTCH01]",
                    model="openai/gpt-6.1-sol",
                    variant="high",
                    no_wait=False,
                    store=store,
                    room=wroom2,
                    catalog=_CATALOG,
                    env=mgr_env,
                    now=310.0,
                )
            )

        t2 = threading.Thread(target=_do_resume, daemon=True)
        t2.start()
        while True:
            rows = store.read("SELECT id, \"to\" FROM messages WHERE key LIKE 'resume:[ap:WTCH01]:%'")
            if rows:
                mid2 = rows[0]["id"]
                sid2 = rows[0]["to"]
                break
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to=?, native_id='nat_2', passed_seq=1 WHERE id=?",
                (sid2, mid2),
            )
        os.write(wfd2, b"2")
        t2.join(timeout=5.0)
        os.close(wfd2)
        assert not t2.is_alive()
        assert wroom2.armed_before_read is True
        assert resume_box[0]["delivery"] == {
            "ok": True,
            "state": "passed",
            "id": mid2,
            "passed_to": sid2,
            "native_id": "nat_2",
            "passed_seq": 1,
        }
    finally:
        store.close()


def test_birth_write_modules_registry_and_queue_composition(monkeypatch):
    """birth_write_modules derives X1/X2/X12/X6 from the filler registry, adds 'alloc' for queue=True, and enforces ALLOWED_MODULE_COMPOSITIONS."""
    import engine.identity as engine_identity
    import engine.state as engine_state
    from engine.state import CoreExtensions, StateRefused, birth_write_modules
    from engine.store import ALLOWED_MODULE_COMPOSITIONS

    assert "birth_write_modules" in engine_state.__all__

    # 1. Live config/field_ownership.toml includes F2(purge), F3(alloc), F5(supervision), F8(operations).
    expected_live = ("alloc", "operations", "purge", "state", "supervision")
    assert birth_write_modules() == expected_live
    assert birth_write_modules(queue=True) == expected_live
    assert expected_live in ALLOWED_MODULE_COMPOSITIONS

    # 2. Fillerless registry: 'state' alone without queue, ('alloc', 'state') with queue=True.
    empty_exts = CoreExtensions(hooks={}, store_modules={}, contexts={}, pieces=())
    monkeypatch.setattr(engine_identity, "load_extension_fillers", lambda: empty_exts)
    assert birth_write_modules() == "state"
    assert birth_write_modules(queue=True) == ("alloc", "state")

    # 3. Registry without F3 ('alloc' absent): queue=True adds 'alloc' and checks ALLOWED_MODULE_COMPOSITIONS.
    noop = lambda *_a, **_k: None
    no_f3_exts = CoreExtensions(
        hooks={"X12": [("F2", noop)], "X2": [("F5", noop)]},
        store_modules={("F2", "X12"): ("purge",), ("F5", "X2"): ("supervision",)},
        contexts={},
        pieces=("F2", "F5"),
    )
    monkeypatch.setattr(engine_identity, "load_extension_fillers", lambda: no_f3_exts)
    assert birth_write_modules() == ("purge", "state", "supervision")
    assert birth_write_modules(queue=True) == ("alloc", "purge", "state", "supervision")

    # 4. Unadmitted composition ('desk' + 'alloc' + 'state') refuses invalid_store_composition.
    bad_exts = CoreExtensions(
        hooks={"X1": [("F6", noop)]},
        store_modules={("F6", "X1"): ("desk",)},
        contexts={},
        pieces=("F6",),
    )
    monkeypatch.setattr(engine_identity, "load_extension_fillers", lambda: bad_exts)
    assert birth_write_modules() == ("desk", "state")
    with pytest.raises(StateRefused) as exc_bad:
        birth_write_modules(queue=True)
    assert exc_bad.value.code == "invalid_store_composition"


def test_opencode_conductor_start_from_a_claude_or_neon_caller(monkeypatch):
    """An OpenCode Conductor started by a Claude (cc-) or Neon (agy-) caller: OpenCode's native parentID names only
    `ses…` sessions (it answers 400 otherwise), so the start passes no native parent; a `ses…` caller still is."""
    seen: list[Any] = []

    def opencode_like_create(**kw):
        seen.append(kw.get("parent"))
        parent = kw.get("parent")
        if parent is not None and not str(parent).startswith("ses"):
            return (400, {"_tag": "InvalidRequestError",
                          "message": 'Expected a string starting with "ses"\n  at ["parentID"]', "kind": "Payload"})
        return (200, {"id": f"ses_cond_{len(seen)}"})

    monkeypatch.setattr(oc_client, "oc_create_session", opencode_like_create)
    for caller, expect_parent in (("cc-6be74cb3-a286-40c4-9869-1d7366bfe0c7", None),
                                  ("agy-bb6d42ec-7a9a-470b-b88c-44f2f526194f", None),
                                  ("ses_mgr", None)):
        sid, reply = oc_launch._start_conductor_no_input(
            engine="opencode", choice={}, canonical_model="openai/gpt-6.1-sol", variant="xhigh",
            program="[ap:BRTH09]", title="[ap:BRTH09]-001 · t", parent=caller, target=None, excluded_families=[],
        )
        assert sid.startswith("ses_cond_") and reply is None
        assert seen[-1] == expect_parent


def test_oc_launch_resume_from_active_desk_run_and_pre_effect_refusal(monkeypatch):
    """Test #8 ([ap:5PS34L] Piece 2): active desk-run resumes program; unauthorized/finished callers refuse BEFORE native spawn."""
    from engine.desk import schema as desk_schema

    store, room = _setup_store()
    try:
        desk_schema.ensure(store)
        prog = "[ap:LNC008]"
        # [ap:40QKKD] rev 5 §2.1/§2.2: an unflagged row is live_state='running' (14c.1), and sessions.active_desk_run
        # attests a desk-run caller only when its row is running.
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by) "
                "VALUES (?, 'full', 'Launch Desk', 'open', '[]', 100.0, 'ses_mgr')",
                (prog,),
            )
            for sid, role, seat, snum, holds, p_id in (
                ("ses_old_cond", "conductor", f"program:{prog}", 1, 1, prog),
                ("ses_dr_open", "desk-run", None, None, 0, None),
                ("ses_dr_done", "desk-run", None, None, 0, None),
                ("ses_worker_unauth", "worker", None, None, 0, prog),
            ):
                tx.execute(
                    "INSERT INTO sessions (id, engine, program, role, seat, seat_number, holds_seat, covered_seq, close_on_done, started_at, live_state) "
                    "VALUES (?, 'opencode', ?, ?, ?, ?, ?, 0, 0, 100.0, 'running')",
                    (sid, p_id, role, seat, snum, holds),
                )
        with store.write("desk") as dtx:
            dtx.execute(
                "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
                "VALUES ('DK-LNC-OPEN', 'Desk-1', 'ses_dr_open', 'ses_mgr', 'open', 1, 100.0, 0)"
            )
            dtx.execute(
                "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
                "VALUES ('DK-LNC-DONE', 'Desk-2', 'ses_dr_done', 'ses_mgr', 'finished', 2, 100.0, 0)"
            )

        spawns: list[dict[str, Any]] = []

        def fake_start(**kw):
            spawns.append(dict(kw))
            return f"ses_spawned_{len(spawns)}", None

        monkeypatch.setattr(oc_launch, "_start_conductor_no_input", fake_start)

        # 1. Unauthorized worker and finished desk-run refuse no_authority BEFORE native spawn (zero spawns!).
        for bad_caller in ("ses_worker_unauth", "ses_dr_done"):
            with pytest.raises(oc_backend.SeatError) as exc:
                oc_launch.resume_program(
                    program=prog,
                    model="openai/gpt-6.1-sol",
                    variant="xhigh",
                    no_wait=True,
                    store=store,
                    room=room,
                    catalog=_CATALOG,
                    env={"OPENCODE_SESSION_ID": bad_caller},
                )
            assert exc.value.code == "no_authority"
        assert spawns == []

        # 2. Attested active open non-legacy desk-run succeeds and seats successor with honest parent/sender.
        res = oc_launch.resume_program(
            program=prog,
            model="openai/gpt-6.1-sol",
            variant="xhigh",
            no_wait=True,
            store=store,
            room=room,
            catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_dr_open"},
        )
        assert res["ok"] is True
        assert res["session"] == "ses_spawned_1"
        assert res["seat_number"] == 2
        assert res["previous"] == "ses_old_cond"
        assert len(spawns) == 1
        assert spawns[0]["parent"] == "ses_dr_open"
        m1 = room.message(res["message_id"])["data"]
        assert m1["sender"] == "ses_dr_open"
    finally:
        store.close()
