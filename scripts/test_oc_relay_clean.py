"""Destination 2 Unit 8 O5 real-boundary red tests for `scripts/oc_relay.py` (15-s15:325, :328, :335)."""
from __future__ import annotations

import argparse
import io
import json
import subprocess
import time
from contextlib import redirect_stdout
from pathlib import Path

import pytest

import oc_client
import oc_relay as R
import oc_seat
import oc_seat_posture
from engine.dev_roots.schema import ensure as ensure_dev_roots
from engine.msg import vocab
from engine.msg.store import Mail
from engine.relay.schema import ensure as ensure_relay
from engine.relay.store import RelayLegacyFormat, RelayStore
from engine.room import Room
from engine.state import messages as state_messages
from engine.state.schema import ensure as ensure_state
from engine.store import Store
from engine.supervision.schema import ensure as ensure_supervision

SERIES = "[ap:SERCLN]"
PROGRAM = "[ap:PRGCLN]"
PROMPT_AP = "[ap:PRMCLN]"
LEG1_SOCK = "[ap:LEG1CK]"
UNIT_AP = "U8"
COND1 = "ses_cond_clean_1"
COND2 = "ses_cond_clean_2"
TEST_AGENT = "quick-ds41opendesign-flash"

STANDING_PROMPT = """# Standing prompt

- S1 [binding]: Keep everything in the one store.

```yaml
pieces:
  - id: P1
    risk: low
    route: null
    after: []
    touches: [a.py]
    tests: []
    size: {calls: 10, land_by: 20}
    done_when:
      - id: P1-check
        kind: review
        text: reviewed
series:
  allowed_paths: [a.py]
  acceptance_files: []
  tests: {paths: [], run: "true"}
  push: none
```
"""


def _init_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Relay Test"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "relay@test.invalid"], cwd=path, check=True)
    (path / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.py"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()


def _commit_change(path: Path, filename: str = "a.py", content: str = "x = 2\n") -> str:
    (path / filename).write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", filename], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", f"update {filename}"], cwd=path, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()


def _open_full_store(tmp_path: Path) -> Store:
    from engine.desk.schema import ensure as ensure_desk
    from engine.purge.schema import ensure as ensure_purge
    from engine.refusals.schema import ensure as ensure_refusals

    db_path = tmp_path / "engine" / "engine.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = Store.open(db_path, create=True)
    ensure_state(store)
    ensure_supervision(store)
    ensure_purge(store)
    ensure_desk(store)
    ensure_refusals(store)
    ensure_dev_roots(store)
    ensure_relay(store)
    return store


def _seed_program_and_conductor(store: Store, *, cond_sid: str = COND1, program: str = PROGRAM) -> None:
    now = time.time()
    seat = f"program:{program}"
    with store.write("state") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO programs(id, kind, title, started_at, started_by, excluded_families, lifecycle) "
            "VALUES (?, 'full', 'Test Program', ?, 'test', '[]', 'open')",
            (program, now),
        )
        tx.execute(
            "INSERT OR REPLACE INTO sessions("
            "id, engine, program, program_kind, role, seat, holds_seat, covered_seq, close_on_done, generation, started_at"
            ") VALUES (?, 'opencode', ?, 'program', 'conductor', ?, 1, 0, 0, 1, ?)",
            (cond_sid, program, seat, now),
        )


def _handoff_conductor(store: Store, old_sid: str, new_sid: str, *, program: str = PROGRAM) -> None:
    now = time.time()
    seat = f"program:{program}"
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = ?", (old_sid,))
        tx.execute(
            "INSERT OR REPLACE INTO sessions("
            "id, engine, program, program_kind, role, seat, holds_seat, covered_seq, close_on_done, generation, started_at"
            ") VALUES (?, 'opencode', ?, 'program', 'conductor', ?, 1, 0, 0, 1, ?)",
            (new_sid, program, seat, now),
        )


def _seed_series(store: Store, tmp_path: Path, *, record_format: int = 3, round_mode: bool = True) -> tuple[str, Path, Path]:
    wt = tmp_path / "wt"
    scratch = tmp_path / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    base_sha = _init_git_repo(wt)
    digest = R.prompt_sha256(STANDING_PROMPT)
    parsed = R.parse_piece_block(STANDING_PROMPT)
    header = {
        "program": PROGRAM,
        "unit": UNIT_AP,
        "series": 1,
        "leg": 1,
        "role": "step-down implementer",
        "pieces": ["P1"],
        "standing_prompt": {"ap": PROMPT_AP, "sha256": digest},
        "clause": "[ap:CLAUSE]",
        "ruling": None,
    }
    writer = RelayStore(store)
    writer.create_series(
        SERIES,
        program_ap=PROGRAM,
        unit_ap=UNIT_AP,
        series_num=1,
        clause_ap="[ap:CLAUSE]",
        first_header=header,
        standing_prompt_ap=PROMPT_AP,
        standing_prompt_sha256=digest,
        worktree_path=str(wt),
        scratch_path=str(scratch),
        branch="main",
        base_sha=base_sha,
        head_sha=base_sha,
        credited_head_sha=base_sha,
        record_format=3,
        options={
            "worktree": str(wt),
            "scratch": str(scratch),
            "legs": 4,
            "round": round_mode,
            "audit": None,
            "lump": None,
            "lump_with": None,
            "overlap": False,
            "then": "",
        },
        cast={
            "step_down": [TEST_AGENT],
            "step_up": [],
            "piece_check": [],
            "implementer": None,
            "finder": None,
            "adjudicator": None,
        },
        plan_series=parsed["series"],
        pieces=parsed["pieces"],
        standing_lines=R.stored_standing(R.standing_lines(STANDING_PROMPT)),
        initial_git={"status": "available", "detail": ""},
        initial_leg={
            "leg_num": 1,
            "socket_ap": LEG1_SOCK,
            "header": header,
            "status": "prepared",
            "role": "step-down implementer",
            "assigned_pieces": ["P1"],
            "base_sha": base_sha,
        },
    )
    if record_format in (1, 2):
        with store.write("relay") as tx:
            tx.execute("UPDATE relay_series SET record_format = ? WHERE series_ap = ?", (record_format, SERIES))
    return base_sha, wt, scratch


class _MemoryWorkflowyRuntime(R.Runtime):
    """Real Runtime using real Store/Room/oc_seat/oc_ring/Mail, with in-memory Workflowy notes only."""

    def __init__(self, store: Store, *, env: dict[str, str], notes: dict[str, tuple[str, str]] | None = None):
        super().__init__(store=store, room=Room.over(store), env=env)
        self.notes: dict[str, tuple[str, str]] = dict(notes or {})
        self._seq = 0
        self.captures: list[tuple[str, str, str]] = []

    def read(self, handle: str) -> tuple[str, str]:
        if handle not in self.notes:
            raise KeyError(f"missing Workflowy note {handle}")
        return self.notes[handle]

    def children(self, handle: str) -> list[dict]:
        return []

    def capture(self, parent: str, name: str, note: str) -> str:
        self._seq += 1
        ap = f"[ap:CAP{self._seq:04d}]"
        self.notes[ap] = (name, note)
        self.captures.append((parent, name, note))
        return ap

    def append(self, handle: str, text: str, separator: str = "\n\n") -> None:
        name, old = self.notes.get(handle, ("", ""))
        self.notes[handle] = (name, old + separator + text if old else text)

    def create_dock(self, parent: str, topic: str, description: str) -> str:
        self._seq += 1
        ap = f"[ap:DCK{self._seq:04d}]"
        self.notes[ap] = (topic, description)
        return ap

    def replace_slots(self, handle: str, replacements: dict[str, str]) -> int:
        name, old = self.notes[handle]
        new = old
        matched = 0
        for token, value in replacements.items():
            if token in new:
                matched += new.count(token)
                new = new.replace(token, value)
        self.notes[handle] = (name, new)
        return matched


def _stub_opencode_leaf(monkeypatch):
    """Stub only the OpenCode HTTP transport leaves while running real choose_seat/dispatch_two_tx/close_session."""
    created: list[str] = []
    interrupted: list[str] = []

    def fake_create_session(**kwargs):
        sid = f"ses_oc_stage_{len(created) + 1}"
        created.append(sid)
        return {"id": sid}

    def fake_interrupt(sid: str):
        interrupted.append(sid)
        return (200, {})

    def fake_choose_seat(**kwargs):
        agent = kwargs.get("agent") or TEST_AGENT
        return oc_seat_posture.SeatChoice(
            agent=agent,
            model="opendesign/deepseek-v4.1-flash",
            variant=None,
            pool="opendesign",
            pool_read=None,
            passed_over=(),
            ladder="helpers",
            rung="ds41opendesign-flash",
        )

    monkeypatch.setattr(oc_client, "oc_create_session", fake_create_session)
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))
    monkeypatch.setattr(oc_client, "oc_interrupt", fake_interrupt)
    monkeypatch.setattr(oc_seat_posture, "choose_seat", fake_choose_seat)
    return created, interrupted


def _mark_ring_passed(store: Store, *, seat: str, target_mid: int) -> int:
    wake = f"covered:{int(target_mid)}"
    now = time.time()
    with store.write("state") as tx:
        row = tx.execute(
            'SELECT id FROM messages WHERE "to" = ? AND wake = ? AND kind = \'ring\' ORDER BY id ASC LIMIT 1',
            (seat, wake),
        ).fetchone()
        assert row is not None, f"no ring row found for to={seat!r} wake={wake!r}"
        rid = int(row["id"])
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_at = ?, passed_to = ? WHERE id = ?",
            (now, seat, rid),
        )
        return rid


# ------------------------------------------------------------------ 10 named red tests (15-s15:325, :328, :335)


def test_step_start_one_ring_to_program_seat(tmp_path, monkeypatch):
    """step starts a stage via dispatch_two_tx, records ONE M1 + ONE ring to program:[ap:P], refuses non-holder."""
    store = _open_full_store(tmp_path)
    _seed_program_and_conductor(store, cond_sid=COND1)
    _seed_series(store, tmp_path)
    created, _ = _stub_opencode_leaf(monkeypatch)
    seat = f"program:{PROGRAM}"

    # Non-seat-holder is refused before starting anything.
    now = time.time()
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions(id, engine, program, program_kind, role, holds_seat, covered_seq, close_on_done, generation, started_at) "
            "VALUES ('ses_intruder', 'opencode', ?, 'program', 'worker', 0, 0, 0, 1, ?)",
            (PROGRAM, now),
        )
    bad_rt = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": "ses_intruder"})
    with R.RelayRun(SERIES, store=store) as run:
        with pytest.raises(R.RelayError) as exc_info:
            R.step_series(run, bad_rt)
        assert getattr(exc_info.value, "code", None) == "not_seat_holder"
    assert created == []

    # Seated Conductor calls step_series: starts ONE session, ONE M1, ONE ring addressed to program:[ap:P].
    rt = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": COND1})
    with R.RelayRun(SERIES, store=store) as run:
        res = R.step_series(run, rt)
        state = run.read()

    assert res["state"] == "waiting"
    assert len(created) == 1
    sid = created[0]
    leg = state["legs"][0]
    assert leg["phase"] == "running"
    assert leg["session"] == sid
    m1_id = leg["m1_message_id"]
    assert isinstance(m1_id, int) and m1_id >= 1

    room = Room.over(store)
    m1_ans = room.message_by_key(f"relay:{SERIES}:leg1:attempt1")
    assert m1_ans["ok"] is True
    assert m1_ans["data"]["id"] == m1_id
    assert m1_ans["data"]["to"] == sid

    rings_ans = room.rings(waiter=seat)
    assert rings_ans["ok"] is True
    matching = [item for item in rings_ans["items"] if item["wake"] == f"covered:{m1_id}"]
    assert len(matching) == 1
    assert matching[0]["to"] == seat
    assert matching[0]["state"] == "waiting"
    store.close()


def test_crash_after_m1_before_relay_record_recovers_by_key(tmp_path, monkeypatch):
    """If a crash occurs after M1 is stored and before RelayStore attach, next step recovers by key with zero new starts."""
    store = _open_full_store(tmp_path)
    _seed_program_and_conductor(store, cond_sid=COND1)
    _seed_series(store, tmp_path)
    created, _ = _stub_opencode_leaf(monkeypatch)
    room = Room.over(store)
    seat = f"program:{PROGRAM}"
    m1_key = f"relay:{SERIES}:leg1:attempt1"

    # Simulate Tx 1 + Tx 2 completing, followed by crash BEFORE RelayStore.attach_stage_session.
    dispatched = oc_seat.dispatch_two_tx(
        store=store,
        room=room,
        engine="opencode",
        role="relay-leg",
        program=PROGRAM,
        socket=LEG1_SOCK,
        body="leg 1 work",
        m1_key=m1_key,
        delivery="steer",
        model="opendesign/deepseek-v4.1-flash",
        agent=TEST_AGENT,
        no_wait=True,
        env={"OPENCODE_SESSION_ID": COND1},
        ring_to=seat,
        require_seat=seat,
    )
    assert len(created) == 1
    original_sid = dispatched["session"]
    original_m1 = dispatched["message_id"]

    # Verify relay_legs still has NULL session_id and m1_message_id (crash cut).
    before = R.read_series(SERIES, store=store)["legs"][0]
    assert before["session"] is None
    assert before["m1_message_id"] is None

    # Next step recovers M1 by key and attaches without creating a second session.
    rt = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": COND1})
    with R.RelayRun(SERIES, store=store) as run:
        res = R.step_series(run, rt)
        after = run.read()["legs"][0]

    assert res["state"] == "waiting"
    assert len(created) == 1  # zero second session created!
    assert after["session"] == original_sid
    assert after["m1_message_id"] == original_m1
    assert after["phase"] == "running"
    store.close()


def test_release_needs_ring_and_typed_row_not_stop_kind(tmp_path, monkeypatch):
    """A stage never releases while its ring is waiting; release happens ONLY on passed ring + committed typed hand-up."""
    store = _open_full_store(tmp_path)
    _seed_program_and_conductor(store, cond_sid=COND1)
    base_sha, wt, _ = _seed_series(store, tmp_path, round_mode=True)
    _stub_opencode_leaf(monkeypatch)
    seat = f"program:{PROGRAM}"

    notes = {
        LEG1_SOCK: ("Leg 1", "# Leg 1\n\n## Result\nDone."),
        PROMPT_AP: ("Standing prompt", STANDING_PROMPT),
    }
    rt = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": COND1}, notes=notes)
    with R.RelayRun(SERIES, store=store) as run:
        res1 = R.step_series(run, rt)
        assert res1["state"] == "waiting"
        m1_id = res1["m1_message_id"]

        # Worker commits code + typed relay_leg_handups row BEFORE ring has passed.
        head_sha = _commit_change(wt, "a.py", "x = 42\n")
        run.writer.record_handup(
            SERIES, 1,
            landing="done",
            confidence="high",
            flag="none",
            head_sha=head_sha,
            base_sha=base_sha,
            leg_status="held",
            pieces_done=["P1"],
        )

        # Ring is still waiting -> step MUST NOT release even with typed hand-up committed!
        res2 = R.step_series(run, rt)
        assert res2["state"] == "waiting"
        assert res2["waiting_on_message_id"] == m1_id
        assert run.read()["legs"][0]["phase"] == "running"
        assert run.read()["done"] == []

        # Mark the ring passed -> next step releases, credits P1, builds prescreen, finishes series_done!
        _mark_ring_passed(store, seat=seat, target_mid=m1_id)
        res3 = R.step_series(run, rt)
        final_state = run.read()

    assert res3["state"] == "terminal"
    assert res3["code"] == 0
    assert final_state["done"] == ["P1"]
    assert final_state["state"] == "series_done"
    assert final_state["outcome"]["reason"] == "series_done"
    store.close()


def test_back_once_by_key_across_handoff(tmp_path, monkeypatch):
    """At most ONE keyed BACK steer per attempt across Conductor handoff; passed BACK ring with no row marks failed."""
    store = _open_full_store(tmp_path)
    _seed_program_and_conductor(store, cond_sid=COND1)
    _seed_series(store, tmp_path)
    _stub_opencode_leaf(monkeypatch)
    seat = f"program:{PROGRAM}"
    room = Room.over(store)

    rt1 = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": COND1})
    with R.RelayRun(SERIES, store=store) as run:
        started = R.step_series(run, rt1)
        m1_id = started["m1_message_id"]
        worker_sid = started["session"]

        # Ring on M1 passes with NO committed relay_leg_handups row -> Conductor 1 sends ONE keyed BACK.
        _mark_ring_passed(store, seat=seat, target_mid=m1_id)
        back_res = R.step_series(run, rt1)
        assert back_res["state"] == "waiting"
        back_mid = back_res["back_message_id"]
        assert isinstance(back_mid, int) and back_mid != m1_id

        back_key = f"relay-back:{SERIES}:leg1:attempt1"
        back_ring_key = vocab.namespace_key("ring", seat, f"relay-back-ring:{SERIES}:leg1:attempt1")
        assert room.message_by_key(back_key)["data"]["id"] == back_mid
        assert room.message_by_key(back_key)["data"]["to"] == worker_sid
        back_ring = room.message_by_key(back_ring_key)["data"]
        assert back_ring["to"] == seat
        assert back_ring["wake"] == f"covered:{back_mid}"

        # Handoff Conductor seat from COND1 -> COND2.
        _handoff_conductor(store, COND1, COND2)
        rt2 = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": COND2})

        # While BACK ring is still waiting, Conductor 2 waits and sends zero additional BACK messages.
        still_waiting = R.step_series(run, rt2)
        assert still_waiting["state"] == "waiting"
        assert still_waiting["waiting_on_message_id"] == back_mid

        # BACK ring passes STILL with no committed hand-up -> Conductor 2 marks stage failed and stops cleanly.
        _mark_ring_passed(store, seat=seat, target_mid=back_mid)
        failed_res = R.step_series(run, rt2)
        final_state = run.read()

    assert failed_res["state"] == "terminal"
    assert failed_res["code"] == 3
    assert final_state["legs"][0]["phase"] == "failed"
    assert final_state["outcome"]["reason"] == "check_failed: missing_handup"
    # Exactly ONE BACK steer message exists for this attempt across the handoff.
    rows = store.read("SELECT id FROM messages WHERE key = ?", (back_key,))
    assert len(rows) == 1
    store.close()


def test_legacy_format_refused_by_step(tmp_path, monkeypatch):
    """step and resume refuse format-1/2 series with code='legacy_format'; status keeps terminal history readable."""
    store = _open_full_store(tmp_path)
    _seed_program_and_conductor(store, cond_sid=COND1)
    _seed_series(store, tmp_path, record_format=1)
    created, _ = _stub_opencode_leaf(monkeypatch)
    rt = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": COND1})

    with R.RelayRun(SERIES, store=store) as run:
        with pytest.raises(RelayLegacyFormat) as step_exc:
            R.step_series(run, rt)
        assert step_exc.value.code == "legacy_format"
        assert created == []

        with pytest.raises(RelayLegacyFormat) as res_exc:
            R.resume_admission(run.read(), argparse.Namespace(orders=[], ruling=None, acceptance_changed=[], audit_deferred=False), rt)
        assert res_exc.value.code == "legacy_format"

    # Terminal format-1 series remains readable in `status`.
    RelayStore(store).finish_series(SERIES, state="series_done", outcome_code=0, outcome_reason="series_done")
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = R.status(argparse.Namespace(series=SERIES, json=True), store=store)
    assert rc == 0
    data = json.loads(buf.getvalue())
    assert data["series"] == SERIES
    assert data["record_format"] == 1
    assert data["outcome"]["reason"] == "series_done"
    store.close()


def test_artifacts_from_dev_roots_no_oc_dev_artifacts(tmp_path):
    """`oc.sh relay artifacts` reads Room.dev_roots + Room.program directly without importing oc_dev_artifacts."""
    store = _open_full_store(tmp_path)
    _seed_program_and_conductor(store, cond_sid=COND1)
    _seed_series(store, tmp_path)
    scratch_path = str((tmp_path / "scratch" / "relay" / "SERCLN").resolve())
    with store.write("dev_roots") as tx:
        tx.execute(
            "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) "
            "VALUES (?, ?, 'scratch', NULL, 'active', ?, '2026-12-15T00:00:00Z')",
            (scratch_path, PROGRAM, COND1),
        )

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = R.artifacts(argparse.Namespace(program=PROGRAM, series=None, json=True), store=store)
    assert rc == 0
    payload = json.loads(buf.getvalue())
    assert len(payload["roots"]) == 1
    row = payload["roots"][0]
    assert row["program"] == PROGRAM
    assert row["kind"] == "scratch"
    assert row["root_path"] == scratch_path
    assert row["state"] == "active"
    assert row["program_lifecycle"] == "open"

    src = Path(R.__file__).read_text(encoding="utf-8")
    assert "oc_dev_artifacts" not in src
    assert "oc_seal_status" not in src
    store.close()


def test_no_read_landing_no_sqlite_master_no_fallback_loop(tmp_path):
    """Verify retired imports/helpers/loops are gone across all 7 relay files and read_staged_prescreen fails closed."""
    scripts_dir = Path(R.__file__).resolve().parent
    assert not (scripts_dir / "engine" / "relay" / "migrate.py").exists()

    relay_files = [
        scripts_dir / "engine" / "relay" / "__init__.py",
        scripts_dir / "engine" / "relay" / "schema.py",
        scripts_dir / "engine" / "relay" / "store.py",
        scripts_dir / "oc_relay_marker.py",
        scripts_dir / "relay_file_records.py",
        scripts_dir / "relay_piece_checks.py",
        scripts_dir / "oc_relay.py",
    ]
    banned = (
        "oc_landing",
        "read_landing",
        "sqlite_master",
        "start_with_fallback",
        "engine.relay.migrate",
        "conductor_bookkeeping",
        "oc_meta",
        "oc_seal_status",
        "proc_witness",
        "OC_USAGE_DB",
        "time.sleep",
        "stop_kind",
    )
    for path in relay_files:
        text = path.read_text(encoding="utf-8")
        for token in banned:
            assert token not in text, f"banned token {token!r} found in {path}"

    # read_staged_prescreen returns None ONLY on FileNotFoundError and raises on corrupt JSON or other OSError.
    missing = tmp_path / "does-not-exist.json"
    assert R.read_staged_prescreen(missing) is None

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError):
        R.read_staged_prescreen(corrupt)

    directory_as_file = tmp_path / "dir_manifest"
    directory_as_file.mkdir()
    with pytest.raises(OSError):
        R.read_staged_prescreen(directory_as_file)


def test_stage_attaches_only_m1_target_loser_closes_own(tmp_path, monkeypatch):
    """Overlapping step race: loser sees M1.to != own started session, attaches nothing, and closes own idle session (I-8)."""
    store = _open_full_store(tmp_path)
    _seed_program_and_conductor(store, cond_sid=COND1)
    _seed_series(store, tmp_path)
    created, interrupted = _stub_opencode_leaf(monkeypatch)
    room = Room.over(store)
    seat = f"program:{PROGRAM}"
    m1_key = f"relay:{SERIES}:leg1:attempt1"

    # Winner A already created S_winner and committed M1 keyed m1_key (to=S_winner).
    winner = oc_seat.dispatch_two_tx(
        store=store,
        room=room,
        engine="opencode",
        role="relay-leg",
        program=PROGRAM,
        socket=LEG1_SOCK,
        body="winner leg 1",
        m1_key=m1_key,
        delivery="steer",
        model="opendesign/deepseek-v4.1-flash",
        agent=TEST_AGENT,
        no_wait=True,
        env={"OPENCODE_SESSION_ID": COND1},
        ring_to=seat,
        require_seat=seat,
    )
    winner_sid = winner["session"]
    winner_m1 = winner["message_id"]

    # Simulate Loser B racing past pre-Tx-1 check: create S_loser in sessions table and have dispatch_two_tx return S_loser
    # while Room.message_by_key(m1_key) authoritatively points to winner_sid.
    loser_sid = "ses_oc_loser_race"
    now = time.time()
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions(id, engine, program, program_kind, role, holds_seat, covered_seq, live_state, close_on_done, generation, started_at) "
            "VALUES (?, 'opencode', ?, 'program', 'relay-leg', 0, 0, 'running', 0, 1, ?)",
            (loser_sid, PROGRAM, now),
        )

    def racing_dispatch_two_tx(**kwargs):
        return {"session": loser_sid, "message_id": winner_m1, "key": m1_key, "ring_id": None, "deduped": False}

    monkeypatch.setattr(oc_seat, "dispatch_two_tx", racing_dispatch_two_tx)

    # Bypass Runtime.start_stage's initial room.message_by_key hit once so Loser B actually enters the race branch.
    orig_by_key = room.message_by_key
    calls = {"n": 0}

    def race_message_by_key(key: str, **kwargs):
        if key == m1_key and calls["n"] == 0:
            calls["n"] += 1
            return {"ok": False, "error": {"code": "not_found", "message": "not yet visible"}}
        return orig_by_key(key, **kwargs)

    monkeypatch.setattr(room, "message_by_key", race_message_by_key)

    rt = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": COND1})
    rt.room = room
    with R.RelayRun(SERIES, store=store) as run:
        outcome = rt.start_stage(
            run=run,
            series=SERIES,
            program=PROGRAM,
            stage_kind="leg",
            stage_key=1,
            stage_name="leg1",
            attempt_num=1,
            role="relay-leg",
            socket=LEG1_SOCK,
            body="loser leg 1",
            agent=TEST_AGENT,
        )
        leg_after = run.read()["legs"][0]

    assert outcome["conflict"] is True
    assert outcome["closed_loser"] == loser_sid
    assert outcome["session"] == winner_sid
    # Loser attached NOTHING to relay_legs.
    assert leg_after["session"] is None
    assert leg_after["m1_message_id"] is None
    # Loser's own idle session was stopped through the rev 5 §4.1 stop door
    # ([ap:40QKKD] rev 5 §2.1/§2.2/§4.1: close_requested_at retired from Room.session;
    # live_state='stopped', ended_by_act=True, and engine interrupt invoked).
    loser_row = room.session(loser_sid, live=False)["data"]
    assert loser_row["live_state"] == "stopped"
    assert loser_row["ended_by_act"] is True
    assert "close_requested_at" not in loser_row
    assert loser_sid in interrupted
    store.close()


def test_back_without_ring_completed_by_next_step(tmp_path, monkeypatch):
    """Retry rule (15-s15:74): crash after BACK recorded and before BACK ring is completed first by next step."""
    store = _open_full_store(tmp_path)
    _seed_program_and_conductor(store, cond_sid=COND1)
    _seed_series(store, tmp_path)
    _stub_opencode_leaf(monkeypatch)
    seat = f"program:{PROGRAM}"
    room = Room.over(store)

    rt = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": COND1})
    with R.RelayRun(SERIES, store=store) as run:
        started = R.step_series(run, rt)
        worker_sid = started["session"]

        # Simulate crash after BACK steer + RelayStore.record_stage_back, BEFORE BACK ring was recorded.
        back_key = f"relay-back:{SERIES}:leg1:attempt1"
        back_msg, _ = Mail(store).send(
            kind="steer",
            delivery="steer",
            key=back_key,
            to=worker_sid,
            record=LEG1_SOCK,
            body="BACK before crash",
            env={"OPENCODE_SESSION_ID": COND1},
        )
        back_mid = int(back_msg["id"])
        run.writer.record_stage_back(
            SERIES, stage_kind="leg", stage_key=1, attempt_num=1, back_message_id=back_mid, reason="missing_handup",
        )
        back_ring_key = vocab.namespace_key("ring", seat, f"relay-back-ring:{SERIES}:leg1:attempt1")
        assert room.message_by_key(back_ring_key)["ok"] is False

        # Next step (even after Conductor handoff) completes the missing BACK ring FIRST without a second BACK steer.
        _handoff_conductor(store, COND1, COND2)
        rt2 = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": COND2})
        res = R.step_series(run, rt2)

    assert res["state"] == "waiting"
    assert res["back_message_id"] == back_mid
    ring_ans = room.message_by_key(back_ring_key)
    assert ring_ans["ok"] is True
    assert ring_ans["data"]["to"] == seat
    assert ring_ans["data"]["wake"] == f"covered:{back_mid}"
    assert ring_ans["data"]["state"] == "waiting"
    # Zero duplicate BACK steers sent.
    assert len(store.read("SELECT id FROM messages WHERE key = ?", (back_key,))) == 1
    store.close()


def test_no_record_kind_or_activity_log_in_unit_8():
    """Unit 8 relay code has zero record_kind, zero activity-YYYY-MM.jsonl, and zero tx.event( calls."""
    scripts_dir = Path(R.__file__).resolve().parent
    relay_files = [
        scripts_dir / "engine" / "relay" / "__init__.py",
        scripts_dir / "engine" / "relay" / "schema.py",
        scripts_dir / "engine" / "relay" / "store.py",
        scripts_dir / "oc_relay_marker.py",
        scripts_dir / "relay_file_records.py",
        scripts_dir / "relay_piece_checks.py",
        scripts_dir / "oc_relay.py",
    ]
    for path in relay_files:
        text = path.read_text(encoding="utf-8")
        assert "record_kind" not in text, f"record_kind found in {path}"
        assert "activity-YYYY-MM.jsonl" not in text, f"activity-YYYY-MM.jsonl found in {path}"
        assert "tx.event(" not in text, f"tx.event( found in {path}"


# ------------------------------------------------------------------ Unit 8 Chain 1 Chunk C (WO-13, WO-15, WO-19)


def test_cancel_requested_on_active_leg_back_and_audit_settles_cancelled(tmp_path, monkeypatch):
    """WO-13: cancel() on active running leg, BACK leg, or active audit settles cleanly as 'cancelled'."""
    seat = f"program:{PROGRAM}"
    env = {"OPENCODE_SESSION_ID": COND1}

    # Case 1: Active running leg cancelled before hand-up.
    s1 = _open_full_store(tmp_path / "case1")
    _seed_program_and_conductor(s1, cond_sid=COND1)
    _seed_series(s1, tmp_path / "case1")
    _stub_opencode_leaf(monkeypatch)
    rt1 = _MemoryWorkflowyRuntime(s1, env=env)
    with R.RelayRun(SERIES, store=s1) as run:
        started = R.step_series(run, rt1)
        m1_id = started["m1_message_id"]
        assert R.cancel(argparse.Namespace(series=SERIES), runtime=rt1, store=s1, env=env) == 0
        _mark_ring_passed(s1, seat=seat, target_mid=m1_id)
        res = R.step_series(run, rt1)
        final1 = run.read()
    assert res["state"] == "terminal"
    assert final1["state"] == "cancelled"
    assert final1["outcome"]["reason"] == "cancelled"
    assert final1["legs"][0]["phase"] != "failed"
    s1.close()

    # Case 2: Active BACK leg cancelled before hand-up.
    s2 = _open_full_store(tmp_path / "case2")
    _seed_program_and_conductor(s2, cond_sid=COND1)
    _seed_series(s2, tmp_path / "case2")
    _stub_opencode_leaf(monkeypatch)
    rt2 = _MemoryWorkflowyRuntime(s2, env=env)
    with R.RelayRun(SERIES, store=s2) as run:
        started = R.step_series(run, rt2)
        _mark_ring_passed(s2, seat=seat, target_mid=started["m1_message_id"])
        back_res = R.step_series(run, rt2)
        back_mid = back_res["back_message_id"]
        assert R.cancel(argparse.Namespace(series=SERIES), runtime=rt2, store=s2, env=env) == 0
        _mark_ring_passed(s2, seat=seat, target_mid=back_mid)
        res = R.step_series(run, rt2)
        final2 = run.read()
    assert res["state"] == "terminal"
    assert final2["state"] == "cancelled"
    assert final2["outcome"]["reason"] == "cancelled"
    assert final2["legs"][0]["phase"] != "failed"
    s2.close()

    # Case 3: Active audit stage (finder) cancelled before finder-complete.
    s3 = _open_full_store(tmp_path / "case3")
    _seed_program_and_conductor(s3, cond_sid=COND1)
    wt = tmp_path / "case3" / "wt"
    scratch = tmp_path / "case3" / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    base_sha = _init_git_repo(wt)
    digest = R.prompt_sha256(STANDING_PROMPT)
    parsed = R.parse_piece_block(STANDING_PROMPT)
    header = {
        "program": PROGRAM, "unit": UNIT_AP, "series": 1, "leg": 1,
        "role": "step-down implementer", "pieces": ["P1"],
        "standing_prompt": {"ap": PROMPT_AP, "sha256": digest},
        "clause": "[ap:CLAUSE]", "ruling": None,
    }
    RelayStore(s3).create_series(
        SERIES,
        program_ap=PROGRAM, unit_ap=UNIT_AP, series_num=1, clause_ap="[ap:CLAUSE]",
        first_header=header, standing_prompt_ap=PROMPT_AP, standing_prompt_sha256=digest,
        worktree_path=str(wt), scratch_path=str(scratch), branch="main",
        base_sha=base_sha, head_sha=base_sha, credited_head_sha=base_sha, record_format=3,
        options={
            "worktree": str(wt), "scratch": str(scratch), "legs": 4, "round": False,
            "audit": "[ap:AUDDCK]", "lump": None, "lump_with": None, "overlap": False, "then": "",
        },
        cast={
            "step_down": [TEST_AGENT], "step_up": [], "piece_check": [],
            "implementer": None, "finder": TEST_AGENT, "adjudicator": TEST_AGENT,
        },
        audit_sockets={"finder": "[ap:AFIND1]", "adjudicator": "[ap:AADJU1]"},
        plan_series=parsed["series"], pieces=parsed["pieces"],
        standing_lines=R.stored_standing(R.standing_lines(STANDING_PROMPT)),
        initial_git={"status": "available", "detail": ""},
        initial_leg={
            "leg_num": 1, "socket_ap": LEG1_SOCK, "header": header,
            "status": "prepared", "role": "step-down implementer",
            "assigned_pieces": ["P1"], "base_sha": base_sha,
        },
    )
    _stub_opencode_leaf(monkeypatch)
    notes = {
        LEG1_SOCK: ("Leg 1", "# Leg 1\n\n## Result\nDone."),
        PROMPT_AP: ("Standing prompt", STANDING_PROMPT),
        "[ap:AFIND1]": ("Finder", "base ‹relay:base› head ‹relay:head› pre ‹relay:prescreen›"),
        "[ap:AADJU1]": ("Adjudicator", "base ‹relay:base› head ‹relay:head› pre ‹relay:prescreen›"),
    }
    rt3 = _MemoryWorkflowyRuntime(s3, env=env, notes=notes)
    with R.RelayRun(SERIES, store=s3) as run:
        leg_start = R.step_series(run, rt3)
        head_sha = _commit_change(wt, "a.py", "x = 99\n")
        run.writer.record_handup(
            SERIES, 1, landing="done", confidence="high", flag="none",
            head_sha=head_sha, base_sha=base_sha, leg_status="held", pieces_done=["P1"],
        )
        _mark_ring_passed(s3, seat=seat, target_mid=leg_start["m1_message_id"])
        audit_start = R.step_series(run, rt3)
        assert audit_start["state"] == "waiting"
        assert audit_start["stage"] == "audit:finder:finder"
        finder_mid = audit_start["m1_message_id"]

        assert R.cancel(argparse.Namespace(series=SERIES), runtime=rt3, store=s3, env=env) == 0
        _mark_ring_passed(s3, seat=seat, target_mid=finder_mid)
        res = R.step_series(run, rt3)
        final3 = run.read()
    assert res["state"] == "terminal"
    assert final3["state"] == "cancelled"
    assert final3["outcome"]["reason"] == "cancelled"
    assert final3["audit_progress"].get("partial") is None
    s3.close()


def test_relay_wait_deduplicates_m1_and_back_ring_keys(tmp_path, monkeypatch):
    """WO-19: oc.sh relay wait during active M1 and active BACK leaves exactly ONE ring row in Room.rings."""
    store = _open_full_store(tmp_path)
    _seed_program_and_conductor(store, cond_sid=COND1)
    _seed_series(store, tmp_path)
    _stub_opencode_leaf(monkeypatch)
    seat = f"program:{PROGRAM}"
    env = {"OPENCODE_SESSION_ID": COND1}
    room = Room.over(store)

    rt = _MemoryWorkflowyRuntime(store, env=env)
    with R.RelayRun(SERIES, store=store) as run:
        started = R.step_series(run, rt)
        m1_id = started["m1_message_id"]

        # Active M1: calling relay wait deduplicates onto dispatch_two_tx's canonical ring:<seat>:<m1_id>.
        buf1 = io.StringIO()
        with redirect_stdout(buf1):
            rc1 = R.wait(argparse.Namespace(series=SERIES, json=True), store=store, env=env)
        assert rc1 == 0
        wait1 = json.loads(buf1.getvalue())
        assert wait1["ring"]["created"] is False
        assert wait1["ring"]["key"] == f"ring:{seat}:{m1_id}"
        m1_rings = [r for r in room.rings(waiter=seat)["items"] if r["wake"] == f"covered:{m1_id}"]
        assert len(m1_rings) == 1

        # Pass M1 ring with no hand-up -> step_series sends BACK + arms canonical BACK ring.
        _mark_ring_passed(store, seat=seat, target_mid=m1_id)
        back_res = R.step_series(run, rt)
        back_mid = back_res["back_message_id"]

        # Active BACK: calling relay wait deduplicates onto ensure_stage_back_ring's canonical BACK ring key.
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = R.wait(argparse.Namespace(series=SERIES, json=True), store=store, env=env)
        assert rc2 == 0
        wait2 = json.loads(buf2.getvalue())
        expected_back_key = vocab.namespace_key("ring", seat, f"relay-back-ring:{SERIES}:leg1:attempt1")
        assert wait2["ring"]["created"] is False
        assert wait2["ring"]["key"] == expected_back_key
        back_rings = [r for r in room.rings(waiter=seat)["items"] if r["wake"] == f"covered:{back_mid}"]
        assert len(back_rings) == 1
    store.close()


def test_all_dev_roots_pages_has_more_and_next_cursor(tmp_path):
    """WO-15 (relay hunk): _all_dev_roots pages Room.dev_roots via has_more/next_cursor and fails loudly on missing cursor."""
    store = _open_full_store(tmp_path)
    _seed_program_and_conductor(store, cond_sid=COND1)
    with store.write("dev_roots") as tx:
        for idx in range(205):
            tx.execute(
                "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) "
                "VALUES (?, ?, 'scratch', NULL, 'active', ?, '2026-12-15T00:00:00Z')",
                (f"/tmp/relay-paging-test/root-{idx:04d}", PROGRAM, COND1),
            )
    room = Room.over(store)
    rows = R._all_dev_roots(room, PROGRAM)
    assert len(rows) == 205
    assert rows[0]["root_path"] == "/tmp/relay-paging-test/root-0000"
    assert rows[-1]["root_path"] == "/tmp/relay-paging-test/root-0204"

    # Loud failure if has_more is True with missing next_cursor.
    class _BrokenRoom:
        def dev_roots(self, **_kwargs):
            return {"ok": True, "items": [{"root_path": "/tmp/a"}], "has_more": True, "next_cursor": None}

    with pytest.raises(R.RelayError, match="has_more without next_cursor"):
        R._all_dev_roots(_BrokenRoom(), PROGRAM)  # type: ignore[arg-type]
    store.close()


def test_start_stage_claude_prepares_cast_doctrine_and_fields(tmp_path, monkeypatch):
    """DD-02: Runtime.start_stage on Claude forwards prepare_launch_inputs cast doctrine, REPO cwd and effort."""
    import prompt_composer

    store = _open_full_store(tmp_path)
    try:
        _seed_program_and_conductor(store, cond_sid=COND1)
        _seed_series(store, tmp_path)

        monkeypatch.setattr(
            oc_seat_posture,
            "choose_seat",
            lambda **_kw: oc_seat_posture.SeatChoice(
                agent="opus55",
                model="anthropic/claude-opus-5-5",
                variant="high",
                pool=None,
                pool_read=None,
                passed_over=(),
                ladder="impl",
                rung="opus55",
            ),
        )
        host_calls: list[tuple[str, dict]] = []
        sid = "cc-22222222-3333-4444-5555-666666666666"

        class _RecordingClaudeHost:
            def call(self, method: str, **params):
                host_calls.append((method, dict(params)))
                with store.write("state") as tx:
                    tx.execute(
                        """INSERT INTO sessions (
                            id, engine, program, program_kind, socket, role,
                            model, requested_model, effort, generation,
                            boot_id, binding_sha256, run_dir, cwd,
                            holds_seat, covered_seq, close_on_done, started_at
                        ) VALUES (?, 'claude', ?, ?, ?, ?, ?, ?, ?, 1, 'boot-1', 'sha-1', '/tmp/r', ?, 0, 0, 0, ?)""",
                        (
                            sid,
                            params["program"],
                            params["program_kind"],
                            params["socket_handle"],
                            params["role"],
                            params["model"],
                            params["model"],
                            params["effort"],
                            params["cwd"],
                            time.time(),
                        ),
                    )
                return {"session": sid, "execution_id": sid, "generation": 1}

        rt = _MemoryWorkflowyRuntime(store, env={"OPENCODE_SESSION_ID": COND1})
        rt.host = _RecordingClaudeHost()
        with R.RelayRun(SERIES, store=store) as run:
            outcome = rt.start_stage(
                run=run,
                series=SERIES,
                program=PROGRAM,
                stage_kind="leg",
                stage_key=1,
                stage_name="leg1",
                attempt_num=1,
                role="relay-leg",
                socket=LEG1_SOCK,
                body="Claude relay leg 1.",
                agent="opus55",
            )

        assert outcome["session"] == sid
        assert len(host_calls) == 1 and host_calls[0][0] == "launch"
        rpc = host_calls[0][1]
        expected = oc_seat.prepare_launch_inputs(
            "claude", mode="cast", agent="opus55", model="anthropic/claude-opus-5-5", variant="high",
        )
        expected_prompt = prompt_composer.compose("claude_cast_worker", agent="opus55", strict=True)["text"]
        assert rpc["system_prompt"] == expected["system_prompt"] == expected_prompt
        assert isinstance(rpc["system_prompt"], str) and rpc["system_prompt"].strip()
        assert rpc["cwd"] == expected["cwd"] == str(oc_seat.REPO)
        assert rpc["model"] == expected["model"]
        assert rpc["effort"] == expected["variant"] == "high"
    finally:
        store.close()
