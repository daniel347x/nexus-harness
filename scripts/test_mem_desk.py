"""Desk records, formats and pure helpers on temporary indexes; the live Desk CLI contract
(engine.desk writes, DeliverySeam delivery and the retirement of the Git/Store-3 paths) lives in
scripts/test_desk_d2_acceptance.py (P2/P5)."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import time

import pytest

from memory import desk_records as records, formats, store
from oc_export_git import Repo
import oc_desk
import oc_steer

NOW = 1796211000000
WORDS = "No shadow. Just bring it live."
REF = "h:claude:cc-fake#abcdef12-3456¶0"


@pytest.fixture
def db(tmp_path):
    index = store.open_index(tmp_path / "index.sqlite3")
    add_doc(index, REF, 1, "said", WORDS)
    yield index
    index.close()


def add_doc(db, ref, level, cls, text, *, age=1, meta=None, state=None):
    db.upsert_doc({"key": ref.split("¶")[0], "level": level, "kind": "turn" if level == 1 else "other",
        "author": "dan" if level == 1 else "manager", "event_ts": NOW - age * 86400000,
        "session": "Manager-Session-351",
        **({"adjudication_state": state} if level in (4, 5)
           else {"export_state": state} if level in (3, 6) else {}), "meta": meta or {},
        "content_sha": store.digest(json.dumps([text, age, cls, state, meta], sort_keys=True))},
        [{"text": text, "class": cls}])
    db.commit()


@pytest.fixture
def draft():
    return {"item": "B0231.1", "outcome": "settled", "title": "Bring the Desk live", "question": "Shadow or live?",
        "waiting": {"what": "the Desk launch", "critical": True}, "gate1": {
            "hard_to_reverse": False, "surprising_without_context": False, "real_tradeoff": False,
            "why": "A local reversible launch."}, "undoable": True, "ruling": "Bring it live.",
        "recommend": None, "notes": [{"n": 1, "basis": "quoted", "load_bearing": True,
            "q": "Did Dan choose?", "a": "Yes.", "ref": REF, "quote": WORDS}],
        "see_also": [], "grill": {"used": False, "rounds": 0}}


def modes(**extra):
    return {**deepcopy(records.DEFAULT_MODES), "now_ms": NOW, **extra}


def test_settled_computes_bar_and_round_trips(db, draft):
    draft.update(bar=[6], bar_met=False, rests_on=["not trusted"])
    result = records.evaluate(draft, db, modes())
    assert result.allowed and result.bar_met and result.bar == [1, 2]
    assert result.rests_on[0]["effective_level"] == 1
    assert "Manager-Session-351, turn abcdef12" in result.notes[0]["date_text"]
    ruling = records.build_ruling(draft, result, {"ref": "B0231.1", "program": "[ap:31RYU5]"},
        ruling_id="DR-20261202-001", desk="Desk-014", run="DK-20261202-111830", session="cc-fake", now=NOW)
    assert formats.parse_ruling_file(formats.render_ruling(ruling)) == ruling
    message = records.compose_message(ruling)
    assert message.startswith("[desk:DR-20261202-001] A proxy ruling for Dan, by the Desk. Not Dan. Level 5.")
    assert message.endswith("[/desk:DR-20261202-001]")
    assert "overrule DR-20261202-001" not in message   # no generated routine overrule offer


@pytest.mark.parametrize("change,reason", [
    ({"notes": []}, "at least one"),
    ({"gate1": {"hard_to_reverse": True, "surprising_without_context": True, "real_tradeoff": True,
               "why": "A real irreversible trade-off."}}, "must be to-dan"),
    ({"outcome": "going-ahead", "undoable": False}, "undoable"),
    ({"outcome": "to-dan"}, "recommended answer"),
    ({"outcome": "returned", "ruling": ""}, "message in ruling"),
    ({"gate1": {}}, "gate1.hard_to_reverse"),
])
def test_each_outcome_refusal(db, draft, change, reason):
    draft.update(change)
    result = records.evaluate(draft, db, modes())
    assert not result.allowed
    assert reason in "\n".join(result.reasons)


@pytest.mark.parametrize("outcome", ["settled", "going-ahead", "to-dan", "parked", "returned"])
def test_each_outcome_accepts_its_valid_shape(db, draft, outcome):
    draft.update(outcome=outcome, recommend="Bring it live.")
    assert records.evaluate(draft, db, modes()).allowed


def test_every_quote_checks_even_non_load_bearing_and_no_case_law(db, draft):
    draft["notes"][0].update(load_bearing=False, quote="No shadow. Just hold it back.")
    assert "did not verify" in records.evaluate(draft, db, modes()).reasons[0]
    draft["notes"][0].update(ref="ruling:DR-20261202-001¶2")
    assert "never rest on another ruling" in records.evaluate(draft, db, modes()).reasons[0]


def test_stale_words_and_below_bar_allow_only_provisional(db, draft):
    add_doc(db, REF, 1, "said", WORDS, age=31)
    assert not records.evaluate(draft, db, modes()).allowed
    draft["outcome"] = "going-ahead"
    result = records.evaluate(draft, db, modes())
    assert result.allowed and not result.bar_met
    ruling = {**draft, "id": "DR-20261202-002", "notes": result.notes}
    assert "Going ahead, provisional" in records.compose_message(ruling)
    assert "Dan has been asked whether this still holds" in records.compose_message(ruling)


def test_facts_inferences_and_program_bar(db, draft):
    fact = {"n": 2, "basis": "fact", "load_bearing": True, "q": "One line?", "a": "Yes.",
            "pointer": "[ap:JFZB4N] F3", "checked_at": records.iso(NOW)}
    draft["notes"].append(fact)
    assert records.evaluate(draft, db, modes()).allowed
    fact.pop("pointer")
    assert not records.evaluate(draft, db, modes()).allowed
    fact.update(basis="inferred")
    assert not records.evaluate(draft, db, modes()).allowed
    draft["notes"].pop()
    draft["item"] = {"ref": "B0231.1", "program": "[ap:31RYU5]"}
    assert not records.evaluate(draft, db, modes(programs={"[ap:31RYU5]": {"bar": [2]}})).allowed


@pytest.mark.parametrize("level,cls", [(1, "relayed"), (2, "manager"), (3, "program"), (6, "curated")])
def test_verified_words_climb_to_original(db, draft, level, cls):
    ref = f"wf:page-{level}¶0"
    add_doc(db, ref, level, cls, WORDS)
    draft["notes"][0]["ref"] = ref
    result = records.evaluate(draft, db, modes(default={"bar": [1], "grill": "auto"}))
    assert result.allowed and result.rests_on[0]["effective_level"] == 1
    assert result.notes[0]["ref"] == REF


def test_l2_unverified_span_stays_l2_pasted_stays_below(db, draft):
    text = "An unverified Manager quotation stays level two."
    ref = "wf:page¶0"
    add_doc(db, ref, 2, "manager", text)
    draft["notes"][0].update(ref=ref, quote=text)
    assert records.evaluate(draft, db, modes()).allowed
    assert not records.evaluate(draft, db, modes(default={"bar": [1]})).allowed
    add_doc(db, REF, 1, "pasted", WORDS)
    draft["notes"][0].update(ref=REF, quote=WORDS)
    assert not records.evaluate(draft, db, modes()).allowed


def test_neighbouring_said_ref_never_authenticates_an_agent_summary(db, draft):
    """The real reconnaissance probe: cite pasted summary text through this turn's first said ref."""
    key = "h:claude:cc-fake#5418c660-4729-4888-a9ef-986583f7ed4c"
    summary = "The agent selected this topic and summarized the earlier answer."
    db.upsert_doc({"key": key, "level": 1, "kind": "turn", "author": "dan", "event_ts": NOW},
                  [{"seq": 2, "class": "said", "text": "I want the actual words kept separate."},
                   {"seq": 8, "class": "pasted", "text": "> " + summary}])
    note = {"ref": key + "¶2", "quote": summary}
    from memory import quote
    assert quote.check(summary, db.doc_text(key))
    assert not quote.find(db, summary, source_ref=note["ref"], classes=("said",)).found
    evidence = records.resolve_quote(note, db, [1, 2], now_ms=NOW)
    assert evidence["effective_level"] == 3 and not evidence["at_bar"]
    draft["notes"][0].update(note)
    assert not records.evaluate(draft, db, modes()).allowed
    draft["notes"][0]["quote"] = "I want the actual words kept separate."
    assert records.evaluate(draft, db, modes()).allowed


def test_claim_agent_text_does_not_climb_from_declared_quote_metadata(db):
    """Only exact words located in a said span grant L1, even on a claim."""
    text = "An agent assertion not said by Dan."
    ref = "claim:CLM-20261202-999¶0"
    add_doc(db, ref, 4, "claim", text, state="active", meta={"quotes": [{"text": text}]})
    evidence = records.resolve_quote({"ref": ref, "quote": text}, db, [1, 2], now_ms=NOW)
    assert evidence["effective_level"] == 4 and not evidence["at_bar"]


@pytest.mark.parametrize("state,meta,allowed", [
    ("active", {"quotes": [{"text": WORDS}]}, True),
    ("revoked", {"quotes": [{"text": WORDS}]}, False),
    ("active", {"unverified": True, "quotes": [{"text": WORDS}]}, False),
    ("active", {"holds_until": "2020-01-01T00:00:00Z", "quotes": [{"text": WORDS}]}, False),
])
def test_claim_state_and_expiry(db, draft, state, meta, allowed):
    ref = "claim:CLM-20261202-001¶0"
    add_doc(db, ref, 4, "claim", WORDS, state=state, meta=meta)
    draft["notes"][0]["ref"] = ref
    assert records.evaluate(draft, db, modes()).allowed == allowed


def test_batch_required_fields_and_optional_pass_through(tmp_path):
    batch = {"format": "desk-batch/1", "items": [{"ref": "B1.1", "text": "Do it?", "reply": "role:allocator",
                                                "future_field": {"anything": True}}], "another": 42}
    assert formats.validate_desk_batch(batch) is batch
    with pytest.raises(ValueError, match="program or reply"):
        formats.validate_desk_batch({"format": "desk-batch/1", "items": [{"ref": "x", "text": "?"}]})
    events = [{"event": "in", "n": 512, "sender": "Conductor -012 of [ap:FEJ9TL]", "sender_kind": "conductor",
        "program": "[ap:FEJ9TL]", "reply": 'oc.sh steer "[ap:FEJ9TL]"', "sid": None, "verb": "writes",
        "under": None, "text": "Whole original question.", "at": 1796210280},
        {"event": "held", "n": 512, "summary": "A question.", "recommends": "Continue."},
        {"event": "composed", "batch": "B0231", "items": [512], "urgent": False},
        {"event": "batched", "batch": "B0231", "items": [512], "urgent": False}]
    path = tmp_path / "log.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in events))
    result = records.batch_from_inbox("B0231", [json.loads(line) for line in path.read_text().splitlines()])
    assert result["items"][0]["ref"] == "B0231.1"
    assert result["items"][0]["text"] == "Whole original question."
    assert result["items"][0]["summary"] == "A question."
    with pytest.raises(ValueError, match="pass --batch-file"):
        records.batch_from_inbox("B9999", events)


def test_card_notice_is_pointer_under_transport_bound(db, draft, tmp_path, monkeypatch):
    result = records.evaluate(draft, db, modes())
    card = records.build_ruling(draft, result, {"ref": "B0231.1", "program": "[ap:31RYU5]"},
        ruling_id="DR-20261202-001", desk="Desk-014", run="DK-20261202-111830", session="cc-fake", now=NOW)
    card.update(question="A long question " * 100, recommend="A long recommendation " * 100)
    cards = [{**card, "id": f"DR-20261202-{n:03d}"} for n in range(1, 101)]
    notice = records.card_notice({"batch": "B0231"}, cards, 3)
    # Over the Desk's cap it is still cut, never silently: each ruling is whole in its own stamps or named.
    ids = [c["id"] for c in cards]
    assert len(notice) <= oc_steer.DESK_CAP and notice.endswith("oc.sh desk settled --since 24h")
    kept = [rid for rid in ids if f"[/desk:{rid}]" in notice]
    assert notice.count("[desk:") == notice.count("[/desk:") == len(kept)
    assert f"Title: {card['title']}" in notice and "Outcome: settled" in notice and "State: active" in notice
    assert kept == ids[:len(kept)] and len(kept) < len(ids)
    line = notice.split("✂️ Cut at ")[1].split(". Each reads whole")[0]
    assert [rid for rid in ids[len(kept):] if rid in line] == ids[len(kept):]
    assert "oc.sh desk history --json" in notice
    monkeypatch.setattr(oc_steer, "DESK_CAP", 3000)   # the one number, read from oc_steer, never a copy
    small = records.card_notice({"batch": "B0231"}, cards[:6], 3)
    assert len(small) <= 3000 and "✂️ Cut at 3,000 characters: " in small
    assert small.count("[desk:") == small.count("[/desk:")
    assert "answer: tell the Manager" in records.card_text(card)
    path = tmp_path / "memory"
    path.mkdir()
    (path / "desk-modes.yaml").write_text("default: {bar: [1], grill: required}\n")
    assert records.load_modes(tmp_path)["default"]["bar"] == [1]


def test_a_shown_ruling_the_size_of_dr_025_reaches_the_manager_whole():
    """DR-20261203-025 (2,654 characters, decided, show_dan) was cut mid-sentence by the notice's old 1,499 budget.
    Within the Desk's DESK_CAP, read from oc_steer, the notice carries it whole and cuts nothing."""
    ruling = ("Routed to you. Run it beside P3–P7; it waits on none of them.\n\n" * 50)[:2654]
    assert len(ruling) == 2654
    shown = {"id": "DR-20261203-025", "item": {"program": "[ap:KAGHVA]"}, "question": "Who packs nexus-data?",
             "outcome": "decided", "ruling": ruling}
    notice = records.card_notice({"desk": "Desk-029", "batch": "B0295"}, [], 1, [shown])
    assert ruling.strip() in notice and "…" not in notice and "✂️" not in notice   # whole, in its own lines
    assert notice.count("[desk:") == notice.count("[/desk:") == 1
    assert oc_steer.MANAGER_CAP < len(notice) <= oc_steer.DESK_CAP


def test_the_two_rulings_in_a_real_sized_batch_fit_whole_in_the_desk_allowance():
    """The measured B0311 bodies were 5,978 and 3,755 characters; its full notice was 9,952.
    Invented text at those sizes proves the shared transport bound carries both, not just the first one."""
    rulings = []
    for number, size in ((61, 5978), (62, 3755)):
        ruling = {"id": f"DR-20261203-{number:03d}", "title": "A complete ruling", "outcome": "decided",
                  "state": "active", "question": "What next?", "ruling": "x", "item": {"program": "[ap:KAGHVA]"}}
        ruling["ruling"] = "x" * (size - len(records.render_ruling_record(ruling)) + 1)
        assert len(records.render_ruling_record(ruling)) == size
        rulings.append(ruling)
    notice = records.card_notice({"desk": "Desk-045", "batch": "B0311"}, [], 2, rulings)
    assert oc_steer.DESK_CAP == 64_000 and oc_steer.INBOX_CAP == 8000
    assert oc_steer.INBOX_CAP < len(notice) <= oc_steer.DESK_CAP
    assert "✂️" not in notice and notice.count("[desk:") == notice.count("[/desk:") == 2
    assert all(ruling["ruling"] in notice for ruling in rulings)


@pytest.fixture
def cfg(tmp_path):
    repo = Repo(tmp_path / "nexus")
    repo.init()
    # The Desk's card line is selected by the root manifest (B-P2, [ap:J9RX59] §3.2): the program is known,
    # its CARD.md is not at HEAD, so the line still says the card is absent.
    (repo.path / "manifest.json").write_text(json.dumps({
        "schema": "nexus-export-index/1", "updated_at": "2026-11-30T09:00:00Z",
        "units": {"31RYU5": {
            "unit_id": "[ap:31RYU5]", "unit_core": "31RYU5", "unit_kind": "program",
            "program_profile": "full", "layout_mode": "book", "card_path": None,
            "folder": "programs/2026/11/30--31RYU5--desk-cards",
            "manifest_path": "programs/2026/11/30--31RYU5--desk-cards/manifest.json"}},
        "artifacts": {}}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"nexus_data": str(repo.path), "state_dir": str(tmp_path / "state"),
        "engine_store_path": str(tmp_path / "desk-store.sqlite3"),
        "index_path": str(tmp_path / "index.sqlite3"), "fresh_days": 30,
        "workflowy": {"permission_page": "[ap:9CZAZP]", "working_parent": "[ap:U3KYEY]"},
        "seats": {"desk": {"model": "fake/desk", "effort": "xhigh", "context_target": 0.6},
                  "proxy": {"model": "fake/proxy", "effort": "high", "context_target": 0.6}}}


def caller(category="terminal", run=None):
    return lambda: {"category": category, "run": run, "labels": {}, "identity": {"label": "test caller"}}


def args(*words):
    return oc_desk.build_parser().parse_args(words)


def go_live(desk, at=NOW):
    """The exact live protocol the D-4 flip writes, set by a test's own private store."""
    with desk.store.write("desk") as tx:
        tx.execute("INSERT INTO desk_counters VALUES ('cutover_state',1,'live',?)"
                   " ON CONFLICT(key) DO UPDATE SET value=1, text_value='live', updated_at_ms=excluded.updated_at_ms",
                   (at,))


@pytest.fixture
def desk(cfg):
    """A private live Desk store at cfg['engine_store_path']; the CLI opens the same file."""
    from engine.desk import Desk

    opened = Desk.open(cfg["engine_store_path"])
    go_live(opened)
    yield opened
    opened.close()


def seed_run(desk, run="DK-20261202-110000", refs=("B1.1",), *, program="[ap:PROGAA]"):
    items = [{"ref": ref, "program": program, "sender": "Fixture caller", "inbox_n": n,
              "text": "Use the database?", "at": records.iso(NOW)}
             for n, ref in enumerate(refs, 1)]
    desk.create_run(run, "Desk-001", "B1", items, state="running", desk_session="cc-desk-fixture",
                    now_ms=NOW)
    return items


def seed_ruling(desk, run="DK-20261202-110000", ref="B1.1", outcome="settled", *,
                title="One database authority", show_dan=False):
    """One committed ruling through the real Desk transaction, with no evaluation round trip."""
    payload = {"outcome": outcome, "state": "active", "title": title, "question": "Use the database?",
               "ruling": "Use the database state.", "recommend": "Use the database state.",
               "waiting": {"what": "the ruling", "critical": False},
               "gate1": {"hard_to_reverse": False, "surprising_without_context": False,
                         "real_tradeoff": False, "why": "A bounded reversible decision."},
               "undoable": True, "show_dan": show_dan, "bar": [1, 2], "bar_met": True,
               "notes": [], "rests_on": [], "grill": {"used": False, "rounds": 0},
               "see_also": ["[ap:PROGAA]"],
               "item": {"ref": ref, "inbox_n": 1, "program": "[ap:PROGAA]", "from": "Fixture caller"}}
    delivery = None
    if outcome in records.TO_PROGRAM:
        delivery = {"target_address": "program:[ap:PROGAA]", "route_kind": "direct_steer",
                    "voice_label": "Desk-001", "message_text": "Desk-001 rules, under [ap:9CZAZP]\nDone."}
    elif outcome == "to-manager":
        delivery = {"target_address": "role:primary", "voice_label": "Desk-001",
                    "message_text": "Desk-001 asks, under [ap:9CZAZP]\nQuestion."}
    ruling, _, _ = desk.commit_ruling(run, ref, payload, delivery=delivery, now_ms=NOW)
    return ruling


def test_proxy_last_yaml_block_verified_miss_below_bar_and_none(db):
    first = "```yaml\nanswers: [{n: 1, status: none}]\n```\n"
    answers = [
        {"n": 1, "status": "answered", "answer": "Bring it live.", "quote": WORDS, "ref": REF},
        {"n": 2, "status": "answered", "answer": "Wrong.", "quote": "No shadow. Just hold it back.", "ref": REF},
        {"n": 3, "status": "below-bar", "leads": ["claim:CLM-20261130-001¶0"]},
        {"n": 4, "status": "none", "needs_fact": "What does the launcher do?", "leads": []}]
    round_ = {"round": 1, "program": "[ap:31RYU5]", "context": "Live or shadow?", "bar": [1, 2],
              "questions": [{"n": n, "q": "Question?", "recommended": "Yes."} for n in range(1, 5)]}
    view, checked = oc_desk.proxy_answers(first + "```yaml\n" + formats._dump({"answers": answers}) + "```",
                                        round_, db, now_ms=NOW)
    assert "1 · AT THE BAR · L1·said" in view
    assert checked[0]["verified"]
    assert "2 · NOT AT THE BAR · quotation did not verify" in view
    assert not checked[1]["verified"]
    assert "3 · NO ANSWER AT THE BAR · leads: claim:CLM-20261130-001¶0" in view
    assert "needs fact: What does the launcher do?" in view
    round_["bar"] = [2]
    view, checked = oc_desk.proxy_answers("```yaml\n" + formats._dump({"answers": answers}) + "```",
                                        round_, db, now_ms=NOW)
    assert "quotation is below the bar" in view and not checked[0]["verified"]


def test_proxy_context_uses_index_and_live_but_not_pasted(tmp_path, cfg, db):
    add_doc(db, "h:claude:cc-fake#recent¶0", 1, "said", "Recent actual words from Dan.", age=0)
    add_doc(db, "h:claude:cc-fake#pasted¶0", 1, "pasted", "A copied pasted agent message.", age=0)
    live = [{"key": "h:claude:cc-live#turn", "event_ts": NOW, "session": "Manager-Session-352",
             "chunks": [{"class": "said", "text": "Live words from this morning."}]}]
    round_ = {"round": 1, "bar": [1], "program": "[ap:31RYU5]", "context": "A question.",
              "questions": [{"n": 1, "q": "Continue?", "recommended": "Yes."}]}
    text = oc_desk.proxy_context(cfg, db, round_, live_turns=lambda *a, **kw: live, now_ms=NOW)
    assert "Recent actual words from Dan." in text and "Live words from this morning." in text
    assert "A copied pasted agent message." not in text
    assert "Horizon is not present" in text and "CARD.md is not present" in text
    assert "--bar 1" in text and "ref h:claude:cc-live#turn¶0" in text


def test_decided_needs_no_words_at_the_bar_but_keeps_the_gate_and_the_quotation_check(db, draft):
    draft.update(outcome="decided", notes=[], ruling="Merge it and restart after the session-id check.")
    result = records.evaluate(draft, db, modes())
    assert result.allowed and not result.bar_met and result.rests_on == []
    ruling = {**draft, "id": "DR-20261202-020", "notes": result.notes}
    message = records.compose_message(ruling)
    assert message.startswith("[desk:DR-20261202-020] Decided by the Desk, acting as the Manager. Not Dan. Level 5.")
    assert "overrule DR-20261202-020" not in message and message.endswith("[/desk:DR-20261202-020]")
    flagged = records.compose_message({**ruling, "show_dan": True})
    assert "possibly important" not in flagged and "overrule DR-20261202-020" not in flagged
    assert not records.evaluate({**draft, "ruling": ""}, db, modes()).allowed
    gate = {"hard_to_reverse": True, "surprising_without_context": True, "real_tradeoff": True, "why": "All three."}
    assert "must be to-dan" in "\n".join(records.evaluate({**draft, "gate1": gate}, db, modes()).reasons)
    bad = {"n": 1, "basis": "quoted", "load_bearing": False, "q": "?", "a": "!", "ref": REF, "quote": "Hold it back."}
    assert "did not verify" in "\n".join(records.evaluate({**draft, "notes": [bad]}, db, modes()).reasons)


def test_to_manager_needs_its_matter_and_a_recommendation_and_fits_the_managers_bound(db, draft):
    draft.update(outcome="to-manager", recommend=None)
    assert "recommendation for the Manager" in "\n".join(records.evaluate(draft, db, modes()).reasons)
    draft.update(recommend="Act now on Dan's behalf: merge; then tell him.",
                 ruling="A long matter. " * (oc_steer.DESK_CAP // len("A long matter. ") + 100))
    result = records.evaluate(draft, db, modes())
    assert result.allowed
    ruling = records.build_ruling(draft, result, {"ref": "B0231.1", "program": "[ap:KAGHVA]",
        "sender": "Conductor -009 of [ap:KAGHVA]"}, ruling_id="DR-20261202-021", desk="Desk-014",
        run="DK-20261202-111830", session="cc-fake", now=NOW, to="primary", label="Desk-014 asks")
    assert ruling["sent"]["state"] == "sending" and ruling["sent"]["to"] == "primary"
    message = records.compose_message(ruling)
    assert len(message) <= oc_steer.DESK_CAP   # the Desk's one bound to the primary, read from oc_steer
    assert message.startswith("[desk:DR-20261202-021] ℹ️ Passed up to the Manager by the Desk")
    assert message.endswith("[/desk:DR-20261202-021]")
    for line in ("Title: Bring the Desk live", "Program: [ap:KAGHVA]", "Outcome: to-manager",
                 "State: active", "ID: DR-20261202-021", "L5 · a proxy ruling · Not Dan",
                 "Question: Shadow or live?", "Recommended: Act now on Dan's behalf"):
        assert line in message, line
    assert "Dan sees this either way" in message and "✂️ Cut to fit" in message   # named, never silent
    assert "oc.sh desk close DR-20261202-021 --note-file F" in message
    card = records.card_text(ruling)
    assert "Recommended to the Manager: Act now" in card and draft["ruling"].strip() in card   # whole
    basic = "A basic matter, the size of DR-20261203-025. " * 59   # 2,655 characters: whole, never cut at 1,300
    assert basic.strip() in records.compose_message({**ruling, "ruling": basic})
    assert "show_dan must be true or false" in records.validate_draft({**draft, "show_dan": "yes"})


def test_the_manager_gets_the_whole_ruling_record_the_card_shows(db, draft):
    """Every field of View's card (desk-history.js mount) travels in the Manager's copy: stable single-line identity
    headers, then ruled/asked/sent times, question, ruling, recommendation, L5, rests-on by level, bar, waiting, gate,
    fate and each grill note whole — wrapped in the ruling's own stamps, and info (ℹ️), not a raised hand."""
    draft.update(outcome="to-manager", recommend="Act on Dan's behalf: merge.",
                 ruling="Merge it.\n\nThen restart after the session-id check.")
    draft["notes"].append({"n": 2, "basis": "fact", "load_bearing": True, "q": "Built?",
                           "a": "Yes.", "pointer": "[ap:JFZB4N] F3", "checked_at": records.iso(NOW)})
    result = records.evaluate(draft, db, modes())
    ruling = records.build_ruling(draft, result, {"ref": "B0231.1", "program": "[ap:KAGHVA]",
        "sender": "Conductor -009 of [ap:KAGHVA]", "at": records.iso(NOW - 3600000)},
        ruling_id="DR-20261202-030", desk="Desk-014", run="DK-20261202-111830", session="cc-fake",
        now=NOW, to="primary", label="Desk-014 asks")
    ruling.update(state="overruled", fate={**ruling["fate"], "overruled_by": records.iso(NOW),
                                           "note": "Dan chose otherwise."})
    message = records.compose_message(ruling)
    assert message.startswith("[desk:DR-20261202-030] ℹ️ Passed up to the Manager by the Desk")
    assert message.endswith("[/desk:DR-20261202-030]")
    for line in ("Title: Bring the Desk live", "Program: [ap:KAGHVA]", "Outcome: to-manager",
                 "State: overruled", "ID: DR-20261202-030", "L5 · a proxy ruling · Not Dan",
                 "From: Conductor -009 of [ap:KAGHVA]",
                 "Ruled: 2026-12-02 06:30 EST · Desk-014 · DK-20261202-111830",
                 "Asked: 2026-12-02 05:30 EST · item B0231.1",
                 "Sent: 2026-12-02 06:30 EST (sending) → primary",
                 "Question: Shadow or live?",
                 "Ruling:\nMerge it.\n\nThen restart after the session-id check.",
                 "Recommended: Act on Dan's behalf: merge.",
                 "Rests on: L1 Dan's own words ×1 · fact ×1", "Bar: L1+L2 · met ✓",
                 "Waiting: the Desk launch (critical)",
                 "Gate: hard to reverse no · surprising without context no · a real trade-off no — A local reversible launch.",
                 "Fate: Overruled · 2026-12-02 06:30 EST · Dan chose otherwise.",
                  "Grill notes (2):", "1. quoted · L1 Dan's own words · load-bearing · ✓ verified",
                 "   Q: Did Dan choose?", "   A: Yes.", "   “No shadow. Just bring it live.”",
                 "2. fact · load-bearing", "   pointer [ap:JFZB4N] F3 · read 2026-12-02T11:30:00Z",
                 "Dan sees this either way, even if you act on it.",
                 "When done: oc.sh desk close DR-20261202-030 --note-file F"):
        assert line in message, line
    assert "oc.sh desk overrule" not in message   # a decided ruling is information, not a routine overrule offer


def test_identity_headers_stay_single_line_while_ruling_and_evidence_keep_their_lines(db, draft):
    draft.update(title="Bring the Desk\nlive", outcome="to-manager", recommend="Act.")
    result = records.evaluate(draft, db, modes())
    ruling = records.build_ruling(draft, result, {"ref": "B0231.1", "program": "[ap:31RYU5]"},
        ruling_id="DR-20261202-040", desk="Desk-014", run="DK-1", session="cc-fake", now=NOW, to="primary")
    ruling.update(ruling="First line.\n\nSecond line.", question="A question\nwith a break?")
    message = records.compose_message(ruling)
    assert "Title: Bring the Desk live\n" in message and "Title: Bring the Desk\nlive" not in message
    assert "Ruling:\nFirst line.\n\nSecond line." in message
    assert "Question: A question\nwith a break?" in message


def test_info_not_a_raised_hand_except_an_active_card_for_dan():
    base = {"id": "DR-20261202-050", "title": "A question", "question": "A question", "ruling": "Answer.",
            "item": {"program": "[ap:31RYU5]"}, "outcome": "to-dan", "state": "active"}
    assert records.desk_mark(base) == "✋"
    assert records.desk_mark({**base, "state": "answered"}) == "ℹ️"      # already decided: information
    assert records.desk_mark({**base, "outcome": "decided"}) == "ℹ️"
    notice = records.card_notice({"desk": "Desk-014", "batch": "B0231"}, [base], 1,
                                 [{**base, "id": "DR-20261202-051", "outcome": "decided"}])
    assert "[desk:DR-20261202-050] ✋ " in notice and "[desk:DR-20261202-051] ℹ️ " in notice
    assert "For Dan to decide (1):" in notice and "Done by the Desk; Dan should see (1):" in notice


def test_no_generated_overrule_offer_reinterprets_the_desks_visibility_or_gate_flags():
    decided = {"id": "DR-20261202-060", "title": "Restarted", "question": "Restart?", "ruling": "Restarted.",
               "outcome": "decided", "state": "active", "item": {"program": "[ap:31RYU5]"}, "show_dan": False}
    assert "overrule" not in records.card_notice({"batch": "B1"}, [], 1, [decided])
    flagged = {**decided, "id": "DR-20261202-061", "show_dan": True}
    notice = records.card_notice({"batch": "B1"}, [], 1, [flagged])
    assert "possibly important" not in notice and "oc.sh desk overrule" not in notice
    concern = {**flagged, "gate1": {"hard_to_reverse": True, "surprising_without_context": True, "real_tradeoff": True}}
    assert "oc.sh desk overrule" not in records.render_ruling_record(concern)
    actual = {**concern, "ruling": "Dan may overrule this important choice with oc.sh desk overrule DR-20261202-061."}
    assert actual["ruling"] in records.render_ruling_record(actual), "The Desk's own words are never rewritten."


def test_ruling_renderer_keeps_climbed_source_levels_said_times_wiped_fate_and_multiline_waiting():
    ruling = {"id": "DR-20261202-062", "outcome": "decided", "state": "wiped", "title": "A complete record",
              "item": {}, "ruling": "The original ruling.", "waiting": {"what": "First line.\nSecond line."},
              "fate": {"wiped": "2026-12-02T11:30:00Z", "note": "Removed from the active decisions."},
              "rests_on": [
                  {"ref": "source", "level": 3, "effective_level": 1, "said_at": "2026-12-01T10:00:00Z", "verified": True},
                  {"ref": "unmatched", "level": 2, "said_at": "2026-12-01T11:00:00Z", "verified": True}],
              "notes": [{"basis": "quoted", "load_bearing": True, "level": 1, "ref": "source",
                         "q": "What did Dan say?", "a": "These words.", "quote": "Keep the whole record."}]}
    text = records.render_ruling_record(ruling)
    assert "L3 → L1 Dan's own words" in text
    assert "said 2026-12-01 05:00 EST" in text and "said 2026-12-01 06:00 EST" in text
    assert "Fate: Wiped · 2026-12-02 06:30 EST · Removed from the active decisions." in text
    assert "Waiting: First line.\nSecond line." in text


def test_a_pass_up_over_the_bound_is_cut_at_a_named_line_never_silently(monkeypatch):
    ruling = {"id": "DR-20261202-070", "outcome": "to-manager", "state": "active", "title": "Big",
              "question": "Act?", "ruling": "A long matter. " * 900, "recommend": "Act.",
              "item": {"program": "[ap:KAGHVA]"}, "sent": {"state": "sending"}, "bar": [1], "bar_met": True}
    monkeypatch.setattr(oc_steer, "DESK_CAP", 1200)
    message = records.compose_message(ruling)
    assert len(message) <= 1200 and message.startswith("[desk:DR-20261202-070]")
    assert message.endswith("[/desk:DR-20261202-070]")
    assert "✂️ Cut to fit 1,200 characters: DR-20261202-070 reads whole" in message


def test_absent_fields_read_honestly_never_python_none():
    notice = records.card_notice({"batch": "B1"}, [], 1,
                                 [{"id": "DR-20261202-080", "outcome": "parked", "ruling": "Held."}])
    for line in ("Title: DR-20261202-080", "Program: none", "Outcome: parked", "State: none",
                 "Ruled: not recorded", "Recommended: none given", "Rests on: nothing recorded",
                 "Bar: none set", "Fate: none yet", "Grill notes: none", "Parked by the Desk"):
        assert line in notice, line
    assert "None" not in notice


def test_every_run_names_the_desk_page_right_after_the_permission_page(cfg):
    """Dan's standing instructions for the Desk live on one Workflowy page; every run's first message names it."""
    desk_page = json.loads((oc_desk.REPO / "config/memory.json").read_text())["workflowy"]["desk_page"]
    assert desk_page.startswith("[ap:")
    cfg["workflowy"]["desk_page"] = desk_page
    lines = oc_desk.first_message({"batch": "B1", "items": []}, "DK-1", "Desk-001", "DK-1", cfg, {},
                                  "cc-fake").splitlines()
    assert lines[lines.index("Permission page: [ap:9CZAZP]") + 1].startswith(f"Desk page: {desk_page} ")


def test_first_message_carries_the_desk_page_verbatim_or_a_loud_notice(cfg):
    """Every run gets Dan's standing instructions inside its first message; a page that could not be read says so."""
    cfg["workflowy"]["desk_page"] = "[ap:DGIFE2]"
    page = "## FIRST, ABOVE EVERYTHING\nveto side channels and brittle algorithms"
    carried = oc_desk.first_message({"batch": "B1", "items": []}, "DK-1", "Desk-001", "DK-1", cfg, {},
                                    "cc-fake", desk_page=page)
    assert page in carried
    assert carried.index(page) < carried.index("Horizon")
    missing = oc_desk.first_message({"batch": "B1", "items": []}, "DK-1", "Desk-001", "DK-1", cfg, {}, "cc-fake")
    assert "THE DESK PAGE [ap:DGIFE2] COULD NOT BE CARRIED" in missing
    assert page not in missing


def test_conversation_command_is_read_only_and_takes_its_budgets(tmp_path, cfg, capsys):
    calls = []
    def select(programs, **kwargs):
        calls.append((programs, kwargs))
        return {"budget": {"per_turn": 4000}, "info": {"live": "on"}, "newest": None, "recent": [],
                "programs": [], "include_recent": not programs}
    assert oc_desk.cmd_conversation(args("conversation", "--chars", "90000", "--sessions", "3"), cfg,
                                    select=select) == 0
    assert calls[-1][0] == [] and calls[-1][1]["include_recent"] is True
    assert calls[-1][1]["recent_chars"] == 90000 and calls[-1][1]["recent_sessions"] == 3
    assert oc_desk.cmd_conversation(args("conversation", "--program", "[ap:KAGHVA]", "--program", "[ap:31RYU5]",
                                         "--chars", "5000", "--per-turn", "0", "--json"), cfg, select=select) == 0
    programs, kwargs = calls[-1]
    assert programs == ["[ap:KAGHVA]", "[ap:31RYU5]"] and kwargs["include_recent"] is False
    assert kwargs["program_chars"] == 5000 and kwargs["programs_chars"] == 10000 and kwargs["per_turn"] == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["programs"] == {}
    assert not Path(cfg["state_dir"]).exists()


def test_formats_csafeloader_keeps_iso_timestamps_as_strings():
    sample = (
        "# DR-20261207-001 · Timestamp check\n\n```yaml\n"
        "id: DR-20261207-001\noutcome: settled\nstate: active\n"
        "written:\n  at: 2026-12-07T12:42:51Z\n  day: 2026-12-07\n"
        "```\n"
    )
    parsed = formats.parse_ruling_file(sample)
    assert type(parsed["written"]["at"]) is str and parsed["written"]["at"] == "2026-12-07T12:42:51Z"
    assert type(parsed["written"]["day"]) is str and parsed["written"]["day"] == "2026-12-07"


# ------------------------------------------------------------------ U06-L2 · canonical addresses & allocator offer


# ------------------------------------------------------------------ the live Desk CLI writes only the database (P2)

def test_run_dry_run_writes_nothing(tmp_path, cfg, desk, capsys):
    item = tmp_path / "item.md"
    item.write_text("A harmless hand question.")

    def forbidden(*a, **kw):
        raise AssertionError("dry run must not launch")

    assert oc_desk.cmd_run(args("run", "--item-file", str(item), "--program", "[ap:31RYU5]", "--dry-run"),
                           cfg, start_seat=forbidden, caller_details=caller()) == 0
    output = capsys.readouterr().out
    assert "Desk-NNN (dry run)" in output and "DK-… (dry run)" in output
    assert not Path(cfg["state_dir"]).exists()
    assert desk.store.read("SELECT COUNT(*) FROM desk_runs")[0][0] == 0


def test_run_first_message_carries_the_conversation_and_saves_what_the_desk_saw(
        tmp_path, cfg, desk, capsys, monkeypatch):
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda cfg, programs: "FEED WORDS")
    item = tmp_path / "item.md"
    item.write_text("Should the Desk start in shadow mode?")
    launches = []

    def start(kind, directory, first, **kwargs):
        launches.append((kind, directory, first("cc-fake"), kwargs))
        return {"execution_id": "cc-fake"}

    assert oc_desk.cmd_run(args("run", "--item-file", str(item), "--program", "[ap:31RYU5]", "--json"),
                           cfg, start_seat=start, caller_details=caller()) == 0
    run = desk.store.read("SELECT * FROM desk_runs")[0]
    directory = oc_desk.run_dir(cfg, run["run_id"])
    assert (directory / "conversation.md").read_text(encoding="utf-8").startswith("FEED WORDS")
    kind, launched_at, text, kwargs = launches[0]
    assert kind == "desk" and launched_at == directory
    assert "FEED WORDS" in text and "Your own id for helper --parent-seat: cc-fake" in text
    assert kwargs["extra_labels"] == {"run": run["run_id"], "desk": run["desk_label"]}
    assert desk.store.read("SELECT COUNT(*) FROM desk_run_items")[0][0] == 1
    assert not (directory / "run.json").exists() and not (directory / "cards.json").exists()


# ------------------------------------------------------------------ D-2 Chain 1 r1 · CLI/store/health regressions (WO-1..WO-6)


def _wo_delivery(desk, rid):
    rows = desk.store.read("SELECT * FROM desk_deliveries WHERE ruling_id=?", (rid,))
    assert rows, "no delivery row was written"
    return dict(rows[0])


def _wo_state(desk, key):
    return desk.store.read("SELECT state FROM desk_deliveries WHERE delivery_key=?", (key,))[0][0]


def _wo_notice(desk, run="DK-20261202-110000"):
    rows = desk.store.read("SELECT * FROM desk_deliveries WHERE delivery_key=?", ("notice:" + run,))
    assert rows, "no card notice was written"
    return dict(rows[0])


def _wo_counting_steer(sends):
    def steer(argv, on_dispatch=None):
        sends.append(list(argv))
        if on_dispatch is not None:
            on_dispatch({"conversation": "cc-target", "backend": "claude", "message_id": "m-wo"})
        return 0, "delivered"
    return steer


def test_wo4_cmd_cards_excludes_wiped_in_text_and_json(cfg, desk, capsys):
    states = (("answered", "close"), ("confirmed", "confirm"), ("overruled", "overrule"), ("wiped", "wipe"))
    refs = tuple(f"B1.{n}" for n in range(1, len(states) + 2))
    seed_run(desk, refs=refs)
    rulings = {"active": seed_ruling(desk, ref=refs[0], outcome="to-dan")}
    for index, (state, command) in enumerate(states, 1):
        rulings[state] = seed_ruling(desk, ref=refs[index], outcome="to-dan")
    for state, command in states:
        desk.record_fate(rulings[state]["id"], command, actor_kind="manager", now_ms=NOW + 1)

    assert oc_desk.cmd_cards(args("cards", "--open"), cfg, desk=desk) == 0
    opened = capsys.readouterr().out
    assert rulings["active"]["id"] in opened and rulings["wiped"]["id"] not in opened
    assert oc_desk.cmd_cards(args("cards"), cfg, desk=desk) == 0
    text = capsys.readouterr().out
    for state in ("active", "answered", "confirmed", "overruled"):
        assert rulings[state]["id"] in text
    assert rulings["wiped"]["id"] not in text
    assert oc_desk.cmd_cards(args("cards", "--json"), cfg, desk=desk) == 0
    ids = [row["id"] for row in json.loads(capsys.readouterr().out)]
    for state in ("active", "answered", "confirmed", "overruled"):
        assert rulings[state]["id"] in ids
    assert rulings["wiped"]["id"] not in ids


# ---------------------------------------------------------------- Track 1C · WO-4/WO-5 proxy collect

PROXY_RUN = "DK-20261210-120000"
PROXY_CC = "cc-00000000-0000-4000-8000-0000000000c2"
PROXY_SES = "ses_000000000001abcdefghijklmn"
PROXY_MID = "msg_000000000001abcdefghijklmn"
PROXY_QUESTION = {"n": 1, "q": "Which source is authoritative?", "recommended": "Use the typed store."}
PROXY_PROMPT = "The original durable prompt.\nDo not recompose it."


def proxy_mailbox(desk):
    """The live mailbox a writable CLI Desk carries, on this fixture's own engine store."""
    oc_desk.Mail.ensure(desk.store)
    with desk.store.write("msg") as tx:
        tx.execute("INSERT INTO msg_counters(key,value,text_value,updated_at)"
                   " VALUES ('cutover_state',1,'live',?) ON CONFLICT(key) DO UPDATE SET"
                   " value=1,text_value='live',updated_at=excluded.updated_at", (NOW,))
    desk.mail = oc_desk.Mail(desk.store, oc_desk.Seats(desk.store))
    return desk


def proxy_claim(desk, run=PROXY_RUN, number=1, *, session=PROXY_SES, mid=PROXY_MID, claimant=None,
                mail_body=None):
    from proc_witness import proc_witness
    return desk.claim_proxy_round(
        run, number, [PROXY_QUESTION], proxy_session=session, round_input_uuid=mid,
        claimant=claimant or proc_witness(os.getpid()), first_prompt_text=PROXY_PROMPT,
        mail_body=mail_body, asked_at_ms=NOW)


def proxy_collect(cfg, desk, *extra, run=PROXY_RUN, **hooks):
    from memory import store as memory_store
    index = memory_store.open_index(cfg["index_path"])
    try:
        parsed = oc_desk.build_parser().parse_args(["ask-proxy", "--run", run, *extra])
        return oc_desk.cmd_ask_proxy(parsed, cfg, desk=desk, db=index, live_turns=lambda *a, **kw: [],
                                     caller_details=caller(), **hooks)
    finally:
        index.close()


def proxy_round_answers(desk, run=PROXY_RUN, number=2):
    return desk.store.read(
        "SELECT a.* FROM desk_proxy_answers a JOIN desk_proxy_rounds r ON r.round_id=a.round_id"
        " WHERE r.run_id=? AND r.round_num=? ORDER BY r.question_num", (run, number))


def proxy_first_round(desk, run=PROXY_RUN, *, session=PROXY_SES, mid=PROXY_MID,
                      receipt="delivered"):
    proxy_claim(desk, run, session=session, mid=mid)
    desk.mark_proxy_dispatched(run, 1, proxy_session=session, round_input_uuid=mid,
                               input_receipt_state=receipt)
    desk.record_proxy_answers(run, 1, [{"n": 1, "status": "none"}], answered_at_ms=NOW + 1)


def proxy_second_round(desk, run=PROXY_RUN, *, session=PROXY_SES, mid="msg_000000000002abcdefghijklmn"):
    proxy_claim(desk, run, number=2, session=session, mid=mid, mail_body="The exact second round.")
    return f"desk:proxy:{run}:r2"


def test_t1c_wo4_collect_on_a_dispatched_first_round_collects_without_reclaiming(cfg, desk):
    seed_run(desk, PROXY_RUN)
    proxy_claim(desk)
    desk.mark_proxy_dispatched(PROXY_RUN, 1, proxy_session=PROXY_SES, round_input_uuid=PROXY_MID,
                               input_receipt_state="delivered")
    calls = []

    def waited(sid, *, max_s, result_text, out=None):
        calls.append((sid, max_s))
        result_text.append("```yaml\nanswers: [{n: 1, status: none, leads: []}]\n```")
        return 0

    assert proxy_collect(cfg, desk, "--collect", "--json", wait=waited) == 0
    assert calls == [(PROXY_SES, 540)], "An already dispatched first round is collected, not reclaimed"
    run = dict(desk.store.read("SELECT * FROM desk_runs WHERE run_id=?", (PROXY_RUN,))[0])
    assert run["proxy_round_completed"] == 1
    assert desk.store.read("SELECT state FROM desk_proxy_rounds WHERE run_id=?", (PROXY_RUN,))[0][
        "state"] == "answered"
    assert [row["answer_text"] for row in proxy_round_answers(desk, number=1)] == [""]


def test_t1c_wo4_collect_on_a_crashed_claiming_first_round_still_recovers(cfg, desk, monkeypatch):
    seed_run(desk, PROXY_RUN)
    claimed = proxy_claim(desk, claimant={"pid": 999999999, "start_ticks": 0, "boot_id": None})
    assert claimed["state"] == "claiming" and claimed["reclaimed"] is False
    monkeypatch.setattr(oc_desk, "proxy_first_input_state", lambda *a, **kw: ("input_received", "delivered"))
    seen = []

    def waited(sid, *, max_s, result_text, out=None):
        seen.append(dict(desk.store.read("SELECT state, claim_pid FROM desk_proxy_rounds"
                                         " WHERE run_id=?", (PROXY_RUN,))[0]))
        result_text.append("```yaml\nanswers: [{n: 1, status: none, leads: []}]\n```")
        return 0

    assert proxy_collect(cfg, desk, "--collect", "--json", wait=waited) == 0
    assert seen == [{"state": "dispatched", "claim_pid": os.getpid()}]
    assert desk.store.read("SELECT state FROM desk_proxy_rounds WHERE run_id=?", (PROXY_RUN,))[0][
        "state"] == "answered"


def test_t1c_wo5_pending_followup_mail_returns_two_and_commits_nothing(cfg, desk, monkeypatch):
    import oc_seat
    seed_run(desk, PROXY_RUN)
    proxy_mailbox(desk)
    proxy_first_round(desk)
    key = proxy_second_round(desk)
    assert dict(desk.store.read("SELECT * FROM msg_messages WHERE key=?", (key,))[0])["state"] == "pending"
    monkeypatch.setattr(oc_seat, "wait_any", lambda *a, **kw: pytest.fail(
        "A follow-up with a mail_key must never fall back to a bare wait_any"))
    assert proxy_collect(cfg, desk, "--collect", "--max", "0") == 2
    assert proxy_round_answers(desk) == []
    assert desk.store.read("SELECT state FROM desk_proxy_rounds WHERE round_num=2")[0]["state"] == "dispatched"


@pytest.mark.parametrize("state", ["returned", "held"])
def test_t1c_wo5_terminal_followup_mail_states_fail_loudly(cfg, desk, monkeypatch, state):
    import oc_seat
    seed_run(desk, PROXY_RUN)
    proxy_mailbox(desk)
    proxy_first_round(desk)
    key = proxy_second_round(desk)
    with desk.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state=?, why='fixture' WHERE key=?", (state, key))
    monkeypatch.setattr(oc_seat, "wait_any", lambda *a, **kw: pytest.fail(
        "A follow-up with a mail_key must never fall back to a bare wait_any"))
    assert proxy_collect(cfg, desk, "--collect", "--max", "0") == 3
    assert proxy_round_answers(desk) == []
    assert desk.store.read("SELECT state FROM desk_proxy_rounds WHERE round_num=2")[0]["state"] == "dispatched"


def test_t1c_wo5_delivered_followup_without_its_turn_never_collects_the_stale_round(cfg, desk, monkeypatch):
    import oc_client
    import oc_seat
    import seat_turn
    from types import SimpleNamespace
    seed_run(desk, PROXY_RUN)
    proxy_mailbox(desk)
    proxy_first_round(desk)
    key = proxy_second_round(desk)
    with desk.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='delivered', native_message_id='msg_round2',"
                   " delivered_at=? WHERE key=?", (NOW, key))
    stale = {"id": "msg_a1", "type": "assistant", "content": [{"type": "text", "text": (
        "```yaml\nanswers: [{n: 1, status: answered, answer: 'STALE ROUND ONE', leads: []}]\n```")}]}
    fresh = {"id": "msg_a2", "type": "assistant", "content": [{"type": "text", "text": (
        "```yaml\nanswers: [{n: 1, status: answered, answer: 'FRESH ROUND TWO', leads: []}]\n```")}]}
    history = [{"id": "msg_u1", "type": "user", "text": "round one"}, stale,
               {"id": "msg_round2", "type": "user", "text": "round two"}, fresh,
               {"type": "idle", "outcome": "succeeded"}]
    monkeypatch.setattr(seat_turn, "turn_end", lambda sid, **kw: SimpleNamespace(phase="done"))
    monkeypatch.setattr(oc_seat, "wait_any", lambda *a, **kw: pytest.fail(
        "A follow-up with a mail_key must never fall back to a bare wait_any"))
    # Delivered in the mailbox but its own turn is not in the history yet: no stale Round 1 words.
    monkeypatch.setattr(oc_client, "oc_messages", lambda sid, *a, **kw: history[:2])
    assert proxy_collect(cfg, desk, "--collect", "--max", "0") == 2
    assert proxy_round_answers(desk) == []
    # The promoted turn appears: only its reply is recorded.
    monkeypatch.setattr(oc_client, "oc_messages", lambda sid, *a, **kw: history)
    assert proxy_collect(cfg, desk, "--collect", "--max", "0") == 0
    stored = [row["answer_text"] for row in proxy_round_answers(desk)]
    assert stored == ["FRESH ROUND TWO"] and "STALE ROUND ONE" not in " ".join(stored)
    run = dict(desk.store.read("SELECT * FROM desk_runs WHERE run_id=?", (PROXY_RUN,))[0])
    assert run["proxy_round_completed"] == 2


def test_t1c_wo5_claude_followup_waits_for_its_own_receipt(cfg, desk, monkeypatch):
    import oc_claude
    run = PROXY_RUN + "-claude"
    seed_run(desk, run)
    proxy_mailbox(desk)
    proxy_first_round(desk, run, session=PROXY_CC, mid="00000000-0000-4000-8000-0000000000c2",
                      receipt="accepted")
    key = proxy_second_round(desk, run, session=PROXY_CC, mid="mid-round-2")
    with desk.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='delivered', native_message_id='mid-r2' WHERE key=?", (key,))

    class Host:
        completed = False
        calls = []

        def call(self, verb, **kwargs):
            assert verb == "receipt"
            self.calls.append(dict(kwargs))
            return {"message_uuid": kwargs["message_uuid"], "completed": self.completed,
                    "results": [{"origin": "user", "result": (
                        "```yaml\nanswers: [{n: 1, status: answered, "
                        "answer: 'FRESH CLAUDE ROUND TWO', leads: []}]\n```")}]}

    host = Host()
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **kw: host)
    assert proxy_collect(cfg, desk, "--collect", "--max", "0", run=run) == 2
    assert host.calls[0] == {"execution_id": PROXY_CC, "message_uuid": "mid-r2", "wait": False}
    assert proxy_round_answers(desk, run) == []
    host.completed = True
    assert proxy_collect(cfg, desk, "--collect", "--max", "0", run=run) == 0
    assert [row["answer_text"] for row in proxy_round_answers(desk, run)] == ["FRESH CLAUDE ROUND TWO"]


@pytest.mark.parametrize("phase,input_id", [
    ("done", "msg_u1"), ("done", "msg_round2"), ("attention", "msg_u1"),
])
def test_c2_wo1_collect_round_two_waits_for_its_idle_not_a_cached_card(
        cfg, desk, monkeypatch, phase, input_id):
    import oc_client
    import seat_turn
    seed_run(desk, PROXY_RUN)
    proxy_mailbox(desk)
    proxy_first_round(desk)
    key = proxy_second_round(desk)
    with desk.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='delivered', native_message_id='msg_round2'"
                   " WHERE key=?", (key,))
    history = [
        {"id": "msg_u1", "type": "user", "text": "round one"},
        {"id": "msg_a1", "type": "assistant", "content": [{"type": "text", "text": (
            "```yaml\nanswers: [{n: 1, status: answered, answer: 'STALE ROUND ONE', leads: []}]\n```")}]},
        {"type": "idle", "outcome": "succeeded"},
        {"id": "msg_round2", "type": "user", "text": "round two"},
        {"id": "msg_step2", "type": "assistant", "content": [
            {"type": "text", "text": (
                "```yaml\nanswers: [{n: 1, status: answered, answer: 'UNFINISHED ROUND TWO', leads: []}]\n```")},
            {"type": "tool", "name": "read", "state": {"status": "running"}},
        ]},
    ]
    monkeypatch.setattr(oc_client, "oc_messages", lambda sid: history)
    monkeypatch.setattr(seat_turn, "turn_end", lambda sid: seat_turn.TurnEnd(
        phase, evidence={"input_id": input_id}))
    assert proxy_collect(cfg, desk, "--collect", "--max", "0") == 2
    assert proxy_round_answers(desk) == []
    assert desk.store.read("SELECT proxy_round_completed FROM desk_runs WHERE run_id=?",
                           (PROXY_RUN,))[0]["proxy_round_completed"] == 1


@pytest.mark.parametrize("active", [None, {}])
@pytest.mark.parametrize("later_turn", [False, True])
def test_c2_wo1_unknown_card_and_empty_active_never_complete_an_open_input(
        monkeypatch, active, later_turn):
    import oc_client
    import seat_turn
    history = [
        {"id": "msg_round2", "type": "user", "text": "round two"},
        {"id": "msg_step2", "type": "assistant", "content": [{"type": "text", "text": "Still working."}]},
    ]
    if later_turn:
        history.extend([
            {"id": "msg_u3", "type": "user", "text": "round three"},
            {"id": "msg_a3", "type": "assistant", "content": [{"type": "text", "text": "Later reply."}]},
            {"type": "idle", "outcome": "succeeded"},
        ])
    monkeypatch.setattr(oc_client, "oc_messages", lambda sid: history)
    monkeypatch.setattr(seat_turn, "turn_end", lambda sid: seat_turn.TurnEnd("unknown"))
    monkeypatch.setattr(oc_client, "oc_get", lambda path: active)
    result = []
    assert oc_desk._wait_for_proxy_turn_input(
        PROXY_SES, "msg_round2", deadline=time.monotonic(), result_text=result) == 2
    assert result == []


@pytest.mark.parametrize("outcome,has_assistant,expected", [
    ("succeeded", True, 0), ("failed", True, 4), ("interrupted", True, 4),
    ("succeeded", False, 4), ("unknown", True, 2),
])
def test_c2_wo1_closing_idle_controls_only_round_two_answers(
        cfg, desk, monkeypatch, outcome, has_assistant, expected):
    import oc_backend
    import oc_client
    import seat_turn
    seed_run(desk, PROXY_RUN)
    proxy_mailbox(desk)
    proxy_first_round(desk)
    key = proxy_second_round(desk)
    with desk.store.write("msg") as tx:
        tx.execute("UPDATE msg_messages SET state='delivered', native_message_id='msg_round2'"
                   " WHERE key=?", (key,))
    history = [
        {"id": "msg_u1", "type": "user", "text": "round one"},
        {"id": "msg_a1", "type": "assistant", "content": [{"type": "text", "text": "STALE ROUND ONE"}]},
        {"type": "idle", "outcome": "succeeded"},
        {"id": "msg_round2", "type": "user", "text": "round two"},
    ]
    final = "```yaml\nanswers: [{n: 1, status: answered, answer: 'FRESH ROUND TWO', leads: []}]\n```"
    if has_assistant:
        history.extend([
            {"id": "msg_a2", "type": "assistant", "content": [{"type": "text", "text": final}]},
            {"id": "msg_empty2", "type": "assistant", "content": []},
        ])
    idle = {"type": "idle", "outcome": outcome}
    if outcome in ("failed", "interrupted"):
        idle["error"] = {"message": "The second turn failed or was interrupted."}
    history.extend([
        idle,
        {"id": "msg_u3", "type": "user", "text": "round three"},
        {"id": "msg_a3", "type": "assistant", "content": [],
         "error": {"message": "An unrelated later turn failed."}},
        {"type": "idle", "outcome": "failed"},
    ])
    monkeypatch.setattr(oc_client, "oc_messages", lambda sid: history)
    monkeypatch.setattr(seat_turn, "turn_end", lambda sid: seat_turn.TurnEnd(
        "done", evidence={"input_id": "msg_u1"}))
    result = []
    rc = oc_desk._wait_for_proxy_turn_input(
        PROXY_SES, "msg_round2", deadline=time.monotonic(), result_text=result)
    assert rc == expected
    assert result == ([final] if expected == 0 else [])
    # The CLI preserves its existing non-timeout wait failure mapping to exit 1.
    cli_expected = 1 if expected == oc_backend.EXIT_ATTENTION else expected
    assert proxy_collect(cfg, desk, "--collect", "--max", "0") == cli_expected
    assert [row["answer_text"] for row in proxy_round_answers(desk)] == (
        ["FRESH ROUND TWO"] if expected == 0 else [])
    assert [row["answer_text"] for row in proxy_round_answers(desk, number=1)] == [""]
    assert desk.store.read("SELECT proxy_round_completed FROM desk_runs WHERE run_id=?",
                           (PROXY_RUN,))[0]["proxy_round_completed"] == (2 if expected == 0 else 1)
