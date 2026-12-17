from datetime import datetime
import json
from types import SimpleNamespace

import pytest

import oc_mem
from engine.desk import Desk
from memory import chunking, edges, formats, labels, search, store
from memory.desk_records import DeskModesUnreadable

NOW = 1796209200000
CFG = {"rrf_k": 60, "list_depth": 50, "top": 8, "time_floor": 0.35,
       "half_life_days": {"1": 21, "2": 21, "3": 30, "5": 14}, "ruling_everyday_days": 30}


@pytest.fixture()
def db(tmp_path, monkeypatch):
    index = store.open_index(tmp_path / "index.sqlite3", cfg=CFG)
    monkeypatch.setattr(search.vectors, "source", lambda *args, **kwargs: None)
    yield index
    index.close()


def add(db, key, text, *, level=1, age=0, cls=None, state=None, meta=None, **extra):
    cls = cls or {1: "said", 2: "manager", 3: "program", 4: "claim", 5: "ruling", 6: "curated"}[level]
    doc = {"key": key, "level": level, "author": {1: "dan", 2: "manager", 3: "program-agent",
           4: "claim-writer", 5: "desk", 6: "human-curated"}[level],
           "kind": {1: "turn", 2: "anchor-point", 3: "result", 4: "claim", 5: "ruling", 6: "dock-page"}[level],
           "event_ts": NOW - int(age * 86400000), "meta_json": meta or {},
           **({"adjudication_state": state} if level in (4, 5)
              else {"export_state": state} if level in (3, 6) else {}), **extra}
    db.upsert_doc(doc, [{"text": text, "class": cls}])
    return db.chunk_by_ref(key + "¶0")


def test_identifiers_are_phrases_and_syntax_is_quoted(db):
    expression = search.keyword_query("[ap:31RYU5] DR-20261202-014 Manager-Session-351 OR NEAR(foo)")
    assert '"ap 31ryu5"' in expression
    assert '"dr 20261202 014"' in expression and '"manager session 351"' in expression
    assert '"near"' in expression and "NEAR(" not in expression
    add(db, "wf:first", "DR-20261202-014 appears here.", level=3)
    add(db, "wf:second", "DR-20261202-015 is elsewhere.", level=3)
    answer = search.search(db, search.Query("DR-20261202-014", levels=[3], now_ms=NOW))
    assert [h["doc"] for h in answer.levels["3"]] == ["wf:first"]


def test_rrf_protects_each_list_winner(db, monkeypatch):
    first = add(db, "h:first#turn", "A rare exact keyword in this paragraph.", age=100)
    semantic = add(db, "h:meaning#turn", "Completely different words.", age=0)
    monkeypatch.setattr(search.vectors, "source", lambda *a, **k: {
        "lists": {1: [[(semantic["chunk_id"], 0.99), (first["chunk_id"], 0.8)]]},
        "model": "fixture", "mode": "contextual"})
    answer = search.search(db, search.Query("rare exact keyword", levels=[1], top=2, now_ms=NOW))
    assert {h["doc"] for h in answer.levels["1"]} == {"h:first#turn", "h:meaning#turn"}
    assert next(h for h in answer.levels["1"] if h["doc"] == "h:first#turn")["ranks"]["keyword"] == 1
    assert answer.footer["meaning"]
    assert answer.footer["meaning_reason"] is None


def test_time_floor_history_and_copy_collapse(db):
    add(db, "h:early#turn", "These exact words appear in both places.", age=200)
    add(db, "h:later#turn", "These exact words appear in both places.", age=1)
    edges.copy_of(db)
    answer = search.search(db, search.Query("exact words", levels=[1], now_ms=NOW))
    assert len(answer.levels["1"]) == 1
    assert answer.levels["1"][0]["doc"] == "h:early#turn"
    assert answer.levels["1"][0]["copies"] == 2
    assert answer.levels["1"][0]["time_weight"] == 0.35
    history = search.search(db, search.Query("exact words", levels=[1], history=True, now_ms=NOW))
    assert history.levels["1"][0]["time_weight"] == 1


def test_climb_and_carried_into_and_labelled_json(db, monkeypatch):
    original = add(db, "h:original#turn", "No shadow. Just bring it live.", session="Manager-Session-351")
    manager = add(db, "wf:manager", "Dan said there should be no shadow.", level=2,
                  meta={"quotes": {"spans": 1, "verified": 1}})
    db.add_edges([{"src": manager["ref"], "rel": "quotes", "dst": original["ref"],
                   "src_level": 2, "dst_level": 1, "how": "verified"}])
    attach = search.attach_context
    def with_notice(index, hit, now_ms):
        enriched = attach(index, hit, now_ms)
        enriched["newer_than"] = "CLM-20261201-001"
        return enriched
    monkeypatch.setattr(search, "attach_context", with_notice)
    answer = search.search(db, search.Query("shadow", levels=[1, 2], no_vectors=True, now_ms=NOW))
    one, two = answer.levels["1"][0], answer.levels["2"][0]
    assert one["carried_into"][0]["ref"] == manager["ref"]
    assert two["climbs_to"][0]["ref"] == original["ref"] and two["effective_level"] == 1
    wire = json.loads(search.render_json(answer))
    for block in wire["levels"].values():
        for hit in block:
            assert hit["label"].startswith("L") and hit["ref"] and hit["date"] and "age_days" in hit
            assert set(hit) == set(("ref level label class author kind doc seq date event_ts age_days session "
                "program ap title path text heading answering ranks score time_weight verified quotes_verified "
                "effective_level export_state adjudication_state state stale copies climbs_to "
                "carried_into").split())
    text = search.render_text(answer)
    assert "[L1·said]" in text and "EST" in text and "ref h:original#turn¶0" in text
    assert "newer than CLM-20261201-001 on this" in text
    assert "meaning ✗ keyword only" in text and "disabled by --no-vectors" in text


def test_claim_states_bar_and_ruling_age(db):
    add(db, "claim:active", "Build the shadow feature.", level=4, state="active",
        meta={"kind": "rule", "scope": "standing"})
    add(db, "claim:stale", "Build the shadow feature.", level=4, state="active",
        meta={"holds_until": "2020-01-01T00:00:00Z"})
    add(db, "claim:revoked", "Build the shadow feature.", level=4, state="revoked")
    add(db, "ruling:old", "Shadow ruling.", level=5, age=31, state="active")
    add(db, "ruling:wiped", "Shadow ruling.", level=5, state="wiped")
    answer = search.search(db, search.Query("shadow", levels=[4, 5], bar=[1], now_ms=NOW))
    assert [h["doc"] for h in answer.levels["4"]] == ["claim:active", "claim:stale"]
    assert answer.levels["4"][1]["stale"] and not answer.bar["met"]
    assert answer.levels["5"] == []
    history = search.search(db, search.Query("shadow", for_="precedent", now_ms=NOW))
    assert [h["doc"] for h in history.levels["5"]] == ["ruling:old"]


def test_program_session_dates_and_exact(db):
    add(db, "h:a#turn", "Put this live right now.", session="Manager-Session-351")
    add(db, "h:b#turn", "Put this live tomorrow.", session="Manager-Session-350")
    add(db, "h:old#turn", "Put this live right now.", session="Manager-Session-351", age=10)
    answer = search.search(db, search.Query("live", levels=[1], session="351",
        exact=["live right now"], event_since="1d", now_ms=NOW))
    assert [h["doc"] for h in answer.levels["1"]] == ["h:a#turn"]
    assert search.keyword_query('"hello world" OR foo', exact=["exact phrase"]).endswith('AND "exact phrase"')


def test_show_and_walk(db, capsys):
    one = add(db, "h:root#turn", "His own complete words are here.")
    two = add(db, "wf:manager", "A Manager quotation is here.", level=2)
    db.add_edges([{"src": two["ref"], "rel": "quotes", "dst": one["ref"], "how": "verified"}])
    args = SimpleNamespace(store=db, ref=two["ref"], around=2, json=True)
    assert oc_mem.cmd_show(args, {}) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["hit"]["label"].startswith("L2·manager") and shown["chunks"][0]["ref"] == two["ref"]
    reached = oc_mem.walk_data(db, two["ref"], to_level=1, depth=2)
    assert reached[0]["hit"]["ref"] == one["ref"] and reached[0]["hit"]["level"] == 1


def test_chunking_paragraphs_and_fences():
    chunks = chunking.paragraphs("# A heading\nShort words.\n\n" + "Long words. " * 130 +
                                  "\n\n## Different heading\n> quoted words\n\nMy own words.",
                                  classify=lambda t: "pasted" if t.startswith(">") else "said")
    assert chunks[0]["heading"] == "A heading"
    assert max(len(c["text"]) for c in chunks) <= 1200
    assert chunks[-2]["class"] == "pasted" and chunks[-1]["class"] == "said"
    fenced = "```python\n" + ("code\n" * 1000) + "```"
    assert chunking.paragraphs(fenced)[0]["text"] == fenced


def test_every_command_parses_and_missing_lazy_name(capsys):
    parser = oc_mem.build_parser()
    for argv in (["search", "words"], ["show", "wf:test¶1"], ["walk", "wf:test", "--in"],
                 ["verify", "one two three four"], ["status"], ["ingest", "--levels", "1", "--full"],
                 ["embed", "--probe"], ["selftest", "--l1-day", "2026-12-01"],
                 ["claims", "run", "--no-wait"], ["claims", "list"], ["claims", "horizon"],
                 ["claims", "finish", "--run", "CW-test"], ["claim", "add", "--file", "test.yaml"],
                 ["claim", "revoke", "CLM-test", "--reason", "Dan changed his words"],
                 ["claim", "confirm", "CLM-test", "--by-turn", "h:test#turn¶2"],
                 ["timers", "--install", "--dry-run"]):
        assert parser.parse_args(argv).command == argv[0]
    assert oc_mem.lazy("nonexistent_piece", "absent") is None


def test_ingest_partial_build_and_busy_lock(db, tmp_path, monkeypatch, capsys):
    import fcntl
    from memory import l1_history
    state = tmp_path / "state"
    cfg = {**CFG, "state_dir": str(state)}
    monkeypatch.setattr(l1_history, "ingest", lambda args, cfg: {"kept": 1})
    monkeypatch.setattr(oc_mem, "lazy", lambda *args: None)
    args = SimpleNamespace(store=db, levels=None, l6_dock=[], no_embed=False)
    assert oc_mem.cmd_ingest(args, cfg) == 0
    output = capsys.readouterr().out
    assert "embed: not built yet (piece B) · keyword only" in output
    record = json.loads((state / "ingest.log").read_text().splitlines()[0])
    assert record["levels"]["1"]["kept"] == 1 and record["missing_levels"] == [2, 3, 4, 5]
    with (state / "ingest.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert oc_mem.cmd_ingest(args, cfg) == 1
    assert "another run is already going" in capsys.readouterr().out
    skipped_record = json.loads((state / "ingest.log").read_text().splitlines()[-1])
    assert skipped_record["skipped"] is True and skipped_record["exit_code"] == 1


def test_vectors_fail_open_without_provider_details(db, monkeypatch):
    from memory import embed
    add(db, "h:original#turn", "Searchable original words.")
    def fail(*args, **kwargs):
        raise embed.EmbeddingError("sensitive provider details must not be printed")
    monkeypatch.setattr(search.vectors, "source", fail)
    answer = search.search(db, search.Query("Searchable", levels=[1], now_ms=NOW))
    assert answer.levels["1"]
    assert answer.footer["meaning_reason"] == "query embedding failed: EmbeddingError"
    assert "sensitive provider details" not in search.render_text(answer) + search.render_json(answer)


def test_claim_quote_row_climbs_in_two_steps_and_relay_needs_original(db):
    original = add(db, "h:original#turn", "These original words settle the shadow question.")
    claim = {"key": "claim:CLM-20261202-001", "level": 4, "author": "claim-writer", "kind": "claim",
             "adjudication_state": "active", "event_ts": NOW,
             "meta_json": {"kind": "rule", "scope": "standing"}}
    db.upsert_doc(claim, [{"text": "The shadow question is settled.", "class": "claim"},
                         {"text": original["text"], "class": "claim"}],
                  [{"src": claim["key"] + "¶1", "rel": "quotes", "dst": original["ref"], "how": "verified"}])
    ruling = add(db, "ruling:DR-20261202-001", "A shadow ruling.", level=5, state="active")
    db.add_edges([{"src": ruling["doc_key"], "rel": "rests_on", "dst": claim["key"], "how": "declared"}])
    answer = search.search(db, search.Query("shadow", levels=[4, 5], now_ms=NOW))
    assert answer.levels["4"][0]["effective_level"] == 1
    assert answer.levels["5"][0]["climbs_to"][0]["ref"] == original["ref"]
    assert answer.levels["5"][0]["effective_level"] == 5
    add(db, "h:relay#turn", "These unverified relayed words are not an original.", cls="relayed")
    answer = search.search(db, search.Query("unverified relayed", levels=[1], bar=[1], now_ms=NOW))
    assert not answer.bar["met"] and answer.levels["1"][0]["effective_level"] == 3


def test_transient_keyword_phrases_and_stream_age():
    assert search.live_keyword_score("DR-20261202-014 is named here.", ["DR-20261202-014"]) == 1
    assert search.live_keyword_score("DR-20261202-015 is named here.", ["DR-20261202-014"]) == 0
    assert not search.live_keyword_score("These words are out of order.", ["words"], exact=["order words"])
    header = labels.hit_header({"level": 3, "kind": "residue", "event_ts": NOW,
                                "modified_ts": NOW, "text": "a line"}, now_ms=NOW)
    assert "(0d)" in header and "no date per line" in header


@pytest.mark.parametrize("counts", [{"chunks": 3, "tokens": 120, "dollars": 0.001}, {"chunks": 3}])
def test_embed_dispatch_logs_returned_costs(tmp_path, monkeypatch, capsys, counts):
    cfg = {**CFG, "index_path": str(tmp_path / "index.sqlite3"), "state_dir": str(tmp_path / "state")}
    monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)
    monkeypatch.setattr(oc_mem, "lazy", lambda module, name: (lambda args, cfg: counts))
    assert oc_mem.main(["embed", "--levels", "1"]) == 0
    record = json.loads((tmp_path / "state/ingest.log").read_text())
    assert record["tokens"] == counts.get("tokens", 0) and record["dollars"] == counts.get("dollars", 0)
    assert record["counts"]["chunks"] == 3


def test_exact_quotation_leads_repeated_partial_matches(db):
    original = add(db, "h:original#turn", "No shadow. Just bring it live.", session="Manager-Session-351")
    for n in range(6):
        add(db, f"h:copy{n}#turn", "Just bring it live. These are repeated earlier words.", age=2)
    edges.copy_of(db)
    answer = search.search(db, search.Query("No shadow. Just bring it live.", levels=[1],
                                           no_vectors=True, now_ms=NOW))
    assert answer.levels["1"][0]["ref"] == original["ref"]
    assert answer.levels["1"][0]["score"] < answer.levels["1"][1]["score"]


def test_program_bar_reads_desk_modes_and_ignores_stale_yaml(tmp_path):
    from engine.store import Store

    store_path = tmp_path / "authority" / "desk-test.sqlite3"
    Store.open(store_path, create=True).close()
    with Desk.open(store_path) as desk:
        # Desk modes live in the Engine Room database; the fixture seeds the real table.
        with desk.store.write(("desk", "state")) as tx:
            for scope, bar in (("[ap:TEST]", [1, 3]), ("default", [2, 5])):
                tx.execute("INSERT INTO desk_modes(scope,bar_json,grill_mode,set_by,set_at_ms) "
                           "VALUES(?,?,?,?,?)", (scope, json.dumps(bar), "auto", "fixture", NOW))
    nexus = tmp_path / "nexus"
    (nexus / "memory").mkdir(parents=True)
    (nexus / "memory/desk-modes.yaml").write_text(formats.write_modes({
        "default": {"bar": [1, 2], "grill": "auto"},
        "programs": {"[ap:TEST]": {"bar": [1], "grill": "auto"}},
    }), encoding="utf-8")
    cfg = {"nexus_data": str(nexus), "engine_store_path": str(store_path)}
    assert search.program_bar(cfg, "[ap:TEST]") == [1, 3]
    assert search.program_bar(cfg, "[ap:OTHER]") == [2, 5]
    with pytest.raises(DeskModesUnreadable):
        search.program_bar({**cfg, "engine_store_path": str(tmp_path / "absent")}, "[ap:TEST]")


def test_selftest_bad_claim_uses_exit_code_not_error_wording(db, tmp_path, monkeypatch, capsys):
    from memory import l1_history, quote
    add(db, "h:original#turn", "These are the original words of this turn.")
    monkeypatch.setattr(l1_history, "day_check", lambda day: {
        "day": day, "user_turns": 0, "kept": 0, "dropped": {}, "heads": [], "failures": [], "passed": True})
    monkeypatch.setattr(quote, "find", lambda *a, **k: quote.QuoteResult(False))
    monkeypatch.setattr(search, "search", lambda *a, **k: search.Answer(
        levels={str(n): [] for n in range(1, 7)}, footer={"meaning": False}))
    def refuse(args, cfg):
        assert args.dry_run
        print("The caller category cannot write claims.")
        return 1
    monkeypatch.setattr(oc_mem, "lazy", lambda *a: refuse)
    args = SimpleNamespace(store=db, l1_day=None, json=False)
    oc_mem.cmd_selftest(args, {"cache_dir": str(tmp_path / "cache")})
    assert "PASS · changed quotation claim dry-run refused" in capsys.readouterr().out


def test_explicit_reply_links_retrieve_related_words_but_mechanical_links_do_not(db, capsys):
    assistant = add(db, "h:session#assistant", "Which dropdown answerer should we use?", level=3)
    explicit = add(db, "h:session#explicit", "I prefer a choice of model and thinking level.")
    mechanical = add(db, "h:session#mechanical", "I want to discuss a different subject.")
    db.add_edges([
        {"src": explicit["doc_key"], "rel": "replies_to", "dst": assistant["doc_key"], "how": "explicit"},
        {"src": mechanical["doc_key"], "rel": "replies_to", "dst": assistant["doc_key"], "how": "mechanical"}])
    answer = search.search(db, search.Query("dropdown", levels=[1, 3], no_vectors=True, now_ms=NOW))
    assert {h["doc"] for h in answer.levels["1"]} == {explicit["doc_key"]}
    manager_hit = next(h for h in answer.levels["3"] if h["doc"] == assistant["doc_key"])
    assert manager_hit["effective_level"] == 3
    assert manager_hit["climbs_to"][0]["ref"] == explicit["ref"]
    exact = search.search(db, search.Query("dropdown", levels=[1, 3], exact=["dropdown"],
                                           no_vectors=True, now_ms=NOW))
    assert exact.levels["1"] == []
    walked = oc_mem.walk_data(db, mechanical["ref"], depth=1)
    assert walked[0]["label"] == "the message before his"
    assert "answering" not in walked[0]["label"]


def test_undated_note_keeps_null_dates_and_neutral_recency_in_every_view(db, tmp_path, capsys, monkeypatch):
    from memory import desk_records, quote
    words = "I want this exact note remembered without an invented date."
    key = "app-note:view:legacy#dan"
    db.upsert_doc({"key": key, "level": 1, "author": "dan", "kind": "note", "event_ts": 0,
                   "meta_json": {"date_unknown": True}},
                  [{"text": words, "class": "said"}])
    summary = add(db, "app-note:view:legacy#summary", "An agent summary of the remembered note.", level=3)
    db.add_edges([{"src": summary["ref"], "rel": "quotes", "dst": key + "¶0", "how": "verified"}])
    answer = search.search(db, search.Query("remembered", levels=[1, 3], no_vectors=True, now_ms=NOW,
                                          event_since="7d"),
                           {**CFG, "half_life_days": {"1": 21, "3": 30}, "time_floor": 0.35})
    note = next(h for h in answer.levels["1"] if h["doc"] == key)
    assert note["date"] is None and note["age_days"] is None and note["time_weight"] == 1
    climbed = next(h for h in answer.levels["3"] if h["doc"] == summary["doc_key"])["climbs_to"][0]
    assert climbed["date"] is None
    rendered = search.render_text(answer)
    assert "date unknown" in rendered and "1969" not in rendered
    assert quote.find(db, words, source_ref=key, classes=("said",)).turn_ts is None
    resolved = desk_records.resolve_quote({"ref": key, "quote": words}, db, [1, 2], now_ms=NOW)
    assert resolved["said_at"] is None and resolved["age_days"] is None and "date unknown" in resolved["date_text"]
    assert oc_mem.cmd_show(SimpleNamespace(store=db, ref=key, around=2, json=True), {}) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["hit"]["date"] is None and shown["chunks"][0]["date"] is None
    assert oc_mem.cmd_verify(SimpleNamespace(store=db, quotation=words, source=key, session=None, json=False), {}) == 0
    assert "date unknown" in capsys.readouterr().out


def test_json_and_text_call_a_mechanical_predecessor_only_the_message_before_his(db, capsys, monkeypatch):
    from memory import l1_history, manager_turns
    session = {"key": "claude:cc-fixture", "chosen_name": "Manager-Session-352"}
    previous = {"seq": 1, "id": "previous", "role": "assistant",
                "text": "A different topic from the Manager.\n\nAnother paragraph, still not Dan."}
    turn = {"seq": 2, "id": "own", "role": "user", "text": "My own new subject is a dropdown.", "ts": NOW}
    doc = l1_history.make_doc(session, turn, previous, metadata={"author_kind": "dan", "segments": [
        {"kind": "said", "start": 0, "end": len(turn["text"])}]})
    db.upsert_doc(doc, doc["chunks"], doc["edges"])
    answer = search.search(db, search.Query("dropdown", levels=[1], no_vectors=True, now_ms=NOW))
    assert answer.levels["1"][0]["answering"].startswith("the message before his: ")
    rendered = search.render_text(answer)
    assert "answering the Manager" not in rendered
    assert "   ↳ " not in rendered
    assert "Another paragraph" not in rendered
    monkeypatch.setattr(manager_turns, "history_turns", lambda key: [previous, turn])
    assert oc_mem.cmd_show(SimpleNamespace(store=db, ref=doc["key"], around=2, json=True), {}) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["answering_sources"][0]["relation"] == "the message before his"
    assert oc_mem.cmd_show(SimpleNamespace(store=db, ref=doc["key"], around=2, json=False), {}) == 0
    show_text = capsys.readouterr().out
    assert "the message before his (mechanical)" in show_text
    assert "answering the Manager" not in show_text
    db.execute("UPDATE chunks SET text='Dan, old generated opening, answering the Manager:' "
               "WHERE doc_id=? AND seq=0", (db.chunk_by_ref(doc["key"])["doc_id"],))
    assert oc_mem.cmd_show(SimpleNamespace(store=db, ref=doc["key"], around=2, json=True), {}) == 0
    legacy = json.loads(capsys.readouterr().out)
    assert "the message before his:" in legacy["chunks"][0]["text"]
    assert "answering the Manager:" not in legacy["chunks"][0]["text"]


def test_status_text_is_concise_and_omits_raw_watermark_and_run_dumps(db, tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    state.mkdir(parents=True)
    cfg = {**CFG, "state_dir": str(state),
           "retention_days": {"1": None, "2": 730, "3": 180, "4": None, "5": 730, "6": None}}
    add(db, "h:dan#t1", "Dan's concise status fixture words.")
    store.set_source_watermark(db, "app_notes", "app_note:deadbeef", signature="x" * 5000)
    store.set_watermark(db, "l1_history", cursor_int=NOW)
    store.set_watermark(db, "l3_history", cursor_int=NOW)
    store.set_watermark(db, "l2_sessions", scan_ts=NOW)
    store.set_watermark(db, "l3_nexus", cursor_text="c56e578f3f22953d35c17c47c0aff6d01bd10d48")
    run_record = {
        "at": NOW, "command": "ingest", "exit_code": 0, "seconds": 12.34,
        "levels": {"1": {"changed": 3, "deleted": 0, "dropped": {"noise": 999}},
                   "3": {"documents": 5, "stream_documents": 1, "deleted": 2, "history": {"changed": 4, "deleted": 0}}},
        "embed": {"chunks": 20, "failed_requests": 1}, "dollars": 0.015,
    }
    store.update_manifest(db, embed_mode="contextual", last_ingest_json=json.dumps(run_record))
    (state / "ingest.log").write_text(json.dumps(run_record) + "\n", encoding="utf-8")
    fake_timers = {"units": {
        "oc-mem-ingest.service": {"installed": True, "enabled": "static", "active": "inactive", "matches": True, "need_daemon_reload": "no"},
        "oc-mem-ingest.timer": {"installed": True, "enabled": "enabled", "active": "active", "matches": True, "need_daemon_reload": "no"},
        "oc-mem-claims.service": {"installed": True, "enabled": "static", "active": "inactive", "matches": True, "need_daemon_reload": "no"},
        "oc-mem-claims.timer": {"installed": True, "enabled": "enabled", "active": "active", "matches": False, "need_daemon_reload": "yes"},
    }}
    monkeypatch.setattr(oc_mem, "lazy", lambda mod, name: (lambda a, c: fake_timers) if (mod, name) == ("units", "status") else None)
    assert oc_mem.cmd_status(SimpleNamespace(store=db, json=False), cfg) == 0
    out = capsys.readouterr().out
    assert "L1 · Dan's own words · 1 documents" in out
    assert "last run:" in out and "L1:+3 L3:+10/-2" in out and "embed 20 chunks (1 failed)" in out
    assert "watermarks: L1/hist" in out and "nexus c56e578f" in out
    assert "retention: L2 730d · L3 180d · L5 730d" in out
    assert "oc-mem-ingest.timer active (enabled)" in out
    assert "WARN: oc-mem-claims.timer mismatch, oc-mem-claims.timer needs reload" in out
    assert "app_note:deadbeef" not in out and "last runs:" not in out and "noise" not in out
    assert len(out) < 2000
    assert oc_mem.cmd_status(SimpleNamespace(store=db, json=True), cfg) == 0
    wire = json.loads(capsys.readouterr().out)
    assert wire["watermarks"]["l3_nexus"]["cursor_text"] == "c56e578f3f22953d35c17c47c0aff6d01bd10d48"
    assert wire["manifest"]["embed_mode"] == "contextual"
    assert len(wire["last_runs"]) == 1


def test_search_cli_defaults_to_four_per_level_in_text_and_keeps_json_contract(db, tmp_path, monkeypatch, capsys):
    for i in range(6):
        add(db, f"h:turn{i}#m{i}", f"Concise search fixture item {i}.", age=i, session="Manager-Session-375")
    db.commit()
    cfg = {**CFG, "index_path": str(tmp_path / "index.sqlite3"), "state_dir": str(tmp_path / "state")}
    monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)
    assert oc_mem.main(["search", "Concise search fixture", "--levels", "1", "--no-vectors", "--no-live"]) == 0
    text = capsys.readouterr().out
    assert "── LEVEL 1 · Dan's own words · 4 hits ──" in text
    assert text.count("   ref h:turn") == 4
    assert "kw #" not in text and "author dan" not in text and "kind turn" not in text
    assert "live: off" not in text
    assert oc_mem.main(["search", "Concise search fixture", "--levels", "1", "--top", "6", "--no-vectors", "--no-live"]) == 0
    wider = capsys.readouterr().out
    assert "── LEVEL 1 · Dan's own words · 6 hits ──" in wider
    assert oc_mem.main(["search", "Concise search fixture", "--levels", "1", "--no-vectors", "--no-live", "--json"]) == 0
    wire = json.loads(capsys.readouterr().out)
    assert len(wire["levels"]["1"]) == 6


def test_show_text_caps_preceding_message_and_compacts_edges(db, monkeypatch, capsys):
    from memory import l1_history, manager_turns
    session = {"key": "claude:cc-fixture", "chosen_name": "Manager-Session-375"}
    long_prev = "Manager inbox batch line.\n\n" + ("Detailed status prose. " * 40)
    previous = {"seq": 1, "id": "prevmsg", "role": "assistant", "text": long_prev}
    dan_words = "Dan's own words stay completely intact even when the preceding reply is huge."
    turn = {"seq": 2, "id": "danmsg", "role": "user", "text": dan_words, "ts": NOW}
    doc = l1_history.make_doc(session, turn, previous, metadata={"author_kind": "dan", "segments": [
        {"kind": "said", "start": 0, "end": len(dan_words)}]})
    db.upsert_doc(doc, doc["chunks"], doc["edges"])
    target = add(db, "wf:carry1", "A Manager Anchor Point quoting Dan.", level=2)
    db.add_edges([{"src": target["ref"], "rel": "quotes", "dst": doc["key"] + "¶2", "how": "verified"}])
    monkeypatch.setattr(manager_turns, "history_turns", lambda key: [previous, turn])
    ref = doc["key"] + "¶2"
    assert oc_mem.cmd_show(SimpleNamespace(store=db, ref=ref, around=0, json=False), {}) == 0
    out = capsys.readouterr().out
    assert dan_words in out
    assert "the message before his (mechanical) · author source assistant, not Dan · ref h:claude:cc-fixture#prevmsg:" in out
    assert "… (+" in out and "chars)" in out
    assert "← quotes (verified) wf:carry1¶0" in out
    assert f"{doc['key']} -- the message before his" not in out
    assert f"ref {ref}" in out
    assert oc_mem.cmd_show(SimpleNamespace(store=db, ref=ref, around=0, json=True), {}) == 0
    wire = json.loads(capsys.readouterr().out)
    assert wire["answering_sources"][0]["text"] == long_prev
