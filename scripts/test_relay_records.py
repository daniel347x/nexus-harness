"""U4 · the relay's records · G1: canonical evaluation evidence and compact leg facts.

Each test drives the real serializer and publisher and their emitted notes,
with only the external Workflowy/seat boundary replaced by a recording
transport: git facts, claim execution and command output stay production.
Fixtures use explicit temporary roots, never a HOME assignment.
"""
import copy
import json
import re
import subprocess
import threading
from pathlib import Path

import pytest
import yaml

import oc_relay as R
from test_relay_sqlite_fixtures import (RelayFixture, engine_root, open_store, stamp_migrated,
                                        submit_handup)

TITLE = "⚖️ RESULT · Unit · Leg 1 · continues · @abcdef1 (base abcdef0) · contract [ap:SPEC] · 1/0/0"


def piece(pid="P1", *, risk="low", route=None, after=(), check=None, done_when=None):
    return {"id": pid, "risk": risk, "route": route, "after": list(after), "check": check,
            "touches": ["scripts/*.py", "src/x.py:work"],
            "tests": ["scripts/test_x.py::test_a"], "size": {"calls": 60, "land_by": 250000},
            "done_when": done_when or [{"id": pid + ".1", "kind": "test", "run": "true",
                                        "expect": {"exit": 0}}]}


def plan(*pieces):
    # push stays none: the temporary git repository has no remotes, and C5 would
    # otherwise back every landing on an unpushed head.
    return {"pieces": list(pieces or [piece(), piece("P2"), piece("P3")]), "series": {
        "allowed_paths": [], "acceptance_files": [], "tests": {"paths": ["scripts/test_*.py"],
        "run": "bash scripts/run_tests.sh"}, "push": "none"}}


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
            "done_when_unsure": [], "departures": [], "step_up": "none", "flag": "none", "flag_detail": "", **changes}


def git_repo(parent, name="work"):
    work = parent / name
    work.mkdir(parents=True)
    def git(*args):
        subprocess.run(["git", "-C", str(work), *args], check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "relay@example.invalid")
    git("config", "user.name", "Relay test")
    (work / "README.md").write_text("initial\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    return work


def fake_prescreen(state, runtime, **kw):
    sections = {"done_when_trace": {"status": "available", "items": []}}
    handle = runtime.capture(state["series"], "🔬 Pre-screen", fenced({"paths": {}}))
    return {"handle": handle, "paths": {}, "base": kw.get("base") or state["base"], "head": state["head"],
            "sections": sections, "worktrees": {"status": "available"}}


class RecordingRuntime(R.Runtime):
    """The Workflowy and seat boundary recorded; git, claims and commands stay production.

    Lost acknowledgement hooks create the node first and raise after, exactly
    the committed-but-unacknowledged fault the publication recovery must
    survive; fail_append raises before any write, the death between evidence
    and summary.
    """

    def __init__(self, pieces=None, landings=None, worktree=None, tmp=None):
        self.transport = threading.RLock()
        self.plan = plan(*(pieces or [piece(), piece("P2"), piece("P3")]))
        self.prompt = "S1: [binding] Keep the API\n" + fenced(self.plan)
        first = header(**R.next_seat(self.plan["pieces"], set()))
        first["standing_prompt"]["sha256"] = R.prompt_sha256(self.prompt)
        self.notes = {"[ap:SERIES]": "Series dock", "[ap:SPROMP]": self.prompt,
                      "[ap:FIRSTL]": R.leg_note(first, []),
                      "[ap:SYMR]": "registers changed symbols"}
        self.names = {"[ap:FIRSTL]": "⏳ Unit · S1 Leg 1", "[ap:SYMR]": "📇 SymbolRegister"}
        self.notes["[ap:DEVLIST]"] = ""
        self.names["[ap:DEVLIST]"] = "🧹 Development artifacts"
        self.child_rows = {"[ap:SERIES]": [{"uuid": "[ap:FIRSTL]", "name": "⏳ Unit · S1 Leg 1"}],
                           "[ap:PROG]": [{"uuid": "[ap:DEVLIST]", "name": "🧹 Development artifacts"}],
                           "[ap:FIRSTL]": [{"uuid": "[ap:SYMR]", "name": "📇 SymbolRegister"}]}
        self.landings = landings or [addendum(pieces_done=["P1"]),
                                     addendum(landing="done", pieces_done=["P2", "P3"])]
        self.worktree, self.tmp = worktree, tmp
        self.commits = 0
        self.started, self.running, self.captures, self.docks, self.appends = [], set(), [], [], []
        self.back_messages = []
        self.lose_dock_ack = False
        self.lose_capture_ack = False
        self.lose_capture_match = None  # when set, only captures whose name starts with this lose their ack
        self.fail_append = False
        self.series = "[ap:SERIES]"

    # -- the recorded Workflowy boundary -----------------------------------
    def read(self, handle):
        with self.transport:
            return self.names.get(handle, "Fixture node"), self.notes[handle]

    def children(self, handle):
        with self.transport:
            return copy.deepcopy(self.child_rows.get(handle, []))

    def capture(self, parent, name, note, *, record_kind="note"):
        with self.transport:
            assert record_kind == ("report" if name.startswith("📊 Series report") else
                                   "socket" if name.startswith("⏳ ") else "note")
            handle = f"[ap:CAP{len(self.captures):04d}]"
            self.captures.append({"parent": parent, "name": name, "note": note})
            self.names[handle], self.notes[handle] = name, note
            self.child_rows.setdefault(parent, []).append({"uuid": handle, "name": name})
            if self.lose_capture_ack and (self.lose_capture_match is None
                                          or name.startswith(self.lose_capture_match)):
                self.lose_capture_ack = False
                raise RuntimeError("Fixture: the capture reply was lost")
            return handle

    def append(self, handle, text):
        with self.transport:
            if self.fail_append:
                self.fail_append = False
                raise RuntimeError("Fixture: the owner died before the summary append")
            self.notes[handle] += "\n\n" + text
            self.appends.append({"handle": handle, "text": text})

    def replace_slots(self, handle, replacements):
        with self.transport:
            for token, value in replacements.items():
                self.notes[handle] = self.notes[handle].replace(token, value)

    def create_dock(self, parent, topic, description):
        with self.transport:
            handle = f"[ap:DOCK{len(self.docks):04d}]"
            self.docks.append({"parent": parent, "topic": topic, "description": description, "local": True})
            self.names[handle], self.notes[handle] = topic, description
            self.child_rows.setdefault(parent, []).append({"uuid": handle, "name": topic})
            if self.lose_dock_ack:
                self.lose_dock_ack = False
                raise RuntimeError("Fixture: the dock creation reply was lost")
            return handle

    # -- the recorded seat boundary ----------------------------------------
    def ledger(self, sid, started, worktree, scratch, **kw):
        return R.known({"sessions": [{"id": sid, "backend": "opencode", "agent": "fixture",
                                      "first_call": 1, "last_call": 2}],
                        "calls": [{"session_id": sid, "input_uncached": 1, "cache_read": 0, "cache_write": 0,
                                   "output": 2, "context_tokens": 3}],
                        "tools": [{"id": "test-run", "session_id": sid, "backend": "opencode",
                                   "tool": "shell", "class": "tests",
                                   "input": {"command": "bash scripts/run_tests.sh scripts/test_x.py"},
                                   "started_at": 10, "ended_at": 11, "exit_code": 0}],
                        "backend": "opencode", "worktree": worktree, "scratch": scratch,
                        "refreshed_at": 100, "refresh": {}})

    def validate_agent(self, agent):
        if agent == "unknown-agent":
            raise R.FormError("Unknown agent")

    def find_session(self, socket):
        return R.known(next((s["session"] for s in self.started if s["socket"] == socket), None))

    def start_leg(self, agent, socket, program, role):
        assert not self.running, "Two legs were running at once"
        sid = f"ses_leg{len(self.started) + 1}"
        self.started.append({"session": sid, "agent": agent, "socket": socket, "program": program, "role": role})
        self.running.add(sid)
        return sid

    def commit_work(self, label):
        work = Path(self.worktree)
        self.commits += 1
        (work / "scripts").mkdir(exist_ok=True)
        (work / "scripts" / f"work-{self.commits}.py").write_text(f"# work of {label}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "."], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(work), "commit", "-q", "-m", f"work {label}"],
                       check=True, capture_output=True)

    def head(self) -> str:
        """The worker's committed head, read from the same git boundary the owner evaluates."""
        return subprocess.run(["git", "-C", str(self.worktree), "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True).stdout.strip()

    def submit(self, sid, value, *, attempt=None):
        """The worker's landing: one structured hand-up through the sole typed writer, never a parsed note."""
        run = R.RelayRun(self.series)
        try:
            view = run.read()
            leg = next(row for row in view["legs"] if row.get("session") == sid)
            submit_handup(run, leg["leg"], value, self.head(), attempt=attempt)
        finally:
            run.close()

    def wait_leg(self, sid):
        assert sid in self.running
        self.running.remove(sid)
        row = next(s for s in self.started if s["session"] == sid)
        self.commit_work(row["session"])
        value = self.landings[len(self.started) - 1]
        self.submit(row["session"], value)
        with self.transport:
            self.notes[row["socket"]] += "\n## Result\n" + fenced({"addendum": value})
            self.names[row["socket"]] = TITLE
        return 0, "Done"

    def resume_leg(self, leg, message, on_scope, on_observation, stall_minutes):
        self.back_messages.append(message)
        on_scope(f"back-{len(self.back_messages)}")
        self.repair(leg)
        return {"stalled": None, "guard_refused": False, "code": 0, "text": "Back landed"}

    def repair(self, leg):
        """The worker repairs the BACK, commits, cites a tree receipt and lands again."""
        work = Path(self.worktree)
        (work / "scripts").mkdir(exist_ok=True)
        (work / "scripts" / "repaired.py").write_text("# repaired\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "."], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(work), "commit", "-q", "-m", "repair C8"], check=True, capture_output=True)
        tree = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD^{tree}"],
                              check=True, capture_output=True, text=True).stdout.strip()
        receipt = Path(self.tmp) / f"receipt{len(self.back_messages)}.json"
        receipt.write_text(json.dumps({"tree_hash": tree}), encoding="utf-8")
        value = addendum(pieces_done=["P1"], new_facts=[f"receipt: {receipt}"])
        self.submit(leg["session"], value)
        with self.transport:
            self.notes[leg["socket"]] += ("\n## Result\n" + fenced({"addendum": value})
                                          + f"\nreceipt: {receipt}\n")

    def wait_back(self, sid, scope):
        return 0, "Back done"

    def stall(self, sid, minutes):
        return R.known({"stalled": False})

    def first_turn_error(self, sid):
        return R.known(False)


def arm(tmp_path, monkeypatch, runtime, *, record_format=2, root=None, real_prescreen=False):
    """Arm through the real start validation, in an explicit migrated engine store."""
    root = tmp_path if root is None else root
    engine = engine_root(root, monkeypatch)
    handle = open_store(engine)
    stamp_migrated(handle)
    handle.close()
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None, None))
    if not real_prescreen:
        monkeypatch.setattr(R, "build_prescreen", fake_prescreen)
    args = R.parser().parse_args(["start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]",
                                  "--agent", "cheap-one,cheap-two", "--round",
                                  "--worktree", str(runtime.worktree),
                                  "--scratch", str(root / "scratch"), "--records", "legacy"])
    assert R.start(args, runtime=runtime) == 0
    store = RelayFixture("[ap:SERIES]", root=engine)
    if record_format != 1:
        store.set_record_format(record_format)
    return store


def landed_leg(store):
    """The leg exactly as the owner holds it after a landing, before its evaluation."""
    leg = copy.deepcopy(store.read()["legs"][-1])
    leg.update(phase="landed", session="ses_leg1", agent="cheap-one", start=R.utc_now())
    leg["evaluation_pending"] = {"number": 1}
    return leg


def evaluation_payload(claims=(), items=(), checks=None):
    payload = {"leg": 1,
               "ledger": {"status": "available", "value": None, "detail": ""},
               "git": {"status": "available",
                       "value": {"base": "b" * 40, "head": "h" * 40, "tree": "t" * 40,
                                 "files": ["scripts/x.py"], "diff_stat": " scripts/x.py | 1 +\n 1 file changed",
                                 "empty": False}, "detail": ""},
               "receipts": {"status": "n/a", "value": None,
                            "detail": "The companion runner writes no tree receipt"},
               "sessions": [{"id": "ses_leg1", "backend": "opencode", "agent": "fixture", "start": 1,
                             "end": 2, "calls": 1, "tokens": 3, "context": 3}],
               "totals": {"calls": 4, "tokens": 1200}, "tests": [], "last_errors": [],
               "claims": list(claims), "attempts": [], "done_when_items": list(items)}
    result = {"action": "continue", "reason": "", "detail": "", "complete": True,
              "checks": checks if checks is not None else [
                  {"id": "C8", "status": "pass", "reason": "", "detail": "", "data": []}],
              "flags": [], "step_up": None, "causes": []}
    return payload, result


def evidence_children(runtime, home):
    rows = []
    for child in runtime.child_rows[home]:
        identity = R.relay_identity(runtime.notes[child["uuid"]], "relay_record")
        rows.append((child["uuid"], identity))
    return rows


def summary_fences(runtime, socket):
    return [fence for fence in R.yaml_fences(runtime.notes[socket])
            if fence.body.partition("\n")[0].rstrip() == "facts:"]


def dock_candidates(runtime, series="[ap:SERIES]"):
    return [child for child in runtime.child_rows[series]
            if (R.relay_identity(runtime.notes.get(child["uuid"], ""), "relay_evidence") or {})
            .get("series") == series]


def dock_identity(runtime, handle):
    return R.relay_identity(runtime.notes[handle], "relay_evidence")


def test_one_evidence_home_under_concurrent_publication(tmp_path, monkeypatch):
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime)
    leg = landed_leg(store)
    bulk = "BULK-" + "z" * 100000
    claims = [{"id": "P1.1", "run": "payload-cmd", "exit": 0, "stdout": bulk, "stderr": "note"}]
    items = [{"piece": "P1", "id": "P1.1", "kind": "test", "run": "payload-cmd", "expect": {"exit": 0}}]
    payload, result = evaluation_payload(claims, items)
    runtime.lose_dock_ack = True  # the first create commits but loses its acknowledgement

    handles = {}

    def owner_style():
        try:
            R.append_evaluation_facts(store, runtime, leg, payload, result)
        except RuntimeError:
            pass
        R.append_evaluation_facts(store, runtime, leg, payload, result)
        handles["owner_item"] = leg["evaluation_pending"]["evidence"]["handle"]

    def standalone_style():
        try:
            R.ensure_evidence_home(store, runtime, journal=False)
        except RuntimeError:
            pass
        handles["standalone"] = R.ensure_evidence_home(store, runtime, journal=False)

    threads = [threading.Thread(target=owner_style), threading.Thread(target=standalone_style)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(runtime.docks) == 1
    assert runtime.docks[0]["parent"] == "[ap:SERIES]"
    assert runtime.docks[0]["topic"] == "🧾 Evidence · S1"
    assert runtime.docks[0]["local"] is True
    assert runtime.docks[0]["description"] == R.evidence_dock_description(store.read())
    candidates = dock_candidates(runtime)
    assert len(candidates) == 1
    home = candidates[0]["uuid"]
    assert handles["standalone"] == home
    assert store.read()["records"]["evidence_home"] == home
    assert dock_identity(runtime, home) == {"record_format": 2, "series": "[ap:SERIES]"}
    items_rows = evidence_children(runtime, home)
    assert [identity["key"] for _, identity in items_rows] == ["evaluation/SERIES/1/1"]
    assert handles["owner_item"] == items_rows[0][0]
    # No bulk under the summary: the megabyte stays in the evidence body only.
    assert bulk not in runtime.notes["[ap:FIRSTL]"]
    assert len(summary_fences(runtime, "[ap:FIRSTL]")) == 1
    assert leg["evaluation_pending"]["written"] is True


@pytest.mark.parametrize("bulk_bytes", [64, 2 * 1024 * 1024])
def test_full_evaluation_once_and_compact_leg_summary(tmp_path, monkeypatch, bulk_bytes):
    marker = "U4-MARKER-8f2c"
    filler = f"head -c {bulk_bytes} /dev/zero | tr '\\0' x"
    command = f"printf '{marker}'; {filler}; printf 'stderr-note' >&2"
    pieces = [piece("P1", done_when=[{"id": "P1.1", "kind": "test", "run": command,
                                      "expect": {"exit": 0}}]),
              piece("P2"), piece("P3")]
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(pieces, worktree=work, tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime)
    assert R.owner(store, runtime=runtime) == 0

    state = store.read()
    candidates = dock_candidates(runtime)
    assert len(candidates) == 1
    home = candidates[0]["uuid"]
    assert state["records"]["evidence_home"] == home
    assert dock_identity(runtime, home) == {"record_format": 2, "series": "[ap:SERIES]"}
    # Two legs, one evaluation each: two canonical evidence items, plus the report's
    # backing detail; never more.
    rows = evidence_children(runtime, home)
    assert [identity["key"] for _, identity in rows[:2]] == ["evaluation/SERIES/1/1", "evaluation/SERIES/2/1"]
    assert len(rows) == 3 and rows[2][1]["key"].startswith("report/SERIES/")

    facts = R.yaml_form(runtime.notes[rows[0][0]], "facts")[0]["facts"]
    claim = next(run for run in facts["claims"] if run["id"] == "P1.1")
    assert claim["stdout"] == marker + "x" * bulk_bytes
    assert claim["stderr"] == "stderr-note"
    assert claim["exit"] == 0
    c8 = next(check for check in facts["checks"] if check["id"] == "C8")
    assert c8["data"] == {"ref": "facts.claims"}
    c10 = next(check for check in facts["checks"] if check["id"] == "C10")
    assert c10["data"] == {"ref": "facts.git.value.integrity"}

    note = runtime.notes["[ap:FIRSTL]"]
    assert marker not in note and "x" * 4096 not in note
    fences = summary_fences(runtime, "[ap:FIRSTL]")
    assert len(fences) == 1
    summary = yaml.safe_load(fences[0].body)["facts"]
    assert summary["record_format"] == 2
    assert summary["leg"] == 1 and summary["evaluation"] == 1
    assert summary["evidence"] == rows[0][0]
    assert summary["git"]["status"] == "available"
    assert summary["git"]["files"] == 1  # the leg's committed work beside the base README
    assert summary["git"]["diff_stat"] == "1 file changed, 1 insertion(+)"
    assert summary["totals"] == {"calls": 1, "tokens": 3}
    assert summary["done_when"] == {"eligible": 1, "attempted": 1, "green": 1, "red": 0,
                                    "unknown": 0, "not_reached": 0}
    assert summary["issues"] == []
    assert set(summary) == {"record_format", "leg", "evaluation", "evidence", "git", "sessions",
                            "totals", "checks", "done_when", "issues"}
    row = next(check for check in summary["checks"] if check["id"] == "C8")
    assert row["evidence"] == {"handle": rows[0][0], "section": "facts.checks", "key": "C8"}
    assert "data" not in row
    assert state["legs"][0]["evaluations"][0]["evidence"]["key"] == "evaluation/SERIES/1/1"
    # The second leg's socket carries exactly its own summary, and no bulk either.
    assert len(summary_fences(runtime, state["legs"][1]["socket"])) == 1
    assert marker not in runtime.notes[state["legs"][1]["socket"]]
    # A legacy-format series keeps the full append: the persisted field decides.
    legacy_root = tmp_path / "legacy-state"
    legacy_root.mkdir()
    legacy_work = git_repo(tmp_path, "legacy-work")
    legacy_runtime = RecordingRuntime(pieces, worktree=legacy_work, tmp=tmp_path)
    legacy_store = arm(tmp_path, monkeypatch, legacy_runtime, record_format=1, root=legacy_root)
    assert R.owner(legacy_store, runtime=legacy_runtime) == 0
    legacy_fences = summary_fences(legacy_runtime, "[ap:FIRSTL]")
    assert len(legacy_fences) == 1
    legacy = yaml.safe_load(legacy_fences[0].body)["facts"]
    assert legacy["claims"] and legacy["claims"][0]["stdout"] == marker + "x" * bulk_bytes
    assert "record_format" not in legacy and "done_when_items" not in legacy
    assert not legacy_runtime.docks and legacy_store.read()["records"]["evidence_home"] is None


def test_fact_issues_preserve_all_statuses_and_exact_suffixes(tmp_path, monkeypatch):
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime)
    leg = landed_leg(store)
    huge = "y" * 300000
    unicode_channel = "héllo — wörld ✓\nsecond line\n"
    multiline = "\n".join(f"line-{n}" for n in range(15)) + "\n"
    items = [
        {"piece": "P1", "id": "P1.1", "kind": "test", "run": "green-cmd", "expect": {"exit": 0}},
        {"piece": "P1", "id": "P1.2", "kind": "test", "run": "unavailable-cmd", "expect": {"exit": 0}},
        {"piece": "P1", "id": "P1.3", "kind": "test", "run": "red-cmd", "expect": {"exit": 0}},
        {"piece": "P1", "id": "P1.4", "kind": "test", "run": "never-run", "expect": {"exit": 0}},
        {"piece": "P1", "id": "P1.5", "kind": "check", "run": "never-run-2", "expect": {"stdout_contains": "x"}},
    ]
    red_stdout = huge + "\n" + unicode_channel
    claims = [
        {"id": "P1.1", "run": "green-cmd", "exit": 0, "stdout": "", "stderr": ""},
        {"id": "P1.3", "run": "red-cmd", "exit": 2, "stdout": red_stdout, "stderr": multiline},
    ]
    checks = [{"id": "C8", "status": "back", "reason": "check_failed: claim",
               "detail": "P1.3 failed its expected result: red-cmd", "data": None}]
    payload, result = evaluation_payload(claims, items, checks)
    R.append_evaluation_facts(store, runtime, leg, payload, result)

    state = store.read()
    home = state["records"]["evidence_home"]
    handle, identity = evidence_children(runtime, home)[0]
    assert identity["key"] == "evaluation/SERIES/1/1"
    facts = R.yaml_form(runtime.notes[handle], "facts")[0]["facts"]
    # The canonical body round-trips every raw string exactly.
    assert next(run for run in facts["claims"] if run["id"] == "P1.3")["stdout"] == red_stdout
    assert next(run for run in facts["claims"] if run["id"] == "P1.3")["stderr"] == multiline

    summary = yaml.safe_load(summary_fences(runtime, "[ap:FIRSTL]")[0].body)["facts"]
    assert summary["done_when"] == {"eligible": 5, "attempted": 3, "green": 1, "red": 1,
                                    "unknown": 1, "not_reached": 2}
    assert [issue["id"] for issue in summary["issues"]] == ["P1.2", "P1.3"]
    unknown, red = summary["issues"]
    assert unknown["result"] == "unknown"
    assert unknown["exit"] == "unknown"
    assert unknown["stdout_lines"] == "unknown" and unknown["stdout_chars"] == "unknown"
    assert unknown["stdout_tail"] == "unknown" and unknown["stderr_tail"] == "unknown"
    assert unknown["excerpted"] is False
    assert unknown["evidence"] == {"handle": handle, "section": "facts.checks", "key": "C8"}
    assert red["result"] == "red"
    assert red["exit"] == 2
    assert red["stdout_lines"] == 3 and red["stdout_chars"] == len(red_stdout)
    assert red["stdout_tail"] == red_stdout[-R.EXCERPT_CHARACTERS:]
    assert red["stdout_tail"].endswith("second line\n")
    assert red["stderr_lines"] == 15 and red["stderr_chars"] == len(multiline)
    assert red["stderr_tail"] == "".join(multiline.splitlines(keepends=True)[-R.EXCERPT_LINES:])
    assert red["excerpted"] is True
    assert red["evidence"] == {"handle": handle, "section": "facts.claims", "key": "P1.3"}
    # No invented green or zero: a green item never reaches the issues list.
    assert all(issue["result"] in ("red", "unknown") for issue in summary["issues"])
    assert "P1.1" not in [issue["id"] for issue in summary["issues"]]


@pytest.mark.parametrize("fault", ["lost_dock_ack", "lost_item_ack", "death_before_summary",
                                   "death_after_summary", "abandonment"])
def test_publication_faults_and_written_recovery(tmp_path, monkeypatch, fault):
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime)
    leg = landed_leg(store)
    bulk = "BULK-" + "z" * 50000
    claims = [{"id": "P1.1", "run": "payload-cmd", "exit": 0, "stdout": bulk, "stderr": ""}]
    items = [{"piece": "P1", "id": "P1.1", "kind": "test", "run": "payload-cmd", "expect": {"exit": 0}}]
    payload, result = evaluation_payload(claims, items)

    if fault == "lost_dock_ack":
        runtime.lose_dock_ack = True
        with pytest.raises(RuntimeError):
            R.append_evaluation_facts(store, runtime, leg, payload, result)
        assert not leg["evaluation_pending"].get("written")
        assert not leg["evaluation_pending"].get("evidence")
    elif fault == "lost_item_ack":
        runtime.lose_capture_ack = True
        with pytest.raises(RuntimeError):
            R.append_evaluation_facts(store, runtime, leg, payload, result)
        assert not leg["evaluation_pending"].get("written")
        assert not leg["evaluation_pending"].get("evidence")
    elif fault == "death_before_summary":
        runtime.fail_append = True
        with pytest.raises(RuntimeError):
            R.append_evaluation_facts(store, runtime, leg, payload, result)
        assert leg["evaluation_pending"].get("evidence")["key"] == "evaluation/SERIES/1/1"
        assert not leg["evaluation_pending"].get("written")
    elif fault == "death_after_summary":
        R.append_evaluation_facts(store, runtime, leg, payload, result)
        # The crash: the summary is present, the written receipt never landed.
        leg["evaluation_pending"].pop("written")
    elif fault == "abandonment":
        runtime.fail_append = True
        with pytest.raises(RuntimeError):
            R.append_evaluation_facts(store, runtime, leg, payload, result)
        # The public resume abandons the unwritten evaluation retained after the failure.
        assert R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]"]), runtime=runtime) == 0
        leg = landed_leg(store)
        leg["evaluation_pending"] = {"number": 2}
        R.append_evaluation_facts(store, runtime, leg, payload, result)

    if fault != "abandonment":
        R.append_evaluation_facts(store, runtime, leg, payload, result)

    state = store.read()
    home = state["records"]["evidence_home"]
    rows = evidence_children(runtime, home)
    keys = [identity["key"] for _, identity in rows]
    if fault == "abandonment":
        assert keys == ["evaluation/SERIES/1/1", "evaluation/SERIES/1/2"]
        abandoned = state["legs"][-1]["evaluations"][0]
        assert abandoned["abandoned"] is True
        assert abandoned["evidence"]["key"] == "evaluation/SERIES/1/1"
        pending = state["legs"][-1]["evaluation_pending"]
        assert pending["evidence"]["key"] == "evaluation/SERIES/1/2"
    else:
        assert keys == ["evaluation/SERIES/1/1"]
        pending = state["legs"][-1]["evaluation_pending"]
        assert pending["evidence"]["key"] == "evaluation/SERIES/1/1"
    # The same evaluation key is never duplicated, and one summary per evaluation.
    assert len(keys) == len(set(keys))
    assert len(summary_fences(runtime, "[ap:FIRSTL]")) == 1
    assert pending["written"] is True
    assert len(runtime.captures) == (2 if fault == "abandonment" else 1)
    assert bulk not in runtime.notes["[ap:FIRSTL]"]


def test_back_keeps_result_receipts_and_evaluation_history(tmp_path, monkeypatch):
    # P1's done-when stays red until the worker repairs it: one BACK, then a
    # repaired landing on the same socket, each with its own observation.
    command = "printf 'receipt: would-be-fake.json\\n' >&2; test -f scripts/repaired.py"
    pieces = [piece("P1", done_when=[{"id": "P1.1", "kind": "test", "run": command,
                                      "expect": {"exit": 0}}]),
              piece("P2"), piece("P3")]
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(pieces, worktree=work, tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime)

    header_note = R.leg_note(dict(
        header(**R.next_seat(runtime.plan["pieces"], set())),
        standing_prompt={**header()["standing_prompt"], "sha256": R.prompt_sha256(runtime.prompt)}), [])
    first_result = fenced({"addendum": addendum(pieces_done=["P1"])})
    assert R.owner(store, runtime=runtime) == 0

    state = store.read()
    home = state["records"]["evidence_home"]
    rows = evidence_children(runtime, home)
    evaluation_keys = [identity["key"] for _, identity in rows if identity["key"].startswith("evaluation/")]
    assert evaluation_keys == ["evaluation/SERIES/1/1", "evaluation/SERIES/1/2", "evaluation/SERIES/2/1"]
    assert all(identity["key"].startswith("report/SERIES/") for _, identity in rows[3:])

    note = runtime.notes["[ap:FIRSTL]"]
    # Authored bytes are unchanged by publication: header, both Results, the
    # BACK section and the worker's receipt citation all stand verbatim.
    assert note.startswith(header_note)
    assert first_result in note
    assert "## Relay · BACK C8" in note
    assert "receipt: " in note
    assert runtime.child_rows["[ap:FIRSTL]"] == [{"uuid": "[ap:SYMR]", "name": "📇 SymbolRegister"}]
    assert runtime.notes["[ap:SYMR]"] == "registers changed symbols"

    # Two observations on one leg: two summaries, two evidence items.
    fences = summary_fences(runtime, "[ap:FIRSTL]")
    assert len(fences) == 2
    first, second = (yaml.safe_load(fence.body)["facts"] for fence in fences)
    assert first["evaluation"] == 1 and second["evaluation"] == 2
    assert first["evidence"] == rows[0][0] and second["evidence"] == rows[1][0]
    assert [issue["id"] for issue in first["issues"]] == ["P1.1"]
    assert first["issues"][0]["exit"] == 1
    assert first["done_when"] == {"eligible": 1, "attempted": 1, "green": 0, "red": 1,
                                  "unknown": 0, "not_reached": 0}
    assert second["done_when"] == {"eligible": 1, "attempted": 1, "green": 1, "red": 0,
                                   "unknown": 0, "not_reached": 0}
    assert second["issues"] == []
    assert state["legs"][0]["evaluations"][0]["result"]["reason"] == "check_failed: claim"
    assert state["legs"][0]["evaluations"][1]["result"]["action"] == "continue"

    # Relay summaries never become receipt evidence: the worker's citation is
    # the only receipt source, even though an issue row's tail names a fake one.
    receipts = R.receipt_evidence(R.known(note), "bash scripts/run_tests.sh")
    assert receipts.status == "available"
    receipt_path = Path(re.findall(r"(?m)^receipt: (.+\.json)$", note)[0])
    assert receipts.value == [json.loads(receipt_path.read_text(encoding="utf-8"))["tree_hash"]]
