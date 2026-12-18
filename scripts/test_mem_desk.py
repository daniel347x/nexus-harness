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
    return {"default": {"bar": [1, 2], "grill": "auto"}, "programs": {}, "fresh_days": 30, "now_ms": NOW, **extra}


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
    assert not records.evaluate(draft, db, modes(default={"bar": [1], "grill": "auto"})).allowed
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
    from engine.desk import schema as desk_schema
    from engine.state import schema as state_schema
    from engine.store import Store

    mode_db = tmp_path / "modes-store.sqlite3"
    mode_store = Store.open(mode_db, create=True)
    try:
        state_schema.ensure(mode_store)
        desk_schema.ensure(mode_store)
        with mode_store.write("desk") as tx:
            tx.execute("INSERT INTO desk_modes VALUES ('default', '[1]', 'required', 'ses_primary', ?)", (NOW,))
        assert records.load_modes({"engine_store_path": str(mode_db)})["default"]["bar"] == [1]
    finally:
        mode_store.close()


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
        "workflowy": {"permission_page": "[ap:9CZAZP]", "desk_page": "[ap:DGIFE2]", "working_parent": "[ap:U3KYEY]"},
        "seats": {"desk": {"model": "openai/gpt-6-sol", "effort": "xhigh", "context_target": 0.6},
                  "proxy": {"model": "openai/gpt-6-sol", "effort": "high", "context_target": 0.6}}}


DESK_ENV = {"OPENCODE_SESSION_ID": "ses_desk"}
PRIMARY_ENV = {"OPENCODE_SESSION_ID": "ses_primary"}
DESK_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "openai/gpt-6-sol": {"family": "openai"},
        "deepseek/deepseek-4.1": {"family": "deepseek"},
    },
    "rules": {"no_chinese": ["deepseek", "qwen", "glm"]},
}


def caller(category="terminal", run=None):
    return lambda: {"category": category, "run": run, "labels": {}, "identity": {"label": "test caller"}}


def args(*words):
    return oc_desk.build_parser().parse_args(words)


def _insert_desk_message(store, *, key, kind="notice", sender="ses_asker", to="role:desk",
                         passed_to="ses_desk", passed_seq=1, body="Use the database?", created_at=NOW / 1000):
    with store.write("state") as tx:
        cur = tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, record, reply_to, supersedes, carry_of,
                wake, delivery, created_at, state,
                passed_to, native_id, generation, claim_pid, claim_start, claim_boot,
                claims, rang_on, marked_at, passed_at, passed_seq,
                replied_at, reply_error, refused_at, refused_why, returned_why, body_dropped_at
            ) VALUES (
                ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL,
                'now', 'queue', ?, 'passed',
                ?, 'nat-1', 1, NULL, NULL, NULL,
                1, NULL, ?, ?, ?,
                NULL, NULL, NULL, NULL, NULL, NULL
            )""",
            (key, kind, sender, to, body, created_at, passed_to, created_at, created_at, passed_seq),
        )
        return int(cur.lastrowid)


@pytest.fixture
def desk(cfg):
    """A private live Desk v4 store at cfg['engine_store_path']; the CLI opens the same file."""
    from engine import identity
    from engine.desk import Desk
    from engine.state import VALID_EXTENSION_INTERFACES, cutover, programs as state_programs
    from engine.store import Store

    store = Store.open(cfg["engine_store_path"], create=True)
    exts = identity.load_extension_fillers()
    required_schemas = {"state", "desk"}
    for iface in VALID_EXTENSION_INTERFACES:
        for piece, _hook in exts.hooks_for(iface):
            required_schemas.update(exts.store_modules_for(piece, iface))
    for schema_name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        if schema_name in required_schemas:
            ensure_fn(store)
    with store.write("state") as tx:
        for sid, role, seat, holds, prog in (
            ("ses_primary", "manager", "role:primary", 1, None),
            ("ses_inbox", "inbox", "role:inbox", 1, None),
            ("ses_desk", "desk", "role:desk", 1, None),
            ("ses_asker", "conductor", None, 0, None),
            ("ses_prog_aa", "conductor", "program:[ap:PROGAA]", 1, "[ap:PROGAA]"),
            ("ses_prog_31", "conductor", "program:[ap:31RYU5]", 1, "[ap:31RYU5]"),
        ):
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, program, program_kind, seat, holds_seat, close_on_done, covered_seq, started_at)
                   VALUES (?, 'opencode', ?, ?, ?, ?, ?, 0, 0, ?)""",
                (sid, role, prog, "program" if prog else "freestanding", seat, holds, NOW / 1000),
            )
        for prog_id, title in (("[ap:PROGAA]", "Fixture program AA"), ("[ap:31RYU5]", "Fixture program 31")):
            state_programs.birth(
                tx,
                id=prog_id,
                kind="full",
                title=title,
                started_by="ses_primary",
                excluded_families=[],
                env=PRIMARY_ENV,
                now=NOW / 1000,
            )
    with store.write("desk") as tx:
        tx.execute(
            "INSERT INTO desk_modes (scope, bar_json, grill_mode, set_by, set_at_ms) VALUES (?, ?, ?, ?, ?)",
            ("default", "[1, 2]", "auto", "ses_primary", NOW),
        )
    opened = Desk(store, ensure_schema=False)
    opened._test_refs = {}
    opened._test_seq = 0
    yield opened
    store.close()


def seed_run(desk, run="DK-20261202-110000", refs=("B1.1",), *, program="[ap:PROGAA]", kind="notice"):
    desk._test_seq = getattr(desk, "_test_seq", 0) + 1
    m1_id = _insert_desk_message(
        desk.store,
        key=f"desk-run:{run}",
        kind="notice",
        sender="ses_primary",
        to="ses_desk",
        passed_to="ses_desk",
        passed_seq=desk._test_seq,
        body=f"Desk run {run}",
    )
    items = []
    with desk.store.write("desk") as tx:
        tx.execute(
            """INSERT INTO desk_runs
               (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported)
               VALUES (?, 'Desk-001', 'ses_desk', 'ses_primary', 'open', ?, ?, 0)""",
            (run, m1_id, NOW / 1000),
        )
    for n, ref in enumerate(refs, 1):
        desk._test_seq += 1
        mid = _insert_desk_message(
            desk.store,
            key=f"desk-item:{run}:{ref}:{desk._test_seq}",
            kind=kind,
            sender="ses_asker",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=desk._test_seq,
            body="Use the database?",
        )
        with desk.store.write("desk") as tx:
            tx.execute(
                """INSERT INTO desk_run_items
                   (run_id, root_message_id, source_message_id, state, exit)
                   VALUES (?, ?, ?, 'open', NULL)""",
                (run, mid, mid),
            )
        desk._test_refs[(run, ref)] = mid
        items.append({"ref": ref, "root_message_id": mid, "program": program, "sender": "Fixture caller",
                      "inbox_n": n, "text": "Use the database?", "at": records.iso(NOW)})
    return items


def seed_ruling(desk, run="DK-20261202-110000", ref="B1.1", outcome="settled", *,
                title="One database authority", show_dan=False, program="[ap:PROGAA]"):
    """One committed ruling through the real Desk v4 transaction, with no evaluation round trip."""
    root_id = desk._test_refs[(run, ref)]
    payload = {"outcome": outcome, "state": "active", "title": title, "question": "Use the database?",
               "ruling": "Use the database state.", "recommend": "Use the database state.",
               "waiting": {"what": "the ruling", "critical": False},
               "gate1": {"hard_to_reverse": False, "surprising_without_context": False,
                         "real_tradeoff": False, "why": "A bounded reversible decision."},
               "undoable": True, "show_dan": show_dan, "bar": [1, 2], "bar_met": True,
               "notes": [], "rests_on": [], "grill": {"used": False, "rounds": 0},
               "see_also": [program], "program_ap": program,
               "item": {"ref": ref, "root_message_id": root_id, "inbox_n": 1, "program": program,
                        "from": "Fixture caller"}}
    if outcome in records.TO_PROGRAM:
        deliver = "to-program"
        message_text = "Desk-001 rules, under [ap:9CZAZP]\nDone."
    elif outcome == "to-manager":
        deliver = "to-manager"
        message_text = "Desk-001 asks, under [ap:9CZAZP]\nQuestion."
    else:
        deliver = "recorded"
        message_text = None
    ruling, _, _ = desk.commit_ruling(
        run,
        root_id,
        payload,
        deliver=deliver,
        message_text=message_text,
        caller="ses_desk",
        env=DESK_ENV,
        now=NOW / 1000,
    )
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
    lines = oc_desk.first_message("DK-1", "Desk-001", "cc-fake", [], cfg, modes(),
                                  desk_page="Desk instructions.").splitlines()
    assert lines[lines.index("Permission page: [ap:9CZAZP]") + 1].startswith(f"Desk page: {desk_page} ")


def test_first_message_carries_the_desk_page_verbatim_or_a_loud_notice(cfg):
    """Every run gets Dan's standing instructions inside its first message; an unreadable page refuses fail-closed."""
    cfg["workflowy"]["desk_page"] = "[ap:DGIFE2]"
    page = "## FIRST, ABOVE EVERYTHING\nveto side channels and brittle algorithms"
    carried = oc_desk.first_message("DK-1", "Desk-001", "cc-fake", [], cfg, modes(), desk_page=page)
    assert "## THE DESK PAGE [ap:DGIFE2], verbatim: Dan's standing instructions. Read all of it before you decide anything." in carried
    assert "Engine Room Destination" not in carried
    assert "Destination 2" not in carried
    assert page in carried
    assert carried.index(page) < carried.index("Horizon")
    with pytest.raises(oc_desk.DeskError) as exc_info:
        oc_desk.desk_page_text(cfg, read_desk_page=lambda _handle: "")
    assert exc_info.value.code == "desk_page_unreadable"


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

def test_run_dry_run_writes_nothing(cfg, desk, capsys, monkeypatch):
    import oc_client

    mid = _insert_desk_message(desk.store, key="dry-run:item:1", body="A harmless hand question.")
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: pytest.fail("dry run must not launch"))

    assert oc_desk.cmd_run(
        args("run", "--from-messages", f"M-{mid}", "--dry-run"),
        cfg,
        desk=desk,
        read_desk_page=lambda _h: "Standing Desk instructions.",
        conversation=lambda _cfg, _progs: "FEED",
    ) == 0
    output = capsys.readouterr().out
    assert "DK-dry-run" in output and "Desk-dry-run" in output
    assert not Path(cfg["state_dir"]).exists()
    assert desk.store.read("SELECT COUNT(*) FROM desk_runs")[0][0] == 0


def test_run_first_message_carries_the_conversation_and_saves_what_the_desk_saw(
        cfg, desk, capsys, monkeypatch):
    import oc_client

    mid = _insert_desk_message(desk.store, key="run-feed:item:1", body="Should the Desk start in shadow mode?")
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_desk_fake"})

    assert oc_desk.cmd_run(
        args("run", "--from-messages", f"M-{mid}", "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        read_desk_page=lambda _h: "Standing Desk instructions.",
        conversation=lambda _cfg, _progs: "FEED WORDS",
        catalog=DESK_CATALOG,
        now=NOW / 1000,
    ) == 0
    run = desk.store.read("SELECT * FROM desk_runs")[0]
    m1 = desk.store.read("SELECT body FROM messages WHERE id = ?", (run["m1_message_id"],))[0]["body"]
    assert "FEED WORDS" in m1 and "Your own id for helper --parent-seat: ses_desk_fake" in m1
    assert desk.store.read("SELECT COUNT(*) FROM desk_run_items")[0][0] == 1
    directory = oc_desk.run_dir(cfg, run["run_id"])
    assert not (directory / "run.json").exists() and not (directory / "cards.json").exists()


def test_wo4_cmd_cards_excludes_wiped_in_text_and_json(cfg, desk, capsys):
    states = (("answered", "close"), ("confirmed", "confirm"), ("overruled", "overrule"), ("wiped", "wipe"))
    refs = tuple(f"B1.{n}" for n in range(1, len(states) + 2))
    seed_run(desk, refs=refs)
    rulings = {"active": seed_ruling(desk, ref=refs[0], outcome="to-dan")}
    for index, (state, command) in enumerate(states, 1):
        rulings[state] = seed_ruling(desk, ref=refs[index], outcome="to-dan")
    for state, command in states:
        desk.record_fate(rulings[state]["id"], command, caller="ses_primary", actor_kind="manager",
                         env=PRIMARY_ENV, now=(NOW + 1000) / 1000)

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


# ---------------------------------------------------------------- Desk v4 Grill Me (--collect via Room.answers_for)
# Pre-D2 proxy-table / seat_turn / _wait_for_proxy_turn_input tests were retired with Unit 8's deletion of
# desk_proxy_rounds/desk_proxy_answers and seat_turn; full Grill Me ask/ring/answer coverage also lives in
# scripts/test_engine_desk_runs.py::test_grill_rounds_ask_and_answers_for.

PROXY_RUN = "DK-20261210-120000"
PROXY_SES = "ses_grill_fixture"


def _seed_grill_session(desk, sid=PROXY_SES):
    with desk.store.write("state") as tx:
        tx.execute(
            """INSERT OR IGNORE INTO sessions
               (id, engine, role, program, program_kind, seat, holds_seat, close_on_done, covered_seq, started_at)
               VALUES (?, 'opencode', 'desk-grill', NULL, 'freestanding', NULL, 0, 0, 0, ?)""",
            (sid, NOW / 1000),
        )


def _send_grill_round(desk, round_num, *, run=PROXY_RUN, sid=PROXY_SES):
    _seed_grill_session(desk, sid)
    mail = oc_desk.Mail(desk.store)
    ask_msg, _ = mail.send(
        kind="ask",
        key=f"grill:{run}:{round_num}",
        to=sid,
        delivery="queue",
        body=f"Round {round_num} questions.",
        env=DESK_ENV,
        now=(NOW + round_num * 1000) / 1000,
    )
    return int(ask_msg["id"])


def _answer_grill_round(desk, ask_id, body, *, key, sid=PROXY_SES):
    mail = oc_desk.Mail(desk.store)
    ans_msg, _ = mail.send(
        kind="answer",
        key=key,
        reply_to=ask_id,
        delivery="queue",
        body=body,
        env={"OPENCODE_SESSION_ID": sid},
        now=(NOW + 10_000) / 1000,
    )
    return int(ans_msg["id"])


def test_grill_collect_unanswered_round_returns_two(cfg, desk, capsys):
    seed_run(desk, PROXY_RUN)
    ask_id = _send_grill_round(desk, 1)
    rc = oc_desk.cmd_ask_proxy(
        args("ask-proxy", "--run", PROXY_RUN, "--collect", "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        now=NOW / 1000,
    )
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["answered"] is False and payload["ask_message_id"] == ask_id and payload["answers"] == []


def test_grill_collect_round_two_never_collects_stale_round_one(cfg, desk, db, capsys):
    seed_run(desk, PROXY_RUN)
    ask1 = _send_grill_round(desk, 1)
    _answer_grill_round(
        desk,
        ask1,
        "```yaml\nanswers: [{n: 1, status: answered, answer: 'STALE ROUND ONE', quote: '" + WORDS + "', ref: '" + REF + "'}]\n```",
        key=f"grill-ans:{PROXY_RUN}:1",
    )
    ask2 = _send_grill_round(desk, 2)
    round_dir = oc_desk.run_dir(cfg, PROXY_RUN) / "rounds"
    round_dir.mkdir(parents=True, exist_ok=True)
    round2 = {"round": 2, "program": "[ap:PROGAA]", "context": "Round 2", "bar": [1, 2],
              "questions": [{"n": 1, "q": "Did Dan choose?", "recommended": "Yes."}]}
    (round_dir / "round-2.yaml").write_text(formats._dump(round2), encoding="utf-8")

    # Round 2 has no answer yet: returns 2 and never surfaces Round 1's stale answer.
    rc = oc_desk.cmd_ask_proxy(
        args("ask-proxy", "--run", PROXY_RUN, "--collect", "--json"),
        cfg,
        desk=desk,
        db=db,
        caller="ses_desk",
        env=DESK_ENV,
        now=NOW / 1000,
    )
    assert rc == 2
    unanswered = json.loads(capsys.readouterr().out)
    assert unanswered["round"] == 2 and unanswered["answered"] is False and unanswered["ask_message_id"] == ask2

    # Once Round 2's answer arrives, only Round 2's verified reply is collected.
    _answer_grill_round(
        desk,
        ask2,
        "```yaml\nanswers: [{n: 1, status: answered, answer: 'FRESH ROUND TWO', quote: '" + WORDS + "', ref: '" + REF + "'}]\n```",
        key=f"grill-ans:{PROXY_RUN}:2",
    )
    rc = oc_desk.cmd_ask_proxy(
        args("ask-proxy", "--run", PROXY_RUN, "--collect", "--json"),
        cfg,
        desk=desk,
        db=db,
        caller="ses_desk",
        env=DESK_ENV,
        now=NOW / 1000,
    )
    assert rc == 0
    collected = json.loads(capsys.readouterr().out)
    assert collected["round"] == 2 and collected["answered"] is True
    assert "FRESH ROUND TWO" in collected["view"] and "STALE ROUND ONE" not in collected["view"]
    assert collected["answers"][0]["verified"] is True
    assert collected["grill"] == {"used": True, "proxy_session": PROXY_SES, "rounds": 2}
