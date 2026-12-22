"""Unit 2 checkpoint 2c core writer tests (`programs.py`, `sessions.py`, `messages.py`).

Private temporary / in-memory SQLite stores only; zero live-store touches.
"""
from __future__ import annotations

import hashlib
import inspect
from pathlib import Path
import sys
import threading
import time
import types
from typing import Any

import pytest

from engine import identity
from engine.identity import INIT_CGROUP_NS
from engine.room import Room
from engine.state import (
    CoreExtensions,
    FillerLoadError,
    StateRefused,
    close_write_modules,
    messages,
    process,
    programs,
    resume_write_modules,
    schema,
    seal_write_modules,
    seat_write_modules,
    sessions,
)
from engine.store import Store


def _only_stop_receipt(store, sid, *, tx=None):
    answer = Room.over(store).stop_receipts(sid, tx=tx)
    assert answer["ok"], answer
    assert len(answer["items"]) == 1
    receipt = answer["items"][0]
    assert receipt["session_id"] == sid and receipt["intent_kind"] == "core_act"
    return receipt


_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-4-6": {"family": "claude"},
        "google/gemini-4-neon": {"family": "gemini"},
        "openai/gpt-6-sol": {"family": "openai"},
        "deepseek/deepseek-4.1": {"family": "deepseek"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
    "ladders": {
        "safe_ladder": ["openai/gpt-6-sol", "google/gemini-4-neon"],
        "mixed_ladder": ["openai/gpt-6-sol", "deepseek/deepseek-4.1"],
    },
}


def _open_store(path: Path | None = None) -> Store:
    store = Store.memory() if path is None else Store.open(path, create=True)
    schema.ensure(store)
    from engine.alloc import schema as alloc_schema
    from engine.login import schema as login_schema
    from engine.operations import schema as operations_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    alloc_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    operations_schema.ensure(store)
    return store


@pytest.mark.parametrize("kind", ["same_file", "different_file", "missing_stored", "missing_reported", "moved", "null"])
def test_rev4_c45_c46_c47_c48_transcript_file_identity(tmp_path, monkeypatch, kind):
    import os

    canonical = tmp_path / "C/projects/x"
    canonical.mkdir(parents=True)
    (canonical / "s.jsonl").touch()
    for label in ("A", "B"):
        folder = tmp_path / label
        folder.mkdir()
        (folder / "projects").symlink_to(canonical.parent, target_is_directory=True)
    a, b = str(tmp_path / "A/projects/x/s.jsonl"), str(tmp_path / "B/projects/x/s.jsonl")
    if kind == "different_file":
        (tmp_path / "B/projects").unlink()
        (tmp_path / "B/projects/x").mkdir(parents=True)
        (tmp_path / "B/projects/x/s.jsonl").touch()
    if kind == "missing_stored":
        (tmp_path / "A/projects").unlink()
    if kind == "missing_reported":
        b = str(tmp_path / "B/projects/x/missing.jsonl")
    stats = []
    samefile = os.path.samefile
    def read_identity(left, right):
        stats.append((left, right))
        return samefile(left, right)
    monkeypatch.setattr(os.path, "samefile", read_identity)
    with _open_store() as store:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, generation, transcript_path, holds_seat, covered_seq, close_on_done) "
                "VALUES ('cc-transcript', 'claude', 'worker', ?, ?, 0, 0, 0)",
                (2 if kind == "moved" else 1, None if kind == "null" else a),
            )
        with store.write("state") as tx:
            result = sessions.record_transcript_path(tx, session="cc-transcript", generation=1, transcript_path=b)
            changes = tx.execute("SELECT changes()").fetchone()[0]
            stored = tx.execute("SELECT transcript_path FROM sessions WHERE id = 'cc-transcript'").fetchone()[0]
        assert result is (kind in ("same_file", "null"))
        assert stored == (b if kind == "null" else a)
        assert changes == (1 if kind == "null" else 0)
        assert stats == ([] if kind in ("moved", "null") else [(a, b)])


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _write_ownership_toml(
    tmp_path: Path,
    *,
    name: str = "ownership.toml",
    fillers_toml: str = "extension_fillers = []\n",
    families_toml: str = "message_key_families = []\n",
    extra_actors_toml: str = "",
    include_f4: bool = True,
    include_f8: bool = True,
) -> Path:
    path = tmp_path / name
    f4_block = (
        '[[extension_fillers]]\n'
        'piece = "F4"\n'
        'factory = "engine.app.fillers:build_f4_fillers"\n'
        'interfaces = ["X14"]\n'
        'store_modules = []\n'
    )
    f8_block = (
        '[[extension_fillers]]\n'
        'piece = "F8"\n'
        'factory = "engine.operations.fillers:build_f8_fillers"\n'
        'interfaces = ["X1", "X5", "X7", "X21"]\n'
        'store_modules = ["operations"]\n'
    )
    if include_f4 and 'piece = "F4"' not in fillers_toml:
        if fillers_toml.strip() == "extension_fillers = []":
            fillers_toml = f4_block
        elif fillers_toml.lstrip().startswith("[["):
            fillers_toml = fillers_toml.rstrip() + "\n\n" + f4_block
        else:
            fillers_toml = f4_block
    if include_f8 and 'piece = "F8"' not in fillers_toml:
        if fillers_toml.strip() == "extension_fillers = []":
            fillers_toml = f8_block
        elif fillers_toml.lstrip().startswith("[["):
            fillers_toml = fillers_toml.rstrip() + "\n\n" + f8_block
        else:
            fillers_toml = f8_block
    actors = (
        '[[non_session_actors]]\n'
        'id = "job:oc-engine-daily"\n'
        'kind = "job"\n'
        'unit = "oc-engine-daily.service"\n'
        'acts = ["own_failure", "scheduled_start", "close"]\n\n'
        '[[non_session_actors]]\n'
        'id = "job:oc-mem-claims"\n'
        'kind = "job"\n'
        'unit = "oc-mem-claims.service"\n'
        'acts = ["own_failure", "scheduled_start", "close"]\n\n'
        '[[non_session_actors]]\n'
        'id = "job:oc-boom"\n'
        'kind = "job"\n'
        'unit = "oc-boom.service"\n'
        'acts = ["own_failure", "notice"]\n\n'
        '[[non_session_actors]]\n'
        'id = "job:oc-base-warm"\n'
        'kind = "job"\n'
        'unit = "oc-base-warm.service"\n'
        'acts = ["own_failure", "warm_prompt"]\n\n'
        '[[non_session_actors]]\n'
        'id = "job:oc-standing-recover"\n'
        'kind = "job"\n'
        'unit = "oc-standing-recover.service"\n'
        'acts = ["own_failure", "standing_recover"]\n\n'
        '[[non_session_actors]]\n'
        'id = "job:oc-engine-retention"\n'
        'kind = "job"\n'
        'unit = "oc-engine-retention.service"\n'
        'acts = ["own_failure", "drop_body"]\n\n'
        '[[non_session_actors]]\n'
        'id = "app:oc-manager-app"\n'
        'kind = "app"\n'
        'unit = "oc-manager-app.service"\n'
        'acts = ["mail_send", "pause", "close", "seal", "reopen"]\n\n'
    )
    root_lines = ""
    table_blocks = ""
    for block in (fillers_toml, families_toml):
        if block.lstrip().startswith("[["):
            table_blocks += block + "\n"
        else:
            root_lines += block
    path.write_text(root_lines + "\n" + table_blocks + actors + extra_actors_toml, encoding="utf-8")
    return path


def _setup_cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str) -> None:
    ns_link = tmp_path / f"ns_{unit}"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / f"cg_{unit}"
    cg.write_text(f"0::/system.slice/{unit}.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)


def _setup_fake_proc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    boot_id: str = "boot-1",
    live_pids: dict[int, int] | None = None,
) -> None:
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir(exist_ok=True)
    fake_boot = tmp_path / "boot_id"
    fake_boot.write_text(boot_id + "\n", encoding="utf-8")
    for pid, start_ticks in (live_pids or {}).items():
        pdir = fake_proc / str(pid)
        pdir.mkdir(exist_ok=True)
        stat_line = f"{pid} (worker) S " + "0 " * 18 + f"{start_ticks}\n"
        (pdir / "stat").write_text(stat_line, encoding="utf-8")
    monkeypatch.setattr(process, "PROC", fake_proc)
    monkeypatch.setattr(process, "BOOT_ID_PATH", fake_boot)


def _reg_mod(monkeypatch: pytest.MonkeyPatch, mod_name: str, attrs: dict[str, Any]) -> None:
    mod = types.ModuleType(mod_name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, mod_name, mod)


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    generation: int | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    binding_secret: str | None = None,
    model: str | None = None,
    requested_model: str | None = None,
    requested_ladder: str | None = None,
    covered_seq: int = 0,
    close_on_done: int = 0,
    live_state: str = "running",
    last_activity_at: float | None = 100.0,
    stop_act_generation: int | None = None,
    close_requested_at: float | None = None,
    started_by_job: str | None = None,
    run_scope: str | None = None,
    spool: str | None = None,
    read_offset: int | None = None,
    drained_generation: int | None = None,
    cwd: str | None = None,
    effort: str | None = None,
) -> None:
    is_host = engine in ("claude", "antigravity")
    eff_gen = (1 if is_host else None) if generation is None else generation
    eff_boot = ("boot-1" if is_host else None) if boot_id is None else boot_id
    eff_bind = _sha256(binding_secret) if binding_secret else (_sha256("tok-" + sid) if is_host else None)
    eff_cwd = cwd if cwd is not None else ("/tmp/cwd" if is_host else None)
    eff_effort = effort if effort is not None else ("high" if is_host else None)
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256,
            spool, read_offset, seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, close_requested_at, close_requested_by,
            live_state, last_activity_at, stop_act_generation,
            engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, ?, NULL, NULL, ?,
            ?, ?, ?, NULL,
            ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, NULL,
            ?, NULL, NULL,
            NULL, NULL, NULL,
            100.0, ?, ?, NULL, ?, ?, ?,
            NULL, ?, NULL, ?, ?, ?, ?,
            ?, ?, NULL, NULL, NULL
        )""",
        (
            sid,
            engine,
            program,
            role,
            model,
            requested_model,
            requested_ladder,
            eff_gen,
            pid,
            pid_start,
            eff_boot,
            eff_bind,
            spool,
            read_offset,
            seat,
            seat_number,
            holds_seat,
            covered_seq,
            started_by_job,
            close_requested_at,
            live_state,
            last_activity_at,
            stop_act_generation,
            "program" if program is not None else "freestanding",
            f"/tmp/run/{sid}" if is_host else None,
            eff_cwd,
            eff_effort,
            run_scope,
            drained_generation,
            close_on_done,
        ),
    )


def _mark_passed(
    tx: Any,
    msg_id: int,
    *,
    passed_to: str,
    passed_seq: int,
    generation: int | None = None,
    passed_at: float = 200.0,
    native_id: str | None = None,
) -> None:
    tx.execute(
        """UPDATE messages
           SET state = 'passed', passed_to = ?, passed_seq = ?, generation = ?,
               passed_at = ?, native_id = ?, claims = claims + 1
           WHERE id = ?""",
        (passed_to, passed_seq, generation, passed_at, native_id, msg_id),
    )


def _first_input(key: str, sender: str = "ses_mgr", delivery: str = "steer") -> dict[str, Any]:
    return {
        "key": key,
        "kind": "steer",
        "sender": sender,
        "body": f"first input {key}",
        "delivery": delivery,
    }


# ============================================================================
# 16 Baseline Writer Tests (10-s9-32K09H.md:370)
# ============================================================================


def test_every_seating_writes_seat_input():
    store = _open_store()
    try:
        with store.write(seat_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10001]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "ses_c1", role="conductor", program="[ap:P10001]")

            # Missing first_input refused.
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx,
                    seat="program:[ap:P10001]",
                    session="ses_c1",
                    expect_holder=None,
                    first_input={"key": "only-key"},
                    caller="ses_mgr",
                    birth_program="[ap:P10001]",
                    env={},
                )
            assert exc.value.code == "first_input_required"

            res = sessions.seat(
                tx,
                seat="program:[ap:P10001]",
                session="ses_c1",
                expect_holder=None,
                first_input=_first_input("seat-in-1"),
                caller="ses_mgr",
                birth_program="[ap:P10001]",
                env={},
                now=110.0,
            )
            sess_row = tx.execute("SELECT seat, seat_number, holds_seat, seat_input FROM sessions WHERE id = 'ses_c1'").fetchone()
            assert sess_row["seat"] == "program:[ap:P10001]"
            assert sess_row["seat_number"] == 1
            assert sess_row["holds_seat"] == 1
            assert sess_row["seat_input"] == res["seat_input"]

            msg_row = tx.execute("SELECT * FROM messages WHERE id = ?", (res["seat_input"],)).fetchone()
            assert msg_row is not None
            assert msg_row["key"] == "seat-in-1"
            assert msg_row["to"] == "ses_c1"
            assert msg_row["state"] == "waiting"
    finally:
        store.close()


def test_insert_returns_sealed_instead_of_waiting():
    store = _open_store()
    try:
        with store.write(seal_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10002]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "ses_w1", role="worker", program="[ap:P10002]")
            programs.seal(tx, id="[ap:P10002]", caller="ses_mgr", env={}, now=120.0)

            msg_prog, created1 = messages.insert_message(
                tx,
                key="k-sealed-prog",
                kind="steer",
                sender="ses_mgr",
                to="program:[ap:P10002]",
                body="hello",
                delivery="steer",
                now=125.0,
            )
            assert created1 is True
            assert msg_prog["state"] == "returned"
            assert msg_prog["returned_why"] == "sealed"

            msg_sess, created2 = messages.insert_message(
                tx,
                key="k-sealed-sess",
                kind="steer",
                sender="ses_mgr",
                to="ses_w1",
                body="hello session",
                delivery="queue",
                now=126.0,
            )
            assert created2 is True
            assert msg_sess["state"] == "returned"
            assert msg_sess["returned_why"] == "sealed"
    finally:
        store.close()


def test_carry_into_sealed_program_returned():
    store = _open_store()
    try:
        with store.write(seal_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10003]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "ses_c1", role="conductor", program="[ap:P10003]", seat="program:[ap:P10003]", seat_number=1, holds_seat=1)

            orig, _ = messages.insert_message(
                tx,
                key="k-orig-1",
                kind="steer",
                sender="ses_mgr",
                to="program:[ap:P10003]",
                body="work item",
                delivery="queue",
                now=110.0,
            )
            _mark_passed(tx, orig["id"], passed_to="ses_c1", passed_seq=1, passed_at=115.0)
            # Sealing writes sealed seat carry directly as returned ('sealed'), copying delivery='queue'.
            programs.seal(tx, id="[ap:P10003]", caller="ses_mgr", env={}, now=120.0)

            carry_row = tx.execute("SELECT * FROM messages WHERE key = ?", (f"carry:{orig['id']}",)).fetchone()
            assert carry_row is not None
            assert carry_row["kind"] == "carry"
            assert carry_row["state"] == "returned"
            assert carry_row["returned_why"] == "sealed"
            assert carry_row["delivery"] == "queue"
            assert carry_row["carry_of"] == orig["id"]
    finally:
        store.close()


def test_seat_is_one_cas_with_carries():
    store = _open_store()
    try:
        with store.write(seat_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10004]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "ses_c1", role="conductor", program="[ap:P10004]", seat="program:[ap:P10004]", seat_number=1, holds_seat=1, covered_seq=1)
            _seed_session(tx, "ses_c2", role="conductor", program="[ap:P10004]")

            m_covered, _ = messages.insert_message(
                tx, key="k-cov", kind="steer", sender="ses_mgr", to="program:[ap:P10004]", body="already covered", delivery="steer", now=101.0
            )
            m_uncov, _ = messages.insert_message(
                tx, key="k-uncov", kind="ask", sender="ses_mgr", to="program:[ap:P10004]", body="needs carry", delivery="queue", now=102.0
            )
            _mark_passed(tx, m_covered["id"], passed_to="ses_c1", passed_seq=1, passed_at=105.0)
            _mark_passed(tx, m_uncov["id"], passed_to="ses_c1", passed_seq=2, passed_at=106.0)

            # Wrong expect_holder refuses holder_changed with zero writes.
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx,
                    seat="program:[ap:P10004]",
                    session="ses_c2",
                    expect_holder="ses_wrong",
                    first_input=_first_input("fi-wrong"),
                    caller="ses_mgr",
                    env={},
                )
            assert exc.value.code == "holder_changed"
            assert sessions.holds(tx, "ses_c1", "program:[ap:P10004]") is True

            # Valid CAS swaps holder, writes seat_input, carries ONLY uncovered message copying delivery='queue'.
            res = sessions.seat(
                tx,
                seat="program:[ap:P10004]",
                session="ses_c2",
                expect_holder="ses_c1",
                first_input=_first_input("fi-c2"),
                caller="ses_c1",
                handoff_close_outgoing=True,
                env={},
                now=130.0,
            )
            assert res["seat_number"] == 2
            assert res["previous"] == "ses_c1"
            assert len(res["carries"]) == 1
            assert res["carries"][0]["key"] == f"carry:{m_uncov['id']}"
            assert res["carries"][0]["delivery"] == "queue"
            assert res["carries"][0]["carry_of"] == m_uncov["id"]
            assert "Carried: first handed to ses_c1" in res["carries"][0]["body"]
            assert sessions.holds(tx, "ses_c1", "program:[ap:P10004]") is False
            assert sessions.holds(tx, "ses_c2", "program:[ap:P10004]") is True
            c1_row = tx.execute("SELECT * FROM sessions WHERE id = 'ses_c1'").fetchone()
            assert c1_row["live_state"] == "stopped"  # Locked §4.3: hand-over is an act stop.
            assert sessions.ended_by_act(c1_row)
    finally:
        store.close()


def test_seat_authority_four_cases(tmp_path, monkeypatch):
    """Exact baseline name; proves ALL 5 authority cases of Design §3.5:8-12 plus unauthorized refusal."""
    cfg = _write_ownership_toml(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-1", live_pids={9999: 4242})

    store = _open_store()
    try:
        with store.write("state") as tx:
            # Case 4: role:primary bootstrap when no holder exists (terminal env={}).
            _seed_session(tx, "agy_mgr1", engine="antigravity", role="manager", pid=1111, pid_start=100, boot_id="boot-1")
            res4a = sessions.seat(
                tx,
                seat="role:primary",
                session="agy_mgr1",
                expect_holder=None,
                first_input=_first_input("fi-m1", sender="engine"),
                number=1,
                env={},
                now=100.0,
            )
            assert res4a["seat_number"] == 1

            # Case 4 refuses while current holder is OpenCode (process state 'not known') or live Neon pid.
            _seed_session(tx, "ses_oc_mgr", engine="opencode", role="manager")
            sessions.seat(
                tx,
                seat="role:primary",
                session="ses_oc_mgr",
                expect_holder="agy_mgr1",
                first_input=_first_input("fi-oc-mgr", sender="agy_mgr1"),
                caller="agy_mgr1",
                env={"AGY_CONTEXT_GENERATION": "1", "AGY_CONTEXT_BINDING": "tok-agy_mgr1"},
                now=101.0,
            )
            _seed_session(tx, "agy_mgr2", engine="antigravity", role="manager")
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx,
                    seat="role:primary",
                    session="agy_mgr2",
                    expect_holder="ses_oc_mgr",
                    first_input=_first_input("fi-m2-nope", sender="engine"),
                    env={},
                )
            assert exc.value.code == "no_authority"

            # Close OpenCode primary -> Case 4 bootstrap succeeds.
            sessions.mark_stopped(tx, session="ses_oc_mgr", cause="act", by="ses_oc_mgr", env={}, now=102.0)
            res4b = sessions.seat(
                tx,
                seat="role:primary",
                session="agy_mgr2",
                expect_holder="ses_oc_mgr",
                first_input=_first_input("fi-m2-ok", sender="engine"),
                caller="ses_oc_mgr",  # Locked §5.4: an act-stopped holder can still act.
                env={},
                now=103.0,
            )
            assert res4b["seat_number"] == 3

            # Case 3: birth_program seating sets seat_number=1.
            mgr2_env = {"AGY_CONTEXT_GENERATION": "1", "AGY_CONTEXT_BINDING": "tok-agy_mgr2"}
            programs.birth(tx, id="[ap:P10005]", kind="full", started_by="agy_mgr2", excluded_families=[], env=mgr2_env, now=105.0)
            _seed_session(tx, "agy_c1", engine="antigravity", role="conductor", program="[ap:P10005]", pid=2222, pid_start=200, boot_id="boot-1")
            res3 = sessions.seat(
                tx,
                seat="program:[ap:P10005]",
                session="agy_c1",
                expect_holder=None,
                first_input=_first_input("fi-c1", sender="agy_mgr2"),
                caller="agy_mgr2",
                birth_program="[ap:P10005]",
                env=mgr2_env,
                now=106.0,
            )
            assert res3["seat_number"] == 1

            # Unauthorized unseated worker cannot replace holder -> no_authority.
            _seed_session(tx, "ses_rando", role="worker")
            _seed_session(tx, "agy_c2", engine="antigravity", role="conductor", program="[ap:P10005]", pid=9999, pid_start=4242, boot_id="boot-1")
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx,
                    seat="program:[ap:P10005]",
                    session="agy_c2",
                    expect_holder="agy_c1",
                    first_input=_first_input("fi-unauth"),
                    caller="ses_rando",
                    env={},
                )
            assert exc.value.code == "no_authority"

            # Case 1: own succession by current holder agy_c1 -> seats agy_c2.
            res1 = sessions.seat(
                tx,
                seat="program:[ap:P10005]",
                session="agy_c2",
                expect_holder="agy_c1",
                first_input=_first_input("fi-c2", sender="agy_c1"),
                caller="agy_c1",
                env={"AGY_CONTEXT_GENERATION": "1", "AGY_CONTEXT_BINDING": "tok-agy_c1"},
                now=107.0,
            )
            assert res1["seat_number"] == 2

            # Case 2 (role:desk and role:allocator): seat desk & allocator via primary first.
            _seed_session(tx, "ses_desk", role="desk")
            _seed_session(tx, "ses_alloc", role="allocator")
            sessions.seat(
                tx, seat="role:desk", session="ses_desk", expect_holder=None,
                first_input=_first_input("fi-desk", sender="agy_mgr2"), caller="agy_mgr2", number=1, env=mgr2_env, now=108.0,
            )
            sessions.seat(
                tx, seat="role:allocator", session="ses_alloc", expect_holder=None,
                first_input=_first_input("fi-alloc", sender="agy_mgr2"), caller="agy_mgr2", number=1, env=mgr2_env, now=109.0,
            )

            # role:allocator CANNOT replace live agy_c2 (pid 9999 alive in fake_proc).
            _seed_session(tx, "agy_c3", engine="antigravity", role="conductor", program="[ap:P10005]", pid=3333, pid_start=300, boot_id="boot-1")
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:P10005]", session="agy_c3", expect_holder="agy_c2",
                    expect_holder_generation=1, first_input=_first_input("fi-alloc-nope"), caller="ses_alloc", env={},
                )
            assert exc.value.code == "no_authority"

            # role:desk CAN replace live program holder (Case 2).
            res2_desk = sessions.seat(
                tx, seat="program:[ap:P10005]", session="agy_c3", expect_holder="agy_c2",
                first_input=_first_input("fi-c3", sender="ses_desk"), caller="ses_desk", env={}, now=110.0,
            )
            assert res2_desk["seat_number"] == 3

            # agy_c3 has pid=3333 NOT in fake_proc -> read_process == 'gone' -> role:allocator CAN replace with matching generation!
            _seed_session(tx, "ses_c4_oc", engine="opencode", role="conductor", program="[ap:P10005]")
            res2_alloc = sessions.seat(
                tx, seat="program:[ap:P10005]", session="ses_c4_oc", expect_holder="agy_c3",
                expect_holder_generation=1, first_input=_first_input("fi-c4", sender="ses_alloc"), caller="ses_alloc", env={}, now=111.0,
            )
            assert res2_alloc["seat_number"] == 4

            # role:allocator CANNOT replace OpenCode holder (OpenCode is 'not known', never 'gone').
            _seed_session(tx, "agy_c5", engine="antigravity", role="conductor", program="[ap:P10005]")
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:P10005]", session="agy_c5", expect_holder="ses_c4_oc",
                    expect_holder_generation=1, first_input=_first_input("fi-alloc-oc-nope"), caller="ses_alloc", env={},
                )
            assert exc.value.code == "no_authority"

            # Case 5: attested job:oc-standing-recover recovers absent/closed/gone standing seat (role:inbox/desk/allocator),
            # and refuses OpenCode unclosed holder or wrong job.
            _setup_cgroup(tmp_path, monkeypatch, "oc-standing-recover")
            _seed_session(tx, "agy_inbox1", engine="antigravity", role="inbox", pid=4444, pid_start=400, boot_id="boot-1")
            res5a = sessions.seat(
                tx, seat="role:inbox", session="agy_inbox1", expect_holder=None,
                first_input=_first_input("fi-in1", sender="job:oc-standing-recover"),
                attested_recovery=True, number=1, env={}, now=112.0,
            )
            assert res5a["seat_number"] == 1

            # agy_inbox1 pid 4444 is gone -> Case 5 replaces it with matching generation.
            _seed_session(tx, "ses_inbox2", engine="opencode", role="inbox")
            res5b = sessions.seat(
                tx, seat="role:inbox", session="ses_inbox2", expect_holder="agy_inbox1",
                expect_holder_generation=1, first_input=_first_input("fi-in2", sender="job:oc-standing-recover"),
                attested_recovery=True, env={}, now=113.0,
            )
            assert res5b["seat_number"] == 2

            # Case 5 refuses OpenCode unclosed holder ses_inbox2.
            _seed_session(tx, "agy_inbox3", engine="antigravity", role="inbox")
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="role:inbox", session="agy_inbox3", expect_holder="ses_inbox2",
                    first_input=_first_input("fi-in3-nope", sender="job:oc-standing-recover"),
                    attested_recovery=True, env={},
                )
            assert exc.value.code == "no_authority"

            # Case 5 refuses non-standing-recover job (oc-boom).
            _setup_cgroup(tmp_path, monkeypatch, "oc-boom")
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="role:inbox", session="agy_inbox3", expect_holder="ses_inbox2",
                    first_input=_first_input("fi-in3-boom", sender="job:oc-boom"),
                    attested_recovery=True, env={},
                )
            assert exc.value.code == "no_authority"
    finally:
        store.close()


def test_birth_seat_number_is_one():
    store = _open_store()
    try:
        with store.write(seat_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10006]", kind="quick", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "ses_lead", role="conductor", program="[ap:P10006]")

            # Explicit number on birth refuses number_refused.
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:P10006]", session="ses_lead", expect_holder=None,
                    first_input=_first_input("fi-bad-num"), caller="ses_mgr", birth_program="[ap:P10006]", number=5, env={},
                )
            assert exc.value.code == "number_refused"

            res = sessions.seat(
                tx, seat="program:[ap:P10006]", session="ses_lead", expect_holder=None,
                first_input=_first_input("fi-birth-1"), caller="ses_mgr", birth_program="[ap:P10006]", env={}, now=101.0,
            )
            assert res["seat_number"] == 1
    finally:
        store.close()


def test_first_bind_needs_number():
    store = _open_store()
    try:
        with store.write(seat_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager")
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="role:primary", session="ses_mgr", expect_holder=None,
                    first_input=_first_input("fi-nonum", sender="engine"), env={},
                )
            assert exc.value.code == "number_required"

            res = sessions.seat(
                tx, seat="role:primary", session="ses_mgr", expect_holder=None,
                first_input=_first_input("fi-num408", sender="engine"), number=408, env={}, now=100.0,
            )
            assert res["seat_number"] == 408
    finally:
        store.close()


def test_number_refused_when_seat_has_one():
    store = _open_store()
    try:
        with store.write(seat_write_modules()) as tx:
            _seed_session(tx, "ses_m1", role="manager", seat="role:primary", seat_number=408, holds_seat=1)
            _seed_session(tx, "ses_m2", role="manager")

            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="role:primary", session="ses_m2", expect_holder="ses_m1",
                    first_input=_first_input("fi-m2-bad", sender="ses_m1"), caller="ses_m1", number=409, env={},
                )
            assert exc.value.code == "number_refused"

            res = sessions.seat(
                tx, seat="role:primary", session="ses_m2", expect_holder="ses_m1",
                first_input=_first_input("fi-m2-ok", sender="ses_m1"), caller="ses_m1", env={}, now=100.0,
            )
            assert res["seat_number"] == 409
    finally:
        store.close()


def test_stop_waits_on_passing_then_covers(tmp_path):
    store = _open_store(tmp_path / "engine.sqlite3")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_w1", role="worker")
            m1, _ = messages.insert_message(
                tx, key="k-pass-wait", kind="steer", sender="ses_w1", to="ses_w1", body="go", delivery="steer", now=100.0
            )
            tx.execute(
                "UPDATE messages SET state = 'passing', passed_to = 'ses_w1', claims = 1 WHERE id = ?",
                (m1["id"],),
            )
            mid = m1["id"]

        def _flip_passed() -> None:
            time.sleep(0.05)
            with store.write("state") as wtx:
                wtx.execute(
                    "UPDATE messages SET state = 'passed', passed_seq = 1, passed_at = 110.0 WHERE id = ?",
                    (mid,),
                )

        t = threading.Thread(target=_flip_passed, daemon=True)
        t.start()
        res = sessions.stop(store, caller="ses_w1", covers=mid, kind="done", env={}, now=120.0, poll_interval=0.01)
        t.join(timeout=5.0)

        assert res == {"covered_seq": 1, "changed": True, "closes": [], "seal": None, "stop_receipts": []}
        row = store.read("SELECT covered_seq, stop_kind, stopped_at FROM sessions WHERE id = 'ses_w1'")[0]
        assert row["covered_seq"] == 1
        assert row["stop_kind"] == "done"
        assert row["stopped_at"] == 120.0
    finally:
        store.close()


def test_stop_refuses_a_message_not_passed_to_the_caller():
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_w1", role="worker")
            _seed_session(tx, "ses_w2", role="worker")
            m_wait, _ = messages.insert_message(
                tx, key="k-wait", kind="steer", sender="ses_w1", to="ses_w1", body="still waiting", delivery="steer", now=100.0
            )
            m_other, _ = messages.insert_message(
                tx, key="k-other", kind="steer", sender="ses_w1", to="ses_w2", body="to w2", delivery="steer", now=101.0
            )
            _mark_passed(tx, m_other["id"], passed_to="ses_w2", passed_seq=1)

        with pytest.raises(StateRefused) as exc1:
            sessions.stop(store, caller="ses_w1", covers=m_wait["id"], kind="done", env={})
        assert exc1.value.code == "covers_not_passed"
        assert "waiting" in exc1.value.message

        with pytest.raises(StateRefused) as exc2:
            sessions.stop(store, caller="ses_w1", covers=m_other["id"], kind="done", env={})
        assert exc2.value.code == "covers_not_passed"

        with pytest.raises(StateRefused) as exc3:
            sessions.stop(store, caller="ses_w1", covers=999999, kind="done", env={})
        assert exc3.value.code == "covers_not_passed"

        row = store.read("SELECT covered_seq, stop_kind FROM sessions WHERE id = 'ses_w1'")[0]
        assert row["covered_seq"] == 0
        assert row["stop_kind"] is None
    finally:
        store.close()


def test_stop_close_parks_own_session_everyday_in_the_same_transaction(tmp_path, monkeypatch):
    mod_name = "_test_2c_w_stop_close"
    x6_calls: list[dict[str, Any]] = []
    _reg_mod(
        monkeypatch,
        mod_name,
        {"make_f2": lambda ctx: {"X6": lambda tx, **kw: x6_calls.append(kw)}},
    )
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X6"]\n',
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_w1", role="worker")
            m1, _ = messages.insert_message(
                tx, key="k-stop-close", kind="steer", sender="ses_w1", to="ses_w1", body="work", delivery="steer", now=100.0
            )
            _mark_passed(tx, m1["id"], passed_to="ses_w1", passed_seq=1)

        res = sessions.stop(store, caller="ses_w1", covers=m1["id"], kind="partial", close=True, env={}, now=200.0)
        receipt = _only_stop_receipt(store, "ses_w1")
        assert (receipt["actor"], receipt["finish_mode"]) == ("ses_w1", "after_turn")
        assert res == {
            "covered_seq": 1, "changed": True, "closes": [("ses_w1", None)], "seal": None,
            "stop_receipts": [receipt],
        }
        row = store.read("SELECT * FROM sessions WHERE id = 'ses_w1'")[0]
        assert row["covered_seq"] == 1
        assert row["stop_kind"] == "partial"
        # The closing stop is an everyday park in the same transaction (spec [ap:8A9S5O] rev 14): flag unset, no X6.
        assert row["close_requested_at"] is None
        assert row["live_state"] == "stopped"
        assert sessions.ended_by_act(row)  # Locked §4.3.
        assert row["last_activity_at"] == 200.0
        assert x6_calls == []
    finally:
        store.close()


def test_request_close_once(tmp_path, monkeypatch):
    """Rev 8 ([ap:40QKKD] §11): already-act-stopped mark_stopped(cause='act') keeps changed=False with zero session writes while still running idempotent X22; purged & gone skip X22."""
    mod_name = "_test_2c_w_close_once"
    x22_calls: list[dict[str, Any]] = []
    _reg_mod(monkeypatch, mod_name, {"make_f2": lambda ctx: {"X22": lambda tx, **kw: x22_calls.append(dict(kw))}})
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X22"]\n',
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses_w1", role="worker")

            r1 = sessions.mark_stopped(tx, session="ses_w1", cause="act", by="ses_mgr", env={}, now=300.0)
            assert r1["changed"] is True
            assert len(x22_calls) == 1

            changes_after_first = tx.execute("SELECT total_changes()").fetchone()[0]
            r2 = sessions.mark_stopped(tx, session="ses_w1", cause="act", by="ses_mgr", env={}, now=400.0)
            receipt = Room.over(store).stop_receipt(r2["stop_id"], tx=tx)["data"]
            assert (receipt["actor"], receipt["recorded_at"], receipt["finish_mode"]) == ("ses_mgr", 400.0, "immediate")
            assert r2["stop_id"] != r1["stop_id"]
            assert r2 == {"session": "ses_w1", "changed": False, "status": "already_stopped",
                          "explicit_closed": None, "explicit_close_recorded": False,
                          "stop_id": receipt["stop_id"], "finish_mode": "immediate", "stop_receipt": receipt}
            assert tx.execute("SELECT total_changes()").fetchone()[0] == changes_after_first + 1
            assert len(x22_calls) == 2 and x22_calls[1]["parker"] == "ses_mgr"

            # cause='gone' runs zero X22 hooks.
            r3 = sessions.mark_stopped(tx, session="ses_w1", cause="gone", actor="job:oc-lifecycle", now=410.0)
            assert r3 == {"session": "ses_w1", "changed": False, "status": "already_stopped",
                          "explicit_closed": None, "explicit_close_recorded": False}
            assert len(x22_calls) == 2
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, state, members_json) VALUES ('ses_w1', 'opencode', 'purged', '[]')"
            )
        with store.write("state") as tx:
            # purged returns already_stopped before X22.
            r4 = sessions.mark_stopped(tx, session="ses_w1", cause="act", by="ses_mgr", env={}, now=420.0)
            assert r4 == {"session": "ses_w1", "changed": False, "status": "already_stopped",
                          "explicit_closed": None, "explicit_close_recorded": False}
            assert len(x22_calls) == 2
    finally:
        store.close()


def test_insert_message_key_idempotent():
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_w1", role="worker")
            row1, c1 = messages.insert_message(
                tx, key="idem-key-1", kind="steer", sender="ses_w1", to="ses_w1", body="first", delivery="steer", now=100.0
            )
            row2, c2 = messages.insert_message(
                tx, key="idem-key-1", kind="steer", sender="ses_w1", to="ses_w1", body="second ignored", delivery="queue", now=200.0
            )
            assert c1 is True
            assert c2 is False
            assert row2["id"] == row1["id"]
            assert row2["body"] == "first"
            assert row2["delivery"] == "steer"
            assert tx.execute("SELECT COUNT(*) FROM messages WHERE key = 'idem-key-1'").fetchone()[0] == 1
    finally:
        store.close()


def test_carry_skips_a_superseded_root():
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_w1", role="worker")
            root, _ = messages.insert_message(
                tx, key="k-root", kind="steer", sender="ses_w1", to="ses_w1", body="old", delivery="steer", now=100.0
            )
            _mark_passed(tx, root["id"], passed_to="ses_w1", passed_seq=1)
            messages.insert_message(
                tx,
                key="k-newer",
                kind="steer",
                sender="ses_w1",
                to="ses_w1",
                body="replacement",
                delivery="steer",
                supersedes=root["id"],
                now=105.0,
            )
            assert messages.is_superseded(tx, root["id"]) is True
            assert messages.carry(tx, root["id"], now=110.0) is None
            assert tx.execute("SELECT 1 FROM messages WHERE key = ?", (f"carry:{root['id']}",)).fetchone() is None
    finally:
        store.close()


def test_seal_returns_waiting_messages():
    store = _open_store()
    try:
        with store.write(seal_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10015]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "ses_w1", role="worker", program="[ap:P10015]")
            _seed_session(tx, "ses_other", role="worker")

            m_prog, _ = messages.insert_message(
                tx, key="k-w-prog", kind="steer", sender="ses_mgr", to="program:[ap:P10015]", body="p", delivery="steer", now=101.0
            )
            m_sess, _ = messages.insert_message(
                tx, key="k-w-sess", kind="ask", sender="ses_mgr", to="ses_w1", body="s", delivery="queue", now=102.0
            )
            m_unrelated, _ = messages.insert_message(
                tx, key="k-w-other", kind="steer", sender="ses_mgr", to="ses_other", body="o", delivery="steer", now=103.0
            )

            res = programs.seal(tx, id="[ap:P10015]", caller="ses_mgr", env={}, now=150.0)
            assert res == {
                "id": "[ap:P10015]",
                "sealed": True,
                "already_sealed": False,
                "returned": [f"M-{m_prog['id']}", f"M-{m_sess['id']}"],
                "closed": [("ses_w1", None)],
                "tenures_ended": [],
                "stop_receipts": [_only_stop_receipt(store, "ses_w1", tx=tx)],
            }

            for mid in (m_prog["id"], m_sess["id"]):
                r = tx.execute("SELECT state, returned_why FROM messages WHERE id = ?", (mid,)).fetchone()
                assert r["state"] == "returned"
                assert r["returned_why"] == "sealed"
            r_other = tx.execute("SELECT state FROM messages WHERE id = ?", (m_unrelated["id"],)).fetchone()
            assert r_other["state"] == "waiting"
    finally:
        store.close()


def test_hold_read_inside_each_setter():
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10016]", kind="quick", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "ses_lead", role="conductor", program="[ap:P10016]", seat="program:[ap:P10016]", seat_number=1, holds_seat=1)

            # Drop holds_seat inside the same tx; every setter immediately refuses no_authority.
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_mgr'")
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_lead'")

            for call in (
                lambda: programs.set_exclusions(tx, id="[ap:P10016]", excluded_families=["deepseek"], caller="ses_mgr", env={}),
                lambda: programs.promote(tx, id="[ap:P10016]", caller="ses_lead", env={}),
                lambda: programs.set_stance(tx, id="[ap:P10016]", stance="waiting", caller="ses_lead", env={}),
                lambda: programs.declare_notes_ap(tx, id="[ap:P10016]", notes_ap="[ap:NOT001]", caller="ses_lead", env={}),
                lambda: programs.set_pointers(tx, id="[ap:P10016]", brief="[ap:BRF001]", caller="ses_mgr", env={}),
                lambda: programs.seal(tx, id="[ap:P10016]", caller="ses_mgr", env={}),
                lambda: programs.reopen(tx, id="[ap:P10016]", caller="ses_mgr", env={}),
                lambda: programs.set_export_opt_out(tx, id="[ap:P10016]", opt_out=True, caller="ses_mgr", env={}),
            ):
                with pytest.raises(StateRefused) as exc:
                    call()
                assert exc.value.code == "no_authority"
    finally:
        store.close()


# ============================================================================
# 24 Spec New 2c Tests (10-s9-32K09H.md:343) + 1 non-quick-lead close_on_done
# ============================================================================


def test_insert_requires_explicit_delivery_and_carry_copies_delivery():
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_w1", role="worker")
            for bad_delivery in (None, "", "priority", "normal"):
                with pytest.raises(StateRefused) as exc:
                    messages.insert_message(
                        tx,
                        key=f"k-bad-{bad_delivery}",
                        kind="steer",
                        sender="ses_w1",
                        to="ses_w1",
                        body="x",
                        delivery=bad_delivery,  # type: ignore[arg-type]
                    )
                assert exc.value.code == "invalid_argument"

            # delivery='queue' and delivery='steer' each propagate verbatim through carry().
            for idx, deliv in enumerate(("queue", "steer"), start=1):
                root, _ = messages.insert_message(
                    tx, key=f"k-d-{deliv}", kind="ask" if deliv == "queue" else "steer",
                    sender="ses_w1", to="ses_w1", body=f"body-{deliv}", delivery=deliv, record="[ap:REC001]", now=100.0 + idx,
                )
                _mark_passed(tx, root["id"], passed_to="ses_w1", passed_seq=idx, passed_at=110.0 + idx)
                c_res = messages.carry(tx, root["id"], now=120.0 + idx)
                assert c_res is not None
                c_row, created = c_res
                assert created is True
                assert c_row["delivery"] == deliv
                assert c_row["record"] == "[ap:REC001]"
                assert c_row["carry_of"] == root["id"]
    finally:
        store.close()


def test_insert_program_address_without_row_refuses_no_program():
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_w1", role="worker")
            with pytest.raises(StateRefused) as exc:
                messages.insert_message(
                    tx,
                    key="k-no-prog",
                    kind="steer",
                    sender="ses_w1",
                    to="program:[ap:MISS99]",
                    body="hello nobody",
                    delivery="steer",
                )
            assert exc.value.code == "no_program"
            assert tx.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0

            # Absent session id refuses no_session_row with zero writes.
            with pytest.raises(StateRefused) as exc2:
                messages.insert_message(
                    tx,
                    key="k-no-sess",
                    kind="steer",
                    sender="ses_w1",
                    to="ses_absent",
                    body="hello absent",
                    delivery="steer",
                )
            assert exc2.value.code == "no_session_row"
            assert tx.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    finally:
        store.close()


def test_insert_ring_calls_x12_and_refuses_seat_addressed_m(tmp_path, monkeypatch):
    mod_name = "_test_2c_w_ring_x12"
    x12_calls: list[dict[str, Any]] = []
    block_session = {"sid": None}

    def x12_hook(tx, **kw):
        x12_calls.append(kw)
        if block_session["sid"] and kw["session"] == block_session["sid"]:
            raise StateRefused("purge_in_progress", "deleting")

    _reg_mod(monkeypatch, mod_name, {"make_f2": lambda ctx: {"X12": x12_hook}})
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X12"]\n',
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10019]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "ses_w1", role="worker", program="[ap:P10019]")

            m_seat, _ = messages.insert_message(
                tx, key="k-seat-m", kind="steer", sender="ses_mgr", to="program:[ap:P10019]", body="seat msg", delivery="steer", now=101.0
            )
            m_sess, _ = messages.insert_message(
                tx, key="k-sess-m", kind="steer", sender="ses_mgr", to="ses_w1", body="sess msg", delivery="steer", now=102.0
            )

            # covered:<seat-addressed M> refuses seat_addressed_target.
            with pytest.raises(StateRefused) as exc:
                messages.insert_message(
                    tx, key="ring-seat-bad", kind="ring", sender="ses_mgr", to="role:primary",
                    body="watch", delivery="steer", wake=f"covered:{m_seat['id']}",
                )
            assert exc.value.code == "seat_addressed_target"

            # covered:<missing M> refuses not_found; gone:<missing S> refuses no_session_row; invalid wake refuses invalid_argument.
            with pytest.raises(StateRefused) as exc:
                messages.insert_message(
                    tx, key="ring-miss-m", kind="ring", sender="ses_mgr", to="role:primary",
                    body="watch", delivery="steer", wake="covered:99999",
                )
            assert exc.value.code == "not_found"

            with pytest.raises(StateRefused) as exc:
                messages.insert_message(
                    tx, key="ring-miss-s", kind="ring", sender="ses_mgr", to="role:primary",
                    body="watch", delivery="steer", wake="gone:ses_missing",
                )
            assert exc.value.code == "no_session_row"

            with pytest.raises(StateRefused) as exc:
                messages.insert_message(
                    tx, key="ring-bad-w", kind="ring", sender="ses_mgr", to="role:primary",
                    body="watch", delivery="steer", wake="now",
                )
            assert exc.value.code == "invalid_argument"

            # Valid covered:<session-addressed M> and gone:<session> invoke X12 session_fence on target session.
            r1, created1 = messages.insert_message(
                tx, key="ring-cov-ok", kind="ring", sender="ses_mgr", to="role:primary",
                body="watch cov", delivery="steer", wake=f"covered:{m_sess['id']}", now=105.0,
            )
            r2, created2 = messages.insert_message(
                tx, key="ring-gone-ok", kind="ring", sender="ses_mgr", to="role:inbox",
                body="watch gone", delivery="steer", wake="gone:ses_w1", now=106.0,
            )
            assert created1 is True and created2 is True
            assert [(c["phase"], c["session"]) for c in x12_calls] == [
                ("session_fence", "ses_w1"),
                ("session_fence", "ses_w1"),
            ]

            # X12 refusal prevents ring write.
            block_session["sid"] = "ses_w1"
            with pytest.raises(StateRefused) as exc:
                messages.insert_message(
                    tx, key="ring-blocked", kind="ring", sender="ses_mgr", to="role:inbox",
                    body="blocked", delivery="steer", wake="gone:ses_w1",
                )
            assert exc.value.code == "purge_in_progress"
            assert tx.execute("SELECT 1 FROM messages WHERE key = 'ring-blocked'").fetchone() is None
    finally:
        store.close()


def test_insert_calls_x14_wake_and_door_defaults_now_when_unfilled(tmp_path, monkeypatch):
    store = _open_store()
    try:
        # 1. Unfilled core-only TOML (Rule 5: 'app' absent from SCHEMA_CODE_VERSIONS) -> wake=None defaults to 'now'.
        from engine import store as engine_store_mod
        core_only_versions = {k: v for k, v in engine_store_mod.SCHEMA_CODE_VERSIONS.items() if k != "app"}
        empty_cfg = _write_ownership_toml(tmp_path, name="empty_x14.toml", include_f4=False)
        with monkeypatch.context() as mp:
            mp.setattr(engine_store_mod, "SCHEMA_CODE_VERSIONS", core_only_versions)
            mp.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", empty_cfg)
            with store.write("state") as tx:
                _seed_session(tx, "ses_w1", role="worker")
                m_def, _ = messages.insert_message(
                    tx, key="k-default-wake", kind="steer", sender="ses_w1", to="ses_w1", body="hi", delivery="steer", now=100.0
                )
                assert m_def["wake"] == "now"

        # 2. Filled F6 (wake) + F4 (door record) -> X14 wake supplies at:T when wake=None, caller wake overrides, F4 records message_id.
        mod_name = "_test_2c_w_x14"
        recorded: list[dict[str, Any]] = []

        def f6_x14(tx, *, phase, to, wake, **kw):
            if phase == "wake" and to == "role:desk":
                return "at:1797400000"
            return None

        def f4_x14(tx, *, phase, door, message_id, wake, **kw):
            if phase == "record":
                recorded.append({"message_id": message_id, "door": door, "wake": wake})
            return None

        def f9_conflict_x14(tx, *, phase, **kw):
            if phase == "wake":
                return "at:1797500000"
            return None

        _reg_mod(
            monkeypatch,
            mod_name,
            {
                "make_f6": lambda ctx: {"X14": f6_x14},
                "make_f4": lambda ctx: {"X14": f4_x14},
                "make_f9": lambda ctx: {"X14": f9_conflict_x14},
            },
        )
        cfg_ok = _write_ownership_toml(
            tmp_path,
            name="x14_ok.toml",
            fillers_toml=(
                f'[[extension_fillers]]\npiece = "F6"\nfactory = "{mod_name}:make_f6"\ninterfaces = ["X14"]\n\n'
                f'[[extension_fillers]]\npiece = "F4"\nfactory = "{mod_name}:make_f4"\ninterfaces = ["X14"]\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_ok)
        with store.write("state") as tx:
            m_tick, _ = messages.insert_message(
                tx, key="k-desk-tick", kind="steer", sender="ses_w1", to="role:desk",
                body="ticked", delivery="steer", door="app:web", now=110.0,
            )
            assert m_tick["wake"] == "at:1797400000"
            assert recorded[-1] == {"message_id": m_tick["id"], "door": "app:web", "wake": "at:1797400000"}

            # Explicit caller wake stands even when X14 returns another wake.
            m_explicit, _ = messages.insert_message(
                tx, key="k-desk-now", kind="steer", sender="ses_w1", to="role:desk",
                body="urgent", delivery="steer", wake="now", door=None, now=111.0,
            )
            assert m_explicit["wake"] == "now"

        # 3. Conflicting X14 wake answers when wake=None refuse invalid_argument.
        cfg_conflict = _write_ownership_toml(
            tmp_path,
            name="x14_conflict.toml",
            fillers_toml=(
                f'[[extension_fillers]]\npiece = "F6"\nfactory = "{mod_name}:make_f6"\ninterfaces = ["X14"]\n\n'
                f'[[extension_fillers]]\npiece = "F9"\nfactory = "{mod_name}:make_f9"\ninterfaces = ["X14"]\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_conflict)
        with store.write("state") as tx:
            with pytest.raises(StateRefused) as exc:
                messages.insert_message(
                    tx, key="k-conflict", kind="steer", sender="ses_w1", to="role:desk", body="clash", delivery="steer"
                )
            assert exc.value.code == "invalid_argument"
    finally:
        store.close()


def test_return_waiting_bound_to_registry_piece_and_rejects_unowned_key_family(tmp_path, monkeypatch):
    # Confirm messages module exposes NO public return_waiting taking piece=/config_path=.
    assert not hasattr(messages, "return_waiting")

    mod_name = "_test_2c_w_rw_bound"
    captured_ctx: dict[str, Any] = {}

    def make_f5(ctx):
        captured_ctx["F5"] = ctx
        return {"X5": lambda tx, **kw: None}

    _reg_mod(monkeypatch, mod_name, {"make_f5": make_f5})
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X5"]\n',
        families_toml='[[message_key_families]]\npiece = "F5"\nprefixes = ["deadline:"]\n',
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    exts = identity.load_extension_fillers()
    ctx = exts.context_for("F5")
    assert ctx is not None
    assert set(inspect.signature(ctx.return_waiting).parameters.keys()) == {"tx", "key", "why"}

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_w1", role="worker")
            m_dl, _ = messages.insert_message(
                tx, key="deadline:ses_w1:1", kind="ring", sender="engine", to="role:inbox",
                body="dl", delivery="steer", wake="at:999999", now=100.0,
            )
            m_other, _ = messages.insert_message(
                tx, key="other:ses_w1:1", kind="steer", sender="ses_w1", to="ses_w1",
                body="other", delivery="steer", now=101.0,
            )

            # Unowned key family refuses key_family_not_owned.
            with pytest.raises(StateRefused) as exc:
                ctx.return_waiting(tx, key="other:ses_w1:1", why="covered")
            assert exc.value.code == "key_family_not_owned"

            # Invalid why refuses invalid_argument.
            with pytest.raises(StateRefused) as exc:
                ctx.return_waiting(tx, key="deadline:ses_w1:1", why="dropped")
            assert exc.value.code == "invalid_argument"

            # Owned key family transitions waiting -> returned ('covered'); second call returns False.
            assert ctx.return_waiting(tx, key="deadline:ses_w1:1", why="covered") is True
            assert ctx.return_waiting(tx, key="deadline:ses_w1:1", why="sealed") is False
            row = tx.execute("SELECT state, returned_why FROM messages WHERE id = ?", (m_dl["id"],)).fetchone()
            assert row["state"] == "returned"
            assert row["returned_why"] == "covered"
            assert tx.execute("SELECT state FROM messages WHERE id = ?", (m_other["id"],)).fetchone()["state"] == "waiting"

            # 'retired' is also admitted for X2 displaced-holder / role:primary birth-deadline retirement.
            m_dl2, _ = messages.insert_message(
                tx, key="deadline:ses_w1:2", kind="ring", sender="ses_w1", to="role:inbox",
                body="dl2", delivery="steer", wake="at:999999", now=102.0,
            )
            assert ctx.return_waiting(tx, key="deadline:ses_w1:2", why="retired") is True
            row2 = tx.execute("SELECT state, returned_why FROM messages WHERE id = ?", (m_dl2["id"],)).fetchone()
            assert row2["state"] == "returned"
            assert row2["returned_why"] == "retired"
    finally:
        store.close()


def test_drop_body_requires_passed_or_returned_and_attested_caller(tmp_path, monkeypatch):
    cfg = _write_ownership_toml(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, state, members_json) VALUES ('ses_closed', 'opencode', 'purged', '[]')"
            )
        with store.write("state") as tx:
            _seed_session(tx, "ses_w1", role="worker", covered_seq=1)
            _seed_session(tx, "ses_closed", role="worker", close_requested_at=500.0)

            # Seed rows covering all 5 core eligible rules plus 4 ineligible states.
            m_wait, _ = messages.insert_message(tx, key="db-wait", kind="steer", sender="ses_w1", to="ses_w1", body="w", delivery="steer")
            m_passing, _ = messages.insert_message(tx, key="db-passing", kind="steer", sender="ses_w1", to="ses_w1", body="pg", delivery="steer")
            tx.execute("UPDATE messages SET state = 'passing', passed_to = 'ses_w1' WHERE id = ?", (m_passing["id"],))
            m_nk, _ = messages.insert_message(tx, key="db-nk", kind="steer", sender="ses_w1", to="ses_w1", body="nk", delivery="steer")
            tx.execute("UPDATE messages SET state = 'not known', passed_to = 'ses_w1' WHERE id = ?", (m_nk["id"],))
            m_uncov, _ = messages.insert_message(tx, key="db-uncov", kind="steer", sender="ses_w1", to="ses_w1", body="uc", delivery="steer")
            _mark_passed(tx, m_uncov["id"], passed_to="ses_w1", passed_seq=5)

            # Eligible 1: state='returned'
            m_ret, _ = messages.insert_message(tx, key="db-ret", kind="steer", sender="ses_w1", to="ses_w1", body="r", delivery="steer")
            tx.execute("UPDATE messages SET state = 'returned', returned_why = 'dropped' WHERE id = ?", (m_ret["id"],))
            # Eligible 2: passed & covered_seq >= passed_seq
            m_cov, _ = messages.insert_message(tx, key="db-cov", kind="steer", sender="ses_w1", to="ses_w1", body="c", delivery="steer")
            _mark_passed(tx, m_cov["id"], passed_to="ses_w1", passed_seq=1)
            # Eligible 3: passed & superseded root
            m_sup, _ = messages.insert_message(tx, key="db-sup", kind="steer", sender="ses_w1", to="ses_w1", body="s", delivery="steer")
            _mark_passed(tx, m_sup["id"], passed_to="ses_w1", passed_seq=6)
            messages.insert_message(tx, key="db-sup-new", kind="steer", sender="ses_w1", to="ses_w1", body="n", delivery="steer", supersedes=m_sup["id"])
            # Eligible 4: passed & carry:<id> exists
            m_car, _ = messages.insert_message(tx, key="db-car", kind="steer", sender="ses_w1", to="ses_w1", body="ca", delivery="steer")
            _mark_passed(tx, m_car["id"], passed_to="ses_w1", passed_seq=7)
            messages.carry(tx, m_car["id"])
            # Eligible 5: passed & session-addressed to closed session
            m_cls, _ = messages.insert_message(tx, key="db-cls", kind="steer", sender="ses_w1", to="ses_closed", body="cl", delivery="steer")
            _mark_passed(tx, m_cls["id"], passed_to="ses_closed", passed_seq=8)

            # Wrong attested job (oc-boom) refuses no_authority; missing cgroup refuses not_attested.
            _setup_cgroup(tmp_path, monkeypatch, "oc-boom")
            with pytest.raises(StateRefused) as exc:
                messages.drop_body(tx, id=m_ret["id"], env={})
            assert exc.value.code == "no_authority"

            monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", tmp_path / "missing_cg")
            with pytest.raises(StateRefused) as exc:
                messages.drop_body(tx, id=m_ret["id"], env={})
            assert exc.value.code == "not_attested"

            # Attested job:oc-engine-retention without 'drop_body' in acts refuses act_not_listed.
            cfg_no_act = _write_ownership_toml(
                tmp_path,
                name="no_drop_act.toml",
                extra_actors_toml="",
            )
            cfg_no_act.write_text(
                'extension_fillers = []\nmessage_key_families = []\n'
                '[[non_session_actors]]\nid = "job:oc-engine-retention"\nkind = "job"\n'
                'unit = "oc-engine-retention.service"\nacts = ["own_failure"]\n',
                encoding="utf-8",
            )
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_no_act)
            _setup_cgroup(tmp_path, monkeypatch, "oc-engine-retention")
            with pytest.raises(StateRefused) as exc:
                messages.drop_body(tx, id=m_ret["id"], env={})
            assert exc.value.code == "act_not_listed"

            # Attested job:oc-engine-retention listing drop_body:
            monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
            # Ineligible rows return False and keep body intact.
            for m_bad in (m_wait, m_passing, m_nk, m_uncov):
                assert messages.drop_body(tx, id=m_bad["id"], env={}, now=600.0) is False
                row = tx.execute("SELECT body, body_dropped_at FROM messages WHERE id = ?", (m_bad["id"],)).fetchone()
                assert row["body"] is not None and row["body_dropped_at"] is None
            assert messages.drop_body(tx, id=999999, env={}, now=600.0) is False

            # All 5 eligible rules succeed once, setting body=NULL and body_dropped_at, then return False on retry.
            for m_ok in (m_ret, m_cov, m_sup, m_car, m_cls):
                assert messages.drop_body(tx, id=m_ok["id"], env={}, now=650.0) is True
                assert messages.drop_body(tx, id=m_ok["id"], env={}, now=651.0) is False
                row = tx.execute("SELECT body, body_dropped_at FROM messages WHERE id = ?", (m_ok["id"],)).fetchone()
                assert row["body"] is None and row["body_dropped_at"] == 650.0
    finally:
        store.close()


def test_seal_and_stop_bind_alloc_state_pair_from_single_registry(tmp_path, monkeypatch):
    store = _open_store()
    try:
        with store.write("alloc") as atx:
            atx.execute("CREATE TABLE alloc_seal_log (program TEXT NOT NULL)")

        mod_name = "_test_2c_w_alloc_pair"
        stop_seen_modules: list[frozenset[str]] = []

        def f3_x7(tx, *, program, **kw):
            tx.execute("INSERT INTO alloc_seal_log (program) VALUES (?)", (program,))

        def f5_x5(tx, **kw):
            stop_seen_modules.append(tx.modules)

        _reg_mod(
            monkeypatch,
            mod_name,
            {
                "make_f3": lambda ctx: {"X7": f3_x7},
                "make_f5": lambda ctx: {"X5": f5_x5},
            },
        )

        # 1. With F3 X7 (store_modules=["alloc"]) declared in TOML:
        cfg_f3 = _write_ownership_toml(
            tmp_path,
            name="with_f3.toml",
            fillers_toml=(
                f'[[extension_fillers]]\npiece = "F3"\nfactory = "{mod_name}:make_f3"\n'
                f'interfaces = ["X7"]\nstore_modules = ["alloc"]\n\n'
                f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X5"]\n'
            ),
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_f3)
        assert seal_write_modules() == ("alloc", "operations", "state")

        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10023]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "ses_w1", role="worker")
            m1, _ = messages.insert_message(tx, key="k-stop-m1", kind="steer", sender="ses_mgr", to="ses_w1", body="a", delivery="steer")
            m2, _ = messages.insert_message(tx, key="k-stop-m2", kind="steer", sender="ses_mgr", to="ses_w1", body="b", delivery="steer")
            _mark_passed(tx, m1["id"], passed_to="ses_w1", passed_seq=1)
            _mark_passed(tx, m2["id"], passed_to="ses_w1", passed_seq=2)

            # Calling seal inside plain Store.write("state") refuses missing_store_module BEFORE any write!
            with pytest.raises(StateRefused) as exc:
                programs.seal(tx, id="[ap:P10023]", caller="ses_mgr", env={}, now=110.0)
            assert exc.value.code == "missing_store_module"
            assert tx.execute("SELECT lifecycle FROM programs WHERE id = '[ap:P10023]'").fetchone()["lifecycle"] == "open"

        # Calling seal inside Store.write(seal_write_modules()) commits BOTH state seal AND alloc_seal_log row atomically.
        with store.write(seal_write_modules()) as tx:
            res = programs.seal(tx, id="[ap:P10023]", caller="ses_mgr", env={}, now=120.0)
            assert res["sealed"] is True
        assert [r["program"] for r in store.read("SELECT program FROM alloc_seal_log")] == ["[ap:P10023]"]

        # sessions.stop opens ("alloc", "operations", "state") on kind='done' and ("operations", "state") on kind='partial'.
        sessions.stop(store, caller="ses_w1", covers=m1["id"], kind="partial", env={}, now=130.0)
        sessions.stop(store, caller="ses_w1", covers=m2["id"], kind="done", env={}, now=140.0)
        assert stop_seen_modules == [frozenset({"operations", "state"}), frozenset({"alloc", "operations", "state"})]

        # 2. Without F3 declared (only F5 + required F8), seal_write_modules() returns ("operations", "state") and stop(kind='done') uses ("operations", "state").
        cfg_no_f3 = _write_ownership_toml(
            tmp_path,
            name="no_f3.toml",
            fillers_toml=f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X5"]\n',
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg_no_f3)
        assert seal_write_modules() == ("operations", "state")
        with store.write("state") as tx:
            m3, _ = messages.insert_message(tx, key="k-stop-m3", kind="steer", sender="ses_mgr", to="ses_w1", body="c", delivery="steer")
            _mark_passed(tx, m3["id"], passed_to="ses_w1", passed_seq=3)
        stop_seen_modules.clear()
        sessions.stop(store, caller="ses_w1", covers=m3["id"], kind="done", env={}, now=150.0)
        assert stop_seen_modules == [frozenset({"operations", "state"})]
    finally:
        store.close()


def test_seal_ends_tenures_closes_open_sessions_calls_x6_x7_and_leaves_passing_rings(tmp_path, monkeypatch):
    mod_name = "_test_2c_w_seal_full"
    x6_events: list[dict[str, Any]] = []
    x7_events: list[dict[str, Any]] = []
    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f2": lambda ctx: {"X6": lambda tx, **kw: x6_events.append(kw)},
            "make_f4": lambda ctx: {"X7": lambda tx, **kw: x7_events.append(kw), "X14": lambda tx, **kw: None},
        },
    )
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X6"]\n\n'
            f'[[extension_fillers]]\npiece = "F4"\nfactory = "{mod_name}:make_f4"\ninterfaces = ["X7", "X14"]\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write(seal_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10024]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "agy_lead", engine="antigravity", role="conductor", program="[ap:P10024]")
            _seed_session(tx, "ses_worker", role="worker", program="[ap:P10024]")

            # Seat agy_lead (creates waiting gone:program:[ap:P10024]:agy_lead ring) and test BOTH waiting and passing gone rings.
            seat_res = sessions.seat(
                tx, seat="program:[ap:P10024]", session="agy_lead", expect_holder=None,
                first_input=_first_input("fi-lead"), caller="ses_mgr", birth_program="[ap:P10024]", env={}, now=101.0,
            )
            gone_ring_id = seat_res["gone_ring_id"]
            assert gone_ring_id is not None

            # Also seed a second program whose gone: ring is already 'passing' so seal must leave it untouched.
            programs.birth(tx, id="[ap:P10025]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=102.0)
            _seed_session(tx, "agy_lead2", engine="antigravity", role="conductor", program="[ap:P10025]")
            seat_res2 = sessions.seat(
                tx, seat="program:[ap:P10025]", session="agy_lead2", expect_holder=None,
                first_input=_first_input("fi-lead2"), caller="ses_mgr", birth_program="[ap:P10025]", env={}, now=103.0,
            )
            tx.execute("UPDATE messages SET state = 'passing', passed_to = 'ses_mgr' WHERE id = ?", (seat_res2["gone_ring_id"],))

            # Seal P10024 by its OWN lead (multi-session program: lead + worker; proves single entry attestation without self-close break!).
            seal1 = programs.seal(
                tx,
                id="[ap:P10024]",
                caller="agy_lead",
                env={"AGY_CONTEXT_GENERATION": "1", "AGY_CONTEXT_BINDING": "tok-agy_lead"},
                now=200.0,
            )
            assert seal1["sealed"] is True
            assert seal1["already_sealed"] is False
            assert set(seal1["closed"]) == {("agy_lead", 1), ("ses_worker", None)}
            assert seal1["tenures_ended"] == ["program:[ap:P10024]"]
            assert f"M-{gone_ring_id}" in seal1["returned"]
            assert sessions.holds(tx, "agy_lead", "program:[ap:P10024]") is False
            ring1 = tx.execute("SELECT state, returned_why FROM messages WHERE id = ?", (gone_ring_id,)).fetchone()
            assert ring1["state"] == "returned" and ring1["returned_why"] == "sealed"
            assert x6_events == []  # Locked §1.1: no X6 close routing.
            assert len(x7_events) == 1 and x7_events[0]["program"] == "[ap:P10024]" and x7_events[0]["door"] is None

            # Seal P10025 by attested app:oc-manager-app with door='app:phone'; passing gone: ring stays 'passing' and door forwards to X6/X7!
            _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
            x6_events.clear()
            x7_events.clear()
            seal2 = programs.seal(
                tx, id="[ap:P10025]", attested_actor=True, door="app:phone", env={}, now=210.0,
            )
            assert seal2["sealed"] is True
            ring2 = tx.execute("SELECT state FROM messages WHERE id = ?", (seat_res2["gone_ring_id"],)).fetchone()
            assert ring2["state"] == "passing"
            assert x6_events == []  # Locked §1.1: only the kept X7 owners run.
            assert x7_events == [{"program": "[ap:P10025]", "caller": "app:oc-manager-app", "door": "app:phone", "now": 210.0}]

            # Idempotent repeat seal is a no-op with zero extra X7 calls.
            repeat = programs.seal(tx, id="[ap:P10025]", attested_actor=True, door="app:phone", env={}, now=220.0)
            assert repeat == {
                "id": "[ap:P10025]",
                "sealed": False,
                "already_sealed": True,
                "returned": [],
                "closed": [],
                "tenures_ended": [],
            }
            assert len(x7_events) == 1
    finally:
        store.close()


def test_reopen_calls_x12_purge_fence(tmp_path, monkeypatch):
    mod_name = "_test_2c_w_reopen_x12"
    x12_calls: list[dict[str, Any]] = []
    block = {"active": True}

    def x12_hook(tx, **kw):
        x12_calls.append(kw)
        if block["active"]:
            raise StateRefused("purge_in_progress", "program session deleting")

    _reg_mod(monkeypatch, mod_name, {"make_f2": lambda ctx: {"X12": x12_hook}})
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X12"]\n',
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write(seal_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10025]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            programs.seal(tx, id="[ap:P10025]", caller="ses_mgr", env={}, now=110.0)

            # X12 refusal leaves program sealed.
            with pytest.raises(StateRefused) as exc:
                programs.reopen(tx, id="[ap:P10025]", caller="ses_mgr", env={})
            assert exc.value.code == "purge_in_progress"
            assert tx.execute("SELECT lifecycle FROM programs WHERE id = '[ap:P10025]'").fetchone()["lifecycle"] == "sealed"

            # Clearing X12 fence lets reopen commit lifecycle='open' and clear sealed_at/sealed_by.
            block["active"] = False
            res = programs.reopen(tx, id="[ap:P10025]", caller="ses_mgr", env={})
            assert res == {"id": "[ap:P10025]", "reopened": True}
            row = tx.execute("SELECT lifecycle, sealed_at, sealed_by FROM programs WHERE id = '[ap:P10025]'").fetchone()
            assert row["lifecycle"] == "open" and row["sealed_at"] is None and row["sealed_by"] is None
            assert x12_calls[-1]["phase"] == "program_fence" and x12_calls[-1]["program"] == "[ap:P10025]"

            # Reopening an already-open program is a no-op without calling X12 again.
            count_before = len(x12_calls)
            res2 = programs.reopen(tx, id="[ap:P10025]", caller="ses_mgr", env={})
            assert res2 == {"id": "[ap:P10025]", "reopened": False}
            assert len(x12_calls) == count_before

            # Attested app listing reopen works on a sealed program.
            programs.seal(tx, id="[ap:P10025]", caller="ses_mgr", env={}, now=120.0)
            _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
            assert programs.reopen(tx, id="[ap:P10025]", attested_actor=True, env={}) == {"id": "[ap:P10025]", "reopened": True}
    finally:
        store.close()


def test_stop_already_covered_input_is_total_noop(tmp_path, monkeypatch):
    """T2BC-3: old --done + --close + stance on quick-program lead arriving after newer stop is a TOTAL NO-OP."""
    mod_name = "_test_2c_w_stop_noop"
    hook_hits = {"X5": 0, "X6": 0, "X7": 0}
    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f5": lambda ctx: {"X5": lambda tx, **kw: hook_hits.__setitem__("X5", hook_hits["X5"] + 1)},
            "make_f2": lambda ctx: {"X6": lambda tx, **kw: hook_hits.__setitem__("X6", hook_hits["X6"] + 1)},
            "make_f3": lambda ctx: {"X7": lambda tx, **kw: hook_hits.__setitem__("X7", hook_hits["X7"] + 1)},
        },
    )
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X5"]\n\n'
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X6"]\n\n'
            f'[[extension_fillers]]\npiece = "F3"\nfactory = "{mod_name}:make_f3"\ninterfaces = ["X7"]\nstore_modules = ["alloc"]\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:PQ0026]", kind="quick", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(
                tx,
                "ses_qlead",
                role="conductor",
                program="[ap:PQ0026]",
                seat="program:[ap:PQ0026]",
                seat_number=1,
                holds_seat=1,
                close_on_done=1,
            )
            m_old, _ = messages.insert_message(tx, key="k-q-1", kind="steer", sender="ses_mgr", to="ses_qlead", body="1", delivery="steer")
            m_new, _ = messages.insert_message(tx, key="k-q-2", kind="steer", sender="ses_mgr", to="ses_qlead", body="2", delivery="steer")
            _mark_passed(tx, m_old["id"], passed_to="ses_qlead", passed_seq=1)
            _mark_passed(tx, m_new["id"], passed_to="ses_qlead", passed_seq=2)

        # First stop covers newer seq=2 with kind='waiting' and stance_note='holding'.
        res_new = sessions.stop(
            store, caller="ses_qlead", covers=m_new["id"], kind="waiting", stance_note="holding", env={}, now=200.0,
        )
        assert res_new == {"covered_seq": 2, "changed": True, "closes": [], "seal": None, "stop_receipts": []}
        assert hook_hits == {"X5": 1, "X6": 0, "X7": 0}

        # Now an older --done + --close + stance stop covering seq=1 arrives -> TOTAL NO-OP FIRST!
        res_old = sessions.stop(
            store,
            caller="ses_qlead",
            covers=m_old["id"],
            kind="done",
            stance="done",
            stance_note="stale done",
            close=True,
            env={},
            now=250.0,
        )
        assert res_old == {"covered_seq": 2, "changed": False, "closes": [], "seal": None}
        assert Room.over(store).stop_receipts("ses_qlead")["items"] == []
        assert hook_hits == {"X5": 1, "X6": 0, "X7": 0}

        sess = store.read(
            "SELECT covered_seq, stop_kind, stopped_at, close_requested_at FROM sessions WHERE id = 'ses_qlead'"
        )[0]
        assert sess["covered_seq"] == 2
        assert sess["stop_kind"] == "waiting"
        assert sess["stopped_at"] == 200.0
        assert sess["close_requested_at"] is None

        prog = store.read("SELECT lifecycle, stance, stance_note FROM programs WHERE id = '[ap:PQ0026]'")[0]
        assert prog["lifecycle"] == "open"
        assert prog["stance"] == "waiting"
        assert prog["stance_note"] == "holding"
    finally:
        store.close()


def test_stop_close_on_done_parks_non_quick_lead_everyday_in_same_tx(tmp_path, monkeypatch):
    """Runnable proof of close_on_done=1 (an everyday park) without touching Room.marks (non-quick-lead path)."""
    mod_name = "_test_2c_w_close_on_done"
    x6_calls: list[dict[str, Any]] = []
    x5_calls: list[dict[str, Any]] = []
    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f2": lambda ctx: {"X6": lambda tx, **kw: x6_calls.append(kw)},
            "make_f5": lambda ctx: {"X5": lambda tx, **kw: x5_calls.append(kw)},
        },
    )
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X6"]\n\n'
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X5"]\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_cod", role="worker", close_on_done=1)
            m1, _ = messages.insert_message(tx, key="k-cod-1", kind="steer", sender="ses_cod", to="ses_cod", body="1", delivery="steer")
            m2, _ = messages.insert_message(tx, key="k-cod-2", kind="steer", sender="ses_cod", to="ses_cod", body="2", delivery="steer")
            _mark_passed(tx, m1["id"], passed_to="ses_cod", passed_seq=1)
            _mark_passed(tx, m2["id"], passed_to="ses_cod", passed_seq=2)

        # Partial stop does NOT trigger close_on_done.
        sessions.stop(store, caller="ses_cod", covers=m1["id"], kind="partial", env={}, now=100.0)
        assert store.read("SELECT close_requested_at FROM sessions WHERE id = 'ses_cod'")[0]["close_requested_at"] is None
        assert x6_calls == []
        assert x5_calls[-1]["close"] is False

        # Done stop with close_on_done=1 parks everyday in the SAME transaction (flag unset, no X6) and X5(close=True).
        sessions.stop(store, caller="ses_cod", covers=m2["id"], kind="done", env={}, now=200.0)
        row = store.read("SELECT * FROM sessions WHERE id = 'ses_cod'")[0]
        assert row["close_requested_at"] is None
        assert row["live_state"] == "stopped"
        assert sessions.ended_by_act(row)
        assert row["last_activity_at"] == 200.0
        assert x6_calls == []
        assert x5_calls[-1]["close"] is True
    finally:
        store.close()


def test_stop_close_on_done_and_quick_lead_done_seals_unless_keep_mark(tmp_path, monkeypatch):
    """2b+2c integration proof: close_on_done=1 + quick-lead --done seals via Room.marks(..., tx=tx) unless keep mark."""
    from engine.mark import schema as mark_schema
    from engine.mark.addresses import validate_subject

    mod_name = "_test_2bc_stop_quick_seal"
    x5_calls: list[dict[str, Any]] = []
    x6_calls: list[dict[str, Any]] = []
    x7_calls: list[dict[str, Any]] = []

    def make_f3(ctx: Any) -> dict[str, Any]:
        def x7_hook(tx: Any, **kw: Any) -> None:
            assert tx.modules == frozenset({"alloc", "operations", "state"})
            tx.execute("INSERT INTO alloc_quick_seal_log(program) VALUES (?)", (kw["program"],))
            x7_calls.append(kw)

        return {"X7": x7_hook}

    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f2": lambda ctx: {"X6": lambda tx, **kw: x6_calls.append(kw)},
            "make_f3": make_f3,
            "make_f5": lambda ctx: {"X5": lambda tx, **kw: x5_calls.append(kw)},
        },
    )
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X6"]\n\n'
            f'[[extension_fillers]]\npiece = "F3"\nfactory = "{mod_name}:make_f3"\ninterfaces = ["X7"]\nstore_modules = ["alloc"]\n\n'
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X5"]\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        mark_schema.ensure(store)
        with store.write("alloc") as atx:
            atx.execute("CREATE TABLE IF NOT EXISTS alloc_quick_seal_log (program TEXT NOT NULL)")

        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)

            # 1. Non-quick-lead session with close_on_done=1: partial keeps open, done closes in same tx.
            _seed_session(tx, "ses_w_cod", role="worker", close_on_done=1)
            mw1, _ = messages.insert_message(tx, key="k-qs-w1", kind="steer", sender="ses_mgr", to="ses_w_cod", body="1", delivery="steer")
            mw2, _ = messages.insert_message(tx, key="k-qs-w2", kind="steer", sender="ses_mgr", to="ses_w_cod", body="2", delivery="steer")
            _mark_passed(tx, mw1["id"], passed_to="ses_w_cod", passed_seq=1)
            _mark_passed(tx, mw2["id"], passed_to="ses_w_cod", passed_seq=2)

            # 2. Quick program [ap:QS0001] with NO keep mark (lead has close_on_done=1 + open worker + waiting messages).
            programs.birth(tx, id="[ap:QS0001]", kind="quick", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(
                tx,
                "ses_q1_lead",
                role="conductor",
                program="[ap:QS0001]",
                seat="program:[ap:QS0001]",
                seat_number=1,
                holds_seat=1,
                close_on_done=1,
            )
            _seed_session(tx, "ses_q1_worker", role="worker", program="[ap:QS0001]")
            mq1_done, _ = messages.insert_message(tx, key="k-q1-1", kind="steer", sender="ses_mgr", to="ses_q1_lead", body="go", delivery="steer")
            _mark_passed(tx, mq1_done["id"], passed_to="ses_q1_lead", passed_seq=1)
            mq1_wait_prog, _ = messages.insert_message(tx, key="k-q1-wait-p", kind="steer", sender="ses_mgr", to="program:[ap:QS0001]", body="later", delivery="steer")
            mq1_wait_worker, _ = messages.insert_message(tx, key="k-q1-wait-w", kind="steer", sender="ses_mgr", to="ses_q1_worker", body="task", delivery="steer")

            # 3. Quick program [ap:QS0002] with a CLEARED keep mark (must still seal on --done).
            programs.birth(tx, id="[ap:QS0002]", kind="quick", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(
                tx,
                "ses_q2_lead",
                role="conductor",
                program="[ap:QS0002]",
                seat="program:[ap:QS0002]",
                seat_number=1,
                holds_seat=1,
            )
            mq2_done, _ = messages.insert_message(tx, key="k-q2-1", kind="steer", sender="ses_mgr", to="ses_q2_lead", body="go", delivery="steer")
            _mark_passed(tx, mq2_done["id"], passed_to="ses_q2_lead", passed_seq=1)

            # 4. Quick program [ap:QS0003] WITH an active canonical keep mark (must NOT seal on --done).
            programs.birth(tx, id="[ap:QS0003]", kind="quick", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(
                tx,
                "ses_q3_lead",
                role="conductor",
                program="[ap:QS0003]",
                seat="program:[ap:QS0003]",
                seat_number=1,
                holds_seat=1,
                close_on_done=1,
            )
            mq3_done, _ = messages.insert_message(tx, key="k-q3-1", kind="steer", sender="ses_mgr", to="ses_q3_lead", body="go", delivery="steer")
            _mark_passed(tx, mq3_done["id"], passed_to="ses_q3_lead", passed_seq=1)
            mq3_wait_prog, _ = messages.insert_message(tx, key="k-q3-wait-p", kind="steer", sender="ses_mgr", to="program:[ap:QS0003]", body="keep-waiting", delivery="steer")

            # 5. Full program [ap:FS0004] with NO keep mark (must NOT seal on --done).
            programs.birth(tx, id="[ap:FS0004]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(
                tx,
                "ses_f4_lead",
                role="conductor",
                program="[ap:FS0004]",
                seat="program:[ap:FS0004]",
                seat_number=1,
                holds_seat=1,
            )
            mf4_done, _ = messages.insert_message(tx, key="k-f4-1", kind="steer", sender="ses_mgr", to="ses_f4_lead", body="go", delivery="steer")
            _mark_passed(tx, mf4_done["id"], passed_to="ses_f4_lead", passed_seq=1)

        # Write canonical program keep marks directly into mark_marks (validated by engine.mark.addresses.validate_subject,
        # which admits only program:[ap:CORE] and refuses bare [ap:CORE]).
        subj_q2 = validate_subject("program:[ap:QS0002]")
        subj_q3 = validate_subject("program:[ap:QS0003]")
        with store.write("mark") as tx:
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at) "
                "VALUES (?, 'star', '', '{}', 100.0, NULL)",
                (subj_q2,),
            )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at) "
                "VALUES (?, 'keep', '', '{}', 100.0, 105.0)",
                (subj_q2,),
            )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at) "
                "VALUES (?, 'star', '', '{}', 100.0, NULL)",
                (subj_q3,),
            )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at) "
                "VALUES (?, 'keep', '', '{}', 100.0, NULL)",
                (subj_q3,),
            )

        # Scenario 1: close_on_done=1 non-quick worker.
        sessions.stop(store, caller="ses_w_cod", covers=mw1["id"], kind="partial", env={}, now=110.0)
        assert store.read("SELECT close_requested_at FROM sessions WHERE id = 'ses_w_cod'")[0]["close_requested_at"] is None
        assert x6_calls == []
        sessions.stop(store, caller="ses_w_cod", covers=mw2["id"], kind="done", env={}, now=120.0)
        cod = store.read("SELECT * FROM sessions WHERE id = 'ses_w_cod'")[0]
        assert cod["live_state"] == "stopped" and sessions.ended_by_act(cod)  # Locked §4.3.
        assert x6_calls == []
        assert x5_calls[-1]["close"] is True

        # Scenario 2: quick lead --done without keep mark seals [ap:QS0001] atomically with alloc+state,
        # closes lead & worker once each (no duplicate X6 despite close_on_done=1), returns waiting msgs, invokes X7.
        x6_calls.clear()
        x7_calls.clear()
        res_q1 = sessions.stop(store, caller="ses_q1_lead", covers=mq1_done["id"], kind="done", env={}, now=200.0)
        assert res_q1["covered_seq"] == 1
        assert res_q1["changed"] is True
        assert res_q1["closes"] == []
        assert res_q1["seal"] == {
            "id": "[ap:QS0001]",
            "sealed": True,
            "already_sealed": False,
            "returned": [f"M-{mq1_wait_prog['id']}", f"M-{mq1_wait_worker['id']}"],
            "closed": [("ses_q1_lead", None), ("ses_q1_worker", None)],
            "tenures_ended": ["program:[ap:QS0001]"],
            "stop_receipts": [
                _only_stop_receipt(store, "ses_q1_lead"), _only_stop_receipt(store, "ses_q1_worker"),
            ],
        }
        p1 = store.read("SELECT lifecycle, sealed_at, sealed_by, stance FROM programs WHERE id = '[ap:QS0001]'")[0]
        assert p1["lifecycle"] == "sealed"
        assert p1["sealed_at"] == 200.0
        assert p1["sealed_by"] == "ses_q1_lead"
        assert p1["stance"] == "done"
        lead1 = store.read("SELECT * FROM sessions WHERE id = 'ses_q1_lead'")[0]
        assert lead1["parked_reason"] is None  # Step 3 sealed (flag written), so Step 4 skipped the everyday park
        worker1 = store.read("SELECT * FROM sessions WHERE id = 'ses_q1_worker'")[0]
        assert lead1["holds_seat"] == 0 and lead1["live_state"] == "stopped"
        assert worker1["live_state"] == "stopped"
        assert sessions.ended_by_act(lead1) and sessions.ended_by_act(worker1)
        assert x6_calls == []  # Locked §4.3: seal stops through X22, not X6.
        assert len(x7_calls) == 1 and x7_calls[0]["program"] == "[ap:QS0001]"
        assert [r["program"] for r in store.read("SELECT program FROM alloc_quick_seal_log")] == ["[ap:QS0001]"]
        for mid in (mq1_wait_prog["id"], mq1_wait_worker["id"]):
            mrow = store.read("SELECT state, returned_why FROM messages WHERE id = ?", (mid,))[0]
            assert mrow["state"] == "returned" and mrow["returned_why"] == "sealed"

        # Scenario 3: quick lead --done with a CLEARED keep mark still seals [ap:QS0002].
        x7_calls.clear()
        res_q2 = sessions.stop(store, caller="ses_q2_lead", covers=mq2_done["id"], kind="done", env={}, now=250.0)
        assert res_q2["covered_seq"] == 1
        assert res_q2["changed"] is True
        assert res_q2["closes"] == []
        assert res_q2["seal"] == {
            "id": "[ap:QS0002]",
            "sealed": True,
            "already_sealed": False,
            "returned": [],
            "closed": [("ses_q2_lead", None)],
            "tenures_ended": ["program:[ap:QS0002]"],
            "stop_receipts": [_only_stop_receipt(store, "ses_q2_lead")],
        }
        p2 = store.read("SELECT lifecycle, sealed_by FROM programs WHERE id = '[ap:QS0002]'")[0]
        assert p2["lifecycle"] == "sealed" and p2["sealed_by"] == "ses_q2_lead"
        assert len(x7_calls) == 1 and x7_calls[0]["program"] == "[ap:QS0002]"

        # Scenario 4: quick lead --done WITH active keep mark does NOT seal [ap:QS0003],
        # preserves tenure and waiting program messages, records stance='done', and honors close_on_done=1 for lead.
        x6_calls.clear()
        x7_calls.clear()
        res_q3 = sessions.stop(store, caller="ses_q3_lead", covers=mq3_done["id"], kind="done", env={}, now=300.0)
        assert res_q3 == {
            "covered_seq": 1, "changed": True, "closes": [("ses_q3_lead", None)], "seal": None,
            "stop_receipts": [_only_stop_receipt(store, "ses_q3_lead")],
        }
        p3 = store.read("SELECT lifecycle, sealed_at, sealed_by, stance FROM programs WHERE id = '[ap:QS0003]'")[0]
        assert p3["lifecycle"] == "open"
        assert p3["sealed_at"] is None and p3["sealed_by"] is None
        assert p3["stance"] == "done"
        lead3 = store.read("SELECT * FROM sessions WHERE id = 'ses_q3_lead'")[0]
        assert lead3["holds_seat"] == 1
        # Unsealed, so close_on_done=1 is the lead's everyday park (flag unset, no X6).
        assert lead3["close_requested_at"] is None
        assert lead3["live_state"] == "stopped" and sessions.ended_by_act(lead3)
        assert x6_calls == []
        assert x7_calls == []
        m3w = store.read("SELECT state, returned_why FROM messages WHERE id = ?", (mq3_wait_prog["id"],))[0]
        assert m3w["state"] == "waiting" and m3w["returned_why"] is None

        # Scenario 5: full-program lead --done without keep mark does NOT seal [ap:FS0004].
        x6_calls.clear()
        x7_calls.clear()
        res_f4 = sessions.stop(store, caller="ses_f4_lead", covers=mf4_done["id"], kind="done", env={}, now=350.0)
        assert res_f4 == {"covered_seq": 1, "changed": True, "closes": [], "seal": None, "stop_receipts": []}
        p4 = store.read("SELECT lifecycle, sealed_at, stance FROM programs WHERE id = '[ap:FS0004]'")[0]
        assert p4["lifecycle"] == "open" and p4["sealed_at"] is None and p4["stance"] == "done"
        assert store.read("SELECT holds_seat, close_requested_at FROM sessions WHERE id = 'ses_f4_lead'")[0]["holds_seat"] == 1
        assert x6_calls == [] and x7_calls == []
    finally:
        store.close()

    # Scenario 6: absent mark_marks table fails closed with unknown_coverage (never seals around unreadable marks).
    bare = _open_store()
    try:
        with bare.write("state") as tx:
            _seed_session(tx, "ses_mgr_b", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:QS0005]", kind="quick", started_by="ses_mgr_b", excluded_families=[], env={}, now=100.0)
            _seed_session(
                tx,
                "ses_q5_lead",
                role="conductor",
                program="[ap:QS0005]",
                seat="program:[ap:QS0005]",
                seat_number=1,
                holds_seat=1,
            )
            mq5, _ = messages.insert_message(tx, key="k-q5-1", kind="steer", sender="ses_mgr_b", to="ses_q5_lead", body="go", delivery="steer")
            _mark_passed(tx, mq5["id"], passed_to="ses_q5_lead", passed_seq=1)

        with pytest.raises(StateRefused) as exc:
            sessions.stop(bare, caller="ses_q5_lead", covers=mq5["id"], kind="done", env={}, now=400.0)
        assert exc.value.code == "unknown_coverage"
        # Full rollback: cover, stance, and lifecycle all remain untouched.
        assert bare.read("SELECT covered_seq, close_requested_at FROM sessions WHERE id = 'ses_q5_lead'")[0]["covered_seq"] == 0
        p5 = bare.read("SELECT lifecycle, stance FROM programs WHERE id = '[ap:QS0005]'")[0]
        assert p5["lifecycle"] == "open" and p5["stance"] is None
    finally:
        bare.close()


def test_stop_passes_owes_work_to_x5_with_null_sender_carries_and_excluding_warm(tmp_path, monkeypatch):
    mod_name = "_test_2c_w_owes_x5"
    x5_owes: list[bool] = []
    _reg_mod(monkeypatch, mod_name, {"make_f5": lambda ctx: {"X5": lambda tx, **kw: x5_owes.append(kw["owes_work"])}})
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X5"]\n',
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_b1", role="worker")
            m1, _ = messages.insert_message(tx, key="k-ow-1", kind="steer", sender="ses_b1", to="ses_b1", body="1", delivery="steer")
            m_warm, _ = messages.insert_message(tx, key="k-ow-warm", kind="steer", sender="job:oc-base-warm", to="ses_b1", body="w", delivery="queue")
            _mark_passed(tx, m1["id"], passed_to="ses_b1", passed_seq=1)
            _mark_passed(tx, m_warm["id"], passed_to="ses_b1", passed_seq=2)

        # Only uncovered warm prompt remains -> owes_work is False!
        sessions.stop(store, caller="ses_b1", covers=m1["id"], kind="partial", env={}, now=100.0)
        assert x5_owes == [False]

        # Add uncovered null-sender carry (passed_seq=4) and another covered message (passed_seq=3) -> owes_work is True!
        with store.write("state") as tx:
            m3, _ = messages.insert_message(tx, key="k-ow-3", kind="steer", sender="ses_b1", to="ses_b1", body="3", delivery="steer")
            _mark_passed(tx, m3["id"], passed_to="ses_b1", passed_seq=3)
            m_null_carry, _ = messages.insert_message(
                tx, key="k-ow-null-carry", kind="carry", sender=None, to="ses_b1", body="carried null sender", delivery="steer"
            )
            _mark_passed(tx, m_null_carry["id"], passed_to="ses_b1", passed_seq=4)

        sessions.stop(store, caller="ses_b1", covers=m3["id"], kind="partial", env={}, now=110.0)
        assert x5_owes == [False, True]

        # Cover the null-sender carry (passed_seq=4) -> owes_work returns to False.
        sessions.stop(store, caller="ses_b1", covers=m_null_carry["id"], kind="done", env={}, now=120.0)
        assert x5_owes == [False, True, False]
    finally:
        store.close()


def test_owes_work_and_seat_number_bounded_vm_steps_independent_of_history():
    """T2BC-1 & LOCK amendment [ap:EIINHH] rev 2 A2: exact EQP + constant set_progress_handler VM steps across 10 vs 2,000 rows."""
    seat_sql = "SELECT seat_number FROM sessions WHERE seat = ? AND seat IS NOT NULL ORDER BY seat_number DESC LIMIT 1"
    passing_sql = (
        "SELECT 1 FROM messages WHERE passed_to = ? AND state = 'passing' "
        "AND (sender IS NULL OR sender != 'job:oc-base-warm') LIMIT 1"
    )
    owes_sql = (
        "SELECT 1 FROM messages WHERE passed_to = ? AND state = 'passed' "
        "AND (sender IS NULL OR sender != 'job:oc-base-warm') AND passed_seq > ? LIMIT 1"
    )

    def _measure_at_scale(n_rows: int) -> dict[str, Any]:
        store = _open_store()
        try:
            with store.write("state") as tx:
                # Seed n_rows historical holders on BOTH a program seat and a standing seat.
                for i in range(1, n_rows + 1):
                    _seed_session(
                        tx,
                        f"s_prog_{i}",
                        role="conductor",
                        program="[ap:P10029]",
                        seat="program:[ap:P10029]",
                        seat_number=i,
                        holds_seat=1 if i == n_rows else 0,
                    )
                _seed_session(tx, "s_target", role="worker", covered_seq=n_rows)
                # Seed n_rows covered non-warm messages (passed_seq 1..n_rows) + n_rows uncovered warm prompts (n_rows+1..2*n_rows).
                for i in range(1, n_rows + 1):
                    tx.execute(
                        """INSERT INTO messages (
                            key, kind, sender, "to", body, wake, delivery, created_at, state,
                            passed_to, claims, passed_at, passed_seq
                        ) VALUES (?, 'steer', 's_other', 's_target', 'b', 'now', 'steer', 1.0, 'passed', 's_target', 1, 2.0, ?)""",
                        (f"cov-{i}", i),
                    )
                    tx.execute(
                        """INSERT INTO messages (
                            key, kind, sender, "to", body, wake, delivery, created_at, state,
                            passed_to, claims, passed_at, passed_seq
                        ) VALUES (?, 'steer', 'job:oc-base-warm', 's_target', 'w', 'now', 'queue', 1.0, 'passed', 's_target', 1, 2.0, ?)""",
                        (f"warm-{i}", n_rows + i),
                    )

            eqp_seat = [r["detail"] for r in store.read(f"EXPLAIN QUERY PLAN {seat_sql}", ("program:[ap:P10029]",))]
            eqp_passing = [r["detail"] for r in store.read(f"EXPLAIN QUERY PLAN {passing_sql}", ("s_target",))]
            eqp_owes = [r["detail"] for r in store.read(f"EXPLAIN QUERY PLAN {owes_sql}", ("s_target", n_rows))]

            def _count_vm(fn) -> tuple[Any, int]:
                steps = [0]

                def _handler() -> int:
                    steps[0] += 1
                    return 0

                store.db.set_progress_handler(_handler, 1)
                try:
                    val = fn()
                finally:
                    store.db.set_progress_handler(None, 0)
                return val, steps[0]

            with store.write("state") as tx:
                max_row, seat_steps = _count_vm(lambda: tx.execute(seat_sql, ("program:[ap:P10029]",)).fetchone())
                assert max_row["seat_number"] == n_rows

                p_row, passing_steps = _count_vm(lambda: tx.execute(passing_sql, ("s_target",)).fetchone())
                assert p_row is None

                o_row, owes_probe_steps = _count_vm(lambda: tx.execute(owes_sql, ("s_target", n_rows)).fetchone())
                assert o_row is None

                owes_val, owes_fn_steps = _count_vm(lambda: sessions.owes_work(tx, "s_target"))
                assert owes_val is False

                # Functional check: adding 1 uncovered null-sender carry flips owes_work to True.
                tx.execute(
                    """INSERT INTO messages (
                        key, kind, sender, "to", body, wake, delivery, created_at, state,
                        passed_to, claims, passed_at, passed_seq
                    ) VALUES ('null-carry-1', 'carry', NULL, 's_target', 'c', 'now', 'steer', 1.0, 'passed', 's_target', 1, 2.0, ?)""",
                    (2 * n_rows + 1,),
                )
                assert sessions.owes_work(tx, "s_target") is True

            return {
                "eqp_seat": eqp_seat,
                "eqp_passing": eqp_passing,
                "eqp_owes": eqp_owes,
                "seat_steps": seat_steps,
                "passing_steps": passing_steps,
                "owes_probe_steps": owes_probe_steps,
                "owes_fn_steps": owes_fn_steps,
            }
        finally:
            store.close()

    m10 = _measure_at_scale(10)
    m2000 = _measure_at_scale(2000)

    # Exact EXPLAIN QUERY PLAN assertions per LOCK amendment [ap:EIINHH] rev 2 A2:
    for m in (m10, m2000):
        seat_plan = " | ".join(m["eqp_seat"])
        passing_plan = " | ".join(m["eqp_passing"])
        owes_plan = " | ".join(m["eqp_owes"])
        assert "SCAN" not in seat_plan
        assert "USING COVERING INDEX idx_sessions_seat_seat_number" in seat_plan
        assert "SCAN" not in passing_plan
        assert "SCAN" not in owes_plan
        assert "SEARCH messages USING INDEX idx_messages_owes_work (passed_to=? AND passed_seq>?)" in owes_plan

    # Constant SQLite VM-step counts independent of 200x history growth (10 vs 2,000 rows):
    assert m10["seat_steps"] == m2000["seat_steps"]
    assert m10["passing_steps"] == m2000["passing_steps"]
    assert m10["owes_probe_steps"] == m2000["owes_probe_steps"]
    assert m10["owes_fn_steps"] == m2000["owes_fn_steps"]


def test_seat_refuses_closed_holder_and_program_mismatch_and_calls_x12_x2(tmp_path, monkeypatch):
    mod_name = "_test_2c_w_seat_x12_x2"
    order: list[tuple[str, Any]] = []
    block_x12 = {"on": False}

    def x12_hook(tx, *, phase, session, **kw):
        order.append(("X12", phase, session))
        if block_x12["on"]:
            raise StateRefused("purge_in_progress", "deleting")

    def x2_hook(tx, *, seat, session, previous, case, **kw):
        order.append(("X2", seat, session, previous, case))

    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f2": lambda ctx: {"X12": x12_hook},
            "make_f5": lambda ctx: {"X2": x2_hook},
        },
    )
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X12"]\n\n'
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X2"]\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, state, members_json) VALUES ('ses_closed', 'opencode', 'purged', '[]')"
            )
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10030]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            programs.birth(tx, id="[ap:P10031]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)

            _seed_session(tx, "ses_closed", role="conductor", program="[ap:P10030]", close_requested_at=90.0)
            _seed_session(tx, "ses_wrong_prog", role="conductor", program="[ap:P10031]")
            _seed_session(tx, "ses_wrong_seat", role="conductor", program="[ap:P10030]", seat="role:desk", seat_number=1)
            _seed_session(tx, "ses_good", role="conductor", program="[ap:P10030]")

            # Closed new holder refuses close_requested.
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:P10030]", session="ses_closed", expect_holder=None,
                    first_input=_first_input("fi-cl"), caller="ses_mgr", birth_program="[ap:P10030]", env={},
                )
            assert exc.value.code == "session_deleted"  # Locked §5.4: only purged deletion refuses.

            # Wrong program refuses program_mismatch.
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:P10030]", session="ses_wrong_prog", expect_holder=None,
                    first_input=_first_input("fi-wp"), caller="ses_mgr", birth_program="[ap:P10030]", env={},
                )
            assert exc.value.code == "program_mismatch"

            # Wrong existing seat refuses seat_mismatch.
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:P10030]", session="ses_wrong_seat", expect_holder=None,
                    first_input=_first_input("fi-ws"), caller="ses_mgr", birth_program="[ap:P10030]", env={},
                )
            assert exc.value.code == "seat_mismatch"

            # X12 refusal aborts before seat writes or X2.
            block_x12["on"] = True
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:P10030]", session="ses_good", expect_holder=None,
                    first_input=_first_input("fi-x12-block"), caller="ses_mgr", birth_program="[ap:P10030]", env={},
                )
            assert exc.value.code == "purge_in_progress"
            assert sessions.holds(tx, "ses_good", "program:[ap:P10030]") is False

            # Valid seating invokes X12 before writes and X2 after writes.
            order.clear()
            block_x12["on"] = False
            sessions.seat(
                tx, seat="program:[ap:P10030]", session="ses_good", expect_holder=None,
                first_input=_first_input("fi-good"), caller="ses_mgr", birth_program="[ap:P10030]", env={}, now=120.0,
            )
            assert order == [
                ("X12", "session_fence", "ses_good"),
                ("X2", "program:[ap:P10030]", "ses_good", None, 3),
            ]
    finally:
        store.close()


def test_seat_program_writes_gone_ring_supersedes_prev_and_returns_superseded_on_opencode_successor():
    store = _open_store()
    try:
        with store.write(seat_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10031]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(tx, "cc_c1", engine="claude", role="conductor", program="[ap:P10031]")
            _seed_session(tx, "agy_c2", engine="antigravity", role="conductor", program="[ap:P10031]")
            _seed_session(tx, "oc_c3", engine="opencode", role="conductor", program="[ap:P10031]")

            # 1. Claude holder writes gone:program:[ap:P10031]:cc_c1 addressed to role:inbox, supersedes=None.
            r1 = sessions.seat(
                tx, seat="program:[ap:P10031]", session="cc_c1", expect_holder=None,
                first_input=_first_input("fi-1"), caller="ses_mgr", birth_program="[ap:P10031]", env={}, now=101.0,
            )
            ring1 = tx.execute("SELECT * FROM messages WHERE id = ?", (r1["gone_ring_id"],)).fetchone()
            assert ring1["key"] == "gone:program:[ap:P10031]:cc_c1"
            assert ring1["kind"] == "ring" and ring1["to"] == "role:inbox"
            assert ring1["wake"] == "gone:cc_c1" and ring1["supersedes"] is None and ring1["delivery"] == "steer"

            # 2. Neon successor writes gone:program:[ap:P10031]:agy_c2 superseding ring1.
            r2 = sessions.seat(
                tx, seat="program:[ap:P10031]", session="agy_c2", expect_holder="cc_c1",
                first_input=_first_input("fi-2"), caller="ses_mgr", env={}, now=102.0,
            )
            ring2 = tx.execute("SELECT * FROM messages WHERE id = ?", (r2["gone_ring_id"],)).fetchone()
            assert ring2["key"] == "gone:program:[ap:P10031]:agy_c2"
            assert ring2["supersedes"] == ring1["id"]
            assert ring2["state"] == "waiting"

            # 3. OpenCode successor writes NO new gone: ring and returns previous waiting gone: ring as 'superseded'.
            r3 = sessions.seat(
                tx, seat="program:[ap:P10031]", session="oc_c3", expect_holder="agy_c2",
                first_input=_first_input("fi-3"), caller="ses_mgr", env={}, now=103.0,
            )
            assert r3["gone_ring_id"] is None
            assert tx.execute("SELECT 1 FROM messages WHERE key = 'gone:program:[ap:P10031]:oc_c3'").fetchone() is None
            ring2_after = tx.execute("SELECT state, returned_why FROM messages WHERE id = ?", (ring2["id"],)).fetchone()
            assert ring2_after["state"] == "returned" and ring2_after["returned_why"] == "superseded"
    finally:
        store.close()


def _seat_notice_lead(store, *, engine="claude", program_kind="full", close_on_done=0):
    """Use the real seating writer to arm the program-seat gone ring."""
    with store.write(seat_write_modules()) as tx:
        _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
        _seed_session(tx, "ses_inbox", role="standing")
        inbox = sessions.seat(
            tx, seat="role:inbox", session="ses_inbox", expect_holder=None, number=1,
            first_input=_first_input("notice-inbox-input"), caller="ses_mgr", env={}, now=100.0,
        )
        _mark_passed(tx, inbox["seat_input"], passed_to="ses_inbox", passed_seq=1)
        programs.birth(
            tx, id="[ap:FIN001]", kind=program_kind, started_by="ses_mgr",
            excluded_families=[], env={}, now=100.0,
        )
        _seed_session(
            tx, "notice_lead", engine=engine, role="conductor", program="[ap:FIN001]",
            close_on_done=close_on_done, pid=4321, pid_start=1234,
        )
        seated = sessions.seat(
            tx, seat="program:[ap:FIN001]", session="notice_lead", expect_holder=None,
            first_input=_first_input("notice-lead-input"), caller="ses_mgr",
            birth_program="[ap:FIN001]", env={}, now=101.0,
        )
        _mark_passed(tx, seated["seat_input"], passed_to="notice_lead", passed_seq=1, generation=1)
    prefix = "CC" if engine == "claude" else "AGY"
    env = {f"{prefix}_CONTEXT_GENERATION": "1", f"{prefix}_CONTEXT_BINDING": "tok-notice_lead"}
    return seated, env


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize("close", [True, False], ids=["explicit-close", "close-on-done"])
def test_done_close_returns_program_gone_ring_and_keeps_paced_notice(engine, close):
    """One closing done transaction discharges the ring, not its wake predicate."""
    from engine.msg.worker import check_claim_predicates

    store = _open_store()
    try:
        seated, env = _seat_notice_lead(store, engine=engine, close_on_done=int(not close))
        answer = sessions.stop(
            store, caller="notice_lead", covers=seated["seat_input"], kind="done",
            close=close, env=env, now=200.0,
        )
        assert answer == {
            "covered_seq": 1, "changed": True, "closes": [("notice_lead", 1)], "seal": None,
            "stop_receipts": [_only_stop_receipt(store, "notice_lead")],
        }
        with store.write("state") as tx:
            ring = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (seated["gone_ring_id"],)).fetchone())
            assert (ring["state"], ring["returned_why"]) == ("returned", "retired")
            assert check_claim_predicates(tx, ring, now=200.0) == (False, "not_waiting", None, None, None)
            # The raw evaluator is unchanged; only waiting rows may reach it in Mail.
            assert messages.evaluate_wake(tx, ring, now=200.0) == (False, None, None)  # Locked §5.3.
            notices = tx.execute("SELECT * FROM messages WHERE key LIKE 'stop-done:%'").fetchall()
            assert len(notices) == 1
            assert notices[0]["kind"] == "notice" and notices[0]["to"] == "role:inbox"
            assert notices[0]["state"] == "waiting" and notices[0]["wake"].startswith("at:")
            assert messages.evaluate_wake(tx, notices[0], now=200.0) == (False, None, None)
            row = tx.execute("SELECT * FROM sessions WHERE id = 'notice_lead'").fetchone()
            assert (row["stop_kind"], row["live_state"], row["close_requested_at"], row["holds_seat"]) == (
                "done", "stopped", None, 1,
            )
            program = tx.execute("SELECT * FROM programs WHERE id = '[ap:FIN001]'").fetchone()
            assert (program["stance"], program["stance_by"], program["lifecycle"]) == ("done", "notice_lead", "open")
    finally:
        store.close()


@pytest.mark.parametrize(
    "action, expected_state, expected_why, expected_rang",
    [
        ("done-open", "waiting", None, "gone"),
        ("quick-seal", "returned", "sealed", None),
        ("everyday", "waiting", None, None),
        ("partial", "waiting", None, None),
        ("failed", "waiting", None, None),
        ("halted", "waiting", None, None),
        ("handoff", "waiting", None, None),
        ("death", "waiting", None, "gone"),
        ("idle", "waiting", None, None),
    ],
)
def test_program_gone_ring_finish_fences(tmp_path, monkeypatch, action, expected_state, expected_why, expected_rang):
    """Seal keeps its reason; other close doors and genuine deaths keep their notice."""
    from engine.mark import schema as mark_schema
    from engine.msg.worker import check_claim_predicates
    from engine.state import park_write_modules

    _setup_fake_proc(tmp_path, monkeypatch)
    store = _open_store()
    try:
        if action == "quick-seal":
            mark_schema.ensure(store)
        seated, env = _seat_notice_lead(store, program_kind="quick" if action == "quick-seal" else "full")
        if action in ("done-open", "quick-seal", "partial", "failed", "halted", "handoff"):
            sessions.stop(
                store, caller="notice_lead", covers=seated["seat_input"],
                kind="done" if action in ("done-open", "quick-seal") else action,
                close=action != "done-open", env=env, now=200.0,
            )
        elif action == "everyday":
            with store.write(park_write_modules()) as tx:
                sessions.mark_stopped(tx, session="notice_lead", cause="act", by="ses_mgr", env={}, now=200.0)
        elif action == "idle":
            # A stored idle park is logically open, even when its process is gone.
            with store.write("state") as tx:
                tx.execute(
                    "UPDATE sessions SET live_state = 'stopped', stop_act_generation = 1 "
                    "WHERE id = 'notice_lead'"
                )
        with store.write("state") as tx:
            ring = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (seated["gone_ring_id"],)).fetchone())
            assert (ring["state"], ring["returned_why"]) == (expected_state, expected_why)
            due, rang_on, _detail = messages.evaluate_wake(tx, ring, now=200.0)
            assert (due, rang_on) == (expected_rang is not None, expected_rang)
            admitted, reason, _target, claim_rang, _detail = check_claim_predicates(tx, ring, now=200.0)
            assert (admitted, reason, claim_rang) == (
                (False, "not_waiting", None) if expected_state == "returned"
                else (False, "wake_not_due", None) if expected_rang is None
                else (True, None, expected_rang)
            )
    finally:
        store.close()


def test_request_close_admits_attested_starting_job_only_for_own_started_by_job(tmp_path, monkeypatch):
    """T2BC-2: 4th exact close actor (attested listed job matching started_by_job), zero timeout code."""
    cfg = _write_ownership_toml(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "agy_daily", engine="antigravity", role="job", started_by_job="job:oc-engine-daily")
            _seed_session(tx, "agy_claims", engine="antigravity", role="job", started_by_job="job:oc-mem-claims")
            _seed_session(tx, "agy_human", engine="antigravity", role="worker", started_by_job=None)

            # Unlisted/non-attested cgroup refuses not_attested.
            monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", tmp_path / "missing_cg")
            with pytest.raises(StateRefused) as exc:
                sessions.mark_stopped(tx, session="agy_daily", cause="act", attested_actor=True, env={})
            assert exc.value.code == "not_attested"

            # Listed job WITHOUT "close" act (job:oc-boom) refuses act_not_listed.
            _setup_cgroup(tmp_path, monkeypatch, "oc-boom")
            with pytest.raises(StateRefused) as exc:
                sessions.mark_stopped(tx, session="agy_daily", cause="act", attested_actor=True, env={})
            assert exc.value.code == "act_not_listed"

            # Listed job WITH "close" (job:oc-engine-daily) CANNOT close another job's or human session -> no_authority.
            _setup_cgroup(tmp_path, monkeypatch, "oc-engine-daily")
            for other_sid in ("agy_claims", "agy_human"):
                with pytest.raises(StateRefused) as exc:
                    sessions.mark_stopped(tx, session=other_sid, cause="act", attested_actor=True, env={})
                assert exc.value.code == "no_authority"

            # job:oc-engine-daily CAN close its own started_by_job session; door is forced None for non-app actor.
            res = sessions.mark_stopped(tx, session="agy_daily", cause="act", attested_actor=True, door="ignored", env={}, now=500.0)
            assert res["changed"] is True
            row = tx.execute("SELECT * FROM sessions WHERE id = 'agy_daily'").fetchone()
            assert row["live_state"] == "stopped" and sessions.ended_by_act(row)
    finally:
        store.close()


def test_request_close_expect_seat_cas_and_calls_x6(tmp_path, monkeypatch):
    mod_name = "_test_2c_w_close_cas_x6"
    x6_calls: list[dict[str, Any]] = []
    _reg_mod(monkeypatch, mod_name, {"make_f2": lambda ctx: {"X22": lambda tx, **kw: x6_calls.append(kw)}})
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X22"]\n',
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses_rando", role="worker")
            _seed_session(tx, "ses_desk", role="desk", seat="role:desk", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses_old_desk", role="desk", seat="role:desk", seat_number=0, holds_seat=0)

            # Unauthorized caller with expect_seat refuses no_authority.
            with pytest.raises(StateRefused) as exc:
                sessions.mark_stopped(tx, session="ses_desk", cause="act", by="ses_rando", expect_seat="role:desk", env={})
            assert exc.value.code == "no_authority"

            # Authorized caller targeting non-holder refuses holder_changed with zero writes / zero X6.
            with pytest.raises(StateRefused) as exc:
                sessions.mark_stopped(tx, session="ses_old_desk", cause="act", by="ses_mgr", expect_seat="role:desk", env={})
            assert exc.value.code == "holder_changed"
            assert x6_calls == []

            # Authorized caller with matching expect_seat succeeds and invokes X6(door=None).
            res = sessions.mark_stopped(
                tx, session="ses_desk", cause="act", by="ses_mgr", expect_seat="role:desk", door="not-app", env={}, now=600.0
            )
            assert res["changed"] is True
            assert x6_calls == [{"session": "ses_desk", "parker": "ses_mgr", "now": 600.0}]

            # Attested app actor forwards door to X6.
            _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
            x6_calls.clear()
            sessions.mark_stopped(tx, session="ses_old_desk", cause="act", attested_actor=True, door="app:desktop", env={}, now=610.0)
            assert x6_calls == [{"session": "ses_old_desk", "parker": "app:oc-manager-app", "now": 610.0}]
    finally:
        store.close()


def test_mark_restored_marks_waiting_and_passing_not_known_with_notices():
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_sender", role="worker")
            _seed_session(tx, "ses_target", role="worker")
            _seed_session(tx, "ses_waiter", role="worker")

            # 1. Waiting message with a waiting covered: ring -> notice goes to ring target (ses_waiter).
            m_ringed, _ = messages.insert_message(
                tx, key="mr-ringed", kind="steer", sender="ses_sender", to="ses_target", body="a", delivery="steer", now=100.0
            )
            m_ring, _ = messages.insert_message(
                tx, key="mr-ring", kind="ring", sender="ses_waiter", to="ses_waiter", body="r", delivery="steer",
                wake=f"covered:{m_ringed['id']}", now=101.0,
            )
            # 2. Passing message with session sender (no ring) -> notice goes to sender (ses_sender).
            m_pass, _ = messages.insert_message(
                tx, key="mr-pass", kind="steer", sender="ses_sender", to="ses_target", body="b", delivery="steer", now=102.0
            )
            tx.execute("UPDATE messages SET state = 'passing', passed_to = 'ses_target' WHERE id = ?", (m_pass["id"],))
            # 3. Waiting message with non-session sender ('job:oc-boom') -> notice goes to role:primary.
            m_job, _ = messages.insert_message(
                tx, key="mr-job", kind="notice", sender="job:oc-boom", to="role:inbox", body="c", delivery="steer", now=103.0
            )
            # 4. Already passed message -> untouched.
            m_done, _ = messages.insert_message(
                tx, key="mr-done", kind="steer", sender="ses_sender", to="ses_target", body="d", delivery="steer", now=104.0
            )
            _mark_passed(tx, m_done["id"], passed_to="ses_target", passed_seq=1)

            count = messages.mark_restored(tx, now=500.0)
            assert count == 4  # m_ringed, m_ring, m_pass, m_job

            for mid in (m_ringed["id"], m_ring["id"], m_pass["id"], m_job["id"]):
                assert tx.execute("SELECT state FROM messages WHERE id = ?", (mid,)).fetchone()["state"] == "not known"
            assert tx.execute("SELECT state FROM messages WHERE id = ?", (m_done["id"],)).fetchone()["state"] == "passed"

            # Verify emitted engine notices stay 'waiting' (created after snapshot) and route accurately.
            n_ringed = tx.execute("SELECT * FROM messages WHERE key = ?", (f"restored:{m_ringed['id']}:ses_waiter",)).fetchone()
            assert n_ringed is not None and n_ringed["state"] == "waiting" and n_ringed["sender"] == "engine"
            n_pass = tx.execute("SELECT * FROM messages WHERE key = ?", (f"restored:{m_pass['id']}:ses_sender",)).fetchone()
            assert n_pass is not None and n_pass["state"] == "waiting"
            n_job = tx.execute("SELECT * FROM messages WHERE key = ?", (f"restored:{m_job['id']}:role:primary",)).fetchone()
            assert n_job is not None and n_job["state"] == "waiting"
    finally:
        store.close()


def test_withdraw_waiting_and_resolve_not_known_with_x15_and_rule7_claude_gate(tmp_path, monkeypatch):
    """Proves withdraw_waiting, X15 Claude gate, Neon core hold, drop, and LOCK amendment A1 resend clearing replied_at & reply_error while preserving claims."""
    mod_name = "_test_2c_w_x15"
    x15_calls: list[dict[str, Any]] = []
    block_x15 = {"on": False}

    def f1_x15(tx, *, message, session, action, caller, now):
        x15_calls.append({"message": message, "session": session, "action": action, "caller": caller})
        if block_x15["on"]:
            raise StateRefused("generation_held_to_subscription_room", "held")

    _reg_mod(monkeypatch, mod_name, {"make_f1": lambda ctx: {"X15": f1_x15}})
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=f'[[extension_fillers]]\npiece = "F1"\nfactory = "{mod_name}:make_f1"\ninterfaces = ["X15"]\n',
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write(seal_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses_sender", role="worker")
            _seed_session(tx, "ses_rando", role="worker")
            _seed_session(tx, "cc_t1", engine="claude", role="worker", generation=1)
            _seed_session(tx, "agy_t1", engine="antigravity", role="worker", generation=2)

            # 1. withdraw_waiting: unauthorized refused; sender/primary succeeds once.
            mw, _ = messages.insert_message(tx, key="ww-1", kind="steer", sender="ses_sender", to="ses_rando", body="w", delivery="steer")
            with pytest.raises(StateRefused) as exc:
                messages.withdraw_waiting(tx, id=mw["id"], caller="ses_rando", env={})
            assert exc.value.code == "no_authority"
            assert messages.withdraw_waiting(tx, id=mw["id"], caller="ses_sender", env={}) is True
            assert messages.withdraw_waiting(tx, id=mw["id"], caller="ses_mgr", env={}) is False
            wrow = tx.execute("SELECT state, returned_why FROM messages WHERE id = ?", (mw["id"],)).fetchone()
            assert wrow["state"] == "returned" and wrow["returned_why"] == "dropped"

            # 2. Claude not-known message: X15 gate runs; refusal blocks drop & resend; allowing clears per-delivery fields + replied_at/reply_error (A1) keeping claims.
            mc, _ = messages.insert_message(tx, key="nk-cc-1", kind="steer", sender="ses_sender", to="cc_t1", body="cc", delivery="steer")
            tx.execute(
                """UPDATE messages
                   SET state = 'not known', passed_to = 'cc_t1', native_id = 'nat-1', generation = 1,
                       claim_pid = 123, claim_start = 456, claim_boot = 'boot-1', claims = 3,
                       rang_on = 'gone', marked_at = 20.0, refused_at = 30.0, refused_why = 'err',
                       replied_at = 40.0, reply_error = 'late-err'
                   WHERE id = ?""",
                (mc["id"],),
            )
            block_x15["on"] = True
            with pytest.raises(StateRefused) as exc:
                messages.resolve_not_known(tx, id=mc["id"], action="resend", caller="ses_sender", env={}, now=200.0)
            assert exc.value.code == "generation_held_to_subscription_room"
            assert tx.execute("SELECT state FROM messages WHERE id = ?", (mc["id"],)).fetchone()["state"] == "not known"

            block_x15["on"] = False
            res_cc = messages.resolve_not_known(tx, id=mc["id"], action="resend", caller="ses_sender", env={}, now=210.0)
            assert res_cc == {"id": mc["id"], "action": "resend", "state": "waiting", "returned_why": None}
            assert len(x15_calls) == 2 and x15_calls[-1]["session"]["engine"] == "claude"
            crow = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (mc["id"],)).fetchone())
            assert crow["state"] == "waiting"
            assert crow["claims"] == 3  # preserved!
            for cleared_col in (
                "passed_to", "native_id", "generation", "claim_pid", "claim_start", "claim_boot",
                "rang_on", "marked_at", "refused_at", "refused_why", "replied_at", "reply_error",
            ):
                assert crow[cleared_col] is None, f"{cleared_col} was not cleared on resend"

            # 3. Neon core hold: generation == session.generation refuses generation_held_neon_not_known;
            # once generation advances (generation 1 < current 2), resend succeeds & clears replied_at/reply_error (A1).
            mn, _ = messages.insert_message(tx, key="nk-agy-1", kind="steer", sender="ses_sender", to="agy_t1", body="n", delivery="steer")
            tx.execute(
                """UPDATE messages
                   SET state = 'not known', passed_to = 'agy_t1', native_id = 'rpc-7', generation = 2,
                       claims = 2, replied_at = 55.0, reply_error = 'late-neon-reply'
                   WHERE id = ?""",
                (mn["id"],),
            )
            with pytest.raises(StateRefused) as exc:
                messages.resolve_not_known(tx, id=mn["id"], action="drop", caller="ses_sender", env={})
            assert exc.value.code == "generation_held_neon_not_known"

            # Advance agy_t1 to generation 3 -> Neon hold releases -> resend succeeds and clears replied_at & reply_error.
            tx.execute("UPDATE sessions SET generation = 3 WHERE id = 'agy_t1'")
            res_agy = messages.resolve_not_known(tx, id=mn["id"], action="resend", caller="ses_mgr", env={}, now=220.0)
            assert res_agy == {"id": mn["id"], "action": "resend", "state": "waiting", "returned_why": None}
            nrow = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (mn["id"],)).fetchone())
            assert nrow["claims"] == 2
            assert nrow["replied_at"] is None and nrow["reply_error"] is None and nrow["passed_to"] is None

            # 4. Drop action sets state='returned', returned_why='dropped'; sealed-program resend writes returned('sealed').
            programs.birth(tx, id="[ap:P10035]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            ms, _ = messages.insert_message(tx, key="nk-sealed", kind="steer", sender="ses_sender", to="program:[ap:P10035]", body="s", delivery="steer")
            programs.seal(tx, id="[ap:P10035]", caller="ses_mgr", env={}, now=110.0)
            tx.execute("UPDATE messages SET state = 'not known', returned_why = NULL WHERE id = ?", (ms["id"],))
            res_sealed = messages.resolve_not_known(tx, id=ms["id"], action="resend", caller="ses_sender", env={}, now=230.0)
            assert res_sealed == {"id": ms["id"], "action": "resend", "state": "returned", "returned_why": "sealed"}

            md, _ = messages.insert_message(tx, key="nk-drop", kind="steer", sender="ses_sender", to="ses_rando", body="d", delivery="steer")
            tx.execute("UPDATE messages SET state = 'not known' WHERE id = ?", (md["id"],))
            res_drop = messages.resolve_not_known(tx, id=md["id"], action="drop", caller="ses_sender", env={})
            assert res_drop == {"id": md["id"], "action": "drop", "state": "returned", "returned_why": "dropped"}
    finally:
        store.close()


def test_resolve_not_known_claude_refuses_required_piece_missing_f1_when_undeclared_or_unbound(tmp_path, monkeypatch):
    mod_name = "_test_2c_w_x15_missing"
    _reg_mod(monkeypatch, mod_name, {"make_f1_x1_only": lambda ctx: {"X1": lambda tx, **kw: None}})

    empty_cfg = _write_ownership_toml(tmp_path, name="x15_empty.toml")
    x1_only_cfg = _write_ownership_toml(
        tmp_path,
        name="x15_x1only.toml",
        fillers_toml=f'[[extension_fillers]]\npiece = "F1"\nfactory = "{mod_name}:make_f1_x1_only"\ninterfaces = ["X1"]\n',
    )
    broken_cfg = _write_ownership_toml(
        tmp_path,
        name="x15_broken.toml",
        fillers_toml='[[extension_fillers]]\npiece = "F1"\nfactory = "nonexistent_f1_pkg:build"\ninterfaces = ["X15"]\n',
    )

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_sender", role="worker")
            _seed_session(tx, "cc_t1", engine="claude", role="worker", generation=1)
            mc, _ = messages.insert_message(tx, key="nk-cc-nof1", kind="steer", sender="ses_sender", to="cc_t1", body="cc", delivery="steer")
            tx.execute("UPDATE messages SET state = 'not known', passed_to = 'cc_t1', generation = 1 WHERE id = ?", (mc["id"],))

            for cfg in (empty_cfg, x1_only_cfg, broken_cfg):
                monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
                for action in ("drop", "resend"):
                    with pytest.raises(StateRefused) as exc:
                        messages.resolve_not_known(tx, id=mc["id"], action=action, caller="ses_sender", env={})
                    assert exc.value.code == "required_piece_missing:F1"
                    assert tx.execute("SELECT state FROM messages WHERE id = ?", (mc["id"],)).fetchone()["state"] == "not known"
    finally:
        store.close()


def test_program_pointers_and_notes_ap_cas(tmp_path, monkeypatch):
    cfg = _write_ownership_toml(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write(seal_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(
                tx, id="[ap:P10037]", kind="full", started_by="ses_mgr", excluded_families=[],
                skyview="[ap:SKY001]", brief="[ap:BRF001]", env={}, now=100.0,
            )
            _seed_session(tx, "ses_lead", role="conductor", program="[ap:P10037]", seat="program:[ap:P10037]", seat_number=1, holds_seat=1)

            # declare_notes_ap CAS WHERE notes_ap IS NULL: succeeds once, second call returns False.
            assert programs.declare_notes_ap(tx, id="[ap:P10037]", notes_ap="[ap:NOT001]", caller="ses_lead", env={}) is True
            assert programs.declare_notes_ap(tx, id="[ap:P10037]", notes_ap="[ap:NOT002]", caller="ses_mgr", env={}) is False
            assert tx.execute("SELECT notes_ap FROM programs WHERE id = '[ap:P10037]'").fetchone()["notes_ap"] == "[ap:NOT001]"

            # set_pointers preserves omitted args via _UNSET sentinel, updates supplied ones, and clears explicit None.
            p1 = programs.set_pointers(tx, id="[ap:P10037]", project_map="[ap:MAP001]", caller="ses_lead", env={})
            assert p1 == {"skyview": "[ap:SKY001]", "brief": "[ap:BRF001]", "project_map": "[ap:MAP001]"}
            p2 = programs.set_pointers(tx, id="[ap:P10037]", brief=None, caller="ses_mgr", env={})
            assert p2 == {"skyview": "[ap:SKY001]", "brief": None, "project_map": "[ap:MAP001]"}

            # set_pause sole precondition is row existence (works even when sealed!), accepts session or attested app.
            programs.seal(tx, id="[ap:P10037]", caller="ses_mgr", env={}, now=110.0)
            _setup_cgroup(tmp_path, monkeypatch, "oc-manager-app")
            paused = programs.set_pause(
                tx, id="[ap:P10037]", paused_until="forever", pause_why="Dan away", pause_ref="[ap:REF001]",
                attested_actor=True, env={},
            )
            assert paused == {"id": "[ap:P10037]", "paused_until": "forever"}
            cleared = programs.set_pause(tx, id="[ap:P10037]", paused_until=None, caller="ses_mgr", env={})
            assert cleared == {"id": "[ap:P10037]", "paused_until": None}
    finally:
        store.close()


def test_opencode_two_tx_model_switch_clears_before_and_writes_on_2xx_without_witness():
    store = _open_store()
    try:
        with store.write(close_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10038]", kind="full", started_by="ses_mgr", excluded_families=["rule:no_chinese"], env={}, now=100.0)
            _seed_session(
                tx, "ses_oc", engine="opencode", role="worker", program="[ap:P10038]",
                requested_model="openai/gpt-6-sol", requested_ladder="safe_ladder",
            )
            _seed_session(tx, "cc_s1", engine="claude", role="worker")

            # Non-OpenCode refuses invalid_argument.
            with pytest.raises(StateRefused) as exc:
                sessions.begin_opencode_model_switch(tx, session="cc_s1", requested_model="openai/gpt-6-sol", catalog=_CATALOG)
            assert exc.value.code == "invalid_argument"

            # Excluded model fails X11 in Tx1 BEFORE clearing requested_model!
            with pytest.raises(StateRefused) as exc:
                sessions.begin_opencode_model_switch(tx, session="ses_oc", requested_model="deepseek/deepseek-4.1", catalog=_CATALOG)
            assert exc.value.code == "not_proved"
            assert tx.execute("SELECT requested_model FROM sessions WHERE id = 'ses_oc'").fetchone()["requested_model"] == "openai/gpt-6-sol"

            # Tx1 clears requested_* to NULL on valid X11 admission.
            r1 = sessions.begin_opencode_model_switch(tx, session="ses_oc", requested_model="google/gemini-4-neon", catalog=_CATALOG)
            assert r1 == {"cleared": True}
            mid_row = tx.execute("SELECT requested_model, requested_ladder, requested_rung FROM sessions WHERE id = 'ses_oc'").fetchone()
            assert mid_row["requested_model"] is None and mid_row["requested_ladder"] is None and mid_row["requested_rung"] is None

            # Failed HTTP (succeeded=False) leaves requested_* NULL.
            r2_fail = sessions.complete_opencode_model_switch(
                tx, session="ses_oc", succeeded=False, requested_model="google/gemini-4-neon"
            )
            assert r2_fail == {"updated": False}
            assert tx.execute("SELECT requested_model FROM sessions WHERE id = 'ses_oc'").fetchone()["requested_model"] is None

            # 2xx HTTP (succeeded=True) writes requested_* cleanly.
            r2_ok = sessions.complete_opencode_model_switch(
                tx, session="ses_oc", succeeded=True, requested_model="google/gemini-4-neon", requested_ladder="safe_ladder", requested_rung="r1"
            )
            assert r2_ok == {"updated": True}
            done_row = tx.execute("SELECT requested_model, requested_ladder, requested_rung FROM sessions WHERE id = 'ses_oc'").fetchone()
            assert done_row["requested_model"] == "google/gemini-4-neon"
            assert done_row["requested_ladder"] == "safe_ladder"
            assert done_row["requested_rung"] == "r1"

            # Locked §1.1: a stopped resumable session is not a closed refusal.
            sessions.mark_stopped(tx, session="ses_oc", cause="act", by="ses_mgr", env={}, now=200.0)
            sessions.begin_opencode_model_switch(tx, session="ses_oc", requested_model="openai/gpt-6-sol", catalog=_CATALOG)
            assert sessions.complete_opencode_model_switch(
                tx, session="ses_oc", succeeded=True, requested_model="openai/gpt-6-sol"
            ) == {"updated": True}
    finally:
        store.close()


def test_x11_per_engine_proofs_and_neon_immutable_setup_receipt():
    store = _open_store()
    try:
        # 1. Pure x11_prove_claim across all 3 engines.
        assert sessions.x11_prove_claim(
            ["rule:no_chinese"], engine="claude", model="anthropic/claude-opus-4-6",
            requested_model="anthropic/claude-opus-4-6", catalog=_CATALOG,
        )["proved"] is True
        assert sessions.x11_prove_claim(
            ["rule:no_chinese"], engine="claude", model=None,
            requested_model="anthropic/claude-opus-4-6", catalog=_CATALOG,
        )["code"] == "not_proved"

        assert sessions.x11_prove_claim(
            ["rule:no_chinese"], engine="antigravity", model="google/gemini-4-neon",
            requested_model="google/gemini-4-neon", catalog=_CATALOG,
        )["proved"] is True
        assert sessions.x11_prove_claim(
            ["rule:no_chinese"], engine="antigravity", model="openai/gpt-6-sol",
            requested_model="google/gemini-4-neon", catalog=_CATALOG,
        )["code"] == "not_proved"
        assert sessions.x11_prove_claim(
            ["rule:no_chinese"], engine="antigravity", model="google/gemini-4-neon",
            requested_model=None, requested_ladder="safe_ladder", catalog=_CATALOG,
        )["code"] == "not_proved"
        assert sessions.x11_prove_claim(
            ["rule:no_chinese"], engine="antigravity", model="google/gemini-4-neon",
            requested_model="google/gemini-4-neon", requested_ladder="safe_ladder", catalog=_CATALOG,
        )["proved"] is True
        assert sessions.x11_prove_claim(
            ["rule:no_chinese"], engine="opencode", model=None,
            requested_model="openai/gpt-6-sol", catalog=_CATALOG,
        )["proved"] is True
        assert sessions.x11_prove_claim(
            None, engine="opencode", model=None, requested_model="openai/gpt-6-sol", catalog=_CATALOG,
        )["code"] == "not_recorded"

        # 2. Neon immutable setup receipt + Claude clear_model + OpenCode confirm_model guard + protected seating CAS.
        with store.write(seat_write_modules()) as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:P10039]", kind="full", started_by="ses_mgr", excluded_families=["rule:no_chinese"], env={}, now=100.0)
            _seed_session(tx, "cc_p", engine="claude", role="conductor", program="[ap:P10039]", requested_model="anthropic/claude-opus-4-6")
            _seed_session(tx, "agy_p", engine="antigravity", role="conductor", program="[ap:P10039]", requested_model="google/gemini-4-neon")
            _seed_session(tx, "oc_p", engine="opencode", role="conductor", program="[ap:P10039]", requested_model="openai/gpt-6-sol")

            # confirm_model writes once on Claude & Neon, refuses/no-ops on OpenCode.
            assert sessions.confirm_model(tx, session="cc_p", generation=1, model="anthropic/claude-opus-4-6") is True
            assert sessions.confirm_model(tx, session="cc_p", generation=1, model="anthropic/claude-other") is False
            # A Claude model in any non-canonical form is refused outright (adoption reads it via native_model_arg).
            for bad in ("openai/gpt-6-sol", "claude-opus-5-5", "anthropic/claude-opus-5-5#high", "anthropic/claude-opus-5-5[1m]"):
                with pytest.raises(StateRefused) as bad_exc:
                    sessions.confirm_model(tx, session="cc_p", generation=1, model=bad)
                assert bad_exc.value.code == "invalid_argument"
            assert sessions.confirm_model(tx, session="agy_p", generation=1, model="google/gemini-4-neon") is True
            assert sessions.confirm_model(tx, session="oc_p", generation=1, model="openai/gpt-6-sol") is False

            # clear_model clears Claude ONLY; Neon setup receipt is immutable (returns False, keeps model).
            assert sessions.clear_model(tx, session="agy_p", generation=1) is False
            assert tx.execute("SELECT model FROM sessions WHERE id = 'agy_p'").fetchone()["model"] == "google/gemini-4-neon"
            assert sessions.clear_model(tx, session="cc_p", generation=1) is True
            assert tx.execute("SELECT model FROM sessions WHERE id = 'cc_p'").fetchone()["model"] is None

            # Protected seating rejects Claude once model was cleared (step 3->4 drift).
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:P10039]", session="cc_p", expect_holder=None,
                    first_input=_first_input("fi-cc-drift"), caller="ses_mgr", birth_program="[ap:P10039]",
                    protected_proof={"generation": 1, "model": "anthropic/claude-opus-4-6", "route_supported": True},
                    catalog=_CATALOG, env={},
                )
            assert exc.value.code == "not_proved"

            # Re-confirm Claude model -> protected seating succeeds; then Neon and OpenCode protected seatings succeed too!
            assert sessions.confirm_model(tx, session="cc_p", generation=1, model="anthropic/claude-opus-4-6") is True
            sessions.seat(
                tx, seat="program:[ap:P10039]", session="cc_p", expect_holder=None,
                first_input=_first_input("fi-cc-ok"), caller="ses_mgr", birth_program="[ap:P10039]",
                protected_proof={"generation": 1, "model": "anthropic/claude-opus-4-6", "route_supported": True},
                catalog=_CATALOG, env={}, now=110.0,
            )
            # Missing proof_facts (exclusions turned non-empty between steps 3 and 4) refuses not_proved.
            with pytest.raises(StateRefused) as exc:
                sessions.seat(
                    tx, seat="program:[ap:P10039]", session="agy_p", expect_holder="cc_p",
                    first_input=_first_input("fi-agy-noproof"), caller="ses_mgr",
                    protected_proof=None, catalog=_CATALOG, env={},
                )
            assert exc.value.code == "not_proved"

            sessions.seat(
                tx, seat="program:[ap:P10039]", session="agy_p", expect_holder="cc_p",
                first_input=_first_input("fi-agy-ok"), caller="ses_mgr",
                protected_proof={"generation": 1, "model": "google/gemini-4-neon"},
                catalog=_CATALOG, env={}, now=111.0,
            )
            sessions.seat(
                tx, seat="program:[ap:P10039]", session="oc_p", expect_holder="agy_p",
                first_input=_first_input("fi-oc-ok"), caller="ses_mgr",
                protected_proof={"requested_model": "openai/gpt-6-sol"},
                catalog=_CATALOG, env={}, now=112.0,
            )
    finally:
        store.close()


def test_host_output_commit_two_case_fence_and_post_drain_run_scope_clear(tmp_path, monkeypatch):
    """Proves Veto boot_id note, R32-1 two-case fence, coupled Neon reply + error notice, D-576 Note 2 clear_run_scope_after_drain, next_generation, and wait_for_no_passing."""
    mod_name = "_test_2c_w_host_commit"
    x13_calls: list[dict[str, Any]] = []
    _reg_mod(monkeypatch, mod_name, {"make_f5": lambda ctx: {"X13": lambda tx, **kw: x13_calls.append(kw)}})
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X13"]\n',
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store(tmp_path / "engine.sqlite3")
    try:
        with store.write(resume_write_modules()) as tx:
            _seed_session(tx, "ses_sender", role="worker")
            _seed_session(tx, "agy_h1", engine="antigravity", role="worker", boot_id="boot-A")
            _seed_session(tx, "agy_h2", engine="antigravity", role="worker", boot_id="boot-A")

            # 1. record_process NEVER writes boot_id; atomically sets pid/pid_start/spool/read_offset=0/run_scope.
            assert "boot_id" not in inspect.signature(sessions.record_process).parameters
            rp = sessions.record_process(
                tx, session="agy_h1", generation=1, pid=5001, pid_start=900,
                spool="/tmp/spool-g1.jsonl", engine_session_id="eng-1", run_scope="scope-g1",
            )
            assert rp == {"updated": True, "stop_requested": False}
            h1 = dict(tx.execute("SELECT * FROM sessions WHERE id = 'agy_h1'").fetchone())
            assert h1["boot_id"] == "boot-A" and h1["spool"] == "/tmp/spool-g1.jsonl" and h1["read_offset"] == 0
            assert h1["run_scope"] == "scope-g1" and h1["engine_session_id"] == "eng-1"

            # Seed identical JSON-RPC native_id='rpc-1' on BOTH agy_h1 and agy_h2 to prove AND passed_to = ? scoping!
            m1, _ = messages.insert_message(tx, key="hc-m1", kind="steer", sender="ses_sender", to="agy_h1", body="p1", delivery="steer")
            m2, _ = messages.insert_message(tx, key="hc-m2", kind="steer", sender="ses_sender", to="agy_h2", body="p2", delivery="steer")
            _mark_passed(tx, m1["id"], passed_to="agy_h1", passed_seq=1, generation=1, native_id="rpc-1")
            _mark_passed(tx, m2["id"], passed_to="agy_h2", passed_seq=1, generation=1, native_id="rpc-1")

            # 2. R32-1 Case (a) active generation 1 output commit updates read_offset, context, coupled Neon reply + error notice + X13, leaving agy_h2 untouched!
            ro_a = sessions.record_output(
                tx,
                session="agy_h1",
                spool_generation=1,
                spool_path="/tmp/spool-g1.jsonl",
                read_offset=128,
                context_tokens=1000,
                context_window=200000,
                context_at=300.0,
                neon_replies=[("rpc-1", 301.0, "quota_exceeded")],
                now=302.0,
            )
            assert ro_a == {"updated": True, "neon_replies_updated": 1, "owes_work": True, "ready_stops": []}
            assert tx.execute("SELECT replied_at, reply_error FROM messages WHERE id = ?", (m1["id"],)).fetchone()["reply_error"] == "quota_exceeded"
            assert tx.execute("SELECT replied_at, reply_error FROM messages WHERE id = ?", (m2["id"],)).fetchone()["reply_error"] is None
            err_notice = tx.execute("SELECT * FROM messages WHERE key = ?", (f"neon-reply-error:{m1['id']}:role:primary",)).fetchone()
            assert err_notice is not None and err_notice["sender"] == "claude-host" and err_notice["to"] == "role:primary"
            assert len(x13_calls) == 1 and x13_calls[0]["generation"] == 1

            # 3. Live replacement next_generation(1 -> 2): preserves g-1 spool, read_offset=128, AND g-1 run_scope='scope-g1'!
            sessions.confirm_model(tx, session="agy_h1", generation=1, model="google/gemini-4-neon")
            # Without drained_generation / boot change / live_replacement -> refuses generation_end_not_known.
            with pytest.raises(StateRefused) as exc:
                sessions.next_generation(tx, session="agy_h1", expected_generation=1, boot_id="boot-A", binding_sha256=_sha256("b2"))
            assert exc.value.code == "generation_end_not_known"

            ng = sessions.next_generation(
                tx, session="agy_h1", expected_generation=1, boot_id="boot-A",
                binding_sha256=_sha256("b2"), live_replacement=True, now=310.0,
            )
            assert ng["generation"] == 2
            assert len(ng["carries"]) == 1 and ng["carries"][0]["key"] == f"carry:{m1['id']}"
            h1_g2 = dict(tx.execute("SELECT * FROM sessions WHERE id = 'agy_h1'").fetchone())
            assert h1_g2["generation"] == 2 and h1_g2["pid"] is None
            assert h1_g2["requested_model"] == "google/gemini-4-neon"  # M3 default from sessions.model!
            assert h1_g2["model"] is None
            assert h1_g2["spool"] == "/tmp/spool-g1.jsonl" and h1_g2["read_offset"] == 128
            assert h1_g2["run_scope"] == "scope-g1"  # preserved for g-1 drain!

            # 4. R32-1 Case (b) pre-spawn drain of replaced g-1 (generation=2, pid IS NULL, spool=g1) succeeds!
            ro_b = sessions.record_output(
                tx, session="agy_h1", spool_generation=1, spool_path="/tmp/spool-g1.jsonl", read_offset=256, now=315.0,
            )
            assert ro_b["updated"] is True
            assert tx.execute("SELECT read_offset FROM sessions WHERE id = 'agy_h1'").fetchone()["read_offset"] == 256

            # 5. record_drained(g=1) commits -> late g-1 callback now matches 0 rows (writes nothing, calls no X13)!
            assert sessions.record_drained(tx, session="agy_h1", generation=1) is True
            assert sessions.record_drained(tx, session="agy_h1", generation=1) is False
            x13_before = len(x13_calls)
            ro_late = sessions.record_output(
                tx, session="agy_h1", spool_generation=1, spool_path="/tmp/spool-g1.jsonl", read_offset=512,
                neon_replies=[("rpc-1", 999.0, "late-should-not-write")], now=320.0,
            )
            assert ro_late == {"updated": False, "neon_replies_updated": 0, "ready_stops": []}
            assert len(x13_calls) == x13_before
            assert tx.execute("SELECT read_offset FROM sessions WHERE id = 'agy_h1'").fetchone()["read_offset"] == 256
            assert tx.execute("SELECT reply_error FROM messages WHERE id = ?", (m1["id"],)).fetchone()["reply_error"] == "quota_exceeded"

            # 6. D-576 Note 2: clear_run_scope_after_drain clears run_scope when unclosed, and refuses (False) if close_requested_at IS NOT NULL!
            assert sessions.clear_run_scope_after_drain(tx, session="agy_h1", generation=2) is True
            assert tx.execute("SELECT run_scope FROM sessions WHERE id = 'agy_h1'").fetchone()["run_scope"] is None

            # Now test closed-session guard on clear_run_scope_after_drain using agy_h2:
            sessions.record_process(tx, session="agy_h2", generation=1, pid=5002, pid_start=901, spool="/tmp/h2-g1", run_scope="scope-h2")
            sessions.confirm_model(tx, session="agy_h2", generation=1, model="google/gemini-4-neon")
            sessions.next_generation(tx, session="agy_h2", expected_generation=1, boot_id="boot-A", binding_sha256=_sha256("h2b"), live_replacement=True)
            sessions.record_drained(tx, session="agy_h2", generation=1)
            tx.execute("UPDATE sessions SET live_state = 'stopped', stop_act_generation = generation WHERE id = 'agy_h2'")
            assert sessions.clear_run_scope_after_drain(tx, session="agy_h2", generation=2) is True
            assert tx.execute("SELECT run_scope FROM sessions WHERE id = 'agy_h2'").fetchone()["run_scope"] is None

            # 7. Spawning g=2 via record_process atomically switches spool and resets read_offset=0; transcript_path & declare_socket CAS.
            rp2 = sessions.record_process(
                tx, session="agy_h1", generation=2, pid=6002, pid_start=950, spool="/tmp/spool-g2.jsonl", run_scope="scope-g2",
            )
            assert rp2 == {"updated": True, "stop_requested": False}
            h1_spawn2 = tx.execute("SELECT spool, read_offset, run_scope FROM sessions WHERE id = 'agy_h1'").fetchone()
            assert h1_spawn2["spool"] == "/tmp/spool-g2.jsonl" and h1_spawn2["read_offset"] == 0 and h1_spawn2["run_scope"] == "scope-g2"

            assert sessions.record_transcript_path(tx, session="agy_h1", generation=2, transcript_path="/tmp/t.jsonl") is True
            assert sessions.record_transcript_path(tx, session="agy_h1", generation=2, transcript_path="/tmp/t.jsonl") is True
            assert sessions.record_transcript_path(tx, session="agy_h1", generation=2, transcript_path="/tmp/other.jsonl") is False

            assert sessions.declare_socket(
                tx, session="agy_h1", socket="[ap:SOC001]", caller="agy_h1",
                env={"AGY_CONTEXT_GENERATION": "2", "AGY_CONTEXT_BINDING": "b2"},
            ) is True
            assert sessions.declare_socket(
                tx, session="agy_h1", socket="[ap:SOC002]", caller="agy_h1",
                env={"AGY_CONTEXT_GENERATION": "2", "AGY_CONTEXT_BINDING": "b2"},
            ) is False

            # 8. Unobserved-end kernel boot_id proof on carried row (null boot_id -> cutover.boot_id) + M3 model_not_known refusal.
            tx.execute("INSERT INTO cutover (id, boot_id, recorded_at) VALUES (1, 'boot-old', 50.0)")
            _seed_session(tx, "agy_carried", engine="antigravity", role="worker", boot_id=None, model=None)
            tx.execute("UPDATE sessions SET boot_id = NULL WHERE id = 'agy_carried'")
            with pytest.raises(StateRefused) as exc:
                sessions.next_generation(tx, session="agy_carried", expected_generation=1, boot_id="boot-new", binding_sha256=_sha256("c2"))
            assert exc.value.code == "model_not_known"

            ng_carried = sessions.next_generation(
                tx, session="agy_carried", expected_generation=1, boot_id="boot-new",
                binding_sha256=_sha256("c2"), requested_model="google/gemini-4-neon",
            )
            assert ng_carried["generation"] == 2

            # Seed passing message to exercise wait_for_no_passing.
            m_wait, _ = messages.insert_message(tx, key="wfp-1", kind="steer", sender="ses_sender", to="agy_h1", body="w", delivery="steer")
            tx.execute("UPDATE messages SET state = 'passing', passed_to = 'agy_h1' WHERE id = ?", (m_wait["id"],))
            wfp_id = m_wait["id"]

        def _clear_passing() -> None:
            time.sleep(0.05)
            with store.write("state") as wtx:
                wtx.execute("UPDATE messages SET state = 'passed', passed_seq = 99 WHERE id = ?", (wfp_id,))

        t = threading.Thread(target=_clear_passing, daemon=True)
        t.start()
        sessions.wait_for_no_passing(store, session="agy_h1", poll_interval=0.01)
        t.join(timeout=5.0)
        assert store.read("SELECT state FROM messages WHERE id = ?", (wfp_id,))[0]["state"] == "passed"
    finally:
        store.close()


def test_record_output_closed_passed_error_suppressed_while_progress_advances(tmp_path, monkeypatch):
    """Item 2: closed-session error reply leaves passed rows clean & emits no notice while advancing spool/context and X13."""
    mod_name = "_test_item2_closed_passed_x13"
    x13_calls: list[dict[str, Any]] = []
    _reg_mod(monkeypatch, mod_name, {"make_f5": lambda ctx: {"X13": lambda tx, **kw: x13_calls.append(kw)}})
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X13"]\n',
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store(tmp_path / "engine.sqlite3")
    try:
        with store.write(resume_write_modules()) as tx:
            _seed_session(tx, "ses_sender", role="worker")
            _seed_session(tx, "ses_ring", role="conductor")
            _seed_session(tx, "agy_cp", engine="antigravity", role="worker", boot_id="boot-A", binding_secret="bind-cp")
            _seed_session(tx, "agy_other", engine="antigravity", role="worker", boot_id="boot-A")
            _seed_session(tx, "agy_pre", engine="antigravity", role="worker", boot_id="boot-A")

            sessions.record_process(
                tx, session="agy_cp", generation=1, pid=5101, pid_start=901,
                spool="/tmp/s-cp-g1.jsonl", engine_session_id="eng-cp", run_scope="scope-cp-1",
            )
            sessions.record_process(
                tx, session="agy_other", generation=1, pid=5102, pid_start=902,
                spool="/tmp/s-other-g1.jsonl", engine_session_id="eng-other", run_scope="scope-other-1",
            )

            m_prior_err, _ = messages.insert_message(
                tx, key="cp-prior", kind="steer", sender="ses_sender", to="agy_cp", body="prior", delivery="steer",
            )
            _mark_passed(tx, m_prior_err["id"], passed_to="agy_cp", passed_seq=1, generation=1, native_id="rpc-prior")
            tx.execute(
                "UPDATE messages SET replied_at = ?, reply_error = ? WHERE id = ?",
                (150.0, "earlier_real_error", m_prior_err["id"]),
            )

            m_passed, _ = messages.insert_message(
                tx, key="cp-passed", kind="steer", sender="ses_sender", to="agy_cp", body="work", delivery="steer",
            )
            _mark_passed(tx, m_passed["id"], passed_to="agy_cp", passed_seq=2, generation=1, native_id="rpc-cp")
            # Arm a waiting covered ring on m_passed to prove closed error suppression notifies neither ring nor sender.
            messages.insert_message(
                tx,
                key="cp-ring",
                kind="ring",
                sender="ses_ring",
                to="ses_ring",
                body="watch",
                delivery="steer",
                wake=f"covered:{m_passed['id']}",
            )

            # Generation-fence and passed_to-fence controls (non-passed rows matching native_id in another gen / session).
            m_gen2, _ = messages.insert_message(
                tx, key="cp-gen2", kind="steer", sender="ses_sender", to="agy_cp", body="g2", delivery="steer",
            )
            tx.execute(
                "UPDATE messages SET state = 'not known', passed_to = 'agy_cp', generation = 2, native_id = 'rpc-cp' WHERE id = ?",
                (m_gen2["id"],),
            )
            m_other, _ = messages.insert_message(
                tx, key="cp-other", kind="steer", sender="ses_sender", to="agy_other", body="other", delivery="steer",
            )
            tx.execute(
                "UPDATE messages SET state = 'passing', passed_to = 'agy_other', generation = 1, native_id = 'rpc-cp' WHERE id = ?",
                (m_other["id"],),
            )

        # [ap:8A9S5O] rev 14, "Park and unpark" and "Idle, everyday, crashes":
        # real sessions.stop(..., close=True) commits an everyday park, and record_output fences any park.
        stop_res = sessions.stop(
            store,
            caller="agy_cp",
            kind="done",
            covers=m_passed["id"],
            close=True,
            env={"AGY_CONTEXT_GENERATION": "1", "AGY_CONTEXT_BINDING": "bind-cp"},
            now=290.0,
        )
        assert stop_res["changed"] is True
        assert stop_res["closes"] == [("agy_cp", 1)]

        late_replies = [
            ("rpc-cp", 301.0, '{"code":-32603,"message":"The Antigravity process exited unexpectedly"}'),
            ("rpc-prior", 302.0, "late_close_error_must_not_overwrite"),
        ]
        with store.write(resume_write_modules()) as tx:
            ro = sessions.record_output(
                tx,
                session="agy_cp",
                spool_generation=1,
                spool_path="/tmp/s-cp-g1.jsonl",
                read_offset=256,
                context_tokens=4200,
                context_window=200000,
                context_at=300.0,
                neon_replies=late_replies,
                now=303.0,
            )
            receipt = Room.over(store).stop_receipt(stop_res["stop_receipts"][0]["stop_id"], tx=tx)["data"]
            assert receipt["completion"] == {
                "state": "ended", "replies": {
                    "rpc-cp": {"at": 301.0, "error": late_replies[0][2]},
                },
            }
            assert ro == {
                "updated": True, "neon_replies_updated": 0, "owes_work": False, "ready_stops": [receipt],
            }

            srow = dict(tx.execute("SELECT * FROM sessions WHERE id = 'agy_cp'").fetchone())
            assert srow["close_requested_at"] is None
            assert srow["live_state"] == "stopped" and sessions.ended_by_act(srow)
            assert srow["read_offset"] == 256
            assert srow["context_tokens"] == 4200
            assert srow["context_window"] == 200000
            assert srow["context_at"] == 300.0

            row_passed = tx.execute("SELECT state, replied_at, reply_error FROM messages WHERE id = ?", (m_passed["id"],)).fetchone()
            assert row_passed["state"] == "passed"
            assert row_passed["replied_at"] is None
            assert row_passed["reply_error"] is None

            # Earlier genuine error recorded before close must remain intact (neither erased nor overwritten).
            row_prior = tx.execute("SELECT replied_at, reply_error FROM messages WHERE id = ?", (m_prior_err["id"],)).fetchone()
            assert row_prior["replied_at"] == 150.0
            assert row_prior["reply_error"] == "earlier_real_error"

            # Generation and passed_to fences remain intact.
            row_gen2 = tx.execute("SELECT replied_at, reply_error FROM messages WHERE id = ?", (m_gen2["id"],)).fetchone()
            assert row_gen2["replied_at"] is None and row_gen2["reply_error"] is None
            row_other = tx.execute("SELECT replied_at, reply_error FROM messages WHERE id = ?", (m_other["id"],)).fetchone()
            assert row_other["replied_at"] is None and row_other["reply_error"] is None

            # Zero neon-reply-error: notices emitted to any target.
            err_notices = tx.execute("SELECT key, \"to\" FROM messages WHERE key LIKE 'neon-reply-error:%'").fetchall()
            assert err_notices == []

            # X13 receives exact preserved inputs.
            assert len(x13_calls) == 1
            assert x13_calls[0]["session"] == "agy_cp"
            assert x13_calls[0]["role"] == "worker"
            assert x13_calls[0]["generation"] == 1
            assert x13_calls[0]["read_offset"] == 256
            assert x13_calls[0]["context_tokens"] == 4200
            assert x13_calls[0]["context_window"] == 200000
            assert x13_calls[0]["context_at"] == 300.0
            assert x13_calls[0]["neon_replies"] == tuple(late_replies)
            assert x13_calls[0]["owes_work"] is False

            # Wrong spool_path and post-drain stale callback controls still write nothing and skip X13.
            ro_wrong_spool = sessions.record_output(
                tx, session="agy_cp", spool_generation=1, spool_path="/tmp/wrong.jsonl",
                read_offset=512, neon_replies=[("rpc-cp", 304.0, "stale")], now=305.0,
            )
            assert ro_wrong_spool == {"updated": False, "neon_replies_updated": 0, "ready_stops": []}
            assert len(x13_calls) == 1

            assert sessions.record_drained(tx, session="agy_cp", generation=1) is True
            ro_post_drain = sessions.record_output(
                tx, session="agy_cp", spool_generation=1, spool_path="/tmp/s-cp-g1.jsonl",
                read_offset=640, neon_replies=[("rpc-cp", 306.0, "stale")], now=307.0,
            )
            assert ro_post_drain == {"updated": False, "neon_replies_updated": 0, "ready_stops": []}
            assert tx.execute("SELECT read_offset FROM sessions WHERE id = 'agy_cp'").fetchone()["read_offset"] == 256
            assert len(x13_calls) == 1

            # R32-1 Case (b) pre-spawn drain (generation=2, pid=NULL, spool=g1) with close_requested_at IS NOT NULL.
            sessions.record_process(
                tx, session="agy_pre", generation=1, pid=5109, pid_start=909,
                spool="/tmp/s-pre-g1.jsonl", run_scope="scope-pre-1",
            )
            sessions.confirm_model(tx, session="agy_pre", generation=1, model="google/gemini-4-neon")
            m_pre, _ = messages.insert_message(
                tx, key="cp-pre", kind="steer", sender="ses_sender", to="agy_pre", body="pre", delivery="steer",
            )
            _mark_passed(tx, m_pre["id"], passed_to="agy_pre", passed_seq=1, generation=1, native_id="rpc-pre")
            sessions.next_generation(
                tx, session="agy_pre", expected_generation=1, boot_id="boot-A",
                binding_sha256=_sha256("pre-b2"), live_replacement=True, now=310.0,
            )
            sessions._mark_stopped_attested(tx, session="agy_pre", actor="ses_sender", now=315.0)
            ro_pre = sessions.record_output(
                tx, session="agy_pre", spool_generation=1, spool_path="/tmp/s-pre-g1.jsonl",
                read_offset=320, neon_replies=[("rpc-pre", 316.0, "late-pre-drain-err")], now=317.0,
            )
            assert ro_pre["updated"] is True
            assert ro_pre["neon_replies_updated"] == 0
            assert tx.execute("SELECT read_offset FROM sessions WHERE id = 'agy_pre'").fetchone()["read_offset"] == 320
            row_pre = tx.execute("SELECT replied_at, reply_error FROM messages WHERE id = ?", (m_pre["id"],)).fetchone()
            assert row_pre["replied_at"] is None and row_pre["reply_error"] is None
            assert tx.execute("SELECT key FROM messages WHERE key LIKE 'neon-reply-error:%'").fetchall() == []
    finally:
        store.close()


def test_record_output_closed_passing_and_not_known_keep_reply_without_notice_and_settle(tmp_path, monkeypatch):
    """Item 2: closed-session error reply preserves passing (§5.2:36 settlement) & not-known display with zero error notices."""
    from engine.msg.store import Mail

    cfg = _write_ownership_toml(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store(tmp_path / "engine.sqlite3")
    try:
        with store.write(close_write_modules()) as tx:
            _seed_session(tx, "ses_sender", role="worker")
            _seed_session(tx, "agy_settle", engine="antigravity", role="worker", boot_id="boot-A")
            sessions.record_process(
                tx, session="agy_settle", generation=1, pid=5103, pid_start=903,
                spool="/tmp/s-settle-g1.jsonl", run_scope="scope-settle-1",
            )

            m_passing, _ = messages.insert_message(
                tx, key="cs-passing", kind="steer", sender="ses_sender", to="agy_settle", body="p", delivery="steer",
            )
            tx.execute(
                """UPDATE messages
                   SET state = 'passing', passed_to = 'agy_settle', generation = 1, native_id = 'rpc-pass',
                       marked_at = 200.0, claim_pid = 999991, claim_start = 777, claim_boot = 'boot-dead', claims = 1
                   WHERE id = ?""",
                (m_passing["id"],),
            )
            m_nk, _ = messages.insert_message(
                tx, key="cs-nk", kind="steer", sender="ses_sender", to="agy_settle", body="nk", delivery="steer",
            )
            tx.execute(
                """UPDATE messages
                   SET state = 'not known', passed_to = 'agy_settle', generation = 1, native_id = 'rpc-nk'
                   WHERE id = ?""",
                (m_nk["id"],),
            )

            sessions._mark_stopped_attested(tx, session="agy_settle", actor="ses_sender", now=250.0)
            ro = sessions.record_output(
                tx,
                session="agy_settle",
                spool_generation=1,
                spool_path="/tmp/s-settle-g1.jsonl",
                read_offset=384,
                context_tokens=900,
                context_window=200000,
                context_at=259.0,
                neon_replies=[
                    ("rpc-pass", 260.0, "terminated during close"),
                    ("rpc-nk", 261.0, "late not-known error"),
                ],
                now=262.0,
            )
            assert ro["updated"] is True
            assert ro["neon_replies_updated"] == 2
            assert tx.execute("SELECT read_offset FROM sessions WHERE id = 'agy_settle'").fetchone()["read_offset"] == 384

            # record_output preserves reply data without reclassifying states or emitting neon-reply-error: notices.
            row_pass = tx.execute("SELECT state, replied_at, reply_error FROM messages WHERE id = ?", (m_passing["id"],)).fetchone()
            assert row_pass["state"] == "passing"
            assert row_pass["replied_at"] == 260.0
            assert row_pass["reply_error"] == "terminated during close"

            row_nk = tx.execute("SELECT state, replied_at, reply_error FROM messages WHERE id = ?", (m_nk["id"],)).fetchone()
            assert row_nk["state"] == "not known"
            assert row_nk["replied_at"] == 261.0
            assert row_nk["reply_error"] == "late not-known error"

            assert tx.execute("SELECT key FROM messages WHERE key LIKE 'neon-reply-error:%'").fetchall() == []

        # Mail.step remains the settlement owner and settles dead-claimer passing -> passed because replied_at was kept.
        step_res = Mail(store).step(
            now=270.0,
            halt_lock_path=tmp_path / "no-halt.lock",
            read_proc=lambda pid, start, boot: "gone",
            catalog=_CATALOG,
            launch_unit=lambda cmd: types.SimpleNamespace(returncode=0, stdout="", stderr=""),
        )
        assert step_res["errors"] == []
        settled_pass = store.read("SELECT state, passed_seq, replied_at, reply_error FROM messages WHERE id = ?", (m_passing["id"],))[0]
        assert settled_pass["state"] == "passed"
        assert settled_pass["passed_seq"] == 1
        assert settled_pass["replied_at"] == 260.0
        assert settled_pass["reply_error"] == "terminated during close"

        still_nk = store.read("SELECT state, replied_at, reply_error FROM messages WHERE id = ?", (m_nk["id"],))[0]
        assert still_nk["state"] == "not known"
        assert still_nk["replied_at"] == 261.0
        assert still_nk["reply_error"] == "late not-known error"
    finally:
        store.close()


def test_record_output_open_error_and_closed_normal_reply_unchanged(tmp_path, monkeypatch):
    """Item 2 controls: open-session error (even -32603 text) still notifies; closed normal reply still stamps passed."""
    cfg = _write_ownership_toml(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store(tmp_path / "engine.sqlite3")
    try:
        with store.write(close_write_modules()) as tx:
            _seed_session(tx, "ses_sender", role="worker")
            _seed_session(tx, "agy_open", engine="antigravity", role="worker", boot_id="boot-A")
            _seed_session(tx, "agy_closed_ok", engine="antigravity", role="worker", boot_id="boot-A")

            sessions.record_process(
                tx, session="agy_open", generation=1, pid=5104, pid_start=904,
                spool="/tmp/s-open-g1.jsonl", run_scope="scope-open-1",
            )
            sessions.record_process(
                tx, session="agy_closed_ok", generation=1, pid=5105, pid_start=905,
                spool="/tmp/s-closed-ok-g1.jsonl", run_scope="scope-closed-ok-1",
            )

            m_open, _ = messages.insert_message(
                tx, key="ctrl-open", kind="steer", sender="ses_sender", to="agy_open", body="o", delivery="steer",
            )
            _mark_passed(tx, m_open["id"], passed_to="agy_open", passed_seq=1, generation=1, native_id="rpc-open")

            # Open session (close_requested_at IS NULL): genuine error with -32603 prose MUST still record & notify.
            err_payload = '{"code":-32603,"message":"The Antigravity process exited unexpectedly"}'
            ro_open = sessions.record_output(
                tx,
                session="agy_open",
                spool_generation=1,
                spool_path="/tmp/s-open-g1.jsonl",
                read_offset=128,
                neon_replies=[("rpc-open", 301.0, err_payload)],
                now=302.0,
            )
            assert ro_open == {"updated": True, "neon_replies_updated": 1, "owes_work": True, "ready_stops": []}
            row_open = tx.execute("SELECT replied_at, reply_error FROM messages WHERE id = ?", (m_open["id"],)).fetchone()
            assert row_open["replied_at"] == 301.0
            assert row_open["reply_error"] == err_payload
            open_notice = tx.execute(
                "SELECT key, sender, \"to\", body FROM messages WHERE key = ?",
                (f"neon-reply-error:{m_open['id']}:role:primary",),
            ).fetchone()
            assert open_notice is not None
            assert open_notice["sender"] == "claude-host"
            assert open_notice["to"] == "role:primary"

            # Closed session (close_requested_at IS NOT NULL) + normal non-error reply (reply_error=None): unchanged.
            m_ok, _ = messages.insert_message(
                tx, key="ctrl-closed-ok", kind="steer", sender="ses_sender", to="agy_closed_ok", body="ok", delivery="steer",
            )
            _mark_passed(tx, m_ok["id"], passed_to="agy_closed_ok", passed_seq=1, generation=1, native_id="rpc-ok")
            sessions._mark_stopped_attested(tx, session="agy_closed_ok", actor="ses_sender", now=340.0)
            ro_ok = sessions.record_output(
                tx,
                session="agy_closed_ok",
                spool_generation=1,
                spool_path="/tmp/s-closed-ok-g1.jsonl",
                read_offset=512,
                neon_replies=[("rpc-ok", 350.0, None)],
                now=351.0,
            )
            assert ro_ok == {"updated": True, "neon_replies_updated": 1, "owes_work": True, "ready_stops": []}
            assert tx.execute("SELECT read_offset FROM sessions WHERE id = 'agy_closed_ok'").fetchone()["read_offset"] == 512
            row_ok = tx.execute("SELECT replied_at, reply_error FROM messages WHERE id = ?", (m_ok["id"],)).fetchone()
            assert row_ok["replied_at"] == 350.0
            assert row_ok["reply_error"] is None
            assert (
                tx.execute(
                    "SELECT key FROM messages WHERE key LIKE ?",
                    (f"neon-reply-error:{m_ok['id']}:%",),
                ).fetchall()
                == []
            )
    finally:
        store.close()


def test_one_answer_rule_idempotent_on_root_key(tmp_path, monkeypatch):
    mod_name = "_test_2c_w_one_answer_f6"
    _reg_mod(
        monkeypatch,
        mod_name,
        {"make_f6": lambda ctx: {"X18": lambda tx, **kw: None}},
    )
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F6"\nfactory = "{mod_name}:make_f6"\n'
            'interfaces = ["X18"]\nstore_modules = ["desk"]\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_asker", role="worker")
            _seed_session(tx, "ses_helper", role="worker")

            # Every omitted delivery uses steer; cache warming requests queue explicitly at its producer.
            ask_row, c_ask = messages.send_message(
                tx, kind="ask", key="ask-1", to="ses_helper", body="what is 2+2?", sender="ses_asker", env={}, now=100.0
            )
            assert c_ask is True and ask_row["delivery"] == "steer"
            _mark_passed(tx, ask_row["id"], passed_to="ses_helper", passed_seq=1)
            carry_res = messages.carry(tx, ask_row["id"], now=105.0)
            assert carry_res is not None
            carry_row, _ = carry_res

            # Answer replying to the CARRY resolves root ask -> key='answer:<root_id>', to=root.sender, reply_to=root.id.
            ans1, created1 = messages.send_message(
                tx, kind="answer", body="4", reply_to=carry_row["id"], sender="ses_helper", env={}, now=110.0
            )
            assert created1 is True
            assert ans1["key"] == f"answer:{ask_row['id']}"
            assert ans1["to"] == "ses_asker"
            assert ans1["reply_to"] == ask_row["id"]
            assert ans1["delivery"] == "steer"

            # Second answer to root ask is idempotent on key='answer:<root_id>', preserving first answer body.
            ans2, created2 = messages.send_message(
                tx, kind="answer", body="5 ignored", reply_to=ask_row["id"], sender="ses_helper", env={}, now=120.0
            )
            assert created2 is False
            assert ans2["id"] == ans1["id"]
            assert ans2["body"] == "4"

            # Replying to a non-ask message refuses invalid_argument.
            steer_row, _ = messages.send_message(
                tx, kind="steer", key="steer-1", to="ses_helper", body="do x", sender="ses_asker", env={}, now=125.0
            )
            assert steer_row["delivery"] == "steer"
            with pytest.raises(StateRefused) as exc:
                messages.send_message(tx, kind="answer", body="nope", reply_to=steer_row["id"], sender="ses_helper", env={})
            assert exc.value.code == "invalid_argument"

            # Attested non-session actors retain explicit act admission and use the same steer default.
            _setup_cgroup(tmp_path, monkeypatch, "oc-base-warm")
            with pytest.raises(StateRefused) as exc:
                messages.send_message(tx, kind="steer", key="warm-no-act", to="ses_helper", body="hi", attested_actor=True, env={})
            assert exc.value.code == "invalid_argument"

            with pytest.raises(StateRefused) as exc:
                messages.send_message(
                    tx, kind="notice", key="warm-bad-act", to="ses_helper", body="hi",
                    attested_actor=True, act="notice", env={},
                )
            assert exc.value.code == "act_not_listed"

            warm_msg, created_w = messages.send_message(
                tx, kind="steer", key="warm-ok", to="ses_helper", body="warm",
                attested_actor=True, act="warm_prompt", env={}, now=130.0,
            )
            assert created_w is True
            assert warm_msg["sender"] == "job:oc-base-warm"
            assert warm_msg["delivery"] == "steer"
    finally:
        store.close()


# ==============================================================================
# [ap:AOSNVP] B2 / B7 · Neon stop guard, _owed_messages, and due_waiting_messages
# ==============================================================================


def _b2_caller_env(sid: str, *, engine: str = "antigravity", generation: int = 1) -> dict[str, str]:
    if engine == "antigravity":
        return {
            "AGY_CONTEXT_GENERATION": str(generation),
            "AGY_CONTEXT_BINDING": f"tok-{sid}",
        }
    if engine == "claude":
        return {
            "CC_CONTEXT_GENERATION": str(generation),
            "CC_CONTEXT_BINDING": f"tok-{sid}",
        }
    return {}


def test_neon_stop_guard_blocks_due_waiting_kinds_and_rolls_back_all_effects(tmp_path, monkeypatch):
    """B2: Neon self-close and quick-lead auto-seal refuse due steer/ask/answer/carry (incl. held seat & covered wake) with full rollback."""
    from engine.mark import schema as mark_schema

    mod_name = "_test_aosnvp_b2_stop_rollback"
    x5_calls: list[dict[str, Any]] = []
    x6_calls: list[dict[str, Any]] = []
    x7_calls: list[dict[str, Any]] = []

    def make_f3(ctx: Any) -> dict[str, Any]:
        def x7_hook(tx: Any, **kw: Any) -> None:
            tx.execute("INSERT INTO alloc_b2_log(program) VALUES (?)", (kw["program"],))
            x7_calls.append(kw)

        return {"X7": x7_hook}

    _reg_mod(
        monkeypatch,
        mod_name,
        {
            "make_f2": lambda ctx: {"X6": lambda tx, **kw: x6_calls.append(kw)},
            "make_f3": make_f3,
            "make_f5": lambda ctx: {"X5": lambda tx, **kw: x5_calls.append(kw)},
        },
    )
    cfg = _write_ownership_toml(
        tmp_path,
        fillers_toml=(
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{mod_name}:make_f2"\ninterfaces = ["X6"]\n\n'
            f'[[extension_fillers]]\npiece = "F3"\nfactory = "{mod_name}:make_f3"\ninterfaces = ["X7"]\nstore_modules = ["alloc"]\n\n'
            f'[[extension_fillers]]\npiece = "F5"\nfactory = "{mod_name}:make_f5"\ninterfaces = ["X5"]\n'
        ),
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store(tmp_path / "b2_wait.sqlite3")
    try:
        mark_schema.ensure(store)
        with store.write("alloc") as atx:
            atx.execute("CREATE TABLE IF NOT EXISTS alloc_b2_log (program TEXT NOT NULL)")

        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:B2Q001]", kind="quick", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            # Quick-lead Neon session (close_on_done=0, close=False -> will_auto_seal_quick=True on --done)
            _seed_session(
                tx,
                "agy_qlead",
                engine="antigravity",
                role="conductor",
                program="[ap:B2Q001]",
                seat="program:[ap:B2Q001]",
                seat_number=1,
                holds_seat=1,
                close_on_done=0,
            )
            m_q1, _ = messages.insert_message(
                tx, key="b2-q1", kind="steer", sender="ses_mgr", to="agy_qlead", body="work", delivery="steer"
            )
            _mark_passed(tx, m_q1["id"], passed_to="agy_qlead", passed_seq=1, generation=1)
            # Due waiting steer addressed to held program seat
            m_seat_steer, _ = messages.insert_message(
                tx, key="b2-seat-steer", kind="steer", sender="ses_mgr", to="program:[ap:B2Q001]", body="veto", delivery="steer"
            )

        with pytest.raises(StateRefused) as exc_seal:
            sessions.stop(
                store, caller="agy_qlead", covers=m_q1["id"], kind="done", close=False,
                stance_note="This note must roll back with the covering stop.",
                env=_b2_caller_env("agy_qlead"), now=200.0,
            )
        assert exc_seal.value.code == "waiting_mail_pending"
        assert exc_seal.value.details["message_ids"] == [m_seat_steer["id"]]
        assert exc_seal.value.details["uncovered_message_ids"] == []
        assert exc_seal.value.details["waiting_message_ids"] == [m_seat_steer["id"]]
        assert exc_seal.value.details["kinds"] == ["steer"]
        assert exc_seal.value.details["addresses"] == ["program:[ap:B2Q001]"]
        assert f"oc.sh card --waiting --covers M-{m_q1['id']}" in exc_seal.value.message

        # Full atomic rollback: zero cover/stop/stance/notice/seal/close/extension writes committed.
        srow = store.read("SELECT covered_seq, stop_kind, stopped_at, stop_note, close_requested_at FROM sessions WHERE id = 'agy_qlead'")[0]
        assert srow["covered_seq"] == 0
        assert srow["stop_kind"] is None
        assert srow["stopped_at"] is None
        assert srow["stop_note"] is None
        assert srow["close_requested_at"] is None
        prow = store.read("SELECT lifecycle, stance FROM programs WHERE id = '[ap:B2Q001]'")[0]
        assert prow["lifecycle"] == "open"
        assert prow["stance"] is None
        assert store.read("SELECT id FROM messages WHERE key LIKE 'stop-done:%'") == []
        assert store.read("SELECT program FROM alloc_b2_log") == []
        assert x5_calls == [] and x6_calls == [] and x7_calls == []

        # Each of ask, answer, carry on direct Neon session blocks close_on_done=1 and explicit close=True.
        for idx, wait_kind in enumerate(("ask", "answer", "carry"), start=1):
            sid = f"agy_w_{wait_kind}"
            with store.write("state") as tx:
                _seed_session(tx, sid, engine="antigravity", role="worker", close_on_done=1 if idx % 2 else 0)
                m_base, _ = messages.insert_message(
                    tx, key=f"b2-base-{wait_kind}", kind="steer", sender="ses_mgr", to=sid, body="init", delivery="steer"
                )
                _mark_passed(tx, m_base["id"], passed_to=sid, passed_seq=1, generation=1)
                if wait_kind == "ask":
                    m_wait, _ = messages.insert_message(
                        tx, key=f"b2-w-{wait_kind}", kind="ask", sender="ses_mgr", to=sid, body="q?", delivery="queue"
                    )
                elif wait_kind == "answer":
                    m_ask, _ = messages.insert_message(
                        tx, key=f"b2-ask-for-ans-{idx}", kind="ask", sender=sid, to="ses_mgr", body="help", delivery="queue"
                    )
                    m_wait, _ = messages.insert_message(
                        tx, key=f"b2-w-{wait_kind}", kind="answer", sender="ses_mgr", to=sid, reply_to=m_ask["id"], body="ans", delivery="steer"
                    )
                else:
                    m_orig, _ = messages.insert_message(
                        tx, key=f"b2-orig-carry-{idx}", kind="steer", sender="ses_mgr", to=sid, body="orig", delivery="steer"
                    )
                    _mark_passed(tx, m_orig["id"], passed_to=sid, passed_seq=0, generation=1)
                    carry_res = messages.carry(tx, m_orig["id"], now=150.0)
                    assert carry_res is not None
                    m_wait = carry_res[0]

            with pytest.raises(StateRefused) as exc_k:
                sessions.stop(
                    store,
                    caller=sid,
                    covers=m_base["id"],
                    kind="done",
                    close=(idx % 2 == 0),
                    env=_b2_caller_env(sid),
                    now=210.0,
                )
            assert exc_k.value.code == "waiting_mail_pending"
            assert exc_k.value.details["waiting_message_ids"] == [m_wait["id"]]
            assert exc_k.value.details["kinds"] == [wait_kind]
            assert store.read("SELECT covered_seq, close_requested_at FROM sessions WHERE id = ?", (sid,))[0]["covered_seq"] == 0
            assert store.read("SELECT close_requested_at FROM sessions WHERE id = ?", (sid,))[0]["close_requested_at"] is None

        # Naturally due wake='covered:<covers>' waiting steer triggers waiting_mail_pending and rolls back covered_seq.
        with store.write("state") as tx:
            _seed_session(tx, "agy_covwake", engine="antigravity", role="worker", close_on_done=1)
            m_c1, _ = messages.insert_message(
                tx, key="b2-cw-1", kind="steer", sender="ses_mgr", to="agy_covwake", body="step 1", delivery="steer"
            )
            _mark_passed(tx, m_c1["id"], passed_to="agy_covwake", passed_seq=1, generation=1)
            m_cw, _ = messages.insert_message(
                tx,
                key="b2-cw-2",
                kind="steer",
                sender="ses_mgr",
                to="agy_covwake",
                body="after cover",
                wake=f"covered:{m_c1['id']}",
                delivery="steer",
            )
        with pytest.raises(StateRefused) as exc_cw:
            sessions.stop(
                store, caller="agy_covwake", covers=m_c1["id"], kind="done", close=True,
                env=_b2_caller_env("agy_covwake"), now=220.0,
            )
        assert exc_cw.value.code == "waiting_mail_pending"
        assert exc_cw.value.details["waiting_message_ids"] == [m_cw["id"]]
        cw_srow = store.read("SELECT covered_seq, close_requested_at FROM sessions WHERE id = 'agy_covwake'")[0]
        assert cw_srow["covered_seq"] == 0 and cw_srow["close_requested_at"] is None

        # Replaced holder (holds_seat=0) is NOT blocked by mail addressed to its former seat.
        with store.write("state") as tx:
            _seed_session(
                tx,
                "agy_former",
                engine="antigravity",
                role="conductor",
                program="[ap:B2Q001]",
                seat="program:[ap:B2Q001]",
                seat_number=0,
                holds_seat=0,
                close_on_done=1,
            )
            m_f1, _ = messages.insert_message(
                tx, key="b2-former-1", kind="steer", sender="ses_mgr", to="agy_former", body="old", delivery="steer"
            )
            _mark_passed(tx, m_f1["id"], passed_to="agy_former", passed_seq=1, generation=1)
        res_former = sessions.stop(
            store, caller="agy_former", covers=m_f1["id"], kind="done", close=True,
            env=_b2_caller_env("agy_former"), now=230.0,
        )
        assert res_former["changed"] is True
        assert res_former["closes"] == [("agy_former", 1)]
    finally:
        store.close()


def test_neon_stop_guard_blocks_delivered_uncovered_and_passing_rows_with_zero_writes(tmp_path, monkeypatch):
    """B2: Neon self-close and quick auto-seal refuse uncovered passed (incl. null-sender) and non-warm passing rows, excluding warm."""
    from engine.mark import schema as mark_schema

    cfg = _write_ownership_toml(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store(tmp_path / "b2_owed.sqlite3")
    try:
        mark_schema.ensure(store)
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:B2Q002]", kind="quick", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)

            # 1. Delivered uncovered passed row + combined due waiting row
            _seed_session(tx, "agy_owed", engine="antigravity", role="worker", close_on_done=1)
            m1, _ = messages.insert_message(tx, key="b2-o1", kind="steer", sender="ses_mgr", to="agy_owed", body="1", delivery="steer")
            m2, _ = messages.insert_message(tx, key="b2-o2", kind="carry", sender=None, to="agy_owed", body="2", delivery="steer")
            _mark_passed(tx, m1["id"], passed_to="agy_owed", passed_seq=1, generation=1)
            _mark_passed(tx, m2["id"], passed_to="agy_owed", passed_seq=2, generation=1)
            m3_wait, _ = messages.insert_message(tx, key="b2-o3", kind="steer", sender="ses_mgr", to="agy_owed", body="3", delivery="steer")

            # 2. Non-warm passing row
            _seed_session(tx, "agy_passing", engine="antigravity", role="worker", close_on_done=1)
            mp1, _ = messages.insert_message(tx, key="b2-p1", kind="steer", sender="ses_mgr", to="agy_passing", body="1", delivery="steer")
            _mark_passed(tx, mp1["id"], passed_to="agy_passing", passed_seq=1, generation=1)
            mp2, _ = messages.insert_message(tx, key="b2-p2", kind="steer", sender="ses_mgr", to="agy_passing", body="2", delivery="steer")
            tx.execute("UPDATE messages SET state = 'passing', passed_to = 'agy_passing', generation = 1 WHERE id = ?", (mp2["id"],))

            # 3. Quick-lead auto-seal with delivered uncovered row
            _seed_session(
                tx,
                "agy_qowed",
                engine="antigravity",
                role="conductor",
                program="[ap:B2Q002]",
                seat="program:[ap:B2Q002]",
                seat_number=1,
                holds_seat=1,
                close_on_done=0,
            )
            mq1, _ = messages.insert_message(tx, key="b2-qo1", kind="steer", sender="ses_mgr", to="agy_qowed", body="1", delivery="steer")
            mq2, _ = messages.insert_message(tx, key="b2-qo2", kind="steer", sender="ses_mgr", to="agy_qowed", body="2", delivery="steer")
            _mark_passed(tx, mq1["id"], passed_to="agy_qowed", passed_seq=1, generation=1)
            _mark_passed(tx, mq2["id"], passed_to="agy_qowed", passed_seq=2, generation=1)

            # 4. Warm-only uncovered passed row does NOT block
            _seed_session(tx, "agy_warm_only", engine="antigravity", role="worker", close_on_done=1)
            mw1, _ = messages.insert_message(tx, key="b2-wo1", kind="steer", sender="ses_mgr", to="agy_warm_only", body="1", delivery="steer")
            mw_warm, _ = messages.insert_message(
                tx, key="b2-wo-warm", kind="steer", sender="job:oc-base-warm", to="agy_warm_only", body="w", delivery="queue"
            )
            _mark_passed(tx, mw1["id"], passed_to="agy_warm_only", passed_seq=1, generation=1)
            _mark_passed(tx, mw_warm["id"], passed_to="agy_warm_only", passed_seq=2, generation=1)

        with pytest.raises(StateRefused) as exc_owed:
            sessions.stop(
                store, caller="agy_owed", covers=m1["id"], kind="done", close=True,
                env=_b2_caller_env("agy_owed"), now=200.0,
            )
        assert exc_owed.value.code == "waiting_mail_pending"
        assert exc_owed.value.details["uncovered_message_ids"] == [m2["id"]]
        assert exc_owed.value.details["waiting_message_ids"] == [m3_wait["id"]]
        assert exc_owed.value.details["message_ids"] == [m2["id"], m3_wait["id"]]
        assert f"M-{m2['id']}" in exc_owed.value.message
        assert f"oc.sh card --waiting --covers M-{m1['id']}" in exc_owed.value.message
        assert store.read("SELECT covered_seq, close_requested_at FROM sessions WHERE id = 'agy_owed'")[0]["covered_seq"] == 0

        with pytest.raises(StateRefused) as exc_pass:
            sessions.stop(
                store, caller="agy_passing", covers=mp1["id"], kind="done", close=True,
                env=_b2_caller_env("agy_passing"), now=205.0,
            )
        assert exc_pass.value.code == "waiting_mail_pending"
        assert exc_pass.value.details["uncovered_message_ids"] == [mp2["id"]]
        assert exc_pass.value.details["waiting_message_ids"] == []
        assert store.read("SELECT covered_seq, close_requested_at FROM sessions WHERE id = 'agy_passing'")[0]["covered_seq"] == 0

        with pytest.raises(StateRefused) as exc_qowed:
            sessions.stop(
                store, caller="agy_qowed", covers=mq1["id"], kind="done", close=False,
                env=_b2_caller_env("agy_qowed"), now=210.0,
            )
        assert exc_qowed.value.code == "waiting_mail_pending"
        assert exc_qowed.value.details["uncovered_message_ids"] == [mq2["id"]]
        assert store.read("SELECT covered_seq FROM sessions WHERE id = 'agy_qowed'")[0]["covered_seq"] == 0
        assert store.read("SELECT lifecycle FROM programs WHERE id = '[ap:B2Q002]'")[0]["lifecycle"] == "open"

        res_warm = sessions.stop(
            store, caller="agy_warm_only", covers=mw1["id"], kind="done", close=True,
            env=_b2_caller_env("agy_warm_only"), now=215.0,
        )
        assert res_warm["changed"] is True
        assert res_warm["closes"] == [("agy_warm_only", 1)]
    finally:
        store.close()


def test_neon_stop_guard_controls_exclusions_not_known_and_non_neon_engines(tmp_path, monkeypatch):
    """B2 controls: non-due/superseded/sealed/warm/notice/ring excluded; waiting/already-covered/not-known/non-Neon preserved."""
    cfg = _write_ownership_toml(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    store = _open_store(tmp_path / "b2_ctrl.sqlite3")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses_alive", engine="opencode", role="worker")
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:B2SEAL]', 'full', 'sealed')")

            # 1. Neon session with only excluded waiting rows (future, non-due gone, superseded, sealed seat, warm, notice, ring)
            _seed_session(
                tx,
                "agy_excl",
                engine="antigravity",
                role="conductor",
                program="[ap:B2SEAL]",
                seat="program:[ap:B2SEAL]",
                seat_number=1,
                holds_seat=1,
                close_on_done=1,
            )
            m_ex1, _ = messages.insert_message(tx, key="b2-ex1", kind="steer", sender="ses_mgr", to="agy_excl", body="1", delivery="steer")
            _mark_passed(tx, m_ex1["id"], passed_to="agy_excl", passed_seq=1, generation=1)
            messages.insert_message(tx, key="b2-fut", kind="steer", sender="ses_mgr", to="agy_excl", body="f", wake="at:9999", delivery="steer")
            messages.insert_message(tx, key="b2-gone-open", kind="steer", sender="ses_mgr", to="agy_excl", body="g", wake="gone:ses_alive", delivery="steer")
            m_sup_root, _ = messages.insert_message(tx, key="b2-sup1", kind="steer", sender="ses_mgr", to="agy_excl", body="s1", delivery="steer")
            messages.insert_message(tx, key="b2-sup2", kind="steer", sender="ses_mgr", to="agy_excl", body="s2", supersedes=m_sup_root["id"], wake="at:9999", delivery="steer")
            tx.execute(
                "INSERT INTO messages(key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('b2-sealed-m', 'steer', 'ses_mgr', 'program:[ap:B2SEAL]', 'sp', 'now', 'steer', 100.0, 'waiting', 0)"
            )
            messages.insert_message(tx, key="b2-warm", kind="steer", sender="job:oc-base-warm", to="agy_excl", body="w", delivery="queue")
            messages.notice(tx, key="b2-notice", sender="engine", to="agy_excl", body="info", now=100.0)
            messages.insert_message(tx, key="b2-ring", kind="ring", sender="ses_mgr", to="agy_excl", body="r", wake="at:50", delivery="steer")

            # 2. Ordinary non-closing --waiting and already-covered total no-op controls on Neon with due steer
            _seed_session(tx, "agy_wait_ctrl", engine="antigravity", role="worker", close_on_done=1)
            m_wc1, _ = messages.insert_message(tx, key="b2-wc1", kind="steer", sender="ses_mgr", to="agy_wait_ctrl", body="1", delivery="steer")
            _mark_passed(tx, m_wc1["id"], passed_to="agy_wait_ctrl", passed_seq=1, generation=1)
            messages.insert_message(tx, key="b2-wc-due", kind="steer", sender="ses_mgr", to="agy_wait_ctrl", body="due", delivery="steer")

            # 3. Current-generation 'not known' exception vs stale-generation 'not known'
            _seed_session(tx, "agy_nk_cur", engine="antigravity", role="worker", generation=2, close_on_done=1)
            m_nkc1, _ = messages.insert_message(tx, key="b2-nkc1", kind="steer", sender="ses_mgr", to="agy_nk_cur", body="1", delivery="steer")
            _mark_passed(tx, m_nkc1["id"], passed_to="agy_nk_cur", passed_seq=1, generation=2)
            m_nkc_unk, _ = messages.insert_message(tx, key="b2-nkc-unk", kind="steer", sender="ses_mgr", to="agy_nk_cur", body="u", delivery="steer")
            tx.execute("UPDATE messages SET state = 'not known', passed_to = 'agy_nk_cur', generation = 2 WHERE id = ?", (m_nkc_unk["id"],))
            messages.insert_message(tx, key="b2-nkc-wait", kind="steer", sender="ses_mgr", to="agy_nk_cur", body="w", delivery="steer")

            _seed_session(tx, "agy_nk_old", engine="antigravity", role="worker", generation=2, close_on_done=1)
            m_nko1, _ = messages.insert_message(tx, key="b2-nko1", kind="steer", sender="ses_mgr", to="agy_nk_old", body="1", delivery="steer")
            _mark_passed(tx, m_nko1["id"], passed_to="agy_nk_old", passed_seq=1, generation=2)
            m_nko_unk, _ = messages.insert_message(tx, key="b2-nko-unk", kind="steer", sender="ses_mgr", to="agy_nk_old", body="u", delivery="steer")
            tx.execute("UPDATE messages SET state = 'not known', passed_to = 'agy_nk_old', generation = 1 WHERE id = ?", (m_nko_unk["id"],))
            m_nko_wait, _ = messages.insert_message(tx, key="b2-nko-wait", kind="steer", sender="ses_mgr", to="agy_nk_old", body="w", delivery="steer")

            # 4. Non-Neon engines (claude, opencode) unaffected
            for eng, sid in (("claude", "cc_ctrl"), ("opencode", "ses_ctrl")):
                _seed_session(tx, sid, engine=eng, role="worker", close_on_done=1)
                m_e1, _ = messages.insert_message(tx, key=f"b2-{eng}-1", kind="steer", sender="ses_mgr", to=sid, body="1", delivery="steer")
                _mark_passed(tx, m_e1["id"], passed_to=sid, passed_seq=1, generation=1 if eng == "claude" else None)
                messages.insert_message(tx, key=f"b2-{eng}-due", kind="steer", sender="ses_mgr", to=sid, body="due", delivery="steer")

        # Excluded rows only -> Neon self-close succeeds!
        res_ex = sessions.stop(
            store, caller="agy_excl", covers=m_ex1["id"], kind="done", close=True,
            env=_b2_caller_env("agy_excl"), now=200.0,
        )
        assert res_ex["changed"] is True
        assert res_ex["closes"] == [("agy_excl", 1)]

        # Ordinary non-closing --waiting succeeds with due steer; repeating it (already covered) is a total no-op even with --close!
        res_wc = sessions.stop(
            store, caller="agy_wait_ctrl", covers=m_wc1["id"], kind="waiting", close=False,
            env=_b2_caller_env("agy_wait_ctrl"), now=205.0,
        )
        assert res_wc["changed"] is True and res_wc["closes"] == []
        res_noop = sessions.stop(
            store, caller="agy_wait_ctrl", covers=m_wc1["id"], kind="done", close=True,
            env=_b2_caller_env("agy_wait_ctrl"), now=210.0,
        )
        assert res_noop == {"covered_seq": 1, "changed": False, "closes": [], "seal": None}
        assert Room.over(store).stop_receipts("agy_wait_ctrl")["items"] == []

        # Current-gen not known -> self-close allowed; older-gen not known -> still guarded!
        res_nkc = sessions.stop(
            store, caller="agy_nk_cur", covers=m_nkc1["id"], kind="done", close=True,
            env=_b2_caller_env("agy_nk_cur", generation=2), now=215.0,
        )
        assert res_nkc["changed"] is True and res_nkc["closes"] == [("agy_nk_cur", 2)]

        with pytest.raises(StateRefused) as exc_nko:
            sessions.stop(
                store, caller="agy_nk_old", covers=m_nko1["id"], kind="done", close=True,
                env=_b2_caller_env("agy_nk_old", generation=2), now=220.0,
            )
        assert exc_nko.value.code == "waiting_mail_pending"
        assert exc_nko.value.details["waiting_message_ids"] == [m_nko_wait["id"]]

        # Claude and OpenCode unaffected by Neon-only guard.
        for eng, sid in (("claude", "cc_ctrl"), ("opencode", "ses_ctrl")):
            m_id = store.read("SELECT id FROM messages WHERE key = ?", (f"b2-{eng}-1",))[0]["id"]
            res_eng = sessions.stop(
                store, caller=sid, covers=m_id, kind="done", close=True,
                env=_b2_caller_env(sid, engine=eng), now=225.0,
            )
            assert res_eng["changed"] is True
            assert len(res_eng["closes"]) == 1
    finally:
        store.close()


def test_b7_first_due_waiting_message_deleted():
    """B7 deletion test: shallow wrapper messages.first_due_waiting_message must be deleted."""
    assert not hasattr(messages, "first_due_waiting_message")


def test_due_waiting_messages_and_owed_index_plans(tmp_path):
    """B2/B7: due_waiting_messages (dedup, kinds, limit, order), recovery_work parity, and indexed query plans."""
    from engine.room import Room

    store = _open_store(tmp_path / "b2_b7_plans.sqlite3")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            programs.birth(tx, id="[ap:B7PRG1]", kind="full", started_by="ses_mgr", excluded_families=[], env={}, now=100.0)
            _seed_session(
                tx,
                "agy_scan",
                engine="antigravity",
                role="conductor",
                program="[ap:B7PRG1]",
                seat="program:[ap:B7PRG1]",
                seat_number=1,
                holds_seat=1,
            )
            m_note, _ = messages.notice(tx, key="b7-n1", sender="engine", to="agy_scan", body="note", now=100.0)
            m_st1, _ = messages.insert_message(tx, key="b7-s1", kind="steer", sender="ses_mgr", to="agy_scan", body="s1", delivery="steer")
            m_st2, _ = messages.insert_message(tx, key="b7-s2", kind="ask", sender="ses_mgr", to="program:[ap:B7PRG1]", body="s2", delivery="queue")
            m_warm, _ = messages.insert_message(tx, key="b7-w1", kind="steer", sender="job:oc-base-warm", to="agy_scan", body="w", delivery="queue")

            # Deduplicates addresses, orders by id ASC, filters kinds, honors limit and exclude_warm.
            all_due = messages.due_waiting_messages(
                tx, ["agy_scan", "agy_scan", "", "program:[ap:B7PRG1]"], now=200.0, exclude_warm=True
            )
            assert [r["id"] for r in all_due] == [m_note["id"], m_st1["id"], m_st2["id"]]

            work_due = messages.due_waiting_messages(
                tx,
                ["agy_scan", "program:[ap:B7PRG1]"],
                now=200.0,
                kinds=("steer", "ask", "answer", "carry"),
                exclude_warm=True,
            )
            assert [(r["id"], r["kind"], r["to"]) for r in work_due] == [
                (m_st1["id"], "steer", "agy_scan"),
                (m_st2["id"], "ask", "program:[ap:B7PRG1]"),
            ]

            lim1 = messages.due_waiting_messages(
                tx, ["agy_scan", "program:[ap:B7PRG1]"], now=200.0, kinds=("steer", "ask"), limit=1
            )
            assert [r["id"] for r in lim1] == [m_st1["id"]]
            assert messages.due_waiting_messages(tx, ["agy_scan"], now=200.0, limit=0) == []
            assert messages.due_waiting_messages(tx, ["agy_scan"], now=200.0, kinds=()) == []

            with_warm = messages.due_waiting_messages(tx, ["agy_scan"], now=200.0, exclude_warm=False)
            assert m_warm["id"] in [r["id"] for r in with_warm]

            # sessions.recovery_work and Room.recovery_work parity via due_waiting_messages(..., limit=1).
            rec_state = sessions.recovery_work(tx, "agy_scan", now=200.0)
            assert rec_state == {"status": "due", "message_id": m_note["id"]}

            # _owed_messages and owes_work share single-source semantics.
            assert sessions.owes_work(tx, "agy_scan") is False
            m_passed, _ = messages.insert_message(tx, key="b7-p1", kind="steer", sender="ses_mgr", to="agy_scan", body="p", delivery="steer")
            _mark_passed(tx, m_passed["id"], passed_to="agy_scan", passed_seq=1, generation=1)
            owed_rows = sessions._owed_messages(tx, "agy_scan", after_seq=0)
            assert [int(r["id"]) for r in owed_rows] == [m_passed["id"]]
            assert sessions.owes_work(tx, "agy_scan") is True

        rec_room = Room(store, clock=lambda: 200.0).recovery_work("agy_scan")
        assert rec_room["ok"] is True
        assert rec_room["data"] == {"session": "agy_scan", "status": "owed", "message_id": None}

        # EXPLAIN QUERY PLAN checks: zero SCAN messages across _owed_messages and due_waiting_messages queries.
        eqp_passing = " ".join(
            r[3]
            for r in store.read(
                'EXPLAIN QUERY PLAN SELECT id, kind, "to", state, passed_seq FROM messages '
                "WHERE passed_to = ? AND state = 'passing' "
                "AND (sender IS NULL OR sender != 'job:oc-base-warm') ORDER BY id ASC",
                ("agy_scan",),
            )
        )
        assert (
            "idx_messages_passing_passed_to" in eqp_passing
            or "idx_messages_passed_to_state" in eqp_passing
        ), eqp_passing
        assert "SCAN messages" not in eqp_passing
        assert "TEMP B-TREE" not in eqp_passing

        eqp_passed = " ".join(
            r[3]
            for r in store.read(
                'EXPLAIN QUERY PLAN SELECT id, kind, "to", state, passed_seq FROM messages '
                "WHERE passed_to = ? AND state = 'passed' "
                "AND (sender IS NULL OR sender != 'job:oc-base-warm') AND passed_seq > ? ORDER BY passed_seq ASC",
                ("agy_scan", 0),
            )
        )
        assert "idx_messages_owes_work" in eqp_passed
        assert "SCAN messages" not in eqp_passed

        eqp_due = " ".join(
            r[3]
            for r in store.read(
                'EXPLAIN QUERY PLAN SELECT id, kind, "to", wake, carry_of FROM messages '
                'WHERE "to" = ? AND state = \'waiting\' '
                "AND (sender IS NULL OR sender != 'job:oc-base-warm') ORDER BY id ASC",
                ("agy_scan",),
            )
        )
        assert "idx_messages_to_state_id" in eqp_due
        assert "SCAN messages" not in eqp_due
    finally:
        store.close()


def _seed_desk_run_row(
    store: Store,
    *,
    run_id: str,
    desk_session: str,
    state: str = "open",
    legacy_imported: int = 0,
    dispatcher: str = "ses_desk_disp",
) -> None:
    with store.write("desk") as dtx:
        dtx.execute(
            """INSERT INTO desk_runs (
                run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported
            ) VALUES (?, ?, ?, ?, ?, 1, 100.0, ?)""",
            (run_id, f"Desk-{run_id}", desk_session, dispatcher, state, legacy_imported),
        )


def test_room_desk_open_run_for_session_uses_open_index_and_fails_closed():
    """Test #4 ([ap:5PS34L] Piece 2): Room.desk_open_run_for_session uses desk_runs_open_session and fails closed."""
    from engine.desk import schema as desk_schema
    from engine.room import Room

    # State-only store without desk_runs fails closed with unknown_coverage.
    state_only = _open_store()
    try:
        ans_missing = Room.over(state_only).desk_open_run_for_session("ses_dr_missing_tbl")
        assert ans_missing["ok"] is False
        assert ans_missing["code"] == "unknown_coverage"
    finally:
        state_only.close()

    store = _open_store()
    try:
        desk_schema.ensure(store)
        room = Room.over(store)
        _seed_desk_run_row(store, run_id="DK-OPEN-1", desk_session="ses_dr_open", state="open", legacy_imported=0)
        _seed_desk_run_row(store, run_id="DK-FIN-1", desk_session="ses_dr_fin", state="finished", legacy_imported=0)
        _seed_desk_run_row(store, run_id="DK-SUP-1", desk_session="ses_dr_sup", state="superseded", legacy_imported=0)

        # Query plan must use desk_runs_open_session.
        eqp = " ".join(
            r[3]
            for r in store.read(
                "EXPLAIN QUERY PLAN SELECT * FROM desk_runs INDEXED BY desk_runs_open_session "
                "WHERE desk_session = ? AND state = 'open' LIMIT 1",
                ("ses_dr_open",),
            )
        )
        assert "desk_runs_open_session" in eqp

        with store.write("state") as tx:
            ans_open = room.desk_open_run_for_session("ses_dr_open", tx=tx)
            assert ans_open["ok"] is True
            assert ans_open["data"]["run_id"] == "DK-OPEN-1"
            assert ans_open["data"]["desk_session"] == "ses_dr_open"

            ans_fin = room.desk_open_run_for_session("ses_dr_fin", tx=tx)
            assert ans_fin["ok"] is True and ans_fin["data"] is None
            ans_sup = room.desk_open_run_for_session("ses_dr_sup", tx=tx)
            assert ans_sup["ok"] is True and ans_sup["data"] is None
            ans_unk = room.desk_open_run_for_session("ses_unknown", tx=tx)
            assert ans_unk["ok"] is True and ans_unk["data"] is None
    finally:
        store.close()


def test_seat_program_case2_admits_attested_active_desk_run_and_handoff_close():
    """Test #5 ([ap:5PS34L] Piece 2): active open non-legacy desk-run seats program:[ap:P] with and without handoff_close_outgoing."""
    from engine.desk import schema as desk_schema

    store = _open_store()
    try:
        desk_schema.ensure(store)
        prog = "[ap:DSK001]"
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) VALUES (?, 'full', 'Desk Resume', 'open', '[]')",
                (prog,),
            )
            for sid, role, seat, snum, holds, p_id in (
                ("ses_cond_1", "conductor", f"program:{prog}", 1, 1, prog),
                ("ses_cond_2", "conductor", None, None, 0, prog),
                ("ses_cond_3", "conductor", None, None, 0, prog),
                ("ses_dr_live", "desk-run", None, None, 0, None),
            ):
                tx.execute(
                    """INSERT INTO sessions (id, engine, program, role, seat, seat_number, holds_seat, covered_seq, close_on_done, live_state)
                       VALUES (?, 'opencode', ?, ?, ?, ?, ?, 0, 0, 'running')""",
                    (sid, p_id, role, seat, snum, holds),
                )
            # Seed one uncovered seat-addressed message on ses_cond_1 to verify carry.
            carry_m, _ = messages.insert_message(
                tx,
                key="carry:dsk:1",
                kind="steer",
                sender="ses_dr_live",
                to=f"program:{prog}",
                body="carry me",
                delivery="steer",
                now=100.0,
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'ses_cond_1', passed_at = 101.0, passed_seq = 1 WHERE id = ?",
                (carry_m["id"],),
            )
        _seed_desk_run_row(store, run_id="DK-LIVE-5", desk_session="ses_dr_live", state="open", legacy_imported=0)
        dr_env = {"OPENCODE_SESSION_ID": "ses_dr_live"}

        # 1. handoff_close_outgoing=False
        with store.write(seat_write_modules()) as tx:
            res1 = sessions.seat(
                tx,
                seat=f"program:{prog}",
                session="ses_cond_2",
                expect_holder="ses_cond_1",
                first_input={
                    "key": f"resume:{prog}:ses_cond_2",
                    "kind": "steer",
                    "sender": "ses_dr_live",
                    "body": "Resume 2",
                    "delivery": "steer",
                },
                caller="ses_dr_live",
                env=dr_env,
                handoff_close_outgoing=False,
                now=200.0,
            )
            assert res1["seat_number"] == 2
            assert len(res1["carries"]) == 1
            m1 = tx.execute("SELECT sender FROM messages WHERE id = ?", (res1["seat_input"],)).fetchone()
            assert m1["sender"] == "ses_dr_live"
            old1 = tx.execute("SELECT close_requested_at, holds_seat FROM sessions WHERE id = 'ses_cond_1'").fetchone()
            assert old1["close_requested_at"] is None and old1["holds_seat"] == 0

        # 2. handoff_close_outgoing=True closes outgoing holder with honest actor.
        with store.write(seat_write_modules()) as tx:
            res2 = sessions.seat(
                tx,
                seat=f"program:{prog}",
                session="ses_cond_3",
                expect_holder="ses_cond_2",
                first_input={
                    "key": f"resume:{prog}:ses_cond_3",
                    "kind": "steer",
                    "sender": "ses_dr_live",
                    "body": "Resume 3",
                    "delivery": "steer",
                },
                caller="ses_dr_live",
                env=dr_env,
                handoff_close_outgoing=True,
                now=210.0,
            )
            assert res2["seat_number"] == 3
            old2 = tx.execute("SELECT * FROM sessions WHERE id = 'ses_cond_2'").fetchone()
            assert old2["live_state"] == "stopped" and sessions.ended_by_act(old2)
    finally:
        store.close()


def test_seat_program_case2_refuses_non_open_or_unattested_desk_run():
    """Test #6 ([ap:5PS34L] Piece 2): fault matrix refusing unattested/finished/superseded/legacy/closed/absent-table desk-run."""
    from engine.desk import schema as desk_schema

    prog = "[ap:DSK002]"

    def _try_seat(store: Store, caller_id: str) -> str:
        with pytest.raises(StateRefused) as exc:
            with store.write(seat_write_modules()) as tx:
                sessions.seat(
                    tx,
                    seat=f"program:{prog}",
                    session="ses_cond_new",
                    expect_holder="ses_cond_cur",
                    first_input={
                        "key": f"resume:{prog}:{caller_id}",
                        "kind": "steer",
                        "sender": caller_id,
                        "body": "nope",
                        "delivery": "steer",
                    },
                    caller=caller_id,
                    env={"OPENCODE_SESSION_ID": caller_id},
                    now=200.0,
                )
        return exc.value.code

    store = _open_store()
    try:
        desk_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) VALUES (?, 'full', 'Matrix', 'open', '[]')",
                (prog,),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, program, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
                "VALUES ('ses_cond_cur', 'opencode', ?, 'conductor', ?, 1, 1, 0, 0)",
                (prog, f"program:{prog}"),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, program, role, holds_seat, covered_seq, close_on_done) "
                "VALUES ('ses_cond_new', 'opencode', ?, 'conductor', 0, 0, 0)",
                (prog,),
            )
            for sid, close_at in (
                ("ses_dr_norow", None),
                ("ses_dr_fin", None),
                ("ses_dr_sup", None),
                ("ses_dr_legacy", None),
                ("ses_dr_closed", 150.0),
            ):
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
                    "VALUES (?, 'opencode', 'desk-run', 0, 0, 0, ?)",
                    (sid, "stopped" if close_at is not None else "running"),
                )
        _seed_desk_run_row(store, run_id="DK-M-FIN", desk_session="ses_dr_fin", state="finished", legacy_imported=0)
        _seed_desk_run_row(store, run_id="DK-M-SUP", desk_session="ses_dr_sup", state="superseded", legacy_imported=0)
        _seed_desk_run_row(store, run_id="DK-M-LEG", desk_session="ses_dr_legacy", state="open", legacy_imported=1)
        _seed_desk_run_row(store, run_id="DK-M-CLD", desk_session="ses_dr_closed", state="open", legacy_imported=0)

        assert _try_seat(store, "ses_dr_norow") == "no_authority"
        assert _try_seat(store, "ses_dr_fin") == "no_authority"
        assert _try_seat(store, "ses_dr_sup") == "no_authority"
        assert _try_seat(store, "ses_dr_legacy") == "no_authority"
        assert _try_seat(store, "ses_dr_closed") == "no_authority"  # Locked §2.2: not an active Desk run.
        # Holder remained untouched.
        assert store.read("SELECT id FROM sessions WHERE seat = ? AND holds_seat = 1", (f"program:{prog}",))[0]["id"] == "ses_cond_cur"
    finally:
        store.close()

    # (f) State-only store missing desk_runs fails closed with unknown_coverage.
    store_no_desk = _open_store()
    try:
        with store_no_desk.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) VALUES (?, 'full', 'NoDesk', 'open', '[]')",
                (prog,),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, program, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
                "VALUES ('ses_cond_cur', 'opencode', ?, 'conductor', ?, 1, 1, 0, 0)",
                (prog, f"program:{prog}"),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, program, role, holds_seat, covered_seq, close_on_done) "
                "VALUES ('ses_cond_new', 'opencode', ?, 'conductor', 0, 0, 0)",
                (prog,),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
                "VALUES ('ses_dr_notbl', 'opencode', 'desk-run', 0, 0, 0, 'running')"
            )
        assert _try_seat(store_no_desk, "ses_dr_notbl") == "unknown_coverage"
    finally:
        store_no_desk.close()


def test_seat_standing_roles_still_refuse_active_desk_run_and_role_desk():
    """Test #7 ([ap:5PS34L] Piece 2 / R-1): active desk-run and standing role:desk remain refused on all 4 standing seats."""
    from engine.desk import schema as desk_schema

    store = _open_store()
    try:
        desk_schema.ensure(store)
        with store.write("state") as tx:
            for sid, role, seat, snum, holds in (
                ("ses_prim_cur", "manager", "role:primary", 1, 1),
                ("ses_inbox_cur", "inbox", "role:inbox", 1, 1),
                ("ses_desk_cur", "desk", "role:desk", 1, 1),
                ("ses_alloc_cur", "allocator", "role:allocator", 1, 1),
                ("ses_dr_active", "desk-run", None, None, 0),
                ("ses_candidate", "inbox", None, None, 0),
            ):
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
                    "VALUES (?, 'opencode', ?, ?, ?, ?, 0, 0)",
                    (sid, role, seat, snum, holds),
                )
        _seed_desk_run_row(store, run_id="DK-ST-1", desk_session="ses_dr_active", state="open", legacy_imported=0)

        for target_seat, holder_id in (
            ("role:primary", "ses_prim_cur"),
            ("role:inbox", "ses_inbox_cur"),
            ("role:desk", "ses_desk_cur"),
            ("role:allocator", "ses_alloc_cur"),
        ):
            for caller_id in ("ses_dr_active", "ses_desk_cur"):
                if caller_id == holder_id:
                    continue  # Case 1 self-handoff on role:desk is not Case 2
                for close_out in (False, True):
                    with pytest.raises(StateRefused) as exc:
                        with store.write(seat_write_modules()) as tx:
                            sessions.seat(
                                tx,
                                seat=target_seat,
                                session="ses_candidate",
                                expect_holder=holder_id,
                                first_input={
                                    "key": f"stand:{target_seat}:{caller_id}:{close_out}",
                                    "kind": "steer",
                                    "sender": caller_id,
                                    "body": "nope",
                                    "delivery": "steer",
                                },
                                caller=caller_id,
                                env={"OPENCODE_SESSION_ID": caller_id},
                                handoff_close_outgoing=close_out,
                                now=200.0,
                            )
                    assert exc.value.code == "no_authority"
    finally:
        store.close()


def test_p22_displaced_holder_owes_no_carried_seat_mail_or_seat_input_and_eqp(tmp_path, monkeypatch):
    """P22 ([ap:40QKKD] rev 8 §11): displaced_from_seat excludes carried seat mail & seat_input across Core/Room/worker/Neon stop."""
    from engine.msg.worker import _read_deadline_claim_evidence
    from engine.room import Room

    _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-p22")
    store = _open_store()
    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                "ses-primary",
                engine="opencode",
                role="manager",
                seat="role:primary",
                seat_number=2,
                holds_seat=1,
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) "
                "VALUES ('[ap:P22PRG]', 'full', 'P22 Program', 'open', '[]')"
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) "
                "VALUES ('[ap:P22CR2]', 'full', 'P22 Crash', 'open', '[]')"
            )
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) "
                "VALUES ('[ap:P22NEO]', 'full', 'P22 Neon', 'open', '[]')"
            )
            _seed_session(tx, "unseated-w", engine="claude", role="worker", boot_id="boot-p22")
            _seed_session(
                tx,
                "pre-seat-c",
                engine="claude",
                role="conductor",
                program="[ap:P22PRG]",
                seat="program:[ap:P22PRG]",
                seat_number=None,
                holds_seat=0,
                boot_id="boot-p22",
            )
            _seed_session(
                tx,
                "cc-c1",
                engine="claude",
                role="conductor",
                program="[ap:P22PRG]",
                seat=None,
                seat_number=None,
                holds_seat=0,
                pid=91001,
                pid_start=11,
                boot_id="boot-p22",
            )
            _seed_session(
                tx,
                "cc-c2",
                engine="claude",
                role="conductor",
                program="[ap:P22PRG]",
                seat=None,
                seat_number=None,
                holds_seat=0,
                pid=91002,
                pid_start=12,
                boot_id="boot-p22",
            )

        # Seat cc-c1 on program:[ap:P22PRG], pass & cover its seat_input, then pass uncovered seat mail M_seat.
        with store.write(seat_write_modules()) as tx:
            r1 = sessions.seat(
                tx,
                seat="program:[ap:P22PRG]",
                session="cc-c1",
                expect_holder=None,
                number=1,
                first_input={
                    "key": "p22:c1:m1",
                    "kind": "steer",
                    "sender": "ses-primary",
                    "body": "boot c1",
                    "delivery": "steer",
                },
                caller="ses-primary",
                env={"OPENCODE_SESSION_ID": "ses-primary"},
                now=100.0,
            )
        with store.write("state") as tx:
            _mark_passed(tx, r1["seat_input"], passed_to="cc-c1", passed_seq=1)
            tx.execute("UPDATE sessions SET covered_seq = 1 WHERE id = 'cc-c1'")
            m_seat_id = int(
                tx.execute(
                    """INSERT INTO messages (
                        key, kind, sender, "to", body, wake, delivery, created_at, state,
                        passed_to, claims, passed_at, passed_seq
                    ) VALUES (
                        'p22:seat-mail', 'steer', 'ses-primary', 'program:[ap:P22PRG]', 'for seat',
                        'now', 'steer', 105.0, 'passed', 'cc-c1', 1, 106.0, 2
                    )"""
                ).lastrowid
            )
            assert sessions.owes_work(tx, "cc-c1") is True

        # Hand off program:[ap:P22PRG] from cc-c1 to cc-c2 -> M_seat carried to cc-c2; cc-c1 displaced.
        with store.write(seat_write_modules()) as tx:
            r2 = sessions.seat(
                tx,
                seat="program:[ap:P22PRG]",
                session="cc-c2",
                expect_holder="cc-c1",
                first_input={
                    "key": "p22:c2:m1",
                    "kind": "steer",
                    "sender": "ses-primary",
                    "body": "boot c2",
                    "delivery": "steer",
                },
                caller="ses-primary",
                env={"OPENCODE_SESSION_ID": "ses-primary"},
                handoff_close_outgoing=True,
                now=110.0,
            )
            assert any(c["carry_of"] == m_seat_id for c in r2["carries"])

        room = Room.over(store)
        with store.write("state") as tx:
            # 1. Displaced cc-c1 owes no carried-away seat mail; cc-c2 owes carried mail once passed.
            assert sessions.owes_work(tx, "cc-c1") is False
            carry_id = r2["carries"][0]["id"]
            _mark_passed(tx, carry_id, passed_to="cc-c2", passed_seq=1)
            assert sessions.owes_work(tx, "cc-c2") is True

            # 2. displaced_from_seat truth table
            assert sessions.displaced_from_seat(tx.execute("SELECT * FROM sessions WHERE id = 'unseated-w'").fetchone()) is False
            assert sessions.displaced_from_seat(tx.execute("SELECT * FROM sessions WHERE id = 'pre-seat-c'").fetchone()) is False
            assert sessions.displaced_from_seat(tx.execute("SELECT * FROM sessions WHERE id = 'cc-c2'").fetchone()) is False
            assert sessions.displaced_from_seat(tx.execute("SELECT * FROM sessions WHERE id = 'cc-c1'").fetchone()) is True

            # Claim evidence matches owes_work for displaced cc-c1 (empty uncovered list).
            ev_c1 = _read_deadline_claim_evidence(
                tx,
                {"id": 99999, "kind": "ring"},
                {"id": 99999, "kind": "ring", "key": "deadline:cc-c1:1", "wake": "at:200.0"},
                claim_ts=120.0,
            )
            assert ev_c1 is not None and ev_c1["uncovered"] == []

        assert room.session_owes_work("cc-c1")["data"]["owes_work"] is False
        assert room.session_owes_work("cc-c2")["data"]["owes_work"] is True
        wake_ids = {item["id"] for item in room.wake_candidates()["items"]}
        assert "cc-c1" not in wake_ids

        # 3. Crashed Conductor replaced before covering its boot seat_input (covered_seq=0) owes nothing and is not a wake candidate.
        with store.write("state") as tx:
            _seed_session(tx, "cc-crash", engine="claude", role="conductor", program="[ap:P22CR2]", pid=91003, pid_start=13, boot_id="boot-p22")
            _seed_session(tx, "cc-crash-2", engine="claude", role="conductor", program="[ap:P22CR2]", pid=91004, pid_start=14, boot_id="boot-p22")
        with store.write(seat_write_modules()) as tx:
            rc1 = sessions.seat(
                tx,
                seat="program:[ap:P22CR2]",
                session="cc-crash",
                expect_holder=None,
                number=1,
                first_input={"key": "p22:cr1", "kind": "steer", "sender": "ses-primary", "body": "boot", "delivery": "steer"},
                caller="ses-primary",
                env={"OPENCODE_SESSION_ID": "ses-primary"},
                now=130.0,
            )
        with store.write("state") as tx:
            _mark_passed(tx, rc1["seat_input"], passed_to="cc-crash", passed_seq=1)
            assert sessions.owes_work(tx, "cc-crash") is True
        with store.write(seat_write_modules()) as tx:
            sessions.seat(
                tx,
                seat="program:[ap:P22CR2]",
                session="cc-crash-2",
                expect_holder="cc-crash",
                first_input={"key": "p22:cr2", "kind": "steer", "sender": "ses-primary", "body": "boot2", "delivery": "steer"},
                caller="ses-primary",
                env={"OPENCODE_SESSION_ID": "ses-primary"},
                handoff_close_outgoing=False,
                now=135.0,
            )
        with store.write("state") as tx:
            assert sessions.owes_work(tx, "cc-crash") is False
            ev_cr = _read_deadline_claim_evidence(
                tx,
                {"id": 99998, "kind": "ring"},
                {"id": 99998, "kind": "ring", "key": "deadline:cc-crash:1", "wake": "at:200.0"},
                claim_ts=136.0,
            )
            assert ev_cr is not None and ev_cr["uncovered"] == []
        assert room.session_owes_work("cc-crash")["data"]["owes_work"] is False
        assert "cc-crash" not in {item["id"] for item in room.wake_candidates()["items"]}

        # 4. Displaced former role:primary with a direct personal message (id != seat_input) STILL owes work.
        with store.write("state") as tx:
            _seed_session(
                tx,
                "cc-old-prim",
                engine="claude",
                role="manager",
                seat="role:primary",
                seat_number=1,
                holds_seat=0,
                covered_seq=1,
                pid=91005,
                pid_start=15,
                boot_id="boot-p22",
            )
            m_direct = int(
                tx.execute(
                    """INSERT INTO messages (
                        key, kind, sender, "to", body, wake, delivery, created_at, state,
                        passed_to, claims, passed_at, passed_seq
                    ) VALUES (
                        'p22:direct-prim', 'steer', 'ses-primary', 'cc-old-prim', 'personal note',
                        'now', 'steer', 140.0, 'passed', 'cc-old-prim', 1, 141.0, 2
                    )"""
                ).lastrowid
            )
            assert sessions.owes_work(tx, "cc-old-prim") is True
            ev_prim = _read_deadline_claim_evidence(
                tx,
                {"id": 99997, "kind": "ring"},
                {"id": 99997, "kind": "ring", "key": "deadline:cc-old-prim:1", "wake": "at:200.0"},
                claim_ts=142.0,
            )
            assert ev_prim is not None and ev_prim["uncovered"] == [f"M-{m_direct}"]

        # 5. Displaced Neon holder's sessions.stop guard excludes carried-away seat mail.
        with store.write("state") as tx:
            _seed_session(
                tx,
                "agy-c1",
                engine="antigravity",
                role="conductor",
                program="[ap:P22NEO]",
                seat="program:[ap:P22NEO]",
                seat_number=1,
                holds_seat=0,
                generation=1,
                binding_secret="sec-agy-c1",
                covered_seq=1,
                pid=91006,
                pid_start=16,
                boot_id="boot-p22",
            )
            m_agy_direct = int(
                tx.execute(
                    """INSERT INTO messages (
                        key, kind, sender, "to", body, wake, delivery, created_at, state,
                        passed_to, claims, passed_at, passed_seq
                    ) VALUES (
                        'p22:agy:direct', 'steer', 'ses-primary', 'agy-c1', 'direct',
                        'now', 'steer', 150.0, 'passed', 'agy-c1', 1, 151.0, 2
                    )"""
                ).lastrowid
            )
            tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, wake, delivery, created_at, state,
                    passed_to, claims, passed_at, passed_seq
                ) VALUES (
                    'p22:agy:seat', 'steer', 'ses-primary', 'program:[ap:P22NEO]', 'carried seat mail',
                    'now', 'steer', 152.0, 'passed', 'agy-c1', 1, 153.0, 3
                )"""
            )
        agy_stop = sessions.stop(
            store,
            caller="agy-c1",
            covers=m_agy_direct,
            kind="done",
            close=True,
            env={
                "AGY_CONTEXT_EXECUTION_ID": "agy-c1",
                "AGY_CONTEXT_GENERATION": "1",
                "AGY_CONTEXT_BINDING": "sec-agy-c1",
            },
            now=155.0,
        )
        assert agy_stop["changed"] is True

        # 6. EXPLAIN QUERY PLAN uses idx_messages_owes_work with zero table scan and zero temp B-tree.
        eqp_displaced = [
            r["detail"]
            for r in store.read(
                'EXPLAIN QUERY PLAN SELECT id, kind, "to", state, passed_seq FROM messages '
                "WHERE passed_to = ? AND state = 'passed' "
                "  AND (sender IS NULL OR sender != 'job:oc-base-warm') "
                '  AND passed_seq > ? AND "to" != ? AND id != ? '
                "ORDER BY passed_seq ASC LIMIT ?",
                ("cc-c1", 1, "program:[ap:P22PRG]", r1["seat_input"], 1),
            )
        ]
        eqp_wake = [
            r["detail"]
            for r in store.read(
                "EXPLAIN QUERY PLAN SELECT DISTINCT s.* FROM messages AS m INDEXED BY idx_messages_owes_work "
                "JOIN sessions AS s ON s.id = m.passed_to "
                "WHERE m.state = 'passed' AND (m.sender IS NULL OR m.sender != 'job:oc-base-warm') "
                "AND m.passed_seq > s.covered_seq "
                "AND NOT (s.seat IS NOT NULL AND s.seat_number IS NOT NULL AND s.holds_seat = 0 "
                'AND (m."to" = s.seat OR (s.seat_input IS NOT NULL AND m.id = s.seat_input)))'
            )
        ]
        joined_disp = " | ".join(eqp_displaced)
        assert "SEARCH messages USING INDEX idx_messages_owes_work" in joined_disp
        assert "USE TEMP B-TREE" not in joined_disp

        joined_wake = " | ".join(eqp_wake)
        assert "USING INDEX idx_messages_owes_work" in joined_wake
        assert "SEARCH s USING INDEX" in joined_wake
        assert "SCAN s " not in joined_wake
    finally:
        store.close()



