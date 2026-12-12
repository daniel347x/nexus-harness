from types import SimpleNamespace
import json
import zlib

import pytest

from memory import edges, l1_history as l1, l1_migration, l45_files as l45, store

SESSION = {"key": "claude:cc-fixture", "id": "cc-fixture", "chosen_name": "Manager-Session-351",
           "created_at": 1000, "archived_at": 10000}


@pytest.mark.parametrize("text", [
    "Greetings! Please `node.read` the page", "Greetings! Please node.read the page",
    "WATCH COVERAGE NOTICE: no watch", "RUN-ON TAP DETECTION", "RUN-ON TAP TEST",
    "UPGRADE WATCH: new version", "AUTOMATED ACCOUNT SWITCH COMPLETE", "AUTOMATED ACCOUNT SWITCH FAILED",
    "Thumb strip diagnostics are here", "<task-notification>done", "<subagent sessionID=x>",
    "# The strip diagnostics from the phone\n\nThumb strip diagnostics · format 2",
    "Finish and send diagnostics (this page; no audio or draft text):\n{}",
    "# A report\n\nFinish and send diagnostics (this page; no audio or draft text):\n{}",
    '{\n  "report": "Send record investigation v1",\n  "family": "phone Send"\n}',
    '{"report":"Send record investigation v1","family":"OpenCode Manager"}',
    '# Send diagnostics\n\n{\n  "report": "Send record investigation v1"\n}',
    "[Request interrupted by user]", "continue", "Heads-up from 351",
    "📦 Batch B0231", "⚡ Urgent B0232", "📥25 · question",
    "MESSAGE FOR DAN", "RTM question · halt",
    "Inbox-048 writes: a batch", "Conductor -012 of [ap:FEJ9TL] writes: a question",
    "Seat allocator writes: a notice", "Engine check writes: a check (from Engine check, not Dan)",
    "Desk-014 rules, under [ap:P]: a ruling", "Manager-Session-351 writes: a steer",
])
def test_script_heads_and_labels_drop(text):
    assert l1.classify_turn({"role": "user", "text": text}).kind == "drop"


@pytest.mark.parametrize("origin", ["task-notification", "synthetic", "relay", "interrupt"])
def test_origins_drop_before_relay(origin):
    v = l1.classify_turn({"role": "user", "origin": origin, "text": "Dan rules: these are relayed words"})
    assert v.kind == "drop" and v.reason == "origin:" + origin


def test_genuine_commentary_about_diagnostics_is_kept():
    v = l1.classify_turn({"role": "user", "text":
        "# Strip diagnostics does nothing on the phone\n\nI tried to get the diagnostics, but nothing happened."})
    assert v.kind == "dan"


def test_genuine_commentary_about_send_record_is_kept():
    v = l1.classify_turn({"role": "user", "text":
        '# The Send record investigation v1 report\n\nI copied the report, but my message still did not send.'})
    assert v.kind == "dan"


@pytest.mark.parametrize("text", [
    "Manager factual coordination—not a new Dan ruling. An agent's coordination update.",
    "Manager factual coordination from 217-e, not a new Dan ruling: a handoff.",
])
def test_historical_manager_coordination_marker_is_not_dan(text):
    verdict = l1.classify_turn({"role": "user", "text": text})
    assert verdict.kind == "drop" and verdict.reason == "head:manager-coordination"
    assert l1.paragraph_class(text) == "pasted"


def test_commentary_about_manager_coordination_is_still_dans():
    text = "I want Manager factual coordination kept separate from my words."
    assert l1.classify_turn({"role": "user", "text": text}).kind == "dan"
    assert l1.paragraph_class(text) == "said"


def test_relay_strips_tail_and_managers_addition():
    v = l1.classify_turn({"role": "user", "text": 'Dan rules: "Just bring the whole thing live."\n\n'
        "Manager-Session-351 adds (its reading, not Dan's): An agent's opinion.\n"
        "(relayed by Manager-Session-351)"})
    assert v.kind == "relayed" and v.text == '"Just bring the whole thing live."'


def test_reply_wrapper_and_unsure():
    text = '**↩ REPLY TO AN EARLIER MESSAGE.**\nTurn id: `msg-42`\nIt began: “not his words”\n\n'
    v = l1.classify_turn({"role": "user", "text": text + "**User says:**\nDo it now, please."})
    assert (v.kind, v.text, v.replies_to) == ("dan", "Do it now, please.", "msg-42")
    doc = l1.make_doc(SESSION, {"seq": 4, "role": "user", "text": text, "ts": 1000})
    assert all(c["class"] == "unsure" for c in doc["chunks"][2:])


@pytest.mark.parametrize(("text", "expected"), [
    ("```python\nprint('hello')\n```", "pasted"), ("> an agent wrote these words", "pasted"),
    ('{"an": "object"}', "pasted"), ("[1, 2, 3]", "pasted"),
    ("Manager-Session-351 writes: a copied message", "pasted"),
    ("Copied text (from Engine check, not Dan)", "pasted"),
    ("$ echo hello\n$ echo world", "pasted"), ("Traceback\nValueError: bad input", "pasted"),
    ("| a | b |\n| c | d |", "unsure"), ("[ap:AAAA] [ap:BBBB] [ap:CCCC]", "unsure"),
    ("I want [ap:AAAA] [ap:BBBB] [ap:CCCC] done.", "said"),
    ("No shadow. Just bring it live.", "said"),
])
def test_paragraph_classes(text, expected):
    assert l1.paragraph_class(text) == expected


def test_stamps_and_context_and_edges(tmp_path):
    text = ("I confirm DR-20261202-014 for [ap:31RYU5].\n\n"
            "[desk:DR-20261202-014] Agent text is never his words. [/desk:DR-20261202-014]\n\n"
            "And carry on with the job.")
    doc = l1.make_doc(SESSION, {"id": "turn-id", "seq": 2, "role": "user", "text": text, "ts": 2000},
                      {"id": "assistant-id", "seq": 1, "text": "the Manager's prior words"})
    assert doc["key"] == "h:claude:cc-fixture#turn-id"
    assert [c["retrievable"] for c in doc["chunks"][:2]] == [0, 0]
    assert "Agent text" not in "\n".join(c["text"] for c in doc["chunks"])
    assert any(e["rel"] == "appears_in" for e in doc["edges"])
    assert any(e["rel"] == "confirms" for e in doc["edges"])
    assert any(e["rel"] == "replies_to" and e["dst"].endswith("#assistant-id") for e in doc["edges"])


def test_missing_stamp_close_stops_at_paragraph_end():
    text, es = edges.cut_stamps("Before [desk:DR-20261202-001] copied text\n\nAfter.", "wf:page", 3)
    assert text == "Before \n\nAfter." and es[0]["rel"] == "appears_in"


def test_each_ruling_in_a_batch_notice_is_its_own_stamped_span():
    """A notice carries every ruling whole inside its own matching stamps, so the memory cuts each one and no Desk
    text reaches Dan's or the Manager's words; the notice's own sentence stays."""
    from memory import desk_records
    card = {"id": "DR-20261202-001", "outcome": "to-dan", "state": "active", "title": "First card",
            "question": "Which way?", "ruling": "The Desk's first ruling text.", "recommend": "This way.",
            "item": {"program": "[ap:31RYU5]"}}
    done = {"id": "DR-20261202-002", "outcome": "decided", "state": "overruled", "title": "Second ruling",
            "question": "Settled?", "ruling": "The Desk's second ruling text.", "item": {"program": "[ap:31RYU5]"}}
    notice = desk_records.card_notice({"desk": "Desk-014", "batch": "B0231"}, [card], 1, [done])
    clean, es = edges.cut_stamps(notice, "h:claude:cc-fixture#turn", 1)
    assert "The Desk's first ruling text." not in clean and "First card" not in clean
    assert "The Desk's second ruling text." not in clean and "Second ruling" not in clean
    assert [(edge["src"], edge["dst_level"]) for edge in es] == [
        ("ruling:DR-20261202-001", 1), ("ruling:DR-20261202-002", 1)]
    assert "🃏 From Desk-014, batch B0231" in clean


def test_ingest_fakes_and_removes_newly_dropped_turn(tmp_path, monkeypatch):
    db = store.open_index(tmp_path / "index.sqlite3")
    monkeypatch.setattr(l1, "live_turns", lambda *a, **kw: [])
    session = {**SESSION, "turns": [{"seq": 0, "id": "id", "role": "user", "ts": 2000,
                                   "text": "These are his original words."}]}
    args = SimpleNamespace(store=db, full=True)
    result = l1.ingest(args, {}, sessions=[session])
    assert result["kept"] == 1
    assert db.execute("SELECT count(*) FROM fts_l1").fetchone()[0] == 1
    session["turns"][0]["text"] = "WATCH COVERAGE NOTICE"
    l1.ingest(args, {}, sessions=[session])
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
    db.close()


def test_filter_revision_removes_a_historical_coordination_doc_and_its_false_quote(tmp_path, monkeypatch):
    db = store.open_index(tmp_path / "index.sqlite3")
    monkeypatch.setattr(l1, "live_turns", lambda *a, **kw: [])
    key = f"h:{SESSION['key']}#coordination"
    text = "Manager factual coordination—not a new Dan ruling. The Manager's own update."
    db.upsert_doc({"key": key, "level": 1, "kind": "turn", "author": "dan", "event_ts": 1000},
                  [{"text": text, "class": "said"}])
    db.upsert_doc({"key": "wf:quoted", "level": 2, "kind": "anchor-point", "author": "manager",
                   "event_ts": 2000, "meta_json": {"quotes": {"spans": 1, "verified": 1}}},
                  [{"text": text, "class": "manager"}],
                  [{"src": "wf:quoted¶0", "rel": "quotes", "dst": key + "¶0", "how": "verified",
                    "meta_json": {"quote": "not a new Dan ruling"}}])
    store.set_watermark(db, "l1_history", cursor_int=99999)
    store.update_manifest(db, l1_reply_version=l1.REPLY_VERSION)
    result = l1.ingest(SimpleNamespace(store=db, full=False), {}, sessions=[{**SESSION, "turns": [
        {"seq": 0, "id": "coordination", "role": "user", "text": text}]}])
    assert result["deleted"] == 1
    assert result["removed_turns"] == [{"ref": key, "reason": "head:manager-coordination"}]
    assert db.chunk_by_ref(key) is None
    assert not db.execute("SELECT 1 FROM edges WHERE rel='quotes'").fetchone()
    assert db.chunk_by_ref("wf:quoted")["meta"]["quotes"]["verified"] == 0
    assert store.get_manifest(db)["l1_filter_version"] == l1.FILTER_VERSION
    db.close()


def test_history_reader_is_read_only_and_excludes_workers(tmp_path):
    import sqlite3
    from oc_history import DDL, SESSION_COLUMNS
    path = tmp_path / "history.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(DDL)

    def session(key, role, source):
        row = dict.fromkeys(SESSION_COLUMNS)
        row.update(key=key, unit_key="unit", backend="claude", id=key, native_uuid=key,
                   kind="manager-session", role=role, created_at=1000, last_at=2000,
                   models_json="[]", levels_json="[]", turns=0, turn_facts_json="{}",
                   source_json=json.dumps(source), raw_bytes=0, witness="w", body_sha256="s",
                   body_bytes=0, archived_at=5, archive_version=4, is_subagent=0)
        db.execute("INSERT INTO sessions VALUES(" + ",".join("?" for _ in SESSION_COLUMNS) + ")",
                   [row[name] for name in SESSION_COLUMNS])

    session("a", "manager", {})
    session("b", "manager", {"labels": {"kind": "proxy"}})
    session("c", "worker", {})
    for key in ("a", "b", "c"):
        db.execute("INSERT INTO bodies VALUES(?,?,?)", (key, "zlib-json", zlib.compress(b"[]")))
    db.commit()
    before = path.read_bytes()
    rows = l1.history_rows(archive_path=path)
    assert [r["key"] for r in rows] == ["a"] and l1.decode_turns(rows[0]) == []
    assert rows[0]["_session_turns"] == {}
    assert path.read_bytes() == before
    db.close()


def test_real_history_turn_count_column_is_not_the_body():
    turn = {"seq": 0, "role": "user", "text": "These are his dated words."}
    row = {"turns": 1, "codec": "zlib-json", "body": zlib.compress(json.dumps([turn]).encode())}
    assert l1.session_turns(row) == [turn]


def test_live_reducer_host_role_and_transient_only(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    cwd = "/some_dir/manager-sessions"
    folder = tmp_path / "-some-dir-manager-sessions"
    folder.mkdir()
    (folder / "fixture.jsonl").write_text("{}\n")
    session = {**SESSION, "cwd": cwd}
    class Host:
        def call(self, method, **kwargs):
            assert method == "state" and kwargs["wait"] is False
            return {"role": "Manager"}
    docs = l1.live_turns(db, sessions=[session], host=Host(), projects=tmp_path, agy=False,
                         reducer=lambda p: SimpleNamespace(turns=[
                             {"seq": 0, "id": "fresh", "role": "user", "text": "These fresh words are mine."}]))
    assert len(docs) == 1 and docs[0]["live"] and db.live_info["on"]
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
    class Unavailable:
        def call(self, *a, **kw):
            raise RuntimeError("host unavailable")
    assert l1.live_turns(db, sessions=[session], host=Unavailable(), projects=tmp_path, agy=False) == []
    assert not db.live_info["on"] and "host unavailable" in db.live_info["reason"]
    db.close()


def _turn_session(text):
    return {**SESSION, "turns": [{"seq": 0, "id": "turn", "role": "user", "ts": 2000, "text": text}]}


def test_pending_safe_migration_is_unchanged_on_its_second_pass(tmp_path, monkeypatch):
    """The retained-paragraph fallback keeps no database row identity in its fingerprint."""
    db = store.open_index(tmp_path / "index.sqlite3")
    monkeypatch.setattr(l1, "live_turns", lambda *a, **kw: [])
    key = "h:claude:cc-fixture#turn"
    text = "A first paragraph with his exact original words."
    changed = text + "\n\nA new paragraph added after the first pass."
    args = SimpleNamespace(store=db, full=True)
    l1.ingest(args, {}, sessions=[_turn_session(text)])
    db.add_edges([{"src": "wf:unknown¶3", "rel": "quotes", "dst": key + "¶2", "how": "verified"}])
    store.update_manifest(db, l1_reply_version="0")
    db.commit()
    first = l1.ingest(args, {}, sessions=[_turn_session(changed)])
    assert first["changed"] == 1 and first["migration"]["pending"]
    assert "A first paragraph with his exact original words." in db.doc_text(key)
    generation = store.get_manifest(db)["vec_generation"]
    second = l1.ingest(args, {}, sessions=[_turn_session(changed)])
    assert second["changed"] == 0 and second["migration"]["pending"]
    assert store.get_manifest(db)["vec_generation"] == generation
    db.close()


QUOTED = "Just bring the whole thing live today."
FIRST = ("This first paragraph of his own words is deliberately long enough that the paragraph chunker "
         "keeps it as a chunk of its own, because a paragraph shorter than two hundred characters "
         "joins the next paragraph of the same class and heading, and this fixture needs the first "
         "paragraph to keep its separate identity when the turn is re-read after the correction.")
SECOND = ("This second paragraph is also deliberately long enough to stand alone in the paragraph "
          "chunker, and it ends with the exact sentence that the Desk ruling quotes as its basis. "
          "The sentence itself is what the quotation edge must recover, not a paragraph number. ")


@pytest.mark.parametrize("legacy", [False, True])
def test_ruling_rests_on_quote_remaps_and_clears_pending(tmp_path, monkeypatch, legacy):
    """Structured L5 repair supplies missing edge metadata before a later L1 pass clears pending."""
    from memory import formats
    from test_mem_l3 import live_desk, issue_ruling
    db = store.open_index(tmp_path / "index.sqlite3")
    monkeypatch.setattr(l1, "live_turns", lambda *a, **kw: [])
    monkeypatch.setattr(formats, "parse_grill_note",
                        lambda text: pytest.fail("Ingest must never parse rendered grill notes"))
    key = "h:claude:cc-fixture#turn"
    old_text = FIRST + "\n\n" + SECOND + QUOTED
    new_text = SECOND + QUOTED + "\n\n" + FIRST
    args = SimpleNamespace(store=db, full=True)
    l1.ingest(args, {}, sessions=[_turn_session(old_text)])
    old_ref = key + "¶3"
    assert db.chunk_by_ref(old_ref)["text"].endswith(QUOTED)
    payload = {"title": "A quoted basis", "outcome": "settled", "state": "active",
              "question": "Did he ask for live operation?", "ruling": "Yes.",
              "written": {"by": "desk fixture", "at": "2026-12-02T07:00:00Z"},
              "rests_on": [{"ref": old_ref, "level": 1, "verified": True}],
              "notes": [{"n": 1, "basis": "quoted", "level": 1, "load_bearing": True,
                         "q": "Is this invented quotation exact?", "a": "No.",
                         "quote": "An invented direction must not replace his actual words.", "ref": old_ref},
                        {"n": 2, "basis": "quoted", "level": 1, "load_bearing": True,
                         "q": "Did he ask for live operation?", "a": "Yes.",
                         "quote": QUOTED, "ref": old_ref}]}
    desk = live_desk(tmp_path)
    ruling = issue_ruling(desk, **payload)
    l5_args = SimpleNamespace(store=db, full=False)
    l5_cfg = {"engine_store_path": str(desk.store.path)}
    l45.ingest_rulings(l5_args, l5_cfg, desk=desk)
    stored = db.execute("SELECT * FROM edges WHERE rel='rests_on'").fetchone()
    assert stored["how"] == "verified" and json.loads(stored["meta_json"])["quote"] == QUOTED
    if legacy:
        modified = db.execute("SELECT modified_ts FROM docs WHERE key=?", (stored["src"],)).fetchone()[0]
        built = l45.ruling_document(db, ruling, modified=modified)
        old_edges = [{**edge, "meta_json": {}} if edge["rel"] == "rests_on" else edge
                     for edge in built[2]]
        old = l45.pages.finish_doc({k: v for k, v in built[0].items()
                                   if k not in ("content_sha", "page_sha")}, built[1], old_edges)
        l45.replace_document(db, old)
    store.update_manifest(db, l1_reply_version="0",
                          l1_reply_pending_json=json.dumps([{"ref": key, "reason": "fixture"}]))
    db.commit()
    if legacy:
        pending = l1.ingest(args, {}, sessions=[_turn_session(new_text)])
        assert pending["migration"]["pending"]
        assert json.loads(store.get_manifest(db)["l1_reply_pending_json"])
        repaired = l45.ingest_rulings(l5_args, l5_cfg, desk=desk)
        assert repaired["mode"] == "rebuild"
        assert l45.ingest_rulings(l5_args, l5_cfg, desk=desk)["mode"] == "incremental"
    result = l1.ingest(args, {}, sessions=[_turn_session(new_text)])
    assert result["migration"]["reverified"] == 1 and result["migration"]["remapped"] == 1
    assert json.loads(store.get_manifest(db)["l1_reply_pending_json"]) == []
    remapped = db.execute("SELECT dst,how,meta_json FROM edges WHERE rel='rests_on'").fetchone()
    assert (remapped["dst"], remapped["how"]) == (key + "¶2", "verified")
    assert json.loads(remapped["meta_json"])["quote"] == QUOTED
    # Subsequent corrections continue to use the structured edge metadata, never note prose.
    again = l1.ingest(args, {}, sessions=[_turn_session(old_text)])
    assert again["migration"]["reverified"] == 1 and not again["migration"]["pending"]
    assert json.loads(store.get_manifest(db)["l1_reply_pending_json"]) == []
    assert db.execute("SELECT dst FROM edges WHERE rel='rests_on'").fetchone()[0] == old_ref
    db.close()
    desk.close()


def test_migration_edge_queries_plan_as_indexed_searches(tmp_path):
    """The real migration edge reads use indexed ranges, never substr scans, even for a direct key."""
    db = store.open_index(tmp_path / "index.sqlite3")
    key = "h:claude:cc-fixture#turn"
    db.upsert_doc({"key": key, "level": 1, "author": "dan", "kind": "turn", "event_ts": 1000},
                  [{"seq": 0, "text": "His one exact kept paragraph.", "class": "said"}])
    db.add_edges([{"src": "wf:incoming¶3", "rel": "mentions", "dst": key + "¶0"},
                  {"src": "wf:incoming¶4", "rel": "mentions", "dst": key},
                  {"src": key + "¶0", "rel": "mentions", "dst": "wf:other"}])
    captured = []
    db.set_trace_callback(captured.append)
    try:
        l1_migration.replace_doc(db, {"key": key, "level": 1, "author": "dan", "kind": "turn",
                                      "event_ts": 1000, "chunks": [{"seq": 0, "class": "said",
                                      "text": "His one exact kept paragraph."}], "edges": []})
        l1_migration.remove_doc(db, key)
    finally:
        db.set_trace_callback(None)
    queries = {sql for sql in captured
               if sql.lstrip().upper().startswith("SELECT") and " from edges" in sql.lower()}
    assert len(queries) >= 3
    for sql in queries:
        assert "substr" not in sql.lower()
        plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql)]
        assert any("SEARCH" in detail for detail in plan), (sql, plan)
        assert not any("SCAN" in detail for detail in plan), (sql, plan)
    db.close()
