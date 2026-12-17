"""v2 contract tests for the relay's own piece checks (U2 [ap:YTGG90] §§5.1, 6.4–6.6):
plain accept, one cheap repair with a second check, escalation and failure cases, the
piece-only packet with its explicit context index, and the prescribed standing-prompt
layout (the pieces block before the piece headings).

The relay is now an explicit step machine: ``relay start`` only arms the series and every
advance is one ``relay step`` act. These tests drive ``start``/``step`` through a fake
``Runtime`` that answers only the v2 seam — stage starts via M1 attach, seat-addressed
rings, one keyed BACK steer, close, capture and read — while every checker verdict is the
committed ``relay_piece_checks.verdict`` row, never a line of its note. Zero polling, zero
owner process, zero ``sys.modules`` substitution."""
import contextlib
import copy
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

import oc_relay as R
import relay_piece_checks as PC
from test_relay_sqlite_fixtures import engine_root, handup_refs

SERIES = "[ap:SERIES]"
SILENT = object()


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


def view(series: str = SERIES) -> dict:
    with R.RelayRun(series) as run:
        return run.read()


def run_of(series: str = SERIES):
    return R.RelayRun(series)


class StageRuntime:
    """The v2 Runtime seam without a live API, ledger, process launch or git write.

    ``start_stage`` attaches the session through the real RelayStore CAS and immediately
    simulates the worker's landing (a leg's committed hand-up, or a checker's committed
    verdict row); ``stage_ring_passed`` answers from those simulated landings; one keyed
    BACK is simulated by ``send_stage_back``. Nothing polls and no note line is parsed.
    """
    def __init__(self, pieces=None, landings=None, check_results=None, *, delegation=("P1",),
                 followup_fix=None, fence_first=False, heads=None, back_eligible=True):
        self.prompt, self.plan = standing_text(pieces or [
            piece("P1", check="after"), piece("P2", after=["P1"]), piece("P3")],
            fence_first=fence_first)
        first = header(**R.next_seat(self.plan["pieces"], set()))
        first["standing_prompt"]["sha256"] = R.prompt_sha256(self.prompt)
        self.notes = {SERIES: "Series dock", "[ap:SPROMP]": self.prompt,
                      "[ap:FIRSTL]": R.leg_note(first, [], series_ap=SERIES),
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
        self.heads = heads if heads is not None else {"head": "arm0"}
        self.back_eligible = back_eligible
        self.captures, self.appends = [], []
        self.messages = {}
        self.passed, self.alive = set(), set()
        self.back_rings = set()
        self.back_sent = []
        self.completed_rings = []
        self.leg_starts, self.check_starts = [], []
        self.series = SERIES
        self.program = "[ap:PROG]"
        self.store = None
        self.env = None
        self.next_mid = 100
        self.on_check_landing = None

    # ---------------------------------------------------------------- Workflowy reads
    def read(self, handle):
        return self.names.get(handle, "Fixture node"), self.notes[handle]

    def children(self, handle):
        return copy.deepcopy(self.child_rows.get(handle, []))

    def capture(self, parent, name, note):
        handle = f"[ap:CAP{len(self.captures):04d}]"
        self.captures.append((parent, name, note))
        self.names[handle], self.notes[handle] = name, note
        self.child_rows.setdefault(parent, []).append({"uuid": handle, "name": name})
        return handle

    def create_dock(self, parent, topic, description):
        handle = f"[ap:DOCK{len(self.captures):04d}]"
        self.captures.append((parent, topic, description))
        self.names[handle], self.notes[handle] = topic, description
        self.child_rows.setdefault(parent, []).append({"uuid": handle, "name": topic})
        return handle

    def append(self, handle, text, separator="\n\n"):
        self.appends.append((handle, text))
        self.notes[handle] = self.notes.get(handle, "") + separator + text

    def replace_slots(self, handle, replacements):
        for token, value in replacements.items():
            self.notes[handle] = self.notes[handle].replace(token, value)
        return True

    # ------------------------------------------------------------- relay bookkeeping
    def validate_agent(self, agent):
        if agent == "unknown-agent":
            raise R.FormError("Unknown agent")

    def require_conductor_seat(self, program, *, run=None):
        return "ses_conductor"

    def register_dev_root(self, *, program, kind, path):
        return None

    def close_stage_session(self, sid, *, run=None):
        self.alive.discard(sid)
        return {"session": sid, "state": "closed"}

    def run_claim(self, item, git, worktree, **kw):
        return R.known({"run": item["run"], "exit": 0, "stdout": "", "stderr": ""})

    def claim_batch(self, git, worktree):
        return contextlib.nullcontext(lambda item, evidence: self.run_claim(item, evidence, worktree))

    def prescreen_worktrees(self, worktree, paths, facts):
        return R.known({"blind_start": "fixture"})

    def run_prescreen(self, command, worktree):
        return R.known({"run": command, "exit": 0, "stdout": "", "stderr": ""})

    # ------------------------------------------------------------ stage seam (v2 only)
    def _message(self, stage):
        self.next_mid += 1
        self.messages[self.next_mid] = stage
        return self.next_mid

    def start_stage(self, *, run, series, program, stage_kind, stage_key, stage_name,
                    attempt_num, role, socket, body, agent=None):
        state = run.read()
        if stage_kind == "leg":
            leg = next(item for item in state["legs"] if item["leg"] == int(stage_key))
            sid = f"ses_leg{len(self.leg_starts) + 1}"
            mid = self._message(stage_name)
            row, attached = run.writer.attach_stage_session(
                series, stage_kind="leg", stage_key=int(stage_key), attempt_num=attempt_num,
                session_id=sid, m1_message_id=mid, agent=agent)
            assert attached, "the fake leg attach must win its CAS"
            value = self.landings[len(self.leg_starts)]
            self.leg_starts.append({"session": sid, "agent": agent, "socket": socket,
                                    "stage": stage_name, "leg": int(stage_key)})
            self.heads["head"] = f"leg{len(self.leg_starts)}h"
            run.writer.record_handup(
                run.series, int(stage_key), landing=value["landing"], confidence=value["confidence"],
                flag=value["flag"], pieces_done=value["pieces_done"],
                piece_open=value.get("piece_open"), next_step=value.get("next_step"),
                head_sha=self.heads["head"], leg_status="held", refs=handup_refs(value))
            self.notes[socket] = self.notes.get(socket, leg["socket"]) + (
                "\n## Result\n" + fenced({"addendum": value}))
            self.names[socket] = (f"⚖️ RESULT · Unit · Leg {int(stage_key)} · continues · @abc "
                                  "· contract [ap:CLAUSE] · 1/1/1")
            self.passed.add(mid)
            return {"session": row["session_id"], "m1_message_id": int(row["m1_message_id"]),
                    "agent": row.get("agent") or agent, "conflict": False, "deduped": False}
        assert stage_kind == "piece_check"
        record = next(item for item in state["piece_checks"] if item["id"] == stage_key)
        sid = f"check_{len(self.check_starts) + 1}"
        mid = self._message(stage_name)
        row, attached = run.writer.attach_stage_session(
            series, stage_kind="piece_check", stage_key=str(stage_key), attempt_num=attempt_num,
            session_id=sid, m1_message_id=mid, agent=agent)
        assert attached, "the fake checker attach must win its CAS"
        self.check_starts.append({"session": sid, "agent": agent, "socket": socket,
                                  "check": str(stage_key)})
        entry = self.check_results.pop(0) if self.check_results else None
        self.passed.add(mid)
        if isinstance(entry, Submission) and entry.submit:
            self._submit(run, record["socket"], str(stage_key), entry)
        elif entry is SILENT and self.back_eligible:
            self.alive.add(sid)
        if self.on_check_landing is not None:
            self.on_check_landing()
        return {"session": row["session_id"], "m1_message_id": int(row["m1_message_id"]),
                "agent": row.get("agent") or agent, "conflict": False, "deduped": False}

    def _submit(self, run, socket, check_id, entry):
        self.notes[socket] = self.notes.get(socket, "") + (
            "\n## Result\n\n## Check\n\n" + (entry.findings or "no finding") + "\n")
        run.writer.submit_piece_check(
            run.series, check_id, verdict=entry.verdict, phase="resolved",
            note=entry.note_text(), verdict_reason=entry.reason,
            findings_text=entry.findings or entry.note_text(), socket_ap=socket,
            session_id=next(s["session"] for s in self.check_starts if s["socket"] == socket))

    def ensure_stage_back_ring(self, *, series, program, stage_name, attempt_num, back_message_id):
        key = (stage_name, attempt_num, int(back_message_id))
        if key in self.back_rings:
            return False
        self.back_rings.add(key)
        self.completed_rings.append(key)
        return True

    def stage_ring_passed(self, message_id, *, seat):
        return int(message_id) in self.passed

    def session_eligible_for_back(self, sid):
        return sid in self.alive

    def send_stage_back(self, *, run, series, program, stage_kind, stage_key, stage_name,
                        attempt_num, session_id, socket, body, reason=""):
        mid = self._message(stage_name)
        self.back_sent.append({"stage": stage_name, "session": session_id, "body": body, "mid": mid})
        run.writer.record_stage_back(
            series, stage_kind=stage_kind, stage_key=stage_key, attempt_num=attempt_num,
            back_message_id=mid, reason=reason)
        self.passed.add(mid)
        self.alive.discard(session_id)
        if self.followup_fix is not None:
            record = next(item for item in run.read()["piece_checks"] if item["id"] == str(stage_key))
            self._submit(run, record["socket"], str(stage_key), self.followup_fix)
        self.ensure_stage_back_ring(series=series, program=program, stage_name=stage_name,
                                    attempt_num=attempt_num, back_message_id=mid)
        return mid


def fake_prescreen(state, runtime, **kw):
    sections = {"done_when_trace": {"status": "available", "items": [
        {**item, "status": "available", "result": "green" if item["kind"] != "review" else "review"}
        for record in kw.get("records", [state]) for p in record["plan"]["pieces"]
        for item in p["done_when"]]}}
    handle = runtime.capture(state["series"], "🔬 Pre-screen", fenced({"paths": {}}))
    return {"handle": handle, "paths": {}, "base": kw.get("base") or state["base"], "head": state["head"],
            "sections": sections, "worktrees": {"status": "available"}}


@pytest.fixture
def relay_world(tmp_path, monkeypatch):
    """One private engine DB, a private HOME, pinned git facts and the fixture pre-screen."""
    heads = {"head": "arm0"}
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    engine_root(tmp_path, monkeypatch)
    monkeypatch.setattr(R, "git_facts", lambda worktree, previous, **kw: R.known({
        "base": previous, "head": heads["head"], "tree": "tree", "pushed": True,
        "files": ["scripts/x.py"], "empty": False, "diff_stat": " scripts/x.py | 1 +",
        "integrity": []}))
    monkeypatch.setattr(R, "build_prescreen", fake_prescreen)
    return heads


def check_args(tmp_path, *flags, agents="checker-a,checker-b", ruling="[ap:DECISION]"):
    values = ["start", "--series", SERIES, "--program", "[ap:PROG]",
              "--agent", "cheap-one,cheap-two", "--round", "--scratch", str(tmp_path / "scratch")]
    if ruling is not None:
        values += ["--piece-check-ruling", ruling]
    if agents is not None:
        values += ["--piece-check-agent", agents]
    return R.parser().parse_args([*values, *flags])


def plain_args(tmp_path, *flags):
    return R.parser().parse_args(["start", "--series", SERIES, "--program", "[ap:PROG]",
                                   "--agent", "cheap-one,cheap-two", "--round",
                                   "--scratch", str(tmp_path / "scratch"), *flags])


def step_args():
    return R.parser().parse_args(["step", "--series", SERIES, "--json"])


def reset_engine(tmp_path, monkeypatch):
    """Delete the private store AND the staged evidence, then recreate the v2 schemas."""
    path = Path(os.environ["OC_ENGINE_DIR"]) / "engine.sqlite3"
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    shutil.rmtree(Path(tmp_path) / "scratch", ignore_errors=True)
    engine_root(tmp_path, monkeypatch)


def steps(runtime, *, max_steps=240):
    """Drive explicit ``relay step`` acts until the terminal report exists."""
    for _ in range(max_steps):
        R.step(step_args(), runtime=runtime)
        state = view()
        if state.get("outcome") and (state.get("report") or state.get("report_error")):
            return state["outcome"]["code"]
    raise AssertionError("the step machine did not reach a terminal report")


def drive(runtime, args, *, max_steps=240):
    """Arm once, then drive explicit ``relay step`` acts until the terminal report exists."""
    assert R.start(args, runtime=runtime) == 0
    return steps(runtime, max_steps=max_steps)


def report_of(runtime):
    note = next(note for (_, name, note) in reversed(runtime.captures)
                if name.startswith("📊 Series report"))
    return yaml.safe_load(note.split("```yaml\n", 1)[1].rsplit("```", 1)[0])["series_report"]


def application_block(runtime, handle):
    _, note = runtime.read(handle)
    return yaml.safe_load(note.split("```yaml\n", 1)[1].rsplit("```", 1)[0])["piece_check_application"]


CHEAP = "F1: the helper returns None on empty input. Reproduction: run the helper empty → observed None, expected 1."
CHEAP_RESULT = Submission("repair: cheap", "a reproduced defect the cheap seat can fix", findings=CHEAP)
ACCEPT = "no finding"
ACCEPT_RESULT = Submission("accept", "nothing reproduced that later pieces build on", findings=ACCEPT)


def test_standing_delegation_and_plain_accept(relay_world, tmp_path, monkeypatch):
    runtime = StageRuntime(heads=relay_world, check_results=[ACCEPT_RESULT])
    assert drive(runtime, check_args(tmp_path)) == 0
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
    # One independently stamped checker, started by a stage attach (never by a title scan).
    assert len(runtime.check_starts) == 1 and len(runtime.leg_starts) == 2
    record = state["piece_checks"][0]
    assert record["id"] == "PC-SERIES-P1-1" and record["leg"] == 1 and record["kind"] == "build"
    assert record["pins"]["from"] == "arm0" and record["pins"]["to"] == "leg1h"
    assert record["session"].startswith("check_") and record["m1_message_id"]
    packet = runtime.notes[record["socket"]]
    assert PC.SELECTION_INSTRUCTION in packet and "```" not in packet
    assert "session_role: PIECE_CHECKER" in packet
    assert 'relay piece-check submit --series "[ap:SERIES]" --check-id PC-SERIES-P1-1' in packet
    # The mechanical application is captured under the standing DECISION and cited.
    title = "Piece check application · [ap:SERIES] · P1 · 1"
    assert [c[1] for c in runtime.captures].count(title) == 1
    block = application_block(runtime, record["application"])
    assert block["verdict"] == "accept" and block["ruling"] == "[ap:DECISION]"
    assert block["action"] == "release" and block["from"] == "arm0" and block["to"] == "leg1h"
    # The plain accept continues the owner with no Conductor stop exposed.
    assert state["outcome"]["reason"] == "series_done" and not state.get("stops")
    assert state["done"] == ["P1", "P2", "P3"] and not state["reopened"]
    assert state["piece_check_phase"]["active"] is False
    report = report_of(runtime)
    assert report["piece_checks"]["applications"]["count"] == 1
    assert report["piece_checks"]["unresolved"]["count"] == 0
    # Without the two flags the existing Conductor-driven path is unchanged.
    reset_engine(tmp_path, monkeypatch)
    runtime = StageRuntime(heads=relay_world)
    assert drive(runtime, plain_args(tmp_path)) == 3
    state = view()
    assert state["outcome"]["reason"] == "check_due"
    assert runtime.check_starts == [] and state["piece_check"] is None


def test_pieces_block_before_the_headings_still_yields_each_pieces_prose(relay_world, tmp_path):
    """The prescribed standing-prompt layout (PROMPT AUTHOR [ap:IULRU4] §5): the
    pieces block first, each piece's prose after it. The prose window is bounded
    by a fence only when the fence follows the heading, so arming resolves every
    piece instead of refusing an empty window."""
    runtime = StageRuntime(heads=relay_world, fence_first=True, delegation=("P1", "P2", "P3"))
    assert R.start(check_args(tmp_path), runtime=runtime) == 0
    state = view()
    sources = state["piece_check"]["sources"]
    assert [sources[pid]["paragraph"] for pid in ("P1", "P2", "P3")] == [
        PROSE["P1"], PROSE["P2"], PROSE["P3"]]
    # The packet builder carries the selected piece's verbatim prose.
    packet = PC.piece_check_packet(state, state["legs"][0], "P1", 1)
    assert "## The piece\n\n" + PROSE["P1"] in packet["note"]


@pytest.mark.parametrize("missing", ["ruling", "agent"])
def test_delegation_arming_fields_validate_together(relay_world, tmp_path, missing):
    runtime = StageRuntime()
    args = check_args(tmp_path, ruling=None if missing == "ruling" else "[ap:DECISION]",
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
def test_delegation_arming_refuses_malformed_selections(relay_world, tmp_path, mutate):
    runtime = StageRuntime()
    runtime.notes["[ap:DECISION]"] = mutate(runtime.notes["[ap:DECISION]"])
    with pytest.raises(R.FormError):
        R.validate_start(check_args(tmp_path), runtime)


def test_cheap_repair_then_accept(relay_world, tmp_path):
    runtime = StageRuntime(heads=relay_world, landings=repair_landings(),
                           check_results=[CHEAP_RESULT, ACCEPT_RESULT])
    assert drive(runtime, check_args(tmp_path)) == 0
    state = view()
    # The first cheap repair removes only that piece from done through the reopen
    # transition, keeps its check handle in Re-opened and runs the repair alone.
    assert len(runtime.leg_starts) == 3 and len(runtime.check_starts) == 2
    repair = runtime.leg_starts[1]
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
    # Two checks, two applications: each effect captured once.
    assert len([c for c in runtime.captures if c[1].startswith("🔎 Piece check")]) == 2
    assert len([c for c in runtime.captures if c[1].startswith("Piece check application")]) == 2


@pytest.mark.parametrize("frontier", [False, True])
def test_cheap_repair_on_a_frontier_piece_uses_its_own_implementer(relay_world, tmp_path, frontier):
    pieces = [piece("P1", risk="high" if frontier else "low",
                    route="frontier" if frontier else None, check="after"),
              piece("P2", after=["P1"]), piece("P3")]
    runtime = StageRuntime(pieces=pieces, landings=repair_landings(),
                           check_results=[CHEAP_RESULT, ACCEPT_RESULT])
    assert drive(runtime, check_args(tmp_path, "--implementer-agent", "frontier")) == 0
    roles = [R.parse_leg_header(runtime.notes[s["socket"]])["series_leg"]["role"]
             for s in runtime.leg_starts]
    assert roles == ["implementer" if frontier else "step-down implementer",
                     "implementer" if frontier else "step-down implementer",
                     "step-down implementer"]
    assert view()["done"] == ["P1", "P2", "P3"]


@pytest.mark.parametrize("first,second", [
    ("repair: frontier", None), ("contract", None),
    ("repair: cheap", "repair: cheap"), ("repair: cheap", "repair: frontier"),
    ("repair: cheap", "contract"),
])
def test_second_non_accept_and_other_verdicts_escalate(relay_world, tmp_path, first, second):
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
    runtime = StageRuntime(landings=repair_landings(), check_results=results)
    assert drive(runtime, check_args(tmp_path)) == 3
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
        assert runtime.leg_starts and "P1" in state["done"]  # no repair was started
    assert len(runtime.check_starts) == len(records)
    # No second automatic repair and no guessed step-up: only the first check's
    # cheap verdict ever reopens, and a second non-accept reopens nothing.
    assert [r.get("action") for r in records] == (["reopen", None] if second else [None])
    assert state["pending"] == {} and (state["reopened"] == {} if second is None else True)


def test_mixed_causes_cap_and_cancel_are_preserved(relay_world, tmp_path, monkeypatch):
    # C14a with C16 keeps the existing stop with every cause; no checker starts.
    # Leg 1 spills P2 quietly; leg 2 spills P3 while claiming a doubted high P2,
    # so the spill limit and the doubt hold land together.
    pieces = [piece("P1"), piece("P2", risk="high", route="tests-first", after=["P1"]),
              piece("P3", after=["P2"])]
    runtime = StageRuntime(pieces=pieces, landings=[
        addendum(landing="continues", pieces_done=["P1"], piece_open="P2: halfway",
                 next_step="Continue P2"),
        addendum(landing="continues", pieces_done=["P2"], piece_open="P3: halfway",
                 confidence="low", next_step="Continue P3")])
    assert drive(runtime, check_args(tmp_path)) == 3
    state = view()
    assert state["outcome"]["reason"] == "check_due"
    details = state["outcome"]["detail"].splitlines()
    assert any(line.startswith("C14a · check_due") for line in details)
    assert any(line.startswith("C16 · spill_limit") for line in details)
    assert len(runtime.leg_starts) == 2
    assert runtime.check_starts == [] and state["piece_check_phase"] is None

    # C17 still closes at the cap: the held stop never diverts the close.
    reset_engine(tmp_path, monkeypatch)
    runtime = StageRuntime(landings=[addendum(pieces_done=["P1"], next_step="Land the helper")])
    assert drive(runtime, check_args(tmp_path, "--legs", "1")) == 3
    state = view()
    assert state["outcome"]["reason"] == "cap_reached"
    assert runtime.check_starts == []


def test_a_cancel_during_a_check_collects_it_and_starts_nothing(relay_world, tmp_path):
    pieces = [piece("P1", check="after"), piece("P2", after=["P1"]), piece("P3")]
    runtime = StageRuntime(pieces=pieces, check_results=[ACCEPT_RESULT])

    def cancel_after_first_check():
        R.cancel(R.parser().parse_args(["cancel", "--series", SERIES]), runtime=runtime)

    runtime.on_check_landing = cancel_after_first_check
    assert drive(runtime, check_args(tmp_path)) == 3
    state = view()
    assert state["outcome"]["reason"] == "cancelled"
    assert len(runtime.leg_starts) == 1 and state["done"] == ["P1"]
    assert len(runtime.check_starts) == 1 and len(state["piece_checks"]) == 1
    assert state["piece_checks"][0]["phase"] == "applied"


def test_a_missing_verdict_gets_one_keyed_back_then_fails(relay_world, tmp_path):
    """A checker that ring-lands without a committed row gets exactly one keyed BACK;
    still empty, the check fails without a repair and the stop names it."""
    runtime = StageRuntime(check_results=[SILENT])
    assert drive(runtime, check_args(tmp_path)) == 3
    state = view()
    assert state["outcome"]["reason"] == "check_due"
    assert len(runtime.back_sent) == 1
    assert "PC-SERIES-P1-1" in runtime.back_sent[0]["body"]
    assert 'relay piece-check submit --series "[ap:SERIES]" --check-id PC-SERIES-P1-1' in (
        runtime.back_sent[0]["body"])
    assert state["piece_checks"][0]["phase"] == "failed"
    assert state["piece_checks"][0]["back_message_id"] == runtime.back_sent[0]["mid"]
    assert runtime.check_starts and len(runtime.leg_starts) == 1  # no repair, no dependant
    assert len(runtime.check_starts) == 1  # never restarted as a fresh checker


def test_a_committed_verdict_after_back_continues(relay_world, tmp_path):
    runtime = StageRuntime(check_results=[SILENT],
                           followup_fix=Submission("accept", "fixed after the BACK",
                                                   findings="no finding"))
    assert drive(runtime, check_args(tmp_path)) == 0
    state = view()
    assert state["outcome"]["reason"] == "series_done" and len(runtime.back_sent) == 1
    assert state["piece_checks"][0]["verdict"]["reason"] == "fixed after the BACK"
    assert state["piece_checks"][0]["phase"] == "applied"


def test_a_recorded_back_without_its_ring_is_completed_first(relay_world, tmp_path):
    """The retry rule (15-s15:74): a BACK recorded without its covered ring is armed
    before any other step work, and the step reports waiting without a new send."""
    runtime = StageRuntime(check_results=[SILENT])
    assert R.start(check_args(tmp_path), runtime=runtime) == 0
    # Drive to the point where the keyed BACK has just been recorded.
    for _ in range(40):
        R.step(step_args(), runtime=runtime)
        state = view()
        if runtime.back_sent:
            break
    assert len(runtime.back_sent) == 1
    record = state["piece_checks"][0]
    assert record["phase"] == "followup"
    ring = (f"piece_check:{record['id']}", 1, int(record["back_message_id"]))
    runtime.back_rings.discard(ring)
    runtime.completed_rings.clear()
    R.step(step_args(), runtime=runtime)
    assert ring in runtime.completed_rings
    assert len(runtime.back_sent) == 1
    state = view()
    assert not state.get("outcome")


def test_old_orphan_is_not_adopted_by_a_new_evaluation(relay_world, tmp_path):
    runtime = StageRuntime()
    assert R.start(check_args(tmp_path), runtime=runtime) == 0
    with run_of(SERIES) as run:
        run.writer.open_piece_check(
            SERIES, check_id="PC-SERIES-P1-1", piece_id="P1", leg_num=1, evaluation_num=1,
            phase="prepared", check_num=1,
            pins={"prompt_sha256": run.read()["standing_prompt"]["sha256"]})
        run.writer.set_piece_check_phase(SERIES, leg_num=1, evaluation_num=2, queue=["P1"])
        state = run.read()
        PC._open_check(run, state, state["piece_check_phase"], "P1")
        current = run.read()
        assert current["piece_check_phase"]["current"] == "PC-SERIES-P1-2"
        assert [(row["id"], row["evaluation"], row["phase"]) for row in current["piece_checks"]] == [
            ("PC-SERIES-P1-1", 1, "prepared"), ("PC-SERIES-P1-2", 2, "prepared")]


def held_pieces():
    """One landing holds both P1 (a doubted high piece) and P10 (a planned check)."""
    return [piece("P1", risk="high", route="tests-first"), piece("P10", check="after"),
            piece("P2", after=["P1", "P10"]), piece("P3")]


def test_packet_contains_only_the_selected_piece(relay_world, tmp_path):
    runtime = StageRuntime(heads=relay_world, pieces=held_pieces(), delegation=("P1",),
                           check_results=[Submission("accept", "fine")])
    runtime.landings = [addendum(pieces_done=["P1", "P10"], confidence="low",
                                 next_step="Land both pieces")]
    assert drive(runtime, check_args(tmp_path)) == 3
    state = view()
    # A held piece without a delegation entry escalates naming the source.
    assert state["outcome"]["reason"] == "check_due"
    assert "P10" in state["outcome"]["detail"] and "no selection" in state["outcome"]["detail"]
    assert len(runtime.leg_starts) == 1 and len(runtime.check_starts) == 1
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
    assert packet["pins"]["from"] == "arm0" and packet["pins"]["to"] == "leg1h"
    assert packet["pins"]["prompt_sha256"] == state["standing_prompt"]["sha256"]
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


def test_packet_selects_p10_not_p1_by_exact_heading(relay_world, tmp_path):
    runtime = StageRuntime(heads=relay_world, pieces=held_pieces(), delegation=("P10",))
    runtime.landings = [addendum(pieces_done=["P1", "P10"], confidence="low",
                                 next_step="Land both pieces")]
    assert drive(runtime, check_args(tmp_path)) == 3
    state = view()
    assert "P1" in state["outcome"]["detail"] and "no selection" in state["outcome"]["detail"]
    assert runtime.check_starts == []
    leg = next(l for l in state["legs"] if l["leg"] == 1)
    packet = PC.piece_check_packet(state, leg, "P10", 1)
    assert packet["paragraph"] == PROSE["P10"] and PROSE["P1"] not in packet["note"]
    assert packet["block"]["id"] == "P10"


def test_packet_preserves_file_locator_and_unknown_evidence(relay_world, tmp_path):
    runtime = StageRuntime(heads=relay_world, pieces=held_pieces(), delegation=("P1",),
                           check_results=[Submission("accept", "fine")])
    runtime.landings = [addendum(pieces_done=["P1", "P10"], confidence="low")]
    assert drive(runtime, check_args(tmp_path)) == 3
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


def test_second_packet_carries_reproductions(relay_world, tmp_path):
    runtime = StageRuntime(heads=relay_world, landings=repair_landings(),
                           check_results=[CHEAP_RESULT, ACCEPT_RESULT])
    assert drive(runtime, check_args(tmp_path)) == 0
    state = view()
    sockets = [r["socket"] for r in state["piece_checks"]]
    first, second = (runtime.notes[s] for s in sockets)
    # The first reproductions and findings, with their handle.
    assert "F1: the helper returns None on empty input" in second
    assert "Reproduction: run the helper empty" in second
    assert sockets[0] in second
    # The correct new range: the repair leg's base and head, not the first check's.
    assert "range leg1h..leg2h" in second
    assert "arm0..leg1h" not in second
    # Not an entire old leg or check history: the first check's own packet and the
    # first leg's addendum are absent.
    assert "Why this piece is checked\n\nPiece P1 · check 1" not in second
    assert "Land the helper" not in second and "Repair the helper" in second
    assert second.count("session_role: PIECE_CHECKER") == 1


def test_piece_check_rows_project_the_committed_records(relay_world, tmp_path):
    runtime = StageRuntime(heads=relay_world, landings=repair_landings(),
                           check_results=[CHEAP_RESULT, ACCEPT_RESULT])
    assert drive(runtime, check_args(tmp_path)) == 0
    state = view()
    rows = PC.piece_check_rows(state)
    assert [a["piece"] for a in rows["applications"]] == ["P1", "P1"]
    assert [r["verdict"] for r in rows["applications"]] == ["repair: cheap", "accept"]
    assert rows["repairs"] == [{"series": SERIES, "piece": "P1",
                                "check": state["piece_checks"][0]["socket"],
                                "ruling": "[ap:DECISION]"}]
    assert len(rows["attempts"]) == 2 and rows["unresolved"] == []


# The incident shape, the probe's input: its first eight lines leave the ```yaml fence open.
CUT = ("# Program title\n\nFull program on Dan's go: mission prose.\n\nSkyView [ap:SKY] · Brief [ap:B]\n\n"
       "```yaml\nprogram_interface:\n  state: x\n```\n\nLater prose.\n")
SHELL = "```bash\ngit diff a..b\n```\n\nno finding\n\n```bash\nbash scripts/run_tests.sh scripts/test_x.py\n```\n\n"
# Test 3's contract window: lines 1–2 open a ```text block that line 3 closes.
SPEC_OPEN = "```text\nContract window line two.\n```\nContract window line three.\n"


def test_cut_purpose_fence_keeps_the_committed_verdict(relay_world, tmp_path):
    runtime = StageRuntime(heads=relay_world,
                           check_results=[Submission("accept", "real terminal line",
                                                     findings=SHELL + "no finding")])
    runtime.notes["[ap:PROG]"] = CUT
    assert drive(runtime, check_args(tmp_path)) == 0
    state = view()
    assert state["outcome"]["reason"] == "series_done"
    verdict = state["piece_checks"][0]["verdict"]
    assert verdict["verdict"] == "accept" and verdict["reason"] == "real terminal line"
    packet = next(c[2] for c in runtime.captures if c[1].startswith("🔎 Piece check"))
    assert "mission prose" in packet and "SkyView [ap:SKY]" in packet and "[ap:PROG]" in packet
    assert "```" not in packet


def test_already_armed_purpose_renders_without_fences(relay_world, tmp_path):
    runtime = StageRuntime(heads=relay_world)
    assert R.start(check_args(tmp_path), runtime=runtime) == 0
    state = view()
    leg = next(l for l in state["legs"] if l["leg"] == 1)
    # What a series armed before the repair holds: the raw eight-line cut, fence open.
    state["piece_check"]["purpose"]["text"] = "\n".join(CUT.splitlines()[:8])
    packet = PC.piece_check_packet(state, leg, "P1", 1)
    assert "```" not in packet["note"] and "mission prose" in packet["note"]
    assert state["piece_check"]["purpose"]["text"].endswith("program_interface:")


def test_exact_excerpt_left_open_is_closed_in_the_packet(relay_world, tmp_path):
    runtime = StageRuntime(heads=relay_world)
    runtime.notes["[ap:SPEC]"] = SPEC_OPEN
    assert drive(runtime, check_args(tmp_path)) == 0
    state = view()
    window = state["piece_check"]["sources"]["P1"]["contract"][0]
    assert window["text"] == "```text\nContract window line two."
    assert window["sha256"] == R.prompt_sha256("```text\nContract window line two.")
    assert state["piece_checks"][0]["verdict"]["reason"] == "nothing reproduced that later pieces build on"
    packet = next(c[2] for c in runtime.captures if c[1].startswith("🔎 Piece check"))
    assert "```text\nContract window line two.\n```\n" in packet


def test_fence_free_purpose_is_unchanged(relay_world, tmp_path):
    runtime = StageRuntime(heads=relay_world)
    assert drive(runtime, check_args(tmp_path)) == 0
    record = view()["piece_checks"][0]
    packet = runtime.notes[record["socket"]]
    assert ("Program purpose [ap:PROG]: Keep the relay cheap while judgment stays"
            " with the Conductor.\n") in packet
