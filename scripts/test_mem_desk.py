"""Desk tests use only temporary indexes, repositories and injected transports."""
from copy import deepcopy
import json
from pathlib import Path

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
    # Over the inbox batch's cap it is still cut, never silently: its last line names each cut ruling and its read.
    assert len(notice) <= oc_steer.INBOX_CAP and notice.endswith("oc.sh desk settled --since 24h")
    kept, line = notice.split(f"…\n✂️ Cut at {oc_steer.INBOX_CAP:,} characters: ")
    cut = line.split(". Each reads whole in oc.sh desk history --json\nWhole cards: oc.sh desk cards --open")[0]
    whole = [row[2:].split(" · ")[0] for row in kept.split("\n") if row.startswith("· ") and row.endswith("accepts).")]
    ids = [c["id"] for c in cards]
    assert whole and whole == ids[:len(whole)] and cut.split(", ") == ids[len(whole):]
    monkeypatch.setattr(oc_steer, "INBOX_CAP", 3000)   # the one number, read from oc_steer, never a copy
    small = records.card_notice({"batch": "B0231"}, cards[:3], 3)
    assert len(small) <= 3000 and "✂️ Cut at 3,000 characters: DR-20261202-001, DR-20261202-002, DR-" in small
    assert "answer: tell the Manager" in records.card_text(card)
    path = tmp_path / "memory"
    path.mkdir()
    (path / "desk-modes.yaml").write_text("default: {bar: [1], grill: required}\n")
    assert records.load_modes(tmp_path)["default"]["bar"] == [1]


def test_a_shown_ruling_the_size_of_dr_025_reaches_the_manager_whole():
    """DR-20261203-025 (2,654 characters, decided, show_dan) was cut mid-sentence by the notice's old 1,499 budget.
    Within the inbox batch's INBOX_CAP, read from oc_steer, the notice carries it whole and cuts nothing."""
    ruling = ("Routed to you. Run it beside P3–P7; it waits on none of them.\n\n" * 50)[:2654]
    assert len(ruling) == 2654
    shown = {"id": "DR-20261203-025", "item": {"program": "[ap:KAGHVA]"}, "question": "Who packs nexus-data?",
             "outcome": "decided", "ruling": ruling}
    notice = records.card_notice({"desk": "Desk-029", "batch": "B0295"}, [], 1, [shown])
    assert " ".join(ruling.split()) in notice and "…" not in notice and "✂️" not in notice
    assert oc_steer.MANAGER_CAP < len(notice) <= oc_steer.INBOX_CAP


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


def test_rule_commit_exists_before_send_and_finish_syncs(tmp_path, cfg, db, draft, capsys):
    directory, run, _ = launch(tmp_path, cfg)
    file = write_draft(directory, run, draft)
    events = []
    real = MemoryWriter(cfg["nexus_data"], cfg["state_dir"])
    class Writer:
        def commit(self, files, message):
            sha = real.commit(files, message)
            events.append("commit")
            assert "Reason:" in message and "Level: 5" in message and "Written-By: desk cc-fake" in message
            return sha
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
    assert "--sid" in argv and "--force" in argv and "--asks" in argv
    real = MemoryWriter(cfg["nexus_data"], cfg["state_dir"])
    rel = "memory/rulings/2026/12/02/DR-20261202-005--none--seed.md"
    real.commit({rel: b"written: {desk: Desk-023}\n"}, "Seed.")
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
    MemoryWriter(cfg["nexus_data"], cfg["state_dir"]).commit({path: formats.render_ruling(ruling).encode()},
        oc_desk.commit_message(f"L5 · {rid} · {outcome}", "test", "desk cc-fake"))
    return path


def test_history_reads_every_outcome_newest_first_read_only_and_names_an_unreadable_file(
        tmp_path, cfg, draft, capsys, monkeypatch):
    # NOW is 2026-12-02 11:30 UTC: one ruling the day before (30 h ago), two today, and a damaged file today.
    commit_ruling(cfg, draft, rid="DR-20261201-001", outcome="settled", at_ms=NOW - 30 * 3600000)
    commit_ruling(cfg, draft, rid="DR-20261202-001", outcome="to-dan", at_ms=NOW - 2 * 3600000, state="answered")
    commit_ruling(cfg, draft, rid="DR-20261202-002", outcome="parked", at_ms=NOW - 3600000, program=None)
    MemoryWriter(cfg["nexus_data"], cfg["state_dir"]).commit(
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
    assert "overrule DR-20261202-020" in message and message.endswith("[/desk:DR-20261202-020]")
    assert not records.evaluate({**draft, "ruling": ""}, db, modes()).allowed
    gate = {"hard_to_reverse": True, "surprising_without_context": True, "real_tradeoff": True, "why": "All three."}
    assert "must be to-dan" in "\n".join(records.evaluate({**draft, "gate1": gate}, db, modes()).reasons)
    bad = {"n": 1, "basis": "quoted", "load_bearing": False, "q": "?", "a": "!", "ref": REF, "quote": "Hold it back."}
    assert "did not verify" in "\n".join(records.evaluate({**draft, "notes": [bad]}, db, modes()).reasons)


def test_to_manager_needs_its_matter_and_a_recommendation_and_fits_the_managers_bound(db, draft):
    draft.update(outcome="to-manager", recommend=None)
    assert "recommendation for the Manager" in "\n".join(records.evaluate(draft, db, modes()).reasons)
    draft.update(recommend="Act now on Dan's behalf: merge; then tell him.", ruling="A long matter. " * 600)
    result = records.evaluate(draft, db, modes())
    assert result.allowed
    ruling = records.build_ruling(draft, result, {"ref": "B0231.1", "program": "[ap:KAGHVA]",
        "sender": "Conductor -009 of [ap:KAGHVA]"}, ruling_id="DR-20261202-021", desk="Desk-014",
        run="DK-20261202-111830", session="cc-fake", now=NOW, to="primary", label="Desk-014 asks")
    assert ruling["sent"]["state"] == "sending" and ruling["sent"]["to"] == "primary"
    message = records.compose_message(ruling)
    assert len(message) <= oc_steer.INBOX_CAP   # the Desk's one bound to the primary, read from oc_steer
    assert message.startswith("[desk:DR-20261202-021] Passed up to the Manager by the Desk")
    assert "Recommended: Act now on Dan's behalf" in message and "Dan sees this either way" in message
    assert "oc.sh desk close DR-20261202-021" in message and message.endswith("[/desk:DR-20261202-021]")
    card = records.card_text(ruling)
    assert "Recommended to the Manager: Act now" in card and ("A long matter. " * 600).strip() in card   # whole
    basic = "A basic matter, the size of DR-20261203-025. " * 59   # 2,655 characters: whole, never cut at 1,300
    assert basic.strip() in records.compose_message({**ruling, "ruling": basic})
    assert "show_dan must be true or false" in records.validate_draft({**draft, "show_dan": "yes"})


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
    directory, run, _ = launch(tmp_path, cfg)
    sent = rule(cfg, db, directory, run, draft, "decided", notes=[], ruling="Merge and restart.")
    assert sent[0][0] == "[ap:31RYU5]" and sent[0][sent[0].index("--under") + 1] == oc_desk.DESK_PERMISSION
    assert "--rules" in sent[0] and "--record" in sent[0]
    assert "Decided by the Desk, acting as the Manager" in Path(sent[0][sent[0].index("--file") + 1]).read_text()
    sent = rule(cfg, db, directory, run, draft, "to-manager", recommend="Show Dan first: he asked to hear of "
                "restarts today.")
    assert sent[0][:4] == ["--manager", "primary", "--desk", "001"] and "--asks" in sent[0]
    assert "--record" not in sent[0]
    passed = [r for _, r in oc_desk.read_rulings(cfg) if r["outcome"] == "to-manager"][0]
    assert passed["sent"]["to"] == "primary" and passed["sent"]["label"] == "Desk-001 asks"
    assert oc_desk.read_run(cfg, run["run"])[1]["items"][0]["sent"] == "delivered"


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
    assert "Done by the Desk; Dan should see (1):" in notices[0] and "decided: Restarted the proxy." in notices[0]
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
