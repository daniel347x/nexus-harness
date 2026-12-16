"""Targeted proofs for Unit 8 MarkStore.set_mark read-only X12 purge fence (SE-D2D3-42).

Strictly isolated in tmp_path using real Store, state_schema, mark_schema, MarkStore,
and test-named X12 filler factories wired through identity.DEFAULT_OWNERSHIP_CONFIG.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from engine import identity
from engine.mark import MarkStore, schema as mark_schema
from engine.state import FillerLoadError, StateRefused, schema as state_schema
from engine.store import ALLOWED_MODULE_COMPOSITIONS, Store, WriteRefused

T0 = 1_800_000_000.0
SID_CC = "cc-11111111-2222-3333-4444-555555555555"
SID_AGY = "agy-66666666-7777-4888-8999-aaaaaaaaaaaa"
SID_OC = "ses_u8x12fence"
PROG = "[ap:U8P001]"
PROG_LOWER = "[ap:u8p001]"
VIEW_ID = "vw_0123456789abcdef"
MODEL_ID = "openai/gpt-6.1-sol"

_RECORDED_CALLS: list[dict[str, Any]] = []


@pytest.fixture(autouse=True)
def _reset_recorded_calls():
    _RECORDED_CALLS.clear()
    yield
    _RECORDED_CALLS.clear()


def _test_x12_read_only_fence(
    tx: Any,
    *,
    phase: str,
    session: str | None = None,
    program: str | None = None,
    source: str | None = None,
    start_key: str | None = None,
    engine: str | None = None,
    outcome: str | None = None,
    now: float | None = None,
) -> None:
    """Test-named X12 filler executing real read-only SQLite SELECTs on purges inside Store.write('mark')."""
    _RECORDED_CALLS.append(
        {
            "phase": phase,
            "session": session,
            "program": program,
            "source": source,
            "start_key": start_key,
            "engine": engine,
            "outcome": outcome,
            "now": now,
        }
    )
    if phase == "session_fence":
        row = tx.execute(
            "SELECT target, state FROM purges WHERE target = ? AND state = 'deleting'",
            (session,),
        ).fetchone()
        if row is not None:
            raise StateRefused("purge_in_progress", f"purge deleting for session {session}")
        sess = tx.execute(
            "SELECT engine, engine_session_id FROM sessions WHERE id = ?",
            (session,),
        ).fetchone()
        if sess is not None and sess["engine_session_id"] is not None:
            sibling = tx.execute(
                "SELECT target FROM purges WHERE engine = ? AND engine_session_id = ? AND state = 'deleting'",
                (sess["engine"], sess["engine_session_id"]),
            ).fetchone()
            if sibling is not None:
                raise StateRefused(
                    "purge_in_progress",
                    f"purge deleting for native sibling {sibling['target']} of {session}",
                )
    elif phase == "program_fence":
        row = tx.execute(
            "SELECT p.target FROM purges p JOIN sessions s ON s.id = p.target "
            "WHERE s.program = ? AND p.state = 'deleting'",
            (program,),
        ).fetchone()
        if row is not None:
            raise StateRefused(
                "purge_in_progress",
                f"purge deleting for session {row['target']} in program {program}",
            )


def build_test_x12_filler(_ctx: Any) -> dict[str, Any]:
    return {"X12": _test_x12_read_only_fence}


def _test_x12_illegal_insert(tx: Any, **kwargs: Any) -> None:
    _RECORDED_CALLS.append(dict(kwargs))
    tx.execute(
        "INSERT INTO purges(target, engine, engine_session_id, state) VALUES (?, ?, ?, ?)",
        ("ses_illegal", "opencode", "ses_illegal", "deleting"),
    )


def build_illegal_insert_x12_filler(_ctx: Any) -> dict[str, Any]:
    return {"X12": _test_x12_illegal_insert}


def _test_x12_illegal_update(tx: Any, **kwargs: Any) -> None:
    _RECORDED_CALLS.append(dict(kwargs))
    tx.execute("UPDATE purges SET state = 'withdrawn' WHERE target = ?", (SID_CC,))


def build_illegal_update_x12_filler(_ctx: Any) -> dict[str, Any]:
    return {"X12": _test_x12_illegal_update}


def _write_filler_toml(tmp_path: Path, factory_attr: str | None, *, name: str = "ownership.toml") -> Path:
    path = tmp_path / name
    if factory_attr is None:
        body = "extension_fillers = []\nmessage_key_families = []\n"
    else:
        body = (
            "message_key_families = []\n\n"
            "[[extension_fillers]]\n"
            'piece = "F2"\n'
            f'factory = "{__name__}:{factory_attr}"\n'
            'interfaces = ["X12"]\n'
            'store_modules = ["purge"]\n'
        )
    path.write_text(body, encoding="utf-8")
    return path


def _open_isolated_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Store, MarkStore]:
    engine_dir = tmp_path / "engine"
    engine_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    store = Store.open(engine_dir / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    with store.write("purge") as tx:
        tx.execute(
            """CREATE TABLE IF NOT EXISTS purges (
                target TEXT PRIMARY KEY NOT NULL,
                engine TEXT NOT NULL,
                engine_session_id TEXT,
                state TEXT NOT NULL
            )"""
        )
    marks = MarkStore(store, clock=lambda: T0)
    marks.admit_fresh()
    return store, marks


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "claude",
    program: str | None = None,
    engine_session_id: str | None = None,
) -> None:
    with store.write("state") as tx:
        if program is not None:
            tx.execute("INSERT OR IGNORE INTO programs(id, lifecycle) VALUES (?, 'open')", (program,))
        tx.execute(
            """INSERT OR REPLACE INTO sessions(
                id, engine, program, role, holds_seat, covered_seq, close_on_done, engine_session_id
            ) VALUES (?, ?, ?, 'worker', 0, 0, 0, ?)""",
            (sid, engine, program, engine_session_id),
        )


def _set_purge_state(
    store: Store,
    target: str,
    state: str | None,
    *,
    engine: str = "claude",
    engine_session_id: str | None = None,
) -> None:
    with store.write("purge") as tx:
        if state is None:
            tx.execute("DELETE FROM purges WHERE target = ?", (target,))
        else:
            tx.execute(
                "INSERT OR REPLACE INTO purges(target, engine, engine_session_id, state) VALUES (?, ?, ?, ?)",
                (target, engine, engine_session_id or target, state),
            )


def _mark_table_snapshot(store: Store) -> dict[str, list[dict[str, Any]]]:
    return {
        "mark_marks": [dict(r) for r in store.read("SELECT * FROM mark_marks ORDER BY id")],
        "mark_history": [dict(r) for r in store.read("SELECT * FROM mark_history ORDER BY id")],
        "mark_meta": [dict(r) for r in store.read("SELECT * FROM mark_meta ORDER BY key")],
    }


def test_no_x12_filler_registered_commits_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Default base state with empty X12 hooks admits session and program marks without error."""
    assert ("mark", "purge") not in ALLOWED_MODULE_COMPOSITIONS
    assert ("purge", "mark") not in ALLOWED_MODULE_COMPOSITIONS

    store, marks = _open_isolated_world(tmp_path, monkeypatch)
    try:
        # 1. Default repository config/field_ownership.toml (empty extension_fillers on base).
        r_sess = marks.set_mark(f"session:{SID_CC}", "star")
        r_prog = marks.set_mark(f"program:{PROG}", "star")
        assert r_sess.subject == f"session:{SID_CC}" and r_sess.cleared_at is None
        assert r_prog.subject == f"program:{PROG}" and r_prog.cleared_at is None

        # 2. Explicit empty tmp_path ownership TOML.
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", _write_filler_toml(tmp_path, None))
        r_keep = marks.set_mark(f"session:{SID_CC}", "keep")
        r_agy = marks.set_mark(f"session:{SID_AGY}", "star")
        assert r_keep.kind == "keep" and r_keep.cleared_at is None
        assert r_agy.subject == f"session:{SID_AGY}"
    finally:
        store.close()


def test_session_fence_refuses_star_keep_and_retained_keep_with_zero_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real SELECT on purges inside Store.write('mark') refuses star, keep, and retained_keep on deleting."""
    monkeypatch.setattr(
        identity, "DEFAULT_OWNERSHIP_CONFIG", _write_filler_toml(tmp_path, "build_test_x12_filler")
    )
    store, marks = _open_isolated_world(tmp_path, monkeypatch)
    try:
        _seed_session(store, SID_CC, engine="claude")
        _set_purge_state(store, SID_CC, "deleting", engine="claude")

        # 1. Direct kind='star' refused with exact kwargs and zero mark writes.
        before = _mark_table_snapshot(store)
        with pytest.raises(StateRefused) as exc_star:
            marks.set_mark(f"session:{SID_CC}", "star")
        assert exc_star.value.code == "purge_in_progress"
        assert _RECORDED_CALLS == [
            {
                "phase": "session_fence",
                "session": SID_CC,
                "program": None,
                "source": None,
                "start_key": None,
                "engine": None,
                "outcome": None,
                "now": T0,
            }
        ]
        assert _mark_table_snapshot(store) == before

        # 2. Direct kind='keep' on an already-starred session refused when deleting.
        _set_purge_state(store, SID_CC, "pending", engine="claude")
        marks.set_mark(f"session:{SID_CC}", "star")
        _set_purge_state(store, SID_CC, "deleting", engine="claude")
        _RECORDED_CALLS.clear()
        before_keep = _mark_table_snapshot(store)
        with pytest.raises(StateRefused) as exc_keep:
            marks.set_mark(f"session:{SID_CC}", "keep")
        assert exc_keep.value.code == "purge_in_progress"
        assert _RECORDED_CALLS == [
            {
                "phase": "session_fence",
                "session": SID_CC,
                "program": None,
                "source": None,
                "start_key": None,
                "engine": None,
                "outcome": None,
                "now": T0,
            }
        ]
        assert _mark_table_snapshot(store) == before_keep

        # 3. retained_keep reactivation on kind='star' refused before keep UPDATE or star UPDATE.
        _set_purge_state(store, SID_CC, "pending", engine="claude")
        marks.set_mark(f"session:{SID_CC}", "keep")
        marks.clear_mark(f"session:{SID_CC}", "star", retain=True)
        _set_purge_state(store, SID_CC, "deleting", engine="claude")
        _RECORDED_CALLS.clear()
        before_reactivate = _mark_table_snapshot(store)
        with pytest.raises(StateRefused) as exc_reactivate:
            marks.set_mark(f"session:{SID_CC}", "star")
        assert exc_reactivate.value.code == "purge_in_progress"
        assert _RECORDED_CALLS == [
            {
                "phase": "session_fence",
                "session": SID_CC,
                "program": None,
                "source": None,
                "start_key": None,
                "engine": None,
                "outcome": None,
                "now": T0,
            }
        ]
        assert _mark_table_snapshot(store) == before_reactivate
        # Both star and keep remain cleared.
        rows = {
            r["kind"]: r["cleared_at"]
            for r in store.read("SELECT kind, cleared_at FROM mark_marks WHERE subject = ?", (f"session:{SID_CC}",))
        }
        assert rows["star"] is not None and rows["keep"] is not None
    finally:
        store.close()


def test_program_fence_refuses_purge_in_progress_including_lowercase_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """program_fence passes canonical uppercase [ap:CORE] even for lowercase input and writes nothing on refusal."""
    monkeypatch.setattr(
        identity, "DEFAULT_OWNERSHIP_CONFIG", _write_filler_toml(tmp_path, "build_test_x12_filler")
    )
    store, marks = _open_isolated_world(tmp_path, monkeypatch)
    try:
        _seed_session(store, SID_AGY, engine="antigravity", program=PROG, engine_session_id="conv-1")
        _set_purge_state(store, SID_AGY, "deleting", engine="antigravity", engine_session_id="conv-1")

        before = _mark_table_snapshot(store)
        for subject in (f"program:{PROG}", f"program:{PROG_LOWER}"):
            _RECORDED_CALLS.clear()
            with pytest.raises(StateRefused) as exc:
                marks.set_mark(subject, "star")
            assert exc.value.code == "purge_in_progress"
            assert _RECORDED_CALLS == [
                {
                    "phase": "program_fence",
                    "session": None,
                    "program": PROG,
                    "source": None,
                    "start_key": None,
                    "engine": None,
                    "outcome": None,
                    "now": T0,
                }
            ]
            assert _mark_table_snapshot(store) == before
    finally:
        store.close()


@pytest.mark.parametrize("purge_state", [None, "pending", "planned", "withdrawn", "plan_returned", "purged"])
def test_non_deleting_purge_states_admit_session_and_program_marks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, purge_state: str | None
) -> None:
    """Every non-deleting purge state (or absent row) admits set_mark cleanly."""
    monkeypatch.setattr(
        identity, "DEFAULT_OWNERSHIP_CONFIG", _write_filler_toml(tmp_path, "build_test_x12_filler")
    )
    store, marks = _open_isolated_world(tmp_path, monkeypatch)
    try:
        _seed_session(store, SID_OC, engine="opencode", program=PROG)
        _set_purge_state(store, SID_OC, purge_state, engine="opencode")

        s_row = marks.set_mark(f"session:{SID_OC}", "star")
        p_row = marks.set_mark(f"program:{PROG}", "star")
        assert s_row.cleared_at is None
        assert p_row.cleared_at is None
        assert [c["phase"] for c in _RECORDED_CALLS] == ["session_fence", "program_fence"]
        assert _RECORDED_CALLS[0]["session"] == SID_OC
        assert _RECORDED_CALLS[1]["program"] == PROG
    finally:
        store.close()


@pytest.mark.parametrize("factory_attr", ["build_illegal_insert_x12_filler", "build_illegal_update_x12_filler"])
def test_x12_write_attempt_inside_mark_tx_fails_with_write_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, factory_attr: str
) -> None:
    """Store._authorize refuses any write to purges inside Store.write('mark') and rolls back all mark writes."""
    monkeypatch.setattr(
        identity, "DEFAULT_OWNERSHIP_CONFIG", _write_filler_toml(tmp_path, factory_attr)
    )
    store, marks = _open_isolated_world(tmp_path, monkeypatch)
    try:
        _seed_session(store, SID_CC, engine="claude")
        _set_purge_state(store, SID_CC, "pending", engine="claude")

        before = _mark_table_snapshot(store)
        with pytest.raises(WriteRefused):
            marks.set_mark(f"session:{SID_CC}", "star")
        assert len(_RECORDED_CALLS) == 1
        assert _mark_table_snapshot(store) == before
        # purges row untouched as well.
        purge_rows = [dict(r) for r in store.read("SELECT target, state FROM purges ORDER BY target")]
        assert purge_rows == [{"target": SID_CC, "state": "pending"}]
    finally:
        store.close()


def test_non_fenced_subjects_and_clear_mark_bypass_x12(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """turn:/view:/model: set_mark and all clear_mark calls never invoke X12, even while deleting."""
    monkeypatch.setattr(
        identity, "DEFAULT_OWNERSHIP_CONFIG", _write_filler_toml(tmp_path, "build_test_x12_filler")
    )
    store, marks = _open_isolated_world(tmp_path, monkeypatch)
    try:
        _seed_session(store, SID_CC, engine="claude", program=PROG)
        # Star both session and program before purge enters deleting.
        marks.set_mark(f"session:{SID_CC}", "star")
        marks.set_mark(f"program:{PROG}", "star")

        _set_purge_state(store, SID_CC, "deleting", engine="claude")
        _RECORDED_CALLS.clear()

        t_row = marks.set_mark(f"turn:{SID_CC}@msg_1", "star")
        v_row = marks.set_mark(f"view:{VIEW_ID}", "bookmark")
        m_row = marks.set_mark(f"model:{MODEL_ID}", "model")
        assert t_row.cleared_at is None
        assert v_row.cleared_at is None
        assert m_row.cleared_at is None
        assert _RECORDED_CALLS == []

        c_sess = marks.clear_mark(f"session:{SID_CC}", "star")
        c_prog = marks.clear_mark(f"program:{PROG}", "star")
        assert c_sess is not None and c_sess.cleared_at is not None
        assert c_prog is not None and c_prog.cleared_at is not None
        assert _RECORDED_CALLS == []
    finally:
        store.close()


def test_batch_rolls_back_completely_on_purge_in_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refusal on a fenced set_mark inside MarkStore.batch rolls back earlier writes in the same batch."""
    monkeypatch.setattr(
        identity, "DEFAULT_OWNERSHIP_CONFIG", _write_filler_toml(tmp_path, "build_test_x12_filler")
    )
    store, marks = _open_isolated_world(tmp_path, monkeypatch)
    try:
        _seed_session(store, SID_CC, engine="claude")
        _seed_session(store, SID_AGY, engine="antigravity")
        _set_purge_state(store, SID_CC, "pending", engine="claude")
        _set_purge_state(store, SID_AGY, "deleting", engine="antigravity")

        before = _mark_table_snapshot(store)

        def _do_batch(ms: MarkStore) -> None:
            ms.set_mark(f"session:{SID_CC}", "star")
            ms.set_mark(f"view:{VIEW_ID}", "bookmark")
            ms.set_mark(f"session:{SID_AGY}", "star")

        with pytest.raises(StateRefused) as exc:
            marks.batch(_do_batch)
        assert exc.value.code == "purge_in_progress"
        assert [c["session"] for c in _RECORDED_CALLS] == [SID_CC, SID_AGY]
        assert _mark_table_snapshot(store) == before
    finally:
        store.close()


def test_missing_or_malformed_ownership_config_raises_filler_load_error_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FillerLoadError from identity.load_extension_fillers() propagates loudly with zero mark writes."""
    store, marks = _open_isolated_world(tmp_path, monkeypatch)
    try:
        before = _mark_table_snapshot(store)

        # 1. Missing config file.
        missing = tmp_path / "does_not_exist.toml"
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", missing)
        for subject in (f"session:{SID_CC}", f"program:{PROG}"):
            with pytest.raises(FillerLoadError):
                marks.set_mark(subject, "star")
            assert _mark_table_snapshot(store) == before

        # 2. Malformed TOML file.
        malformed = tmp_path / "malformed.toml"
        malformed.write_text("extension_fillers = [unclosed\n", encoding="utf-8")
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", malformed)
        for subject in (f"session:{SID_CC}", f"program:{PROG}"):
            with pytest.raises(FillerLoadError):
                marks.set_mark(subject, "star")
            assert _mark_table_snapshot(store) == before
    finally:
        store.close()
