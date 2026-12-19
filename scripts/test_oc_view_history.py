"""The Boom's permanent history: SQLite-indexed answer reads, immutable per-run records,
who asked (Room.session I-3), answer nodes, --asked and --answer, --keep-under, the packet's
exclusion and older-question lines. Offline: owned temporary roots and fake Workflowy clients only.

Pre-D2 oc_view_run.owner / ToolBuild / tool_observe / oc_managers.caller_identity tests are retired;
live SQLite Boom execution and reclamation coverage lives in test_boom_execution.py,
test_engine_boom.py, and test_w4c_boom_cli_lifecycle.py.
"""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest

from engine.prog.boom import Boom
from engine.state import schema as state_schema
from engine.store import Store
import oc_view as V
import oc_view_cache as C
import oc_view_run as R
import oc_view_story as T
import oc_view_summary as S
from test_oc_view_story import MetadataWF, node, program as story_program, uid

PROGRAM = "12345678-1234-1234-1234-123456789abc"
HANDLE = "[ap:PROGRM]"
QUESTION = "Why did unit 3 change its approach?"
ANSWER = "THE ANSWER: unit 3 changed approach because of X.\n\nThe code does Y now."


@pytest.fixture
def cache(tmp_path):
    with Store.open(create=True) as store:
        state_schema.ensure(store)
        Boom.ensure(store)
    return C.Cache(PROGRAM, tmp_path / "cache", tmp_path / "scratch")


class NodeWF:
    """Captures answer nodes and serves their exact notes to node.read's output_file, as the daemon does."""

    def __init__(self, *, fail_capture=False, alter=None):
        self.notes, self.names, self.parents, self.calls = {}, {}, {}, []
        self.fail_capture, self.alter = fail_capture, alter

    async def call(self, family, verb, params, **kw):
        self.calls.append((family, verb, copy.deepcopy(params)))
        if verb == "point.capture" and str(params.get("name") or "").startswith(C.ANSWER_TITLE):
            assert "record_kind" not in params and params["ap_id"] == "auto"
            if self.fail_capture:
                raise RuntimeError("Fixture capture refused")
            handle = f"[ap:ANS{len(self.notes) + 1:03d}]"
            self.notes[handle], self.names[handle] = params["content"], params["name"]
            self.parents[handle] = params["parent_handle"]
            return json.dumps({"success": True, "detail": {"ap_id": handle}})
        if verb == "point.capture":
            assert "record_kind" not in params and params["ap_id"] == "auto"
            return json.dumps({"success": True, "detail": {"ap_id": "[ap:MARKER]"}})
        if (family, verb) == ("node", "read") and params.get("output_file"):
            note = self.notes[params["node_handle"]]
            Path(params["output_file"]).write_bytes((self.alter(note) if self.alter else note).encode("utf-8"))
            return json.dumps({"success": True, "output_file": params["output_file"]})
        return json.dumps({"success": True})


def keeper_for(wf):
    """--answer's keeper on a fake client: keep_answer itself, synchronously."""
    return lambda cache, record, parents, room=None: asyncio.run(R.keep_answer(cache, record, parents, wf=wf, room=room))


def register_program(handle=HANDLE, program_uuid=PROGRAM, *, aliases=None):
    with Store.open() as store:
        Boom(store).register_program(program_uuid, handle, aliases=aliases or [handle])


def slim(cache, run_id, question, answer=ANSWER, *, at=9000, key=None, kind="manager", **extra):
    record = C.question_record(record=run_id, program=PROGRAM, key=key or C.account_key(PROGRAM, question, tools=True),
                               question=question, answer=answer, asked_at=at - 600, answered_at=at,
                               asker={"kind": kind, "session": "cc-ffcb1f15-c03c-4377", "runtime": "claude"})
    cache.save_question({**record, **extra})
    witness = R.owner_witness()
    with Store.open() as store:
        boom = Boom(store)
        boom.register_program(PROGRAM, HANDLE, aliases=[HANDLE])
        if Boom.read_run(store, run_id) is None:
            boom.enqueue_run(program_uuid=PROGRAM, program=HANDLE, account_key="history-" + run_id,
                             is_standing=False, run_id=run_id, record_id=run_id, mode="tools", kind="full",
                             hint=question, config_model="tools", config_effort="tools", config_policy=C.POLICY,
                             now=at - 1)
            boom.claim_run(run_id, witness, now=at - 1)
            boom.finish_no_generation(run_id, owner_witness=witness, now=at)
    return cache.load_question(run_id)


# ----------------------------------------------------------------------------- 1.5 · the asker (Room.session I-3)

@pytest.mark.parametrize("who, run, expected", [
    (None, {}, ("not_recorded", False)),
    ({"role": "manager"}, {"callerSession": "cc-m"}, ("manager", False)),
    ({"role": "manager_fork"}, {"callerSession": "cc-f"}, ("fork", False)),
    ({"kind": "session", "fork": True}, {"callerSession": "cc-f2"}, ("fork", False)),
    ({"role": "lead_seat", "program": "[ap:PROGRM]"}, {"callerSession": "cc-l"}, ("lead_seat", True)),
    ({"role": "worker", "program": "[ap:OTHER1]"}, {"callerSession": "ses_w"}, ("worker", False)),
    ({"role": "worker", "program": "[ap:PROGRM]"}, {"callerSession": "cc-a", "promptAuthor": True}, ("prompt_author", True)),
    ({"role": "conductor", "program": "[ap:PROGRM]"}, {"callerSession": "cc-c"}, ("lead_seat", True)),
    ({"role": "inbox"}, {"callerSession": "cc-i"}, ("inbox", False)),
    ({}, {"callerSession": "cc-x"}, ("session", False)),
])
def test_who_asked_comes_from_room_session_on_the_receipt(cache, who, run, expected):
    seen = []

    def identify(session, runtime=None):
        seen.append((session, runtime))
        return who

    asker = R.asker_of(cache, {"target": HANDLE, "program": PROGRAM, "callerRuntime": "claude", **run},
                       identify=identify)
    assert (asker["kind"], asker["own"]) == expected and asker["session"] == run.get("callerSession")
    if run.get("callerSession"):
        assert seen == [(run["callerSession"], "claude")]
    else:
        assert seen == []


def test_who_asked_fails_visibly_when_identity_reader_raises(cache):
    def broken(session, runtime=None):
        raise RuntimeError("Room unreadable")

    with pytest.raises(RuntimeError, match="Room unreadable"):
        R.asker_of(cache, {"target": HANDLE, "program": PROGRAM, "callerRuntime": "claude",
                           "callerSession": "cc-x"}, identify=broken)


# ----------------------------------------------------------------------------- 1.2 · the row; 1.3 · the node's form

def test_the_asked_row_the_node_title_and_its_note_have_the_contract_s_form():
    question = "Why did unit 3 change its approach, and what does the code do now that the soak is open? " * 3
    record = C.question_record(record="0123abcd" * 4, program=PROGRAM, key="k", question=question, answer="A" * 8_400,
                               asked_at=1_790_000_000, answered_at=1_790_000_100,
                               asker={"kind": "prompt_author", "session": "cc-ffcb1f15-c03c-4377", "own": True})
    cropped = " ".join(question.split())[:100]
    assert C.asked_row(record) == (f'{"0123abcd" * 4} · 2026-09-21 14:15Z · prompt_author own · '
                                   f'"{cropped}…" · 8.4K · no node')
    record["nodes"] = [{"parent": "[ap:SOCKET]", "ap": "[ap:ANS001]"}]
    assert C.asked_row(record).endswith(" · 8.4K · [ap:ANS001]")
    title = C.answer_title(record)
    assert title == f"🧾 Answer · {'0123abcd' * 4} · Why did unit 3 change its approach, and what does the code…"
    assert len(title.rsplit(" · ", 1)[1]) <= 60
    assert C.answer_title({**record, "question": "Short one?"}).endswith(" · Short one?")
    note = C.answer_note(record, "[ap:PROGRM]")
    assert note == (f"Run {'0123abcd' * 4} · answered 2026-09-21 14:15Z · asked by prompt_author own "
                    f"cc-ffcb1f15-c03c-4377 · program [ap:PROGRM]\n\nQuestion:\n{question}\n\n---\n\n" + "A" * 8_400)
    assert C.answer_size(950) == "950" and C.answer_size(1_234_567) == "1.2M"
    assert C.since_epoch("12h", now=100_000) == 100_000 - 12 * 3600
    assert C.since_epoch("2026-09-21T14:15Z") == C.since_epoch("2026-09-21 14:15") == 1_790_000_100
    with pytest.raises(ValueError):
        C.since_epoch("last tuesday")


# ----------------------------------------------------------------------------- 1.3 · the answer node

def test_the_answer_node_is_written_once_per_parent_verified_and_recorded(cache, tmp_path):
    slim(cache, "run00001", QUESTION)
    wf = NodeWF()
    rows = asyncio.run(R.keep_answer(cache, "run00001", ["[ap:SOCKT1]", "[ap:SOCKT2]"], wf=wf, folder=tmp_path / "v"))
    assert [row["line"] for row in rows] == ["🧾 Answer [ap:ANS001] under [ap:SOCKT1]",
                                             "🧾 Answer [ap:ANS002] under [ap:SOCKT2]"]
    assert wf.notes["[ap:ANS001]"].endswith("\n\n---\n\n" + ANSWER) and wf.parents["[ap:ANS002]"] == "[ap:SOCKT2]"
    assert cache.load_question("run00001")["nodes"] == [{"parent": "[ap:SOCKT1]", "ap": "[ap:ANS001]"},
                                                        {"parent": "[ap:SOCKT2]", "ap": "[ap:ANS002]"}]
    # Again: verified, never duplicated; a node edited since is reported, never rewritten.
    again = asyncio.run(R.keep_answer(cache, "run00001", ["[ap:SOCKT1]"], wf=wf, folder=tmp_path / "v"))
    assert again[0]["line"] == "🧾 Answer [ap:ANS001] under [ap:SOCKT1]" and len(wf.notes) == 2
    wf.alter = lambda note: note + " (edited)"
    edited = asyncio.run(R.keep_answer(cache, "run00001", ["[ap:SOCKT1]"], wf=wf, folder=tmp_path / "v"))
    assert edited[0]["line"].startswith("⚠️ The answer node [ap:ANS001] under [ap:SOCKT1] no longer matches")
    assert not list((tmp_path / "v").iterdir())  # the verification reads leave nothing behind
    # A refused write is one ⚠️ line; the answer itself is untouched.
    refused = asyncio.run(R.keep_answer(cache, "run00001", ["[ap:SOCKT3]"], wf=NodeWF(fail_capture=True),
                                        folder=tmp_path / "v"))
    assert refused[0]["line"] == ("⚠️ The answer node under [ap:SOCKT3] was not written (Fixture capture refused); "
                                  "the answer itself is stored: oc.sh view --answer run00001")
    assert cache.load_question("run00001")["answer"] == ANSWER


# ----------------------------------------------------------------------------- 1.1 · --asked and --answer

def test_asked_lists_the_records_newest_first_and_json_leaves_the_answers_out(cache, capsys):
    register_program()
    for n in range(3):
        slim(cache, f"run0000{n}", f"Question {n}?", at=9000 + n)
    assert R.show_asked(HANDLE, root=cache.directory.parent) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"3 stored questions about {HANDLE}, newest first:"
    assert [line.split(" · ")[0] for line in lines[1:]] == ["run00002", "run00001", "run00000"]
    assert R.show_asked(HANDLE, root=cache.directory.parent, limit=2) == 0
    out = capsys.readouterr().out
    assert "(the newest 2)" in out and "+1 more older · --all" in out
    assert R.show_asked(HANDLE, root=cache.directory.parent, json_mode=True, since=9001) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [row["runId"] for row in rows] == ["run00002", "run00001"] and all("answer" not in row for row in rows)


def test_answer_prints_the_stored_answer_word_for_word_and_an_unknown_run_is_one_line(cache, capsys):
    register_program()
    slim(cache, "run00001", "What binds?", answer="Line one.\nLine two.")
    root = cache.directory.parent
    assert R.show_answer("run00001", root=root) == 0
    assert capsys.readouterr().out == ("Run run00001 · answered 1970-01-01 02:30Z · asked by manager "
                                       "cc-ffcb1f15-c03c-4377 · program [ap:PROGRM] · 19 characters\n\n"
                                       "Question:\nWhat binds?\n\nAnswer:\nLine one.\nLine two.\n")
    long = "\n".join(f"line {n}" for n in range(1, 501))
    slim(cache, "run00002", "Long?", answer=long)
    assert R.show_answer("run00002", root=root) == 0
    out = capsys.readouterr().out.splitlines()
    assert "line 250" in out and "line 251" not in out and "line 401" in out and "line 400" not in out
    assert any(line.startswith("… [lines 251–400 of 500 elided: the whole answer is the \"answer\" field of ")
               for line in out)
    assert R.show_answer("run00001", root=root, json_mode=True) == 0
    assert json.loads(capsys.readouterr().out)["answer"] == "Line one.\nLine two."
    assert R.show_answer("nosuchrun", root=root) == 1
    assert capsys.readouterr().out == "No stored answer for run nosuchrun: no question history holds that run id.\n"
    assert R.show_answer("../etc/passwd", root=root) == 1


def test_missing_answer_source_hint_supplies_the_required_wait_operand():
    import inspect

    # This checks the retained hint, not that Room reaches this branch for an unpublished blob.
    source = inspect.getsource(R.show_answer)
    assert "oc.sh view --wait-on {run_id} --wait 3000" in source


def test_answer_with_keep_under_writes_the_node_at_once(cache, capsys):
    register_program()
    slim(cache, "run00001", "What binds?")
    wf = NodeWF()
    assert R.show_answer("run00001", root=cache.directory.parent, keep_under=["[ap:SOCKT1]"], keeper=keeper_for(wf)) == 0
    out = capsys.readouterr().out
    assert out.rstrip().endswith("🧾 Answer [ap:ANS001] under [ap:SOCKT1]") and " · node [ap:ANS001]" in out


def test_asked_and_answer_route_without_any_build_and_standalone_is_never_refused(monkeypatch, capsys):
    import oc_view_now
    monkeypatch.setattr(oc_view_now, "run_now", lambda args: pytest.fail("a look never reaches the boom"))
    seen = []
    monkeypatch.setattr(R, "show_asked", lambda handle, **kw: seen.append(("asked", handle, kw)) or 0)
    monkeypatch.setattr(R, "show_answer", lambda run_id, **kw: seen.append(("answer", run_id, kw)) or 0)
    for argv in (["[ap:PROGRM]", "--asked", "--since", "7d", "--limit", "5", "--json", "--standalone"],
                 ["--answer", "run00001", "--keep-under", "[ap:SOCKT1]"],
                 ["[ap:PROGRM]", "--asked", "--all"]):
        with pytest.raises(SystemExit) as raised:
            V.main(argv)
        assert raised.value.code == 0
    assert seen[0][0:2] == ("asked", "[ap:PROGRM]") and seen[0][2]["limit"] == 5 and seen[0][2]["json_mode"] is True
    assert seen[1] == ("answer", "run00001", {"program": None, "keep_under": ["[ap:SOCKT1]"], "json_mode": False})
    assert seen[2][0:2] == ("asked", "[ap:PROGRM]") and seen[2][2]["limit"] == 0 and seen[2][2]["json_mode"] is False
    assert "--standalone is ignored" in capsys.readouterr().err
    for argv in (["[ap:PROGRM]", "--asked", "--hint", "Q"], ["--answer", "run00001", "--refresh"], ["--asked"],
                 ["[ap:PROGRM]", "-v", "--keep-under", "[ap:SOCKT1]"], ["--answer", "r1", "--keep-under", "not a handle"]):
        with pytest.raises(SystemExit) as raised:
            V.main(argv)
        assert raised.value.code == 2, argv
    capsys.readouterr()


# ----------------------------------------------------------------------------- 1.3 · kept out of the packet

def test_the_packet_and_the_metadata_probe_leave_answer_nodes_out():
    rows, interface = story_program(2)
    before = T.select_sources(rows, interface)
    answer = node(60, "ANS001", "🧾 Answer · 0123abcd · Why did unit 3 change?",
                  "Run 0123abcd · answered …\n\nQuestion:\nWhy?\n\n---\n\nANSWER BODY", parent=101)
    under = node(61, "ANS002", "A note someone left under it", "UNDER THE ANSWER", parent=60)
    selected = T.select_sources([*rows, answer, under], interface)
    assert "ANSWER BODY" not in selected["text"] and "UNDER THE ANSWER" not in selected["text"]
    assert {uid(60), uid(61)}.isdisjoint(item["id"] for item in selected["inventory"])
    assert selected["text"] == before["text"]
    probe = asyncio.run(T.probe_program("[ap:PROG01]", wf=MetadataWF([*rows, answer, under]),
                                        previous_cut=before["cut"], purpose_sources=before["purposeSources"]))
    assert probe["changed"] is False and {uid(60), uid(61)}.isdisjoint(item["id"] for item in probe["inventory"])


# ----------------------------------------------------------------------------- 1.6 · the older questions

def _claim_active_run(run_id: str, question: str, *, at: float = 10_000.0):
    witness = R.owner_witness()
    with Store.open() as store:
        boom = Boom(store)
        boom.register_program(PROGRAM, HANDLE, aliases=[HANDLE])
        boom.enqueue_run(program_uuid=PROGRAM, program=HANDLE, account_key=C.account_key(PROGRAM, question, tools=True),
                         is_standing=False, run_id=run_id, record_id=run_id, mode="tools", kind="full",
                         hint=question, config_model="tools", config_effort="tools", config_policy=C.POLICY,
                         now=at)
        boom.claim_run(run_id, witness, now=at)
    return witness


def _publish_recent(cache, run_id: str, question: str, *, at: float = 9500.0) -> str:
    key = C.account_key(PROGRAM, question, tools=True)
    record = C.question_record(record=run_id, program=PROGRAM, key=key, question=question,
                               answer=f"ANSWER TO {question}", asked_at=at - 600, answered_at=at,
                               asker={"kind": "manager", "session": "cc-ffcb1f15-c03c-4377", "runtime": "claude"})
    cache.save_question(record)
    body_path, body_sha = cache.write_body_blob(run_id, f"ANSWER TO {question}")
    witness = R.owner_witness()
    with Store.open() as store:
        boom = Boom(store)
        boom.register_program(PROGRAM, HANDLE, aliases=[HANDLE])
        boom.enqueue_run(program_uuid=PROGRAM, program=HANDLE, account_key=key, is_standing=False,
                         run_id=run_id, record_id=run_id, mode="tools", kind="full", hint=question,
                         config_model="tools", config_effort="tools", config_policy=C.POLICY, now=at - 1)
        boom.claim_run(run_id, witness, now=at - 1)
        boom.publish_account(run_id, owner_witness=witness, body_path=str(body_path), body_sha256=body_sha,
                             published_model="tools", published_effort="tools", published_policy=C.POLICY,
                             record_id=run_id, now=at)
    return key


def test_older_questions_are_offered_one_line_each_and_one_attached_reaches_the_answering_agent(cache, tmp_path):
    candidate = _publish_recent(cache, "recent01", "A recent question", at=9500)
    for n in range(45):  # beyond the cap; their cache entries are long gone
        slim(cache, f"old{n:05d}", f"Old question {n}?", answer=f"OLD ANSWER {n}", at=1000 + n)
    slim(cache, "oldagain", "Old question 44?", answer="AN OLDER COPY", at=900)  # one per distinct words
    slim(cache, "mywords1", QUESTION, at=950)  # never this question's own words
    run_id = "r" * 32
    witness = _claim_active_run(run_id, QUESTION)
    run = {"runId": run_id, "hint": QUESTION, "scratch": str(tmp_path / "scratch"),
           "thread": {"candidates": [candidate], "related": [], "questions": [], "tools": True, "selected": [],
                      "selectedBy": "combiner", "bypass": False, "block": None,
                      "offered": [{"n": 1, "key": candidate, "question": "A recent question", "at": 9500,
                                   "characters": 10, "path": None}]}}
    thread = R.offer_thread(cache, run, witness=witness)
    older = [row for row in thread["offered"] if row.get("older")]
    assert len(older) == C.OLDER_QUESTIONS == 40
    assert [row["question"] for row in older] == [f"Old question {n}?" for n in range(5, 45)]  # newest 40, oldest first
    assert [row["n"] for row in older] == list(range(2, 42)) and older[-1]["recordId"] == "old00044"
    block = thread["block"]
    assert block.startswith(S.SAFETY_NET_HEAD) and S.OLDER_HEAD in block and block.count(S.COMBINER_BAR) == 1
    assert "- `earlier 41` · answered " in block
    assert f" · record {cache.question_path('old00044')}" in block and "AN OLDER COPY" not in block
    assert Path(older[-1]["path"]).read_text(encoding="utf-8").rstrip().endswith("OLD ANSWER 44")
    material = R.tool_material(cache, run | {"thread": thread}, {"orientation": "", "text": ""}, {"earlier": [41]})
    assert "OLD ANSWER 44" in material["thread"] and material["chosen"] == [older[-1]["key"]]
    assert material["threadRecord"]["missing"] == []


def test_older_questions_reach_the_gatherer_even_when_nothing_newer_is_stored(cache, tmp_path):
    slim(cache, "old00001", "An old question?", answer="OLD ANSWER", at=1000, kind="prompt_author")
    w1 = _claim_active_run("s" * 32, "A new question?")
    run = {"runId": "s" * 32, "hint": "A new question?", "scratch": str(tmp_path / "scratch")}
    thread = R.offer_thread(cache, run, witness=w1)
    assert [row["n"] for row in thread["offered"]] == [1] and thread["offered"][0]["promptAuthor"] is True
    assert thread["block"].startswith(S.OLDER_HEAD + "\n\n" + S.COMBINER_BAR)
    w2 = _claim_active_run("t" * 32, "An old question?")
    assert R.offer_thread(cache, {"runId": "t" * 32, "hint": "An old question?", "scratch": str(tmp_path / "s2")},
                          witness=w2) is None
