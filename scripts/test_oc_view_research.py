"""Fake-only Boom research adapter checks; no native/model/Workflowy calls.

Run through WSL pytest, selecting this file. Temporary paths and logs are owned
by the runner's TMPDIR; no live source, account cache or seat-base map is written.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view_research as research
import oc_view_story as S
from seat_turn import TurnEnd

# The one boom gatherer ladder (the design's data): a first open rung and one fallback. A test sets its own where it
# wants one rung or a company-facing order.
DEFAULT_SEATS = ("quick-grok47sub-xhigh", "quick-glm54sub-max")


def run_record(tmp_path, *, choices=DEFAULT_SEATS, **changes):
    """A run record; `choices` freezes the gatherer's seat choices, as prepare_seats would (None: no fixed choice)."""
    return {"runId": "research-test-run", "target": "[ap:TARGET]", "program": "01234567-89ab-cdef-0123-456789abcdef",
            "title": "Gapless handoff", "mode": "summary", "hint": None, "kind": "full", "regather": False,
            "scratch": str(tmp_path), "result": None, "gathererParent": "[ap:MGRDOC]", "previous": {},
            "configuration": {"model": "sealed-writer", "effort": "high", "policy": "story-v2"},
            **({"seatChoices": {"gatherer": list(choices)}} if choices else {}), **changes}


def source_bundle(**changes):
    return {"text": "Purpose and SkyView\nWhole historical report\nWhole Ledger and Curation\n",
            "inventory": [{"handle": "[ap:REPORT]", "class": "report", "windows": [[1, 20]], "modifiedAt": 123}],
            "items": [{"handle": "[ap:REPORT]", "class": "report", "text": "Whole historical report", "modifiedAt": 123}],
            "coverage": {"status": "complete", "missing": [], "omissions": ["Redundant old account"]},
            "cut": {"nodes": {"report": 123}}, "registry": [{"number": 1}],
            "purposeFingerprint": "purpose-version", "watermark": {"conductor": 1},
            "currentText": "Current Conductor's newest unpublished work.", **changes}


class FakeWF:
    def __init__(self, replies=None, sockets=None):
        self.calls, self.prompt = [], None
        self.replies = replies or {}
        self.sockets = list(sockets or [])
        self.captures, self.minted = [], []

    async def call(self, family, verb, params=None):
        params = dict(params or {})
        self.calls.append((family, verb, params))
        if (family, verb) == ("anchor", "point.capture"):
            assert params["record_kind"] == "socket" and params["ap_id"] == "auto"
            self.prompt = params["content"]
            self.captures.append(params)
            socket = self.sockets.pop(0) if self.sockets else "[ap:GATHER]"
            self.minted.append(socket)
            return json.dumps({"success": True, "detail": {"ap_id": socket}})
        locator = params.get("node_handle", params.get("root_handle", family + "." + verb))
        reply = self.replies.get(locator, self.replies.get((family, verb), "[name: not editable] Source\n\nActual source body."))
        if isinstance(reply, BaseException):
            raise reply
        return reply


def output_manifest(prompt):
    return Path(next(line.removeprefix("Output manifest: ") for line in prompt.splitlines()
                     if line.startswith("Output manifest: ")))


class ScriptExhausted(BaseException):
    """The test's scripted seat ends ran out: a loud stop, never a silent re-arm."""


def typed_phase(code):
    return {0: "done", 2: "running", 4: "attention", 5: "unknown", "gone": "gone"}.get(code, "unknown")


class FakeSeats:
    """Deterministic seats for the one boom lifecycle: start, wait, typed turn end and resumed turn.

    `script` is one (native wait exit, typed phase) pair per wait, in order; "gone" raises from the wait as the
    backend does. `manifests` holds one value per started seat (None, text, or a callable(path)); `on_resume(index,
    path, wf)` runs when a nudge resumes that seat. Allocation, adopts, waits and resumes are all recorded, and no
    live session, posture or Workflowy is read."""

    def __init__(self, monkeypatch, wf, *, script=((0, "done"),), manifests=(), on_resume=None, sessions=(),
                 adopt=None, resume_code=0, usage=None, error_text="the provider refused this turn",
                 error_category="provider", allocation_check=None, fail_starts=(), on_start=None):
        self.wf, self.script = wf, list(script)
        self.manifests, self.on_resume = list(manifests), on_resume
        self.session_ids, self.adopt, self.resume_code = list(sessions), adopt, resume_code
        self.error_text, self.error_category = error_text, error_category
        self.allocation_check, self.fail_starts, self.on_start = allocation_check, set(fail_starts), on_start
        self.usage = usage
        self.launches, self.sessions, self.waits, self.ends, self.resumes, self.adopted = [], [], [], [], [], []
        self.manifest_paths, self._phase = [], None
        monkeypatch.setattr(research.seat, "start_quick", self.start)
        monkeypatch.setattr(research.seat, "wait_any", self.wait)
        monkeypatch.setattr(research, "turn_end", self.turn_end)
        monkeypatch.setattr(research.seat, "cmd_resume", self.resume)
        monkeypatch.setattr(research, "_session_on_socket", self.session_on_socket)
        monkeypatch.setattr(research, "_collect_native_usage", self.collect)

    def start(self, **kwargs):
        index = len(self.launches)
        self.launches.append(kwargs)
        path = output_manifest(self.wf.prompt)
        self.manifest_paths.append(path)
        if index in self.fail_starts:
            raise SystemExit(self.error_text)
        sid = self.session_ids[index] if index < len(self.session_ids) else f"ses_SEAT_{index + 1}"
        self.sessions.append(sid)
        if kwargs.get("allocated"):
            kwargs["allocated"](session=sid, socket=kwargs["socket"], agent=kwargs["agent"])
        if self.allocation_check:
            self.allocation_check(index, sid, path)
        if self.on_start:
            self.on_start(index, sid, path, self.wf)
        text = self.manifests[index] if index < len(self.manifests) else None
        text = text(path) if callable(text) else text
        if text is not None:
            path.write_text(text, encoding="utf-8")
        return sid

    def wait(self, sid, max_s):
        self.waits.append((sid, max_s))
        print("Native wait diagnostic.", flush=True)
        if not self.script:
            raise ScriptExhausted("the scripted seat ends ran out")
        code, phase = self.script.pop(0)
        self._phase = phase
        if code == "gone":
            raise SystemExit("the session no longer exists")
        return code

    def turn_end(self, sid):
        self.ends.append(sid)
        phase, self._phase = self._phase, None
        reasons = (self.error_text,) if phase == "attention" else ()
        error = {"category": self.error_category, "text": self.error_text} if phase == "attention" else None
        return TurnEnd(phase=phase, error=error, reasons=reasons)

    def resume(self, args):
        self.resumes.append(args)
        index = self.sessions.index(args.sid) if args.sid in self.sessions else 0
        if self.on_resume:
            self.on_resume(index, self.manifest_paths[index], self.wf)
        return self.resume_code

    def session_on_socket(self, row):
        self.adopted.append(row["socket"])
        return self.adopt(row) if callable(self.adopt) else self.adopt

    def collect(self, sid):
        return self.usage if self.usage is not None else {
            "gatherer": {"sessionId": sid, "status": "unavailable"}, "helpers": []}


def fake_native(monkeypatch, wf, manifest=None, waits=(0,), allocation_check=None, *, phases=None, usage=None):
    """The happy-path seats: one typed end per wait (running/unknown while unfinished, done after a clean turn)."""
    script = list(zip(waits, phases or [typed_phase(code) for code in waits]))
    seats = FakeSeats(monkeypatch, wf, script=script, manifests=[manifest], allocation_check=allocation_check,
                      sessions=("ses_ACTUAL_NATIVE_ID", "ses_ACTUAL_NATIVE_ID_2"),
                      usage=usage or {"gatherer": {"sessionId": "ses_ACTUAL_NATIVE_ID", "status": "available",
                                                   "input": 42, "cost": 0.25},
                                      "helpers": [{"sessionId": "ses_HELPER", "status": "partial", "input": None}]})
    return seats.launches, seats.waits, seats.usage


def usable_manifest(tools, tmp_path):
    """A deliverable the owner's own check renders to at least one usable item, in each mode."""
    return "ap [ap:OUT001]\n" if tools else f"file {tmp_path / 'deterministic-packet.txt'}\n"


def tool_wf():
    return ToolWF(uuids={"[ap:OUT001]": OUT_UUID})



def test_programless_pinned_visible_seat_records_actual_id_before_delivery_and_is_quiet(tmp_path, monkeypatch, capsys):
    wf, events = FakeWF(), []
    observed = []

    async def progress(**updates):
        events.append(updates)

    def check(index, native_id, manifest_path):
        observed.append((native_id, manifest_path, manifest_path.exists(),
                         any(event.get("phase") in ("ready", "publishing", "summarizing") for event in events)))

    baseline = tmp_path / "deterministic-packet.txt"
    launches, waits, usage = fake_native(monkeypatch, wf, f"file {baseline}\n", waits=(2, 2, 0), allocation_check=check)
    result = asyncio.run(research.gather_research(run_record(tmp_path), source_bundle(), wf=wf, progress=progress))
    expected = research.research_launch(research.DEFAULT_RESEARCH_AGENT)
    assert expected["agent"] == "quick-grok47sub-xhigh" and expected["model"].startswith("xai/grok-4.7")
    # The allocation is announced before delivery; nothing is ready, published or summarized on the way.
    assert observed == [("ses_ACTUAL_NATIVE_ID", tmp_path / "research-manifest.txt", False, False)]
    # The standing gatherer's first message carries the frame inline (its brief stays its socket's note).
    attachment = launches[0].pop("attachment")
    allocated = launches[0].pop("allocated")
    assert callable(allocated)
    assert attachment == (tmp_path / "gatherer-first-message.md").read_text(encoding="utf-8")
    assert attachment.startswith("# The frame\nThe program's orientation, whole, as the writer gets it")
    assert launches == [{"agent": expected["agent"], "socket": "[ap:GATHER]", "model": expected["model"],
                         "variant": expected["variant"], "program": None, "parent_seat": None, "lookup_conductor": False,
                         "map_handles": [], "title": "Boom research · Gapless handoff",
                         "launcher": "oc_view.research", "default_row": "MGR_TOOL.boom", "kind": "boom"}]
    assert waits == [("ses_ACTUAL_NATIVE_ID", 540)] * 3
    assert wf.calls == [("anchor", "point.capture", {"parent_handle": "[ap:MGRDOC]",
                                                     "name": "🔬 Boom research · Gapless handoff",
                                                      "content": wf.prompt, "ap_id": "auto", "record_kind": "socket"})]
    assert result["sessionId"] == "ses_ACTUAL_NATIVE_ID"
    assert result["usage"] == usage
    assert "sealed" not in result["usage"]
    assert result["gatheringAction"] == "approve"  # the whole deterministic packet, approved
    assert "Whole historical report" in result["text"]
    assert "Whole Ledger and Curation" in result["text"]
    assert capsys.readouterr() == ("", "")
    assert "Native wait diagnostic." in (tmp_path / "gatherer.log").read_text()
    assert events[-1]["phase"] == "rendering"  # A stopped gatherer is not a published account.
    assert wf.prompt.count(str(tmp_path / "research-manifest.txt")) == 1
    assert result["investigator"]["end"] == {"phase": "done", "category": None}
    assert result["investigator"]["seats"][0]["socket"] == "[ap:GATHER]"


def test_the_run_receipt_holds_the_seat_identity_the_moment_it_is_allocated(tmp_path, monkeypatch):
    """The claim must be on the run's own record before delivery: a restarted owner adopts it from there, never
    relaunches, and the progress receipt carries the same live rows."""
    wf, events, snapshots = FakeWF(), [], []
    run = run_record(tmp_path)

    async def progress(**updates):
        events.append(updates)

    def check(index, native_id, manifest_path):
        snapshots.append({"run": [row.get("session") for row in run["seats"]["gatherer"]],
                          "events": [event.get("sessionId") for event in events]})

    fake_native(monkeypatch, wf, f"file {tmp_path / 'deterministic-packet.txt'}\n", allocation_check=check)
    asyncio.run(research.gather_research(run, source_bundle(), wf=wf, progress=progress))
    assert snapshots[0]["run"] == ["ses_ACTUAL_NATIVE_ID"]
    assert snapshots[0]["events"][-1] == "ses_ACTUAL_NATIVE_ID"


def changes_bundle(**changes):
    return {"text": "Changed AP 1\nChanged AP 2\nChanged overlay\n", "items": [{"id": "changed-1"}],
            "cut": {"nodes": {"changed-1": {"fingerprint": "new", "incorporated": True}}},
            "coverage": {"status": "complete", "omissions": ["Unchanged since the base account"]}, **changes}


def test_delta_hands_off_the_base_and_the_changes_file_and_can_approve_it_whole(tmp_path, monkeypatch):
    wf = FakeWF()
    run = run_record(tmp_path, kind="delta", hint=None, mode="summary", gathererParent="[ap:MGRDOC]", result=None)
    base = {"account": {"text": "Previous model-written base."}, "cut": {"nodes": {"old": {"fingerprint": "a"}}}}
    changes = tmp_path / "changes-since-base.txt"
    fake_native(monkeypatch, wf, f"file {changes}\n")
    bundle = source_bundle(changes=changes_bundle())
    result = asyncio.run(research.gather_research(run, bundle, base=base, wf=wf))
    assert changes.read_text() == bundle["changes"]["text"]
    assert (tmp_path / "base-account.md").read_text() == "Previous model-written base."
    assert (tmp_path / "deterministic-packet.txt").read_text() == bundle["text"]
    assert wf.calls[0][2]["parent_handle"] == "[ap:MGRDOC]"  # the caller's receipt Dock: there is no answer AP
    assert result["manifest"] == f"file {changes}\n" and result["gatheringAction"] == "approve"
    for phrase in ("Select what the base does not already reflect", "Select, never answer",
                   "plans, scopes, the Ledger and state only when they changed", "not select"):
        assert phrase in wf.prompt
    assert "older records the base lacks" not in wf.prompt
    dependency = result["dependencies"][0]
    assert dependency["sha256"] == hashlib.sha256(bundle["changes"]["text"].encode()).hexdigest()
    assert dependency["provenance"]["cut"] == bundle["changes"]["cut"]


def test_a_question_s_full_hand_off_is_question_led_with_no_base(tmp_path):
    inventory = [{"handle": "[ap:OLDAP1]", "windows": [[1, 40]], "text": "DO NOT PUT AP BODY IN INVENTORY"},
                 {"handle": "[ap:NEWAP1]", "note": "DO NOT PUT NOTE IN INVENTORY", "class": "plan",
                  "nested": {"body": "DO NOT PUT NESTED BODY IN INVENTORY", "modifiedAt": 333}}]
    result = research.prepare_research(run_record(tmp_path, kind="full", hint="Question"),
                                       source_bundle(inventory=inventory))
    fresh = Path(result["inventoryPath"]).read_text()
    assert "DO NOT PUT" not in fresh and "NEWAP1" in fresh and "modifiedAt" in fresh
    assert Path(result["currentPath"]).read_text() == source_bundle()["currentText"]
    assert not result["delta"] and result["basePath"] is None and result["changesPath"] is None
    assert "Dan's question leads this selection" in result["prompt"] and "wherever they sit" in result["prompt"]
    assert "base" not in result["prompt"].split("Budget:")[1].split("Read-only")[0]
    assert "earlier questions" not in result["prompt"]
    assert result["prompt"].rstrip().endswith(json.dumps("Question"))


def test_a_follow_up_hands_the_gatherer_its_earlier_questions_and_counts_them(tmp_path):
    earlier = tmp_path / "earlier-questions.md"
    tmp_path.mkdir(exist_ok=True)
    earlier.write_text("## Earlier questions in this thread\n" + "Earlier answer. " * 20_000, encoding="utf-8")
    current = "c" * 330_000  # 150K tokens of current messages: with the block the frame passes what 450K leaves
    plain = research.prepare_research(run_record(tmp_path / "plain", kind="full", hint="And why?"),
                                      source_bundle(currentText=current))
    result = research.prepare_research(run_record(tmp_path, kind="full", hint="And why?", threadFile=str(earlier)),
                                       source_bundle(currentText=current))
    assert f"{earlier} holds them with their answers" in result["prompt"] and ", the earlier questions" in result["prompt"]
    assert result["aimCharacters"] < plain["aimCharacters"]  # the block is part of the writer's frame


def test_full_build_hands_off_the_fresh_packet_with_a_budget_never_an_old_gathering(tmp_path):
    old = {"hint": "B", "text": "An older gathering for another question", "manifest": "ap B"}
    result = research.prepare_research(run_record(tmp_path, kind="full", hint="A"), source_bundle(), packet=old)
    assert Path(result["packetPath"]).read_text() == source_bundle()["text"]
    assert not result["delta"] and result["basePath"] is None and result["changesPath"] is None
    assert not list(tmp_path.glob("previous-gathering*")) and "older gathering" not in result["prompt"]
    assert "Budget:" in result["prompt"] and f"{result['aimCharacters']:,} characters" in result["prompt"]
    assert "the records that answer it" in result["prompt"]
    # A delta without a usable base account is a full hand-off.
    assert not research.prepare_research(run_record(tmp_path / "nobase", kind="delta"), source_bundle(), base={})["delta"]


def test_prompt_allows_useful_supplement_outside_sources_and_recorded_questions_not_final_writing(tmp_path):
    prompt = research.prepare_research(run_record(tmp_path), source_bundle())["prompt"]
    for phrase in ("APs anywhere", "archived handles and line windows", "repository files/code", "native session histories",
                   "Follow maps and slices", "observed revisions/hashes", "current Conductor", "ask '[ap:TARGET]'",
                   "recorded Q&A", "No steers, rulings", "do not draft the account", "You do not publish an account",
                   "<saved file>.provenance.json", "node.search has no output_file", "Select, never answer",
                   "the owner trims anything over the writer's ceiling",
                   "Earlier boom accounts and answer APs, fork Results, and Navigator or other human-readable accounts "
                   "are commentary: select the records they cite, not them, unless the question is about the account itself."):
        assert phrase in prompt
    assert prompt.index("Select, never answer") < prompt.index("Earlier boom accounts and answer APs")


def test_the_brief_counts_leg_results_points_to_the_table_and_says_to_read_every_message_of_a_round(tmp_path):
    legs = [{"id": "l1", "handle": "[ap:LEG001]", "title": "⚖️ RESULT · U57 stage 0 · Leg 1 · done", "class": "leg",
             "unit": {"handle": "[ap:UNIT57]", "title": "📁 Unit U57 · First navigation"}, "leg": "Leg 1",
             "status": "result", "conductor": 50, "lines": [22, 131], "lineCount": 131, "characters": 24_000,
             "inPacket": True},
            {"id": "l2", "handle": "[ap:LEG002]", "title": "⚡ QUICK · IMPLEMENTER · U12 · Leg 1", "class": None,
             "unit": None, "leg": "Leg 1", "status": "no Result yet", "conductor": None, "lines": None,
             "lineCount": None, "characters": 0, "inPacket": False}]
    result = research.prepare_research(run_record(tmp_path, kind="full"), source_bundle(legs=legs))
    prompt = result["prompt"]
    assert "Read every assistant message of each round you look at, not only the round's final one" in prompt
    assert "beside a tool call" in prompt and "helpers may do that reading" in prompt
    assert "in whole rounds, each message marked written along the way or its round's final reply" in prompt
    assert "Leg Results (secondary, but watched): 1 of the program's 2 legs have a Result" in prompt
    assert "the table of contents lists every one (kind `leg Result`) with its leg, unit and note lines" in prompt
    assert "1 leg has no Result yet (its socket holds only the prompt) or could not be read, so no Result block: " \
           "[ap:LEG002]." in prompt
    assert not any(line.startswith("- [ap:LEG00") for line in prompt.splitlines())  # no second listing
    assert prompt.index("Leg Results (secondary") < prompt.index(S.TOC_CONVENTIONS) < prompt.index("Budget:")
    provenance = json.loads(Path(result["packetPath"] + ".provenance.json").read_text())
    assert [leg["handle"] for leg in provenance["legs"]] == ["[ap:LEG001]", "[ap:LEG002]"]
    assert "Leg Results (" not in research.prepare_research(run_record(tmp_path / "none"), source_bundle())["prompt"]


FINALS = [{"id": "f1", "handle": "[ap:FINAL1]", "title": "⚖️ CONSOLIDATION · accepted · FINAL · covers U47 · rev 1 · SYNTHESIZE",
           "kind": "FINAL", "form": "SYNTHESIZE", "state": "accepted",
           "scope": {"handle": "[ap:UNIT47]", "title": "📁 Unit U47 · Desktop session-name family drop-down"},
           "conductor": 8, "read": True, "characters": 46_351, "inPacket": True},
          {"id": "f2", "handle": "[ap:PRE053]", "title": "⚖️ CONSOLIDATION · DRAFT · PREFIX through Leg 2 · covers U53",
           "kind": "PREFIX", "form": "SYNTHESIZE", "state": "DRAFT", "scope": None, "conductor": None, "read": True,
           "characters": 9_000, "inPacket": True},
          {"id": "f3", "handle": "[ap:FINAL3]", "title": "⚖️ CONSOLIDATION · accepted · FINAL · covers U03 · rev 1 · SELECT",
           "kind": "FINAL", "form": "SELECT", "state": "accepted", "scope": None, "scopeKnown": False, "conductor": 117,
           "read": False, "characters": 0, "inPacket": False}]


@pytest.mark.parametrize("hint", [None, "Where did the test evidence look stronger than it was?"])
def test_the_brief_puts_finals_first_lists_every_final_and_keeps_leg_results_secondary_but_watched(tmp_path, hint):
    legs = [{"id": "l1", "handle": "[ap:LEG001]", "title": "⚖️ RESULT · U47 · Leg 1", "class": "leg", "unit": None,
             "leg": "Leg 1", "status": "result", "conductor": 7, "lines": [5, 9], "lineCount": 9, "characters": 900,
             "inPacket": True}]
    result = research.prepare_research(run_record(tmp_path, kind="full", hint=hint),
                                       source_bundle(consolidations=FINALS, legs=legs))
    prompt = result["prompt"]
    assert "Prefer whole reports, decisions and the Ledger" not in prompt
    for phrase in ("FINALs first: a FINAL is a consolidator's record of a closed scope",
                   "the result of a consolidator dedicatedly gathering what matters most and carrying it forward",
                   "FINALs are primary evidence", "more important than the Conductor Reports",
                   "read them before anything else and select them whole",
                   "its current PREFIX is the same consolidator's record so far and counts the same way",
                   "Leg Results are secondary: intermediate results that may hold targeted information that never made "
                   "it into the FINALs or the Conductor Reports", "pay close attention to them",
                   "Conductor Reports, decisions and the Ledger keep their place after the FINALs",
                   "A FINAL or PREFIX is not commentary: it is the program's own record.",
                   "The consolidators' records: 2 FINALs, 1 current PREFIX, each in the deterministic packet whole"):
        assert phrase in prompt
    if hint is None:
        assert "the FINALs first, then whole Conductor Reports, decisions and the Ledger" in prompt
    else:
        assert "Dan's question leads this selection" in prompt
    assert "The table of contents lists every one (kind FINAL, current PREFIX or history summary) with its scope. " \
           "Not readable, so not in the packet: [ap:FINAL3]." in prompt
    assert not any(line.startswith("- [ap:FINAL") or line.startswith("- [ap:PRE") for line in prompt.splitlines())
    order = [prompt.index(marker) for marker in ("FINALs first:", "The consolidators' records:", "Read every assistant message",
                                                  "Leg Results (secondary", "Budget:")]
    assert order == sorted(order)
    provenance = json.loads(Path(result["packetPath"] + ".provenance.json").read_text())
    assert [final["handle"] for final in provenance["consolidations"]] == ["[ap:FINAL1]", "[ap:PRE053]", "[ap:FINAL3]"]


def test_a_delta_marks_a_final_new_since_the_base_and_a_program_without_finals_says_so(tmp_path):
    delta = research.prepare_research(run_record(tmp_path / "delta", kind="delta"),
                                      source_bundle(consolidations=FINALS,
                                                    changes=changes_bundle(items=[{"id": "f1", "class": "consolidation"}])),
                                      base={"account": {"text": "Previous model-written base."}})
    assert "on a delta, those new or changed since the base" in delta["prompt"]
    assert "The consolidators' records: 2 FINALs, 1 current PREFIX" in delta["prompt"]
    none = research.prepare_research(run_record(tmp_path / "none"), source_bundle())["prompt"]
    assert "This program has no FINAL or PREFIX yet." in none and "The consolidators' records:" not in none


def test_the_gatherer_aims_at_450k_tokens_less_only_what_the_frame_leaves_under_the_700k_ceiling(tmp_path):
    from oc_view_cache import CEILING_TOKENS, CHARS_PER_TOKEN, SELECTION_TOKENS
    assert (SELECTION_TOKENS, CEILING_TOKENS) == (450_000, 700_000)
    small = research.prepare_research(run_record(tmp_path / "small"), source_bundle())
    assert small["aimCharacters"] == int(450_000 * CHARS_PER_TOKEN)
    assert "about 990,000 characters (about 450,000 Opus tokens" in small["prompt"]
    # A 300K-token frame (current messages here) leaves 400K under the ceiling: the aim is that room.
    edge = research.prepare_research(run_record(tmp_path / "edge"), source_bundle(currentText="m" * int(300_000 * CHARS_PER_TOKEN)))
    assert edge["aimCharacters"] == int(400_000 * CHARS_PER_TOKEN)
    # Past 640K of frame the aim stays at its 60K floor; the owner's trim order handles the rest.
    floor = research.prepare_research(run_record(tmp_path / "floor"), source_bundle(currentText="m" * int(680_000 * CHARS_PER_TOKEN)))
    assert floor["aimCharacters"] == int(60_000 * CHARS_PER_TOKEN)


def test_per_item_systemexit_and_exception_are_gaps_without_weakening_oc_pack(tmp_path):
    file = tmp_path / "actual.txt"
    file.write_text("Real saved body with a beginning and end.", encoding="utf-8")
    wf = FakeWF({"[ap:BAD001]": SystemExit("missing archived source"), "[ap:BAD002]": RuntimeError("read connection lost")})
    manifest = f"ap [ap:BAD001]\nap [ap:BAD002]\nfile {file}\nap [ap:GOOD01]\n"
    result = asyncio.run(research.render_manifest(manifest, wf=wf, coverage={"status": "complete", "omissions": ["Intentionally redundant"]}))
    assert [item["status"] for item in result["items"]] == ["missing", "missing", "rendered", "rendered"]
    assert result["coverage"]["status"] == "partial"
    assert len(result["coverage"]["missing"]) == 2
    assert result["coverage"]["omissions"] == ["Intentionally redundant"]
    assert "Real saved body with a beginning and end." in result["text"]
    assert "Actual source body." in result["text"]
    assert "Research source gap" in result["text"]
    with pytest.raises(SystemExit, match="missing archived source"):
        asyncio.run(research.pack.render_items([("ap", "[ap:BAD001]", "")], wf=research._ResearchReads(wf)))


def test_ack_only_generic_render_is_gap_and_saved_body_requires_explicit_file_item(tmp_path):
    saved = tmp_path / "saved-report.txt"
    saved.write_text("ACTUAL SAVED SOURCE BODY", encoding="utf-8")
    ack = json.dumps({"success": True, "output_file": str(saved), "path_record": {"requested": str(saved)},
                      "message": "ACKNOWLEDGEMENT IS NOT THE BODY"})
    wf = FakeWF({("glimpse", "run"): ack})
    params = {"root_handle": "[ap:SOURCE]", "output_file": str(saved)}
    first = asyncio.run(research.render_manifest("render glimpse run " + json.dumps(params), wf=wf))
    assert "ACTUAL SAVED SOURCE BODY" not in first["text"]
    assert "ACKNOWLEDGEMENT IS NOT THE BODY" not in first["text"]
    assert first["items"][0]["status"] == "missing"
    assert first["dependencies"][0]["params"] == params
    combined = asyncio.run(research.render_manifest("render glimpse run " + json.dumps(params) + f"\nfile {saved}\n", wf=wf))
    assert "ACTUAL SAVED SOURCE BODY" in combined["text"]
    assert "ACKNOWLEDGEMENT IS NOT THE BODY" not in combined["text"]
    assert combined["coverage"]["selectedItems"] == 1


def test_whole_aps_opt_out_of_guard_windows_are_preserved_and_archives_stay_labelled():
    archived = ("⚠️⚠️⚠️ ARCHIVED NODE: Served read-only from export file archive-001.json.\n"
                "[name: not editable] 📦 [ap:OLDAP1] Earlier plan\n1 | Earlier beginning\n2 | Earlier outcome")
    wf = FakeWF({"[ap:OLDAP1]": archived, "[ap:WINDOW]": "17 | Selected beginning\n18 | Selected end"})
    window = {"node_handle": "[ap:WINDOW]", "start_line": 17, "end_line": 18, "with_line_numbers": True}
    manifest = "ap [ap:OLDAP1]\nrender node read " + json.dumps(window) + '\nrender node read {"node_handle":"[ap:WHOLE1]"}\n'
    result = asyncio.run(research.render_manifest(manifest, wf=wf))
    assert wf.calls[0][2] == {"node_handle": "[ap:OLDAP1]", "max_lines": 0}
    assert wf.calls[1][2] == window
    assert wf.calls[2][2] == {"node_handle": "[ap:WHOLE1]", "max_lines": 0}
    assert archived in result["text"]
    assert "17 | Selected beginning\n18 | Selected end" in result["text"]
    assert result["items"][0]["archived"] is True
    assert result["items"][0]["full"] is True
    assert result["items"][1]["full"] is False
    assert result["items"][1]["windows"] == [{"family": "node", "verb": "read", "start_line": 17, "end_line": 18}]
    assert result["coverage"]["trimmed"] is True
    assert "archive-001.json" in result["dependencies"][0]["archiveOrigin"]
    assert result["dependencies"][1]["params"] == window


def test_saved_query_params_paging_provenance_and_exact_file_hash_are_preserved(tmp_path):
    saved = tmp_path / "saved-search.txt"
    body = 'PAGINATION ACTIVE\n[ap:FOUND1]\n19 | matching evidence\nhas_more: true\n'
    saved.write_text(body, encoding="utf-8")
    provenance = {"family": "node", "verb": "search", "params": {"root_handle": "[ap:OUTSIDE]", "query": "handoff",
                                                                 "offset": 0, "max_matches": 1, "include_archives": True},
                  "pagination": {"has_more": True, "next_offset": 1, "pages": [0]},
                  "archiveOrigin": "earlier-exports.json", "modifiedAt": None}
    Path(str(saved) + ".provenance.json").write_text(json.dumps(provenance), encoding="utf-8")
    result = asyncio.run(research.render_manifest(f"note Saved outside query, incomplete first page\nfile {saved}\n"))
    assert body.rstrip() in result["text"]
    assert result["dependencies"][0]["provenance"] == provenance
    assert result["dependencies"][0]["sha256"] == hashlib.sha256(body.encode()).hexdigest()
    assert result["items"][0]["pagination"]["next_offset"] == 1
    assert result["coverage"]["status"] == "partial"
    assert not result["coverage"]["missing"]  # Partial paging is not a failed body read.
    assert result["coverage"]["gaps"]


def test_direct_saved_query_report_keeps_response_paging_and_original_read_parameters():
    report = json.dumps({"text": "Actual matching lines", "has_more": True, "next_offset": 12})
    wf = FakeWF({("node", "search"): report})
    params = {"root_handle": "[ap:SOURCE]", "query": "trajectory", "offset": 10, "max_matches": 2}
    result = asyncio.run(research.render_manifest("render node search " + json.dumps(params), wf=wf))
    assert "Actual matching lines" in result["text"]
    assert result["dependencies"][0]["params"] == params
    assert result["dependencies"][0]["pagination"] == {"has_more": True, "next_offset": 12}
    assert result["coverage"]["status"] == "partial"


def test_guard_stubs_are_not_bodies_and_real_head_tail_reads_keep_partial_coverage():
    wf = FakeWF({"[ap:STUB01]": '{"read_guard":{"max_lines":400,"total_lines":900}}',
                 "[ap:PART01]": "1 | Actual beginning\n ... | ... 500 lines not shown; read a window\n900 | Actual end"})
    result = asyncio.run(research.render_manifest("ap [ap:STUB01]\nap [ap:PART01]\n", wf=wf))
    assert result["items"][0]["status"] == "missing"
    assert '"total_lines":900' not in result["text"]
    assert result["items"][1]["status"] == "partial"
    assert "Actual beginning" in result["text"] and "Actual end" in result["text"]
    assert result["coverage"]["status"] == "partial"


def test_a_bare_symbol_line_is_the_guarded_snippet_and_a_long_one_reads_partial_guarded():
    """Manager-Session-291: the shared oc_pack default is beacon.snippet's ordinary call, for the boom too. A long
    symbol's head and tail is a true partial (the guarded-snippet reason); a short one is whole; flags pass through."""
    long = ("[snippet: E:\\r\\a.py | lines 1069-1234 of 1520 | 166 lines, 11368 bytes, ~3790 tokens]\n"
            "1069 | async def long_one():\n"
            " ... | ... 102 lines not shown (1117-1218); read them with start_line=1117, end_line=1218\n"
            "1234 |     return merged")
    short = "[snippet: E:\\r\\a.py | lines 10-11 of 1520 | 2 lines, 30 bytes, ~10 tokens]\n10 | def short_one():\n11 |     pass"

    class SnippetWF(FakeWF):
        async def call(self, family, verb, params=None):
            self.calls.append((family, verb, dict(params or {})))
            return long if params["source_handle"] == "long_one" else short

    wf = SnippetWF()
    result = asyncio.run(research.render_manifest(
        "symbol long_one\nsymbol short_one\nsymbol short_one start_line=10 end_line=11 max_lines=0\n", wf=wf))
    assert [call[2] for call in wf.calls] == [{"source_handle": "long_one"}, {"source_handle": "short_one"},
                                              {"source_handle": "short_one", "start_line": 10, "end_line": 11,
                                               "max_lines": 0}]
    first, second, third = result["items"]
    assert first["status"] == "partial" and first["qualifications"] == [research.GUARDED_SNIPPET]
    assert "start_line=1117, end_line=1218" in result["text"] and "1234 |     return merged" in result["text"]
    assert second["status"] == "rendered" and second["full"] is True
    assert third["status"] == "rendered" and third["full"] is False
    assert third["windows"] == [{"family": "beacon", "verb": "snippet", "start_line": 10, "end_line": 11}]
    assert result["coverage"]["status"] == "partial"
    assert [gap["reason"] for gap in result["gaps"]] == [research.GUARDED_SNIPPET]


def test_saved_acknowledgement_file_does_not_become_evidence(tmp_path):
    saved = tmp_path / "ack.json"
    saved.write_text('{"success":true,"output_file":"/absolute/report.txt","message":"ACK ONLY"}', encoding="utf-8")
    result = asyncio.run(research.render_manifest(f"file {saved}\n"))
    assert result["items"][0]["status"] == "missing"
    assert "ACK ONLY" not in result["text"]
    assert result["dependencies"][0]["sha256"] == hashlib.sha256(saved.read_bytes()).hexdigest()


def test_source_file_hash_distinguishes_raw_bytes_from_lf_rendered_body(tmp_path):
    saved = tmp_path / "windows-source.txt"
    raw = "First α\r\nLast β\r\n".encode("utf-8")
    saved.write_bytes(raw)
    result = asyncio.run(research.render_manifest(f"file {saved}\n"))
    dependency = result["dependencies"][0]
    assert dependency["sha256"] == hashlib.sha256(raw).hexdigest()
    assert dependency["hashMatchesRendered"] is True
    assert dependency["renderedSha256"] == hashlib.sha256("First α\nLast β\n".encode()).hexdigest()
    assert "First α\nLast β" in result["text"]
    assert result["coverage"]["status"] == "complete"


def test_selected_packet_source_coverage_survives_inherited_file_provenance(tmp_path):
    packet = tmp_path / "packet.txt"
    packet.write_text("Still useful actual bodies.", encoding="utf-8")
    old_coverage = {"status": "partial", "missing": ["An unread archive"], "omissions": ["A deliberate old cut"]}
    Path(str(packet) + ".provenance.json").write_text(json.dumps({"coverage": old_coverage}))
    result = asyncio.run(research.render_manifest(f"file {packet}\n", coverage={"status": "complete", "missing": []}))
    assert result["coverage"]["status"] == "partial"
    assert result["coverage"]["missing"] == ["An unread archive"]
    assert result["coverage"]["omissions"] == ["A deliberate old cut"]
    assert result["coverage"]["trimmed"] is True
    assert result["coverage"]["sourceCoverages"] == [old_coverage]


def test_saved_complete_paging_receipt_does_not_mislabel_earlier_pages_in_collected_report(tmp_path):
    saved = tmp_path / "all-pages.txt"
    saved.write_text("PAGINATION ACTIVE\nFirst page has_more: true\nLast page has_more: false\n", encoding="utf-8")
    Path(str(saved) + ".provenance.json").write_text(json.dumps({"pagination": {"has_more": False, "pages": [0, 5, 10]}}))
    result = asyncio.run(research.render_manifest(f"file {saved}\n"))
    assert result["coverage"]["status"] == "complete"
    assert result["items"][0]["pagination"]["pages"] == [0, 5, 10]


def test_manifest_maps_then_skyview_then_ordered_items_use_existing_parser_and_compose():
    wf = FakeWF()
    result = asyncio.run(research.render_manifest("text Last source\nskyview [ap:SKY001]\nmap [ap:MAP001]\n", wf=wf))
    assert [(row["kind"], row["locator"]) for row in result["items"]] == [
        ("ap", "[ap:MAP001]"), ("ap", "[ap:SKY001]"), ("text", "Last source")]
    assert "CONTENTS: 3 section(s)" in result["text"]
    assert "NOTE: Project Map" in result["text"]
    assert "NOTE: SkyView" in result["text"]
    assert result["coverage"]["characters"] == len(result["text"])
    assert result["coverage"]["bytes"] == len(result["text"].encode())
    assert result["coverage"]["estimatedTokens"] == (len(result["text"]) + 3) // 4


def test_native_usage_excludes_copied_turns_keeps_unknown_amounts_and_separates_helpers(monkeypatch):
    def message(mid, at, tokens, cost=None):
        return {"id": mid, "type": "assistant", "time": {"created": at}, "tokens": tokens, **({"cost": cost} if cost is not None else {})}

    complete = {"input": 10, "output": 2, "reasoning": 1, "cache": {"read": 7, "write": 0}}
    sessions = {"ses_G": {"id": "ses_G", "time": {"created": 100},
                           "metadata": {"model": "openai/gpt-6.1-sol", "variant": "high"}},
                "ses_H": {"id": "ses_H", "time": {"created": 200}, "metadata": {"parent_seat": "ses_G"}}}
    histories = {"ses_G": [message("copied", 50, complete, 9), message("own", 101, complete, 0.2)],
                 "ses_H": [message("helper-own", 201, {"input": 3})]}
    monkeypatch.setattr(research.common, "oc_session", lambda sid: sessions[sid])
    monkeypatch.setattr(research.common, "oc_messages", lambda sid: histories[sid])
    monkeypatch.setattr(research.common, "oc_sessions", lambda: list(sessions.values()))
    usage = research._collect_native_usage("ses_G")
    assert usage["gatherer"]["status"] == "available"
    assert usage["gatherer"]["input"] == 10 and usage["gatherer"]["cost"] == 0.2
    assert usage["gatherer"]["inheritedTurnsExcluded"] == 1
    assert usage["gatherer"]["account"] is None  # Configured model is not a verified provider account.
    assert usage["helpers"][0]["status"] == "partial"
    assert usage["helpers"][0]["input"] == 3
    assert usage["helpers"][0]["cost"] is None and usage["helpers"][0]["cache_read"] is None
    assert "sealed" not in usage


def test_missing_native_accounting_is_not_a_verified_zero(monkeypatch):
    monkeypatch.setattr(research.common, "oc_session", lambda sid: {"id": sid})
    monkeypatch.setattr(research.common, "oc_messages", lambda sid: [])
    usage = research._session_usage("ses_MISSING")
    assert usage["status"] == "unavailable" and usage["cost"] is None and usage["input"] is None
    assert "timestamp unavailable" in usage["error"]


def test_absent_manifest_is_readable_failure_with_recovery_not_an_approval(tmp_path, monkeypatch):
    wf, events = FakeWF(), []
    seats = FakeSeats(monkeypatch, wf, script=((0, "done"), (0, "done")), manifests=[None],
                      usage={"gatherer": {"sessionId": "ses_SEAT_1", "status": "available", "input": 42},
                             "helpers": []})
    with pytest.raises(research.ResearchError, match="no usable deliverable and no next open rung") as failure:
        asyncio.run(research.gather_research(run_record(tmp_path, choices=("quick-grok47sub-xhigh",)), source_bundle(),
                                             wf=wf, progress=lambda **kw: events.append(kw)))
    details = failure.value.details
    assert Path(details["logPath"]).is_file()
    assert Path(details["seats"]["gatherer"][0]["inputs"]["baselinePath"]).is_file()
    assert events[-1]["usage"] == details["usage"]
    assert not any(event.get("phase") in ("ready", "publishing", "rendering") for event in events)
    assert all(verb == "point.capture" for _, verb, _ in wf.calls)  # the seat's socket and its one nudge
    assert len(seats.launches) == 1 and len(seats.resumes) == 1  # one nudge on the same seat, then the failure
    assert "No such file" in str(failure.value)  # our own read fails, never a provider's words
    assert "quick-grok47sub-xhigh ended {'phase': 'done'" in str(failure.value)


def test_a_start_that_fails_after_allocation_waits_on_its_session_instead_of_relaunching(tmp_path, monkeypatch):
    wf, events = FakeWF(), []

    def allocated_then_lost(index, sid, path, wf_):
        path.write_text(usable_manifest(False, tmp_path), encoding="utf-8")  # the seat did deliver
        raise SystemExit("Prompt delivery outcome is unknown; do not duplicate launch.")

    seats = FakeSeats(monkeypatch, wf, script=((0, "done"),), manifests=[None], on_start=allocated_then_lost,
                      sessions=("ses_ALLOCATED",))
    result = asyncio.run(research.gather_research(run_record(tmp_path), source_bundle(), wf=wf,
                                                  progress=lambda **kw: events.append(kw)))
    assert len(seats.launches) == 1  # a session exists: its own to finish, never a second start
    assert result["sessionId"] == "ses_ALLOCATED"
    assert result["gathererSocket"] == "[ap:GATHER]"
    assert seats.resumes == []
    assert seats.manifest_paths[0].is_file()  # its delivery landed even though the start call did not return
    assert result["investigator"]["end"] == {"phase": "done", "category": None}
    assert seats.waits == [("ses_ALLOCATED", 540)] and seats.adopted == []  # the known session is waited, not rediscovered


def test_an_unknown_or_running_observation_is_recorded_and_re_armed(tmp_path, monkeypatch):
    for tools in (False, True):
        scratch = tmp_path / f"{'tool' if tools else 'standing'}-{tools}"
        wf = tool_wf() if tools else FakeWF()
        run = tool_run(scratch, choices=("quick-grok47sub-xhigh", "quick-glm54sub-max")) if tools \
            else run_record(scratch)
        seats = FakeSeats(monkeypatch, wf, script=((5, "unknown"), (2, "running"), (2, "waiting"), (0, "done")),
                          manifests=[usable_manifest(tools, scratch)])
        result = asyncio.run(research.gather_research(run, tool_bundle() if tools else source_bundle(), wf=wf))
        assert seats.waits == [("ses_SEAT_1", 540)] * 4 and seats.ends == ["ses_SEAT_1"] * 4
        assert len(seats.launches) == 1 and seats.resumes == []  # nothing decided, nothing spent twice
        assert result["sessionId"] == "ses_SEAT_1"
        assert "researchIncomplete" not in result["investigator"]
        assert result["investigator"]["end"] == {"phase": "done", "category": None}


def test_explicit_collect_existing_reuses_recorded_seat_and_manifest_without_rewriting_inputs(tmp_path, monkeypatch):
    initial = research.prepare_research(run_record(tmp_path, kind="delta", previous={"mode": "summary", "hint": None}),
                                        source_bundle(text="Original prepared source bodies.\n"),
                                        packet={"hint": None, "text": "Original previous gathering", "manifest": "ap [ap:OLDAP1]"})
    manifest_file = Path(initial["manifestPath"])
    manifest_file.write_text(f"file {initial['baselinePath']}\n", encoding="utf-8")
    inputs = {path: path.read_bytes() for path in tmp_path.iterdir() if path.is_file()}
    run = run_record(tmp_path, kind="delta", previous={"mode": "summary", "hint": None}, resumeGatherer=True,
                     sessionId="ses_RECORDED", gathererSocket="[ap:EXISTS]", manifestPath=initial["manifestPath"],
                     logPath=initial["logPath"], gathererInputs={key: value for key, value in initial.items() if key != "prompt"})
    monkeypatch.setattr(research, "prepare_research", lambda *a, **kw: pytest.fail("An existing gatherer's inputs must not be rewritten."))
    wf = FakeWF()
    seats = FakeSeats(monkeypatch, wf, script=((2, "running"), (0, "done")),
                      usage={"gatherer": {"sessionId": "ses_RECORDED", "status": "partial"}, "helpers": []})
    monkeypatch.setattr(research.seat, "start_quick", lambda **kw: pytest.fail("Collect-existing must not launch another native seat."))
    result = asyncio.run(research.gather_research(run, source_bundle(text="New body must not overwrite in-use files."), wf=wf))
    assert wf.calls == []  # The existing child socket is not captured again.
    assert seats.waits == [("ses_RECORDED", 540), ("ses_RECORDED", 540)]
    assert seats.adopted == []  # a recorded session is waited as it is, never discovered again
    assert result["sessionId"] == "ses_RECORDED" and result["gathererSocket"] == "[ap:EXISTS]"
    assert "Original prepared source bodies." in result["text"]
    assert "New body must not overwrite" not in result["text"]
    assert result["artifacts"]["resumeGatherer"] is True
    assert all(path.read_bytes() == body for path, body in inputs.items())


def test_collect_existing_requires_explicit_complete_identities_and_never_guesses(tmp_path):
    with pytest.raises(research.ResearchError, match="recorded seat, socket and manifest identities"):
        asyncio.run(research.gather_research(run_record(tmp_path, resumeGatherer=True, sessionId="ses_RECORDED"),
                                            source_bundle(), wf=FakeWF()))
    assert list(tmp_path.iterdir()) == []


def test_stale_native_id_alone_does_not_adopt_previous_full_owed_cycle(tmp_path, monkeypatch):
    wf = FakeWF()
    launches, _, _ = fake_native(monkeypatch, wf, f"file {tmp_path / 'deterministic-packet.txt'}\n")
    run = run_record(tmp_path, resumeGatherer=False, sessionId="ses_EARLIER_CYCLE", gathererSocket="[ap:OLDSEAT]", regather=True)
    result = asyncio.run(research.gather_research(run, source_bundle(), wf=wf))
    assert len(launches) == 1
    assert result["sessionId"] == "ses_ACTUAL_NATIVE_ID"
    assert result["gathererSocket"] == "[ap:GATHER]"
    assert result["artifacts"]["resumeGatherer"] is False


def test_invalid_manifest_is_readable_and_does_not_invent_default_selection():
    with pytest.raises(research.ResearchError, match="could not be parsed") as failure:
        asyncio.run(research.render_manifest("an-invented-item [ap:SOURCE]"))
    assert failure.value.details["manifest"] == "an-invented-item [ap:SOURCE]"


def test_research_agent_choice_keeps_an_explicit_or_environment_agent(monkeypatch, capsys):
    monkeypatch.delenv(research.RESEARCH_AGENT_ENV, raising=False)
    assert research.research_agent_choice("quick-sol61-high") == "quick-sol61-high"
    monkeypatch.setenv(research.RESEARCH_AGENT_ENV, "quick-opus55-high")
    assert research.research_agent_choice(None) == "quick-opus55-high"
    assert research.research_agent_choice("quick-glm53sub-high") == "quick-glm53sub-high"
    assert research.research_agent_choice("not-a-quick-agent") == "quick-opus55-high"
    assert "not-a-quick-agent" in capsys.readouterr().err
    assert research.research_launch("quick-sol61-high")["model"].startswith("openai/gpt-6.1-sol")
    assert research.research_launch("quick-opus55-high")["model"].startswith("anthropic/")


def test_the_default_gatherer_is_the_same_xhigh_seat_in_both_modes(monkeypatch):
    monkeypatch.delenv(research.RESEARCH_AGENT_ENV, raising=False)
    assert research.DEFAULT_RESEARCH_AGENT == "quick-grok47sub-xhigh"
    assert research.research_agent_choice(None) == research.DEFAULT_RESEARCH_AGENT
    assert research.research_agent_choice(None, tools=True) == research.DEFAULT_RESEARCH_AGENT


def test_named_research_agent_is_the_seat_that_starts(tmp_path, monkeypatch):
    wf = FakeWF()
    launches, _, _ = fake_native(monkeypatch, wf, f"file {tmp_path / 'deterministic-packet.txt'}\n")
    run = run_record(tmp_path, researchAgent="quick-sol61-high", choices=None)
    result = asyncio.run(research.gather_research(run, source_bundle(), wf=wf))
    assert launches[0]["agent"] == "quick-sol61-high"
    assert launches[0]["model"].startswith("openai/gpt-6.1-sol")
    assert result["investigator"]["agent"] == "quick-sol61-high"
    assert result["investigator"]["fallback"] is False
    assert "gpt-6.1-sol" in result["investigator"]["model"]


def test_a_failed_start_with_no_session_on_the_socket_moves_once_to_the_next_rung(tmp_path, monkeypatch):
    wf = FakeWF(sockets=["[ap:FIRST]", "[ap:SECOND]"])
    seats = FakeSeats(monkeypatch, wf, script=((0, "done"),), manifests=[None, usable_manifest(False, tmp_path)],
                      sessions=("ses_FIRST", "ses_SECOND"), fail_starts={0},
                      error_text="creating the quick session → 429: weekly pool exhausted", adopt=lambda row: None)
    result = asyncio.run(research.gather_research(run_record(tmp_path), source_bundle(), wf=wf))
    assert [launch["agent"] for launch in seats.launches] == ["quick-grok47sub-xhigh", "quick-glm54sub-max"]
    assert seats.adopted == ["[ap:FIRST]"]  # the claimed socket was reconciled before any second start
    assert wf.minted == ["[ap:FIRST]", "[ap:SECOND]"]
    assert capture_parent(wf, "[ap:SECOND]") == "[ap:FIRST]"
    assert seats.manifest_paths[0] != seats.manifest_paths[1]
    assert result["sessionId"] == "ses_SECOND"
    assert result["investigator"]["fallback"] is True
    assert result["investigator"]["requested"] == "quick-grok47sub-xhigh"
    assert "fell back once" in research.investigator_line(result["investigator"])


def test_gathering_action_names_whole_approval_or_a_selection(tmp_path):
    prepared = {"delta": False, "packetPath": str(tmp_path / "packet.txt"), "changesPath": None}
    approved = [{"kind": "file", "locator": prepared["packetPath"], "status": "rendered"}]
    assert research._gathering_action({}, prepared, approved) == "approve"
    assert research._gathering_action({}, prepared, approved + [{"kind": "ap", "locator": "[ap:EXTRA1]", "status": "rendered"}]) == "select"
    assert research._gathering_action({}, {**prepared, "delta": True}, [{"kind": "ap", "locator": "[ap:X]", "status": "rendered"}]) == "delta-select"


SAMPLE_SWARM = "8b4e2f91-a3c7-4d62-9e51-3f7a8c2d6b44"     # Sample Swarm's root id (W6: durable truth, no dict)
RUN_PROGRAM = "01234567-89ab-cdef-0123-456789abcdef"      # run_record's default program (see below)


@pytest.fixture(autouse=True)
def _typed_program_truth(_private_engine_store, tmp_path_factory, monkeypatch):
    """W6-Engine-Typed: ``company_facing`` reads the durable ``meta_program_truth`` through Room, so this file's own
    engine store carries the run's program, its target and Sample Swarm, and the cutover gate is stamped. Kept in a
    dedicated directory outside ``tmp_path`` so empty-dir assertions stay clean."""
    engine_dir = tmp_path_factory.mktemp("w6_view_research_engine")
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    from engine.meta import records
    from engine.prog.store import ProgRecords
    from engine.store import Store

    store = Store.open()
    try:
        records.ensure(store)
        ProgRecords.ensure(store)
        owner = ProgRecords(store, clock=lambda: 1_800_000_000.0)
        owner.mark_migrated()
        owner.mark_engine_typed_migrated()
        with store.write("meta") as tx:
            for handle, core, root_id, sensitivity in (
                    ("[ap:SWSMP1]", "SWSMP1", SAMPLE_SWARM, "company_restricted"),
                    ("[ap:TARGET]", "TARGET", "b2c3d4e5-0000-4000-8000-0000000000ff", "standard"),
                    ("[ap:DFLTP1]", "DFLTP1", RUN_PROGRAM, "standard")):
                records.put_program_truth(tx, {"handle": handle, "core": core, "root_id": root_id,
                                               "sensitivity_class": sensitivity, "kind": "full",
                                               "updated_at": 1_800_000_000.0})
    finally:
        store.close()
CHINESE_AGENTS = ("quick-glm53sub-high", "quick-glm54sub-high", "quick-glm54sub-max", "quick-glm53sub-flash-high",
                  "quick-glm53-openrouter-prime", "quick-ds41-flash", "quick-kimi31-high", "quick-kimi-k3-or")


def test_the_allow_list_classifies_every_registered_agent_and_sample_swarm_by_any_handle(monkeypatch):
    for agent in CHINESE_AGENTS:
        assert not research.non_chinese_agent(agent), agent
    for agent in (research.DEFAULT_RESEARCH_AGENT, research.COMPANY_HELPER_AGENT, "quick-sol61-high", "quick-opus55-high"):
        assert research.non_chinese_agent(agent), agent
    assert research.COMPANY_HELPER_AGENT == "quick-haiku55-high"  # the helper-only Haiku choice
    assert research.non_chinese_model("xai/grok-4.7") and research.non_chinese_model("claude-haiku-5-5")
    assert research.non_chinese_model({"providerID": "anthropic", "id": "claude-haiku-5-5"})
    assert not research.non_chinese_model({"providerID": "zai-coding-plan", "id": "glm-5.3"})
    assert not research.non_chinese_model("openrouter/anthropic/claude-haiku-5-5")  # no route outside the allow-list
    assert not research.non_chinese_model(None) and not research.non_chinese_model("glm-5.3")
    for handle in ("[ap:SWSMP1]", "swsmp1", SAMPLE_SWARM[:8], SAMPLE_SWARM, SAMPLE_SWARM.upper()):
        assert research.company_facing(handle), handle
    assert not research.company_facing("[ap:TARGET]", None, "", "not-a-handle")
    with pytest.raises(research.SensitivityUnreadableError):        # FM-1: a handle-shaped token never reads standard
        research.company_facing("782f70")
    monkeypatch.delenv(research.NO_CHINESE_ENV, raising=False)
    assert not research.no_chinese_requested(False) and research.no_chinese_requested(True)
    for value, wanted in (("1", True), ("yes", True), ("0", False), ("off", False), ("", False)):
        monkeypatch.setenv(research.NO_CHINESE_ENV, value)
        assert research.no_chinese_requested(False) is wanted, value


def test_the_removed_wording_and_built_in_fallback_machinery_is_gone():
    for gone in ("_START_REFUSAL", "_start_refusal", "_first_turn_refusal", "_grok_launch", "research_fallback",
                 "NO_CHINESE_FALLBACK", "TOOL_RESEARCH_AGENT", "TOOL_START_FALLBACK", "TOOL_NO_CHINESE_FALLBACK",
                 "GROK_START_FALLBACK", "RESEARCH_FALLBACK_ENV", "_launch_gatherer"):
        assert not hasattr(research, gone), gone
    assert research.helper_agent_choice(None, no_chinese=True) == research.COMPANY_HELPER_AGENT
    assert research.helper_agent_choice("quick-ds41go-flash", no_chinese=True) == research.COMPANY_HELPER_AGENT


def test_under_the_rule_an_explicit_chinese_agent_is_refused_at_start_not_rewritten(tmp_path, monkeypatch):
    monkeypatch.delenv(research.RESEARCH_AGENT_ENV, raising=False)
    # The choice keeps what was asked; the allow-list refuses the start, it never swaps the agent silently.
    assert research.research_agent_choice("quick-glm53sub-high", no_chinese=True) == "quick-glm53sub-high"
    wf = FakeWF()
    run = run_record(tmp_path, noChinese=True, choices=("quick-glm53sub-high", "quick-grok47sub-xhigh"))
    seats = FakeSeats(monkeypatch, wf, script=(), manifests=[])
    with pytest.raises(research.ResearchError, match="not allowed under the no-Chinese rule") as failure:
        asyncio.run(research.gather_research(run, source_bundle(), wf=wf))
    assert seats.launches == []  # refused before any start
    assert wf.captures  # the brief and socket were prepared, then the rule refused the start
    assert failure.value.details["seats"]["gatherer"][0]["agent"] == "quick-glm53sub-high"


def test_a_company_facing_program_refuses_a_chinese_agent_at_start_even_on_an_old_receipt(tmp_path, monkeypatch):
    wf = FakeWF()
    run = run_record(tmp_path, program=SAMPLE_SWARM, target="[ap:SWSMP1]", researchAgent="quick-glm53sub-high",
                     choices=None)
    assert "noChinese" not in run and research.run_no_chinese(run)
    seats = FakeSeats(monkeypatch, wf, script=(), manifests=[])
    with pytest.raises(research.ResearchError, match="not allowed under the no-Chinese rule"):
        asyncio.run(research.gather_research(run, source_bundle(), wf=wf))
    assert seats.launches == []


def test_the_company_facing_ladder_orders_grok_then_haiku_and_falls_back_to_it(tmp_path, monkeypatch):
    assert research.posture.helper_rungs(BOOM_LADDERS, company_facing=True, ladder_name="boom_gatherers") == [
        "quick-grok47sub-xhigh", "quick-haiku55-xhigh"]
    wf = FakeWF()
    run = run_record(tmp_path, noChinese=True, choices=("quick-grok47sub-xhigh", "quick-haiku55-xhigh"))
    seats = FakeSeats(monkeypatch, wf, script=((4, "attention"), (0, "done")),
                      manifests=[None, usable_manifest(False, tmp_path)],
                      error_text="a provider's brand-new refusal sentence, never seen before")
    result = asyncio.run(research.gather_research(run, source_bundle(), wf=wf))
    assert [launch["agent"] for launch in seats.launches] == ["quick-grok47sub-xhigh", "quick-haiku55-xhigh"]
    assert seats.launches[1]["model"].startswith("anthropic/claude-haiku")
    assert not any(not research.non_chinese_model(launch["model"]) for launch in seats.launches)
    assert result["investigator"]["fallback"] is True and result["investigator"]["noChinese"] is True
    assert "no Chinese model" in research.investigator_line(result["investigator"])
    assert "Start a helper only as quick-haiku55-high" in wf.prompt
    assert "may follow the harness's current CAST rules" not in wf.prompt


def test_a_helper_on_a_chinese_model_under_the_rule_is_shown_on_the_investigator(tmp_path, monkeypatch):
    wf = FakeWF()
    helpers = [{"sessionId": "ses_DS_HELPER", "model": "openrouter/deepseek/deepseek-v4.1-flash-1017"},
               {"sessionId": "ses_OK_HELPER", "model": {"providerID": "anthropic", "id": "claude-haiku-5-5"}}]
    seats = FakeSeats(monkeypatch, wf, script=((0, "done"),), manifests=[usable_manifest(False, tmp_path)],
                      usage={"gatherer": {"sessionId": "ses_SEAT_1", "status": "available", "model": "xai/grok-4.7"},
                             "helpers": helpers})
    result = asyncio.run(research.gather_research(run_record(tmp_path, noChinese=True), source_bundle(), wf=wf))
    assert result["investigator"]["chineseHelpers"] == ["ses_DS_HELPER"]
    assert "⚠️ yet a helper ran on a Chinese model: ses_DS_HELPER" in research.investigator_line(result["investigator"])


# ---------------------------------------------------------------------------------------------------------------
# Tool mode (piece 8 of the tool-mode build; specification [ap:GMOCN3] §6, Appendix B, [ap:UZA2ED] tweak 3;
# contract [ap:547BDB] §0, §2): the gatherer's brief and first message, earlier N, packet versus outside, the
# fallback by mode and `oc.sh view_run --measure`.

TOOLS = {"size": "large", "budget": 250_000, "selection": 200_000, "ceiling": 375_000, "target": 0.525}
PKT_UUID = "11111111-2222-3333-4444-555555555555"
WIN_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
OUT_UUID = "99999999-8888-7777-6666-555555555555"
TWIN_UUID = "77777777-6666-5555-4444-333333333333"
ORIENTATION = ("### Card Purpose\n\nWhy the program exists.\n\n### skyview · [ap:SKY001] · The SkyView\nThe SkyView body."
               "\n\n### Other sources\n#### A · The StageConfiguration\n- Project Map · [ap:MAP001]")


def tool_run(tmp_path, *, route="direct", **changes):
    return run_record(tmp_path, mode="tools", hint="Why did unit 3 change its approach?", tools=dict(TOOLS),
                      route=route, job="outside" if route == "direct" else "select",
                      plan={"estimatedTokens": 120_000}, gathererParent="[ap:MGRDOC]", **changes)


def tool_bundle(**changes):
    items = [{"id": PKT_UUID, "handle": "[ap:PKT001]", "class": "report", "text": "Packet report", "ranges": [[1, 40]],
              "lineCount": 40, "full": True},
             {"id": WIN_UUID, "handle": WIN_UUID, "class": "leg", "text": "Leg Result", "ranges": [[22, 131]],
              "lineCount": 131, "full": False}]
    return source_bundle(orientation=ORIENTATION, items=items, history="Report body.", overlays="Whole Ledger.",
                         **changes)


class ToolWF(FakeWF):
    """FakeWF with the resolver: `uuids` maps a handle to the node's full UUID (absent: unresolvable)."""

    def __init__(self, replies=None, uuids=None, sockets=None):
        super().__init__(replies, sockets=sockets)
        self.uuids = uuids or {}

    async def call(self, family, verb, params=None):
        if (family, verb) == ("node", "resolve"):
            self.calls.append((family, verb, dict(params or {})))
            uuid = self.uuids.get(params["node_handle"])
            return json.dumps({"success": True, "resolved_uuid": uuid} if uuid else {"success": False, "candidates": []})
        return await super().call(family, verb, params)


def offered_thread(tmp_path, *, block="## Earlier questions: yours to choose\n- `earlier 1` · answered"):
    path = tmp_path / "earlier" / "01.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Earlier answer one, whole.", encoding="utf-8")
    return {"offered": [{"n": 1, "key": "k1", "question": "Earlier one?", "at": 1, "characters": 26, "path": str(path)},
                        {"n": 2, "key": "k2", "question": "Earlier two?", "at": 2, "characters": 9, "path": None}],
            "selected": [], "selectedBy": "combiner", "bypass": False, "block": block}


def test_the_gatherer_is_told_who_is_waiting_just_before_it_is_told_to_ask(tmp_path):
    """K2: a --prompt-author question's own session is named before the asking paragraph and in the chained-ask
    request, on both routes; a question with no waiting seat within reach keeps the brief as it was."""
    from oc_view_answer import waiting_paragraph
    for route in ("direct", "gathered"):
        run = tool_run(tmp_path / route, route=route, callerSession="ses_author", callerRuntime="opencode",
                       promptAuthor=True)
        brief = research.prepare_research(run, tool_bundle(), tools=TOOLS)["prompt"]
        paragraph = waiting_paragraph(run)
        assert "`ses_author` (the program's prompt author) asked this question and is waiting" in paragraph
        assert brief.index(paragraph) < brief.index("**Ask.** Dan, on asking the program's agents")
        assert "> ses_author asked this question and is waiting on its answer: if ‹id› is that session, decline" in brief
    plain = research.prepare_research(tool_run(tmp_path / "plain"), tool_bundle(), tools=TOOLS)["prompt"]
    assert "Who is waiting" not in plain and "waiting on its answer" not in plain


def test_the_outside_job_s_brief_and_first_message_carry_the_frame_the_thread_and_the_question(tmp_path):
    from oc_view_answer import DAN_ON_ASKING
    from oc_view_summary import THREAD_HEAD
    picks = tmp_path / "earlier-questions.md"
    picks.write_text(THREAD_HEAD + "\n\n### Earlier question 1 · answered then\nQuestion (JSON string): \"Before?\"\n\n"
                     "Answer (verbatim):\nThe picked answer, whole.", encoding="utf-8")
    run = tool_run(tmp_path, threadFile=str(picks), thread=offered_thread(tmp_path), checkModel="claude-haiku-5-5:xhigh")
    prepared = research.prepare_research(run, tool_bundle(), tools=TOOLS)
    brief, attachment = prepared["prompt"], prepared["attachment"]
    assert brief.startswith("You are a QUICK WORKER gathering for the boom's tool mode. An answering agent with tools "
                            "answers Dan's question from what you hand over; you gather, you never answer.")
    for phrase in ("Route: direct; your job: outside", "do not select from it", "(about 120,000 tokens with the frame)",
                   "the items the references block and the other-sources index name", "already in the packet", DAN_ON_ASKING,
                   "the Conductor first, since it holds the program's whole thread",
                   "ask ‹id or \"[ap:TARGET]\"› --max 540 --when-idle 300 --check-answer --check-model "
                   "claude-haiku-5-5:xhigh <<'EOF'", "never pass `--force-context`", "I am the boom's gatherer",
                   "--rules --force --file -` saying *Continue your task exactly where you stopped*",
                   "Every Q&A you use goes into your dossier verbatim", "**Summaries.**",
                   "labelled as yours, with the handles they cover", "**Gather, never answer.**",
                   f"listed with one `file {tmp_path / 'dossier.md'}` line", "### Summary by the gatherer · ‹what it covers›",
                   "`Covers: ‹handles›`", "### Q&A · ‹agent id› (‹its row›) · ‹asked at›", "`earlier N`",
                   "may not exceed about 375,000 tokens (C); without your hand-off it is about 120,000, so your hand-off "
                   "has about 255,000 tokens", "view_run --measure research-test-run", "Aim at what the question needs",
                   "`--agent quick-ds41go-flash`", "Web lookups: only public references",
                   f"the other-sources index", str(tmp_path / "earlier" / "01.md")):
        assert phrase in brief, phrase
    # Tweak 3 and §8.2: no sealed selection rule, no "ONLY the current Conductor", no writer anywhere in the brief.
    for gone in ("Select, never answer", "ONLY the current Conductor", "FINALs first", "Effective question"):
        assert gone not in brief, gone
    assert "writer" not in brief.lower()
    assert prepared["aimCharacters"] == int(255_000 * 2.2) and prepared["roomTokens"] == 255_000
    assert (prepared["route"], prepared["job"], prepared["packetTokens"]) == ("direct", "outside", 120_000)
    # The first message: the brief, then the frame whole, the earlier questions, and the question last.
    assert attachment.startswith(brief.rstrip("\n") + "\n\n# The frame\n") and ORIENTATION in attachment
    assert "The SkyView body." not in brief and THREAD_HEAD.splitlines()[0] not in attachment
    order = [attachment.index(marker) for marker in ("# The frame", "# The earlier questions", "The picked answer, whole.",
                                                     "`earlier 1` · answered", "# Dan's question (JSON string)")]
    assert order == sorted(order)
    assert attachment.endswith('# Dan\'s question (JSON string)\n"Why did unit 3 change its approach?"\n')
    assert Path(prepared["attachmentPath"]).read_text(encoding="utf-8") == attachment
    assert "writer" not in attachment.split("# The frame")[0].lower()


def test_the_earlier_questions_paragraph_says_only_what_is_true_of_what_is_offered(tmp_path):
    """B2 (B1's warning): the gatherer's account of the earlier questions is worded for any asker and the new bar, and
    names attached answers only when there are some and the ones to choose only when they are offered."""
    from oc_view_summary import OLDER_HEAD, THREAD_HEAD
    older = OLDER_HEAD + "\n\n- `earlier 1` · answered then · \"Old?\" · 9 characters · /x/01.md · record /x/r.json"
    only_older = research.prepare_research(tool_run(tmp_path / "older", thread=offered_thread(tmp_path, block=older)),
                                           tool_bundle(), tools=TOOLS)
    picks = tmp_path / "earlier-questions.md"
    picks.write_text(THREAD_HEAD + "\n\n### Earlier question 1 · answered then\nQuestion (JSON string): \"Before?\"\n\n"
                     "Answer (verbatim):\nThe picked answer, whole.", encoding="utf-8")
    only_picks = research.prepare_research(tool_run(tmp_path / "picks", threadFile=str(picks),
                                                    thread=offered_thread(tmp_path, block="")), tool_bundle(), tools=TOOLS)
    both = research.prepare_research(tool_run(tmp_path / "both", threadFile=str(picks),
                                              thread=offered_thread(tmp_path, block=older)), tool_bundle(), tools=TOOLS)
    head = "# The earlier questions\nEarlier questions about this program, by Dan or by agents."
    for prepared in (only_older, only_picks, both):
        paragraph = prepared["attachment"].split(head, 1)[1].split("\n", 1)[0]
        assert "follows up" not in paragraph and "Dan's" not in paragraph
    assert head + " Those below are yours to attach, by the bar, with one line `earlier N`" in only_older["attachment"]
    assert "Attached already" not in only_older["attachment"] and "attached already" not in only_older["attachment"]
    assert head + " Those attached already hold something the new question needs" in only_picks["attachment"]
    assert "yours to attach" not in only_picks["attachment"]
    assert " The others below are yours to attach" in both["attachment"] and "## Attached already\nThe question selector" \
        in both["attachment"]
    assert "`earlier N` attaches an earlier question about this program; this question has none to offer." in \
        only_picks["prompt"]


def test_an_agent_s_question_closes_the_gatherer_s_first_message_as_that_agent_s(tmp_path):
    conductor = {"kind": "conductor", "session": "cc-c", "runtime": "claude", "program": "[ap:TARGET]", "own": True}
    agent = research.prepare_research(tool_run(tmp_path / "agent", callerSession="cc-c", callerRuntime="claude",
                                               asker=conductor), tool_bundle(), tools=TOOLS)
    assert agent["attachment"].endswith("# The question (JSON string), asked by a Conductor of this program\n"
                                        '"Why did unit 3 change its approach?"\n')
    assert "This question was asked by a Conductor of this program, not by Dan" in agent["prompt"]
    dans = research.prepare_research(tool_run(tmp_path / "dans", asker={**conductor, "kind": "manager"}),
                                     tool_bundle(), tools=TOOLS)
    assert dans["attachment"].endswith('# Dan\'s question (JSON string)\n"Why did unit 3 change its approach?"\n')


def test_every_gatherer_s_first_message_carries_the_one_frame_with_the_whole_card(tmp_path):
    """The standing account's gatherer (full and delta) and the tool gatherer read the same frame inline: the packet's
    orientation whole, whose head is the 📇 card whole (frame_text), its Result and Owed a dated snapshot; the tool
    gatherer's also carries the other-sources index, and only its own brief says nothing of a writer."""
    from oc_view_story import frame_text
    card = {"purpose": {"text": "Keep the handoff gapless.", "at": 1, "by": "Manager"},
            "result": {"text": "Unit 2 landed.", "at": 2, "by": "Conductor -003", "state": "running"},
            "owed": {"items": ["Dan: choose the soak", "Manager: send the restart"], "at": 2, "by": "Conductor -003"}}
    orientation = frame_text(card, []) + "\n\n### skyview · [ap:SKY001] · The SkyView\nThe SkyView body."
    index = "\n\n### Other sources\n#### A · The StageConfiguration\n- Project Map · [ap:MAP001]"
    full = research.prepare_research(run_record(tmp_path / "full"), source_bundle(orientation=orientation))
    delta = research.prepare_research(run_record(tmp_path / "delta", kind="delta"),
                                      source_bundle(orientation=orientation, changes=changes_bundle()),
                                      base={"account": {"text": "Previous base."}})
    tool = research.prepare_research(tool_run(tmp_path / "tool"), {**tool_bundle(), "orientation": orientation + index},
                                     tools=TOOLS)
    assert delta["delta"]
    for prepared, reader, extra in ((full, "the writer", " and the current Briefs."),
                                    (delta, "the writer", " and the current Briefs."),
                                    (tool, "the answering agent", ", the current Briefs, then the references block (what "
                                     "the program's configuration and its DECISIONs name) and the other-sources index "
                                     "(its sessions).")):
        attachment = prepared["attachment"]
        head = prepared["prompt"].rstrip("\n") + "\n\n" if prepared is tool else ""
        assert attachment.startswith(head + "# The frame\n")
        frame = attachment.split("# The frame\n", 1)[1]
        assert frame.startswith(f"The program's orientation, whole, as {reader} gets it: the card whole, its Result "
                                f"and Owed a dated snapshot; the SkyView{extra}\n\n{orientation}")
        for part in ("Keep the handoff gapless.", "### Card Result/Owed (dated snapshot)", "Unit 2 landed.",
                     "- Dan: choose the soak", "- Manager: send the restart"):
            assert frame.count(part) == 1, part
        assert Path(prepared["attachmentPath"]).read_text(encoding="utf-8") == attachment
    assert index in tool["attachment"] and "Other sources" not in full["attachment"] + delta["attachment"]
    # The standing gatherer's brief stays byte for byte its socket's note; the frame rides only in the first message.
    for prepared in (full, delta):
        assert "the writer adds orientation" in prepared["prompt"] and "# The frame" not in prepared["prompt"]
        assert prepared["attachment"].startswith(research.frame_part(orientation, tools=False)
                                                 + "\n\n# The packet's table of contents")
    assert "the frame (the card whole, its Result and Owed a dated snapshot; the SkyView" in tool["prompt"]


def test_the_select_job_keeps_today_s_evidence_order_and_aims_at_s_never_below_half(tmp_path):
    legs = [{"id": "l1", "handle": "[ap:LEG001]", "title": "⚖️ RESULT · U47 · Leg 1", "class": "leg", "unit": None,
             "leg": "Leg 1", "status": "result", "conductor": 7, "lines": [5, 9], "lineCount": 9, "characters": 900}]
    small = research.prepare_research(tool_run(tmp_path / "small", route="gathered"),
                                      tool_bundle(consolidations=FINALS, legs=legs), tools=TOOLS)
    brief = small["prompt"]
    for phrase in ("Route: gathered; your job: select", "Dan's question leads this selection", "and do the same outside "
                   "work", "FINALs first", "The consolidators' records: 2 FINALs, 1 current PREFIX",
                   "Leg Results (secondary, but watched)", "your selection should render to about 440,000 characters "
                   "(about 200,000 tokens", "your selection and your outside material together have about"):
        assert phrase in brief, phrase
    assert "writer" not in brief.lower() and "Select, never answer" not in brief
    assert small["aimTokens"] == 200_000
    # At the edge the room under C sets the aim, never below S / 2 (100K here).
    edge = research.prepare_research(tool_run(tmp_path / "edge", route="gathered"),
                                     tool_bundle(currentText="m" * int(250_000 * 2.2)), tools=TOOLS)
    assert 100_000 < edge["aimTokens"] == edge["roomTokens"] < 200_000
    floor = research.prepare_research(tool_run(tmp_path / "floor", route="gathered"),
                                      tool_bundle(currentText="m" * int(330_000 * 2.2)), tools=TOOLS)
    assert floor["aimTokens"] == 100_000 and floor["roomTokens"] < 100_000


def test_the_tool_brief_under_the_no_chinese_rule_names_only_haiku_helpers_and_no_web(tmp_path):
    brief = research.prepare_research(tool_run(tmp_path, noChinese=True, helperAgent="quick-ds41go-flash"),
                                      tool_bundle(), tools=TOOLS)["prompt"]
    assert f"Start a helper only as {research.COMPANY_HELPER_AGENT}, never DeepSeek, GLM" in brief
    assert "quick-ds41go-flash" not in brief and "No web lookups: this program is company-facing." in brief
    assert research.helper_agent_choice("quick-ds41go-flash", no_chinese=True) == "quick-haiku55-high"
    assert research.helper_agent_choice("quick-sol61-high") == "quick-sol61-high"
    assert research.helper_agent_choice(None) == research.DEFAULT_HELPER_AGENT


def test_earlier_lines_are_lifted_before_oc_pack_returned_in_order_and_an_unknown_number_is_a_gap(tmp_path):
    saved = tmp_path / "saved.txt"
    saved.write_text("Saved body.", encoding="utf-8")
    manifest = (f"note why it matters\nearlier 1\ntext First\nearlier 7\nearlier 1\nearlier 2\n"
                f"note\nearlier 3 is only words inside a note block\nend\nfile {saved}\nearlier three\n")
    assert research.lift_earlier("ap [ap:A]\nnote x\nfile /f\n") == ("ap [ap:A]\nnote x\nfile /f\n", [])
    rest, lifted = research.lift_earlier(manifest)
    assert lifted == ["1", "7", "1", "2", "three"] and "earlier 3 is only words" in rest and "why it matters" not in rest
    result = asyncio.run(research.render_manifest(manifest, wf=FakeWF(), packet_handles={},
                                                  offered=offered_thread(tmp_path)["offered"]))
    assert result["earlier"] == [1]
    assert [(row["kind"], row["locator"], row["note"]) for row in result["items"]] == [
        ("text", "First", ""), ("file", str(saved), "earlier 3 is only words inside a note block")]
    assert [gap for gap in result["gaps"] if gap["kind"] == "earlier"] == [
        {"kind": "earlier", "locator": 7, "reason": "no such earlier question"},
        {"kind": "earlier", "locator": 2, "reason": "that earlier question's answer is no longer stored"},
        {"kind": "earlier", "locator": "three", "reason": "no such earlier question"}]
    assert result["coverage"]["status"] == "complete"  # a wrong number is the hand-off's gap, not the evidence's
    only = asyncio.run(research.render_manifest("earlier 1\n", wf=FakeWF(), packet_handles={},
                                                offered=offered_thread(tmp_path)["offered"]))
    assert only["earlier"] == [1] and only["items"] == [] and only["text"] == only["outsideText"] == ""
    # The sealed boom: the line no longer breaks its manifest, and nothing else changes.
    sealed = asyncio.run(research.render_manifest(f"earlier 1\nfile {saved}\n"))
    assert "packet" not in sealed["items"][0] and sealed["outsideText"] == "" and "Saved body." in sealed["text"]
    assert sealed["gaps"] == [{"kind": "earlier", "locator": 1, "reason": "no such earlier question"}]


def identity_case(tmp_path, *, direct):
    wf = ToolWF({"[ap:OUT001]": "[name: not editable] [ap:OUT001] Outside record\n\nOutside body.",
                 "[ap:TWIN01]": "[name: not editable] [ap:TWIN01] Packet report\n\nA twin's body under the packet's title.",
                 "[ap:PKT001]": "[name: not editable] [ap:PKT001] Packet report\n\nPacket body.",
                 "11111111": "[name: not editable] [ap:PKT001] Packet report\n\nPacket body by its short handle.",
                 "aaaaaaaa": "30 | Leg Result line"},
                {"[ap:OUT001]": OUT_UUID, "[ap:TWIN01]": TWIN_UUID, "11111111": PKT_UUID, "aaaaaaaa": WIN_UUID})
    inside = json.dumps({"node_handle": "aaaaaaaa", "start_line": 30, "end_line": 60})
    beyond = json.dumps({"node_handle": "aaaaaaaa", "start_line": 1, "end_line": 21})
    packet_file = tmp_path / "deterministic-packet.txt"
    packet_file.write_text("The whole packet.", encoding="utf-8")
    manifest = (f"ap [ap:PKT001]\nap [ap:OUT001]\nap 11111111\nrender node read {inside}\nrender node read {beyond}\n"
                f"ap [ap:TWIN01]\nfile {packet_file}\n")
    result = asyncio.run(research.render_manifest(manifest, wf=wf, packet_handles=research.packet_records(tool_bundle()),
                                                  direct=direct, packet_files=[str(packet_file)]))
    return wf, result


def test_packet_records_and_outside_material_are_told_apart_by_node_identity_never_by_title(tmp_path):
    wf, gathered = identity_case(tmp_path, direct=False)
    assert [row["packet"] for row in gathered["items"]] == [True, False, True, True, False, False, True]
    assert all(row["status"] == "rendered" for row in gathered["items"])
    assert "Packet body." in gathered["text"] and "Packet body by its short handle." in gathered["text"]
    assert "Outside body." in gathered["outsideText"] and "A twin's body" in gathered["outsideText"]
    assert "Outside body." not in gathered["text"] and "Packet body." not in gathered["outsideText"]
    assert gathered["outsideText"].index("Outside body.") < gathered["outsideText"].index("A twin's body")
    assert research.handoff_texts(gathered) == (gathered["text"], gathered["outsideText"])
    assert gathered["coverage"]["characters"] == len(gathered["text"]) + len(gathered["outsideText"])
    # The direct route: a packet record is already in the answering agent's material: never read, left out, a gap.
    wf, direct = identity_case(tmp_path, direct=True)
    assert [row["status"] for row in direct["items"]] == ["omitted", "rendered", "omitted", "omitted", "rendered",
                                                           "rendered", "omitted"]
    assert direct["text"] == "" and "Outside body." in direct["outsideText"] and "Packet body" not in direct["outsideText"]
    assert [gap["locator"] for gap in direct["gaps"] if gap["reason"] == "already in the packet"] == [
        "[ap:PKT001]", "11111111", direct["items"][3]["locator"], str(tmp_path / "deterministic-packet.txt")]
    reads = [params.get("node_handle") for family, verb, params in wf.calls if verb == "read"]
    assert "[ap:PKT001]" not in reads and "11111111" not in reads and "[ap:OUT001]" in reads
    assert direct["coverage"]["status"] == "complete" and direct["coverage"]["selectedItems"] == 3


def test_the_tool_gatherer_starts_with_its_attachment_and_target_and_renders_by_identity(tmp_path, monkeypatch):
    wf = ToolWF(uuids={"[ap:OUT001]": OUT_UUID})
    run = tool_run(tmp_path, thread=offered_thread(tmp_path))
    launches, _, _ = fake_native(monkeypatch, wf, "ap [ap:PKT001]\nap [ap:OUT001]\nearlier 1\n")
    events = []
    result = asyncio.run(research.gather_research(run, tool_bundle(), wf=wf, target=0.6,
                                                  progress=lambda **kw: events.append(kw)))
    prepared = research.prepare_research(tool_run(tmp_path / "again", thread=offered_thread(tmp_path)), tool_bundle(),
                                         tools=TOOLS)
    assert launches[0]["agent"] == research.DEFAULT_RESEARCH_AGENT == "quick-grok47sub-xhigh"
    assert launches[0]["target"] == 0.6 and launches[0]["attachment"].startswith(wf.prompt.rstrip("\n") + "\n\n# The frame")
    assert launches[0]["attachment"].replace(str(tmp_path / "again"), str(tmp_path)) == prepared["attachment"].replace(
        str(tmp_path / "again"), str(tmp_path))
    assert wf.prompt.startswith("You are a QUICK WORKER gathering for the boom's tool mode") and "# The frame" not in wf.prompt
    inputs = next(event["gathererInputs"] for event in events if "gathererInputs" in event)
    assert "attachment" not in inputs and "prompt" not in inputs and inputs["job"] == "outside"
    assert result["earlier"] == [1] and "Actual source body." in result["outsideText"] and result["text"] == ""
    assert result["gatheringAction"] == "outside" and result["items"][0]["status"] == "omitted"
    assert "**Save usable evidence early.**" in wf.prompt and "In your dossier, name important sources" in wf.prompt
    assert "researchIncomplete" not in result["investigator"]


@pytest.mark.parametrize("script", [((4, "attention"),), (("gone", "gone"),)], ids=["attention", "gone"])
def test_an_attention_or_gone_tool_gatherer_with_usable_evidence_keeps_its_research(tmp_path, monkeypatch, script):
    wf = tool_wf()
    seats = FakeSeats(monkeypatch, wf, script=script, manifests=["ap [ap:OUT001]\n"],
                      error_text="the answering turn was interrupted")
    result = asyncio.run(research.gather_research(tool_run(tmp_path), tool_bundle(), wf=wf))
    assert "Actual source body." in result["outsideText"]
    assert result["investigator"]["researchIncomplete"] is True
    assert "; Research incomplete" in research.investigator_line(result["investigator"])
    if script[0][1] == "attention":  # recorded diagnosis; a backend's gone carries no words
        assert "the answering turn was interrupted" in research.investigator_line(result["investigator"])
    assert len(seats.launches) == 1 and seats.resumes == []  # used, labelled, never retried


@pytest.mark.parametrize("manifest,expected", [
    (None, "No such file"),
    (" \n", "could not be parsed"),
    ("not-a-command xyz\n", "could not be parsed"),
    ("text \n", "without usable evidence"),
    ("file /nonexistent/boom-research-dossier.md\n", "without usable evidence"),
])
def test_a_cutoff_without_usable_tool_research_still_fails(tmp_path, monkeypatch, manifest, expected):
    wf = ToolWF()
    seats = FakeSeats(monkeypatch, wf, script=((4, "attention"),), manifests=[manifest],
                      error_text="context window exceeded")
    with pytest.raises(research.ResearchError, match="no usable deliverable and no next open rung") as failed:
        asyncio.run(research.gather_research(tool_run(tmp_path, choices=("quick-grok47sub-xhigh",)), tool_bundle(),
                                             wf=wf))
    row = failed.value.details["seats"]["gatherer"][0]
    assert expected in str(failed.value) or expected in str(row)
    assert "researchIncomplete" not in failed.value.details.get("investigator", {})
    assert len(seats.launches) == 1 and seats.resumes == []  # attention is never nudged, and no rung remained


def measure_case(tmp_path, *, manifest, ceiling=375_000, route="direct", packet=True):
    import oc_view_cache
    root, scratch = tmp_path / "root", tmp_path / "scratch"
    scratch.mkdir(parents=True)
    program = "01234567-89ab-cdef-0123-456789abcdef"
    cache = oc_view_cache.Cache(program, root=root)
    cache.save_entry("k1", {"hint": "Earlier one?", "account": {"text": "Earlier answer one, whole.", "at": 1},
                            "configuration": {"policy": "x"}})
    thread = offered_thread(scratch)
    if packet:
        (scratch / "research-input.json").write_text(json.dumps({"packet": tool_bundle()}), encoding="utf-8")
    (scratch / "dossier.md").write_text("### Summary by the gatherer · unit 3\nCovers: [ap:OUT001]\nIt changed.",
                                        encoding="utf-8")
    (scratch / "research-manifest.txt").write_text(manifest.replace("DOSSIER", str(scratch / "dossier.md")),
                                                   encoding="utf-8")
    cache.save_run("run-1", {"scratch": str(scratch), "tools": {**TOOLS, "ceiling": ceiling}, "route": route,
                             "hint": "Why did unit 3 change?", "row": {"card": None, "state": None}, "thread": thread,
                             "manifestPath": str(scratch / "research-manifest.txt"), "title": "Fixture"})
    return root, cache


def test_measure_prints_the_hand_off_the_first_message_against_c_the_room_and_the_gaps(tmp_path):
    import oc_view_run
    from oc_view_cache import opus_tokens
    from oc_view_summary import GATHERED_HEAD, build_prompt
    root, cache = measure_case(tmp_path, manifest="file DOSSIER\nearlier 1\nap [ap:PKT001]\nearlier 9\n")
    code, lines = asyncio.run(oc_view_run.measure("run-1", root=root, wf=ToolWF(), now=5))
    assert code == 0, lines
    assert lines[0].startswith("Hand-off: ") and ("(1 from outside the packet, 0 from the packet, 1 left out as already "
                                                  "in the packet; earlier 1)") in lines[0]
    run = cache.load_run("run-1")
    rendered = asyncio.run(research.render_handoff(run, (tmp_path / "scratch" / "research-manifest.txt").read_text(),
                                                   tool_bundle(), wf=ToolWF()))
    material = oc_view_run.tool_material(cache, run, tool_bundle(), rendered)
    assert material["chosen"] == ["k1"] and "Earlier answer one, whole." in material["thread"]
    prompt = build_prompt(material["bundle"], hint=run["hint"], now=5, thread=material["thread"],
                          gathered=material["gathered"])
    assert GATHERED_HEAD in prompt and "It changed." in prompt.split(GATHERED_HEAD)[1]
    assert lines[1] == f"First message: about {opus_tokens(prompt):,} of 375,000 tokens (C, this size's ceiling; " \
                       f"{len(prompt):,} characters)."
    assert lines[2].startswith(f"Room left: about {375_000 - opus_tokens(prompt):,} tokens")
    assert lines[3].startswith("Answering brief and clauses: about ") and lines[3].endswith(
        " tokens, not counted against the ceiling.")  # Conductor -001's ruling: informational, never against C
    assert lines[4:] == ["Gap: ap [ap:PKT001]: already in the packet", "Gap: earlier 9: no such earlier question"]


def test_measure_exits_1_over_the_ceiling_and_2_when_the_run_packet_or_manifest_is_missing(tmp_path, monkeypatch, capsys):
    import oc_seal
    import oc_view_run
    root, _ = measure_case(tmp_path / "over", manifest="file DOSSIER\n", ceiling=100)
    code, lines = asyncio.run(oc_view_run.measure("run-1", root=root, wf=ToolWF()))
    assert code == 1 and lines[2] == "Room left: none." and lines[-1].startswith("Over by about ")
    assert lines[-1].endswith("trim or summarize your hand-off, then measure again.")
    assert asyncio.run(oc_view_run.measure("no-such-run", root=root))[0] == 2
    root, _ = measure_case(tmp_path / "nopacket", manifest="file DOSSIER\n", packet=False)
    code, lines = asyncio.run(oc_view_run.measure("run-1", root=root))
    assert code == 2 and "packet is not on disk" in lines[0]
    root, _ = measure_case(tmp_path / "empty", manifest=" \n")
    assert asyncio.run(oc_view_run.measure("run-1", root=root))[0] == 2
    root, _ = measure_case(tmp_path / "bad", manifest="an-invented-item [ap:X]\n")
    code, lines = asyncio.run(oc_view_run.measure("run-1", root=root))
    assert code == 2 and "could not be parsed" in lines[0]
    # The command itself (oc.sh view_run --measure RUN): the fit on stdout, a refusal on stderr; no daemon needed here.
    monkeypatch.setattr(oc_seal, "SealClient", lambda: (_ for _ in ()).throw(OSError("no daemon in tests")))
    root, _ = measure_case(tmp_path / "cli", manifest="file DOSSIER\n")
    assert oc_view_run.main(["--measure", "run-1", "--root", str(root)]) == 0
    out = capsys.readouterr()
    assert out.out.startswith("Hand-off: ") and "Gaps: none." in out.out and out.err == ""
    assert oc_view_run.main(["--measure", "absent", "--root", str(root)]) == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err.startswith("❌ No boom run absent")
    with pytest.raises(SystemExit):
        oc_view_run.main(["--root", str(root)])  # the owner's route still needs --program and --run


SEALED_BRIEF_DIGESTS = {  # retaken by the boom input changes (the table of contents' conventions, the symbol line, the
    # first message's sentence, the FINAL and leg lists moved into the table), then by its Leg 2 (the conventions name
    # the walk-back: DECISION and FINAL/PREFIX lines fold last, the oldest first) and Leg 3 (the walk-back never
    # touches the current overlays either): the sealed boom's brief stays byte for byte
    "plain": "47438f03b362650e54a40f9a71f295dedaece216ce074fe6346129790abb9d2d",
    "question": "0bdb2cca93d283bb34f474b0a3edf87d688d19ae92e7ef1c32c4e5c1aec4b179",
    "finals": "cb00bc52b95cd9dcd69eb64c9d7221d2fd9d1492b9664aa9c93326258407d9b7",
    "delta": "eb2f258e6f1e1ce4d310076815f4068e78b706110d56e43e6acf1d6f463ac499",
    "nochinese": "c4d382a21ee1f2e8a255e188ab6eb9496c801542229041968017abcc5e5cc3f7",
}


@pytest.mark.parametrize("name,run_changes,bundle_changes,base", [
    ("plain", {}, {}, None), ("question", {"hint": "Q?", "kind": "full"}, {}, None),
    ("finals", {"hint": None}, {"consolidations": FINALS}, None),
    ("delta", {"kind": "delta"}, {"consolidations": FINALS, "changes": changes_bundle()}, {"account": {"text": "Base."}}),
    ("nochinese", {"noChinese": True, "hint": "Why?"}, {}, None)])
def test_the_sealed_boom_s_brief_is_byte_identical_without_tools(tmp_path, name, run_changes, bundle_changes, base):
    result = research.prepare_research(run_record(tmp_path, **run_changes), source_bundle(**bundle_changes), base=base)
    launcher = str(research.stable_entry("scripts/oc.sh", origin=research.__file__))
    text = result["prompt"].replace(launcher, "LAUNCHER").replace(str(tmp_path), "SCRATCH")
    assert hashlib.sha256(text.encode()).hexdigest() == SEALED_BRIEF_DIGESTS[name]
    # Its first message carries the frame, then the table of contents (the brief stays its socket's note); no tool job.
    assert result["attachment"].startswith(research.frame_part("", tools=False) + "\n\n# The packet's table of contents")
    assert "job" not in result


def test_the_tool_trim_turn_covers_the_whole_hand_off_in_tool_words_and_re_renders_by_identity(tmp_path, monkeypatch):
    """Piece 9: the owner's one trim turn in tool mode (the ceiling's step 1) covers the packet selection and the
    outside material together, never says Select or the writer, asks for a new measure, and renders the rewritten
    manifest through render_handoff with the packet the owner froze; the sealed turn keeps its exact words."""
    manifest = tmp_path / "research-manifest.txt"
    manifest.write_text(f"ap [ap:PKT001]\nfile {tmp_path / 'dossier.md'}\n", encoding="utf-8")
    packet = tool_bundle()
    (tmp_path / "research-input.json").write_text(json.dumps({"packet": packet}), encoding="utf-8")
    seated = dict(sessionId="ses_gatherer", gathererSocket="[ap:GATHER]", manifestPath=str(manifest))
    resumed, waited, handed, plain = [], [], [], []
    monkeypatch.setattr(research.seat, "cmd_resume", lambda args: resumed.append(args) or 0)
    monkeypatch.setattr(research.seat, "wait_any", lambda sid, seconds: waited.append(sid) or 0)
    monkeypatch.setattr(research, "turn_end", lambda sid: TurnEnd(phase="done"))

    async def handoff(run, text, frozen, *, wf=None):
        handed.append((text, frozen))
        return {"text": "PACKET PART", "outsideText": "OUTSIDE PART", "items": [], "earlier": [], "gaps": []}

    async def rendered(text, **kw):
        plain.append(text)
        return {"text": "SEALED PART", "items": []}
    monkeypatch.setattr(research, "render_handoff", handoff)
    monkeypatch.setattr(research, "render_manifest", rendered)
    wf = ToolWF()
    before = {"text": "P" * 5_000, "outsideText": "O" * 3_000, "items": [
        {"order": 1, "kind": "ap", "locator": "[ap:PKT001]", "status": "rendered", "characters": 5_000, "packet": True},
        {"order": 2, "kind": "file", "locator": "/x/dossier.md", "status": "rendered", "characters": 3_000, "packet": False},
        {"order": 3, "kind": "ap", "locator": "[ap:OLD001]", "status": "omitted", "characters": 0, "packet": True}]}
    result = asyncio.run(research.trim_research(tool_run(tmp_path, route="gathered", **seated), before,
                                                target_characters=6_000, wf=wf))
    content = wf.prompt
    assert content.startswith("Trim your boom hand-off: the same task, the same manifest file and the same dossier.")
    assert "rendered 8,000 characters (your packet selection and your outside material together)" in content
    assert "at most 6,000 characters" in content and "Gather, never answer." in content
    assert "view_run --measure research-test-run" in content and "answering agent's frame" in content
    assert "Select, never answer" not in content and "writer" not in content
    assert "[ap:PKT001] · 5,000 characters · from the packet" in content
    assert "/x/dossier.md · 3,000 characters · outside the packet" in content and "[ap:OLD001]" not in content
    assert len(resumed) == 1 and resumed[0].socket == "[ap:GATHER]" and waited == ["ses_gatherer"]
    assert handed == [(manifest.read_text(encoding="utf-8"), packet)] and plain == []
    assert result == {"text": "PACKET PART", "outsideText": "OUTSIDE PART", "items": [], "earlier": [], "gaps": [],
                      "trimmed": True}
    sealed = ToolWF()
    asyncio.run(research.trim_research(run_record(tmp_path, **seated), {"text": "S" * 1_000, "items": [
        {"order": 1, "kind": "ap", "locator": "[ap:X]", "status": "rendered", "characters": 1_000}]},
        target_characters=500, wf=sealed))
    assert sealed.prompt == "\n\n".join([
        "Trim your boom selection: the same task and the same manifest file.",
        f"Your manifest {manifest} rendered 1,000 characters, which with the writer's frame is over its ceiling. "
        "Rewrite that manifest so it renders to at most 500 characters: drop or window the least necessary items and "
        "keep the most important evidence. Select, never answer.",
        "Rendered sizes, in manifest order:\n- 1: ap [ap:X] · 1,000 characters",
        "Then put a one-line receipt under ## Result in this socket."])
    assert len(handed) == 1 and len(plain) == 1


# ------------------------------------------------ the boom input changes: the table, the references, the inline packet


def toc_bundle():
    from test_oc_view_story import CARD, toc_program
    rows, interface = toc_program()
    bundle = S.select_sources(rows, interface, card=CARD)
    decision = next(item for item in bundle["items"] if item["class"] == "decision")
    bundle["references"] = {"text": "### References: what the program's configuration and its DECISIONs name\n\n"
                                    f'- DECISION {decision["handle"]} "x" → [ap:OUT002]\n', "decisions": [decision["id"]]}
    return bundle, decision


def test_the_standing_gatherer_gets_the_references_then_the_table_of_exactly_the_packet_file(tmp_path):
    from oc_view_summary import build_prompt
    from test_oc_view_story import CARD, NOW
    bundle, decision = toc_bundle()
    prepared = research.prepare_research(run_record(tmp_path), bundle)
    packet_file = Path(prepared["packetPath"]).read_text(encoding="utf-8")
    expect = S.packet_toc(bundle, text=packet_file, path=prepared["packetPath"], toc_path=prepared["tocPath"],
                          listed=[decision["id"]])
    assert prepared["tocPath"] == str(Path(prepared["packetPath"]).with_name("packet-toc.md"))
    assert Path(prepared["tocPath"]).read_text(encoding="utf-8") == expect["text"]
    attachment = prepared["attachment"]
    assert attachment.startswith(research.frame_part(bundle["orientation"], tools=False) + "\n\n# The references\n")
    assert attachment.index("# The references\n") < attachment.index("# The packet's table of contents")
    assert attachment.endswith(expect["inline"]) and f"DECISION+ {decision['handle']} " in attachment
    assert S.TOC_CONVENTIONS in prepared["prompt"] and research.SYMBOL_LINE in prepared["prompt"]
    assert "then the references block (every Anchor Point, Dock, slice group" in prepared["prompt"]
    # The standing writer's input never holds either list, nor the table: byte for byte as without them.
    plain = {key: value for key, value in bundle.items() if key != "references"}
    assert build_prompt(bundle, card=CARD, now=NOW) == build_prompt(plain, card=CARD, now=NOW)
    assert "### References:" not in build_prompt(bundle, card=CARD, now=NOW)


def test_the_outside_gatherer_gets_a_small_packet_inline_byte_for_byte_and_the_select_job_never(tmp_path, monkeypatch):
    bundle, _ = toc_bundle()
    outside = research.prepare_research(tool_run(tmp_path / "outside"), bundle, tools={**TOOLS, "job": "outside"})
    packet_file = Path(outside["packetPath"]).read_text(encoding="utf-8")
    attachment = outside["attachment"]
    head = f"# The packet\nThe deterministic packet, whole: the same bytes as {outside['packetPath']}.\n\n"
    assert outside["packetInline"] and head + packet_file.strip("\n") + "\n\n" in attachment
    order = [attachment.index(marker) for marker in ("# The frame\n", "# The packet's table of contents", head,
                                                     "# Dan's question (JSON string)")]
    assert order == sorted(order) and Path(outside["tocPath"]).is_file()
    assert "The whole packet is also inline in your first message, under `# The packet`" in outside["prompt"]
    assert S.TOC_CONVENTIONS in outside["prompt"] and research.SYMBOL_LINE in outside["prompt"]
    select = research.prepare_research(tool_run(tmp_path / "select", route="gathered"), bundle,
                                       tools={**TOOLS, "route": "gathered", "job": "select"})
    assert not select["packetInline"] and "# The packet\n" not in select["attachment"]
    assert "# The packet's table of contents" in select["attachment"]
    monkeypatch.setattr(research, "INLINE_PACKET_CHARACTERS", len(packet_file) - 1)
    large = research.prepare_research(tool_run(tmp_path / "large"), bundle, tools={**TOOLS, "job": "outside"})
    assert not large["packetInline"] and "# The packet\n" not in large["attachment"]


MODES = pytest.mark.parametrize("tools", [False, True], ids=["standing", "tool"])

BOOM_LADDERS = {  # the seat ladders page's boom shape, as data: a first open rung and one fallback per role
    "boom_gatherers": {"preferred": ["quick-grok47sub-xhigh"], "acceptable": ["quick-glm54sub-max"],
                       "company_facing": {"preferred": ["quick-grok47sub-xhigh"],
                                          "acceptable": ["quick-haiku55-xhigh"]}},
    "boom_answerers": {"preferred": ["quick-opus55-xhigh"]},
    "helpers": {"preferred": ["quick-ds41go-flash", "quick-ds41ollama-flash"], "acceptable": ["quick-ds41-flash"]},
}


def mode_inputs(tools, tmp_path, *, sockets=None):
    """(the run, its bundle, the fake connection) in the mode under test, with one deterministic ladder on the run."""
    if tools:
        return tool_run(tmp_path), tool_bundle(), ToolWF(sockets=sockets, uuids={"[ap:OUT001]": OUT_UUID})
    return run_record(tmp_path), source_bundle(), FakeWF(sockets=sockets)


def capture_parent(wf, socket):
    return wf.captures[wf.minted.index(socket)]["parent_handle"]


# ---------------------------------------------------------------- the seat lifecycle's four rows (the table)


@MODES
def test_a_done_turn_with_a_usable_deliverable_is_used(tmp_path, monkeypatch, tools):
    run, bundle, wf = mode_inputs(tools, tmp_path)
    seats = FakeSeats(monkeypatch, wf, script=((2, "running"), (0, "done")),
                      manifests=[usable_manifest(tools, tmp_path)])
    result = asyncio.run(research.gather_research(run, bundle, wf=wf))
    assert len(seats.launches) == 1 and seats.resumes == []
    assert result["sessionId"] == "ses_SEAT_1" and result["gathererSocket"] == "[ap:GATHER]"
    assert result["investigator"]["end"] == {"phase": "done", "category": None}
    assert "researchIncomplete" not in result["investigator"]


@pytest.mark.parametrize("script,phase", [(((4, "attention"),), "attention"), ((("gone", "gone"),), "gone")],
                         ids=["attention", "gone"])
@MODES
def test_an_attention_or_gone_turn_with_a_usable_deliverable_is_used_labelled_incomplete(tmp_path, monkeypatch, tools,
                                                                                       script, phase):
    run, bundle, wf = mode_inputs(tools, tmp_path)
    seats = FakeSeats(monkeypatch, wf, script=script, manifests=[usable_manifest(tools, tmp_path)],
                      error_text="a brand-new provider refusal sentence: quota refills at noon")
    result = asyncio.run(research.gather_research(run, bundle, wf=wf))
    assert len(seats.launches) == 1 and seats.resumes == []  # usable work is never retried
    assert result["investigator"]["researchIncomplete"] is True
    assert result["investigator"]["end"]["phase"] == phase
    assert "; Research incomplete" in research.investigator_line(result["investigator"])
    if phase == "attention":
        assert "a brand-new provider refusal sentence" in research.investigator_line(result["investigator"])
        assert any("a brand-new provider refusal sentence" in reason
                   for reason in result["investigator"]["reasons"])  # recorded, not acted on


@MODES
def test_a_done_turn_with_an_unusable_deliverable_nudges_the_same_seat_once(tmp_path, monkeypatch, tools):
    run, bundle, wf = mode_inputs(tools, tmp_path, sockets=["[ap:SEAT]", "[ap:NUDGE]"])

    def on_resume(index, path, _wf):
        path.write_text(usable_manifest(tools, tmp_path), encoding="utf-8")

    seats = FakeSeats(monkeypatch, wf, script=((0, "done"), (0, "done")), manifests=[None], on_resume=on_resume)
    result = asyncio.run(research.gather_research(run, bundle, wf=wf))
    assert len(seats.launches) == 1  # the same seat, never a second one
    assert [args.sid for args in seats.resumes] == ["ses_SEAT_1"]
    assert seats.resumes[0].force is True and seats.resumes[0].socket == "[ap:NUDGE]"
    assert seats.waits == [("ses_SEAT_1", 540)] * 2
    assert capture_parent(wf, "[ap:NUDGE]") == "[ap:SEAT]"
    deliverable = run["seats"]["gatherer"][0]["deliverable"]
    assert deliverable in wf.captures[1]["content"] and "Write it now" in wf.captures[1]["content"]
    assert result["sessionId"] == "ses_SEAT_1"
    assert result["investigator"]["end"]["phase"] == "done"


@pytest.mark.parametrize("first_script,first_end,nudged", [
    (((0, "done"), (0, "done")), "done", True),
    (((4, "attention"),), "attention", False),
    ((("gone", "gone"),), "gone", False),
], ids=["done-after-nudge", "attention", "gone"])
@MODES
def test_a_failed_seat_falls_back_once_to_its_own_socket_and_manifest_then_the_run_fails(tmp_path, monkeypatch, tools,
                                                                                        first_script, first_end, nudged):
    run, bundle, wf = mode_inputs(tools, tmp_path, sockets=["[ap:FIRST]", "[ap:SECOND]"])
    script = first_script + ((4, "attention"),)  # the fallback seat also ends with nothing usable
    seats = FakeSeats(monkeypatch, wf, script=script, manifests=[None, None],
                      error_text="never seen before: the provider declines at noon")
    with pytest.raises(research.ResearchError, match="no usable deliverable and no next open rung") as failed:
        asyncio.run(research.gather_research(run, bundle, wf=wf))
    assert [launch["agent"] for launch in seats.launches] == ["quick-grok47sub-xhigh", "quick-glm54sub-max"]
    assert len(seats.resumes) == (1 if nudged else 0)  # a failed clean turn nudges once; attention/gone never does
    assert [socket for socket in wf.minted if socket in ("[ap:FIRST]", "[ap:SECOND]")] == ["[ap:FIRST]", "[ap:SECOND]"]
    assert seats.manifest_paths[0] != seats.manifest_paths[1]
    assert seats.manifest_paths[1].name == "research-manifest-2.txt"  # its own hand-off, never the first's
    assert capture_parent(wf, "[ap:SECOND]") == "[ap:FIRST]"  # a child of the failed seat's socket
    assert "quick-grok47sub-xhigh ended" in str(failed.value) and "quick-glm54sub-max ended" in str(failed.value)
    assert f"'phase': '{first_end}'" in str(failed.value)
    assert "'phase': 'attention'" in str(failed.value)


def test_a_manifest_that_parses_but_renders_no_usable_item_is_never_success(tmp_path, monkeypatch):
    wf = FakeWF()
    seats = FakeSeats(monkeypatch, wf, script=((0, "done"), (0, "done")), manifests=["text \n"])
    with pytest.raises(research.ResearchError, match="no usable deliverable") as failed:
        asyncio.run(research.gather_research(run_record(tmp_path, choices=("quick-grok47sub-xhigh",)), source_bundle(),
                                             wf=wf))
    assert "The manifest renders without usable evidence." in str(failed.value)
    assert len(seats.resumes) == 1  # the one nudge on the same seat; still nothing usable, so it fails


def test_a_claimed_seat_is_adopted_on_restart_without_a_second_start(tmp_path, monkeypatch):
    wf = FakeWF()
    run = run_record(tmp_path)
    prepared = research.prepare_research({**run, "gathererAttempt": 0}, source_bundle())
    Path(prepared["manifestPath"]).write_text(usable_manifest(False, tmp_path), encoding="utf-8")
    run["seats"] = {"gatherer": [{
        "rung": 0, **research.research_launch("quick-grok47sub-xhigh"), "session": None, "socket": "[ap:CLAIMED]",
        "startedAt": 1.0, "end": None, "deliverable": prepared["manifestPath"], "nudged": False, "reasons": [],
        "inputs": {key: value for key, value in prepared.items() if key not in ("prompt", "attachment")}}]}
    seats = FakeSeats(monkeypatch, wf, script=((0, "done"),), adopt=lambda row: "ses_ADOPTED")
    monkeypatch.setattr(research.seat, "start_quick",
                        lambda **kw: pytest.fail("a claimed seat is adopted, never started again"))
    result = asyncio.run(research.gather_research(run, source_bundle(), wf=wf))
    assert seats.adopted == ["[ap:CLAIMED]"] and seats.launches == [] and wf.captures == []
    assert result["sessionId"] == "ses_ADOPTED" and result["gathererSocket"] == "[ap:CLAIMED]"
    assert seats.waits == [("ses_ADOPTED", 540)]


# ---------------------------------------------------------------- choosing the seats once, up front


def test_seat_choices_begin_at_the_first_open_rung_in_ladder_order():
    assert research.seat_choices("gatherer", reading=({}, BOOM_LADDERS)) == [
        "quick-grok47sub-xhigh", "quick-glm54sub-max"]
    assert research.seat_choices("gatherer", reading=({"grok": "wall"}, BOOM_LADDERS)) == ["quick-glm54sub-max"]
    with pytest.raises(research.ResearchError, match="No open rung"):
        research.seat_choices("gatherer", reading=({"grok": "wall", "glm": "wall"}, BOOM_LADDERS))


def test_seat_choices_continue_after_an_explicit_agent_at_the_first_remaining_rung():
    assert research.seat_choices("gatherer", "quick-sol61-high", reading=({}, BOOM_LADDERS)) == [
        "quick-sol61-high", "quick-grok47sub-xhigh"]


def test_an_explicit_agent_that_reads_wall_starts_as_asked_with_a_warning(capsys):
    seats = research.seat_choices("gatherer", "quick-grok47sub-xhigh", reading=({"grok": "wall"}, BOOM_LADDERS))
    assert seats[0] == "quick-grok47sub-xhigh"
    assert "reads wall; starting as asked" in capsys.readouterr().err


def test_prepare_seats_reads_the_posture_once_and_freezes_each_choice_on_the_run(monkeypatch):
    monkeypatch.setattr(research.posture, "disabled", lambda: False)
    monkeypatch.setattr(research.posture, "read_bands", lambda: ({"grok": "wall"}, "12:00 UTC", None))
    monkeypatch.setattr(research.posture, "read_ladders", lambda: (BOOM_LADDERS, research.posture.LADDERS_PAGE))
    run, events = {}, []
    asyncio.run(research.prepare_seats(run, ["gatherer"], progress=lambda **kw: events.append(kw)))
    assert run["seatChoices"] == {"gatherer": ["quick-glm54sub-max"]}  # the walled rung is skipped
    assert events[-1]["seatPosture"] == {"bands": {"grok": "wall"}, "at": "12:00 UTC", "warning": None,
                                         "ladders": research.posture.LADDERS_PAGE}


def test_a_run_with_fixed_seat_choices_never_reads_live_posture(monkeypatch):
    run, events = {"seatChoices": {"gatherer": ["quick-grok47sub-xhigh"]}}, []
    monkeypatch.setattr(research.posture, "read_bands", lambda: pytest.fail("a fixed choice must not read posture"))
    monkeypatch.setattr(research.posture, "read_ladders", lambda: pytest.fail("a fixed choice must not read ladders"))
    asyncio.run(research.prepare_seats(run, ["gatherer"], progress=lambda **kw: events.append(kw)))
    assert events == []
    assert run["seatChoices"] == {"gatherer": ["quick-grok47sub-xhigh"]}


def test_neon_gatherer_runs_under_no_chinese_rule(tmp_path, monkeypatch):
    wf = FakeWF()
    run = run_record(tmp_path, target="[ap:SWSMP1]", noChinese=True, choices=("quick-neon-xhigh",))
    seats = FakeSeats(monkeypatch, wf, script=((0, "done"),), manifests=[usable_manifest(False, tmp_path)])
    result = asyncio.run(research.gather_research(run, source_bundle(), wf=wf))
    assert [launch["agent"] for launch in seats.launches] == ["quick-neon-xhigh"]
    assert result["investigator"]["agent"] == "quick-neon-xhigh"


def test_exit_unknown_from_collection_on_done_turn_settles_without_rearm_spin(tmp_path, monkeypatch):
    """EXIT_UNKNOWN from collection on an already-done turn settles from the typed phase."""
    wf = FakeWF()
    run = run_record(tmp_path, choices=("quick-grok47sub-xhigh",))
    seats = FakeSeats(monkeypatch, wf, script=((5, "done"),), manifests=[usable_manifest(False, tmp_path)])
    result = asyncio.run(research.gather_research(run, source_bundle(), wf=wf))
    assert len(seats.waits) == 1
    assert result["investigator"]["end"] == {"phase": "done", "category": None}
    assert run["seats"]["gatherer"][0]["observed"]["waitExit"] == 5


def test_backend_without_resume_capability_skips_nudge_socket_and_moves_to_next_rung(tmp_path, monkeypatch):
    wf = FakeWF(sockets=["[ap:FIRST]", "[ap:SECOND]", "[ap:UNEXPECTED]"])
    run = run_record(tmp_path, choices=("quick-sol61-high", "quick-grok47sub-xhigh"))
    seats = FakeSeats(monkeypatch, wf, script=((0, "done"), (0, "done")),
                      manifests=[None, usable_manifest(False, tmp_path)])
    # Keep the capability contract without launching a now-forbidden Neon boom seat.
    monkeypatch.setitem(research.seat.BACKEND_CAPABILITIES, "opencode", {"resume": False})
    result = asyncio.run(research.gather_research(run, source_bundle(), wf=wf))
    assert seats.resumes == []
    assert [c["name"] for c in wf.captures] == [c["name"] for c in wf.captures if "finish the deliverable" not in c["name"]]
    assert len(wf.captures) == 2
    first = run["seats"]["gatherer"][0]
    assert first["resumeCapability"] == {"backend": "opencode", "supported": False}
    assert "nudgeSocket" not in first and first["failed"] is True
    assert result["investigator"]["agent"] == "quick-grok47sub-xhigh"


def test_trim_research_skips_trim_socket_when_backend_lacks_resume_capability(tmp_path, monkeypatch):
    manifest = tmp_path / "research-manifest.txt"
    manifest.write_text("ap [ap:PKT001]\n", encoding="utf-8")
    seated = dict(sessionId="agy-11111111-2222-3333-4444-555555555555",
                  gathererSocket="[ap:GATHER]", manifestPath=str(manifest))
    monkeypatch.setitem(research.seat.BACKEND_CAPABILITIES, "antigravity", {"resume": False})
    resumed = []
    monkeypatch.setattr(research.seat, "cmd_resume", lambda args: resumed.append(args) or 0)
    wf = FakeWF()
    run = run_record(tmp_path, **seated)
    with pytest.raises(research.ResearchError, match="does not support follow-up turns; the owner drops oldest-first"):
        asyncio.run(research.trim_research(run, {"text": "S" * 1_000, "items": []}, target_characters=500, wf=wf))
    assert wf.captures == [] and resumed == []
    assert run["seats"]["gatherer"][-1]["trim"]["resumeCapability"] == {"backend": "antigravity", "supported": False}


def test_pagination_prefers_structured_metadata_and_json_over_text_banner():
    assert research._pagination("PAGINATION ACTIVE\nhas_more: true",
                                {"pagination": {"has_more": False, "pages": [0, 1]}}) == {
        "has_more": False, "pages": [0, 1]}
    assert research._pagination(json.dumps({"pagination": {"has_more": True, "next_offset": 50}})) == {
        "has_more": True, "next_offset": 50}
    assert research._pagination("plain grep\nhas_more: true", None)["has_more"] is True
