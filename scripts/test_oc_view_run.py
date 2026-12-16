"""Retained pure-unit tests for kept oc_view_run helpers (entry flags, follow-up keys, research cut,
writer slots, claimed-answerer check, and ceiling drop rules).

Pre-D2 R.owner/R.publish_only/R.spawn_owner/R.process_start/engine.meta/oc_meta lifecycle tests are
retired; D2 Boom execution, fencing, claim, and Room.await_boom_runs coverage lives in
test_boom_execution.py, test_engine_boom.py, test_no_cli_lock_or_poll_deadlines_9b.py, and
test_u9_c1b_boom_cut1_and_decoders.py.
"""
from __future__ import annotations

import multiprocessing
import os
import time

import pytest

import oc_view_cache as C
import oc_view_run as R
import oc_view_story as T

PROGRAM = "12345678-1234-1234-1234-123456789abc"
HANDLE = "[ap:PROGRM]"
CONFIG = {"model": "claude-opus-5-5", "effort": "high", "policy": C.POLICY}


def account(at=9000, text="FOR: Useful.\n\nTHE STORY SO FAR: Built the first part.\n\nSTATUS: Checking."):
    return {"status": "ready", "text": text, "at": at, "model": CONFIG["model"], "effort": "high", "seconds": 1.0,
            "usage": {"input_tokens": 100, "output_tokens": 20}, "error": None}


def bundle(changed=True):
    return {"program": PROGRAM, "handle": HANDLE, "title": "Meaningful program",
            "text": "Whole report. Whole Ledger including Curation.",
            "items": [{"id": "one", "text": "Whole report."}], "inventory": [{"id": "one"}],
            "cut": {"nodes": {"one": {"hash": "new", "modifiedAt": 10001}}}, "purposeFingerprint": "same",
            "watermark": {"conductor": 2, "report": "[ap:REPORT]", "modifiedAt": 9999},
            "coverage": {"status": "complete", "characters": 20, "bytes": 20, "estimatedTokens": 5},
            "estimatedTokens": 5000, "fullEstimatedTokens": 100000, "gatheringAction": "supplement",
            "changed": changed, "registry": [{"number": 2, "opencode_session_id": "ses_current"}]}


def test_a_standalone_account_stays_standalone_only_while_every_ask_was():
    run = {"runId": "r", "program": PROGRAM, "kind": "full", "hint": "Q", "mode": "summary",
           "configuration": CONFIG, "standalone": True}
    assert R._entry_after(run, None, account(), {})["standalone"] is True
    assert R._entry_after(run, {"account": account(), "standalone": True}, account(), {})["standalone"] is True
    assert "standalone" not in R._entry_after(run, {"account": account()}, account(), {})  # Dan's answer stays his
    assert "standalone" not in R._entry_after({**run, "standalone": False}, {"account": account(), "standalone": True},
                                              account(), {})


def test_a_prompt_authors_answer_stays_the_authors_only_while_every_ask_was():
    run = {"runId": "r", "program": PROGRAM, "kind": "full", "hint": "Q", "mode": "tools",
           "configuration": CONFIG, "promptAuthor": True}
    assert R._entry_after(run, None, account(), {})["promptAuthor"] is True
    assert R._entry_after(run, {"account": account(), "promptAuthor": True}, account(), {})["promptAuthor"] is True
    assert "promptAuthor" not in R._entry_after(run, {"account": account()}, account(), {})  # Dan's answer stays his
    assert "promptAuthor" not in R._entry_after({**run, "humanJoined": True}, None, account(), {})
    assert "promptAuthor" not in R._entry_after({**run, "promptAuthor": False},
                                                {"account": account(), "promptAuthor": True}, account(), {})


def test_follow_up_key_gives_each_tool_shape_its_own_key():
    hint = "Who fixed it?"
    ten = [f"k{n}" for n in range(1, 11)]
    selected = {"tools": True, "related": ["k1", "k2"], "selected": ["k1", "k2"], "bypass": False,
                "offered": [{"key": key} for key in ten]}
    bypass = {**selected, "related": [], "selected": [], "bypass": True}
    picked, offered = R.follow_up_key(PROGRAM, hint, selected, tools=True), R.follow_up_key(PROGRAM, hint, bypass, tools=True)
    alone = C.account_key(PROGRAM, hint, tools=True)
    assert picked == C.account_key(PROGRAM, hint, thread=["k1", "k2"], tools=True)
    assert offered == C.account_key(PROGRAM, hint, thread={"all": ten}, tools=True)
    assert R.follow_up_key(PROGRAM, hint, None, tools=True) == alone
    assert R.follow_up_key(PROGRAM, hint, {"related": [], "error": "x", "tools": True}, tools=True) == alone
    assert R.follow_up_key(PROGRAM, hint, {**selected, "related": [], "selected": []}, tools=True) == alone
    assert R.follow_up_key(PROGRAM, hint, selected) == picked  # a tool decision never yields an ordinary key
    ordinary = R.follow_up_key(PROGRAM, hint, {"candidates": ["k1"], "related": ["k1"], "questions": ["Q"]})
    plain = C.account_key(PROGRAM, hint)
    assert ordinary == C.account_key(PROGRAM, hint, thread=["k1"])
    assert R.follow_up_key(PROGRAM, hint, None) == R.follow_up_key(PROGRAM, hint, {"related": [], "error": "x"}) == plain
    assert len({plain, ordinary, alone, picked, offered}) == 5


def test_research_cut_reoffers_a_skipped_change_until_incorporated():
    packet = {"cut": {"nodes": {"kept": {"fingerprint": "a", "incorporated": True},
                                "new": {"fingerprint": "n2", "handle": "[ap:NEWREC]"}}}}
    base = {"cut": {"nodes": {"kept": {"fingerprint": "a", "incorporated": True},
                              "new": {"fingerprint": "n1", "incorporated": True}}}}
    changes = {"items": [{"id": "new"}]}
    skipped = R._research_cut(packet, {"items": []}, base, changes=changes)
    assert skipped["nodes"]["new"]["pendingChange"] and not skipped["nodes"]["new"]["incorporated"]
    assert skipped["nodes"]["kept"]["incorporated"] and "pendingChange" not in skipped["nodes"]["kept"]
    read = {"items": [{"status": "rendered", "calls": [{"family": "node", "verb": "read",
                                                        "params": {"node_handle": "[ap:NEWREC]"}}]}]}
    taken = R._research_cut(packet, read, {"cut": skipped}, changes=changes)
    assert taken["nodes"]["new"]["incorporated"] and "pendingChange" not in taken["nodes"]["new"]


def test_research_cut_does_not_claim_unrendered_sources_were_incorporated():
    sources = bundle()
    sources["cut"]["nodes"]["one"].update(incorporated=True, handle="[ap:ONEONE]")
    cut = R._research_cut(sources, {"items": []}, {})
    assert not cut["nodes"]["one"]["incorporated"] and cut["nodes"]["one"]["deliberatelyOmitted"]
    selected = {"items": [{"status": "rendered", "calls": [{"family": "node", "verb": "read",
                                                            "params": {"node_handle": "[ap:ONEONE]"}}]}]}
    assert R._research_cut(sources, selected, {})["nodes"]["one"]["incorporated"]


def _slot_job(root, queue, gate):
    gate.wait()
    with R.writer_slot(root):
        queue.put(("start", os.getpid(), time.monotonic()))
        time.sleep(.15)
        queue.put(("end", os.getpid(), time.monotonic()))


def test_writer_slots_are_six_across_processes_not_six_per_owner(tmp_path):
    ctx = multiprocessing.get_context("fork")
    queue, gate = ctx.Queue(), ctx.Event()
    workers = [ctx.Process(target=_slot_job, args=(tmp_path, queue, gate)) for _ in range(9)]
    for process in workers:
        process.start()
    gate.set()
    events = [queue.get(timeout=5) for _ in range(18)]
    for process in workers:
        process.join(timeout=5)
        assert process.exitcode == 0
    active, peak = 0, 0
    for event, _, _at in sorted(events, key=lambda x: x[2]):
        active += 1 if event == "start" else -1
        peak = max(peak, active)
    assert peak <= 6 and peak > 1 and active == 0


def test_a_claimed_answerer_is_collected_without_another_quota_admission(monkeypatch):
    import oc_view_answer
    monkeypatch.setattr(oc_view_answer, "answer_agent_choice", lambda *a, **k: pytest.fail("Already claimed."))
    assert R._claude_answerer({"seats": {"answerer": [{"session": None, "socket": "[ap:CLAIM]"}]}}) is False
    assert R._claude_answerer({"answerSessionId": "cc-already-started"}) is False


def test_tool_mode_s_ceiling_never_drops_a_decision_and_the_sealed_writer_s_drops_stay_as_they_were():
    """Dan's open call 2: tool mode's oldest-first drop at the ceiling C never takes a DECISION (the direct route by
    its class, the gathered route by the packet's DECISION uuids); the standing account's drop is unchanged."""
    def item(number, kind):
        row = {"id": f"{number}{number}{number}{number}{number}{number}{number}{number}-0000-4000-8000-000000000000",
               "name": f"[ap:N{number:05d}] {kind} {number}", "title": f"{kind} {number}", "parent_id": None,
               "note": "x" * 1000, "created_at": number, "modified_at": number, "completed": False, "order": number}
        return T._item(row, kind, "history")
    items = [item(1, "decision"), item(2, "report"), item(3, "report")]
    tool = R._drop_oldest({"items": list(items), "cut": {"nodes": {}}}, 1500, direct=True, tools=True)
    assert [row["class"] for row in tool] == ["report", "report"]
    sealed = R._drop_oldest({"items": list(items), "cut": {"nodes": {}}}, 1500, direct=True)
    assert [row["class"] for row in sealed] == ["decision", "report"]
    rendered = {"sections": [("ap", "[ap:A]", "a" * 1000, ""), ("ap", "[ap:B]", "b" * 1000, "")], "name": "Boom",
                "opening": "Selected.", "items": [{"packet": True, "uuid": "u1", "status": "rendered", "locator": "[ap:A]",
                                                   "kind": "ap"},
                                                  {"packet": True, "uuid": "u2", "status": "rendered", "locator": "[ap:B]",
                                                   "kind": "ap"}]}
    dropped = R._drop_oldest(rendered, 500, direct=False, tools=True, created={"u1": 1, "u2": 2}, keep={"u1"})
    assert [row["locator"] for row in dropped] == ["[ap:B]"]
