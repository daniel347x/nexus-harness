"""B3, the delta ([ap:NO3P6I] §1.8): a question asked again, or nearly again, comes back brought up to date.

The six rows (the same words within the hour; older and changed; older and unchanged; a near-repeat; a new question;
--refresh), the six triggers that make a full build replace the delta, and the delta build itself (one answering
seat, no gatherer, E2's brief [ap:10RGBW])."""
import copy
import os
from types import SimpleNamespace

import pytest

import oc_view_answer as A
import oc_view_cache as C
import oc_view_now as N
import oc_view_run as R
import oc_view_story as T
import oc_view_summary as S
from test_oc_view_run import (ANSWERER, HANDLE, PROGRAM, QUESTION, TOOLS, ToolBuild, account, cache, picks,  # noqa: F401
                              record, seed, seed_tool, tool_observe, tool_packet, tools_env)

HOUR = C.HOUR
CUT = {"nodes": {"00000001-0000-4000-8000-000000000000": {"fingerprint": "old", "incorporated": True}}}


def never(*a):
    pytest.fail("no run may start here")


def stored(cache, hint=QUESTION, *, at=1000, **kw):
    """A stored tool answer with a cut a delta can measure against."""
    kw.setdefault("cut", copy.deepcopy(CUT))
    return seed_tool(cache, hint, at=at, **kw)


def changes_bundle(changed=True, n=2, size=300):
    """The change finder's bundle as gather_program attaches it (select_sources delta=True, blocks C0001 …)."""
    items = [{**record(10 + i, size, 2000 + i), "block": f"C{i + 1:04d}", "origin": {"kind": "live"},
              "conductor": None} for i in range(n if changed else 0)]
    text = "\n\n".join(["# Program evidence · changes", "### Card Purpose\nA useful result.",
                        *(T._render(item) for item in items)])
    return {"items": items, "text": text, "changed": changed, "registry": [], "consolidations": [], "legs": []}


def delta_packet(changed=True, **kw):
    return {**tool_packet(), "changes": changes_bundle(changed, **kw)}


# ----------------------------------------------------------------------------------------------- the decisions

@pytest.mark.parametrize("base, refresh, now, kind", [
    ({"sameWords": True, "usable": True, "at": 1000}, False, 1000 + HOUR - 1, None),          # row 1
    ({"sameWords": True, "usable": True, "at": 1000}, False, 1000 + HOUR, "delta"),           # row 2 (or 3)
    ({"sameWords": True, "usable": True, "at": 1000, "checkedAt": 5000}, False, 5000 + HOUR - 1, None),  # row 3's hour
    ({"sameWords": True, "usable": True, "at": 1000, "checkedAt": 5000}, False, 5000 + HOUR, "delta"),
    ({"sameWords": False, "usable": True, "at": 9999}, False, 10000, "delta"),                # row 4, whatever its age
    (None, False, 10000, "full"),                                                             # row 5
    ({"sameWords": True, "usable": False, "recordId": "r1", "swept": True}, False, 10000, "full"),  # a swept answer
    ({"sameWords": True, "usable": True, "at": 9999}, True, 10000, "full"),                   # row 6
])
def test_question_action_decides_the_rows(base, refresh, now, kind):
    decided = C.question_action(base, refresh=refresh, now=now)
    assert decided["kind"] == kind and decided["reason"]
    if base and base.get("checkedAt") and kind is None:
        assert decided["reason"].startswith("Nothing in the program's records has changed since this answer")


def entry_with(**kw):
    base = {"account": {"status": "ready", "text": "AN ANSWER.", "at": 1000}, "cut": copy.deepcopy(CUT),
            "deltaCount": 0, "lastFullAt": 1000, "build": {"tools": {"size": "30K", "budget": 30_000}}}
    return {**base, **kw}


@pytest.mark.parametrize("base, kw, reason", [
    (entry_with(), {"refresh": True}, "Explicit refresh"),
    ({}, {}, "aged out"),
    (entry_with(account={"status": "unavailable", "text": None}), {}, "failed"),
    (entry_with(account={"status": "ready", "text": "Partial answer — Important work remains unchecked.\n\nX", "at": 1}),
     {}, "partial"),
    (entry_with(cut={"nodes": {}}), {}, "fingerprints"),
    (entry_with(deltaCount=3), {}, "Three deltas"),
    (entry_with(), {"numbers": C.tool_numbers("large")}, "wider scope"),
    (entry_with(), {"numbers": TOOLS, "changes_tokens": TOOLS["ceiling"] + 1}, "over this size's ceiling"),
])
def test_question_full_reason_names_each_trigger(base, kw, reason):
    assert reason in C.question_full_reason(base, **kw)


def test_age_alone_never_forces_a_full_build():
    """No 24-hour rule for a question: a base whose last full build is a week old still takes a delta."""
    assert C.question_full_reason(entry_with(lastFullAt=1, deltaCount=2), numbers=TOOLS, changes_tokens=10) is None
    assert C.question_action({"sameWords": True, "usable": True, "at": 1}, now=30 * 86400)["kind"] == "delta"


# ----------------------------------------------------------------------------------------------- the foreground

def test_row_1_the_same_words_within_the_hour_are_the_stored_answer(cache):
    key, _ = stored(cache, at=9000)
    shown = tool_observe(cache, now=9000 + HOUR - 1, start=never)
    assert shown["update"] is None and shown["cache"]["focusMatched"] and shown["text"].startswith("THE STORED TOOL")
    assert shown["cache"]["reason"] == "Within the hour of this answer: the stored answer."
    assert "updating" not in shown["cache"]


def test_row_2_older_starts_one_update_run_and_shows_the_stored_answer_labelled_meanwhile(cache):
    key, _ = stored(cache, at=1000)
    started = []
    shown = tool_observe(cache, now=1000 + HOUR, start=lambda *a: started.append(a) or (os.getpid(), R.process_start(os.getpid())))
    run = shown["update"]
    assert len(started) == 1 and run["kind"] == "delta" and run["key"] == key
    assert run["base"]["key"] == key and run["base"]["sameWords"] is True and run["base"]["usable"] is True
    assert shown["cache"]["focusMatched"] and shown["cache"]["updating"] is True and shown["cache"]["action"] == "pending"
    assert shown["text"].startswith("Checking whether the program's records changed since this answer (")
    assert "THE STORED TOOL ANSWER." in shown["text"]
    # Asked again while it runs: joined, never a second run; --wait waits on it although the answer is its own.
    again = tool_observe(cache, now=1000 + HOUR + 5, start=never)
    assert again["update"]["runId"] == run["runId"]
    detail = SimpleNamespace(summary={"update": {**run, "program": PROGRAM}, "mode": "tools", "cache": again["cache"]})
    assert N.pending_builds(SimpleNamespace(details={HANDLE: detail})) == [(PROGRAM, run["runId"])]


def test_row_3_nothing_changed_costs_no_model_call_and_shows_the_stored_answer_with_the_line(tools_env, monkeypatch):
    cache = tools_env.cache
    key, entry = stored(cache, at=1000)
    kept = []

    async def nodes(cache, run, wf, *, only_new=False, record=None):
        kept.append((list(run.get("keepUnder") or []), record))
    monkeypatch.setattr(R, "_answer_nodes", nodes)
    run = tool_observe(cache, now=1000 + HOUR, keep_under=["[ap:KEEPIT]"])["update"]
    build = ToolBuild(delta_packet(changed=False))
    result = build.owner(cache, run)
    assert result["state"] == "ready" and result["noGeneration"] is True and result["unchanged"] is True
    assert build.prompts == [] and build.gatherers == [] and len(build.gathers) == 1  # one scry, no model, no gatherer
    assert build.gathers[0]["changes_cut"] == CUT and build.gathers[0]["earlier_records"] is True
    assert kept == [(["[ap:KEEPIT]"], C.record_id(key, entry))]  # the stored answer is kept under the asker's target
    assert cache.load_entry(key)["account"]["text"] == "THE STORED TOOL ANSWER."  # nothing published over it
    assert cache.load_entry(key)["checked"]["runId"] == run["runId"]
    # Seen afterwards (the --wait's second look): the stored answer and the line, and no second check in its hour.
    shown = tool_observe(cache, now=11000, start=never)
    assert shown["update"] is None or shown["update"]["runId"] == run["runId"]
    first = shown["text"].split("\n\n", 1)[0]
    assert first.startswith("Nothing in the program's records has changed since this answer (") and first.endswith(").")
    assert shown["cache"]["checkedAt"] == 11000 and "updating" not in shown["cache"]
    assert (tool_observe(cache, now=11000 + HOUR - 1, start=never)["update"] or {}).get("runId") == run["runId"]
    assert tool_observe(cache, now=11000 + HOUR)["update"]["kind"] == "delta"  # past the check's hour: checked again


def test_row_4_a_near_repeat_is_a_delta_on_the_selector_s_base_and_shows_its_answer_meanwhile(tools_env):
    cache = tools_env.cache
    base_key, _ = stored(cache, "Where does the refine check stand?", at=9000, text="THE BASE ANSWER.")
    shown = tool_observe(cache, "Where does the refine check stand now, briefly?", now=9100,
                         combiner=lambda *a, **k: picks(base=base_key))
    run = shown["update"]
    assert run["kind"] == "delta" and run["base"]["key"] == base_key and run["base"]["sameWords"] is False
    assert run["key"] != base_key and base_key in run["thread"]["selected"]  # B2's key: the base joins it
    assert not shown["cache"]["focusMatched"] and shown["text"].startswith(
        "Showing the stored answer to an earlier question this one nearly repeats (answered ")
    assert "THE BASE ANSWER." in shown["text"]
    build = ToolBuild(delta_packet())
    result = build.owner(cache, run)
    assert result["state"] == "ready" and result["kind"] == "delta", result.get("error")
    prompt = build.prompts[0]
    assert "This is the answer last given to an earlier question this one nearly repeats" in prompt
    assert "THE BASE ANSWER." in prompt and prompt.rstrip().endswith('"Where does the refine check stand now, briefly?"')
    brief = A.prepare_answer({**build.answer_runs[0], "scratch": result.get("scratch") or str(cache.scratch / "x")},
                             prompt, clauses=[])["brief"]
    assert "the boom answered a question this one nearly repeats before" in brief
    assert "brought up to date and turned to this question's aim" in brief


def test_row_5_a_new_question_is_a_full_build(cache):
    run = tool_observe(cache, "A question never asked?")["update"]
    assert run["kind"] == "focus" and "base" not in run


# ----------------------------------------------------------------------------------------------- the delta build

def test_row_2_the_delta_is_one_seat_without_a_gatherer_and_publishes_as_its_own_run(tools_env):
    cache = tools_env.cache
    key, entry = stored(cache, at=1000, deltaCount=1, lastFullAt=500)
    old_record = C.record_id(key, entry)
    run = tool_observe(cache, now=1000 + HOUR)["update"]
    build = ToolBuild(delta_packet())
    result = build.owner(cache, run)
    assert result["state"] == "ready" and result["kind"] == "delta" and result["route"] == "delta", result.get("error")
    assert build.gatherers == [] and build.indexes == [] and len(build.gathers) == 1  # no gatherer, no index
    prompt = build.prompts[0]
    order = [prompt.index(part) for part in (
        "## The earlier answer, verbatim (run ", "THE STORED TOOL ANSWER.",
        "## What changed since the earlier answer: the table of contents of ", "C0001",
        "## What changed since the earlier answer, whole", "RECORD 10 ", "Why did unit 3 change its approach")]
    assert order == sorted(order)  # the earlier answer, its table, the small changes inline, the question last
    assert "This is the answer these same words were last given." in prompt
    assert "Orientation · the frame, inline" not in prompt
    delta = build.answer_runs[0]["delta"]
    assert delta["baseKey"] == key and delta["sameWords"] is True and delta["inline"] is True
    assert delta["changesBlocks"] == 2 and delta["changesPath"].endswith("changes.md")
    assert delta["packetPath"].endswith("deterministic-packet.txt")
    entry = cache.load_entry(key)
    assert entry["account"]["text"] == build.answer_text and entry["build"]["kind"] == "delta"
    assert entry["deltaCount"] == 2 and entry["lastFullAt"] == 500  # counted on its base; the last full build kept
    assert entry["build"]["base"]["key"] == key and entry["build"]["base"]["at"] == 1000
    assert entry["build"]["delta"]["changesBlocks"] == 2 and "investigator" not in entry
    # No answer is ever lost: the base's record stays, the delta has its own.
    assert cache.load_question(old_record)["answer"] == "THE STORED TOOL ANSWER."
    assert cache.load_question(run["runId"])["answer"] == build.answer_text
    lines = S.summary_lines(tool_observe(cache, now=11001, start=never))
    assert any(line.startswith("   ↻ A delta: the answer of ") and "from 2 records new or revised since it" in line
               for line in lines)


def test_the_delta_brief_is_e2_s_tested_brief_with_its_added_line(tools_env):
    cache = tools_env.cache
    stored(cache, at=1000)
    run = tool_observe(cache, now=1000 + HOUR)["update"]
    build = ToolBuild(delta_packet())
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    brief = A.prepare_answer({**build.answer_runs[0], "scratch": str(cache.scratch / "brief")}, build.prompts[0],
                             clauses=[])["brief"]
    for piece in ("with tools, **as an update**: the boom answered these same words before, and the program's records "
                  "have changed since.",
                  "For each thing the earlier answer says, ask whether a change touches it: the code it quoted, the state "
                  "it reported (running, uncommitted, not on `main`), the decisions it left to Dan.",
                  "Where the earlier answer ran or tested something and a change touches it, run it again on today's code.",
                  "the earlier answer brought up to date, not the earlier answer followed by an update.",
                  "Where a change contradicts the earlier answer, the change wins",
                  "Label any claim of the earlier answer you carry over without re-checking",
                  "End with `## What changed since the earlier answer (",
                  "The Q&As in the changes file and those the earlier answer cites were already asked"):
        assert piece in brief, piece
    assert "The gatherer's Q&As" not in brief and "**Never** write in Workflowy" in brief


@pytest.mark.parametrize("seed_kw, packet_kw, why", [
    ({"deltaCount": 3}, {}, "Three deltas in a row"),
    ({"text": "Partial answer — Important work remains unchecked.\n\nTHE STORED TOOL ANSWER."}, {}, "partial"),
    ({"cut": {"nodes": {}}}, {}, "fingerprints"),
    ({}, {"n": 3, "size": 45_000}, "over this size's ceiling"),
])
def test_a_trigger_makes_a_full_build_with_the_old_answer_attached_as_related(tools_env, seed_kw, packet_kw, why):
    cache = tools_env.cache
    key, entry = stored(cache, at=1000, **seed_kw)
    run = tool_observe(cache, now=1000 + HOUR)["update"]
    assert run["kind"] == "delta"
    build = ToolBuild(delta_packet(**packet_kw))
    result = build.owner(cache, run)
    assert result["state"] == "ready" and result["kind"] == "full", result.get("error")
    assert why in result["reason"]
    assert len(build.gathers) <= 1 and len(build.gatherers) == 1  # one scry at most; the full build's gatherer
    prompt = build.prompts[0]
    assert S.THREAD_HEAD.splitlines()[0] in prompt and "THE STORED TOOL ANSWER." in prompt  # attached as related
    saved = cache.load_entry(key)
    assert saved["build"]["kind"] == "full" and saved["deltaCount"] == 0
    assert saved["build"]["base"] == {"key": key, "at": 1000, "record": C.record_id(key, entry), "attached": "related"}
    assert key not in saved["thread"]["related"]  # the old answer is the build's base, not one of its thread's picks


def test_refresh_is_a_full_build_with_the_stored_answer_attached(tools_env):
    cache = tools_env.cache
    key, _ = stored(cache, at=9000)
    run = tool_observe(cache, now=9001, refresh=True)["update"]
    assert run["kind"] == "full" and run["refresh"] is True and run["base"]["key"] == key
    build = ToolBuild(tool_packet())
    result = build.owner(cache, run)
    assert result["state"] == "ready" and result["kind"] == "full", result.get("error")
    assert build.gathers[0]["changes_cut"] is None and "THE STORED TOOL ANSWER." in build.prompts[0]


def test_a_swept_answer_to_the_same_words_is_attached_to_the_full_build_from_its_record(tools_env):
    cache = tools_env.cache
    key, entry = stored(cache, at=1000)
    record = cache.ensure_question(key)
    import shutil
    shutil.rmtree(cache.account_path(key).parent)  # the heavy entry aged out; the slim record stays
    run = tool_observe(cache, now=100_000)["update"]
    assert run["kind"] == "focus" and run["base"]["swept"] is True and run["base"]["recordId"] == record["runId"]
    build = ToolBuild(tool_packet())
    result = build.owner(cache, run)
    assert result["state"] == "ready", result.get("error")
    assert "THE STORED TOOL ANSWER." in build.prompts[0]


def test_the_same_words_under_another_thread_s_key_are_the_stored_answer_only_when_its_picks_still_hold(tools_env):
    """The selector now also attaches an answer that came later: the same words are still the same question, and its
    stored answer (whose picks are all still picked) is the base; a bare follow-up in another thread is not."""
    cache = tools_env.cache
    old_key, _ = stored(cache, at=1000, thread={"selected": [], "related": []})
    later, _ = seed(cache, hint="A later question?", at=5000)
    shown = tool_observe(cache, now=1000 + HOUR - 1, combiner=lambda *a, **k: picks(later), start=never)
    assert shown["update"] is None and shown["text"].startswith("THE STORED TOOL ANSWER.")
    assert shown["cache"]["focusMatched"]
    run = tool_observe(cache, now=1000 + HOUR, combiner=lambda *a, **k: picks(later))["update"]
    assert run["kind"] == "delta" and run["base"]["key"] == old_key and run["key"] != old_key
    other_key, _ = stored(cache, "Tell me more about that.", at=1000, thread={"selected": ["another-thread"]})
    assert "base" not in tool_observe(cache, "Tell me more about that.", now=100_000,
                                      combiner=lambda *a, **k: picks(later))["update"]


@pytest.mark.parametrize("claimed", [False, True])
def test_an_owner_restarted_mid_answer_collects_the_same_delta_seat_without_a_second_scry(tools_env, claimed):
    cache = tools_env.cache
    key, _ = stored(cache, at=1000)
    run = tool_observe(cache, now=1000 + HOUR)["update"]
    first = ToolBuild(delta_packet())

    async def dies(run, prompt, *, wf=None, progress=None):
        first.prompts.append(prompt)
        if claimed:
            await progress(seats={"answerer": [{"socket": "[ap:ANSWR1]", "session": None, "startedAt": 10}]})
        else:
            await progress(answerSocket="[ap:ANSWR1]", answerSessionId="cc-answer")
        raise RuntimeError("Fixture: the owner stopped while the seat answered")
    first.answer = dies
    assert first.owner(cache, run)["state"] == "failed"
    R._save_run(cache, run, state="summarizing", error=None, finishedAt=None)  # the owner died, the receipt did not
    second = ToolBuild(delta_packet())
    result = second.owner(cache, run, quota=never)
    assert result["state"] == "ready" and result["resumeAnswer"] is True, result.get("error")
    assert second.gathers == [] and second.prompts == first.prompts  # the same material, the same seat collected
    if claimed:
        assert second.answer_runs[0]["seats"]["answerer"][0]["socket"] == "[ap:ANSWR1]"
    else:
        assert second.answer_runs[0]["answerSessionId"] == "cc-answer"
    assert cache.load_entry(key)["build"]["kind"] == "delta"


def test_the_boom_s_own_sockets_are_never_program_records_but_their_q_and_as_stay():
    """E2's finding: a 🧰 Boom answer socket (its agent's brief) reached a delta's changes. The packet, its changes and
    the probe leave the boom's sockets out, as B1 leaves out 🧾 Answer nodes; the 💬 Q&As under one stay."""
    rows = [{"id": "root", "title": "⚡ QUICK PROGRAM · X"},
             {"id": "s1", "parent_id": "root", "title": "🧰 Boom answer · X"},
             {"id": "n1", "parent_id": "s1", "title": "🧰 Boom answer · finish the deliverable"},
            {"id": "q1", "parent_id": "s1", "title": "💬 Q&A · the Conductor's answer"},
             {"id": "s2", "parent_id": "root", "title": "🔬 Boom research · X"},
             {"id": "n2", "parent_id": "s2", "title": "🔬 Boom research · finish the deliverable"},
            {"id": "a1", "parent_id": "root", "title": "🧾 Answer · run · words"},
            {"id": "a2", "parent_id": "a1", "title": "under a kept answer"},
            {"id": "leg", "parent_id": "root", "title": "⚖️ RESULT · Leg 1"}]
    assert [row["id"] for row in T.without_answers(rows)] == ["root", "q1", "leg"]
