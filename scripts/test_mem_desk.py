"""Desk tests use only temporary indexes, repositories and injected transports."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import threading

import pytest

from memory import desk_records as records, formats, store
from memory.gitwriter import MemoryWriter
from oc_export_git import Repo
import oc_desk
import oc_steer

NOW = 1796211000000
WORDS = "No shadow. Just bring it live."
REF = "h:claude:cc-fake#abcdef12-3456¶0"


@pytest.fixture(autouse=True)
def no_real_conversation(monkeypatch):
    """No test reads real History, transcripts or the host: a run's feed is this fixed text unless a test passes
    its own `conversation`."""
    monkeypatch.setattr(oc_desk, "conversation_feed", lambda cfg, programs: "FEED for " + ",".join(map(str, programs)))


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
    return {"nexus_data": str(repo.path), "state_dir": str(tmp_path / "state"),
        "index_path": str(tmp_path / "index.sqlite3"), "fresh_days": 30,
        "workflowy": {"permission_page": "[ap:9CZAZP]", "working_parent": "[ap:U3KYEY]"},
        "seats": {"desk": {"model": "fake/desk", "effort": "xhigh", "context_target": 0.6},
                  "proxy": {"model": "fake/proxy", "effort": "high", "context_target": 0.6}}}


def caller(category="terminal", run=None):
    return lambda: {"category": category, "run": run, "labels": {}, "identity": {"label": "test caller"}}


def args(*words):
    return oc_desk.build_parser().parse_args(words)


def launch(tmp_path, cfg, *, extra=()):
    item = tmp_path / "item.md"
    item.write_text("Should the Desk start in shadow mode?")
    launches = []

    def start(kind, directory, first, **kwargs):
        launches.append((kind, directory, first("cc-fake"), kwargs))
        assert oc_desk.read_json(directory / "run.json")["session"] == "cc-fake"
        return {"execution_id": "cc-fake"}

    assert oc_desk.cmd_run(args("run", "--item-file", str(item), "--program", "[ap:31RYU5]", *extra),
                           cfg, start_seat=start, caller_details=caller()) == 0
    directory, record = oc_desk.read_run(cfg)
    return directory, record, launches


def test_run_starts_real_seat_shape_modes_own_id_and_status(tmp_path, cfg, capsys):
    directory, run, launches = launch(tmp_path, cfg, extra=("--json",))
    assert run["format"] == "desk-run/1" and run["state"] == "running" and run["desk"] == "Desk-001"
    assert run["session"] == run["desk_session"] == "cc-fake"
    assert launches[0][0] == "desk" and launches[0][1] == directory
    assert launches[0][3]["extra_labels"] == {"run": run["run"], "desk": run["desk"]}
    assert "Your own id for helper --parent-seat: cc-fake" in launches[0][2]
    assert "Bar: 1,2 · Grill Me: auto" in launches[0][2]
    assert "[ap:U3KYEY]" in launches[0][2]
    assert "Horizon is not present" in launches[0][2]
    printed = json.loads(capsys.readouterr().out)
    assert printed["reply_lines"] == [run["items"][0]["ref"] + " (noted)"]
    assert oc_desk.cmd_status(args("status", "--run", run["run"], "--json"), cfg) == 0
    assert json.loads(capsys.readouterr().out)["run"] == run["run"]


def test_run_dry_run_writes_nothing(tmp_path, cfg, capsys):
    item = tmp_path / "item.md"
    item.write_text("A harmless hand question.")
    before = Repo(Path(cfg["nexus_data"])).head()
    def forbidden(*a, **kw):
        raise AssertionError("dry run must not launch")
    assert oc_desk.cmd_run(args("run", "--item-file", str(item), "--program", "[ap:31RYU5]", "--dry-run"),
                           cfg, start_seat=forbidden, caller_details=caller()) == 0
    output = capsys.readouterr().out
    assert "Desk-NNN (dry run)" in output and "DK-… (dry run)" in output
    assert not Path(cfg["state_dir"]).exists()
    assert Repo(Path(cfg["nexus_data"])).head() == before


def test_role_targets_pass_validation_but_are_not_accepted(tmp_path, cfg, capsys):
    batch = {"format": "desk-batch/1", "batch": "B0231", "source": "engine", "items": [
        {"ref": "B0231.1", "text": "Question for a program.", "program": "[ap:31RYU5]", "future": True},
        {"ref": "B0231.2", "text": "Allocator question.", "reply": "role:allocator"}]}
    path = tmp_path / "batch.json"
    path.write_text(json.dumps(batch))
    assert oc_desk.cmd_run(args("run", "--batch-file", str(path), "--json"), cfg,
        start_seat=lambda *a, **k: {"execution_id": "cc-fake"}, caller_details=caller()) == 0
    run = json.loads(capsys.readouterr().out)
    assert run["items"][0]["accepted"] and not run["items"][1]["accepted"]
    assert "role target (allocator)" in run["items"][1]["why"]
    assert run["reply_lines"] == ["B0231.1 (noted)"]
    assert oc_desk.read_json(oc_desk.run_dir(cfg, run["run"]) / "batch.json") == batch


def test_seat_failure_is_exit_three_and_is_not_retried(tmp_path, cfg, capsys):
    from oc_claude import SeatError
    path = tmp_path / "batch.json"
    path.write_text(json.dumps({"format": "desk-batch/1", "items": [
        {"ref": "B1.1", "text": "Question.", "program": "[ap:31RYU5]"}]}))
    count = []
    def fail(*a, **kw):
        count.append(1)
        raise SeatError("No quota right now.")
    assert oc_desk.cmd_run(args("run", "--batch-file", str(path)), cfg,
        start_seat=fail, caller_details=caller()) == 3
    assert len(count) == 1
    assert oc_desk.read_run(cfg)[1]["state"] == "failed"


def write_draft(directory, run, draft, *, outcome="settled"):
    draft = deepcopy(draft)
    draft.update(item=run["items"][0]["ref"], outcome=outcome)
    if outcome == "to-dan":
        draft["recommend"] = "Bring it live."
    path = directory / "drafts/1.yaml"
    path.write_text(formats._dump(draft))
    return path


def _seed_commit(cfg, files: dict[str, bytes], message: str) -> str:
    """Seed fixture files directly into the test nexus-data repo (bypassing request queue)."""
    repo = Repo(Path(cfg["nexus_data"]))
    with repo.foreground():
        paths = sorted(files)
        for rel in paths:
            repo.write(rel, files[rel])
        repo.add(paths)
        return repo.commit(message)


def test_rule_commit_exists_before_send_and_finish_syncs(tmp_path, cfg, db, draft, capsys):
    directory, run, _ = launch(tmp_path, cfg)
    file = write_draft(directory, run, draft)
    events = []
    real = MemoryWriter(cfg["nexus_data"], cfg["state_dir"])
    class Writer:
        def submit(self, kind, key, payload, **kw):
            return real.submit(kind, key, payload, **kw)
        def complete(self, request_id, **kw):
            done = real.complete(request_id, **kw)
            events.append("commit")
            msg = oc_desk.git(cfg["nexus_data"], "show", "-s", "--format=%B", done["commit"])
            assert "Reason:" in msg and "Level: 5" in msg and "Written-By: desk cc-fake" in msg
            return done
    def send(argv):
        assert events == ["commit"]
        paths = oc_desk.ruling_files(cfg)
        assert len(paths) == 1
        assert "DR-" in oc_desk.git(cfg["nexus_data"], "show", "HEAD:" + paths[0])
        message = Path(argv[argv.index("--file") + 1]).read_text()
        assert "[desk:DR-" in message and "Not Dan. Level 5." in message
        events.append("send")
        return 0, "delivered"
    assert oc_desk.cmd_rule(args("rule", "--run", run["run"], "--file", str(file)), cfg, db=db,
        caller_details=caller("desk", run["run"]), writer=Writer(), steer_fn=send,
        ingest=lambda c: {"exit": 1, "output": "not built yet (piece A2)"}) == 0
    assert events == ["commit", "send"]
    result = oc_desk.read_run(cfg, run["run"])[1]
    assert result["items"][0]["sent"] == "delivered"
    assert result["level5_ingest"]["exit"] == 1
    def never(*a, **kw):
        raise AssertionError("no cards means no Manager notice")
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg,
        caller_details=caller(), steer_fn=never) == 0
    ruling = oc_desk.read_rulings(cfg)[0][1]
    assert ruling["sent"]["state"] == "delivered"
    assert oc_desk.read_run(cfg, run["run"])[1]["state"] == "finished"


@pytest.mark.parametrize("category,own,expected", [
    ("terminal", True, 0), ("manager", True, 0), ("desk", True, 0),
    ("desk", False, 1), ("proxy", True, 1), ("claim-writer", True, 1), ("other", True, 1)])
def test_rule_caller_categories_and_dry_run(tmp_path, cfg, db, draft, category, own, expected):
    directory, run, _ = launch(tmp_path, cfg)
    file = write_draft(directory, run, draft)
    before = Repo(Path(cfg["nexus_data"])).head()
    counters = oc_desk.read_json(Path(cfg["state_dir"]) / "counters.json")
    def never(*a, **kw):
        raise AssertionError("a dry or refused rule must not commit or send")
    assert oc_desk.cmd_rule(args("rule", "--run", run["run"], "--file", str(file), "--dry-run"), cfg,
        db=db, caller_details=caller(category, run["run"] if own else "another run"), steer_fn=never) == expected
    assert Repo(Path(cfg["nexus_data"])).head() == before
    assert oc_desk.read_json(Path(cfg["state_dir"]) / "counters.json") == counters


def test_cards_finish_fates_and_modes(tmp_path, cfg, db, draft, capsys):
    directory, run, _ = launch(tmp_path, cfg)
    file = write_draft(directory, run, draft, outcome="to-dan")
    assert oc_desk.cmd_rule(args("rule", "--run", run["run"], "--file", str(file)), cfg, db=db,
        caller_details=caller(), ingest=lambda c: {"exit": 0}) == 0
    notices = []
    def send(argv):
        notices.append(argv)
        assert argv[:3] == ["--manager", "primary", "--desk"]
        assert len(Path(argv[-1]).read_text()) < 1500
        return 0, "logged only"
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg,
        caller_details=caller(), steer_fn=send) == 0
    assert len(notices) == 1
    assert oc_desk.cmd_cards(args("cards", "--open"), cfg) == 0
    assert "Recommended: Bring it live." in capsys.readouterr().out
    rid = oc_desk.read_rulings(cfg)[0][1]["id"]
    original = deepcopy(oc_desk.read_rulings(cfg)[0][1])
    assert oc_desk.cmd_fate(args("overrule", rid, "--note", "Dan chose otherwise."), cfg,
                            caller_details=caller()) == 0
    updated = oc_desk.read_rulings(cfg)[0][1]
    for key in original.keys() - {"state", "fate"}:
        assert original[key] == updated[key]
    assert updated["state"] == "overruled"
    assert oc_desk.cmd_mode(args("mode", "[ap:31RYU5]", "--bar", "1", "--grill", "required"), cfg,
                            caller_details=caller()) == 0
    assert records.load_modes(cfg["nexus_data"])["programs"]["[ap:31RYU5]"]["bar"] == [1]
    assert oc_desk.cmd_mode(args("mode", "--show"), cfg) == 0


def test_desk_target_worker_and_counter_seed(tmp_path, cfg):
    item = {"ref": "B1.1", "text": "A question.", "reply": 'oc.sh steer "[ap:31RYU5]" --sid cc-worker'}
    argv = oc_desk.steer_argv(item, "Desk-014", "returned", tmp_path / "message.txt")
    assert argv[0] == "session:cc-worker" and "--asks" in argv and "--queue" in argv
    assert "--fallback-program" in argv and argv[argv.index("--fallback-program") + 1] == "[ap:31RYU5]"
    assert "--sid" not in argv and "--force" not in argv
    rel = "memory/rulings/2026/12/02/DR-20261202-005--none--seed.md"
    _seed_commit(cfg, {rel: b"written: {desk: Desk-023}\n"}, "Seed.")
    assert oc_desk.allocate(cfg, "desk") == 24
    assert oc_desk.allocate(cfg, "DR-20261202", day="20261202") == 6
    path = Path(cfg["nexus_data"]) / "memory/rulings/2026/12/02/DR-20261202-009--none--other.md"
    path.write_text("An uncommitted allocation.")
    assert oc_desk.allocate(cfg, "DR-20261202", day="20261202") == 10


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


def test_proxy_round_start_follow_up_timeout_collect_and_saved_view(tmp_path, cfg, db):
    directory, run, _ = launch(tmp_path, cfg)
    round_ = {"round": 1, "bar": [1, 2], "program": "[ap:31RYU5]", "context": "Live or shadow?",
              "questions": [{"n": 1, "q": "Bring it live?", "recommended": "Yes."}]}
    file = directory / "rounds/round-1.yaml"
    file.write_text(formats._dump(round_))
    starts, follows, waits = [], [], []
    def start(kind, path, text, **kwargs):
        starts.append((kind, path, text, kwargs))
        return {"execution_id": "cc-proxy"}
    def follow(eid, text):
        follows.append((eid, text))
        return {}
    def wait(eid, *, result_text, **kwargs):
        waits.append(eid)
        if len(waits) == 1:
            return 2
        result_text.append("```yaml\n" + formats._dump({"answers": [{
            "n": 1, "status": "answered", "answer": "Bring it live.", "quote": WORDS, "ref": REF}]}) + "```")
        return 0
    def call(ns):
        return oc_desk.cmd_ask_proxy(ns, cfg, db=db, start_seat=start, follow_up=follow, wait=wait,
            live_turns=lambda *a, **kw: [], caller_details=caller("desk", run["run"]))
    assert call(args("ask-proxy", "--run", run["run"], "--round-file", str(file))) == 2
    assert call(args("ask-proxy", "--run", run["run"], "--collect")) == 0
    assert len(starts) == 1 and not follows
    assert starts[0][0] == "proxy" and starts[0][1] == directory / "proxy"
    assert starts[0][3]["extra_labels"] == {"run": run["run"], "desk": run["desk"]}
    assert (directory / "rounds/round-1.answers.txt").read_text().startswith("1 · AT THE BAR")
    round_["round"] = 2
    file2 = directory / "rounds/round-2.yaml"
    file2.write_text(formats._dump(round_))
    assert call(args("ask-proxy", "--run", run["run"], "--round-file", str(file2))) == 0
    assert len(starts) == 1 and len(follows) == 1 and follows[0][0] == "cc-proxy"
    assert (directory / "rounds/round-2.answers.txt").exists()
    assert oc_desk.cmd_ask_proxy(args("ask-proxy", "--run", run["run"], "--collect"), cfg,
                                db=db, caller_details=caller("proxy")) == 1


def test_proxy_default_owners_support_opencode_start_follow_up_and_wait(tmp_path, cfg, db, monkeypatch):
    import oc_seat
    directory, run, _ = launch(tmp_path, cfg)
    round_ = {"round": 1, "bar": [1, 2], "program": "[ap:31RYU5]", "context": "Live or shadow?",
              "questions": [{"n": 1, "q": "Bring it live?", "recommended": "Yes."}]}
    file = directory / "rounds/round-1.yaml"
    file.write_text(formats._dump(round_))
    follows, waits = [], []
    monkeypatch.setattr(oc_desk.seats, "start_seat", lambda *a, **k: {"execution_id": "ses_proxy"})
    async def steer(ns):
        follows.append(ns)
        return 0
    monkeypatch.setattr(oc_steer, "run", steer)
    def wait(sid, *, result_text, **kw):
        waits.append(sid)
        result_text.append("```yaml\n" + formats._dump({"answers": [{
            "n": 1, "status": "answered", "answer": "Bring it live.", "quote": WORDS, "ref": REF}]}) + "```")
        return 0
    monkeypatch.setattr(oc_seat, "wait_any", wait)
    def call(file):
        return oc_desk.cmd_ask_proxy(args("ask-proxy", "--run", run["run"], "--round-file", str(file)),
            cfg, db=db, live_turns=lambda *a, **kw: [], caller_details=caller("desk", run["run"]))
    assert call(file) == 0
    round_["round"] = 2
    file = directory / "rounds/round-2.yaml"
    file.write_text(formats._dump(round_))
    assert call(file) == 0
    assert waits == ["ses_proxy", "ses_proxy"]
    assert len(follows) == 1 and follows[0].sid == "ses_proxy"
    assert follows[0].file == str(file) and follows[0].no_reminder


def test_rule_send_failure_is_recorded_without_retry(tmp_path, cfg, db, draft):
    directory, run, _ = launch(tmp_path, cfg)
    file = write_draft(directory, run, draft)
    sent = []
    def send(argv):
        sent.append(argv)
        return 1, "No delivery."
    assert oc_desk.cmd_rule(args("rule", "--run", run["run"], "--file", str(file)), cfg, db=db,
        caller_details=caller(), steer_fn=send, ingest=lambda c: {"exit": 0}) == 1
    assert len(sent) == 1
    assert oc_desk.read_run(cfg, run["run"])[1]["items"][0]["sent"] == "failed"
    assert len(oc_desk.read_rulings(cfg)) == 1


def test_main_bad_yaml_is_exit_two_and_proxy_writes_are_refused(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(oc_desk.config, "load", lambda: cfg)
    monkeypatch.setattr(oc_desk.seats, "caller_category", lambda: "terminal")
    directory, run, _ = launch(tmp_path, cfg)
    file = directory / "drafts/bad.yaml"
    file.write_text("item: [not finished")
    monkeypatch.setattr(oc_desk.seats, "caller_details", caller())
    assert oc_desk.main(["rule", "--run", run["run"], "--file", str(file)]) == 2
    monkeypatch.setattr(oc_desk.seats, "caller_details", caller("proxy"))
    assert oc_desk.main(["rule", "--run", run["run"], "--file", str(file)]) == 1


def commit_ruling(cfg, draft, *, rid, outcome, at_ms, state="active", program="[ap:31RYU5]"):
    """One ruling file committed as `desk rule` writes it (build_ruling, render_ruling), at a chosen time."""
    shaped = {**deepcopy(draft), "outcome": outcome, "title": f"{outcome} ruling {rid}"}
    ruling = records.build_ruling(shaped, records.Evaluation(bar=[1, 2]), {"ref": "B1.1", "program": program},
        ruling_id=rid, desk="Desk-001", run="DK-test", session="cc-fake", now=at_ms)
    ruling["state"] = state
    path = formats.ruling_path(rid, program, shaped["title"])
    _seed_commit(cfg, {path: formats.render_ruling(ruling).encode()},
                 oc_desk.commit_message(f"L5 · {rid} · {outcome}", "test", "desk cc-fake"))
    return path


H1_OPERATIONS = [
    ("close", "answered", "answered_by"),
    ("confirm", "confirmed", "confirmed_by"),
    ("overrule", "overruled", "overruled_by"),
    ("wipe", "wiped", "wiped"),
    ("sync", None, None),
]


@pytest.fixture
def h1_merge_case(cfg, draft):
    """A committed ruling with unrelated fields and a test-only locked report writer."""
    rid = "DR-20261202-090"
    path = commit_ruling(cfg, {**draft, "future_field": {"keep": "Unrelated metadata."}},
                         rid=rid, outcome="to-manager", at_ms=NOW)
    original = oc_desk.read_rulings(cfg)[0][1]
    original["fate"].update(answered_by="Earlier answer.", confirmed_by="Earlier confirmation.",
                            note="Earlier fate note.")
    original["sent"].update(to="primary", label="Desk-001 asks", receipt="Earlier receipt.")
    real = MemoryWriter(cfg["nexus_data"], cfg["state_dir"])
    _seed_commit(cfg, {path: formats.render_ruling(original).encode()}, "Seed unrelated fields.")
    directory = oc_desk.run_dir(cfg, "DK-20261202-113000")
    run = {"run": directory.name, "session": "cc-fake", "receipts_synced": False,
           "items": [{"path": path, "sent": "delivered", "sent_at": records.iso(NOW + 1000),
                      "receipt": "The new delivery receipt."}]}
    oc_desk.write_json(directory / "run.json", run)
    report = {"id": "ABC123", "folder": "reports/2026/12/ABC123", "opened_at": records.iso(NOW),
              "writer": "cc-report-test", "error": None}

    def write_report(writer=None):
        # Participant owns only the report key, applied under writer.lock via durable report request.
        message = oc_desk.commit_message(f"L5 · {rid} · report started", "test report merge", "test")
        w = writer or real
        req = w.submit("report", f"report:{rid}:test",
                       {"ruling_id": rid, "path": path, "report": deepcopy(report), "message": message},
                       dedupe=False)
        return w.complete(req["id"])["commit"]

    def apply(operation, writer=None):
        if operation == "sync":
            return oc_desk.sync_receipts(cfg, directory, run, writer=writer)
        return oc_desk.cmd_fate(args(operation, rid, "--by-turn", REF, "--note", "The new fate note."),
                                cfg, caller_details=caller(), writer=writer)

    def expected(operation, state, key):
        merged = deepcopy(original)
        merged["report"] = deepcopy(report)
        if operation == "sync":
            merged["sent"].update(state="delivered", at=run["items"][0]["sent_at"],
                                  receipt="The new delivery receipt.")
        else:
            merged["state"] = state
            merged["fate"].update({key: REF, "note": "The new fate note."})
        return merged

    return {"apply": apply, "write_report": write_report, "expected": expected, "run": run,
            "directory": directory, "path": path}


@pytest.fixture
def h1_interleave(cfg):
    """Gate A before the real durable submit/commit, finish B, then release A; never rely on sleeps."""
    real = MemoryWriter(cfg["nexus_data"], cfg["state_dir"])

    def interleave(first, second):
        entered, release = threading.Event(), threading.Event()
        calls, values, errors = [], [], []

        class GatedWriter:
            def submit(self, kind, key, payload, **kw):
                calls.append((kind, payload.get("message", "")))
                entered.set()
                assert release.wait(30), "The test did not release operation A."
                return real.submit(kind, key, payload, **kw)

            def complete(self, request_id, **kw):
                return real.complete(request_id, **kw)

        def run_first():
            try:
                values.append(first(GatedWriter()))
            except BaseException as error:
                errors.append(error)

        thread = threading.Thread(target=run_first, daemon=True)
        thread.start()
        try:
            assert entered.wait(30), "Operation A never reached its commit."
            assert thread.is_alive() and not release.is_set()
            second_value = second()
            assert thread.is_alive() and not release.is_set(), "A must still be gated after B commits."
        finally:
            release.set()
            thread.join(30)
        assert not thread.is_alive(), "Operation A did not finish after its release."
        if errors:
            raise errors[0]
        assert len(calls) == 1
        return values[0], second_value, calls[0]

    return interleave


@pytest.mark.parametrize("operation,state,key", H1_OPERATIONS, ids=[row[0] for row in H1_OPERATIONS])
def test_h1_gated_fate_or_receipts_keep_the_intervening_report(
        cfg, h1_merge_case, h1_interleave, operation, state, key, capsys):
    """Five stale-copy directions: S10.2 pure appliers read HEAD under writer.lock and keep B's report."""
    case = h1_merge_case
    first, _, (kind, message) = h1_interleave(
        lambda writer: case["apply"](operation, writer), case["write_report"])
    actual = formats.parse_ruling_file(Repo(Path(cfg["nexus_data"])).show(case["path"]))
    assert actual == case["expected"](operation, state, key)
    assert kind == ("receipts" if operation == "sync" else "fate")
    if operation == "sync":
        assert first is None
        assert case["run"]["receipts_synced"] is True
        assert oc_desk.read_json(case["directory"] / "run.json") == case["run"]
        assert message == oc_desk.commit_message(
            f"L5 · {case['run']['run']} · sync receipts", "oc.sh desk finish", "desk cc-fake")
    else:
        assert first == 0
        assert json.loads(capsys.readouterr().out) == {
            "ruling": actual["id"], "state": state, "fate": actual["fate"]}
        assert message == oc_desk.commit_message(
            f"L5 · {actual['id']} · fate {state}", "oc.sh desk " + operation, "desk fate command")


@pytest.mark.parametrize("operation,state,key", H1_OPERATIONS, ids=[row[0] for row in H1_OPERATIONS])
def test_h1_gated_report_keeps_the_intervening_fate_or_receipts_preserved_green_at_base(
        cfg, h1_merge_case, h1_interleave, operation, state, key):
    """Preserved: report applier reads HEAD inside writer.lock and keeps intervening fate/receipts."""
    case = h1_merge_case
    report_commit, second, (kind, _) = h1_interleave(
        case["write_report"], lambda: case["apply"](operation))
    actual = formats.parse_ruling_file(Repo(Path(cfg["nexus_data"])).show(case["path"]))
    assert actual == case["expected"](operation, state, key)
    assert report_commit and kind == "report"
    if operation == "sync":
        assert second is None and case["run"]["receipts_synced"] is True
        assert oc_desk.read_json(case["directory"] / "run.json") == case["run"]
    else:
        assert second == 0


def test_history_reads_every_outcome_newest_first_read_only_and_names_an_unreadable_file(
        tmp_path, cfg, draft, capsys, monkeypatch):
    # NOW is 2026-12-02 11:30 UTC: one ruling the day before (30 h ago), two today, and a damaged file today.
    commit_ruling(cfg, draft, rid="DR-20261201-001", outcome="settled", at_ms=NOW - 30 * 3600000)
    commit_ruling(cfg, draft, rid="DR-20261202-001", outcome="to-dan", at_ms=NOW - 2 * 3600000, state="answered")
    commit_ruling(cfg, draft, rid="DR-20261202-002", outcome="parked", at_ms=NOW - 3600000, program=None)
    _seed_commit(cfg,
        {"memory/rulings/2026/12/02/DR-20261202-003--none--damaged.md": b"# not a ruling\n"},
        oc_desk.commit_message("L5 · damaged", "test", "test"))
    with pytest.raises(formats.FormatError):
        oc_desk.read_rulings(cfg)  # the existing callers' reader still refuses a damaged file
    errors = []
    assert [r["id"] for _, r in oc_desk.read_rulings(cfg, errors=errors, since_day="20261202")] == [
        "DR-20261202-001", "DR-20261202-002"]
    assert errors[0]["path"].endswith("DR-20261202-003--none--damaged.md") and "title" in errors[0]["error"]
    monkeypatch.setattr(oc_desk.time, "time", lambda: NOW / 1000)
    capsys.readouterr()
    assert oc_desk.cmd_history(args("history", "--since", "0", "--json"), cfg) == 0
    whole = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in whole["rulings"]] == ["DR-20261202-002", "DR-20261202-001", "DR-20261201-001"]
    assert [r["outcome"] for r in whole["rulings"]] == ["parked", "to-dan", "settled"]
    assert whole["rulings"][1]["state"] == "answered" and whole["rulings"][0]["item"]["program"] is None
    assert whole["schemaVersion"] == 1 and whole["count"] == 3 and len(whole["unreadable"]) == 1
    assert oc_desk.cmd_history(args("history", "--since", "24h", "--json"), cfg) == 0
    assert [r["id"] for r in json.loads(capsys.readouterr().out)["rulings"]] == ["DR-20261202-002", "DR-20261202-001"]
    assert oc_desk.cmd_history(args("history", "--since", "0"), cfg) == 0
    text = capsys.readouterr().out
    assert "DR-20261202-001 · to-dan · answered · [ap:31RYU5]" in text and "overrule: oc.sh desk overrule DR-20261201-001" in text
    assert "unreadable: memory/rulings/2026/12/02/DR-20261202-003--none--damaged.md" in text
    with pytest.raises(ValueError, match="or 0 for everything"):
        oc_desk.since_cutoff("1y", everything=True)
    with pytest.raises(ValueError, match="duration such as 24h, 7d or 1w$"):
        oc_desk.since_cutoff("0")  # desk settled keeps its own words and takes no "everything"
    # Read-only through main: no receipt sync, no commit, whoever calls it.
    monkeypatch.setattr(oc_desk.config, "load", lambda: cfg)
    monkeypatch.setattr(oc_desk.seats, "caller_category", lambda: "terminal")
    monkeypatch.setattr(oc_desk, "sync_receipts", lambda *a, **kw: pytest.fail("history must not sync receipts"))
    before = Repo(Path(cfg["nexus_data"])).head()
    assert oc_desk.main(["history", "--since", "7d", "--json"]) == 0
    assert Repo(Path(cfg["nexus_data"])).head() == before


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


def rule(cfg, db, directory, run, draft, outcome, **extra):
    file = write_draft(directory, run, {**draft, **extra}, outcome=outcome)
    sent = []
    def send(argv):
        sent.append(argv)
        return 0, "delivered"
    assert oc_desk.cmd_rule(args("rule", "--run", run["run"], "--file", str(file)), cfg, db=db,
        caller_details=caller("desk", run["run"]), steer_fn=send, ingest=lambda c: {"exit": 0}) == 0
    return sent


def test_rule_sends_decided_to_the_program_and_a_pass_up_to_the_primary_at_once(tmp_path, cfg, db, draft):
    batch = {"format": "desk-batch/1", "batch": "B0901", "source": "engine", "items": [
        {"ref": "B0901.1", "text": "Merge and restart?", "program": "[ap:31RYU5]"},
        {"ref": "B0901.2", "text": "Show Dan first?", "program": "[ap:31RYU5]"}]}
    batch_file = tmp_path / "two-item-batch.json"
    batch_file.write_text(json.dumps(batch))
    assert oc_desk.cmd_run(args("run", "--batch-file", str(batch_file)), cfg,
                           start_seat=lambda *a, **k: {"execution_id": "cc-fake"}, caller_details=caller()) == 0
    directory, run = oc_desk.read_run(cfg)
    sent = rule(cfg, db, directory, run, draft, "decided", notes=[], ruling="Merge and restart.")
    assert sent[0][0] == "[ap:31RYU5]" and sent[0][sent[0].index("--under") + 1] == oc_desk.DESK_PERMISSION
    assert "--rules" in sent[0] and "--record" in sent[0]
    assert "--queue" in sent[0]
    assert "Decided by the Desk, acting as the Manager" in Path(sent[0][sent[0].index("--file") + 1]).read_text()
    item2_draft = {**draft, "item": run["items"][1]["ref"], "outcome": "to-manager",
                   "recommend": "Show Dan first: he asked to hear of restarts today."}
    file2 = directory / "drafts/2.yaml"
    file2.write_text(formats._dump(item2_draft))
    sent2 = []
    assert oc_desk.cmd_rule(args("rule", "--run", run["run"], "--file", str(file2)), cfg, db=db,
                            caller_details=caller("desk", run["run"]),
                            steer_fn=lambda argv: (sent2.append(argv), (0, "delivered"))[1],
                            ingest=lambda c: {"exit": 0}) == 0
    assert sent2[0][:4] == ["--manager", "primary", "--desk", "001"] and "--asks" in sent2[0]
    assert "--record" not in sent2[0]
    assert "--queue" in sent2[0]
    passed = [r for _, r in oc_desk.read_rulings(cfg) if r["outcome"] == "to-manager"][0]
    assert passed["sent"]["to"] == "primary" and passed["sent"]["label"] == "Desk-001 asks"
    assert oc_desk.read_run(cfg, run["run"])[1]["items"][1]["sent"] == "delivered"


def test_finish_tells_the_manager_what_dan_should_see_and_cards_list_pass_ups(tmp_path, cfg, db, draft, capsys):
    directory, run, _ = launch(tmp_path, cfg)
    rule(cfg, db, directory, run, draft, "decided", notes=[], ruling="Restarted the proxy.", show_dan=True)
    notices = []
    def send(argv):
        notices.append(Path(argv[-1]).read_text())
        assert argv[:3] == ["--manager", "primary", "--desk"]
        return 0, "delivered"
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg, caller_details=caller(), steer_fn=send) == 0
    assert len(notices) == 1 and len(notices[0]) < 1500
    assert "Done by the Desk; Dan should see (1):" in notices[0]
    assert "Outcome: decided" in notices[0] and "Restarted the proxy." in notices[0]
    assert "1 settled or decided without Dan" in notices[0] and "For Dan to decide" not in notices[0]
    capsys.readouterr()
    assert oc_desk.cmd_settled(args("settled", "--since", "100000d"), cfg) == 0
    assert "the Desk's own call, as the Manager: Restarted the proxy." in capsys.readouterr().out
    directory, run, _ = launch(tmp_path, cfg)
    rule(cfg, db, directory, run, draft, "to-manager", recommend="Act on Dan's behalf: resume it.")
    capsys.readouterr()
    assert oc_desk.cmd_cards(args("cards", "--open"), cfg) == 0
    assert "for the Manager, passed up by the Desk" in capsys.readouterr().out
    def never(argv):
        raise AssertionError("a pass-up already reached the primary: no second notice")
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg, caller_details=caller(), steer_fn=never) == 0


@pytest.mark.parametrize("first", ["refused", "exception"])
def test_finish_retries_failed_notice_but_never_a_confirmed_notice(tmp_path, cfg, db, draft, first):
    directory, run, _ = launch(tmp_path, cfg)
    rule(cfg, db, directory, run, draft, "decided", notes=[], ruling="Kept the program running.", show_dan=True)
    attempts = []

    def send(argv):
        assert "--queue" in argv and argv[:2] == ["--manager", "primary"]
        attempts.append(Path(argv[-1]).read_text())
        if len(attempts) == 1:
            if first == "exception":
                raise OSError("The host could not be reached before sending.")
            return 1, "NOT SENT: the Manager is mid-turn."
        return 0, "delivered"

    finish = args("finish", "--run", run["run"])
    assert oc_desk.cmd_finish(finish, cfg, caller_details=caller(), steer_fn=send) == 1
    assert oc_desk.read_run(cfg, run["run"])[1]["card_notice"]["state"] == "failed"
    assert oc_desk.cmd_finish(finish, cfg, caller_details=caller(), steer_fn=send) == 0
    assert oc_desk.read_run(cfg, run["run"])[1]["card_notice"]["state"] == "delivered"
    assert oc_desk.cmd_finish(finish, cfg, caller_details=caller(), steer_fn=send) == 0
    assert len(attempts) == 2 and attempts[0] == attempts[1]


def test_finish_keeps_an_uncertain_native_send_query_only(tmp_path, cfg, db, draft):
    directory, run, _ = launch(tmp_path, cfg)
    rule(cfg, db, directory, run, draft, "decided", notes=[], ruling="Kept the program running.", show_dan=True)
    saved = oc_desk.read_run(cfg, run["run"])[1]
    saved["card_notice"] = {"state": "failed", "output": "NOT confirmed. Inspect the exact receipt; do not send twice."}
    oc_desk.write_json(directory / "run.json", saved)
    sent = []
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg, caller_details=caller(),
                              steer_fn=lambda argv: sent.append(argv)) == 1
    assert not sent
    assert oc_desk.read_run(cfg, run["run"])[1]["card_notice"]["state"] == "uncertain"


def test_run_first_message_carries_the_conversation_and_saves_what_the_desk_saw(tmp_path, cfg, capsys):
    item = tmp_path / "item.md"
    item.write_text("Merge and restart now?")
    seen = []
    def feed(c, programs):
        seen.append(programs)
        return "### Manager-Session-352\n**Dan** · 14:15 EST\nTell me before the next restart."
    def start(kind, directory, first, **kwargs):
        seen.append(first("cc-fake"))
        return {"execution_id": "cc-fake"}
    assert oc_desk.cmd_run(args("run", "--item-file", str(item), "--program", "[ap:KAGHVA]"), cfg,
                           start_seat=start, caller_details=caller(), conversation=feed) == 0
    assert seen[0] == ["[ap:KAGHVA]"]
    assert oc_desk.FEED_HEAD in seen[1] and "Tell me before the next restart." in seen[1]
    assert seen[1].index("## H") < seen[1].index(oc_desk.FEED_HEAD)        # the batch first, then the context
    directory, _ = oc_desk.read_run(cfg)
    assert "Tell me before the next restart." in (directory / "conversation.md").read_text()
    capsys.readouterr()
    state = sorted(p.name for p in (Path(cfg["state_dir"]) / "desk/runs").iterdir())
    assert oc_desk.cmd_run(args("run", "--item-file", str(item), "--program", "[ap:KAGHVA]", "--dry-run"), cfg,
                           start_seat=start, caller_details=caller(), conversation=feed) == 0
    assert "Tell me before the next restart." in capsys.readouterr().out
    assert sorted(p.name for p in (Path(cfg["state_dir"]) / "desk/runs").iterdir()) == state   # a dry run writes nothing


def test_every_run_names_the_desk_page_right_after_the_permission_page(cfg):
    """Dan's standing instructions for the Desk live on one Workflowy page; every run's first message names it."""
    desk_page = json.loads((oc_desk.REPO / "config/memory.json").read_text())["workflowy"]["desk_page"]
    assert desk_page.startswith("[ap:")
    cfg["workflowy"]["desk_page"] = desk_page
    lines = oc_desk.first_message({"batch": "B1", "items": []}, "DK-1", "Desk-001", "DK-1", cfg, {},
                                  "cc-fake").splitlines()
    assert lines[lines.index("Permission page: [ap:9CZAZP]") + 1].startswith(f"Desk page: {desk_page} ")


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


def test_read_rulings_no_selector_uses_one_batch_not_per_file_git_show(cfg, draft, monkeypatch):
    for day, base_ms in (("20261201", NOW - 3 * 86400000), ("20261202", NOW - 86400000), ("20261203", NOW)):
        for n, outcome in ((1, "settled"), (2, "to-dan"), (3, "decided")):
            commit_ruling(cfg, draft, rid=f"DR-{day}-{n:03d}", outcome=outcome, at_ms=base_ms + n * 1000)
    original, calls = oc_desk.git, []

    def spy(nexus, *argv, **kw):
        calls.append((argv, kw))
        return original(nexus, *argv, **kw)

    monkeypatch.setattr(oc_desk, "git", spy)
    all_rows = oc_desk.read_rulings(cfg)
    assert len(all_rows) == 9
    assert [argv[0] for argv, _ in calls] == ["ls-tree", "cat-file"]
    assert all(argv[0] != "show" for argv, _ in calls)
    assert len(calls[1][1]["input_bytes"].splitlines()) == 9

    calls.clear()
    recent = oc_desk.read_rulings(cfg, since_day="20261203")
    assert [r["id"] for _, r in recent] == ["DR-20261203-001", "DR-20261203-002", "DR-20261203-003"]
    assert [argv[0] for argv, _ in calls] == ["ls-tree", "ls-tree", "cat-file"]
    assert "memory/rulings/2026/12/03" in calls[1][0]
    assert "memory/rulings/2026/12/01" not in calls[1][0] and "memory/rulings/2026/12/02" not in calls[1][0]
    assert len(calls[2][1]["input_bytes"].splitlines()) == 3


def test_read_rulings_cache_syncs_incrementally_and_preserves_yaml_and_error_semantics(
        tmp_path, cfg, draft, capsys, monkeypatch):
    cfg = {**cfg, "cache_dir": str(tmp_path / "cache")}
    p1 = commit_ruling(cfg, draft, rid="DR-20261201-001", outcome="settled", at_ms=NOW - 86400000)
    p2 = commit_ruling(cfg, draft, rid="DR-20261202-001", outcome="to-dan", at_ms=NOW - 3600000)
    # Differently formatted flow-style YAML card must still parse and match cards --open.
    flow_path = "memory/rulings/2026/12/02/DR-20261202-002--31RYU5--flow.md"
    flow_body = (
        "# DR-20261202-002 · Flow card\n\n```yaml\n"
        '{id: "DR-20261202-002", outcome: "to-manager", state: "active", question: "Flow?", '
        'ruling: "Check.", recommend: "Act.", item: {ref: "B1.2", program: "[ap:31RYU5]"}, '
        'written: {by: "desk cc-fake", desk: "Desk-001", run: "DK-test", at: "2026-12-02T11:00:00Z"}, '
        'fate: {answered_by: null, confirmed_by: null, overruled_by: null, wiped: null, note: null}}\n'
        "```\n"
    )
    _seed_commit(cfg, {flow_path: flow_body.encode()}, "Add flow card.")

    original, calls = oc_desk.git, []

    def spy(nexus, *argv, **kw):
        calls.append((argv, kw))
        return original(nexus, *argv, **kw)

    monkeypatch.setattr(oc_desk, "git", spy)

    # Cold fill: rev-parse + ls-tree + 1 cat-file --batch of all 3 blobs.
    open_ids = [r["id"] for _, r in oc_desk.read_rulings(cfg, outcomes=records.CARDS, states=("active",),
                                                         exclude_states=("wiped",))]
    assert open_ids == ["DR-20261202-001", "DR-20261202-002"]
    assert [argv[0] for argv, _ in calls] == ["rev-parse", "ls-tree", "cat-file"]
    assert len(calls[2][1]["input_bytes"].splitlines()) == 3

    # Warm hit at same tree: only rev-parse.
    calls.clear()
    assert [r["id"] for _, r in oc_desk.read_rulings(cfg, outcomes=records.CARDS, states=("active",),
                                                     exclude_states=("wiped",))] == ["DR-20261202-001", "DR-20261202-002"]
    assert [argv[0] for argv, _ in calls] == ["rev-parse"]

    # Unrelated commit outside memory/rulings: tree SHA unchanged -> still only rev-parse.
    repo = Repo(Path(cfg["nexus_data"]))
    repo.write("programs/unrelated.md", b"# Unrelated\n")
    repo.add(["programs/unrelated.md"])
    repo.commit("unrelated program export")
    calls.clear()
    assert [r["id"] for _, r in oc_desk.read_rulings(cfg, outcomes=records.CARDS, states=("active",),
                                                     exclude_states=("wiped",))] == ["DR-20261202-001", "DR-20261202-002"]
    assert [argv[0] for argv, _ in calls] == ["rev-parse"]

    # Close one card: incremental sync fetches ONLY the 1 modified blob and immediately drops it from active cards.
    assert oc_desk.cmd_fate(args("close", "DR-20261202-001", "--note", "Done."), cfg, caller_details=caller()) == 0
    capsys.readouterr()
    calls.clear()
    assert [r["id"] for _, r in oc_desk.read_rulings(cfg, outcomes=records.CARDS, states=("active",),
                                                     exclude_states=("wiped",))] == ["DR-20261202-002"]
    assert [argv[0] for argv, _ in calls] == ["rev-parse", "ls-tree", "cat-file"]
    assert len(calls[2][1]["input_bytes"].splitlines()) == 1

    # Malformed committed files: never silently excluded by full reads, scoped properly by since_day.
    bad_old = "memory/rulings/2026/12/01/DR-20261201-099--none--bad.md"
    bad_new = "memory/rulings/2026/12/02/DR-20261202-099--none--bad.md"
    _seed_commit(cfg,
        {bad_old: b"# broken old\n", bad_new: b"# broken new\n"}, "Commit damaged rulings.")
    with pytest.raises(formats.FormatError):
        oc_desk.cmd_cards(args("cards"), cfg)
    errors_since = []
    rows_since = oc_desk.read_rulings(cfg, errors=errors_since, since_day="20261202")
    assert [p for p, _ in rows_since] == [p2, flow_path]
    assert [e["path"] for e in errors_since] == [bad_new]
    errors_all = []
    rows_all = oc_desk.read_rulings(cfg, errors=errors_all)
    assert [p for p, _ in rows_all] == [p1, p2, flow_path]
    assert [e["path"] for e in errors_all] == [bad_old, bad_new]

    # Corrupt cache file falls back cleanly to uncached batch read with identical results and errors.
    (Path(cfg["cache_dir"]) / "desk-rulings.sqlite3").write_bytes(b"not a sqlite db")
    fallback_errors = []
    fallback_rows = oc_desk.read_rulings(cfg, errors=fallback_errors)
    assert [p for p, _ in fallback_rows] == [p1, p2, flow_path]
    assert [e["path"] for e in fallback_errors] == [bad_old, bad_new]


def test_fate_finish_and_settled_narrow_their_ruling_reads(tmp_path, cfg, db, draft, capsys, monkeypatch):
    # Older rulings from 10 days ago and today's rulings.
    commit_ruling(cfg, draft, rid="DR-20261122-001", outcome="settled", at_ms=NOW - 10 * 86400000)
    commit_ruling(cfg, draft, rid="DR-20261122-002", outcome="decided", at_ms=NOW - 10 * 86400000)
    commit_ruling(cfg, draft, rid="DR-20261202-001", outcome="settled", at_ms=NOW - 2 * 3600000)
    directory, run, _ = launch(tmp_path, cfg)
    rule(cfg, db, directory, run, draft, "decided", notes=[], ruling="Done for run.", show_dan=True)
    run_after_rule = oc_desk.read_run(cfg, run["run"])[1]
    run_path = run_after_rule["items"][0]["path"]
    run_rid = run_after_rule["items"][0]["ruling"]

    original, calls = oc_desk.git, []

    def spy(nexus, *argv, **kw):
        calls.append((argv, kw))
        return original(nexus, *argv, **kw)

    monkeypatch.setattr(oc_desk, "git", spy)

    # cmd_settled (--since 24h) lists only matching day folders and never reads blobs from 10 days ago.
    capsys.readouterr()
    monkeypatch.setattr(oc_desk.time, "time", lambda: NOW / 1000)
    assert oc_desk.cmd_settled(args("settled", "--since", "24h", "--json"), cfg) == 0
    settled_ids = [r["id"] for r in json.loads(capsys.readouterr().out)]
    assert "DR-20261202-001" in settled_ids and "DR-20261122-001" not in settled_ids
    assert [argv[0] for argv, _ in calls] == ["ls-tree", "ls-tree", "cat-file"]
    assert "memory/rulings/2026/11/22" not in calls[1][0]
    assert len(calls[2][1]["input_bytes"].splitlines()) < 4

    # cmd_finish reads only its own run's path(s), never the whole rulings tree.
    calls.clear()
    notices = []
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg,
                              caller_details=caller(),
                              steer_fn=lambda argv: notices.append(argv) or (0, "delivered")) == 0
    assert len(notices) == 1
    assert [argv[0] for argv, _ in calls] == ["ls-tree", "cat-file"]
    assert calls[0][0][-1] == run_path
    assert len(calls[1][1]["input_bytes"].splitlines()) == 1

    # cmd_fate lists only its ruling's day folder and reads only that one file via cat-file --batch.
    calls.clear()
    assert oc_desk.cmd_fate(args("confirm", run_rid, "--note", "Confirmed."), cfg, caller_details=caller()) == 0
    assert len(calls) == 2
    assert calls[0][0][:4] == ("ls-tree", "-r", "-z", "HEAD")
    assert calls[0][0][-1].startswith("memory/rulings/")
    assert calls[1][0][:2] == ("cat-file", "--batch")
    assert len(calls[1][1]["input_bytes"].splitlines()) == 1

    # Non-DR id still raises ValueError("ruling not found: ...") with zero git calls.
    calls.clear()
    with pytest.raises(ValueError, match="ruling not found: not-a-ruling"):
        oc_desk.cmd_fate(args("close", "not-a-ruling", "--note", "No."), cfg, caller_details=caller())
    assert calls == []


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


def _inspect_rulings_cache(cache_dir: Path) -> tuple[dict[str, str], dict[str, dict]]:
    conn = sqlite3.connect(str(cache_dir / "desk-rulings.sqlite3"))
    try:
        meta = dict(conn.execute("SELECT key, value FROM meta"))
        rows = {path: json.loads(raw) for path, raw in conn.execute("SELECT path, record_json FROM rulings")}
        return meta, rows
    finally:
        conn.close()


def test_read_rulings_cache_pins_sampled_tree_when_head_advances_mid_read(tmp_path, cfg, draft, monkeypatch):
    cfg = {**cfg, "cache_dir": str(tmp_path / "cache")}
    p1 = commit_ruling(cfg, draft, rid="DR-20261202-001", outcome="to-dan", at_ms=NOW - 3600000)
    t0 = oc_desk.git(cfg["nexus_data"], "rev-parse", "--verify", "HEAD:memory/rulings").strip()

    original_git = oc_desk.git
    state = {"advanced": False, "p2": None}

    def drift_after_rev_parse(nexus, *argv, **kw):
        result = original_git(nexus, *argv, **kw)
        if not state["advanced"] and argv[:3] == ("rev-parse", "--verify", "-q"):
            state["advanced"] = True
            # Advance HEAD between rev-parse(T0) and ls-tree: reader must list T0, never HEAD(T1).
            monkeypatch.setattr(oc_desk, "git", original_git)
            state["p2"] = commit_ruling(cfg, draft, rid="DR-20261202-002", outcome="to-dan", at_ms=NOW)
            monkeypatch.setattr(oc_desk, "git", drift_after_rev_parse)
        return result

    monkeypatch.setattr(oc_desk, "git", drift_after_rev_parse)
    rows_a = oc_desk.read_rulings(cfg)
    assert state["advanced"] and state["p2"] is not None
    assert [p for p, _ in rows_a] == [p1]
    meta, cached = _inspect_rulings_cache(Path(cfg["cache_dir"]))
    assert meta["tree"] == t0
    assert list(cached) == [p1]

    # Next read at HEAD=T1 incrementally fetches only the new ruling and stamps T1.
    calls = []
    monkeypatch.setattr(oc_desk, "git", lambda nexus, *argv, **kw: (calls.append((argv, kw)), original_git(nexus, *argv, **kw))[1])
    rows_b = oc_desk.read_rulings(cfg)
    t1 = original_git(cfg["nexus_data"], "rev-parse", "--verify", "HEAD:memory/rulings").strip()
    assert [p for p, _ in rows_b] == [p1, state["p2"]]
    assert [argv[0] for argv, _ in calls] == ["rev-parse", "ls-tree", "cat-file"]
    assert len(calls[2][1]["input_bytes"].splitlines()) == 1
    meta, cached = _inspect_rulings_cache(Path(cfg["cache_dir"]))
    assert meta["tree"] == t1 and sorted(cached) == [p1, state["p2"]]


def test_read_rulings_cache_concurrent_generation_interleaving_never_mixes_trees(tmp_path, cfg, draft, capsys, monkeypatch):
    cfg = {**cfg, "cache_dir": str(tmp_path / "cache")}
    p1 = commit_ruling(cfg, draft, rid="DR-20261201-001", outcome="to-dan", at_ms=NOW - 86400000)
    p2 = commit_ruling(cfg, draft, rid="DR-20261202-001", outcome="to-dan", at_ms=NOW - 7200000)
    # Seed warm cache at generation P.
    assert [p for p, _ in oc_desk.read_rulings(cfg)] == [p1, p2]

    # Part A: Reader A computes delta from P -> T0 (adding R3 active); before A commits, commit T1 closes R3
    # and adds R4, and Reader B publishes T1. Without transactional reconciliation, A would overwrite R3 back
    # to active while leaving B's R4 in place and stamping T0 (a literal T0+T1 mix). Since HEAD is still T1,
    # A adopts clean T1 instead of mixing T0+T1 or regressing the cache.
    p3 = commit_ruling(cfg, draft, rid="DR-20261202-002", outcome="to-dan", at_ms=NOW - 3600000)
    original_batch = oc_desk._batch_blobs
    interleaved_a = {"ran": False, "p4": None, "t1": None}

    def interleave_adopt_t1(nexus, entries):
        result = original_batch(nexus, entries)
        if not interleaved_a["ran"]:
            interleaved_a["ran"] = True
            monkeypatch.setattr(oc_desk, "_batch_blobs", original_batch)
            assert oc_desk.cmd_fate(args("close", "DR-20261202-002", "--note", "Answered."), cfg,
                                    caller_details=caller()) == 0
            capsys.readouterr()
            interleaved_a["p4"] = commit_ruling(cfg, draft, rid="DR-20261202-003", outcome="to-dan", at_ms=NOW - 1800000)
            interleaved_a["t1"] = oc_desk.git(cfg["nexus_data"], "rev-parse", "--verify", "HEAD:memory/rulings").strip()
            rows_b = oc_desk.read_rulings(cfg)
            assert {r["id"]: r["state"] for _, r in rows_b} == {
                "DR-20261201-001": "active",
                "DR-20261202-001": "active",
                "DR-20261202-002": "answered",
                "DR-20261202-003": "active",
            }
        return result

    monkeypatch.setattr(oc_desk, "_batch_blobs", interleave_adopt_t1)
    rows_a = oc_desk.read_rulings(cfg)
    assert interleaved_a["ran"]
    assert {r["id"]: r["state"] for _, r in rows_a} == {
        "DR-20261201-001": "active",
        "DR-20261202-001": "active",
        "DR-20261202-002": "answered",
        "DR-20261202-003": "active",
    }
    meta, cached = _inspect_rulings_cache(Path(cfg["cache_dir"]))
    assert meta["tree"] == interleaved_a["t1"]
    assert {r["id"]: r["state"] for r in cached.values()} == {
        "DR-20261201-001": "active",
        "DR-20261202-001": "active",
        "DR-20261202-002": "answered",
        "DR-20261202-003": "active",
    }
    # Next reader gets a pure warm hit on T1.
    calls, original_git = [], oc_desk.git
    monkeypatch.setattr(oc_desk, "git", lambda nexus, *argv, **kw: (calls.append(argv), original_git(nexus, *argv, **kw))[1])
    warm_ids = [r["id"] for _, r in oc_desk.read_rulings(cfg, outcomes=records.CARDS, states=("active",),
                                                         exclude_states=("wiped",))]
    assert warm_ids == ["DR-20261201-001", "DR-20261202-001", "DR-20261202-003"]
    assert [argv[0] for argv in calls] == ["rev-parse"]
    monkeypatch.setattr(oc_desk, "git", original_git)

    # Part B: Reader A computes delta for T0b (adding R5 active); before A commits, T1b closes R4,
    # deletes R1, adds R6, Reader B publishes T1b, and HEAD advances again to T2b (adds R7) so A
    # cannot adopt T1b and must reconcile T0b onto the T1b-populated cache without mixing T0b and T1b.
    p5 = commit_ruling(cfg, draft, rid="DR-20261202-004", outcome="to-dan", at_ms=NOW - 900000)
    t0b = oc_desk.git(cfg["nexus_data"], "rev-parse", "--verify", "HEAD:memory/rulings").strip()
    interleaved_b = {"ran": False, "p6": None, "p7": None}

    def interleave_reconcile_t0b(nexus, entries):
        result = original_batch(nexus, entries)
        if not interleaved_b["ran"]:
            interleaved_b["ran"] = True
            monkeypatch.setattr(oc_desk, "_batch_blobs", original_batch)
            # Modify R4 (close), delete R1 from Git, and add R6 -> T1b.
            assert oc_desk.cmd_fate(args("close", "DR-20261202-003", "--note", "Closed in T1b."), cfg,
                                    caller_details=caller()) == 0
            capsys.readouterr()
            repo = Repo(Path(cfg["nexus_data"]))
            oc_desk.git(cfg["nexus_data"], "rm", "-f", "--", p1)
            repo.commit("Remove R1 in T1b.")
            interleaved_b["p6"] = commit_ruling(cfg, draft, rid="DR-20261202-005", outcome="to-dan", at_ms=NOW - 600000)
            rows_b = oc_desk.read_rulings(cfg)
            assert {r["id"]: r["state"] for _, r in rows_b} == {
                "DR-20261202-001": "active",
                "DR-20261202-002": "answered",
                "DR-20261202-003": "answered",
                "DR-20261202-004": "active",
                "DR-20261202-005": "active",
            }
            # Advance HEAD again to T2b so A's HEAD re-check sees T2b != live_tree(T1b).
            interleaved_b["p7"] = commit_ruling(cfg, draft, rid="DR-20261202-006", outcome="to-dan", at_ms=NOW - 300000)
        return result

    monkeypatch.setattr(oc_desk, "_batch_blobs", interleave_reconcile_t0b)
    rows_a2 = oc_desk.read_rulings(cfg)
    assert interleaved_b["ran"]
    expected_t0b = {
        "DR-20261201-001": "active",
        "DR-20261202-001": "active",
        "DR-20261202-002": "answered",
        "DR-20261202-003": "active",
        "DR-20261202-004": "active",
    }
    assert {r["id"]: r["state"] for _, r in rows_a2} == expected_t0b
    meta, cached = _inspect_rulings_cache(Path(cfg["cache_dir"]))
    assert meta["tree"] == t0b
    assert {r["id"]: r["state"] for r in cached.values()} == expected_t0b
    assert sorted(cached) == sorted([p1, p2, p3, interleaved_a["p4"], p5])

    # Next reader at HEAD=T2b syncs cleanly from pure T0b to pure T2b.
    rows_c = oc_desk.read_rulings(cfg)
    assert {r["id"]: r["state"] for _, r in rows_c} == {
        "DR-20261202-001": "active",
        "DR-20261202-002": "answered",
        "DR-20261202-003": "answered",
        "DR-20261202-004": "active",
        "DR-20261202-005": "active",
        "DR-20261202-006": "active",
    }


def test_read_rulings_cache_warm_read_snapshot_and_error_generation_isolation(tmp_path, cfg, draft, monkeypatch):
    cfg = {**cfg, "cache_dir": str(tmp_path / "cache")}
    p1 = commit_ruling(cfg, draft, rid="DR-20261202-001", outcome="to-dan", at_ms=NOW - 3600000)
    p2 = commit_ruling(cfg, draft, rid="DR-20261202-002", outcome="to-dan", at_ms=NOW - 1800000)
    valid_p2 = oc_desk.git(cfg["nexus_data"], "show", "HEAD:" + p2).encode()
    # Warm cache at T0 = {p1, p2}.
    assert [p for p, _ in oc_desk.read_rulings(cfg)] == [p1, p2]

    # Part A: Warm reader A checks meta['tree'] == T0; before A's SELECT runs, T1 corrupts p2 and
    # Reader B deletes p2 and clears meta['tree']. A's WAL read transaction still sees exact T0.
    original_query = oc_desk._query_cached_rulings
    warm_state = {"ran": False, "b_errors": []}

    def interleave_during_warm_read(conn, **kw):
        if not warm_state["ran"]:
            warm_state["ran"] = True
            monkeypatch.setattr(oc_desk, "_query_cached_rulings", original_query)
            _seed_commit(cfg, {p2: b"# broken p2\n"}, "Break p2 in T1.")
            rows_b = oc_desk.read_rulings(cfg, errors=warm_state["b_errors"])
            assert [p for p, _ in rows_b] == [p1]
            assert [e["path"] for e in warm_state["b_errors"]] == [p2]
        return original_query(conn, **kw)

    monkeypatch.setattr(oc_desk, "_query_cached_rulings", interleave_during_warm_read)
    rows_warm = oc_desk.read_rulings(cfg)
    assert warm_state["ran"]
    assert [p for p, _ in rows_warm] == [p1, p2]

    # Part B: Reader A observes broken T1 (p2 fails to parse); before A commits, T2 fixes p2 and B
    # publishes T2. When HEAD stays at T2, A adopts clean T2 with no stale T1 parse error.
    original_batch = oc_desk._batch_blobs
    fix_adopt = {"ran": False}

    def interleave_fix_adopt(nexus, entries):
        result = original_batch(nexus, entries)
        if not fix_adopt["ran"]:
            fix_adopt["ran"] = True
            monkeypatch.setattr(oc_desk, "_batch_blobs", original_batch)
            _seed_commit(cfg, {p2: valid_p2}, "Fix p2 in T2.")
            assert [p for p, _ in oc_desk.read_rulings(cfg)] == [p1, p2]
        return result

    monkeypatch.setattr(oc_desk, "_batch_blobs", interleave_fix_adopt)
    errs_adopt = []
    rows_adopt = oc_desk.read_rulings(cfg, errors=errs_adopt)
    assert fix_adopt["ran"]
    assert [p for p, _ in rows_adopt] == [p1, p2]
    assert errs_adopt == []

    # Part C: When T1b breaks p2, Reader A observes T1b, then T2b fixes p2 and B publishes T2b,
    # and HEAD advances again to T3b (so A reconciles T1b): A removes T2b's p2 from rulings,
    # leaves tree unstamped, returns only [p1], and reports p2 in errors (never p2 in both).
    _seed_commit(cfg, {p2: b"# broken again\n"}, "Break p2 in T1b.")
    reconcile_err = {"ran": False}

    def interleave_fix_then_advance(nexus, entries):
        result = original_batch(nexus, entries)
        if not reconcile_err["ran"]:
            reconcile_err["ran"] = True
            monkeypatch.setattr(oc_desk, "_batch_blobs", original_batch)
            _seed_commit(cfg, {p2: valid_p2}, "Fix p2 in T2b.")
            assert [p for p, _ in oc_desk.read_rulings(cfg)] == [p1, p2]
            commit_ruling(cfg, draft, rid="DR-20261202-003", outcome="to-dan", at_ms=NOW)
        return result

    monkeypatch.setattr(oc_desk, "_batch_blobs", interleave_fix_then_advance)
    errs_reconcile = []
    rows_reconcile = oc_desk.read_rulings(cfg, errors=errs_reconcile)
    assert reconcile_err["ran"]
    assert [p for p, _ in rows_reconcile] == [p1]
    assert [e["path"] for e in errs_reconcile] == [p2]
    meta, cached = _inspect_rulings_cache(Path(cfg["cache_dir"]))
    assert "tree" not in meta and list(cached) == [p1]


# ------------------------------------------------------------------ U06-L2 · canonical addresses & allocator offer

def test_u06_target_of_precedence_and_steer_argv_socket_and_allocator_offer(tmp_path, cfg, capsys):
    # Precedence: role: > socket:[ap:S] > session:<sid> > program:[ap:P], keeping fallback_program.
    sock_item = {
        "ref": "B0300.1", "text": "Worker asks.", "program": "[ap:31RYU5]",
        "reply": "socket:[ap:SOCK01]", "sid": "cc-stale-worker",
    }
    addr = oc_desk.target_of(sock_item)
    assert addr == {"target": "socket:[ap:SOCK01]", "sid": None, "socket": "[ap:SOCK01]",
                    "fallback_program": "[ap:31RYU5]"}
    argv = oc_desk.steer_argv(sock_item, "Desk-014", "returned", tmp_path / "message.txt")
    assert argv[0] == "socket:[ap:SOCK01]"
    assert "--fallback-program" in argv and argv[argv.index("--fallback-program") + 1] == "[ap:31RYU5]"
    assert "--sid" not in argv and "--force" not in argv

    # Offered allocator's own notice (sender_kind == "allocator", reply == "role:allocator") IS accepted by cmd_run
    # and steer_argv emits ["role:allocator", ...] with zero --sid/--force; non-allocator messages to role:allocator
    # stay unaccepted!
    alloc_own = {
        "ref": "B0300.2", "text": "Pool quota notice.", "sender_kind": "allocator", "reply": "role:allocator",
    }
    alloc_other = {
        "ref": "B0300.3", "text": "Someone else asks allocator.", "reply": "role:allocator",
    }
    alloc_argv = oc_desk.steer_argv(alloc_own, "Desk-014", "returned", tmp_path / "message.txt")
    assert alloc_argv[0] == "role:allocator"
    assert "--sid" not in alloc_argv and "--force" not in alloc_argv
    with pytest.raises(ValueError, match="role target"):
        oc_desk.steer_argv(alloc_other, "Desk-014", "returned", tmp_path / "message.txt")

    batch_path = tmp_path / "batch_u06.json"
    batch_path.write_text(json.dumps({
        "format": "desk-batch/1", "batch": "B0300", "source": "engine",
        "items": [alloc_own, alloc_other],
    }))
    rc = oc_desk.cmd_run(args("run", "--batch-file", str(batch_path), "--json"), cfg,
                         start_seat=lambda *a, **k: {"execution_id": "cc-fake"}, caller_details=caller())
    assert rc == 0
    run_doc = json.loads(capsys.readouterr().out)
    assert run_doc["items"][0]["accepted"] is True
    assert run_doc["items"][1]["accepted"] is False


def test_desk_finish_prints_one_line_by_default_and_keeps_json(tmp_path, cfg, db, draft, capsys):
    directory, run, _ = launch(tmp_path, cfg)
    file = write_draft(directory, run, draft, outcome="to-dan")
    assert oc_desk.cmd_rule(args("rule", "--run", run["run"], "--file", str(file)), cfg, db=db,
                            caller_details=caller(), ingest=lambda c: {"exit": 0}) == 0
    capsys.readouterr()
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"]), cfg, caller_details=caller(),
                              steer_fn=lambda argv: (0, "delivered")) == 0
    text_out = capsys.readouterr().out.strip()
    assert text_out == f"{run['run']} finished · 1 item · 1 card · notice delivered"
    assert "{" not in text_out and len(text_out.encode("utf-8")) < 120
    assert oc_desk.cmd_finish(args("finish", "--run", run["run"], "--json"), cfg, caller_details=caller(),
                              steer_fn=lambda argv: (0, "delivered")) == 0
    json_out = json.loads(capsys.readouterr().out)
    assert json_out["run"] == run["run"] and json_out["state"] == "finished"
