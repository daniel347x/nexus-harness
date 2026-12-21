"""Unit 3 checkpoint 3e (U3-P10) tests for case-4 cold-bootstrap claude_manager_headless.

All tests run exclusively inside pytest's ``tmp_path`` with a real ``engine.store.Store``
and never touch any live store or live prompt preview file.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
import uuid

import pytest

import claude_manager_headless as cmh
from claude_headless import manager as manager_mod
from engine.room import Room
from engine.purge import schema as purge_schema
from engine.state import StateRefused, schema as state_schema
from engine.supervision import schema as supervision_schema
from engine.store import Store as EngineStore


@pytest.fixture(autouse=True)
def _isolate_manager_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirect publish_manager_prompt away from the operator's state folder into tmp_path."""
    monkeypatch.setattr(manager_mod, "latest_prompt_path", lambda: tmp_path / "manager-prompt-latest.md")


def _open_state_store(tmp_path: Path, name: str = "engine.sqlite3") -> EngineStore:
    store = EngineStore.open(tmp_path / name, create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    return store


def _seed_session(
    tx: Any,
    sid: str,
    *,
    role: str = "manager",
    engine: str = "claude",
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    live_state: str = "running",
) -> None:
    # [ap:40QKKD] rev 5 §2.1: seed live_state instead of retired close_requested_at.
    binding_sha = hashlib.sha256(f"bind-{sid}".encode("utf-8")).hexdigest()
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256,
            spool, read_offset, seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, live_state,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, NULL, NULL, NULL, ?,
            NULL, 'claude-opus-4-6', NULL, NULL,
            1, 4242, 1000, 'boot-test', ?,
            NULL, NULL, ?, ?, ?, NULL,
            0, NULL, NULL,
            NULL, NULL, NULL,
            100.0, NULL, ?,
            NULL, 'freestanding', NULL, NULL, NULL,
            NULL, 0, NULL, NULL, NULL
        )""",
        (sid, engine, role, binding_sha, seat, seat_number, holds_seat, live_state),
    )


class FakeHostClient:
    """Minimal host client double standing in for unbuilt Unit 3 checkpoint 3b Host.launch.

    In production (Unit 3 checkpoint 3b), ``Host.launch`` owns inserting the launched
    ``sessions`` row into ``engine.sqlite3`` before returning; ``claude_manager_headless``
    never inserts into ``sessions`` itself.
    """

    def __init__(self, store: EngineStore) -> None:
        self.store = store
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        self.calls.append((method, dict(params)))
        assert method == "launch"
        assert "labels" not in params
        assert params["resume"] is False
        assert params["role"] == "manager"
        assert params["seat"] == "role:primary"
        assert "prompt_source" in params
        sid = "cc-" + params["native_uuid"]
        with self.store.write("state") as tx:
            _seed_session(tx, sid, role="manager", engine="claude", seat=params["seat"])
        return {
            "execution_id": sid,
            "native_uuid": params["native_uuid"],
            "role": params["role"],
        }


def _launch_args(*extra: str) -> Any:
    return cmh.build_parser().parse_args(
        ["launch", "--model", "claude-opus-4-6", "--effort", "high", *extra]
    )


def test_fresh_launch_binds_primary_by_case_4_only_with_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ambient session identity env vars must be ignored by pure case-4 cold bootstrap (caller=None, env={}).
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-00000000-0000-4000-8000-000000000099")
    monkeypatch.setenv("CC_CONTEXT_GENERATION", "99")
    monkeypatch.setenv("CC_CONTEXT_BINDING", "stale-ambient-binding")

    store = _open_state_store(tmp_path)
    try:
        client = FakeHostClient(store)

        # First bind without --number is refused by engine.state.sessions.seat with number_required.
        with pytest.raises(StateRefused) as missing_num:
            cmh.run_launch(client, _launch_args(), store=store)
        assert missing_num.value.code == "number_required"
        assert Room.over(store).seat("role:primary")["data"]["status"] == "no_holder"

        # First bind with explicit --number 420 succeeds via case 4 and seats role:primary.
        u1 = str(uuid.uuid4())
        res1 = cmh.run_launch(client, _launch_args("--uuid", u1, "--number", "420"), store=store)
        expected_sid1 = "cc-" + u1
        assert res1["status"] == "launch_requested"
        assert res1["sent"] is False
        assert res1["session"] == expected_sid1
        assert res1["seat"] == "role:primary"
        assert res1["seat_number"] == 420
        assert res1["previous_holder"] is None
        assert isinstance(res1["seat_input"], int) and res1["seat_input"] > 0
        # Cold-bootstrap Manager launches with seat='role:primary', so no automatic birth deadline exists.
        assert Room.over(store).deadline(expected_sid1)["data"]["deadline_id"] is None

        seat_after_first = Room.over(store).seat("role:primary")
        assert seat_after_first["ok"] is True
        assert seat_after_first["data"]["status"] == "held"
        assert seat_after_first["data"]["holder"] == expected_sid1
        assert seat_after_first["data"]["seat_number"] == 420
        assert seat_after_first["data"]["seat_input"] == res1["seat_input"]

        # [ap:40QKKD] rev 5 §2.1/§4.3/§5.1: a stopped holder still holds role:primary and wakes on mail,
        # so case-4 cold bootstrap refuses primary_already_seated until the holder is purged.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET live_state = 'stopped', stop_act_generation = 1 WHERE id = ?",
                (expected_sid1,),
            )
        with pytest.raises(cmh.PrimaryAlreadySeatedError) as stopped_refusal:
            cmh.run_launch(client, _launch_args(), store=store)
        assert stopped_refusal.value.code == "primary_already_seated"

        # Once the outgoing holder has purge_state='purged', case 4 can bind the replacement
        # without --number (incrementing seat_number to 421) and refuses an explicit --number.
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, state, plan_count, members_json) "
                "VALUES (?, 'claude', 'purged', 0, '[]')",
                (expected_sid1,),
            )

        with pytest.raises(StateRefused) as extra_num:
            cmh.run_launch(client, _launch_args("--number", "999"), store=store)
        assert extra_num.value.code == "number_refused"

        u2 = str(uuid.uuid4())
        res2 = cmh.run_launch(client, _launch_args("--uuid", u2), store=store)
        expected_sid2 = "cc-" + u2
        assert res2["session"] == expected_sid2
        assert res2["seat_number"] == 421
        assert res2["previous_holder"] == expected_sid1

        seat_after_second = Room.over(store).seat("role:primary")
        assert seat_after_second["ok"] is True
        assert seat_after_second["data"]["status"] == "held"
        assert seat_after_second["data"]["holder"] == expected_sid2
        assert seat_after_second["data"]["seat_number"] == 421
    finally:
        store.close()


def test_launch_refuses_when_primary_already_seated(tmp_path: Path) -> None:
    store = _open_state_store(tmp_path)
    try:
        live_holder = "cc-" + str(uuid.uuid4())
        with store.write("state") as tx:
            _seed_session(
                tx,
                live_holder,
                role="manager",
                engine="claude",
                seat="role:primary",
                seat_number=422,
                holds_seat=1,
                live_state="running",
            )

        client = FakeHostClient(store)
        with pytest.raises(cmh.PrimaryAlreadySeatedError) as exc:
            cmh.run_launch(client, _launch_args("--number", "423"), store=store)
        assert exc.value.code == "primary_already_seated"
        assert "primary_already_seated" in str(exc.value)
        assert live_holder in str(exc.value)
        # Refused BEFORE calling host or publishing the prompt preview.
        assert client.calls == []
        assert not (tmp_path / "manager-prompt-latest.md").exists()
    finally:
        store.close()


def test_launch_writes_seat_input(tmp_path: Path) -> None:
    # Explicit --first-input text lands in messages and sessions.seat_input.
    store1 = _open_state_store(tmp_path, "engine1.sqlite3")
    try:
        client1 = FakeHostClient(store1)
        explicit_text = "Cold bootstrap instructions for Manager-Session-423."
        res1 = cmh.run_launch(
            client1,
            _launch_args("--number", "423", "--first-input", explicit_text),
            store=store1,
        )
        msg1 = store1.read(
            'SELECT id, key, kind, sender, "to", body, delivery, state FROM messages WHERE id = ?',
            (res1["seat_input"],),
        )[0]
        assert msg1["to"] == res1["session"]
        assert msg1["kind"] == "steer"
        assert msg1["sender"] == "engine"
        assert msg1["body"] == explicit_text
        assert msg1["delivery"] == "steer"
        assert msg1["state"] == "waiting"
        sess1 = store1.read("SELECT seat_input FROM sessions WHERE id = ?", (res1["session"],))[0]
        assert sess1["seat_input"] == res1["seat_input"]
    finally:
        store1.close()

    # Default first instructions when neither --first-input nor --first-input-file is supplied.
    store2 = _open_state_store(tmp_path, "engine2.sqlite3")
    try:
        client2 = FakeHostClient(store2)
        res2 = cmh.run_launch(client2, _launch_args("--number", "424"), store=store2)
        msg2 = store2.read(
            'SELECT id, kind, sender, "to", body, delivery, state FROM messages WHERE id = ?',
            (res2["seat_input"],),
        )[0]
        assert msg2["to"] == res2["session"]
        assert msg2["kind"] == "steer"
        assert msg2["sender"] == "engine"
        assert msg2["body"] == cmh.DEFAULT_FIRST_INPUT
        assert msg2["delivery"] == "steer"
        assert msg2["state"] == "waiting"
        sess2 = store2.read("SELECT seat_input FROM sessions WHERE id = ?", (res2["session"],))[0]
        assert sess2["seat_input"] == res2["seat_input"]
    finally:
        store2.close()

    # --first-input-file reads UTF-8 file text; blank --first-input refuses before any host call.
    store3 = _open_state_store(tmp_path, "engine3.sqlite3")
    try:
        client3 = FakeHostClient(store3)
        with pytest.raises(ValueError):
            cmh.run_launch(client3, _launch_args("--number", "425", "--first-input", "   "), store=store3)
        assert client3.calls == []

        input_file = tmp_path / "first_input.txt"
        input_file.write_text("First instructions loaded from file.\n", encoding="utf-8")
        res3 = cmh.run_launch(
            client3,
            _launch_args("--number", "425", "--first-input-file", str(input_file)),
            store=store3,
        )
        msg3 = store3.read("SELECT body FROM messages WHERE id = ?", (res3["seat_input"],))[0]
        assert msg3["body"] == "First instructions loaded from file.\n"
    finally:
        store3.close()


def test_resume_subcommand_removed(tmp_path: Path) -> None:
    parser = cmh.build_parser()
    with pytest.raises(SystemExit) as resume_exit:
        parser.parse_args(["resume", "--uuid", str(uuid.uuid4())])
    assert resume_exit.value.code != 0

    with pytest.raises(SystemExit) as stamp_exit:
        parser.parse_args(
            ["launch", "--model", "claude-opus-4-6", "--effort", "high", "--manager-session", "420"]
        )
    assert stamp_exit.value.code != 0

    for removed_symbol in (
        "run_resume",
        "stored_prompt",
        "build_resume_params",
        "launch_labels",
        "drift_labels",
        "valid_manager_session",
        "_MANAGER_SESSION_RE",
    ):
        assert not hasattr(cmh, removed_symbol)

    scripts_dir = Path(cmh.__file__).resolve().parent
    assert not (scripts_dir / "claude_manager_interim.sh").exists()

    # prepare remains intact and writes no host call.
    out_path = tmp_path / "prepared.md"
    prep_args = parser.parse_args(["prepare", "--out", str(out_path)])
    prep = cmh.run_prepare(prep_args)
    assert prep["status"] == "prepared"
    assert out_path.exists()
    assert prep["latest_prompt_path"] == str(tmp_path / "manager-prompt-latest.md")
