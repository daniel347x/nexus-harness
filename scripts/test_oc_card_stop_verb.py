"""Unit 5 5a tests for rebuilt scripts/oc_card.py (U5-P1 + U5-P2 + CQ-U5-2)."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from engine.mark.schema import ensure as ensure_mark_schema
from engine.room import Room
from engine.state import messages, schema as state_schema, sessions
from engine.store import Store
import oc_card


PROG = "[ap:CARD01]"


def _assert_self_no_abort(store, sid):
    answer = Room.over(store).stop_receipts(sid)
    assert answer["ok"], answer
    assert len(answer["items"]) == 1
    receipt = answer["items"][0]
    assert (receipt["actor"], receipt["session_id"], receipt["finish_mode"]) == (sid, sid, "after_turn")
    assert receipt["result"] == {"status": "no_abort", "engine": "opencode"}
    assert receipt["boundary"] is None and receipt["completion"] is None


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    ensure_mark_schema(store)
    from engine.alloc import schema as alloc_schema
    from engine.login import schema as login_schema
    from engine.operations import ensure as operations_ensure
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    alloc_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    operations_ensure(store)
    return store


def _seed_program(
    store: Store,
    pid: str = PROG,
    *,
    kind: str = "full",
    lifecycle: str = "open",
    paused_until: str | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, ?, 'Card Program', 100.0, 'ses_init', '[]',
                ?, NULL, NULL, NULL, NULL, NULL,
                ?, NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, kind, paused_until, lifecycle),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    program: str | None = PROG,
    seat: str | None = None,
    holds_seat: int = 0,
    stopped: bool = False,
    close_on_done: int = 0,
) -> dict[str, str]:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, live_state, last_activity_at,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, 'opencode', ?, '[ap:SOCK01]', NULL, 'conductor',
                NULL, NULL, NULL, NULL,
                1, NULL, NULL, NULL, NULL,
                NULL, NULL, ?, 1, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, ?, 100.0,
                NULL, 'program', NULL, NULL, NULL,
                NULL, ?, NULL, NULL, NULL
            )""",
            (sid, program, seat, holds_seat, "stopped" if stopped else "running", close_on_done),
        )
    return {"OPENCODE_SESSION_ID": sid}


_MSG_COUNTER = 0


def _seed_passed_message(
    store: Store,
    *,
    to: str,
    passed_to: str,
    passed_seq: int = 1,
    state: str = "passed",
) -> int:
    global _MSG_COUNTER
    _MSG_COUNTER += 1
    with store.write("state") as tx:
        cur = tx.execute(
            """INSERT INTO messages (
                key, "to", kind, body, sender, wake, delivery, state, created_at,
                claims, passed_to, passed_seq, passed_at
            ) VALUES (?, ?, 'steer', 'work order', 'ses_mgr', 'now', 'steer', ?, 100.0, 1, ?, ?, 101.0)""",
            (
                f"test-msg-{_MSG_COUNTER}",
                to,
                state,
                passed_to if state == "passed" else None,
                passed_seq if state == "passed" else None,
            ),
        )
        return int(cur.lastrowid)


def _stop_ns(**kwargs: Any) -> argparse.Namespace:
    base = {
        "stop_kind": "done",
        "covers": "M-1",
        "until": None,
        "note": None,
        "close": False,
        "db": None,
        "json": True,
    }
    base.update(kwargs)
    return argparse.Namespace(**base)


def _card_ns(**kwargs: Any) -> argparse.Namespace:
    base = {
        "program": PROG,
        "purpose": None,
        "result": None,
        "progress": None,
        "owed": None,
        "seal_request": None,
        "owed_item": None,
        "owed_json": None,
        "owed_owners": "dan",
        "owed_kind": "action",
        "owed_urgency": "batch",
        "owed_close": None,
        "report": None,
        "no_report": None,
        "state": None,
        "pin": None,
        "why": None,
        "card_page": None,
        "sync": False,
        "show": False,
        "db": None,
        "json": True,
    }
    base.update(kwargs)
    return argparse.Namespace(**base)


class _FakeWorkflowy:
    def __init__(self, handlers: dict[tuple[str, str], Any] | None = None) -> None:
        self.handlers = dict(handlers or {})
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        spec = self.handlers.get((family, verb))
        if callable(spec):
            spec = spec(params)
        if isinstance(spec, Exception):
            raise spec
        if isinstance(spec, str):
            return spec
        if spec is None:
            return json.dumps({"success": True})
        return json.dumps(spec)


class _FakeCardsWriter:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error = error

    async def write(self, wf: Any, root: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"root": root, **kwargs})
        if self.error is not None:
            raise self.error
        return {"root": root, "title": "Card Program", **kwargs}

    async def sync(self, wf: Any, root: str, *, caller: str) -> dict[str, Any]:
        self.calls.append({"sync": True, "root": root, "caller": caller})
        return {"root": root, "synced": True}


# ----------------------------------------------------------------------------- executable green tests


def test_refuses_input_not_passed_to_caller(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_worker1", seat=f"program:{PROG}", holds_seat=1)
        mid = _seed_passed_message(store, to=f"program:{PROG}", passed_to="ses_other", state="waiting")
        stopped: list[tuple[str, int | None]] = []

        rc = asyncio.run(
            oc_card.run_stop(
                _stop_ns(stop_kind="done", covers=f"M-{mid}"),
                store=store,
                env=env,
                engine_stop=lambda s, g: stopped.append((s, g)),
            )
        )
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["error"]["code"] == "covers_not_passed"
        assert stopped == []

        row = store.read("SELECT covered_seq, stop_kind FROM sessions WHERE id = ?", ("ses_worker1",))[0]
        assert (row["covered_seq"], row["stop_kind"]) == (0, None)
    finally:
        store.close()


def test_no_identity_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        stopped: list[tuple[str, int | None]] = []

        rc = asyncio.run(
            oc_card.run_stop(
                _stop_ns(stop_kind="done", covers="M-1"),
                store=store,
                env={},
                engine_stop=lambda s, g: stopped.append((s, g)),
            )
        )
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["error"]["code"] == "no_identity"
        assert stopped == []
    finally:
        store.close()


def test_stopped_caller_can_cover_its_input_and_stop_idempotently(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_closed", stopped=True)
        mid = _seed_passed_message(store, to="ses_closed", passed_to="ses_closed", passed_seq=1)
        stopped: list[tuple[str, int | None]] = []

        rc = asyncio.run(
            oc_card.run_stop(
                _stop_ns(stop_kind="done", covers=f"M-{mid}", close=True),
                store=store,
                env=env,
                engine_stop=lambda s, g: stopped.append((s, g)),
            )
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        assert stopped == []  # Core returned no new close effect for the already stopped row.

        row = store.read("SELECT covered_seq, stop_kind FROM sessions WHERE id = ?", ("ses_closed",))[0]
        assert (row["covered_seq"], row["stop_kind"]) == (1, "done")
    finally:
        store.close()


def test_write_birth_raises_without_swallow_or_kind() -> None:
    # `by` is required (no 'launcher' default); `kind=` is rejected.
    with pytest.raises(TypeError):
        oc_card.validate_birth("purpose text")  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="by is required"):
        oc_card.validate_birth("purpose text", by="  ")
    with pytest.raises(TypeError):
        asyncio.run(oc_card.write_birth(None, PROG, purpose="p", by="ses_1", kind="quick"))  # type: ignore[call-arg]

    # Write failures propagate loudly without swallowing (never return None).
    broken = _FakeCardsWriter(error=RuntimeError("upstream_outcome_unknown"))
    with pytest.raises(RuntimeError, match="upstream_outcome_unknown"):
        asyncio.run(oc_card.write_birth(None, PROG, purpose="p", by="ses_1", cards=broken))

    ok_writer = _FakeCardsWriter()
    res = asyncio.run(oc_card.write_birth(None, PROG, purpose="initial goal", by="ses_1", cards=ok_writer))
    assert res["by"] == "ses_1"
    assert "kind" not in ok_writer.calls[0]

    for deleted in ("default_writer", "require_hold", "resume_card", "wait_parser", "run_wait"):
        assert not hasattr(oc_card, deleted), f"{deleted} must be deleted from oc_card"


def test_pin_is_loud_and_fails_by_name(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_lead", seat=f"program:{PROG}", holds_seat=1)
        writer = _FakeCardsWriter()

        # Real oc_freeze.pin_node (from 7b on faccda201) receives daemon refusal -> EXIT_PIN_FAILED = 7.
        wf_refused = _FakeWorkflowy({
            ("node", "pin"): {
                "success": False,
                "detail": {"pinned": [], "refused": [{"handle": "[ap:HALT01]", "reason": "frozen_target"}]},
            },
        })
        rc = asyncio.run(
            oc_card.run(
                _card_ns(result="Need decision", state="halted", pin=["[ap:HALT01]"]),
                store=store,
                env=env,
                wf=wf_refused,
                cards_factory=lambda: writer,
            )
        )
        assert rc == oc_card.EXIT_PIN_FAILED == 7
        # Card write committed and was NOT rolled back.
        assert len(writer.calls) == 1
        assert writer.calls[0]["state"] == "halted"
        assert writer.calls[0]["by"] == "ses_lead"
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["pin_failed"][0]["handle"] == "[ap:HALT01]"
        assert "frozen_target" in payload["pin_failed"][0]["error"]

        # Positive pin path via real oc_freeze.pin_node returns 0.
        wf_ok = _FakeWorkflowy({
            ("node", "pin"): {
                "success": True,
                "detail": {"pinned": [{"handle": "[ap:HALT01]", "node": "u1"}], "refused": []},
            },
        })
        rc_ok = asyncio.run(
            oc_card.run(
                _card_ns(result="Halted cleanly", state="halted", pin=["[ap:HALT01]"]),
                store=store,
                env=env,
                wf=wf_ok,
                cards_factory=lambda: writer,
            )
        )
        assert rc_ok == 0
        assert wf_ok.calls == [
            (
                "node",
                "pin",
                {"handles": ["[ap:HALT01]"], "reason": "halted: written when the program resumes", "by": "ses_lead"},
            )
        ]
    finally:
        store.close()


def test_done_freezes_nothing(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_lead", seat=f"program:{PROG}", holds_seat=1)
        writer = _FakeCardsWriter()
        wf = _FakeWorkflowy()

        rc = asyncio.run(
            oc_card.run(
                _card_ns(result="All done", state="done", no_report="short task"),
                store=store,
                env=env,
                wf=wf,
                cards_factory=lambda: writer,
            )
        )
        assert rc == 0
        assert len(writer.calls) == 1
        assert wf.calls == []
    finally:
        store.close()


def test_result_needs_explicit_done_or_halted(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_lead", seat=f"program:{PROG}", holds_seat=1)
        writer = _FakeCardsWriter()

        with pytest.raises(ValueError, match="requires explicit --done or --halted"):
            asyncio.run(
                oc_card.run(
                    _card_ns(result="Finished without state"),
                    store=store,
                    env=env,
                    wf=_FakeWorkflowy(),
                    cards_factory=lambda: writer,
                )
            )
        assert writer.calls == []
    finally:
        store.close()


def test_why_refuses_unknown_and_never_coerces(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_lead", seat=f"program:{PROG}", holds_seat=1)
        writer = _FakeCardsWriter()

        for bad_why in ("revised", "other", "initial"):
            with pytest.raises(ValueError, match="steered, discovery, backfill"):
                asyncio.run(
                    oc_card.run(
                        _card_ns(purpose="Revised goal", why=bad_why),
                        store=store,
                        env=env,
                        wf=_FakeWorkflowy(),
                        cards_factory=lambda: writer,
                    )
                )
        assert writer.calls == []

        # Omitted --why passes why=None (zero coercion to 'steered' or 'revised').
        rc_none = asyncio.run(
            oc_card.run(
                _card_ns(purpose="Revised goal", why=None),
                store=store,
                env=env,
                wf=_FakeWorkflowy(),
                cards_factory=lambda: writer,
            )
        )
        assert rc_none == 0
        assert writer.calls[-1]["why"] is None

        # Valid --why value passes verbatim.
        rc_disc = asyncio.run(
            oc_card.run(
                _card_ns(purpose="Revised goal 2", why="discovery"),
                store=store,
                env=env,
                wf=_FakeWorkflowy(),
                cards_factory=lambda: writer,
            )
        )
        assert rc_disc == 0
        assert writer.calls[-1]["why"] == "discovery"
    finally:
        store.close()


def test_each_closed_pair_has_one_consumer_dispatch(tmp_path: Path) -> None:
    """Directly proves oc_card.run_stop's own single-consumer dispatch for seal vs non-seal closes."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind="quick")
        env = _seed_session(store, "ses_lead", program=PROG, seat=f"program:{PROG}", holds_seat=1)

        # Case A: seal is set -> finish_fn is the ONE consumer; oc_card runs ZERO direct engine stops.
        direct_stops: list[tuple[str, int | None]] = []
        finish_calls: list[dict[str, Any]] = []

        def fake_stop_sealed(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "covered_seq": 1,
                "changed": True,
                "closes": [],
                "seal": {
                    "sealed": True,
                    "already_sealed": False,
                    "returned": [],
                    "closed": [("ses_helper", 1), ("ses_lead", 1)],
                    "tenures_ended": [f"program:{PROG}"],
                },
            }

        async def fake_finish(answer: dict[str, Any], **kwargs: Any) -> list[str]:
            finish_calls.append({"answer": answer, **kwargs})
            return []

        rc_a = asyncio.run(
            oc_card.run_stop(
                _stop_ns(stop_kind="done", covers="M-1"),
                store=store,
                env=env,
                stop_fn=fake_stop_sealed,
                finish_fn=fake_finish,
                engine_stop=lambda s, g: direct_stops.append((s, g)),
            )
        )
        assert rc_a == 0
        assert len(finish_calls) == 1
        assert direct_stops == []

        # Case B: seal is None -> oc_card runs I-8 engine stop once per pair, caller's own LAST, zero finish_fn.
        finish_calls.clear()

        def fake_stop_closes(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "covered_seq": 2,
                "changed": True,
                "closes": [("ses_lead", 1), ("ses_other", 3)],
                "seal": None,
            }

        rc_b = asyncio.run(
            oc_card.run_stop(
                _stop_ns(stop_kind="done", covers="M-2", close=True),
                store=store,
                env=env,
                stop_fn=fake_stop_closes,
                finish_fn=fake_finish,
                engine_stop=lambda s, g: direct_stops.append((s, g)),
            )
        )
        assert rc_b == 0
        assert finish_calls == []
        assert direct_stops == [("ses_other", 3), ("ses_lead", 1)]
    finally:
        store.close()


def test_card_run_explicit_db_writes_only_selected_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """WO-2: explicit --db forwards active_store into ProgramCards(store=active_store), leaving OC_ENGINE_DIR untouched."""
    from engine.prog import cards as cards_schema, reports as reports_schema

    default_dir = tmp_path / "default_engine"
    explicit_dir = tmp_path / "explicit_engine"
    default_dir.mkdir()
    explicit_dir.mkdir()
    monkeypatch.setenv("OC_ENGINE_DIR", str(default_dir))

    db_a = explicit_dir / "engine.sqlite3"
    db_b = default_dir / "engine.sqlite3"

    for db_file in (db_a, db_b):
        st = Store.open(db_file, create=True)
        try:
            state_schema.ensure(st)
            from engine.purge import schema as purge_schema
            purge_schema.ensure(st)
            ensure_mark_schema(st)
            cards_schema.ensure(st)
            reports_schema.ensure(st)
            _seed_program(st, PROG)
            env = _seed_session(st, "ses_lead_db", seat=f"program:{PROG}", holds_seat=1)
        finally:
            st.close()

    wf = _FakeWorkflowy({
        ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:PAGEA1]"}},
        ("node", "move"): {"success": True},
    })
    rc = asyncio.run(
        oc_card.run(
            _card_ns(purpose="Written only to explicit store A", db=str(db_a)),
            env=env,
            wf=wf,
        )
    )
    assert rc == 0

    with Store.reader(db_a) as reader_a, Store.reader(db_b) as reader_b:
        card_a = cards_schema.CardsStore.get_card(reader_a, PROG)
        card_b = cards_schema.CardsStore.get_card(reader_b, PROG)
    assert card_a is not None
    assert card_a["purpose_text"] == "Written only to explicit store A"
    assert card_a["card_ap"] == "[ap:PAGEA1]"
    assert card_b is None


def test_card_show_uses_program_cards_load_for_pause_open_report_and_over_ten_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """WO-4: --show uses ProgramCards.load so pause, open-report opener, title, and >10 reports all render cleanly."""
    from engine.prog import cards as cards_schema, reports as reports_schema
    import phone_links_server

    monkeypatch.setattr(phone_links_server, "address", lambda ident: f"https://test.invalid/r/{ident}/")
    store = _open_store(tmp_path)
    try:
        cards_schema.ensure(store)
        reports_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO programs (
                    id, kind, title, started_at, started_by, excluded_families,
                    paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                    lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                    notes_ap, skyview, brief, project_map
                ) VALUES (
                    ?, 'full', 'Paused Full Program', 100.0, 'ses_init', '[]',
                    'forever', NULL, NULL, NULL, NULL, NULL,
                    'open', NULL, NULL, 'Dan waiting on review', '[ap:REF001]',
                    NULL, NULL, NULL, NULL
                )""",
                (PROG,),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
                "VALUES ('ses_card_show_prim', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0)"
            )
        with store.write("prog") as tx:
            for idx in range(1, 11):
                rap = f"[ap:RPT{idx:03d}]"
                tx.execute(
                    "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, "
                    "created_at, landed_at, landed_by, version) VALUES (?, ?, ?, 'stop', 'landed', ?, ?, ?, 1)",
                    (rap, f"Report {idx}", PROG, 1000.0 + idx, 1000.5 + idx, f"ses_land{idx}"),
                )
            # 11th (newest) report is still in progress with an explicit opener in prog_report_briefs.
            tx.execute(
                "INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, created_at, version) "
                "VALUES ('[ap:RPT011]', 'Active Writing Report', ?, 'stop', 'writing', 1011.0, 1)",
                (PROG,),
            )
            tx.execute(
                "INSERT INTO prog_report_briefs(report_ap, seq, opened_at, opened_by) "
                "VALUES ('[ap:RPT011]', 1, 1011.0, 'ses_opener11')"
            )
        cards_schema.CardsStore(store).upsert_card(
            PROG,
            caller="ses_card_show_prim",
            env={"OPENCODE_SESSION_ID": "ses_card_show_prim"},
            purpose_text="Ship cleanly",
            purpose_at=1000.0,
            purpose_by="ses_init",
            purpose_rev=1,
            result_text="Finished all pieces",
            result_at=1020.0,
            result_by="ses_init",
            result_state="done",
            result_report_ap="[ap:RPT001]",
        )

        rc = asyncio.run(oc_card.run(_card_ns(show=True, json=False), store=store))
        out = capsys.readouterr().out
        assert rc == 0
        assert f"📇 Card · Paused Full Program · {PROG}" in out
        assert "Paused · until forever · why: Dan waiting on review · ref: [ap:REF001]" in out
        reports_line = next(ln for ln in out.splitlines() if ln.startswith("**Reports**"))
        assert "ses_opener11" in reports_line
        assert "writer not recorded" not in reports_line
        assert "HTML report → Report 1 · [ap:RPT001]" in out

        # Missing card returns exit 1 naming not_found.
        rc_miss = asyncio.run(oc_card.run(_card_ns(program="[ap:MISS99]", show=True, json=False), store=store))
        err_miss = capsys.readouterr().err
        assert rc_miss == 1
        assert "not_found" in err_miss
    finally:
        store.close()


def test_card_sync_and_card_page_with_show_and_without_show(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """WO-4: --card-page/--sync with --show load display card via ProgramCards.load; without --show format handle cleanly."""
    from engine.prog import cards as cards_schema, reports as reports_schema

    store = _open_store(tmp_path)
    try:
        cards_schema.ensure(store)
        reports_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO programs (
                    id, kind, title, started_at, started_by, excluded_families,
                    paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                    lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                    notes_ap, skyview, brief, project_map
                ) VALUES (
                    ?, 'full', 'Sync Show Program', 100.0, 'ses_init', '[]',
                    'forever', NULL, NULL, NULL, NULL, NULL,
                    'open', NULL, NULL, 'sync display check', '[ap:REF002]',
                    NULL, NULL, NULL, NULL
                )""",
                (PROG,),
            )
        env = _seed_session(store, "ses_sync_lead", seat=f"program:{PROG}", holds_seat=1)
        wf = _FakeWorkflowy()

        # 1. --card-page "[ap:PAGE01]" --show renders card without AttributeError.
        rc1 = asyncio.run(
            oc_card.run(_card_ns(card_page="[ap:PAGE01]", show=True, json=False), store=store, env=env, wf=wf)
        )
        out1 = capsys.readouterr().out
        assert rc1 == 0
        assert f"📇 Card · Sync Show Program · {PROG}" in out1
        assert "Paused · until forever · why: sync display check · ref: [ap:REF002]" in out1

        # 2. --card-page without --show formats page handle cleanly (text and --json).
        rc2 = asyncio.run(
            oc_card.run(_card_ns(card_page="[ap:PAGE01]", show=False, json=False), store=store, env=env, wf=wf)
        )
        out2 = capsys.readouterr().out
        assert rc2 == 0 and "[ap:PAGE01]" in out2

        rc2j = asyncio.run(
            oc_card.run(_card_ns(card_page="[ap:PAGE01]", show=False, json=True), store=store, env=env, wf=wf)
        )
        out2j = json.loads(capsys.readouterr().out)
        assert rc2j == 0 and out2j == {"program": PROG, "card_ap": "[ap:PAGE01]"}

        # 3. --sync --show renders card without AttributeError.
        rc3 = asyncio.run(oc_card.run(_card_ns(sync=True, show=True, json=False), store=store, env=env, wf=wf))
        out3 = capsys.readouterr().out
        assert rc3 == 0
        assert f"📇 Card · Sync Show Program · {PROG}" in out3
        assert "Paused · until forever · why: sync display check · ref: [ap:REF002]" in out3

        # 4. --sync without --show formats page handle cleanly (text and --json).
        rc4 = asyncio.run(oc_card.run(_card_ns(sync=True, show=False, json=False), store=store, env=env, wf=wf))
        out4 = capsys.readouterr().out
        assert rc4 == 0 and "[ap:PAGE01]" in out4

        rc4j = asyncio.run(oc_card.run(_card_ns(sync=True, show=False, json=True), store=store, env=env, wf=wf))
        out4j = json.loads(capsys.readouterr().out)
        assert rc4j == 0 and out4j == {"program": PROG, "card_ap": "[ap:PAGE01]"}
    finally:
        store.close()


# ----------------------------------------------------------------------------- named expected-reds owned by Unit 2 (B8/D1/D3/B2)


def test_stop_covers_named_input(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 B8 (sessions.stop missing locked closes/seal keys)."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_w1", seat=None, holds_seat=0)
        mid = _seed_passed_message(store, to="ses_w1", passed_to="ses_w1", passed_seq=3)

        rc = asyncio.run(oc_card.run_stop(_stop_ns(stop_kind="partial", covers=f"M-{mid}"), store=store, env=env))
        assert rc == 0
        row = store.read("SELECT covered_seq, stop_kind FROM sessions WHERE id = ?", ("ses_w1",))[0]
        assert (row["covered_seq"], row["stop_kind"]) == (3, "partial")
    finally:
        store.close()


def test_lead_stop_writes_stance(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 B8 (sessions.stop missing locked closes/seal keys)."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_lead", seat=f"program:{PROG}", holds_seat=1)
        mid = _seed_passed_message(store, to=f"program:{PROG}", passed_to="ses_lead", passed_seq=1)

        rc = asyncio.run(
            oc_card.run_stop(_stop_ns(stop_kind="halted", covers=f"M-{mid}", note="blocked on spec"), store=store, env=env)
        )
        assert rc == 0
        row = store.read("SELECT stance, stance_note FROM programs WHERE id = ?", (PROG,))[0]
        assert (row["stance"], row["stance_note"]) == ("halted", "blocked on spec")
    finally:
        store.close()


def test_done_sends_one_inbox_notice(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 B8 (sessions.stop missing --done role:inbox notice and closes/seal keys)."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind="full")
        env = _seed_session(store, "ses_lead", seat=f"program:{PROG}", holds_seat=1)
        mid = _seed_passed_message(store, to=f"program:{PROG}", passed_to="ses_lead", passed_seq=1)

        rc = asyncio.run(oc_card.run_stop(_stop_ns(stop_kind="done", covers=f"M-{mid}"), store=store, env=env))
        assert rc == 0
        notices = store.read("SELECT id FROM messages WHERE \"to\" = 'role:inbox' AND kind = 'notice'")
        assert len(notices) == 1
    finally:
        store.close()


def test_stop_with_close_records_self_close_without_aborting(tmp_path: Path) -> None:
    """Core commits the self-close; the OpenCode adapter records no abort."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_w2")
        mid = _seed_passed_message(store, to="ses_w2", passed_to="ses_w2", passed_seq=1)
        stopped: list[tuple[str, int | None]] = []

        rc = asyncio.run(
            oc_card.run_stop(
                _stop_ns(stop_kind="done", covers=f"M-{mid}", close=True),
                store=store,
                env=env,
                engine_stop=lambda s, g: stopped.append((s, g)),
            )
        )
        assert rc == 0
        assert stopped == []
        _assert_self_no_abort(store, "ses_w2")
        # The closing stop commits an act-stop (OpenCode stop_act_generation = 0, [ap:MTAN2E] rev 2).
        row = store.read("SELECT live_state, stop_act_generation FROM sessions WHERE id = ?", ("ses_w2",))[0]
        assert (row["live_state"], row["stop_act_generation"]) == ("stopped", 0)
    finally:
        store.close()


@pytest.mark.parametrize(
    ("finish", "close"),
    [("partial", True), ("partial", False), ("done", True), ("done", False), ("failed", False), ("halted", False), ("handoff", False)],
)
def test_waiting_session_finishes_on_the_same_message(tmp_path: Path, capsys, finish: str, close: bool) -> None:
    """A background command can wake a waiting session with no new message; its finish must be recorded and ring the starter."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_bg")
        mid = _seed_passed_message(store, to="ses_bg", passed_to="ses_bg", passed_seq=8)
        ring = {"kind": "ring", "wake": f"covered:{mid}"}

        def stop(kind: str, **extra: Any) -> int:
            return asyncio.run(
                oc_card.run_stop(
                    _stop_ns(stop_kind=kind, covers=f"M-{mid}", json=False, **extra),
                    store=store, env=env, engine_stop=lambda s, g: None,
                )
            )

        assert stop("waiting", note="collecting") == 0
        with store.write("state") as tx:
            assert messages.evaluate_wake(tx, ring, now=20.0)[0] is False
        capsys.readouterr()

        assert stop(finish, note="two cases remain", close=close) == 0
        assert capsys.readouterr().out == f"stop · ses_bg · --{finish} · covers M-{mid} · seq 8\n"
        row = store.read("SELECT covered_seq, stop_kind, stop_note, live_state FROM sessions WHERE id = 'ses_bg'")[0]
        assert (row["covered_seq"], row["stop_kind"], row["stop_note"]) == (8, finish, "two cases remain")
        assert (row["live_state"] == "stopped") is close
        with store.write("state") as tx:
            assert messages.evaluate_wake(tx, ring, now=30.0)[:2] == (True, f"covered:{finish}")

        # The finish stands: a late waiting or a second outcome on the same message changes nothing and says so.
        for late in ("waiting", "failed" if finish != "failed" else "done"):
            assert stop(late, note="late") == 0
            assert capsys.readouterr().out == (
                f"stop · ses_bg · nothing changed: seq 8 is already covered, recorded as --{finish} (asked: --{late} for M-{mid})\n"
            )
        after = store.read("SELECT stop_kind, stop_note FROM sessions WHERE id = 'ses_bg'")[0]
        assert (after["stop_kind"], after["stop_note"]) == (finish, "two cases remain")
    finally:
        store.close()


def test_waiting_quick_lead_finishes_its_program_on_the_same_message(tmp_path: Path) -> None:
    """The lead's done after a waiting stop on one message seals the quick program and sends one finish notice."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind="quick")
        env = _seed_session(store, "ses_lead", seat=f"program:{PROG}", holds_seat=1)
        mid = _seed_passed_message(store, to=f"program:{PROG}", passed_to="ses_lead", passed_seq=1)
        for kind in ("waiting", "done", "done"):
            res = sessions.stop(store, caller="ses_lead", covers=mid, kind=kind, env=env, now=100.0)
        assert res["changed"] is False
        row = store.read("SELECT stance, lifecycle FROM programs WHERE id = ?", (PROG,))[0]
        assert (row["stance"], row["lifecycle"]) == ("done", "sealed")
        assert len(store.read("SELECT id FROM messages WHERE key LIKE 'stop-done:%'")) == 1
    finally:
        store.close()


def test_finish_on_an_older_message_says_nothing_was_recorded(tmp_path: Path, capsys) -> None:
    """A stop naming a message older than the covered one stays a no-op, and the command no longer reports it as recorded."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_old")
        older = _seed_passed_message(store, to="ses_old", passed_to="ses_old", passed_seq=1)
        newer = _seed_passed_message(store, to="ses_old", passed_to="ses_old", passed_seq=2)
        for kind, mid in (("waiting", newer), ("done", older)):
            rc = asyncio.run(oc_card.run_stop(_stop_ns(stop_kind=kind, covers=f"M-{mid}", json=False), store=store, env=env))
            assert rc == 0
        assert capsys.readouterr().out.splitlines()[-1] == (
            f"stop · ses_old · nothing changed: seq 2 is already covered, recorded as --waiting (asked: --done for M-{older})"
            " · to record it, cover the newest message delivered to you"
        )
        assert store.read("SELECT stop_kind FROM sessions WHERE id = 'ses_old'")[0]["stop_kind"] == "waiting"
    finally:
        store.close()


def test_close_on_done_closes_at_done_only(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 D3/B8 (sessions.stop missing locked closes/seal return)."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        env = _seed_session(store, "ses_cod", close_on_done=1)
        m1 = _seed_passed_message(store, to="ses_cod", passed_to="ses_cod", passed_seq=1)
        m2 = _seed_passed_message(store, to="ses_cod", passed_to="ses_cod", passed_seq=2)
        stopped: list[tuple[str, int | None]] = []

        rc1 = asyncio.run(
            oc_card.run_stop(
                _stop_ns(stop_kind="partial", covers=f"M-{m1}"),
                store=store,
                env=env,
                engine_stop=lambda s, g: stopped.append((s, g)),
            )
        )
        assert rc1 == 0
        assert stopped == []

        rc2 = asyncio.run(
            oc_card.run_stop(
                _stop_ns(stop_kind="done", covers=f"M-{m2}"),
                store=store,
                env=env,
                engine_stop=lambda s, g: stopped.append((s, g)),
            )
        )
        assert rc2 == 0
        assert stopped == []
        _assert_self_no_abort(store, "ses_cod")
    finally:
        store.close()


def test_quick_lead_done_seals_stops_others_and_does_not_abort_self(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 D1/B2/B8 & B6/F2 (sessions.stop returning SealAnswer + Room.dev_artifacts)."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind="quick", lifecycle="open")
        env = _seed_session(store, "ses_qlead", program=PROG, seat=f"program:{PROG}", holds_seat=1)
        _seed_session(store, "ses_qhelper", program=PROG)
        mid = _seed_passed_message(store, to=f"program:{PROG}", passed_to="ses_qlead", passed_seq=1)
        stopped: list[tuple[str, int | None]] = []
        wf = _FakeWorkflowy({
            ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL21]"}},
        })
        rc = asyncio.run(
            oc_card.run_stop(
                _stop_ns(stop_kind="done", covers=f"M-{mid}"),
                store=store,
                env=env,
                wf=wf,
                engine_stop=lambda s, g: stopped.append((s, g)),
            )
        )
        assert rc == 0
        assert stopped == [("ses_qhelper", 1)]
        _assert_self_no_abort(store, "ses_qlead")
    finally:
        store.close()


def test_quick_done_seals_nothing_unless_open_unkept_and_unpaused(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 D1/B8 (sessions.stop paused_until guard + locked closes/seal return)."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind="quick", lifecycle="open", paused_until="forever")
        env = _seed_session(store, "ses_qlead2", program=PROG, seat=f"program:{PROG}", holds_seat=1)
        mid = _seed_passed_message(store, to=f"program:{PROG}", passed_to="ses_qlead2", passed_seq=1)

        rc = asyncio.run(oc_card.run_stop(_stop_ns(stop_kind="done", covers=f"M-{mid}"), store=store, env=env))
        assert rc == 0
        row = store.read("SELECT lifecycle FROM programs WHERE id = ?", (PROG,))[0]
        assert row["lifecycle"] == "open"
    finally:
        store.close()


def test_each_closed_pair_has_one_consumer(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 B8 (sessions.stop returning locked closes/seal)."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind="quick", lifecycle="open")
        env = _seed_session(store, "ses_qlead3", program=PROG, seat=f"program:{PROG}", holds_seat=1)
        mid = _seed_passed_message(store, to=f"program:{PROG}", passed_to="ses_qlead3", passed_seq=1)
        stopped: list[tuple[str, int | None]] = []
        wf = _FakeWorkflowy({
            ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL22]"}},
        })
        rc = asyncio.run(
            oc_card.run_stop(
                _stop_ns(stop_kind="done", covers=f"M-{mid}", close=True),
                store=store,
                env=env,
                wf=wf,
                engine_stop=lambda s, g: stopped.append((s, g)),
            )
        )
        assert rc == 0
        assert stopped == []
        _assert_self_no_abort(store, "ses_qlead3")
    finally:
        store.close()
