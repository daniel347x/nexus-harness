"""U2's maintained operator docs: the return loop's forms, commands and prohibitions (contract [ap:YTGG90] §§9.1, 10.2).

The docs are the operator reference; the Toolkit owns judgment. This test reads the five repository destinations of
§10.2, parses their examples with the real owners (the `then` grammar, U1's next-descriptor and start compilers, the
switchboard and steer parsers) and checks that no destination introduces a mandatory Conductor acceptance per
delegated check, a whole-page support read, a fork, a second loop or sender, a cap, or an override of `off`.
The Toolkit half of the §9.1 row is the captured inventory of the Toolkit pages applied, with their extant
Rationales, checked with U1's `_witness`: evidence of each edit and its readback, not a second rule owner, and no
claim that a live page still has its captured bytes.
"""
import json
import re
from pathlib import Path

import pytest
import yaml

import conductor_bookkeeping as B
import conductor_return_rules as R
import oc_steer
import oc_switchboard
import relay_piece_checks
from test_conductor_bookkeeping_docs import _witness


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
LOOP = DOCS / "conductor-return-loop.md"
BOOK = DOCS / "conductor-bookkeeping.md"
RELAY = DOCS / "relay.md"
REFERENCE = DOCS / "REFERENCE.md"
HOST = DOCS / "claude-headless-host.md"
INVENTORY = ROOT / "scripts/fixtures/return_loop_toolkit_inventory.json"

# The five ordinary (non-relay) uses of contract §6.8, each a marked example in the operator reference, with the
# jobs its U1 operation starts (the `job:KEY` references must name one).
USES = {
    "use-still-running": [{"key": "main", "mode": "create"}],
    "use-prepass-fork": [{"key": "prepass", "mode": "create"}],
    "use-support-none": [{"key": "main", "mode": "create"}, {"key": "analyst", "mode": "create"}],
    "use-written-next-job": [{"key": "finder", "mode": "existing"}],
    "use-clock-start": [{"key": "main", "mode": "self"}],
}
REFS = {"program": "[ap:PROG]", "page": "[ap:PAGE]", "event_session": "cc-00000000-0000-4000-8000-000000000000"}

# Contrary claims no destination may make (§9.1 row: the negative postconditions).
FORBIDDEN = (
    r"(?i)conductor (must|has to|needs to) (record|write) (a|one) decision (for|on|citing) (each|every)"
    r" (delegated |automatic |plain )?(piece )?check",
    r"(?i)read the whole pre-?screen",
    r"(?i)whole pre-?screen report",
    r"(?i)(return loop|switchboard|lane 2|lane-2) (starts|launches|opens) a (conductor )?fork",
    r"(?i)second (return )?loop (is|runs)",
    r"(?i)new (warming )?sender (is|was) (added|installed)",
    r"(?i)(queue|digest) (is )?capped at",
    r"(?i)`off` (still )?forks",
    r"(?i)(parent/detail-child|storage redesign)[^.]{0,60}\b(landed|is in place|now ships)",
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _example(text: str, label: str):
    start, end = f"<!-- {label}:start -->", f"<!-- {label}:end -->"
    assert start in text and end in text, label
    body = text.split(start, 1)[1].split(end, 1)[0].strip()
    assert body.startswith("```yaml\n") and body.endswith("\n```"), label
    return yaml.safe_load(body[len("```yaml\n"):-len("\n```")])


def _warmth(text: str) -> str:
    head = "**Owned fork-base warmth.**"
    assert head in text
    return text.split(head, 1)[1].split("**A Claude Manager forks itself", 1)[0]


def _real_switchboard_verb(verb: str) -> None:
    with pytest.raises(SystemExit) as done:
        oc_switchboard.main([verb, "--help"])
    assert done.value.code == 0, verb


def test_runtime_forms_and_prohibitions_inventory(capsys):
    loop, book, relay, reference, host = map(_text, (LOOP, BOOK, RELAY, REFERENCE, HOST))

    # docs/conductor-return-loop.md: the operator form and reference for §§5–6, pointing to the Toolkit for judgment.
    for word in ("return_loop: adopted", "stage 2", "`switch`", "oc.sh switchboard on --program",
                 "Wait owner: Switchboard", "arming_failure", "next.mode: existing", "PAGE", "COMMITMENT",
                 "actions.start_seat", "conductor:[ap:", "UNKNOWN", "conductor_gone", "held",
                 "note_last_line", "native_last_line", "gate_record", "`wait`", "`clock`",
                 "`none`", "`rearm`", "`wake`", "`page`", "`start`", "$event_session", "first match",
                 "The fork lane is off.", "conductor_fork: off", "no provider", "returns.jsonl", "handler: script",
                 "in_series_piece_check", "oc.sh steer \"[ap:PROG]\" --note --note-id", "--queue",
                 "From the Switchboard, not Dan", "attachment", "oc.sh ask", "retain_wait",
                 "[ap:IFLO88]", "[ap:X87LXF]", "[ap:RIXJ62]", "[ap:24ZVP5]", "not a routing authority"):
        assert word in loop, word
    # The known limits are stated as limits, not as working behaviour. A suspended or held scheduled start is no
    # longer one (W5): confirm or resume fires it once, which the clock section states as working behaviour.
    for word in ("hand-over", "not scheduled"):
        assert word in loop.split("## Known limits", 1)[1], word
    clock = loop.split("## Relay targets and clock starts", 1)[1].split("\n## ", 1)[0]
    for word in ("confirm", "resume", "same scheduled key", "starts no"):
        assert word in clock, word
    # Its stated prohibitions (§2's invariants, as the operator meets them).
    for sentence in ("launches no fork", "no second loop", "no second sender", "no queue cap",
                     "`off` is never an instruction to fork", "adopts no program"):
        assert sentence in loop, sentence
    # Every switchboard verb the reference names is a real subcommand of the one parser.
    verbs = set(re.findall(r"oc\.sh switchboard ([a-z][a-z-]+)", loop))
    assert {"return-arm", "return-status", "note", "return-message", "return-message-receipt"} <= verbs
    for verb in sorted(verbs):
        _real_switchboard_verb(verb)
    capsys.readouterr()
    # The record-only entry is the real steer parser's.
    steer = oc_steer.build_parser().parse_args(["[ap:PROG]", "--note", "--note-id", "n1", "--file", "/tmp/x"])
    assert steer.note and steer.note_id == "n1"

    # The five ordinary uses parse through the real grammar; together they show every action kind but `wake`
    # (lane 2's own), and each start compiles through U1's real owner parsers.
    kinds = set()
    for label, jobs in USES.items():
        then = _example(loop, label)["then"]
        parsed = R.parse_then(then, jobs=jobs)
        assert parsed["rules"], label
        for rule in parsed["rules"]:
            kinds.add(rule["action"]["kind"])
            if rule["action"]["kind"] == "start":
                compiled = R.compile_then_start(rule, refs=REFS)
                assert compiled["parsed"]["no_wait"], label
    assert {"rearm", "start", "none", "page"} <= kinds
    fork = _example(loop, "use-prepass-fork")["then"]["rules"][0]["action"]["start"]
    assert fork["command"] == "seat.fork" and "$event_session" in fork["argv"] and "--self" not in fork["argv"]
    clock = _example(loop, "use-clock-start")["then"]["rules"][0]
    assert isinstance(clock["after"], dict) and clock["when"] == {"source": "clock", "equals": "due"}

    # docs/conductor-bookkeeping.md: existing mode and the adopted wait-owner receipt, the legacy path preserved.
    for word in ("`existing`", "next.mode: existing", "Wait owner: Switchboard", "Wait owner: caller",
                 "arming_failure", "return_loop: adopted", "conductor-return-loop.md", "foreground",
                 "HOME", "carry", "returns.jsonl", "--return-receipts", "background: true",
                 "run_in_background: true", "3600000", "7200000", "--max 3000", "--max 6900"):
        assert word in book, word
    descriptor = _example(book, "existing-example")
    B._next(descriptor["next"])
    assert descriptor["next"]["mode"] == "existing" and "carry" not in descriptor["next"]
    start = B.compile_start(descriptor["start"], {"program": "[ap:PROG]", "socket": descriptor["next"]["handle"],
                                                  "page": "[ap:PAGE]"})
    assert start["command"] == "seat.quick" and start["parsed"]["no_wait"]
    with pytest.raises(B.BookkeepingError):
        B._next({**descriptor["next"], "carry": {"threads": ["x"]}})

    # docs/relay.md: the arming flags, the retained check evidence, the unchanged escalation table, the scoped
    # packet and the summary-window audit entry, with no claim that a storage redesign landed.
    for word in ("--piece-check-ruling", "--piece-check-agent", "Piece check application", "piece_check_delegation",
                 relay_piece_checks.SELECTION_INSTRUCTION, "[ap:IULRU4]", "summary", "check_due",
                 "escalation table is unchanged"):
        assert word in relay, word
    for reason in ("crashed", "stalled", "blocked", "low_confidence", "stale_binding", "check_due", "spill_limit",
                   "cap_reached", "step_up_wait", "start_refused", "cancelled", "audit_slots", "audit_partial"):
        assert reason in relay.split("## Exits and state", 1)[1], reason

    # docs/REFERENCE.md: short entries pointing to the one operator reference; the legacy wait line stays.
    for word in ("conductor-return-loop.md", "return-arm", "return-status", "switchboard note", "return-message",
                 "--note --note-id", "--queue", "seat `--max 3000` / 3600000 ms", "relay `--max 6900` / 7200000 ms"):
        assert word in reference, word

    # docs/claude-headless-host.md, owned-base warmth: armed-wait claims, separate release, own clock, actual costs.
    warmth = _warmth(host)
    for word in ("retain_wait", "release_wait", "watch:", "conductor:[ap:", "not applicable: native Claude sender",
                 "tick_one", "50 quiet minutes", "own", "no second sender", "never guaranteed", "usage ledger",
                 "hand-over"):
        assert word in warmth, word

    # No destination makes a contrary claim.
    for name, text in (("loop", loop), ("bookkeeping", book), ("relay", relay), ("reference", reference),
                       ("host", host)):
        for pattern in FORBIDDEN:
            assert not re.search(pattern, text), (name, pattern)

    # The Toolkit half: each applied page's captured edits and readback, witnessed as U1's are, and each destination's
    # extant Rationale edited, read unchanged with its reason, or absent. A passage on the adopted path names it in its
    # own words, one on the delegated path names the delegation; none makes a contrary claim. Every draft item is
    # applied (13, 15 and 16 in two parts) or listed as held, and §10.2's six Toolkit destinations are all covered.
    inventory = json.loads(INVENTORY.read_text(encoding="utf-8"))
    assert inventory["schema_version"] == 1 and inventory["contract"] == "[ap:YTGG90]"
    items, added = [], {}
    for row in inventory["pages"]:
        rationale = row["rationale"]
        pages = [row] + ([rationale] if rationale["disposition"] == "Edited and read back." else [])
        if rationale["disposition"] == "Read, unchanged.":
            assert rationale["why"] and re.fullmatch(r"[0-9a-f]{64}", rationale["read"]["sha256"])
        elif rationale["disposition"] != "Edited and read back.":
            assert rationale == {"disposition": "No Rationale child exists; none created."}, row["handle"]
        for page in pages:
            _witness(page)
            items += page["draft_items"]
            for edit in page["edits"]:
                path = edit.get("path", page["path"])
                if path == "adopted":
                    assert "adopted" in edit["after"], (page["handle"], edit["after_lines"])
                if path == "delegated":
                    assert "delegation" in edit["after"], (page["handle"], edit["after_lines"])
                for pattern in FORBIDDEN:
                    assert not re.search(pattern, edit["after"]), (page["handle"], edit["after_lines"], pattern)
                for item in edit.get("draft_items", page["draft_items"]):
                    added[item] = added.get(item, "") + edit["after"]
    held = [row["draft_item"] for row in inventory["held"]]
    assert sorted(set(items + held), key=int) == [str(n) for n in range(1, 23)] and not set(items) & set(held)
    assert all(items.count(item) == 1 for item in set(items) - {"13", "15", "16"})
    assert {"[ap:24ZVP5]", "[ap:45ZM0P]", "[ap:IULRU4]", "[ap:IFLO88]", "[ap:X87LXF]", "[ap:RIXJ62]"} <= {
        row["handle"] for row in inventory["pages"]}
    # The focused check's corrections are the ones applied: W7's earlier cheap repair and the digest's adoption gate.
    assert "already applied" in added["6"] and "needs no `--reopen` of yours" in added["7"]
    assert "In an adopted program a question carries the queued lines" in added["17"]
    assert "goes exactly as before" in added["17"] and "`digest_adopted`" in added["18"]
