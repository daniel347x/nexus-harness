"""The memory search interface selects current events, never a past memory version."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace

import pytest

import oc_mem
from memory import edges, l1_history, search
from test_mem_search import CFG, NOW, add, db

DAY = 86400000
CUT = int(datetime(2026, 12, 4, 10, 2, 39, tzinfo=timezone.utc).timestamp() * 1000)


@pytest.mark.parametrize("option", ["--until", "--since", "--event-until", "--as-of"])
def test_removed_search_options_fail_before_configuration_or_index_access(monkeypatch, capsys, option):
    def unexpected():
        pytest.fail("unsupported search options must stop at the existing parser")
    monkeypatch.setattr(oc_mem.config, "load", unexpected)
    with pytest.raises(SystemExit) as stopped:
        oc_mem.main(["search", "quasar", option, "2026-12-04"])
    assert stopped.value.code == 2
    assert "unrecognized arguments: " + option in capsys.readouterr().err


@pytest.mark.parametrize("field", ["since", "until"])
def test_removed_query_fields_have_no_alias(field):
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        search.Query("quasar", **{field: "2026-12-04"})
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        search.search(None, {"question": "quasar", field: "2026-12-04"}, CFG)


def test_search_help_describes_the_one_sided_current_source_interface(capsys):
    parser = oc_mem.build_parser()
    args = parser.parse_args(["search", "quasar", "--event-since", "14d"])
    assert args.event_since == "14d" and not {"since", "until"}.intersection(vars(args))
    with pytest.raises(SystemExit) as stopped:
        parser.parse_args(["search", "--help"])
    assert stopped.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "--event-since DATE_OR_AGE" in help_text
    assert "not when memory learned the text" in help_text
    assert "undated notes remain included" in help_text
    assert "no upper event-date bound or historical as-of mode" in help_text
    assert "related context, show and walk remain current reads" in help_text
    assert "--until" not in help_text


@pytest.mark.parametrize("value, expected", [
    (None, None), (NOW, NOW), (float(NOW) + 0.5, NOW),
    ("14d", NOW - 14 * DAY), ("1.5h", NOW - 5400000), ("2w", NOW - 14 * DAY),
    ("2026-12-04T10:02:39Z", CUT), ("2026-12-04T05:02:39-05:00", CUT),
    ("2026-12-04T10:02:39", CUT + 5 * 3600000),
    ("2026-12-04", CUT - (5 * 3600 + 2 * 60 + 39) * 1000),
])
def test_shared_date_parser_preserves_lower_and_validity_instants(value, expected):
    assert search.date_bound(value, NOW) == expected


def test_date_parser_has_no_upper_endpoint_mode():
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        search.date_bound("2026-12-04", NOW, end=True)


def test_non_search_scan_windows_keep_their_since_spelling():
    parser = oc_mem.build_parser()
    assert parser.parse_args(["ingest", "--since", "7d"]).since == "7d"
    assert parser.parse_args(["claims", "run", "--since", "7d"]).since == "7d"


@pytest.mark.parametrize("level", range(1, 7))
def test_event_since_is_inclusive_and_uses_event_date_not_current_text_or_composition(db, level):
    # Old-created pages and later-composed claims still have their source event date.
    old = add(db, f"nx:old-L{level}", "Quasar text was edited yesterday.", level=level,
              event_ts=NOW - 1, modified_ts=NOW + DAY, meta={"written": {"at": "2099-01-01T00:00:00Z"}})
    boundary = add(db, f"nx:boundary-L{level}", "Quasar words at the threshold.", level=level)
    newer = add(db, f"nx:new-L{level}", "Quasar words after the threshold.", level=level,
                event_ts=NOW + 1)
    answer = search.search(db, search.Query("quasar", levels=[level], event_since=NOW,
                                           no_vectors=True, live=False, now_ms=NOW))
    assert {h["ref"] for h in answer.levels[str(level)]} == {boundary["ref"], newer["ref"]}
    assert old["ref"] not in {h["ref"] for h in answer.levels[str(level)]}
    older_threshold = search.search(db, search.Query("quasar", levels=[level], event_since=NOW - 1,
                                                     no_vectors=True, live=False, now_ms=NOW))
    assert next(h for h in older_threshold.levels[str(level)] if h["ref"] == old["ref"])["text"] == old["text"]


def test_cli_event_since_reaches_search_and_json_without_old_query_keys(db, tmp_path, monkeypatch, capsys):
    add(db, "h:old#turn", "Quasar old words.", age=10)
    current = add(db, "h:current#turn", "Quasar current words.")
    db.commit()
    monkeypatch.setattr(oc_mem.config, "load", lambda: {
        **CFG, "index_path": str(tmp_path / "index.sqlite3"),
        "cache_dir": str(tmp_path / "cache"), "state_dir": str(tmp_path / "state")})
    monkeypatch.setattr(search.time, "time", lambda: NOW / 1000)
    assert oc_mem.main(["search", "quasar", "--levels", "1", "--event-since", "1d",
                        "--no-vectors", "--no-live", "--json"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert [h["ref"] for h in answer["levels"]["1"]] == [current["ref"]]
    assert answer["query"]["event_since"] == "1d"
    assert not {"since", "until"}.intersection(answer["query"])


def test_event_since_applies_to_named_expansion_and_live_admission(db, monkeypatch):
    assistant = add(db, "h:named#assistant", "Quasar question from the Manager.", level=3)
    old = add(db, "h:named#old", "An older related answer.", age=10)
    current = add(db, "h:named#current", "A current related answer.")
    db.add_edges([{"src": hit["doc_key"], "rel": "replies_to", "dst": assistant["doc_key"],
                   "how": "explicit"} for hit in (old, current)])
    session = {"key": "claude:cc-live", "chosen_name": "Manager-Session-351"}
    transient = [l1_history.make_doc(session, {
        "seq": n, "id": ident, "role": "user", "text": "My quasar live words.", "ts": stamp},
        metadata={"author_kind": "dan", "segments": [
            {"kind": "said", "start": 0, "end": len("My quasar live words.")}]})
        for n, ident, stamp in ((1, "old", NOW - 10 * DAY), (2, "current", NOW))]
    def live(index, hours):
        index.live_info = {"on": True, "turns": 2, "sessions": [session["chosen_name"]]}
        return transient
    monkeypatch.setattr(l1_history, "live_turns", live)
    answer = search.search(db, search.Query("quasar", levels=[1, 3], for_="decide", bar=[1, 2],
                                           event_since="1d", no_vectors=True, now_ms=NOW))
    docs = {h["doc"] for h in answer.levels["1"]}
    assert docs == {current["doc_key"], transient[1]["key"]}
    assert answer.footer["live"]["on"]


def test_event_since_does_not_substitute_an_excluded_canonical_copy(db):
    add(db, "h:old#turn", "Quasar exact copied words.", age=10)
    current = add(db, "h:new#turn", "Quasar exact copied words.")
    edges.copy_of(db)
    answer = search.search(db, search.Query("quasar", levels=[1], event_since="1d",
                                           no_vectors=True, live=False, now_ms=NOW))
    assert [h["ref"] for h in answer.levels["1"]] == [current["ref"]]
    assert answer.levels["1"][0]["copies"] == 2  # Copy counts remain current, not event-filtered.


def test_event_since_does_not_reinterpret_enrichment_show_or_walk(db, capsys):
    old_words = add(db, "h:older#turn", "The older source words.", age=10)
    current_page = add(db, "wf:current", "Spectrum current page.", level=2)
    current_words = add(db, "h:current#turn", "Quasar current words.")
    old_page = add(db, "wf:older", "The older carrying page.", level=2, age=10)
    db.add_edges([
        {"src": current_page["ref"], "rel": "quotes", "dst": old_words["ref"], "how": "verified"},
        {"src": old_page["ref"], "rel": "quotes", "dst": current_words["ref"], "how": "verified"}])
    answer = search.search(db, search.Query("spectrum", levels=[2], event_since="1d",
                                           no_vectors=True, live=False, now_ms=NOW))
    assert answer.levels["2"][0]["climbs_to"][0]["ref"] == old_words["ref"]
    answer = search.search(db, search.Query("quasar", levels=[1], event_since="1d",
                                           no_vectors=True, live=False, now_ms=NOW))
    assert answer.levels["1"][0]["carried_into"][0]["ref"] == old_page["ref"]
    assert oc_mem.cmd_show(SimpleNamespace(store=db, ref=old_page["ref"], around=2, json=True), {}) == 0
    assert json.loads(capsys.readouterr().out)["hit"]["ref"] == old_page["ref"]
    assert oc_mem.walk_data(db, current_words["ref"], incoming=True)[0]["ref"] == old_page["ref"]


def test_malformed_lower_bound_retains_existing_lazy_validation(db):
    assert search.search(db, search.Query("quasar", event_since="not a date",
                                          no_vectors=True, live=False, now_ms=NOW)).levels["1"] == []
    add(db, "h:matching#turn", "Quasar matching words.")
    with pytest.raises(ValueError):
        search.search(db, search.Query("quasar", event_since="not a date",
                                       no_vectors=True, live=False, now_ms=NOW))
