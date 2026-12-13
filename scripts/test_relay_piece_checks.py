"""P1 contract tests for the relay's own piece checks (U2 [ap:YTGG90] §§5.1, 6.4–6.6):
plain accept, one cheap repair with a second check, escalation and failure cases,
same-owner recovery, the piece-only packet with its explicit context index, and the
prescribed standing-prompt layout (the pieces block before the piece headings).

The series live in a migrated engine.sqlite3 through oc_relay.RelayRun; a checker's
verdict is the committed `relay piece-check submit` row, never a line of its note."""
import contextlib
import copy
import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

import oc_relay as R
import relay_piece_checks as PC
from engine.relay.migrate import migrate
from engine.store import Store
from test_relay_sqlite_fixtures import handup_refs

BUILD_PRESCREEN = R.build_prescreen
SERIES = "[ap:SERIES]"


def piece(pid="P1", *, risk="low", route=None, after=(), check=None):
    return {"id": pid, "risk": risk, "route": route, "after": list(after), "check": check,
            "touches": ["scripts/*.py", "src/x.py:work"],
            "tests": ["scripts/test_x.py::test_a"], "size": {"calls": 60, "land_by": 250000},
            "done_when": [{"id": pid + ".1", "kind": "test",
                           "run": "bash scripts/run_tests.sh scripts/test_x.py", "expect": {"exit": 0}}]}


def plan(*pieces):
    return {"pieces": list(pieces or [piece()]), "series": {
        "allowed_paths": [], "acceptance_files": [], "tests": {"paths": ["scripts/test_*.py"],
        "run": "bash scripts/run_tests.sh"}, "push": "required"}}


def fenced(value):
    return "```yaml\n" + yaml.safe_dump(value, sort_keys=False, allow_unicode=True) + "```\n"


def header(**changes):
    return {"program": "[ap:PROG]", "unit": "Unit", "series": 1, "leg": 1,
            "role": "step-down implementer", "pieces": ["P1"], "standing_prompt": {
                "ap": "[ap:SPROMP]", "sha256": "a" * 64}, "clause": "[ap:CLAUSE]", "step_up": None,
            "ruling": None, **changes}


def addendum(**changes):
    return {"landing": "next", "pieces_done": ["P1"], "piece_open": "", "next_step": "Start the next piece",
            "new_facts": [], "dead_ends": [], "stale": [], "confidence": "high", "doubts": "",
            "done_when_unsure": [], "departures": [], "step_up": "none", "flag": "none",
            "flag_detail": "", **changes}


PROSE = {
    "P1": "Build the helper in scripts/x.py.\n\nStart state: nothing exists yet.\n\n"
          "Exclusions: nothing outside scripts/x.py.",
    "P10": "Extend the helper for ten items.\n\nStart state: the helper exists.\n\n"
           "Exclusions: nothing outside scripts/x.py.",
    "P2": "Call the helper from the command.\n\nStart state: the helper exists.",
    "P3": "Keep the fixture runnable.\n\nStart state: the command works.",
}


def standing_text(pieces, *, fence_first=False):
    value = plan(*pieces)
    text = "S1: [binding] Keep the API\nS2: Ordinary guidance for every leg\n"
    body = "".join(f"\n### {p['id']}\n\n{PROSE[p['id']]}\n" for p in pieces if p["id"] in PROSE)
    if fence_first:
        # The prescribed layout (PROMPT AUTHOR [ap:IULRU4] §5): the pieces block
        # first, each piece's prose after it.
        return text + "\n" + fenced(value) + body, value
    return text + body + "\n" + fenced(value), value


def decision_note(pieces=("P1",)):
    block = {"piece_check_delegation": {
        "schema_version": 1, "series": SERIES,
        "pieces": {pid: {"contract": [{"handle": "[ap:SPEC]", "revision": 3,
                                       "start_line": 1, "end_line": 2}],
                             "bindings": ["S1"]} for pid in pieces}}}
    return "The standing DECISION delegating the plain branch.\n" + fenced(block)


def leg_landings():
    """The accept flow: leg 1 claims P1, leg 2 finishes the series."""
    return [addendum(pieces_done=["P1"], next_step="Land the helper"),
            addendum(landing="done", pieces_done=["P2", "P3"], next_step="Finish the series")]


def repair_landings():
    """The repair flow: leg 1 claims P1, the repair leg claims it again, leg 3 finishes."""
    return [addendum(pieces_done=["P1"], next_step="Land the helper"),
            addendum(pieces_done=["P1"], next_step="Repair the helper"),
            addendum(landing="done", pieces_done=["P2", "P3"], next_step="Finish the series")]


class OwnerDied(BaseException):
    pass


@dataclass
class Submission:
    """One checker's typed submission: the committed row the relay resolves."""
    verdict: str
    reason: str = ""
    findings: str = ""
    submit: bool = True

    def note_text(self) -> str:
        parts = [part for part in (self.reason, self.findings) if part]
        return "\n\n".join(parts)


def engine_dir() -> Path:
    return Path(os.environ["OC_ENGINE_DIR"])


def migrate_engine(tmp_path: Path) -> None:
    with Store.open() as db:
        migrate(db, relay_dir=tmp_path / "legacy-relay", apply=True)


def reset_engine(tmp_path: Path) -> None:
    path = engine_dir() / "engine.sqlite3"
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    migrate_engine(tmp_path)


def view(series: str = SERIES) -> dict:
    with R.RelayRun(series) as run:
        return run.read()


def run_of(series: str = SERIES):
    return R.RelayRun(series)


class CheckRuntime:
    """No live API, ledger, process launch or git write: legs and checkers land from
    fixture tables, a checker's verdict is a committed row, and named one-shot effects
    kill the owner."""
    def __init__(self, pieces=None, landings=None, check_results=None, *, delegation=("P1",),
                 followup_fix=None, die=None, provider_errors=0, unknown_find=False, heads=None,
                 fence_first=False):
        self.prompt, self.plan = standing_text(pieces or [
            piece("P1", check="after"), piece("P2", after=["P1"]), piece("P3")],
            fence_first=fence_first)
        first = header(**R.next_seat(self.plan["pieces"], set()))
        first["standing_prompt"]["sha256"] = R.prompt_sha256(self.prompt)
        self.notes = {SERIES: "Series dock", "[ap:SPROMP]": self.prompt,
                      "[ap:FIRSTL]": R.leg_note(first, []),
                      "[ap:DECISION]": decision_note(delegation),
                      "[ap:SPEC]": "Contract window line one.\nContract window line two.\n"
                                   "Contract window line three.\n",
                      "[ap:PROG]": "## Purpose\n\nKeep the relay cheap while judgment stays"
                                   " with the Conductor.\n"}
        self.names = {"[ap:FIRSTL]": "⏳ Unit · S1 Leg 1"}
        self.child_rows = {SERIES: [{"uuid": "[ap:FIRSTL]", "name": self.names["[ap:FIRSTL]"]}]}
        self.landings = landings if landings is not None else leg_landings()
        self.check_results = list(check_results if check_results is not None else [Submission(
            "accept", "nothing reproduced that later pieces build on")])
        self.followup_fix = followup_fix
        self.die = die or {}
        self.unknown_find = unknown_find
        self.heads = heads if heads is not None else {"head": "arm0"}
        self.check_errors_left = provider_errors
        self.started, self.running, self.waited = [], set(), []
        self.check_started, self.check_waited = [], []
        self.check_sockets = {}
        self.follow_ups = []
        self.captures = []
        self.appends = []
        self.refusal = None
        self.on_leg_wait = None
        self.on_check_wait = None
        self.series = SERIES
        self.program = "[ap:PROG]"

    def _die(self, key):
        if self.die.get(key):
            self.die.pop(key)
            raise OwnerDied()

    def read(self, handle):
        return self.names.get(handle, "Fixture node"), self.notes[handle]

    def children(self, handle):
        return copy.deepcopy(self.child_rows.get(handle, []))

    def capture(self, parent, name, note, *, record_kind="note"):
        assert parent in (self.series, self.program)
        if name.startswith("🔎 Piece check"):
            self._die("before capture")
        handle = f"[ap:CAP{len(self.captures):04d}]"
        self.captures.append((parent, name, note))
        self.names[handle], self.notes[handle] = name, note
        self.child_rows.setdefault(parent, []).append({"uuid": handle, "name": name})
        if name.startswith("🔎 Piece check"):
            self._die("after capture")
        if name.startswith("Piece check application"):
            self._die("after application")
        return handle

    def append(self, handle, text):
        self.appends.append((handle, text))
        self.notes[handle] += "\n\n" + text

    def replace_slots(self, handle, replacements):
        for token, value in replacements.items():
            self.notes[handle] = self.notes[handle].replace(token, value)

    def ledger(self, sid, started, worktree, scratch, **kw):
        return R.known({"sessions": [{"id": sid, "backend": "opencode", "agent": "fixture",
                                      "first_call": 1, "last_call": 2}],
            "calls": [{"session_id": sid, "input_uncached": 1, "cache_read": 0, "cache_write": 0,
                       "output": 2, "context_tokens": 3}], "tools": [{"id": "test-run", "session_id": sid,
                "backend": "opencode", "tool": "shell", "class": "tests",
                "input": {"command": "bash scripts/run_tests.sh scripts/test_x.py"},
                "started_at": 10, "ended_at": 11, "exit_code": 0}],
            "backend": "opencode", "worktree": worktree, "scratch": scratch,
            "refreshed_at": 100, "refresh": {}})

    def run_claim(self, item, git, worktree):
        return R.known({"run": item["run"], "exit": 0, "stdout": "", "stderr": ""})

    def claim_batch(self, git, worktree):
        return contextlib.nullcontext(lambda item, evidence: self.run_claim(item, evidence, worktree))

    def first_turn_error(self, sid):
        if sid.startswith("check_") and self.check_errors_left:
            self.check_errors_left -= 1
            return R.Evidence("available", True, "provider.capacity: fixture provider error")
        return R.known(False)

    def validate_agent(self, agent):
        if agent == "unknown-agent":
            raise R.FormError("Unknown agent")

    def find_session(self, socket):
        rows = [s for s in self.started + self.check_started if s["socket"] == socket]
        if self.unknown_find and rows:
            return R.Evidence("unknown", detail="The checker session cannot be observed")
        return R.known(rows[-1]["session"] if rows else None)

    def check_id(self, socket):
        piece_id, number = self.check_sockets[socket]
        return f"PC-{R.series_core(self.series)}-{piece_id}-{number}"

    def submit(self, socket, result):
        """The checker's own `relay piece-check submit`, through the real typed writer."""
        if not result.submit:
            return
        with run_of(self.series) as run:
            run.writer.submit_piece_check(
                run.series, self.check_id(socket), verdict=result.verdict, phase="resolved",
                note=result.note_text(), verdict_reason=result.reason,
                findings_text=result.findings or result.note_text())

    def start_leg(self, agent, socket, program, role):
        if role == "piece checker":
            assert not self.running, "A checker started while another seat was running"
            name = self.names.get(socket, "")
            parts = [part.strip() for part in name.split("·")]
            assert len(parts) >= 2 and parts[-1].isdigit(), f"No piece check in the title {name!r}"
            self.check_sockets[socket] = (parts[-2], int(parts[-1]))
            sid = f"check_{len(self.check_started) + 1}"
            self.check_started.append({"session": sid, "agent": agent, "socket": socket, "role": role})
            self.running.add(sid)
            self._die("after start")
            return sid
        assert not self.running, "Two legs were running at once"
        if self.refusal:
            raise self.refusal
        if len(self.started) == 1:
            self._die("after reopen")
        sid = f"ses_leg{len(self.started) + 1}"
        self.started.append({"session": sid, "agent": agent, "socket": socket,
                             "program": program, "role": role})
        self.running.add(sid)
        return sid

    def wait_leg(self, sid):
        if sid.startswith("check_"):
            assert sid in self.running
            self.check_waited.append(sid)
            if self.on_check_wait:
                self.on_check_wait()
            if self.check_errors_left:
                self.running.discard(sid)
                return 4, "Provider error"
            row = next(s for s in self.check_started if s["session"] == sid)
            if not row.get("landed_note") and self.check_results:
                entry = self.check_results.pop(0)
                if entry is not None:
                    self.notes[row["socket"]] += ("\n## Result\n\n## Check\n\n"
                                                  + (entry.findings or "no finding") + "\n")
                    self.submit(row["socket"], entry)
                row["landed_note"] = True
            if len(self.check_started) == 2:
                self._die("second check")
            self._die("after result")
            self.running.remove(sid)
            return 0, "Check done"
        assert sid in self.running
        self.waited.append(sid)
        if self.on_leg_wait:
            self.on_leg_wait()
        self.running.remove(sid)
        row = next(s for s in self.started if s["session"] == sid)
        leg_number = len(self.started)
        value = self.landings[leg_number - 1]
        self.heads["head"] = f"leg{leg_number}h"
        self.notes[row["socket"]] += "\n## Result\n" + fenced({"addendum": value})
        self.names[row["socket"]] = ("⚖️ RESULT · Unit · Leg 1 · continues · @abc "
                                     "· contract [ap:CLAUSE] · 1/1/1")
        # The leg's own structured landing submission, through the real typed writer.
        # A real submission records its evaluated head but does not grant landing
        # credit before the owner runs C1–C17.
        with run_of(self.series) as run:
            run.writer.record_handup(
                run.series, leg_number, landing=value["landing"], confidence=value["confidence"],
                flag=value["flag"], pieces_done=value["pieces_done"],
                piece_open=value.get("piece_open"), next_step=value.get("next_step"),
                head_sha=self.heads["head"], leg_status="held", refs=handup_refs(value))
        return 0, "Done"

    def resume_leg(self, leg, message, on_scope, on_observation, stall_minutes):
        self.follow_ups.append(message)
        if self.followup_fix is not None and len(self.follow_ups) == 1:
            self.notes[leg["socket"]] += ("\n## Result\n\n## Check\n\n"
                                          + (self.followup_fix.findings or "no finding") + "\n")
            self.submit(leg["socket"], self.followup_fix)
        return {"code": 0, "text": "The follow-up landed", "guard_refused": False}

    def stall(self, sid, minutes):
        return R.known({"stalled": False})


def fake_prescreen(state, runtime, **kw):
    sections = {"done_when_trace": {"status": "available", "items": [
        {**item, "status": "available", "result": "green" if item["kind"] != "review" else "review"}
        for record in kw.get("records", [state]) for p in record["plan"]["pieces"]
        for item in p["done_when"]]}}
    handle = runtime.capture(state["series"], "🔬 Pre-screen", fenced({"paths": {}}))
    return {"handle": handle, "paths": {}, "base": kw.get("base") or state["base"], "head": state["head"],
            "sections": sections, "worktrees": {"status": "available"}}


@pytest.fixture
def process_fixture(tmp_path, monkeypatch):
    heads = {"head": "arm0"}
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    migrate_engine(tmp_path)
    monkeypatch.setattr(R, "git_facts", lambda worktree, previous, **kw: R.known({
        "base": previous, "head": heads["head"], "tree": "tree", "pushed": True,
        "files": ["scripts/x.py"], "empty": False, "diff_stat": " scripts/x.py | 1 +",
        "integrity": []}))
    monkeypatch.setattr(R, "build_prescreen", fake_prescreen)
    return heads


def check_args(*flags, agents="checker-a,checker-b", ruling="[ap:DECISION]"):
    values = ["start", "--series", SERIES, "--program", "[ap:PROG]",
              "--agent", "cheap-one,cheap-two", "--round", "--foreground", "--records", "legacy"]
    if ruling is not None:
        values += ["--piece-check-ruling", ruling]
    if agents is not None:
        values += ["--piece-check-agent", agents]
    return R.parser().parse_args([*values, *flags])


def plain_args(*flags):
    return R.parser().parse_args(["start", "--series", SERIES, "--program", "[ap:PROG]",
                                   "--agent", "cheap-one,cheap-two", "--round", "--foreground",
                                   "--records", "legacy", *flags])


def report_of(runtime):
    note = runtime.captures[-1][2]
    return yaml.safe_load(note.split("```yaml\n", 1)[1].rsplit("```", 1)[0])["series_report"]


def application_block(runtime, handle):
    _, note = runtime.read(handle)
    return yaml.safe_load(note.split("```yaml\n", 1)[1].rsplit("```", 1)[0])["piece_check_application"]


CHEAP = "F1: the helper returns None on empty input. Reproduction: run the helper empty → observed None, expected 1."
CHEAP_RESULT = Submission("repair: cheap", "a reproduced defect the cheap seat can fix", findings=CHEAP)
ACCEPT = "no finding"
ACCEPT_RESULT = Submission("accept", "nothing reproduced that later pieces build on", findings=ACCEPT)


def test_standing_delegation_and_plain_accept(process_fixture, tmp_path):
    runtime = CheckRuntime(heads=process_fixture, check_results=[ACCEPT_RESULT])
    assert R.start(check_args(), runtime=runtime) == 0
    state = view()
    # Arming: both fields together, the cast recorded, the selections resolved and retained.
    assert state["piece_check"]["ruling"] == "[ap:DECISION]"
    assert state["cast"]["piece_check"] == ["checker-a", "checker-b"]
    sources = state["piece_check"]["sources"]["P1"]
    assert sources["paragraph"] == PROSE["P1"]
    assert sources["block"]["done_when"][0]["run"] == "bash scripts/run_tests.sh scripts/test_x.py"
    assert sources["contract"][0]["sha256"] == R.prompt_sha256(
        "Contract window line one.\nContract window line two.")
    assert [b["id"] for b in sources["bindings"]] == ["S1"]
    # One independently stamped checker, started through the quick owner on its row.
    assert len(runtime.check_started) == 1 and len(runtime.started) == 2
    record = state["piece_checks"][0]
    assert record["id"] == "PC-SERIES-P1-1" and record["leg"] == 1 and record["kind"] == "build"
    assert record["pins"]["from"] == "arm0" and record["pins"]["to"] == "leg1h"
    packet = runtime.notes[record["socket"]]
    assert PC.SELECTION_INSTRUCTION in packet and "```" not in packet
    assert "session_role: PIECE_CHECKER" in packet
    assert 'relay piece-check submit --series "[ap:SERIES]" --check-id PC-SERIES-P1-1' in packet
    # The mechanical application is captured under the standing DECISION and cited.
    title = f"Piece check application · [ap:SERIES] · P1 · 1"
    assert [c[1] for c in runtime.captures].count(title) == 1
    block = application_block(runtime, record["application"])
    assert block["verdict"] == "accept" and block["ruling"] == "[ap:DECISION]"
    assert block["action"] == "release" and block["from"] == "arm0" and block["to"] == "leg1h"
    # The plain accept continues the owner with no Conductor stop exposed.
    assert state["outcome"]["reason"] == "series_done" and not state.get("stops")
    assert state["done"] == ["P1", "P2", "P3"] and not state["reopened"]
    report = report_of(runtime)
    assert report["piece_checks"]["applications"][0]["piece"] == "P1"
    assert report["piece_checks"]["unresolved"] == []
    # Without the two flags the existing Conductor-driven path is unchanged.
    reset_engine(tmp_path)
    runtime = CheckRuntime(heads=process_fixture)
    assert R.start(plain_args(), runtime=runtime) == 3
    state = view()
    assert state["outcome"]["reason"] == "check_due"
    assert runtime.check_started == [] and state["piece_check"] is None


def test_pieces_block_before_the_headings_still_yields_each_pieces_prose(process_fixture):
    """The prescribed standing-prompt layout (PROMPT AUTHOR [ap:IULRU4] §5): the
    pieces block first, each piece's prose after it. The prose window is bounded
    by a fence only when the fence follows the heading, so arming resolves every
    piece instead of refusing an empty window."""
    runtime = CheckRuntime(heads=process_fixture, fence_first=True, delegation=("P1", "P2", "P3"))
    assert R.start(check_args(), runtime=runtime) == 0
    state = view()
    sources = state["piece_check"]["sources"]
    assert [sources[pid]["paragraph"] for pid in ("P1", "P2", "P3")] == [
        PROSE["P1"], PROSE["P2"], PROSE["P3"]]
    # The checker packet carries the selected piece's verbatim prose.
    record = state["piece_checks"][0]
    assert "## The piece\n\n" + PROSE["P1"] in runtime.notes[record["socket"]]


@pytest.mark.parametrize("missing", ["ruling", "agent"])
def test_delegation_arming_fields_validate_together(process_fixture, missing):
    runtime = CheckRuntime()
    args = check_args(ruling=None if missing == "ruling" else "[ap:DECISION]",
                      agents=None if missing == "agent" else "checker-a")
    with pytest.raises(R.FormError, match="Give both --piece-check-ruling and --piece-check-agent"):
        R.validate_start(args, runtime)


@pytest.mark.parametrize("mutate", [
    lambda note: note.replace("schema_version: 1", "schema_version: 2"),
    lambda note: note.replace("series: '[ap:SERIES]'", "series: '[ap:OTHER]'"),
    lambda note: note.replace("handle: '[ap:SPEC]'", "handle: '[ap:GONE]'"),
    lambda note: note.replace("start_line: 1", "start_line: 9"),
    lambda note: note.replace("- S1", "- S9"),
    lambda note: note.replace("  P1:", "  P9:"),
])
def test_delegation_arming_refuses_malformed_selections(process_fixture, mutate):
    runtime = CheckRuntime()
    runtime.notes["[ap:DECISION]"] = mutate(runtime.notes["[ap:DECISION]"])
    with pytest.raises(R.FormError):
        R.validate_start(check_args(), runtime)


def test_cheap_repair_then_accept(process_fixture):
    runtime = CheckRuntime(heads=process_fixture, landings=repair_landings(),
                           check_results=[CHEAP_RESULT, ACCEPT_RESULT])
    assert R.start(check_args(), runtime=runtime) == 0
    state = view()
    # The first cheap repair removes only that piece from done through the reopen
    # transition, keeps its check handle in Re-opened and runs the repair alone.
    assert len(runtime.started) == 3 and len(runtime.check_started) == 2
    repair = runtime.started[1]
    assert repair["role"] == "step-down implementer" and repair["agent"] == "cheap-one"
    second = R.parse_leg_header(runtime.notes[repair["socket"]])["series_leg"]
    assert second["pieces"] == ["P1"] and second["leg"] == 2
    assert "Re-opened: P1 by [ap:DECISION] after" in runtime.notes[repair["socket"]]
    assert state["reopened"] == {} and state["done"] == ["P1", "P2", "P3"]
    # The second check ran before any dependant, and its accept continued the owner.
    records = state["piece_checks"]
    assert [r["number"] for r in records] == [1, 2]
    assert records[0]["action"] == "reopen" and records[1]["action"] == "release"
    assert records[1]["leg"] == 2 and records[1]["kind"] == "repair"
    assert {r["phase"] for r in records} == {"applied"}
    assert state["outcome"]["reason"] == "series_done"
    # No second owner and no public start: everything ran in the one foreground owner.
    assert state["ownerPid"] is None  # finish() cleared it after the same owner ran the phase


@pytest.mark.parametrize("frontier", [False, True])
def test_cheap_repair_on_a_frontier_piece_uses_its_own_implementer(process_fixture, frontier):
    pieces = [piece("P1", risk="high" if frontier else "low",
                    route="frontier" if frontier else None, check="after"),
              piece("P2", after=["P1"]), piece("P3")]
    runtime = CheckRuntime(pieces=pieces, landings=repair_landings(),
                           check_results=[CHEAP_RESULT, ACCEPT_RESULT])
    flags = check_args("--implementer-agent", "frontier")
    assert R.start(flags, runtime=runtime) == 0
    assert [s["role"] for s in runtime.started] == [
        "implementer" if frontier else "step-down implementer",
        "implementer" if frontier else "step-down implementer",
        "step-down implementer"]
    assert view()["done"] == ["P1", "P2", "P3"]


@pytest.mark.parametrize("first,second", [
    ("repair: frontier", None), ("contract", None),
    ("repair: cheap", "repair: cheap"), ("repair: cheap", "repair: frontier"),
    ("repair: cheap", "contract"),
])
def test_second_non_accept_and_other_verdicts_escalate(process_fixture, first, second):
    reasons = {"repair: cheap": "a reproduced defect the cheap seat can fix",
               "repair: frontier": "a seam needs a design judgment",
               "contract": "the plan contradicts the code",
               "accept": "nothing reproduced that later pieces build on"}
    findings = {"repair: cheap": CHEAP,
                "repair: frontier": "F2: a seam the cheap seat cannot judge.",
                "contract": "F3: the plan is unclear.",
                "accept": ACCEPT}
    results = [Submission(first, reasons[first], findings=findings[first])]
    if second:
        results.append(Submission(second, reasons[second], findings=findings[second]))
    runtime = CheckRuntime(landings=repair_landings(), check_results=results)
    assert R.start(check_args(), runtime=runtime) == 3
    state = view()
    records = state["piece_checks"]
    assert state["outcome"]["reason"] == "check_due"
    assert state["outcome"]["landing_stop"] == "held"
    detail = state["outcome"]["detail"]
    lines = [r["line"] for r in records if r["line"]]
    assert all(line in detail for line in lines)
    if second is not None:
        assert "P1 check 1" in detail and "P1 check 2" in detail
        assert [r["number"] for r in records] == [1, 2]
        assert [r["verdict"]["verdict"] for r in records] == [first, second]
    else:
        assert len(records) == 1 and records[0]["verdict"]["verdict"] == first
        assert runtime.started and "P1" in state["done"]  # no repair was started
    assert len(runtime.check_started) == len(records)
    # No second automatic repair and no guessed step-up: only the first check's
    # cheap verdict ever reopens, and a second non-accept reopens nothing.
    assert [r.get("action") for r in records] == (["reopen", None] if second else [None])
    assert state["pending"] == {} and (state["reopened"] == {} if second is None else True)


def test_mixed_causes_cap_and_cancel_are_preserved(process_fixture, tmp_path):
    # C14a with C16 keeps the existing stop with every cause; no checker starts.
    # Leg 1 spills P2 quietly; leg 2 spills P3 while claiming a doubted high P2,
    # so the spill limit and the doubt hold land together.
    pieces = [piece("P1"), piece("P2", risk="high", route="tests-first", after=["P1"]),
              piece("P3", after=["P2"])]
    runtime = CheckRuntime(pieces=pieces, landings=[
        addendum(landing="continues", pieces_done=["P1"], piece_open="P2: halfway",
                 next_step="Continue P2"),
        addendum(landing="continues", pieces_done=["P2"], piece_open="P3: halfway",
                 confidence="low", next_step="Continue P3")])
    assert R.start(check_args(), runtime=runtime) == 3
    state = view()
    assert state["outcome"]["reason"] == "check_due"
    details = state["outcome"]["detail"].splitlines()
    assert any(line.startswith("C14a · check_due") for line in details)
    assert any(line.startswith("C16 · spill_limit") for line in details)
    assert len(runtime.started) == 2
    assert runtime.check_started == [] and state["piece_check_phase"] is None

    # C17 still closes at the cap: the held stop never diverts the close.
    reset_engine(tmp_path)
    runtime = CheckRuntime(landings=[addendum(pieces_done=["P1"], next_step="Land the helper")])
    assert R.start(check_args("--legs", "1"), runtime=runtime) == 3
    state = view()
    assert state["outcome"]["reason"] == "cap_reached"
    assert runtime.check_started == []

    # Cancellation during a check collects the current result and starts nothing.
    reset_engine(tmp_path)
    runtime = CheckRuntime(check_results=[ACCEPT_RESULT])
    runtime.on_check_wait = lambda: R.cancel(R.parser().parse_args(
        ["cancel", "--series", SERIES]))
    assert R.start(check_args(), runtime=runtime) == 3
    state = view()
    assert state["outcome"]["reason"] == "cancelled"
    assert len(runtime.started) == 1 and state["done"] == ["P1"]
    assert len(runtime.check_started) == 1 and len(state["piece_checks"]) == 1
    assert state["piece_checks"][0]["phase"] == "applied"


def test_report_without_a_committed_verdict_follows_up_once_then_escalates(process_fixture):
    """A checker that landed a report but no committed row gets one structured
    submission follow-up; still empty, the check escalates without a repair."""
    runtime = CheckRuntime(check_results=[Submission("accept", "not committed", submit=False)])
    assert R.start(check_args(), runtime=runtime) == 3
    state = view()
    assert state["outcome"]["reason"] == "check_due"
    assert len(runtime.follow_ups) == 1
    assert 'relay piece-check submit --series "[ap:SERIES]" --check-id PC-SERIES-P1-1' in runtime.follow_ups[0]
    assert state["piece_checks"][0]["phase"] == "escalated"
    assert runtime.check_started and len(runtime.started) == 1  # no repair, no dependant


def test_followup_submission_continues(process_fixture):
    runtime = CheckRuntime(check_results=[Submission("accept", "not committed", submit=False)],
                           followup_fix=Submission("accept", "fixed after the follow-up",
                                                   findings="no finding"))
    assert R.start(check_args(), runtime=runtime) == 0
    state = view()
    assert state["outcome"]["reason"] == "series_done" and len(runtime.follow_ups) == 1
    assert state["piece_checks"][0]["verdict"]["reason"] == "fixed after the follow-up"


def test_followup_submission_waits_for_the_resumed_turn(process_fixture):
    class AsyncFollowup(CheckRuntime):
        resumed_session = None
        resumed_observed = False

        def resume_leg(self, leg, message, on_scope, on_observation, stall_minutes):
            result = super().resume_leg(leg, message, on_scope, on_observation, stall_minutes)
            self.resumed_session = leg["session"]
            self.running.add(leg["session"])
            return {**result, "code": 2}

        def wait_leg(self, sid):
            if sid == self.resumed_session:
                assert len(self.started) == 1
                assert view()["piece_checks"][0]["application"] is None
                self.resumed_observed = True
                self.check_waited.append(sid)
                self.running.remove(sid)
                return 0, "The resumed checker turn ended"
            return super().wait_leg(sid)

    runtime = AsyncFollowup(
        heads=process_fixture,
        check_results=[Submission("accept", "not committed", submit=False)],
        followup_fix=Submission("accept", "committed before the resumed turn ended", findings="no finding"))
    assert R.start(check_args(), runtime=runtime) == 0
    assert runtime.resumed_observed is True
    assert runtime.check_waited.count(runtime.resumed_session) == 2
    assert len(view()["piece_checks"]) == 1


def test_old_orphan_is_not_adopted_by_a_new_landing(process_fixture, monkeypatch):
    runtime = CheckRuntime(heads=process_fixture)
    args = check_args()
    args.foreground = False
    monkeypatch.setattr(R, "spawn_owner", lambda run: (None, None, None))
    assert R.start(args, runtime=runtime) == 0
    with run_of(SERIES) as run:
        run.writer.open_piece_check(
            SERIES, check_id="PC-SERIES-P1-1", piece_id="P1", leg_num=1, evaluation_num=1,
            phase="prepared", pins={"prompt_sha256": run.read()["standing_prompt"]["sha256"]})
        run.writer.apply_resume(SERIES, expected_version=run.read()["revision"], pieces=[piece("P2")])
        assert next(row for row in R.room_data(R.Room.over(run.store).relay_pieces(SERIES))["items"]
                    if row["piece_id"] == "P1")["state"] == "retired"
        run.writer.apply_resume(SERIES, expected_version=run.read()["revision"], pieces=[piece(), piece("P2")])
        run.writer.set_piece_check_phase(SERIES, leg_num=1, evaluation_num=2, queue=["P1"])
        state = run.read()
        PC._open_check(run, state, state["piece_check_phase"], "P1")
        current = run.read()
        assert current["piece_check_phase"]["current"] == "PC-SERIES-P1-2"
        assert [(row["id"], row["evaluation"], row["phase"]) for row in current["piece_checks"]] == [
            ("PC-SERIES-P1-1", 1, "prepared"), ("PC-SERIES-P1-2", 2, "prepared")]


@pytest.mark.parametrize("note,has_report", [
    ("## Result\n## Check\nno finding", True),
    ("## PARTIAL\nunfinished check", True),
    ("## Check\nno finding", False),
    ("PIECE CHECK · P1 · maybe · malformed", False),
    ("```markdown\n## Result\n```\n", False),
    ("## Result\nold\n## Continuation\nresumed", False),
    ("**PARTIAL**\nunfinished check", False),
])
def test_malformed_check_report_presence_uses_only_the_shared_landing(monkeypatch, note, has_report):
    class FailedReport(Exception):
        pass

    class Runtime:
        def read(self, handle):
            return "Checker", note

        def append(self, handle, section):
            assert has_report

        def resume_leg(self, *args):
            raise FailedReport("follow-up")

    class Run:
        def read(self):
            return {"piece_checks": [{"id": "PC-SERIES-P1-1", "piece": "P1", "number": 1,
                                      "socket": "[ap:CHECK1]", "session": "ses_checker",
                                      "phase": "landed", "attempts": [], "landed": None}]}

    def failure(*args, **kwargs):
        raise FailedReport("no report")

    monkeypatch.setattr(PC, "_record_failure", failure)
    state = {"options": {"stall_minutes": 10}, "series": SERIES}
    current = {"id": "PC-SERIES-P1-1", "socket": "[ap:CHECK1]", "session": "ses_checker",
               "piece": "P1", "number": 1, "phase": "landed", "attempts": [], "landed": None}
    with pytest.raises(FailedReport, match="follow-up" if has_report else "no report"):
        PC._land_check(Run(), Runtime(), state, current)


def test_missing_report_restarts_once_on_the_same_agent(process_fixture):
    runtime = CheckRuntime(check_results=[None, None])
    assert R.start(check_args(), runtime=runtime) == 3
    state = view()
    record = state["piece_checks"][0]
    assert state["outcome"]["reason"] == "check_due"
    assert [a["status"] for a in record["attempts"]] == ["no_report", "no_report"]
    assert [s["agent"] for s in runtime.check_started] == ["checker-a", "checker-a"]
    assert len(runtime.follow_ups) == 0


def test_provider_failure_restarts_once_on_the_next_agent(process_fixture):
    runtime = CheckRuntime(check_results=[None], provider_errors=2)
    assert R.start(check_args(), runtime=runtime) == 3
    state = view()
    record = state["piece_checks"][0]
    assert [a["status"] for a in record["attempts"]] == ["provider_error", "provider_error"]
    assert [s["agent"] for s in runtime.check_started] == ["checker-a", "checker-b"]


def test_unknown_start_is_reconciled_not_replaced(process_fixture):
    runtime = CheckRuntime(check_results=[ACCEPT_RESULT], unknown_find=True, die={"after start": True})
    with pytest.raises(OwnerDied):
        R.start(check_args("--unknown-minutes", "0.0001"), runtime=runtime)
    started = len(runtime.check_started)
    # The unobserved start is never replaced by another checker; the unknown window
    # expires and the stop names it.
    assert R.owner(run_of(), runtime=runtime) == 3
    state = view()
    assert state["outcome"]["reason"] == "crashed"
    assert len(runtime.check_started) == started and len(runtime.follow_ups) == 0


@pytest.mark.parametrize("kill", [
    "before capture", "after capture", "after start", "after result",
    "after application", "after reopen", "second check",
])
def test_recovery_at_every_checker_effect(process_fixture, kill):
    runtime = CheckRuntime(landings=repair_landings(), check_results=[CHEAP_RESULT, ACCEPT_RESULT],
                           die={kill: True})
    with pytest.raises(OwnerDied):
        R.start(check_args(), runtime=runtime)
    # Public resume still refuses while this owner is alive.
    with pytest.raises(R.FormError, match="The series owner is already running"):
        R.resume(R.parser().parse_args(["resume", "--series", SERIES]), runtime=runtime)
    # The same owner re-enters and recovers the journaled phase.
    assert R.owner(run_of(), runtime=runtime) == 0
    state = view()
    assert state["outcome"]["reason"] == "series_done"
    assert state["done"] == ["P1", "P2", "P3"] and state["reopened"] == {}
    # The same artifacts and ids, applied once.
    check_titles = [c[1] for c in runtime.captures if c[1].startswith("🔎 Piece check")]
    assert len(check_titles) == 2 and len(set(check_titles)) == 2
    app_titles = [c[1] for c in runtime.captures if c[1].startswith("Piece check application")]
    assert len(app_titles) == 2 and len(set(app_titles)) == 2
    records = state["piece_checks"]
    assert [r["number"] for r in records] == [1, 2] and all(r["phase"] == "applied" for r in records)
    # The credit and the reopen were each applied exactly once.
    assert len(runtime.started) == 3 and len(runtime.check_started) == 2
    assert len([c for c in runtime.captures if c[1].startswith("⏳")]) == 2
    assert [{key: row[key] for key in ("piece", "ruling", "check")}
            for row in state["reopen_orders"]] == [
        {"piece": "P1", "ruling": "[ap:DECISION]", "check": records[0]["socket"]}]


def held_pieces():
    """One landing holds both P1 (a doubted high piece) and P10 (a planned check)."""
    return [piece("P1", risk="high", route="tests-first"), piece("P10", check="after"),
            piece("P2", after=["P1", "P10"]), piece("P3")]


def test_packet_contains_only_the_selected_piece(process_fixture):
    runtime = CheckRuntime(heads=process_fixture, pieces=held_pieces(), delegation=("P1",),
                           check_results=[Submission("accept", "fine")])
    runtime.landings = [addendum(pieces_done=["P1", "P10"], confidence="low",
                                 next_step="Land both pieces"),
                        addendum(landing="done", pieces_done=["P2", "P3"],
                                 next_step="Finish the series")]
    assert R.start(check_args(), runtime=runtime) == 3
    state = view()
    # A held piece without a delegation entry escalates naming the source.
    assert state["outcome"]["reason"] == "check_due"
    assert "P10" in state["outcome"]["detail"] and "no selection" in state["outcome"]["detail"]
    assert len(runtime.started) == 1 and len(runtime.check_started) == 1
    leg = next(l for l in state["legs"] if l["leg"] == 1)
    tail = "\n".join(f"facts line {n} of an unrelated large Result tail" for n in range(400))
    runtime.notes[leg["socket"]] += "\n```yaml\nfacts: {attempts: 1}\n```\n" + tail
    packet = PC.piece_check_packet(state, leg, "P1", 1)
    # The exact selected prose and complete field values, never P10's.
    assert packet["paragraph"] == PROSE["P1"] and PROSE["P10"] not in packet["note"]
    # The armed block is the plan's own piece, without the live scheduling state.
    assert packet["block"] == {key: value for key, value in state["plan"]["pieces"][0].items()
                               if key != "state"}
    assert packet["block"]["done_when"][0]["expect"] == {"exit": 0}
    assert packet["prerequisites"] == []
    # Named bindings and contract windows with their digests.
    assert [b["id"] for b in packet["bindings"]] == ["S1"]
    assert packet["contract"][0]["text"] == "Contract window line one.\nContract window line two."
    assert "Contract window line three" not in packet["note"]
    # The leg's addendum and departures, the evaluation's check lines, the pins.
    assert packet["leg"]["addendum"]["pieces_done"] == ["P1", "P10"]
    assert any(line.startswith("C14a · stop") for line in packet["leg"]["check_lines"])
    assert packet["pins"] == {"from": "arm0", "to": "leg1h",
                              "prompt_sha256": state["standing_prompt"]["sha256"]}
    assert "doubt" in packet["check"]["reason"]
    assert packet["check"]["id"] == "PC-SERIES-P1-1"
    assert "PC-SERIES-P1-1" in packet["note"]
    # Excludes other pieces, logs and YAML fences.
    assert "```" not in packet["note"] and "facts line" not in packet["note"]
    assert PROSE["P2"] not in packet["note"] and PROSE["P3"] not in packet["note"]
    assert PC.SELECTION_INSTRUCTION in packet["note"]
    # A piece with no selection is refused rather than inferred.
    with pytest.raises(PC.ReturnRuleError, match="P10"):
        PC.piece_check_packet(state, leg, "P10", 1)


def test_packet_selects_p10_not_p1_by_exact_heading(process_fixture):
    runtime = CheckRuntime(heads=process_fixture, pieces=held_pieces(), delegation=("P10",))
    runtime.landings = [addendum(pieces_done=["P1", "P10"], confidence="low",
                                 next_step="Land both pieces"),
                        addendum(landing="done", pieces_done=["P2", "P3"],
                                 next_step="Finish the series")]
    assert R.start(check_args(), runtime=runtime) == 3
    state = view()
    assert "P1" in state["outcome"]["detail"] and "no selection" in state["outcome"]["detail"]
    assert runtime.check_started == []
    leg = next(l for l in state["legs"] if l["leg"] == 1)
    packet = PC.piece_check_packet(state, leg, "P10", 1)
    assert packet["paragraph"] == PROSE["P10"] and PROSE["P1"] not in packet["note"]
    assert packet["block"]["id"] == "P10"


def test_packet_preserves_file_locator_and_unknown_evidence(process_fixture):
    runtime = CheckRuntime(heads=process_fixture, pieces=held_pieces(), delegation=("P1",),
                           check_results=[Submission("accept", "fine")])
    runtime.landings = [addendum(pieces_done=["P1", "P10"], confidence="low")]
    assert R.start(check_args(), runtime=runtime) == 3
    state = view()
    leg = state["legs"][0]
    locator = {"handle": "[ap:ENTRY]", "key": "P1.1", "file": "/fixture/evaluation.json",
               "json_path": ["facts", "claims", 0], "bytes": 123, "sha256": "a" * 64}
    leg["check_selection"] = {
        "checks": [{"id": "C8", "status": "back", "evidence": locator}],
        "issues": [{"id": "P1.1", "piece": "P1", "result": "red", "run": "test command",
                    "exit": 2, "stdout_chars": 999, "evidence": locator}],
    }
    packet = PC.piece_check_packet(state, leg, "P1", 1)
    encoded = json.dumps(locator, ensure_ascii=False, sort_keys=True)
    assert encoded in packet["leg"]["check_lines"][0]
    assert encoded in packet["leg"]["red_or_unknown"][0]
    assert "closing:" not in packet["note"]
    leg["check_selection"] = {"status": "unknown", "detail": "Evidence file missing",
                              "evidence": locator}
    packet = PC.piece_check_packet(state, leg, "P1", 1)
    assert "Evidence unknown" in packet["note"] and encoded in packet["note"]


def test_second_packet_carries_reproductions(process_fixture):
    runtime = CheckRuntime(heads=process_fixture, landings=repair_landings(),
                           check_results=[CHEAP_RESULT, ACCEPT_RESULT])
    assert R.start(check_args(), runtime=runtime) == 0
    state = view()
    sockets = [r["socket"] for r in state["piece_checks"]]
    first, second = (runtime.notes[s] for s in sockets)
    # The first reproductions and findings, with their handle.
    assert "F1: the helper returns None on empty input" in second
    assert "Reproduction: run the helper empty" in second
    assert sockets[0] in second
    # The correct new range: the repair leg's base and head, not the first check's.
    assert f"range leg1h..leg2h" in second
    assert "arm0..leg1h" not in second
    # Not an entire old leg or check history: the first check's own packet and the
    # first leg's addendum are absent.
    assert "Why this piece is checked\n\nPiece P1 · check 1" not in second
    assert "Land the helper" not in second and "Repair the helper" in second
    assert second.count("session_role: PIECE_CHECKER") == 1


def test_prescreen_carries_the_piece_check_summary(process_fixture, tmp_path, monkeypatch):
    runtime = CheckRuntime(heads=process_fixture, landings=repair_landings(),
                           check_results=[CHEAP_RESULT, ACCEPT_RESULT])
    assert R.start(check_args("--scratch", str(tmp_path)), runtime=runtime) == 0
    state = view()
    monkeypatch.setattr(R, "build_prescreen", BUILD_PRESCREEN)
    monkeypatch.setattr(R, "git_facts", lambda worktree, previous, **kw: R.known({
        "base": previous, "head": process_fixture["head"], "tree": "tree", "pushed": True,
        "files": ["scripts/x.py"], "empty": False, "diff_stat": " scripts/x.py | 1 +",
        "source_diff": "diff --git a/scripts/x.py", "base_tests": ["scripts/test_x.py::test_a"],
        "integrity": [], "acceptance": {}, "baseline_acceptance": None}))
    runtime.prescreen_worktrees = lambda worktree, paths, facts: R.known(
        {"blind_start": "fixture"})
    runtime.run_prescreen = lambda command, worktree: R.known(
        {"run": command, "exit": 0, "stdout": "", "stderr": ""})
    result = BUILD_PRESCREEN(state, runtime)
    assert "piece_checks" in result["sections"]
    rows = result["sections"]["piece_checks"]
    assert [a["piece"] for a in rows["applications"]] == ["P1", "P1"]
    assert rows["repairs"] == [{"series": SERIES, "piece": "P1",
                                "check": state["piece_checks"][0]["socket"],
                                "ruling": "[ap:DECISION]"}]
    assert len(rows["attempts"]) == 2 and rows["unresolved"] == []
    assert "## Piece checks" in runtime.notes[result["handle"]]


# The incident shape, the probe's input: its first eight lines leave the ```yaml fence open.
CUT = ("# Program title\n\nFull program on Dan's go: mission prose.\n\nSkyView [ap:SKY] · Brief [ap:B]\n\n"
       "```yaml\nprogram_interface:\n  state: x\n```\n\nLater prose.\n")
SHELL = "```bash\ngit diff a..b\n```\n\nno finding\n\n```bash\nbash scripts/run_tests.sh scripts/test_x.py\n```\n\n"
# Test 3's contract window: lines 1–2 open a ```text block that line 3 closes.
SPEC_OPEN = "```text\nContract window line two.\n```\nContract window line three.\n"


def test_cut_purpose_fence_keeps_the_committed_verdict(process_fixture):
    runtime = CheckRuntime(heads=process_fixture,
                           check_results=[Submission("accept", "real terminal line",
                                                     findings=SHELL + "no finding")])
    runtime.notes["[ap:PROG]"] = CUT
    result = R.start(check_args(), runtime=runtime)
    state = view()
    assert result == 0 and state["outcome"]["reason"] == "series_done"
    verdict = state["piece_checks"][0]["verdict"]
    assert verdict["verdict"] == "accept" and verdict["reason"] == "real terminal line"
    packet = next(c[2] for c in runtime.captures if c[1].startswith("🔎 Piece check"))
    assert "mission prose" in packet and "SkyView [ap:SKY]" in packet and "[ap:PROG]" in packet
    assert "```" not in packet


def test_already_armed_purpose_renders_without_fences(process_fixture):
    runtime = CheckRuntime(heads=process_fixture)
    assert R.start(check_args(), runtime=runtime) == 0
    state = view()
    leg = next(l for l in state["legs"] if l["leg"] == 1)
    # What a series armed before the repair holds: the raw eight-line cut, fence open.
    state["piece_check"]["purpose"]["text"] = "\n".join(CUT.splitlines()[:8])
    packet = PC.piece_check_packet(state, leg, "P1", 1)
    assert "```" not in packet["note"] and "mission prose" in packet["note"]
    assert state["piece_check"]["purpose"]["text"].endswith("program_interface:")


def test_exact_excerpt_left_open_is_closed_in_the_packet(process_fixture):
    runtime = CheckRuntime(heads=process_fixture)
    runtime.notes["[ap:SPEC]"] = SPEC_OPEN
    assert R.start(check_args(), runtime=runtime) == 0
    state = view()
    window = state["piece_check"]["sources"]["P1"]["contract"][0]
    assert window["text"] == "```text\nContract window line two."
    assert window["sha256"] == R.prompt_sha256("```text\nContract window line two.")
    assert state["piece_checks"][0]["verdict"]["reason"] == "nothing reproduced that later pieces build on"
    packet = next(c[2] for c in runtime.captures if c[1].startswith("🔎 Piece check"))
    assert "```text\nContract window line two.\n```\n" in packet


def test_fence_free_purpose_is_unchanged(process_fixture):
    runtime = CheckRuntime(heads=process_fixture)
    assert R.start(check_args(), runtime=runtime) == 0
    record = view()["piece_checks"][0]
    packet = runtime.notes[record["socket"]]
    assert ("Program purpose [ap:PROG]: Keep the relay cheap while judgment stays"
            " with the Conductor.\n") in packet
