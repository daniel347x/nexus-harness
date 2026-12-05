"""Fake-only checks of the one boom seat lifecycle (oc_view_research.seat_lifecycle) as the finder runs it.

Run through scripts/run_tests.sh. No live posture, session, Workflowy or model call: the role's choices are an
explicit saved seatChoices list, and the seat's waits, typed turn ends, starts, nudges and sockets are this file's
fakes. The table is the subject: claim before start, one same-seat nudge, one fallback, usable evidence after
attention or gone, and no second seat while the first is running or unknown.
"""
from __future__ import annotations

import asyncio
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view_research as research  # noqa: E402
from seat_turn import TurnEnd  # noqa: E402

AGENTS = ("quick-ds41go-flash", "quick-ds41ollama-flash", "quick-ds41opendesign-flash")


class Harness:
    """One run's finder seat table, every outside fact faked and recorded."""

    def __init__(self, tmp_path, monkeypatch, choices=AGENTS[:2]):
        self.run = {"runId": "find-000000000001", "seatChoices": {"finder": list(choices)}, "seats": {}}
        self.root = tmp_path
        self.log = tmp_path / "finder.log"
        self.turns = {}          # session -> [(wait exit, TurnEnd), ...]
        self.answers = {}        # rung -> text its answer file holds once it has written one
        self.start_errors = {}   # rung -> exception its start raises
        self.parents = []        # the parent each prepare received
        self.starts = []         # (agent, socket) each start attempted
        self.captured = []       # (parent, name) each socket capture
        self.nudges = []         # the resume arguments of each nudge
        self.checks = []         # the rung whose deliverable was checked
        self.saved = []          # every seats save
        self.last = {}           # session -> the turn pair its wait pulled
        self.sessions = {}       # session -> row, for a nudge's answer file
        monkeypatch.setattr(research, "turn_end", self._turn_end)
        monkeypatch.setattr(research.seat, "wait_any", self._wait_any)
        monkeypatch.setattr(research.seat, "cmd_resume", self._resume)
        monkeypatch.setattr(research, "_capture_socket", self._capture)
        monkeypatch.setattr(research, "_session_on_socket", lambda row: None)

    # -- the callbacks seat_lifecycle takes -------------------------------------------------------------
    async def prepare(self, row, parent):
        self.parents.append(parent)
        row["socket"] = f"[ap:SOCKET{row['rung']}]"
        row["deliverable"] = str(self.root / f"answer-{row['rung']}.txt")

    def start(self, row, allocated):
        self.starts.append((row["agent"], row["socket"]))
        error = self.start_errors.get(row["rung"])
        if error is not None:
            raise error
        session = f"ses_{len(self.starts)}"
        self.sessions[session] = row
        allocated(session=session, socket=row["socket"], agent=row["agent"])
        answer = self.answers.get(row["rung"])
        if answer is not None:
            Path(row["deliverable"]).write_text(answer, encoding="utf-8")
        return session

    async def check(self, row):
        self.checks.append(row["rung"])
        assert row["session"] in self.sessions        # the allocated identity is recorded before delivery
        path = Path(row["deliverable"])
        if not path.is_file():
            raise research.ResearchError(f"{path} has no answer")
        return path.read_text(encoding="utf-8")

    async def progress(self, **changes):
        self.saved.append(copy.deepcopy(changes))

    # -- the fakes behind _settled and the nudge ---------------------------------------------------------
    def _wait_any(self, session, seconds):
        self.last[session] = self.turns[session].pop(0)
        return self.last[session][0]

    def _turn_end(self, session):
        return self.last[session][1]

    def _resume(self, args):
        self.nudges.append(vars(args))
        row = self.sessions[args.sid]
        answer = self.answers.get(row["rung"])
        if answer is not None:
            Path(row["deliverable"]).write_text(answer, encoding="utf-8")
        return 0

    async def _capture(self, wf, parent, name, content):
        self.captured.append((parent, name))
        return f"[ap:CAPT{len(self.captured) - 1}]"

    # -- run one observation ----------------------------------------------------------------------------
    async def run_lifecycle(self, *, start_only=False, seconds=5):
        return await research.seat_lifecycle(
            self.run, "finder", prepare=self.prepare, start=self.start, check=self.check, wf=object(),
            log=str(self.log), progress=self.progress, seconds=seconds, rearm=False, start_only=start_only)


def test_one_clean_seat_is_claimed_before_its_start_and_used(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch, choices=AGENTS[:1])
    h.answers[0] = "match [ap:OLDOLD] · it backed off 429s\n"
    h.turns["ses_1"] = [(0, TurnEnd("done"))]
    row, value = asyncio.run(h.run_lifecycle())
    assert value == h.answers[0] and row["rung"] == 0 and row["end"] == {"phase": "done", "category": None}
    assert h.starts == [(AGENTS[0], "[ap:SOCKET0]")] and h.checks == [0] and not h.nudges
    assert h.parents == [None] and len(h.run["seats"]["finder"]) == 1
    # the claim and the native identity are saved before the deliverable is read
    assert any(change["seats"]["finder"][0]["session"] is None for change in h.saved)
    assert any(change["seats"]["finder"][0]["startedAt"] for change in h.saved)


def test_a_clean_missing_deliverable_gets_one_nudge_on_the_same_seat(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch, choices=AGENTS[:1])
    h.turns["ses_1"] = [(0, TurnEnd("done")), (0, TurnEnd("done"))]
    original = h._resume

    def resume(args):                        # the nudge's turn writes the same seat's answer
        code = original(args)
        Path(h.sessions[args.sid]["deliverable"]).write_text("match [ap:LIVEXX] · the wording program\n",
                                                             encoding="utf-8")
        return code
    monkeypatch.setattr(research.seat, "cmd_resume", resume)
    row, value = asyncio.run(h.run_lifecycle())
    assert row["nudged"] is True and row["end"] == {"phase": "done", "category": None}
    assert h.checks == [0, 0] and len(h.starts) == 1        # the same seat, one nudge, no fallback
    assert len(h.nudges) == 1
    assert h.nudges[0]["sid"] == "ses_1" and h.nudges[0]["socket"] == "[ap:CAPT0]"
    assert h.captured == [("[ap:SOCKET0]", "✍️ Boom finder · finish the deliverable")]
    assert value.startswith("match [ap:LIVEXX]")


def test_after_its_nudge_a_second_failure_moves_once_to_the_next_rung_with_a_child_socket(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch, choices=AGENTS[:2])
    h.turns["ses_1"] = [(0, TurnEnd("done")), (0, TurnEnd("done"))]   # clean, then clean again, no answer
    h.answers[1] = "none · nothing about phones\n"
    h.turns["ses_2"] = [(0, TurnEnd("done"))]
    row, value = asyncio.run(h.run_lifecycle())
    assert value == "none · nothing about phones\n" and row["rung"] == 1
    assert [r["agent"] for r in h.run["seats"]["finder"]] == [AGENTS[0], AGENTS[1]]
    assert h.starts == [(AGENTS[0], "[ap:SOCKET0]"), (AGENTS[1], "[ap:SOCKET1]")]
    assert h.parents == [None, "[ap:SOCKET0]"]                 # the fallback is a child of the first seat
    assert h.run["seats"]["finder"][0]["failed"] is True and h.run["seats"]["finder"][0]["nudged"] is True
    assert h.run["seats"]["finder"][1]["deliverable"].endswith("answer-1.txt")
    assert h.captured[0][0] == "[ap:SOCKET0]"                  # the nudge is under the first seat's socket
    assert len(h.nudges) == 1


@pytest.mark.parametrize("code,turn,error_line", [
    (4, TurnEnd("attention", error={"category": "quota", "text": "out of credits"}, reasons=("out of credits",)),
     "out of credits"),
    (None, TurnEnd("gone", reasons=("the session no longer exists",)), None)])
def test_usable_evidence_after_attention_or_gone_is_used_not_failed(tmp_path, monkeypatch, code, turn, error_line):
    h = Harness(tmp_path, monkeypatch, choices=AGENTS[:2])
    h.answers[0] = "match [ap:OLDOLD] · it backed off 429s\n"
    h.turns["ses_1"] = [(code, turn)]
    h.last["ses_1"] = (code, turn)                      # the typed end the turn_end read returns
    if code is None:                                    # a wait that raises is not a decision either
        def broken(session, seconds):
            raise RuntimeError("the seat could not be read")
        monkeypatch.setattr(research.seat, "wait_any", broken)
    row, value = asyncio.run(h.run_lifecycle())
    assert value == h.answers[0] and row["end"]["phase"] == turn.phase
    assert row["error"] == error_line and list(row["reasons"]) == list(turn.reasons)
    assert len(h.starts) == 1 and not h.nudges          # usable evidence needs no fallback
    if code is None:
        assert "could not be read" in row["waitError"]


@pytest.mark.parametrize("code,turn", [(2, TurnEnd("running")), (5, TurnEnd("unknown"))])
def test_a_running_or_unknown_seat_is_recorded_and_never_answered_with_a_second_seat(
        tmp_path, monkeypatch, code, turn):
    h = Harness(tmp_path, monkeypatch, choices=AGENTS[:2])
    h.turns["ses_1"] = [(code, turn)]
    assert asyncio.run(h.run_lifecycle()) is None
    assert len(h.run["seats"]["finder"]) == 1 and len(h.starts) == 1
    assert h.checks == [] and not h.nudges and not h.captured
    row = h.run["seats"]["finder"][0]
    assert row["observed"]["waitExit"] == code and not row.get("failed")
    assert bool(row.get("unknownSince")) is (code == 5)


def test_a_refused_start_with_no_session_is_that_rung_failing_and_the_next_starts(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch, choices=AGENTS[:2])
    h.start_errors[0] = SystemExit("❌ creating the quick session → 429: at capacity")
    h.turns["ses_2"] = [(0, TurnEnd("done"))]           # the successful start is the second attempt
    h.answers[1] = "match [ap:NEWNEW] · the program search\n"
    row, value = asyncio.run(h.run_lifecycle())
    assert row["rung"] == 1 and value.startswith("match [ap:NEWNEW]")
    assert [agent for agent, _ in h.starts] == [AGENTS[0], AGENTS[1]]
    first = h.run["seats"]["finder"][0]
    assert first["failed"] is True and first["end"] == {"phase": "gone", "category": "start failed"}
    assert any("429" in reason for reason in first["reasons"])
    assert h.parents == [None, "[ap:SOCKET0]"]


def test_attention_without_a_deliverable_fails_the_rung_without_a_nudge(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch, choices=AGENTS[:2])
    h.turns["ses_1"] = [(4, TurnEnd("attention", error={"category": "quota", "text": "out of credits"}))]
    h.answers[1] = "none · nothing about phones\n"
    h.turns["ses_2"] = [(0, TurnEnd("done"))]
    row, value = asyncio.run(h.run_lifecycle())
    assert row["rung"] == 1 and value.startswith("none ·") and not h.nudges
    assert h.run["seats"]["finder"][0]["end"]["phase"] == "attention"


def test_two_seats_per_role_are_the_cap_and_the_failure_names_each_end(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch, choices=AGENTS)   # three saved choices: still at most two seats
    h.turns["ses_1"] = [(0, TurnEnd("done")), (0, TurnEnd("done"))]
    h.turns["ses_2"] = [(0, TurnEnd("done")), (0, TurnEnd("done"))]
    with pytest.raises(research.ResearchError) as error:
        asyncio.run(h.run_lifecycle())
    assert "no usable deliverable and no next open rung" in str(error.value)
    assert len(h.starts) == 2 and len(h.run["seats"]["finder"]) == 2 and len(h.nudges) == 2


def test_start_only_claims_and_starts_without_waiting_or_reading(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch, choices=AGENTS[:2])
    h.turns["ses_1"] = [(0, TurnEnd("done"))]            # never consumed
    row, value = asyncio.run(h.run_lifecycle(start_only=True))
    assert value is None and row["session"] == "ses_1" and row["rung"] == 0
    assert len(h.starts) == 1 and h.checks == [] and h.turns["ses_1"] == [(0, TurnEnd("done"))]
