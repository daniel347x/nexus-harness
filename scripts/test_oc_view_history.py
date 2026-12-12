"""The boom's history (contract [ap:NO3P6I] §1.1–1.6, B1): slim records, the backfill and the sweep, who asked, the answer
nodes, --asked and --answer, --keep-under, --standalone ignored, the packet's exclusion and the older-question lines.
Offline: owned temporary roots and fake Workflowy clients only."""
import asyncio
import copy
import json
import os
from pathlib import Path

import pytest

import oc_view as V
import oc_view_cache as C
import oc_view_run as R
import oc_view_story as T
import oc_view_summary as S
from test_oc_view_run import (ANSWERER, HANDLE, PROGRAM, QUESTION, TOOL_CONFIG, ToolBuild, cache, handoff_render, row,  # noqa: F401
                              seed, tool_observe, tool_packet, tools_env, window)
from test_oc_view_story import MetadataWF, node, program as story_program, uid

ANSWER = "THE ANSWER: unit 3 changed approach because of X.\n\nThe code does Y now."


class NodeWF:
    """Captures answer nodes and serves their exact notes to node.read's output_file, as the daemon does."""

    def __init__(self, *, fail_capture=False, alter=None):
        self.notes, self.names, self.parents, self.calls = {}, {}, {}, []
        self.fail_capture, self.alter = fail_capture, alter

    async def call(self, family, verb, params, **kw):
        self.calls.append((family, verb, copy.deepcopy(params)))
        if verb == "point.capture" and str(params.get("name") or "").startswith(C.ANSWER_TITLE):
            assert params["record_kind"] == "qa" and params["ap_id"] == "auto"
            if self.fail_capture:
                raise RuntimeError("Fixture capture refused")
            handle = f"[ap:ANS{len(self.notes) + 1:03d}]"
            self.notes[handle], self.names[handle] = params["content"], params["name"]
            self.parents[handle] = params["parent_handle"]
            return json.dumps({"success": True, "detail": {"ap_id": handle}})
        if verb == "point.capture":
            assert params["record_kind"] == "log" and params["ap_id"] == "auto"
            return json.dumps({"success": True, "detail": {"ap_id": "[ap:MARKER]"}})
        if (family, verb) == ("node", "read") and params.get("output_file"):
            note = self.notes[params["node_handle"]]
            Path(params["output_file"]).write_bytes((self.alter(note) if self.alter else note).encode("utf-8"))
            return json.dumps({"success": True, "output_file": params["output_file"]})
        return json.dumps({"success": True})


def keeper_for(wf):
    """observe's and --answer's keeper on a fake client: keep_answer itself, synchronously."""
    return lambda cache, record, parents: asyncio.run(R.keep_answer(cache, record, parents, wf=wf))


def slim(cache, run_id, question, answer=ANSWER, *, at=9000, key=None, kind="manager", **extra):
    record = C.question_record(record=run_id, program=PROGRAM, key=key or C.account_key(PROGRAM, question, tools=True),
                               question=question, answer=answer, asked_at=at - 600, answered_at=at,
                               asker={"kind": kind, "session": "cc-ffcb1f15-c03c-4377", "runtime": "claude"})
    cache.save_question({**record, **extra})
    # Answer opens now resolve SQLite metadata rather than scanning permanent history files.
    from engine.prog.boom import Boom
    from engine.store import Store
    with Store.open() as store:
        if Boom.read_run(store, run_id) is None:
            boom = Boom(store)
            boom.claim_run(program_uuid=PROGRAM, program=HANDLE, account_key="history-" + run_id,
                           is_standing=False, run_id=run_id, record_id=run_id, mode="tools", kind="full",
                           hint=question, config_model="tools", config_effort="tools", config_policy=C.POLICY,
                           now=at - 1)
            boom.finish_no_generation(run_id, now=at)
    return cache.load_question(run_id)


def stored_question(cache, question, *, at, run_id, **extra):
    """A stored question entry as an earlier boom left it (no slim record)."""
    key = C.account_key(PROGRAM, question, tools=True)
    cache.save_entry(key, {"program": PROGRAM, "mode": "tools", "hint": question, "configuration": TOOL_CONFIG,
                           "account": {"status": "ready", "text": f"ANSWER TO {question}", "at": at, "runId": run_id},
                           "lastUseAt": at, **extra})
    return key


def run_owner(cache, run, build, wf):
    return asyncio.run(R.owner(cache, run["runId"], wf=wf, gather=build.gather, researcher=build.research,
                               answerer=build.answer, sources=build.sources, writer=build.writer,
                               quota=lambda: (None, "Fixture quota"), clock=lambda: 11000))


# ----------------------------------------------------------------------------- 1.4 · the permanent slim record

def test_every_answer_gets_its_own_slim_record_and_a_refresh_never_loses_the_earlier_one(tools_env, monkeypatch):
    """An answer, once given, is never lost (E2 saw --refresh replace the base entry and lose the old answer): each
    run's record is its own file, and the seven-day sweep takes the heavy entry, never the records."""
    import oc_managers
    cache = tools_env.cache
    seed(cache)  # the standing account
    monkeypatch.setattr(oc_managers, "caller_identity",
                        lambda env, runtime=None: {"kind": "session", "fork": True, "program": None})
    run = tool_observe(cache)["update"]
    R._save_run(cache, run, callerSession="cc-fork-0001", callerRuntime="claude")
    wf = NodeWF()
    first = run_owner(cache, run, ToolBuild(tool_packet(), handoff_render(), answer_text=ANSWER), wf)
    assert first["state"] == "ready", first.get("error")
    record = cache.load_question(run["runId"])
    assert record == {"v": 1, "runId": run["runId"], "program": PROGRAM, "key": run["key"], "question": QUESTION,
                      "answer": ANSWER, "askedAt": 10000, "answeredAt": 11000,
                      "asker": {"kind": "fork", "session": "cc-fork-0001", "runtime": "claude", "program": None,
                                "own": False},
                      "nodes": [{"parent": "[ap:ANSWR1]", "ap": "[ap:ANS001]"}], "size": len(ANSWER), "partial": False}
    entry = cache.load_entry(run["key"])
    assert entry["record"] == run["runId"] and entry["asker"] == record["asker"]
    # --refresh replaces the heavy entry under the same key; the earlier answer keeps its own record.
    second = tool_observe(cache, refresh=True, now=12000)["update"]
    assert second["runId"] != run["runId"] and second["key"] == run["key"]
    build = ToolBuild(tool_packet(), handoff_render(), answer_text="THE NEWER ANSWER.")
    original = build.answer

    async def later(*args, **kwargs):
        return {**await original(*args, **kwargs), "at": 12500}
    build.answer = later
    assert run_owner(cache, second, build, wf)["state"] == "ready"
    assert cache.load_entry(run["key"])["account"]["text"] == "THE NEWER ANSWER."
    assert [row["answer"] for row in cache.questions()] == ["THE NEWER ANSWER.", ANSWER]
    assert [row["runId"] for row in cache.questions(limit=1)] == [second["runId"]]
    assert [row["runId"] for row in cache.questions(since=12000)] == [second["runId"]]
    # The seven-day sweep takes the idle entries, never the history.
    idle = 12500 + C.IDLE_SECONDS + 1
    counts = C.cache_sweep(cache.directory.parent, cache.scratch, now=idle, force=True)
    assert counts["accounts"] >= 1 and cache.load_entry(run["key"]) is None
    assert [row["runId"] for row in cache.questions()] == [second["runId"], run["runId"]]


def test_a_second_publication_cycle_of_one_run_writes_its_own_record():
    run = {"runId": "a" * 32, "priorCycles": []}
    assert R._record_id(run) == "a" * 32
    assert R._record_id({**run, "priorCycles": [{"finishedAt": 1}]}) == "a" * 32 + "-2"


def test_the_backfill_writes_one_record_per_stored_question_once_and_never_replaces_one(cache):
    seed(cache)  # the standing account is not a question
    dans = stored_question(cache, "Dan's earlier question", at=9000, run_id="run00001")
    stored_question(cache, "The author's question", at=9100, run_id="run00002", promptAuthor=True)
    stored_question(cache, "A failed question", at=9200, run_id="run00003")
    failed_key = C.account_key(PROGRAM, "A failed question", tools=True)
    cache.save_entry(failed_key, {**cache.load_entry(failed_key), "account": {"status": "failed", "text": ""}})
    cache.save_run("run00001", {"state": "ready", "startedAt": 8800, "callerSession": "cc-manager-01",
                                "callerRuntime": "claude"})
    kept = slim(cache, "run00009", "Already recorded", at=9300)
    assert cache.backfill_questions() == 2
    rows = {row["runId"]: row for row in cache.questions()}
    assert set(rows) == {"run00001", "run00002", "run00009"}
    assert rows["run00001"]["asker"] == {"kind": "manager", "session": "cc-manager-01", "runtime": "claude",
                                         "program": None, "own": False}
    assert rows["run00001"]["askedAt"] == 8800 and rows["run00001"]["key"] == dans
    assert rows["run00002"]["asker"]["kind"] == "prompt_author" and rows["run00002"]["askedAt"] is None
    assert rows["run00009"] == kept and (cache.directory / C.QUESTIONS / C.BACKFILL_MARK).is_file()
    assert cache.backfill_questions() == 0  # once


def test_the_sweep_writes_a_record_before_an_entry_goes_and_keeps_an_entry_it_cannot_record(tmp_path):
    root, scratch = tmp_path / "v2", tmp_path / "scratch"
    old = 1_000.0
    now = old + C.IDLE_SECONDS + 100
    caches = []
    for name in ("11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"):
        cache = C.Cache(name, root, scratch)
        cache.save_entry(C.account_key(name, None), {"program": name, "hint": None, "mode": "summary",
                                                     "account": {"status": "ready", "text": "Standing.", "at": old + 50},
                                                     "lastUseAt": old})
        key = C.account_key(name, "An old question", tools=True)
        cache.save_entry(key, {"program": name, "hint": "An old question", "mode": "tools",
                               "account": {"status": "ready", "text": "The old answer.", "at": old, "runId": "oldrun01"},
                               "lastUseAt": old})
        caches.append((cache, key))
    (caches[1][0].directory / C.QUESTIONS).write_text("not a folder", encoding="utf-8")  # its record cannot be written
    counts = C.cache_sweep(root, scratch, now=now, force=True)
    (first, first_key), (second, second_key) = caches
    assert counts["questions"] == 1 and first.load_entry(first_key) is None
    assert first.load_question("oldrun01")["answer"] == "The old answer."
    assert second.load_entry(second_key) is not None  # never lost: kept until its record can be written
    C.cache_sweep(root, scratch, now=now + C.IDLE_SECONDS, force=True)
    assert first.load_question("oldrun01") is not None and (first.directory / C.QUESTIONS).is_dir()


# ----------------------------------------------------------------------------- 1.5 · the asker

@pytest.mark.parametrize("who, run, expected", [
    (None, {}, ("unknown", False)),
    ({"kind": "manager"}, {"callerSession": "cc-m"}, ("manager", False)),
    ({"kind": "session", "fork": True}, {"callerSession": "cc-f"}, ("fork", False)),
    ({"kind": "lead seat", "program": "[ap:PROGRM]"}, {"callerSession": "cc-l"}, ("lead_seat", True)),
    ({"kind": "worker", "program": "[ap:OTHER1]"}, {"callerSession": "ses_w"}, ("worker", False)),
    ({"kind": "worker", "program": "[ap:PROGRM]"}, {"callerSession": "cc-a", "promptAuthor": True}, ("prompt_author", True)),
    ({"kind": "conductor", "program": "[ap:PROGRM]"}, {"callerSession": "cc-c"}, ("conductor", True)),
    ({"kind": "inbox"}, {"callerSession": "cc-i"}, ("inbox", False)),
    (RuntimeError("unreadable"), {"callerSession": "cc-x"}, ("session", False)),
])
def test_who_asked_comes_from_caller_identity_on_the_receipt(cache, who, run, expected):
    seen = []

    def identify(env, runtime=None):
        seen.append((env, runtime))
        if isinstance(who, Exception):
            raise who
        return who
    asker = R.asker_of(cache, {"target": HANDLE, "program": PROGRAM, "callerRuntime": "claude", **run},
                       identify=identify)
    assert (asker["kind"], asker["own"]) == expected and asker["session"] == run.get("callerSession")
    if run.get("callerSession"):
        assert seen == [({"CC_CONTEXT_EXECUTION_ID": run["callerSession"]}, "claude")]
    else:
        assert seen == []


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


def test_the_owner_writes_under_every_keep_under_target_and_a_late_joiner_s_too(tools_env):
    cache = tools_env.cache
    run = tool_observe(cache, keep_under=["[ap:AUTHR1]"])["update"]
    assert run["keepUnder"] == ["[ap:AUTHR1]"]
    joined = tool_observe(cache, keep_under=["[ap:FORK01]", "[ap:AUTHR1]"],
                          start=lambda *a: pytest.fail("a joiner starts nothing"))
    assert joined["update"]["runId"] == run["runId"]
    assert cache.load_run(run["runId"])["keepUnder"] == ["[ap:AUTHR1]", "[ap:FORK01]"]
    assert [row["line"] for row in joined["kept"]] == [
        f"🧾 Answer under {parent}: written when run {run['runId']} publishes it." for parent in ("[ap:FORK01]", "[ap:AUTHR1]")]
    wf = NodeWF()
    assert run_owner(cache, cache.load_run(run["runId"]), ToolBuild(tool_packet(), answer_text=ANSWER), wf)["state"] == "ready"
    assert sorted(wf.parents.values()) == ["[ap:AUTHR1]", "[ap:FORK01]"]  # never the 🧰 Boom answer socket then
    receipt = cache.load_run(run["runId"])
    assert [row["ok"] for row in receipt["answerNodes"]] == [True, True] and "warning" not in receipt
    # A caller that joined after the nodes were written and before `ready`: the owner's last pass writes only its node.
    R._save_run(cache, receipt, keepUnder=[*receipt["keepUnder"], "[ap:LATE01]"])
    rows = asyncio.run(R._answer_nodes(cache, cache.load_run(run["runId"]) | {"scratch": str(cache.scratch / "x")},
                                       wf, only_new=True))
    assert [row["parent"] for row in rows] == ["[ap:LATE01]"] and len(wf.notes) == 3


def test_a_failed_node_write_warns_and_never_fails_the_answer(tools_env):
    cache = tools_env.cache
    run = tool_observe(cache)["update"]
    result = run_owner(cache, run, ToolBuild(tool_packet(), answer_text=ANSWER), NodeWF(fail_capture=True))
    assert result["state"] == "ready" and cache.load_entry(run["key"])["account"]["text"] == ANSWER
    assert "was not written (Fixture capture refused)" in result["warning"]
    assert cache.load_question(run["runId"])["nodes"] == []


def test_keep_under_on_a_stored_answer_writes_its_node_at_once_and_prints_the_line(tools_env, tmp_path):
    cache = tools_env.cache
    key, _ = seed_tool_answer(cache)
    wf = NodeWF()
    shown = tool_observe(cache, now=11001, keep_under=["[ap:SOCKT1]"], keeper=keeper_for(wf),
                         start=lambda *a: pytest.fail("a stored answer starts no build"))
    assert [row["line"] for row in shown["kept"]] == ["🧾 Answer [ap:ANS001] under [ap:SOCKT1]"]
    record = cache.load_question("storedrun1")  # written from the entry first (it predates the history)
    assert record["nodes"] == [{"parent": "[ap:SOCKT1]", "ap": "[ap:ANS001]"}]
    assert "   🧾 Answer [ap:ANS001] under [ap:SOCKT1]" in S.summary_lines(shown)
    assert S.summary_wire(shown)["kept"][0]["ap"] == "[ap:ANS001]"
    # The same again: verified, not duplicated.
    tool_observe(cache, now=11002, keep_under=["[ap:SOCKT1]"], keeper=keeper_for(wf))
    assert len(wf.notes) == 1


def seed_tool_answer(cache, text="THE STORED TOOL ANSWER."):
    key = C.account_key(PROGRAM, QUESTION, tools=True)
    entry = {"program": PROGRAM, "mode": "tools", "hint": QUESTION, "configuration": TOOL_CONFIG,
             "account": {"status": "ready", "text": text, "at": 9000, "runId": "storedrun1", "answerer": ANSWERER},
             "cut": {"nodes": {}}, "deltaCount": 0, "lastFullAt": 9000, "cardPurpose": R._purpose(row().card)}
    cache.save_entry(key, entry)
    return key, entry


# ----------------------------------------------------------------------------- 1.1 · --asked and --answer

def test_asked_lists_the_records_newest_first_and_json_leaves_the_answers_out(cache, capsys):
    cache.save_program({"handle": HANDLE, "aliases": [HANDLE]})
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
    cache.save_program({"handle": HANDLE, "aliases": [HANDLE]})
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


def test_answer_with_keep_under_writes_the_node_at_once(cache, capsys):
    cache.save_program({"handle": HANDLE, "aliases": [HANDLE]})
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

def test_older_questions_are_offered_one_line_each_and_one_attached_reaches_the_answering_agent(cache, tmp_path):
    candidate = stored_question(cache, "A recent question", at=9500, run_id="recent01")
    slim(cache, "recent01", "A recent question", at=9500, key=candidate)
    for n in range(45):  # beyond the cap; their cache entries are long gone
        slim(cache, f"old{n:05d}", f"Old question {n}?", answer=f"OLD ANSWER {n}", at=1000 + n)
    slim(cache, "oldagain", "Old question 44?", answer="AN OLDER COPY", at=900)  # one per distinct words
    slim(cache, "mywords1", QUESTION, at=950)  # never this question's own words
    run = {"runId": "r" * 32, "hint": QUESTION, "scratch": str(tmp_path / "scratch"),
           "thread": {"candidates": [candidate], "related": [], "questions": [], "tools": True, "selected": [],
                      "selectedBy": "combiner", "bypass": False, "block": None,
                      "offered": [{"n": 1, "key": candidate, "question": "A recent question", "at": 9500,
                                   "characters": 10, "path": None}]}}
    cache.save_run(run["runId"], run)
    thread = R.offer_thread(cache, run)
    older = [row for row in thread["offered"] if row.get("older")]
    assert len(older) == C.OLDER_QUESTIONS == 40
    assert [row["question"] for row in older] == [f"Old question {n}?" for n in range(5, 45)]  # newest 40, oldest first
    assert [row["n"] for row in older] == list(range(2, 42)) and older[-1]["recordId"] == "old00044"
    block = thread["block"]
    assert block.startswith(S.SAFETY_NET_HEAD) and S.OLDER_HEAD in block and block.count(S.COMBINER_BAR) == 1
    assert f"- `earlier 41` · answered " in block
    assert f" · record {cache.question_path('old00044')}" in block and "AN OLDER COPY" not in block
    assert Path(older[-1]["path"]).read_text(encoding="utf-8").rstrip().endswith("OLD ANSWER 44")
    material = R.tool_material(cache, run | {"thread": thread}, {"orientation": "", "text": ""}, {"earlier": [41]})
    assert "OLD ANSWER 44" in material["thread"] and material["chosen"] == [older[-1]["key"]]
    assert material["threadRecord"]["missing"] == []


def test_older_questions_reach_the_gatherer_even_when_nothing_newer_is_stored(cache, tmp_path):
    slim(cache, "old00001", "An old question?", answer="OLD ANSWER", at=1000, kind="prompt_author")
    run = {"runId": "s" * 32, "hint": "A new question?", "scratch": str(tmp_path / "scratch")}
    cache.save_run(run["runId"], run)
    thread = R.offer_thread(cache, run)
    assert [row["n"] for row in thread["offered"]] == [1] and thread["offered"][0]["promptAuthor"] is True
    assert thread["block"].startswith(S.OLDER_HEAD + "\n\n" + S.COMBINER_BAR)
    assert R.offer_thread(cache, {"runId": "t" * 32, "hint": "An old question?", "scratch": str(tmp_path / "s2")}) is None
