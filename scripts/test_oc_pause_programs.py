"""Unit 5 5b tests for rebuilt scripts/oc_pause.py (U5-P3, I-11 programs.set_pause + Room.program)."""
from __future__ import annotations

import argparse
import asyncio
import io
import json
from pathlib import Path
from typing import Any

import pytest

from engine import identity
from engine.identity import INIT_CGROUP_NS
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import messages, schema as state_schema
from engine.store import Store
import oc_pause


PROG = "[ap:PAUS01]"
REF = "[ap:WORD01]"


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.program reads purges via session projection.
    purge_schema.ensure(store)
    return store


def _seed_program(
    store: Store,
    pid: str = PROG,
    *,
    kind: str = "full",
    lifecycle: str = "open",
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, ?, 'Pause Target', 100.0, 'ses_init', '[]',
                NULL, NULL, NULL, NULL, NULL, NULL,
                ?, NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, kind, lifecycle),
        )


def _seed_session(store: Store, sid: str, *, seat: str | None = None, holds_seat: int = 0) -> dict[str, str]:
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
                ?, 'opencode', ?, '[ap:SOCK01]', NULL, 'conductor',
                NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, NULL, ?, 1, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, NULL, NULL,
                NULL, 'program', NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid, PROG, seat, holds_seat),
        )
    return {"OPENCODE_SESSION_ID": sid}


def _ns(**kwargs: Any) -> argparse.Namespace:
    base = {
        "program": PROG,
        "until": None,
        "forever": False,
        "clear": False,
        "status": False,
        "why": None,
        "ref": None,
        "db": None,
        "json": True,
        "dry_run": False,
    }
    base.update(kwargs)
    return argparse.Namespace(**base)


def _run_pause(
    args: argparse.Namespace,
    *,
    store: Store,
    env: dict[str, str] | None = None,
    wf: Any = None,
    cards_sync: Any = None,
) -> tuple[int, dict[str, Any]]:
    buf = io.StringIO()
    rc = asyncio.run(
        oc_pause.run(args, store=store, env=env, wf=wf, cards_sync=cards_sync, out=buf)
    )
    return rc, json.loads(buf.getvalue())


class _RecordingWorkflowy:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        return json.dumps({"success": True})


def _write_app_ownership_toml(tmp_path: Path) -> Path:
    path = tmp_path / "ownership.toml"
    path.write_text(
        'extension_fillers = []\n'
        'message_key_families = []\n\n'
        '[[non_session_actors]]\n'
        'id = "app:oc-manager-app"\n'
        'kind = "app"\n'
        'unit = "oc-manager-app.service"\n'
        'acts = ["mail_send", "pause", "close", "seal", "reopen"]\n',
        encoding="utf-8",
    )
    return path


def _setup_app_cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str = "oc-manager-app") -> None:
    ns_link = tmp_path / f"ns_{unit}"
    ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / f"cg_{unit}"
    cg.write_text(f"0::/system.slice/{unit}.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", _write_app_ownership_toml(tmp_path))


def test_pause_needs_only_the_row(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        # Even a sealed program with an unclosed session pauses: sole precondition is the row.
        _seed_program(store, PROG, lifecycle="sealed")
        env = _seed_session(store, "ses_actor1", seat=f"program:{PROG}", holds_seat=1)
        synced: list[tuple[str, str]] = []

        async def fake_sync(wf: Any, prog_id: str, *, caller: str) -> None:
            synced.append((prog_id, caller))

        rc, data = _run_pause(_ns(forever=True), store=store, env=env, cards_sync=fake_sync)
        assert rc == 0
        assert data["ok"] is True
        assert data["pause"]["paused_until"] == "forever"
        assert synced == [(PROG, "ses_actor1")]

        # Absent program row refuses not_found.
        rc_missing, data_missing = _run_pause(
            _ns(program="[ap:MISS99]", forever=True),
            store=store,
            env=env,
            cards_sync=fake_sync,
        )
        assert rc_missing == 3
        assert data_missing["ok"] is False
        assert data_missing["refusal"]["class"] == "not_found"
    finally:
        store.close()


def test_pause_until_forever_clear(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oc_pause, "clock", lambda: 1700000000.0)
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_actor2")

        async def noop_sync(wf: Any, prog_id: str, *, caller: str) -> None:
            return None

        # Timed pause via UTC ISO-8601.
        rc1, d1 = _run_pause(
            _ns(until="2027-01-15T09:00:00Z"),
            store=store,
            env=env,
            cards_sync=noop_sync,
        )
        assert rc1 == 0
        assert d1["pause"]["paused_until"] == "2027-01-15T09:00:00Z"

        # --status reads Room.program(P) only.
        rc_st, d_st = _run_pause(_ns(status=True), store=store, env=env, cards_sync=noop_sync)
        assert rc_st == 0
        assert d_st["pause"]["paused_until"] == "2027-01-15T09:00:00Z"

        # --forever overwrites paused_until.
        rc2, d2 = _run_pause(_ns(forever=True), store=store, env=env, cards_sync=noop_sync)
        assert rc2 == 0
        assert d2["pause"]["paused_until"] == "forever"

        # --clear clears paused_until.
        rc3, d3 = _run_pause(_ns(clear=True), store=store, env=env, cards_sync=noop_sync)
        assert rc3 == 0
        assert d3["pause"]["paused_until"] is None

        # Past --until refused as invalid_argument (exit 2).
        rc_past, d_past = _run_pause(
            _ns(until="2020-01-01T00:00:00Z"),
            store=store,
            env=env,
            cards_sync=noop_sync,
        )
        assert rc_past == 2
        assert d_past["refusal"]["class"] == "invalid_argument"
    finally:
        store.close()


def test_pause_admits_app_attested_unit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_app_cgroup(tmp_path, monkeypatch)
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        seen_callers: list[str] = []

        async def fake_sync(wf: Any, prog_id: str, *, caller: str) -> None:
            seen_callers.append(caller)

        rc, data = _run_pause(
            _ns(forever=True, why="Dan pressed pause in App", ref=REF),
            store=store,
            env={},
            cards_sync=fake_sync,
        )
        assert rc == 0
        assert data["ok"] is True
        assert data["via"] == "app:oc-manager-app"
        assert data["pause"]["paused_until"] == "forever"
        assert data["pause"]["pause_why"] == "Dan pressed pause in App"
        assert data["pause"]["pause_ref"] == REF
        assert seen_callers == ["app:oc-manager-app"]
    finally:
        store.close()


def test_no_drift_gate(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_actor3")

        async def noop_sync(wf: Any, prog_id: str, *, caller: str) -> None:
            return None

        # Repeated pauses and clears succeed directly on SQLite with zero drift gate or lock.
        rc1, _ = _run_pause(_ns(forever=True, why="first"), store=store, env=env, cards_sync=noop_sync)
        rc2, d2 = _run_pause(_ns(forever=True, why="second"), store=store, env=env, cards_sync=noop_sync)
        assert rc1 == 0 and rc2 == 0
        assert d2["pause"]["pause_why"] == "second"
        for retired in ("write_block", "block_edit", "mapping_span", "working_now", "render"):
            assert not hasattr(oc_pause, retired)
    finally:
        store.close()


def test_pause_invokes_card_sync_with_caller(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_syncer")
        calls: list[tuple[Any, str, str]] = []
        wf = _RecordingWorkflowy()

        async def fake_sync(wf_arg: Any, prog_id: str, *, caller: str) -> None:
            calls.append((wf_arg, prog_id, caller))

        rc, data = _run_pause(
            _ns(forever=True, why="waiting on hardware", ref=REF),
            store=store,
            env=env,
            wf=wf,
            cards_sync=fake_sync,
        )
        assert rc == 0
        assert data["warnings"] == []
        assert calls == [(wf, PROG, "ses_syncer")]
    finally:
        store.close()


def test_pause_shown_on_card_page_by_sync(tmp_path: Path) -> None:
    """End-to-end card-page render through the real ProgramCards on the seeded private store."""
    from engine.prog import cards as cards_schema, reports as reports_schema
    from program_cards import ProgramCards

    class CardWorkflowy(_RecordingWorkflowy):
        async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
            answer = await super().call(family, verb, params)
            if verb == "point.capture":
                return json.dumps({"success": True, "detail": {"ap_id": "[ap:PAGE5C]"}})
            return answer

    store = _open_store(tmp_path)
    try:
        cards_schema.ensure(store)
        reports_schema.ensure(store)
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_5c_check")
        wf = CardWorkflowy()
        # The real sync reads the same private Store the pause just wrote.
        rc, data = _run_pause(
            _ns(forever=True, why="waiting on Dan", ref=REF),
            store=store,
            env=env,
            wf=wf,
            cards_sync=ProgramCards(store=store).sync,
        )
        assert rc == 0
        assert data["warnings"] == []
        assert any(verb in ("point.capture", "edit") for _fam, verb, _p in wf.calls)
    finally:
        store.close()


def test_pause_reads_and_writes_no_root_note(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_actor4")
        wf = _RecordingWorkflowy()

        async def card_only_sync(wf_arg: Any, prog_id: str, *, caller: str) -> None:
            assert prog_id == PROG
            assert caller == "ses_actor4"

        rc1, _ = _run_pause(_ns(forever=True, why="aside"), store=store, env=env, wf=wf, cards_sync=card_only_sync)
        rc2, _ = _run_pause(_ns(clear=True), store=store, env=env, wf=wf, cards_sync=card_only_sync)
        rc3, _ = _run_pause(_ns(status=True), store=store, env=env, wf=wf, cards_sync=card_only_sync)
        assert (rc1, rc2, rc3) == (0, 0, 0)
        assert wf.calls == []
    finally:
        store.close()


def test_card_sync_failure_is_a_named_warning(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_actor5")

        async def failing_sync(wf_arg: Any, prog_id: str, *, caller: str) -> None:
            raise RuntimeError("Workflowy tab disconnected")

        rc, data = _run_pause(
            _ns(forever=True, why="keep committed"),
            store=store,
            env=env,
            cards_sync=failing_sync,
        )
        assert rc == 0
        assert data["ok"] is True
        assert any("Workflowy tab disconnected" in w for w in data["warnings"])

        # Committed pause still stands in SQLite.
        row = store.read("SELECT paused_until, pause_why FROM programs WHERE id = ?", (PROG,))[0]
        assert row["paused_until"] == "forever"
        assert row["pause_why"] == "keep committed"
    finally:
        store.close()


def test_pause_holds_nothing(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_actor6", seat=f"program:{PROG}", holds_seat=1)

        async def noop_sync(wf_arg: Any, prog_id: str, *, caller: str) -> None:
            return None

        rc, _ = _run_pause(_ns(forever=True), store=store, env=env, cards_sync=noop_sync)
        assert rc == 0

        # A pause holds no message: inserting a waiting message to the program's seat still succeeds.
        with store.write("state") as tx:
            msg_row, created = messages.insert_message(
                tx,
                key="pause-holds-nothing-1",
                to=f"program:{PROG}",
                kind="steer",
                body="still accepted while paused",
                sender="ses_actor6",
                delivery="steer",
            )
        assert created is True
        assert msg_row["state"] == "waiting"
        ans = Room.over(store).program(PROG, live=False)
        assert ans["ok"] is True
        assert ans["data"]["paused_until"] == "forever"
    finally:
        store.close()


def test_why_and_ref_stored_and_cleared(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_actor7")

        async def noop_sync(wf_arg: Any, prog_id: str, *, caller: str) -> None:
            return None

        rc1, d1 = _run_pause(
            _ns(forever=True, why="line one\nline two", ref=REF),
            store=store,
            env=env,
            cards_sync=noop_sync,
        )
        assert rc1 == 0
        assert d1["pause"]["pause_why"] == "line one line two"
        assert d1["pause"]["pause_ref"] == REF

        row = store.read("SELECT paused_until, pause_why, pause_ref FROM programs WHERE id = ?", (PROG,))[0]
        assert (row["paused_until"], row["pause_why"], row["pause_ref"]) == ("forever", "line one line two", REF)

        rc2, d2 = _run_pause(_ns(clear=True), store=store, env=env, cards_sync=noop_sync)
        assert rc2 == 0
        assert d2["pause"]["paused_until"] is None
        assert d2["pause"]["pause_why"] is None
        assert d2["pause"]["pause_ref"] is None

        cleared = store.read("SELECT paused_until, pause_why, pause_ref FROM programs WHERE id = ?", (PROG,))[0]
        assert (cleared["paused_until"], cleared["pause_why"], cleared["pause_ref"]) == (None, None, None)
    finally:
        store.close()


def test_pause_explicit_db_syncs_only_selected_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """WO-2: default cards_sync=None forwards explicit --db store into ProgramCards(store=active_store), leaving default untouched."""
    from engine.prog import cards as cards_schema, reports as reports_schema

    default_dir = tmp_path / "default_engine"
    explicit_dir = tmp_path / "explicit_engine"
    default_dir.mkdir()
    explicit_dir.mkdir()
    monkeypatch.setenv("OC_ENGINE_DIR", str(default_dir))

    db_a = explicit_dir / "engine.sqlite3"
    db_b = default_dir / "engine.sqlite3"

    for db_file, card_ap, purpose in (
        (db_a, "[ap:PAGEA1]", "Explicit store A card"),
        (db_b, "[ap:PAGEB1]", "Default store B card"),
    ):
        st = Store.open(db_file, create=True)
        try:
            state_schema.ensure(st)
            cards_schema.ensure(st)
            reports_schema.ensure(st)
            _seed_program(st, PROG)
            env = _seed_session(st, "ses_pause_db")
            with st.write("state") as tx:
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
                    "VALUES ('ses_pause_prim', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0)"
                )
            cards_schema.CardsStore(st).upsert_card(
                PROG,
                caller="ses_pause_prim",
                env={"OPENCODE_SESSION_ID": "ses_pause_prim"},
                card_ap=card_ap,
                purpose_text=purpose,
            )
        finally:
            st.close()

    wf = _RecordingWorkflowy()
    buf = io.StringIO()
    rc = asyncio.run(
        oc_pause.run(
            _ns(forever=True, why="pause in store A only", ref=REF, db=str(db_a)),
            env=env,
            wf=wf,
            out=buf,
        )
    )
    data = json.loads(buf.getvalue())
    assert rc == 0
    assert data["ok"] is True
    assert data["warnings"] == []

    edit_calls = [params for _f, verb, params in wf.calls if verb == "edit"]
    assert len(edit_calls) == 1
    assert edit_calls[0]["node_handle"] == "[ap:PAGEA1]"
    assert "Explicit store A card" in edit_calls[0]["note"]
    assert "pause in store A only" in edit_calls[0]["note"]
    assert "Default store B card" not in edit_calls[0]["note"]

    with Store.reader(db_a) as reader_a, Store.reader(db_b) as reader_b:
        row_a = reader_a.read("SELECT paused_until, pause_why FROM programs WHERE id = ?", (PROG,))[0]
        row_b = reader_b.read("SELECT paused_until, pause_why FROM programs WHERE id = ?", (PROG,))[0]
    assert (row_a["paused_until"], row_a["pause_why"]) == ("forever", "pause in store A only")
    assert (row_b["paused_until"], row_b["pause_why"]) == (None, None)


def test_by_via_undo_refused_as_usage() -> None:
    """Real parser() rejects retired --by, --via, --undo — named expected-red owned by Unit 9 (oc_common -> oc_claude_view -> engine.meta)."""
    ap = oc_pause.parser()
    for bad_argv in (
        [PROG, "--forever", "--by", "Dan"],
        [PROG, "--forever", "--via", "cli"],
        [PROG, "--undo"],
    ):
        with pytest.raises(SystemExit) as exc:
            ap.parse_args(bad_argv)
        assert exc.value.code == 2
