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
import oc_client
import oc_desk
import oc_steer


@pytest.fixture(autouse=True)
def _offline_instruction_entries(monkeypatch):
    """Keep the native PUT leaf private beside the existing native-create fakes."""
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))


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


# ------------------------------------------------------------------ S4URTW rev 2 failing-first proofs (Tests 4-9)


def _extract_m1_item_payloads(m1_text: str) -> list[dict]:
    out = []
    for line in m1_text.splitlines():
        if line.startswith('{"root_message_id":'):
            out.append(json.loads(line))
    return out


def _seed_relayed_desk_item(
    desk,
    *,
    root_key: str,
    root_body: str | None,
    relay_key: str,
    relay_body: str | None,
    root_kind: str = "notice",
    root_sender: str = "ses_asker",
    seq_base: int = 100,
) -> tuple[int, int]:
    """Create a real root message passed to role:inbox and relay it to role:desk via Desk.record_inbox_relay."""
    root_id = _insert_desk_message(
        desk.store,
        key=root_key,
        kind=root_kind,
        sender=root_sender,
        to="role:inbox",
        passed_to="ses_inbox",
        passed_seq=seq_base,
        body=root_body,
    )
    rel = desk.record_inbox_relay(
        "role:desk",
        [root_id],
        key=relay_key,
        body=relay_body,
        caller="ses_inbox",
        env={"OPENCODE_SESSION_ID": "ses_inbox"},
        now=(NOW + seq_base * 1000) / 1000,
    )
    src_id = int(rel["relay_message_id"])
    # Mark the relay message passed to ses_desk (same state produced by MailWorker on role:desk delivery).
    with desk.store.write("state") as tx:
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = 'ses_desk', passed_at = ?, passed_seq = ? WHERE id = ?",
            ((NOW + seq_base * 1000 + 500) / 1000, seq_base + 1, src_id),
        )
    return root_id, src_id


def _read_body_via_real_oc_room(db_path: str, mid: int, capsys) -> str:
    import oc_room

    capsys.readouterr()
    rc = oc_room.main(["mail", f"M-{mid}", "--body", "--db", str(db_path)])
    assert rc == 0
    out = capsys.readouterr().out
    # Line 1 is _format_mail_row(data); everything after the first newline (minus print's trailing \n) is the exact body.
    assert "\n" in out
    body = out.partition("\n")[2]
    assert body.endswith("\n")
    return body[:-1]


def test_first_message_oversized_single_item_bounds_m1_preserves_horizon_and_feed_and_points_to_room(
    cfg, desk, capsys, monkeypatch
):
    """S4URTW §6.3 Test 4: 200 KB UTF-8 root + Inbox relay bounds M1 <= 176 KB, preserves Horizon/feed, retrieves verbatim via oc_room.main, and distinguishes empty/null from Room errors."""
    import oc_client
    from engine.room import Room

    # Ensure Horizon file exists so M1 emits an active Horizon path.
    horizon_path = Path(cfg["nexus_data"]) / "memory" / "horizon.md"
    horizon_path.parent.mkdir(parents=True, exist_ok=True)
    horizon_path.write_text("# Horizon\nStay focused.\n", encoding="utf-8")

    # 200,000+ UTF-8 bytes with multibyte chars and JSON-escaped sequences.
    chunk = 'Addition source: [ap:BIG001] 🧭 Multibyte — item · "quoted" \\ path\n'
    repeat_n = (200_500 // len(chunk.encode("utf-8"))) + 1
    big_root_body = (chunk * repeat_n) + "END_SENTINEL_200KB_TAIL"
    big_root_bytes = len(big_root_body.encode("utf-8"))
    assert big_root_bytes > 200_000

    relay_body = (
        "Inbox relay summary · wfsize growth alert — 16.9 MB added; "
        'see "reports/2026-12-18.json" and check retained dev roots.\n'
    ) * 7
    assert 600 < len(relay_body.encode("utf-8")) < 1200

    root_id, src_id = _seed_relayed_desk_item(
        desk,
        root_key="wfsize:report:oversized-1",
        root_body=big_root_body,
        relay_key="wfsize-oversized-1",
        relay_body=relay_body,
        seq_base=200,
    )
    desk_page = "## STANDING DESK INSTRUCTIONS\n" + ("Keep every item and human context.\n" * 600)
    feed_text = "## Dan's recent conversation with the Manager\n" + ("Dan: Do it right — no side channels.\n" * 800)

    # 1. Dry-run check.
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: pytest.fail("dry run must not launch"))
    rc_dry = oc_desk.cmd_run(
        args("run", "--from-messages", f"M-{src_id}", "--dry-run", "--json"),
        cfg,
        desk=desk,
        read_desk_page=lambda _h: desk_page,
        conversation=lambda _c, _p: feed_text,
    )
    assert rc_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    dry_m1 = dry_out["message"]

    # 2. Live cmd_run check (only native session creator stubbed).
    live_counter = 0

    def _next_oversized_session(**_kw):
        nonlocal live_counter
        live_counter += 1
        return {"id": f"ses_desk_oversized_{live_counter}"}

    monkeypatch.setattr(oc_client, "oc_create_session", _next_oversized_session)
    rc_live = oc_desk.cmd_run(
        args("run", "--from-messages", f"M-{src_id}", "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        read_desk_page=lambda _h: desk_page,
        conversation=lambda _c, _p: feed_text,
        catalog=DESK_CATALOG,
        now=(NOW + 5000) / 1000,
    )
    assert rc_live == 0
    live_out = json.loads(capsys.readouterr().out)
    live_m1 = desk.store.read("SELECT body FROM messages WHERE id = ?", (live_out["m1_message_id"],))[0]["body"]

    for label, m1 in (("dry-run", dry_m1), ("live", live_m1)):
        m1_bytes = len(m1.encode("utf-8"))
        assert m1_bytes <= 176_000, f"{label} M1 was {m1_bytes} B > 176,000"
        assert m1_bytes <= oc_desk.DESK_M1_MAX_BYTES, f"{label} M1 was {m1_bytes} B > {oc_desk.DESK_M1_MAX_BYTES}"
        assert desk_page in m1
        assert f"Horizon: {horizon_path}" in m1
        assert m1.index(desk_page) < m1.index(f"Horizon: {horizon_path}") < m1.index(f"## M-{root_id}")
        assert oc_desk.FEED_HEAD in m1 and feed_text in m1
        assert (
            f"Root body M-{root_id} is NOT inlined in full ({big_root_bytes:,} UTF-8 bytes / "
            f"{len(big_root_body):,} chars; preview only). Read the complete original before ruling: "
            f"oc.sh room mail M-{root_id} --body"
        ) in m1
        assert f"Source relay body M-{src_id} is NOT inlined in full" not in m1
        payloads = _extract_m1_item_payloads(m1)
        assert len(payloads) == 1
        item_json = payloads[0]
        assert item_json["root_message_id"] == root_id
        assert item_json["source_message_id"] == src_id
        assert item_json["body"] is None
        assert item_json["body_complete"] is False
        assert item_json["body_bytes"] == big_root_bytes
        assert item_json["body_chars"] == len(big_root_body)
        assert item_json["body_preview"] and big_root_body.startswith(item_json["body_preview"])
        preview_bytes = len(item_json["body_preview"].encode("utf-8"))
        assert preview_bytes <= oc_desk.DESK_ITEM_PREVIEW_BYTES
        assert item_json["body_omitted_bytes"] == big_root_bytes - preview_bytes
        assert item_json["retrieve_body"] == f"oc.sh room mail M-{root_id} --body"
        assert item_json["source_body"] == relay_body
        assert item_json["source_body_complete"] is True
        assert item_json["source_body_bytes"] == len(relay_body.encode("utf-8"))

    # Zero sidecar body files created under state_dir / desk/runs/.
    assert not (Path(cfg["state_dir"]) / "desk" / "runs").exists()

    # Complete verbatim original retrieval through real oc_room.main!
    assert _read_body_via_real_oc_room(cfg["engine_store_path"], root_id, capsys) == big_root_body
    assert _read_body_via_real_oc_room(cfg["engine_store_path"], src_id, capsys) == relay_body

    # 3. Successful empty/null root and distinct source bodies vs failed Room read.
    for empty_val in ("", None):
        empty_m1 = oc_desk.first_message(
            "DK-empty",
            "Desk-empty",
            "ses_empty",
            [
                {
                    "root_message_id": 901,
                    "source_message_id": 902,
                    "prior_released_run_id": None,
                    "root_message": {"kind": "notice", "sender": "ses_a", "to": "role:inbox", "body": empty_val, "created_at": 1.0},
                    "source_message": {"kind": "steer", "sender": "ses_inbox", "to": "role:desk", "body": empty_val, "created_at": 2.0},
                    "program": None,
                }
            ],
            cfg,
            modes(),
            desk_page="Short Desk page.",
            feed="Short feed.",
        )
        p = _extract_m1_item_payloads(empty_m1)[0]
        assert p["body"] == empty_val
        assert p["body_complete"] is True
        assert p["body_bytes"] == 0 and p["body_chars"] == 0
        assert "retrieve_body" not in p and "body_preview" not in p
        assert p["source_message_id"] == 902
        assert not any(k.startswith("source_body") or k == "retrieve_source_body" for k in p)
        assert "NOT inlined in full" not in empty_m1

    # Failed distinct source read in _preview_batch_items / _compose_m1 fails closed via _room_ok.
    root2, src2 = _seed_relayed_desk_item(
        desk,
        root_key="wfsize:report:src-fail-root",
        root_body="Valid root body",
        relay_key="wfsize-src-fail-relay",
        relay_body="",
        seq_base=220,
    )
    # First confirm empty distinct source succeeds cleanly on --dry-run without source_body* keys.
    rc_empty_src = oc_desk.cmd_run(
        args("run", "--from-messages", f"M-{src2}", "--dry-run", "--json"),
        cfg,
        desk=desk,
        read_desk_page=lambda _h: "Short Desk page.",
        conversation=lambda _c, _p: "Short feed.",
    )
    assert rc_empty_src == 0
    p_empty_src = _extract_m1_item_payloads(json.loads(capsys.readouterr().out)["message"])[0]
    assert p_empty_src["root_message_id"] == root2 and p_empty_src["source_message_id"] == src2
    assert p_empty_src["body"] == "Valid root body" and p_empty_src["body_complete"] is True
    assert not any(k.startswith("source_body") or k == "retrieve_source_body" for k in p_empty_src)

    # Now inject Room failure specifically on distinct source lookup during live _compose_m1.
    orig_room_message = Room.message
    src2_calls = 0

    def _fail_src2_in_compose(self, message_id, *, tx=None):
        nonlocal src2_calls
        if int(str(message_id).removeprefix("M-")) == src2:
            src2_calls += 1
            # Pre-Tx1 reads src2 inside tx; _compose_m1 reads src2 without tx.
            if tx is None:
                return {"ok": False, "code": "not_found", "message": f"message M-{src2} unavailable"}
        return orig_room_message(self, message_id, tx=tx)

    monkeypatch.setattr(Room, "message", _fail_src2_in_compose)
    runs_before = desk.store.read("SELECT COUNT(*) FROM desk_runs")[0][0]
    items_before = desk.store.read("SELECT COUNT(*) FROM desk_run_items")[0][0]
    rc_src_fail = oc_desk.cmd_run(
        args("run", "--from-messages", f"M-{src2}", "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        read_desk_page=lambda _h: "Short Desk page.",
        conversation=lambda _c, _p: "Short feed.",
        catalog=DESK_CATALOG,
        now=(NOW + 9000) / 1000,
    )
    assert rc_src_fail == 1
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["ok"] is False and err_payload["error"]["code"] == "not_found"
    assert desk.store.read("SELECT COUNT(*) FROM desk_runs")[0][0] == runs_before
    assert desk.store.read("SELECT COUNT(*) FROM desk_run_items")[0][0] == items_before


def test_first_message_multi_item_mixed_sizes_inlines_small_items_and_never_starves_trailing_items(
    cfg, desk, capsys, monkeypatch
):
    """S4URTW §6.3 Test 5: 4-item mixed batch (195 KB + three 2.5 KB items) inlines all small items verbatim and preserves order, Horizon, and feed."""
    import oc_client

    horizon_path = Path(cfg["nexus_data"]) / "memory" / "horizon.md"
    horizon_path.parent.mkdir(parents=True, exist_ok=True)
    horizon_path.write_text("# Horizon\nMixed batch.\n", encoding="utf-8")

    huge_unit = 'Big notice row · 🧭 — "escaped" \\ line\n'
    body1 = huge_unit * ((195_000 // len(huge_unit.encode("utf-8"))) + 1)
    small_bodies = [
        f'Small item #{idx} — asks for ruling · "quote {idx}" \\ path\n' + ("Detail — é · " * 145)
        for idx in (2, 3, 4)
    ]
    for sb in small_bodies:
        assert 2_400 <= len(sb.encode("utf-8")) <= 2_700

    ids = [
        _insert_desk_message(desk.store, key="mixed:1", kind="notice", body=body1, passed_seq=301),
        _insert_desk_message(desk.store, key="mixed:2", kind="ask", body=small_bodies[0], passed_seq=302),
        _insert_desk_message(desk.store, key="mixed:3", kind="steer", body=small_bodies[1], passed_seq=303),
        _insert_desk_message(desk.store, key="mixed:4", kind="ask", body=small_bodies[2], passed_seq=304),
    ]
    desk_page = "## DESK PAGE\n" + ("Standing rule — read completely.\n" * 750)  # ~25 KB
    feed_text = "## Dan's recent conversation\n" + ("Dan: Keep small items verbatim — never starve.\n" * 1150)  # ~55 KB

    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_desk_mixed"})
    rc = oc_desk.cmd_run(
        args("run", "--from-messages", ",".join(f"M-{i}" for i in ids), "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        read_desk_page=lambda _h: desk_page,
        conversation=lambda _c, _p: feed_text,
        catalog=DESK_CATALOG,
        now=(NOW + 12_000) / 1000,
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    m1 = desk.store.read("SELECT body FROM messages WHERE id = ?", (out["m1_message_id"],))[0]["body"]

    m1_bytes = len(m1.encode("utf-8"))
    assert m1_bytes <= 176_000, f"mixed-batch M1 was {m1_bytes} B > 176,000"
    assert m1_bytes <= oc_desk.DESK_M1_MAX_BYTES
    assert f"Horizon: {horizon_path}" in m1
    assert m1.index(f"Horizon: {horizon_path}") < m1.index(f"## M-{ids[0]}")
    assert oc_desk.FEED_HEAD in m1 and feed_text in m1

    payloads = _extract_m1_item_payloads(m1)
    assert [p["root_message_id"] for p in payloads] == ids
    assert [p["source_message_id"] for p in payloads] == ids

    # ONLY Item 1 is omitted; Items 2, 3, and 4 are inlined 100% verbatim!
    assert payloads[0]["body"] is None
    assert payloads[0]["body_complete"] is False
    assert payloads[0]["retrieve_body"] == f"oc.sh room mail M-{ids[0]} --body"
    for idx, expected_body in enumerate(small_bodies, start=1):
        assert payloads[idx]["body_complete"] is True
        assert payloads[idx]["body"] == expected_body
        assert "retrieve_body" not in payloads[idx]


def test_first_message_tight_multi_program_feed_rebudgets_cleanly_without_silent_crop(
    cfg, desk, capsys, monkeypatch
):
    """S4URTW §6.3 Test 6: unshrinkable injected feed emits canonical separate-command pointer; shared _select_desk_feed re-selects through real manager_turns across --dry-run and live."""
    import oc_client
    from memory import manager_turns

    desk_page = "## DESK PAGE\n" + ("Standing rule — exact UTF-8 budget.\n" * 700)  # ~25 KB
    big_feed = "HUGE_FEED_SENTINEL_LINE — Dan's context.\n" * 4000  # >165 KB
    assert len(big_feed.encode("utf-8")) > 165_000
    items = [
        {
            "root_message_id": 501,
            "source_message_id": 501,
            "prior_released_run_id": None,
            "root_message": {"kind": "ask", "sender": "program:[ap:PROG1]", "to": "role:desk", "body": "Question one. " * 200, "created_at": 1.0},
            "program": "[ap:PROG1]",
        },
        {
            "root_message_id": 502,
            "source_message_id": 502,
            "prior_released_run_id": None,
            "root_message": {"kind": "ask", "sender": "program:[ap:PROG1]", "to": "role:desk", "body": "Question two. " * 200, "created_at": 2.0},
            "program": "[ap:PROG1]",
        },
    ]

    # Part A: direct first_message with unshrinkable 165 KB injected feed omits feed explicitly (no silent slice!).
    m1_direct = oc_desk.first_message(
        "DK-feed-1",
        "Desk-feed",
        "ses_feed",
        items,
        cfg,
        modes(),
        desk_page=desk_page,
        feed=big_feed,
    )
    m1_direct_bytes = len(m1_direct.encode("utf-8"))
    assert m1_direct_bytes <= 176_000, f"tight-feed M1 was {m1_direct_bytes} B > 176,000"
    assert m1_direct_bytes <= oc_desk.DESK_M1_MAX_BYTES
    assert oc_desk.FEED_HEAD in m1_direct
    assert f"Manager conversation feed omitted from M1 ({len(big_feed.encode('utf-8')):,} UTF-8 bytes exceeded remaining M1 budget)." in m1_direct
    assert "Read directly: oc.sh desk conversation --chars 60000 --sessions 2" in m1_direct
    assert '; for program-specific turns: oc.sh desk conversation --program "[ap:PROG1]"' in m1_direct
    assert "--sessions 2 --program" not in m1_direct
    assert "HUGE_FEED_SENTINEL_LINE" not in m1_direct
    payloads_direct = _extract_m1_item_payloads(m1_direct)
    assert all(p["body_complete"] is True for p in payloads_direct)

    # Part B: real cmd_run (--dry-run AND live with conversation=None) exercises shared _select_desk_feed over real manager_turns.desk_feed.
    # Build synthetic multi-program conversation entries including multibyte prose and a >4,000-char turn clipped by manager_turns.block.
    conv = manager_turns.Conversation(
        key="claude:cc-mgr-tight",
        id="cc-mgr-tight",
        name="Manager-Session-450",
        last_at=NOW,
        copy="live",
        engine="claude",
    )
    entries = []
    # 20 recent turns (~3,000 chars each, including multibyte — / · / 🧭) + 1 long >4,500-char turn + 4 program-specific turns!
    for seq in range(1, 21):
        who = "dan" if seq % 2 == 1 else "manager"
        text = f"Turn {seq} about [ap:PROGAA] [ap:31RYU5] — multibyte · 🧭 prose. " * 60
        entries.append(manager_turns.Entry(conv.name, conv.id, seq, NOW - (30 - seq) * 60_000, who, text))
    # One turn >4,000 chars so manager_turns.block clips it via per_turn=4000 (honest existing contract).
    entries.append(
        manager_turns.Entry(conv.name, conv.id, 21, NOW - 10_000, "dan", ("Long dictated turn — " * 260))
    )
    # Program-mention turns earlier in session for 4 distinct programs.
    prog_handles = ["[ap:PROGAA]", "[ap:31RYU5]", "[ap:PROGCC]", "[ap:PROGDD]"]
    for p_idx, ph in enumerate(prog_handles):
        for k in range(3):
            seq_num = 100 + p_idx * 10 + k
            entries.insert(
                0,
                manager_turns.Entry(
                    conv.name,
                    conv.id,
                    seq_num,
                    NOW - (200 - seq_num) * 60_000,
                    "dan",
                    f"Earlier discussion of {ph} — decision context · " * 80,
                ),
            )

    monkeypatch.setattr(
        manager_turns,
        "conversations",
        lambda **_kw: ([conv], {"live": "on", "sources": ["live"]}),
    )
    monkeypatch.setattr(manager_turns.Reader, "__call__", lambda self, _conv: list(entries))

    # Spy on manager_turns.desk_feed to verify shared _select_desk_feed re-budgeting runs on BOTH --dry-run and live.
    real_desk_feed = manager_turns.desk_feed
    desk_feed_calls: list[dict] = []

    def _spy_desk_feed(progs=(), **kw):
        desk_feed_calls.append({"programs": list(progs), "kwargs": dict(kw)})
        return real_desk_feed(progs, **kw)

    monkeypatch.setattr(manager_turns, "desk_feed", _spy_desk_feed)

    # Create 4 items for the 4 programs from real program sessions, plus a large 90 KB desk_page so default ~108 KB feed triggers _select_desk_feed re-selection!
    from engine.state import programs as state_programs

    with desk.store.write("state") as tx:
        for sid, prog_id, title in (
            ("ses_prog_cc", "[ap:PROGCC]", "Fixture program CC"),
            ("ses_prog_dd", "[ap:PROGDD]", "Fixture program DD"),
        ):
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, program, program_kind, seat, holds_seat, close_on_done, covered_seq, started_at)
                   VALUES (?, 'opencode', 'conductor', ?, 'program', ?, 1, 0, 0, ?)""",
                (sid, prog_id, f"program:{prog_id}", NOW / 1000),
            )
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

    prog_senders = ("ses_prog_aa", "ses_prog_31", "ses_prog_cc", "ses_prog_dd")
    tight_page = "## DESK PAGE\n" + ("Standing Desk instruction — keep human context.\n" * 1850)  # ~90 KB
    tight_ids = [
        _insert_desk_message(
            desk.store,
            key=f"tight-feed:{idx}",
            kind="ask",
            sender=sender_sid,
            body=f"Item {idx} for {ph}: " + ("Please rule on this. " * 250),  # ~5.3 KB each -> 21 KB total
            passed_seq=400 + idx,
        )
        for idx, (ph, sender_sid) in enumerate(zip(prog_handles, prog_senders), start=1)
    ]

    # Dry-run with conversation=None (uses real _select_desk_feed -> manager_turns.desk_feed).
    desk_feed_calls.clear()
    rc_dry = oc_desk.cmd_run(
        args("run", "--from-messages", ",".join(f"M-{i}" for i in tight_ids), "--dry-run", "--json"),
        cfg,
        desk=desk,
        read_desk_page=lambda _h: tight_page,
        conversation=None,
    )
    assert rc_dry == 0
    dry_m1 = json.loads(capsys.readouterr().out)["message"]
    dry_calls = list(desk_feed_calls)

    # Live with conversation=None (uses the exact same _select_desk_feed).
    desk_feed_calls.clear()
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_desk_tight_feed"})
    rc_live = oc_desk.cmd_run(
        args("run", "--from-messages", ",".join(f"M-{i}" for i in tight_ids), "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        read_desk_page=lambda _h: tight_page,
        conversation=None,
        catalog=DESK_CATALOG,
        now=(NOW + 18_000) / 1000,
    )
    assert rc_live == 0
    live_out = json.loads(capsys.readouterr().out)
    live_m1 = desk.store.read("SELECT body FROM messages WHERE id = ?", (live_out["m1_message_id"],))[0]["body"]
    live_calls = list(desk_feed_calls)

    # Both --dry-run and live made the default call followed by the shrunk re-selection call!
    assert len(dry_calls) == 2 and "recent_chars" in dry_calls[1]["kwargs"]
    assert len(live_calls) == 2 and "recent_chars" in live_calls[1]["kwargs"]
    assert dry_calls[1]["programs"] == live_calls[1]["programs"] == prog_handles
    for label, m1 in (("dry-run", dry_m1), ("live", live_m1)):
        m1_bytes = len(m1.encode("utf-8"))
        assert m1_bytes <= 176_000, f"{label} tight-feed M1 was {m1_bytes} B > 176,000"
        assert m1_bytes <= oc_desk.DESK_M1_MAX_BYTES, label
        assert "earlier turns not shown" in m1
        assert "characters not shown" in m1  # proves untouched manager_turns.block per_turn=4000 clipping ran honestly
        payloads = _extract_m1_item_payloads(m1)
        assert [p["root_message_id"] for p in payloads] == tight_ids
        assert all(p["body_complete"] is True for p in payloads)

    # Equal-input parity check: calling _select_desk_feed twice with identical inputs returns byte-identical feed.
    eq_mid = _insert_desk_message(desk.store, key="tight-feed:eq", kind="ask", sender="ses_prog_aa", body="Short ask.", passed_seq=450)
    eq_items = oc_desk._preview_batch_items(oc_desk.Room.over(desk.store), desk.store, [eq_mid])
    f1 = oc_desk._select_desk_feed("DK-eq", "Desk-eq", "ses_eq", eq_items, cfg, modes(), ["[ap:PROGAA]"], desk_page=tight_page)
    f2 = oc_desk._select_desk_feed("DK-eq", "Desk-eq", "ses_eq", eq_items, cfg, modes(), ["[ap:PROGAA]"], desk_page=tight_page)
    assert f1 == f2


def test_cmd_run_compose_m1_fails_closed_on_room_message_error_and_mandatory_frame_overflow(
    cfg, desk, capsys, monkeypatch
):
    """S4URTW §6.3 Test 7: _compose_m1 fails closed on Room.message error (root & distinct source) and on mandatory-frame overflow; Tx 2 never commits so batch stays unclaimed and retryable."""
    import oc_client
    from engine.room import Room

    root_id, src_id = _seed_relayed_desk_item(
        desk,
        root_key="fail-closed:root",
        root_body="Important ask body.",
        relay_key="fail-closed-relay",
        relay_body="Inbox relay note.",
        seq_base=500,
    )
    sess_counter = 0

    def _fake_create(**_kw):
        nonlocal sess_counter
        sess_counter += 1
        return {"id": f"ses_desk_fc_{sess_counter}"}

    monkeypatch.setattr(oc_client, "oc_create_session", _fake_create)
    orig_room_message = Room.message

    # (a1) Room.message(root_id) fails during _compose_m1 (outside tx): MUST refuse, zero desk_runs/desk_run_items/M1!
    def _fail_root_in_compose(self, message_id, *, tx=None):
        if int(str(message_id).removeprefix("M-")) == root_id and tx is None:
            return {"ok": False, "code": "not_found", "message": f"root M-{root_id} missing"}
        return orig_room_message(self, message_id, tx=tx)

    monkeypatch.setattr(Room, "message", _fail_root_in_compose)
    rc_root_err = oc_desk.cmd_run(
        args("run", "--from-messages", f"M-{src_id}", "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        read_desk_page=lambda _h: "Short Desk page.",
        conversation=lambda _c, _p: "Short feed.",
        catalog=DESK_CATALOG,
        now=(NOW + 20_000) / 1000,
    )
    assert rc_root_err == 1
    out_root = json.loads(capsys.readouterr().out)
    assert out_root["ok"] is False and out_root["error"]["code"] == "not_found"
    assert desk.store.read("SELECT COUNT(*) FROM desk_runs")[0][0] == 0
    assert desk.store.read("SELECT COUNT(*) FROM desk_run_items")[0][0] == 0
    assert desk.store.read("SELECT COUNT(*) FROM messages WHERE key LIKE 'desk-run:%'")[0][0] == 0

    # (a2) Room.message(src_id) fails during _compose_m1 (outside tx): MUST refuse, zero Tx 2 rows!
    def _fail_src_in_compose(self, message_id, *, tx=None):
        if int(str(message_id).removeprefix("M-")) == src_id and tx is None:
            return {"ok": False, "code": "unknown_coverage", "message": f"source M-{src_id} unreadable"}
        return orig_room_message(self, message_id, tx=tx)

    monkeypatch.setattr(Room, "message", _fail_src_in_compose)
    rc_src_err = oc_desk.cmd_run(
        args("run", "--from-messages", f"M-{src_id}", "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        read_desk_page=lambda _h: "Short Desk page.",
        conversation=lambda _c, _p: "Short feed.",
        catalog=DESK_CATALOG,
        now=(NOW + 21_000) / 1000,
    )
    assert rc_src_err == 1
    out_src = json.loads(capsys.readouterr().out)
    assert out_src["ok"] is False and out_src["error"]["code"] == "unknown_coverage"
    assert desk.store.read("SELECT COUNT(*) FROM desk_runs")[0][0] == 0
    assert desk.store.read("SELECT COUNT(*) FROM desk_run_items")[0][0] == 0
    assert desk.store.read("SELECT COUNT(*) FROM messages WHERE key LIKE 'desk-run:%'")[0][0] == 0

    # Restore Room.message.
    monkeypatch.setattr(Room, "message", orig_room_message)

    # (b) Mandatory frame overflow (desk_page > DESK_M1_MAX_BYTES): fails closed with m1_budget_exceeded, zero Tx 2 rows, never truncates desk_page!
    giant_page = "P" * (oc_desk.DESK_M1_MAX_BYTES + 4_000)
    rc_overflow = oc_desk.cmd_run(
        args("run", "--from-messages", f"M-{src_id}", "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        read_desk_page=lambda _h: giant_page,
        conversation=lambda _c, _p: "Short feed.",
        catalog=DESK_CATALOG,
        now=(NOW + 22_000) / 1000,
    )
    assert rc_overflow == 1
    out_ov = json.loads(capsys.readouterr().out)
    assert out_ov["ok"] is False and out_ov["error"]["code"] == "m1_budget_exceeded"
    assert desk.store.read("SELECT COUNT(*) FROM desk_runs")[0][0] == 0
    assert desk.store.read("SELECT COUNT(*) FROM desk_run_items")[0][0] == 0
    assert desk.store.read("SELECT COUNT(*) FROM messages WHERE key LIKE 'desk-run:%'")[0][0] == 0

    # Because Tx 2 never committed on any refusal above, the exact same batch remains unclaimed and immediately retryable!
    rc_retry = oc_desk.cmd_run(
        args("run", "--from-messages", f"M-{src_id}", "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        read_desk_page=lambda _h: "Normal Desk page.",
        conversation=lambda _c, _p: "Short feed.",
        catalog=DESK_CATALOG,
        now=(NOW + 23_000) / 1000,
    )
    assert rc_retry == 0
    retry_out = json.loads(capsys.readouterr().out)
    assert retry_out["status"] == "started"
    assert desk.store.read("SELECT COUNT(*) FROM desk_runs")[0][0] == 1
    assert desk.store.read("SELECT COUNT(*) FROM desk_run_items")[0][0] == 1


def test_desk_md_documents_room_retrieval_and_omits_stale_conversation_md():
    """S4URTW §6.3 Test 8: agents/memory/desk.md documents oc.sh room mail & body_complete and deletes stale conversation.md claim."""
    text = (oc_desk.REPO / "agents/memory/desk.md").read_text(encoding="utf-8")
    assert "oc.sh room mail" in text
    assert "body_complete" in text
    assert "conversation.md" not in text


def test_first_message_near_full_relayed_multi_item_batch_reserves_source_metadata_without_spurious_refusal(
    cfg, desk, capsys, monkeypatch
):
    """S4URTW §6.3 Test 9 (Tower blocking obligation): 5-root + 5-distinct-source near-full escaped/multibyte batch succeeds <= 176 KB without spurious m1_budget_exceeded and retrieves all 10 originals via real oc_room.main."""
    import oc_client

    horizon_path = Path(cfg["nexus_data"]) / "memory" / "horizon.md"
    horizon_path.parent.mkdir(parents=True, exist_ok=True)
    horizon_path.write_text("# Horizon\nTower proof.\n", encoding="utf-8")

    desk_page = "## THE DESK PAGE\n" + ("Standing Desk rule — keep all 5 relayed items · no side channels.\n" * 370)  # ~25 KB
    feed_text = "## Dan's recent conversation with the Manager\n" + (
        "Dan: Check all five relayed items — preserve Horizon & Room retrieval · 🧭\n" * 640
    )  # ~50 KB

    # Five distinct non-empty source relay bodies (multibyte UTF-8 + JSON-escaped quotes/backslashes/newlines):
    # src 1..4 are <= 1,500 B raw (eligible for Step 4b full inline); src 5 is > 3,000 B raw (stays omitted + preview!).
    src_bodies = [
        'Relay #1 · 🧭 — tiny summary "ok" \\ done\n' + ("Note 1 — é · " * 35),
        'Relay #2 · 🧭 — summary "check" \\ path\n' + ("Note 2 — é · " * 45),
        'Relay #3 · 🧭 — summary "audit" \\ log\n' + ("Note 3 — é · " * 55),
        'Relay #4 · 🧭 — summary "merge" \\ ref\n' + ("Note 4 — é · " * 65),
        'Relay #5 · 🧭 — long revision memo "strict" \\ detail\n' + ("Long relay memo — é · \"quoted\" \\ line\n" * 80),
    ]
    for s_body in src_bodies[:4]:
        assert 500 < len(s_body.encode("utf-8")) <= 1_500
    assert len(src_bodies[4].encode("utf-8")) > 3_000

    # Four smaller root bodies (with multibyte UTF-8 and JSON escaping); 5th root body calibrated empirically below
    # so that ALL 5 roots WITHOUT source omission metadata land ~100-250 B below DESK_M1_MAX_BYTES (176,000 B)!
    root_bodies_1_to_4 = [
        'Approve merge · rev 2 — "ok" \\ yes?',
        ('Root #2 · 🧭 — "escaped" \\ detail\n' + ("Body two — é · " * 350)),
        ('Root #3 · 🧭 — "escaped" \\ detail\n' + ("Body three — é · " * 800)),
        ('Root #4 · 🧭 — "escaped" \\ detail\n' + ("Body four — é · " * 1400)),
    ]

    # Measure ACTUAL serialized size of the 5-item prompt WITHOUT source metadata to calibrate root #5 empirically
    # (never trusting illustrative arithmetic!).
    probe_root5_prefix = 'Root #5 · 🧭 — large relayed report "quoted" \\ path\n'
    probe_unit = 'Row — é · "val" \\ end\n'
    # Build provisional 5-item list (no source_message attached) to measure exact overhead before root #5 payload.
    probe_items = [
        {
            "root_message_id": 600 + i,
            "source_message_id": 700 + i,
            "prior_released_run_id": None,
            "root_message": {
                "kind": "notice" if i == 5 else "ask",
                "sender": "ses_asker",
                "to": "role:inbox",
                "body": root_bodies_1_to_4[i - 1] if i <= 4 else probe_root5_prefix,
                "created_at": float(NOW / 1000),
            },
            "program": None,
        }
        for i in range(1, 6)
    ]
    base_without_sources = oc_desk.first_message(
        "DK-dry-run",
        "Desk-dry-run",
        "dry-run-session",
        probe_items,
        cfg,
        modes(),
        desk_page=desk_page,
        feed=feed_text,
    )
    base_without_sources_bytes = len(base_without_sources.encode("utf-8"))
    # Each probe_unit serializes in JSON with escaped \" (2 B), \\ (2 B), \n (2 B): measure exact serialized unit delta!
    cap = 176_000
    probe_unit_json_bytes = len(json.dumps(probe_unit, ensure_ascii=False).encode("utf-8")) - 2
    target_root_only_bytes = cap - 150  # ~175,850 B (< 176,000, leaving ~150 B << ~1,800 B source skeletons!)
    need_units = max(1, (target_root_only_bytes - base_without_sources_bytes) // probe_unit_json_bytes)
    root5_body = probe_root5_prefix + (probe_unit * need_units)
    probe_items[4]["root_message"]["body"] = root5_body
    measured_root_only_bytes = len(
        oc_desk.first_message(
            "DK-dry-run",
            "Desk-dry-run",
            "dry-run-session",
            probe_items,
            cfg,
            modes(),
            desk_page=desk_page,
            feed=feed_text,
        ).encode("utf-8")
    )
    # Confirm empirically that all 5 root bodies WITHOUT distinct source metadata fit right below 176,000 B (0 omitted roots!).
    assert cap - 400 <= measured_root_only_bytes <= cap - 50, (
        f"calibrated root-only bytes {measured_root_only_bytes} not in near-full window"
    )

    all_root_bodies = [*root_bodies_1_to_4, root5_body]
    pairs: list[tuple[int, int]] = []
    for idx in range(5):
        r_id, s_id = _seed_relayed_desk_item(
            desk,
            root_key=f"tower-q1:root:{idx + 1}",
            root_body=all_root_bodies[idx],
            relay_key=f"tower-q1-relay-{idx + 1}",
            relay_body=src_bodies[idx],
            root_kind="notice" if idx == 4 else "ask",
            seq_base=600 + idx * 10,
        )
        pairs.append((r_id, s_id))

    from_tokens = ",".join(f"M-{s_id}" for _, s_id in pairs)

    # 1. Dry-run on real Store/Room/Desk/first_message.
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: pytest.fail("dry run must not launch"))
    rc_dry = oc_desk.cmd_run(
        args("run", "--from-messages", from_tokens, "--dry-run", "--json"),
        cfg,
        desk=desk,
        read_desk_page=lambda _h: desk_page,
        conversation=lambda _c, _p: feed_text,
    )
    assert rc_dry == 0
    dry_m1 = json.loads(capsys.readouterr().out)["message"]

    # 2. Live cmd_run on real Store/Room/Mail/Desk (only native session creator stubbed).
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_desk_tower_q1"})
    rc_live = oc_desk.cmd_run(
        args("run", "--from-messages", from_tokens, "--json"),
        cfg,
        desk=desk,
        caller="ses_desk",
        env=DESK_ENV,
        read_desk_page=lambda _h: desk_page,
        conversation=lambda _c, _p: feed_text,
        catalog=DESK_CATALOG,
        now=(NOW + 30_000) / 1000,
    )
    assert rc_live == 0
    live_out = json.loads(capsys.readouterr().out)
    live_m1 = desk.store.read("SELECT body FROM messages WHERE id = ?", (live_out["m1_message_id"],))[0]["body"]

    for label, m1 in (("dry-run", dry_m1), ("live", live_m1)):
        actual_bytes = len(m1.encode("utf-8"))
        assert actual_bytes <= 176_000, f"{label} exceeded cap: {actual_bytes}"
        assert desk_page in m1
        assert f"Horizon: {horizon_path}" in m1
        assert m1.index(f"Horizon: {horizon_path}") < m1.index(f"## M-{pairs[0][0]}")
        assert oc_desk.FEED_HEAD in m1 and feed_text in m1
        assert actual_bytes <= oc_desk.DESK_M1_MAX_BYTES, f"{label} exceeded DESK_M1_MAX_BYTES: {actual_bytes}"

        payloads = _extract_m1_item_payloads(m1)
        assert [(p["root_message_id"], p["source_message_id"]) for p in payloads] == pairs

        # Roots 1..4 inline verbatim; Root 5 cleanly omitted with warning + preview + Room retrieval pointer!
        for idx in range(4):
            assert payloads[idx]["body_complete"] is True
            assert payloads[idx]["body"] == all_root_bodies[idx]
            assert payloads[idx]["source_body_complete"] is True
            assert payloads[idx]["source_body"] == src_bodies[idx]

        p5 = payloads[4]
        r5, s5 = pairs[4]
        assert p5["body"] is None
        assert p5["body_complete"] is False
        assert p5["body_bytes"] == len(root5_body.encode("utf-8"))
        assert p5["body_chars"] == len(root5_body)
        assert p5["body_preview"] and root5_body.startswith(p5["body_preview"])
        assert len(p5["body_preview"].encode("utf-8")) <= oc_desk.DESK_ITEM_PREVIEW_BYTES
        assert p5["body_omitted_bytes"] == p5["body_bytes"] - len(p5["body_preview"].encode("utf-8"))
        assert p5["retrieve_body"] == f"oc.sh room mail M-{r5} --body"
        assert f"Root body M-{r5} is NOT inlined in full" in m1

        assert p5["source_body"] is None
        assert p5["source_body_complete"] is False
        assert p5["source_body_bytes"] == len(src_bodies[4].encode("utf-8"))
        assert p5["source_body_preview"] and src_bodies[4].startswith(p5["source_body_preview"])
        assert len(p5["source_body_preview"].encode("utf-8")) <= oc_desk.DESK_SOURCE_PREVIEW_BYTES
        assert p5["source_body_omitted_bytes"] == p5["source_body_bytes"] - len(p5["source_body_preview"].encode("utf-8"))
        assert p5["retrieve_source_body"] == f"oc.sh room mail M-{s5} --body"
        assert f"Source relay body M-{s5} is NOT inlined in full" in m1

    # 3. Complete original retrieval of ALL 5 roots AND ALL 5 distinct sources through real oc_room.main!
    for idx, (r_id, s_id) in enumerate(pairs):
        assert _read_body_via_real_oc_room(cfg["engine_store_path"], r_id, capsys) == all_root_bodies[idx]
        assert _read_body_via_real_oc_room(cfg["engine_store_path"], s_id, capsys) == src_bodies[idx]
