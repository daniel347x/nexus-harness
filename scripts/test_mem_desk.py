"""Desk tests use only temporary indexes, repositories and injected transports."""
from copy import deepcopy
import json

import pytest

from memory import desk_records as records, formats, store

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
        "session": "Manager-Session-351", "state": state, "meta": meta or {},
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
    assert "overrule DR-20261202-001" in message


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


def test_card_notice_is_pointer_under_transport_bound(db, draft, tmp_path):
    result = records.evaluate(draft, db, modes())
    card = records.build_ruling(draft, result, {"ref": "B0231.1", "program": "[ap:31RYU5]"},
        ruling_id="DR-20261202-001", desk="Desk-014", run="DK-20261202-111830", session="cc-fake", now=NOW)
    card.update(question="A long question " * 100, recommend="A long recommendation " * 100)
    assert len(records.card_notice({"batch": "B0231"}, [card] * 100, 3)) < 1500
    assert "answer: tell the Manager" in records.card_text(card)
    path = tmp_path / "memory"
    path.mkdir()
    (path / "desk-modes.yaml").write_text("default: {bar: [1], grill: required}\n")
    assert records.load_modes(tmp_path)["default"]["bar"] == [1]
