"""U2 P2 ([ap:YTGG90] §9.1): the pure return-rule forms, extraction and matching."""
import json

import pytest

import conductor_return_rules as R
from relay_piece_checks import ReturnRuleError


def then_mapping(**changes):
    value = {
        "schema_version": 1,
        "waits": [
            {"key": "hold", "target": {"kind": "seat", "session": "cc-worker", "socket": "[ap:JOB]",
                                       "input_id": "msg-7"}, "max_s": 900},
        ],
        "rules": [
            {"id": "start the prepared job", "after": "job:main",
             "when": {"source": "native_last_line", "equals": "done [ap:RETURNED]"},
             "action": {"kind": "start", "socket": "[ap:WRITTENJOB]",
                        "start": {"command": "seat.quick",
                                  "argv": ["--agent", "quick-sol61-xhigh", "--socket", "$socket",
                                           "--program", "$program", "--no-wait"]}}},
            {"id": "queue support", "after": "job:two",
             "when": {"source": "note_last_line", "equals": "handled"},
             "action": {"kind": "none"}},
            {"id": "keep waiting", "after": "wait:hold",
             "when": {"source": "wait", "equals": "still running"},
             "action": {"kind": "rearm"}},
            {"id": "open the prepared page", "after": "rule:start the prepared job",
             "when": {"source": "gate_record",
                      "equals": {"verdict": "GO", "above_bar": True, "findings": []},
                      "record": {"target": "[ap:GATE]", "target_version": "rev 2"}},
             "action": {"kind": "page", "page": "[ap:PAGE2]"}},
            {"id": "ask the conductor", "after": "rule:start the prepared job",
             "when": {"source": "native_last_line", "equals": "failed"},
             "action": {"kind": "wake"}},
            {"id": "off-peak start", "after": {"at": "2026-12-02T01:00:00+02:00"},
             "when": {"source": "clock", "equals": "due"},
             "action": {"kind": "page", "page": "[ap:PAGE3]"}},
        ],
    }
    value.update(changes)
    return value


JOBS = [{"key": "main", "mode": "create"}, {"key": "two", "mode": "existing"},
        {"key": "bookkeeping", "mode": "none"}]


def test_complete_then_grammar_and_references():
    # All five action kinds, every source type, a forward produced job label, a
    # produced rule label, an explicit wait and an offset date normalize.
    normalized = R.parse_then(then_mapping(), jobs=JOBS)
    assert json.loads(json.dumps(normalized)) == normalized  # JSON-compatible.
    # The same grammar round-trips through the real page YAML loader: U1 stores
    # the opaque slot unchanged, and the adopted parser reads the same values.
    import conductor_bookkeeping as B
    from test_conductor_bookkeeping_forms import page as page_text, run_block
    run = run_block(next={"mode": "none"}, then=then_mapping())
    parsed = B.parse_return_page(page_text(run), "[ap:PAGE]")
    assert parsed["run"]["then"] == then_mapping()
    assert R.parse_then(parsed["run"]["then"], jobs=JOBS) == normalized
    # A start rule compiles through the real owner parser, before any effect.
    compiled = R.compile_then_start(normalized["rules"][0],
                                    refs={"socket": "[ap:WRITTENJOB]", "program": "[ap:PROG]",
                                          "page": "[ap:PAGE]"})
    assert compiled["command"] == "seat.quick" and compiled["parsed"]["socket"] == "[ap:WRITTENJOB]"
    assert compiled["argv"][-1] == "--no-wait"
    assert [rule["id"] for rule in normalized["rules"]] == [r["id"] for r in then_mapping()["rules"]]
    assert normalized["waits"][0]["key"] == "hold" and normalized["waits"][0]["max_s"] == 900
    kinds = [rule["action"]["kind"] for rule in normalized["rules"]]
    assert kinds == ["start", "none", "rearm", "page", "wake", "page"]
    assert normalized["rules"][3]["after"] == {"kind": "rule", "id": "start the prepared job"}
    assert normalized["rules"][5]["after"] == {"kind": "clock", "at": "2026-12-02T01:00:00+02:00"}
    assert normalized["rules"][1]["after"] == {"kind": "job", "key": "two"}  # Forward produced label.
    assert R.parse_then(None, jobs=JOBS) == {"schema_version": 1, "waits": [], "rules": []}
    # No invented rule-count or delay cap: a long mapping and a far instant stay whole.
    many = then_mapping(rules=[{"id": f"rule-{n}", "after": "job:main",
                                "when": {"source": "note_last_line", "equals": f"line {n}"},
                                "action": {"kind": "none"}} for n in range(12)])
    assert len(R.parse_then(many, jobs=JOBS)["rules"]) == 12
    far = R.parse_then({"schema_version": 1, "rules": [{"id": "far", "after": {"at": "2030-01-01T00:00:00Z"},
                                                        "when": {"source": "clock", "equals": "due"},
                                                        "action": {"kind": "none"}}]}, jobs=JOBS)
    assert far["rules"][0]["after"]["at"] == "2030-01-01T00:00:00Z"


@pytest.mark.parametrize("changes,code,field", [
    # Duplicate ids and keys.
    ({"rules": [then_mapping()["rules"][0],
                {**then_mapping()["rules"][1], "id": "start the prepared job"}]}, "input_conflict", "id"),
    ({"waits": [then_mapping()["waits"][0], {**then_mapping()["waits"][0], "max_s": 2}]},
     "input_conflict", "then.waits"),
    # Missing sources: job, wait and rule references with no producer.
    ({"rules": [{**then_mapping()["rules"][0], "after": "job:missing"}]}, "missing_reference", "after"),
    ({"rules": [{**then_mapping()["rules"][2], "after": "wait:absent"}]}, "missing_reference", "after"),
    ({"rules": [{**then_mapping()["rules"][3], "after": "rule:ask the conductor"}]}, "missing_reference", "after"),
    ({"rules": [{**then_mapping()["rules"][3], "after": "rule:queue support"}]}, "missing_reference", "after"),
    ({"rules": [{**then_mapping()["rules"][3], "after": "rule:queue support",
                 "action": {"kind": "start", "socket": "[ap:S]",
                            "start": {"command": "seat.fork", "argv": ["--base", "$event_session",
                                                                      "--socket", "$socket", "--no-wait"]}}}]},
     "missing_reference", "after"),  # A rule reference needs a producing start.
    # Arbitrary shell text and bad command tokens.
    ({"rules": [{**then_mapping()["rules"][0],
                 "action": {"kind": "start", "socket": "[ap:S]",
                            "start": {"command": "seat.dispatch",
                                      "argv": ["--agent", "a", "--socket", "$socket", "--no-wait", ";", "false"]}}}]},
     "malformed_rule", "argv"),
    ({"rules": [{**then_mapping()["rules"][0],
                 "action": {"kind": "start", "socket": "[ap:S]",
                            "start": {"command": "relay.start",
                                      "argv": ["--series", "[ap:SERIES]", "--ruling", "$page"]}}}]},
     "malformed_rule", "command"),
    ({"rules": [{**then_mapping()["rules"][0],
                 "action": {"kind": "start", "socket": "[ap:S]",
                            "start": {"command": "seat.fork",
                                      "argv": ["--self", "--socket", "$socket", "--no-wait"]}}}]},
     "malformed_rule", "argv"),
    ({"rules": [{**then_mapping()["rules"][1], "when": {"source": "wait", "equals": "done"}}]},
     "malformed_rule", "equals"),
    ({"rules": [{**then_mapping()["rules"][5], "after": "job:main"}]}, "malformed_rule", "when"),
    ({"rules": [{**then_mapping()["rules"][5], "after": {"at": "2026-12-02T01:00:00"}}]},
     "malformed_rule", "at"),
    ({"schema_version": 2}, "malformed_rule", "schema_version"),
])
def test_malformed_then_fails_before_effects(changes, code, field):
    with pytest.raises(ReturnRuleError) as error:
        R.parse_then(then_mapping(**changes), jobs=JOBS)
    assert error.value.code == code and field in error.value.field


def gate_snapshot(**changes):
    value = {
        "gate_records": [
            {"target": "[ap:GATE]", "target_version": "rev 1", "fields": {"verdict": "GO", "findings": None}},
            {"target": "[ap:GATE]", "target_version": "rev 2",
             "fields": {"verdict": "GO", "above_bar": True, "below_bar": False, "confidence": None,
                        "findings": [], "halt_flags": ["F1"], "target": "[ap:UNIT]"}},
        ],
        "episode": {"revision": "rev 2", "ended": True},
        "note": "## Result\nThe gate landed.\n```yaml\ngate_record: legacy\n```\nDone [ap:R].",
        "native": {"phase": "ended", "messages": ["Start.", "done [ap:R]"], "input_id": "msg-9"},
    }
    value.update(changes)
    return value


def gate_selector(**changes):
    value = {"source": "gate_record", "equals": {"verdict": "GO", "above_bar": True, "findings": []},
             "record": {"target": "[ap:GATE]", "target_version": "rev 2"}}
    value.update(changes)
    return value


def test_fixed_lines_and_current_gate_record():
    # The note's last semantic line skips fences and the preserved prompt.
    note = "dispatch prompt\n## Task\nWork.\n```yaml\nresult: fenced\n```\ndone [ap:R]"
    outcome = R.extract_outcome({"note": note, "note_prompt": "dispatch prompt\n",
                                 "native": {"phase": "ended", "messages": ["x"]}},
                                {"source": "note_last_line"})
    assert outcome["available"] is True and outcome["value"] == "done [ap:R]"
    fenced_tail = "prose\n```\nfenced last line\n```"
    assert R.extract_outcome({"note": fenced_tail, "native": {"phase": "ended", "messages": ["x"]}},
                             {"source": "note_last_line"})["value"] == "prose"
    # The native final message of the exact episode is the only message read.
    native = R.extract_outcome(gate_snapshot(), {"source": "native_last_line"})
    assert native["available"] is True and native["value"] == "done [ap:R]"
    assert native["witnesses"]["input_id"] == "msg-9"
    # PARTIAL and a still-running phase never masquerade as clean evidence,
    # even when a stale final message already says done.
    for phase in ("partial", "running", "unknown"):
        stale = R.extract_outcome({"native": {"phase": phase, "messages": ["done [ap:R]"]}},
                                   {"source": "native_last_line"})
        assert stale["available"] is False and phase in stale["reason"]
    empty = R.extract_outcome({"native": {"phase": "ended", "messages": ["Start.", ""]}},
                              {"source": "native_last_line"})
    assert empty["available"] is False
    # A snapshot stored before the ended-class migration carries the bare phase: gone is an ended episode (never
    # unknown), and no separate failed phase exists to read.
    ended = R.extract_outcome({"native": {"phase": "gone", "messages": ["done [ap:R]"]}},
                              {"source": "native_last_line"})
    assert ended["available"] is True and ended["value"] == "done [ap:R]"
    assert R.extract_outcome({"native": {"phase": "failed", "messages": ["done [ap:R]"]}},
                             {"source": "native_last_line"})["available"] is False
    # Typed equality selects only the current expected revision and episode.
    current = R.extract_outcome(gate_snapshot(), gate_selector())
    assert current["available"] is True
    assert current["fields"] == {"verdict": "GO", "above_bar": True, "findings": []}
    assert current["witnesses"]["target_version"] == "rev 2"
    # The historical original record cannot be tied to the awaited episode.
    historical = R.extract_outcome(gate_snapshot(), gate_selector(
        record={"target": "[ap:GATE]", "target_version": "rev 1"}))
    assert historical["available"] is False and "rev 1" in historical["reason"]
    # Missing versus null differ, and an ambiguous record is not clean evidence.
    missing = R.extract_outcome(gate_snapshot(), gate_selector(equals={"work_order": "WO1"}))
    assert missing["available"] is False and "work_order" in missing["reason"]
    null_field = R.extract_outcome(gate_snapshot(), gate_selector(equals={"confidence": None}))
    assert null_field["available"] is True and null_field["fields"] == {"confidence": None}
    doubled = R.extract_outcome(gate_snapshot(gate_records=[gate_snapshot()["gate_records"][1],
                                                            gate_snapshot()["gate_records"][1]]),
                                gate_selector())
    assert doubled["available"] is False and "ambiguous" in doubled["reason"]
    superseded = R.extract_outcome(gate_snapshot(gate_records=[*gate_snapshot()["gate_records"],
                                                               {"target": "[ap:GATE]",
                                                                "target_version": "rev 3",
                                                                "fields": {}, "continuation": True}]),
                                    gate_selector())
    assert superseded["available"] is False and "Continuation" in superseded["reason"]
    unreadable = R.extract_outcome(gate_snapshot(gate_records=[*gate_snapshot()["gate_records"][:1],
                                                               {"target": "[ap:GATE]",
                                                                "target_version": "rev 2", "unparsed": True}]),
                                    gate_selector())
    assert unreadable["available"] is False and "unreadable" in unreadable["reason"]


def test_first_authored_match_and_unmatched_outcome():
    rules = R.parse_then(then_mapping(), jobs=JOBS)["rules"]
    native = R.extract_outcome(gate_snapshot(), {"source": "native_last_line"})
    # First matching rule wins with its ledger of every other matching id.
    duplicated = [{"id": "first", "after": "job:main",
                   "when": {"source": "native_last_line", "equals": "done [ap:R]"},
                   "action": rules[0]["action"]},
                  {"id": "second", "after": "job:main",
                   "when": {"source": "native_last_line", "equals": "done [ap:R]"},
                   "action": rules[4]["action"]},
                  {"id": "other", "after": "job:main",
                   "when": {"source": "native_last_line", "equals": "other"},
                   "action": rules[1]["action"]}]
    ledger = R.match_rule(duplicated, native)
    assert ledger["rule"]["id"] == "first" and ledger["matched_ids"] == ["first", "second"]
    assert ledger["rule"]["action"]["kind"] == "start"
    # No authored match, and an unavailable source, both name lane 2 with the reason.
    assert R.match_rule([rules[1]], native) is None
    unavailable = R.extract_outcome({"native": {"phase": "running", "messages": ["done [ap:R]"]}},
                                    {"source": "native_last_line"})
    assert R.match_rule(rules, unavailable) is None and "has not ended" in unavailable["reason"]
    # Typed gate equality: True is not 1, an empty list is not null, and case
    # matters; no model or prose heuristic intervenes. Each probe extracts with
    # its own selector, exactly as the routing owner would.
    base_when = rules[3]["when"]

    def probe(equals):
        outcome = R.extract_outcome(gate_snapshot(), gate_selector(equals=equals))
        return R.match_rule([{**rules[3], "when": {**base_when, "equals": equals}}], outcome)

    assert probe({"verdict": "GO", "above_bar": True, "findings": []}) is not None
    assert probe({"verdict": "go", "above_bar": True, "findings": []}) is None
    assert probe({"verdict": "GO", "above_bar": 1, "findings": []}) is None
    assert probe({"verdict": "GO", "above_bar": True, "findings": None}) is None
    assert probe({"verdict": "GO", "above_bar": True, "confidence": None}) is not None
    assert probe({"verdict": "GO", "above_bar": True, "halt_flags": ["F1"]}) is not None
    assert probe({"verdict": "GO", "above_bar": True, "halt_flags": ["F1", "F2"]}) is None
    assert probe({"verdict": "GO", "above_bar": True, "findings": [], "target": "[ap:UNIT]"}) is not None
    assert probe({"verdict": "GO", "above_bar": True, "findings": [], "target": "[ap:OTHER]"}) is None
    # A wait observation and a due clock match their own fixed sources.
    waiting = R.extract_outcome({"wait": {"status": "still running"}}, {"source": "wait"})
    assert R.match_rule([rules[2]], waiting)["rule"]["id"] == "keep waiting"
    assert R.match_rule([rules[2]], R.extract_outcome({"wait": {"status": "done"}}, {"source": "wait"})) is None
    due = R.extract_outcome({"clock": {"due": True, "at": "2026-12-02T01:00:00+02:00"}}, {"source": "clock"})
    assert R.match_rule([rules[5]], due)["rule"]["id"] == "off-peak start"
    assert R.match_rule([rules[5]], R.extract_outcome({"clock": {"due": False}}, {"source": "clock"})) is None


def test_event_session_only_expands_the_prepass_base():
    fork = {"id": "fork the pre-pass", "after": "job:main",
            "when": {"source": "native_last_line", "equals": "done [ap:R]"},
            "action": {"kind": "start", "socket": "[ap:JOB]",
                       "start": {"command": "seat.fork",
                                 "argv": ["--base", "$event_session", "--socket", "$socket", "--no-wait"]}}}
    refs = {"socket": "[ap:JOB]", "program": "[ap:PROG]", "page": "[ap:PAGE]",
            "event_session": "cc-9c69f6fb"}
    compiled = R.compile_then_start(fork, refs=refs)
    # The exact returning native id reaches the prepared seat fork's base.
    assert compiled["argv"] == ["--base", "cc-9c69f6fb", "--socket", "[ap:JOB]", "--no-wait"]
    assert compiled["parsed"]["base"] == "cc-9c69f6fb" and compiled["parsed"]["socket"] == "[ap:JOB]"
    assert compiled["command"] == "seat.fork"
    joined = R.compile_then_start({**fork, "action": {**fork["action"],
                                                      "start": {**fork["action"]["start"],
                                                                "argv": ["--base=$event_session", "--socket",
                                                                         "$socket", "--no-wait"]}}}, refs=refs)
    assert joined["parsed"]["base"] == "cc-9c69f6fb"
    # No fork --self, no other token interpolation and no base guess are admitted.
    for rule, why in [
        ({**fork, "action": {**fork["action"], "start": {**fork["action"]["start"],
                                                          "argv": ["--socket", "$event_session", "--no-wait"]}}},
         "misplaced"),
        ({**fork, "action": {**fork["action"], "start": {**fork["action"]["start"],
                                                          "argv": ["--base", "$event_session", "--socket",
                                                                   "$event", "--no-wait"]}}},
         "unknown token"),
        ({**fork, "action": {**fork["action"], "start": {**fork["action"]["start"],
                                                          "argv": ["--base", "$(false)", "--socket", "$socket",
                                                                   "--no-wait"]}}},
         "shell text"),
        ({"id": "quick", "after": "job:main", "when": fork["when"],
          "action": {"kind": "start", "socket": "[ap:JOB]",
                     "start": {"command": "seat.quick",
                               "argv": ["--agent", "a", "--base", "$event_session", "--socket", "$socket",
                                        "--no-wait"]}}},
         "wrong command"),
        ({**fork, "action": {**fork["action"], "start": {**fork["action"]["start"],
                                                          "argv": ["--base", "$event_session", "--socket",
                                                                   "$socket", "--no-wait"]}}},
         "no event session"),
    ]:
        local = dict(refs)
        if why == "no event session":
            local.pop("event_session")
        with pytest.raises(ReturnRuleError) as error:
            R.compile_then_start(rule, refs=local)
        assert error.value.code == "missing_reference" or why == "shell text"
    # The grammar itself refuses a self-fork before any compile.
    with pytest.raises(ReturnRuleError) as error:
        R.parse_then({"schema_version": 1, "rules": [{**fork, "action": {
            "kind": "start", "socket": "[ap:JOB]",
            "start": {"command": "seat.fork", "argv": ["--self", "--socket", "$socket", "--no-wait"]}}}]},
            jobs=JOBS)
    assert error.value.code == "malformed_rule"
