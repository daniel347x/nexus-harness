"""Destination 2 Unit 8 O5 real-boundary red test for `scripts/relay_piece_checks.py` (15-s15:325)."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

import oc_client
import oc_relay as R
import oc_seat_posture
import relay_piece_checks as PC
from engine.relay.schema import ensure as ensure_relay
from engine.relay.store import RelayStore
from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store
from engine.supervision.schema import ensure as ensure_supervision

SERIES = "[ap:SERPCK]"
PROGRAM = "[ap:PRGPCK]"
PROMPT_AP = "[ap:PRMPCK]"
RULING_AP = "[ap:RULPCK]"
LEG1_SOCK = "[ap:LEG1PK]"
CHECK_SOCK = "[ap:PCK1SK]"
COND_SID = "ses_cond_pck_1"
CHECK_AGENT = "quick-ds41opendesign-flash"

STANDING_PROMPT = """# Standing prompt

- S1 [binding]: Keep piece checks on typed verdicts only.

## P1 — first piece

Build a.py cleanly.

## P2 — second piece

Build b.py on top of P1.

```yaml
pieces:
  - id: P1
    risk: low
    route: null
    after: []
    touches: [a.py]
    tests: []
    check: after
    size: {calls: 10, land_by: 20}
    done_when:
      - id: P1-check
        kind: review
        text: reviewed
  - id: P2
    risk: low
    route: null
    after: [P1]
    touches: [b.py]
    tests: []
    size: {calls: 10, land_by: 20}
    done_when:
      - id: P2-check
        kind: review
        text: reviewed
series:
  allowed_paths: [a.py, b.py]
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


class _PieceCheckRuntime(R.Runtime):
    def __init__(self, store: Store, *, env: dict[str, str], notes: dict[str, tuple[str, str]]):
        super().__init__(store=store, room=Room.over(store), env=env)
        self.notes = dict(notes)
        self.read_handles: list[str] = []
        self._seq = 0

    def read(self, handle: str) -> tuple[str, str]:
        self.read_handles.append(handle)
        return self.notes[handle]

    def children(self, handle: str) -> list[dict]:
        return []

    def capture(self, parent: str, name: str, note: str) -> str:
        self._seq += 1
        ap = f"[ap:APP{self._seq:04d}]"
        self.notes[ap] = (name, note)
        return ap

    def append(self, handle: str, text: str, separator: str = "\n\n") -> None:
        name, old = self.notes.get(handle, ("", ""))
        self.notes[handle] = (name, old + separator + text if old else text)


def test_typed_verdict_releases_stage(tmp_path, monkeypatch):
    """A piece-check stage never releases before its ring passes, never reads checker socket prose, and releases on passed ring + committed relay_piece_checks.verdict."""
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
    ensure_relay(store)

    now = time.time()
    seat = f"program:{PROGRAM}"
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, started_by, excluded_families, lifecycle) "
            "VALUES (?, 'full', 'PC Test', ?, 'test', '[]', 'open')",
            (PROGRAM, now),
        )
        tx.execute(
            "INSERT INTO sessions(id, engine, program, program_kind, role, seat, holds_seat, covered_seq, close_on_done, generation, started_at) "
            "VALUES (?, 'opencode', ?, 'program', 'conductor', ?, 1, 0, 0, 1, ?)",
            (COND_SID, PROGRAM, seat, now),
        )

    wt = tmp_path / "wt"
    scratch = tmp_path / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    base_sha = _init_git_repo(wt)
    digest = R.prompt_sha256(STANDING_PROMPT)
    parsed = R.parse_piece_block(STANDING_PROMPT)
    header = {
        "program": PROGRAM,
        "unit": "U8",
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
        unit_ap="U8",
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
        state="checking",
        options={"worktree": str(wt), "scratch": str(scratch), "legs": 4, "round": True},
        cast={
            "step_down": [CHECK_AGENT],
            "step_up": [],
            "piece_check": [CHECK_AGENT],
            "implementer": None,
            "finder": None,
            "adjudicator": None,
        },
        plan_series=parsed["series"],
        pieces=parsed["pieces"],
        standing_lines=R.stored_standing(R.standing_lines(STANDING_PROMPT)),
        piece_check={"ruling": RULING_AP, "purpose": {"handle": PROGRAM, "text": "test"}, "delegation": {}, "sources": {}},
        initial_git={"status": "available", "detail": ""},
        initial_leg={
            "leg_num": 1,
            "socket_ap": LEG1_SOCK,
            "header": header,
            "status": "landed",
            "role": "step-down implementer",
            "assigned_pieces": ["P1"],
            "base_sha": base_sha,
        },
    )
    check_id = "PC-SERPCK-P1-1"
    writer.open_piece_check(
        SERIES,
        check_id=check_id,
        piece_id="P1",
        leg_num=1,
        phase="captured",
        socket_ap=CHECK_SOCK,
        check_num=1,
        evaluation_num=1,
        kind="build",
        reason="planned",
        pins={"from": base_sha, "to": base_sha, "prompt_sha256": digest},
    )
    writer.set_piece_check_phase(
        SERIES,
        active=True,
        leg_num=1,
        evaluation_num=1,
        queue=[],
        reasons={"P1": "planned"},
        current_check_id=check_id,
        resolved=[],
        cause_detail="C14a · check_due · P1",
    )

    created: list[str] = []
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (created.append(f"ses_pc_{len(created) + 1}"), {"id": created[-1]})[1])
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: True)
    monkeypatch.setattr(
        oc_seat_posture,
        "choose_seat",
        lambda **kw: oc_seat_posture.SeatChoice(
            agent=CHECK_AGENT,
            model="opendesign/deepseek-v4.1-flash",
            variant=None,
            pool="opendesign",
            pool_read=None,
            passed_over=(),
            ladder="helpers",
            rung="ds41opendesign-flash",
        ),
    )

    notes = {
        PROMPT_AP: ("Standing prompt", STANDING_PROMPT),
        CHECK_SOCK: ("Piece check", "PIECE CHECK · P1 · contract · prose line that MUST NEVER be read"),
    }
    rt = _PieceCheckRuntime(store, env={"OPENCODE_SESSION_ID": COND_SID}, notes=notes)

    with R.RelayRun(SERIES, store=store) as run:
        # 1. Start checker via explicit step: creates session, M1, and ONE ring to program:[ap:P].
        out1 = PC.advance_piece_checks(run, rt)
        assert out1["state"] == "waiting"
        assert len(created) == 1
        m1_id = out1["m1_message_id"]

        # 2. Commit typed verdict `accept` BEFORE ring passes -> still waiting!
        run.writer.submit_piece_check(
            SERIES, check_id, verdict="accept", phase="running", note="clean accept", verdict_reason="clean accept",
        )
        out2 = PC.advance_piece_checks(run, rt)
        assert out2["state"] == "waiting"
        assert out2["waiting_on_message_id"] == m1_id

        # 3. Mark ring passed -> releases strictly from committed relay_piece_checks.verdict (`accept`, NOT prose `contract`),
        #    never reading CHECK_SOCK!
        with store.write("state") as tx:
            tx.execute(
                'UPDATE messages SET state = \'passed\', passed_at = ?, passed_to = ? '
                'WHERE "to" = ? AND wake = ? AND kind = \'ring\'',
                (time.time(), seat, seat, f"covered:{m1_id}"),
            )
        rt.read_handles.clear()
        out3 = PC.advance_piece_checks(run, rt)
        assert out3["state"] == "pending"
        assert CHECK_SOCK not in rt.read_handles  # ZERO socket reads during release!

        rec = next(c for c in run.read()["piece_checks"] if c["id"] == check_id)
        assert rec["phase"] == "applied"
        assert rec["action"] == "release"
        assert rec["verdict"]["verdict"] == "accept"
        assert rec["application"] is not None

    store.close()
