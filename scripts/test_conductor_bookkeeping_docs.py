"""Check the operator forms and the captured live Toolkit edit/readback inventory.

The inventory is implementation evidence, not a second runtime rule owner or a
claim that a future live page still has its captured bytes.
"""
import hashlib
import json
import re
from pathlib import Path

import conductor_bookkeeping as B


ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs/conductor-bookkeeping.md"
INVENTORY = ROOT / "scripts/fixtures/conductor_bookkeeping_toolkit_inventory.json"
PAGES = {
    "[ap:Q7LJJB]": ("handoff_request", "--dry-run", "html land", "live state", "nonzero"),
    "[ap:IFLO88]": ("oc.sh step", "--max 3000", "--max 6900", "3600000", "7200000", "PARTIAL", "DRAFT"),
    "[ap:U0PDIS]": ("memory", "log_head", "starting", "edits_applied: 1", "40,000 UTF-8", "tidy.inventory"),
    "[ap:Y4DHSH]": ("HOME", "conductor_return", "carry", "no scope or audience default", "0–15", "judgment"),
    "[ap:IABDLR]": ("conductor_log", "conductor_run", "conductor_return", "Existing execution records"),
    "[ap:VL689Q]": ("conductor_log", "conductor_run", "conductor_return", "[ap:IABDLR]"),
    "[ap:USCX03]": ("handoff", "actual deciding author", "latest accepted PREFIX", "projected", "null", "html land"),
    "[ap:X87LXF]": ("oc.sh step", "--max 3000", "--max 6900", "3600000", "7200000", "Manual path"),
    "[ap:93TLNH]": ("Manual:", "Scripted:", "oc.sh step"),
    "f382b87e": ("manual path", "scripted path", "oc.sh step"),
    "[ap:XUWU84]": ("quick_state", "oc.sh step", "oc.sh handoff", "prompt-author/boom", "no second primary"),
}
TRIGGERS = ("[ap:Y4DHSH]", "[ap:X87LXF]", "[ap:93TLNH]", "f382b87e")


def _added(row):
    return "\n".join(edit["after"] for edit in row["edits"])


def _witness(row):
    assert row["disposition"] == "Edited and read back."
    for key in ("before", "after"):
        assert re.fullmatch(r"[0-9a-f]{64}", row[key]["sha256"])
        assert row[key]["note_bytes"] > 0
    assert row["before"]["sha256"] != row["after"]["sha256"]
    assert row["edits"]
    for edit in row["edits"]:
        assert edit["before"] != edit["after"]
        assert edit["after_sha256"] == hashlib.sha256(edit["after"].encode("utf-8")).hexdigest()


def test_runtime_contract_inventory():
    inventory = json.loads(INVENTORY.read_text(encoding="utf-8"))
    assert inventory["schema_version"] == 1
    assert inventory["contract"] == "[ap:GPD1Z1]"
    assert inventory["source_result"] == "[ap:VI1VFW]"
    pages = {row["handle"]: row for row in inventory["pages"]}
    assert set(pages) == set(PAGES)
    for handle, words in PAGES.items():
        row = pages[handle]
        _witness(row)
        for word in words:
            assert word in _added(row), (handle, word)
        rationale = row["rationale"]
        if handle in ("[ap:USCX03]", "[ap:XUWU84]"):
            assert rationale == {"disposition": "No Rationale child exists; none created."}
        else:
            _witness(rationale)
    for handle in TRIGGERS:
        text = _added(pages[handle])
        for word in ("precedent", "prompt_for", "split", "clean-room", "helpers:", "failed preflight"):
            assert word in text, (handle, word)
        why = _added(pages[handle]["rationale"])
        assert "preflight runs" in why and "mechanical checks" in why and "on demand" in why
    # These two runtime edits have exactly their contracted trigger/exclusion scope.
    assert len(pages["[ap:93TLNH]"]["edits"]) == len(pages["f382b87e"]["edits"]) == 1
    assert len(pages["[ap:VL689Q]"]["edits"]) == 1
    reporting = inventory["reporting_reference"]
    assert reporting["handle"] == "[ap:ZLKE2H]"
    _witness(reporting)
    _witness(reporting["rationale"])
    assert len(reporting["edits"]) == 1 and "not a second manual account or card call" in _added(reporting)
    assert inventory["held_fork"] == {"handle": "[ap:KBE3LV]", "disposition": "Untouched; the held sentence was not reapplied."}
    assert inventory["other_program_settings"] == "Unchanged; installation does not opt in a running program."
    doc, reference = DOC.read_text(), (ROOT / "docs/REFERENCE.md").read_text()
    for word in ("conductor-bookkeeping.md", "oc.sh step", "oc.sh handoff"):
        assert word in reference
    for word in ("HOME", "carry", "returns.jsonl", "--return-receipts", "right censored",
                 "UTF-8", "40,000", "html land", "nonzero", "background: true",
                 "run_in_background: true", "3600000", "7200000"):
        assert word in doc


def test_the_inventory_paragraph_carries_the_placement_rule():
    """WO2-2 as amended: the inventory paragraph states the placement rule, the named failure and
    the attestation route; no 'documented limit' sentence exists."""
    doc = DOC.read_text()
    for word in ("recorded placement", "virtual placement", "history_unreadable",
                 "--attest-dock", "--attest-snapshot", "--attest-apply", "unobserved"):
        assert word in doc, word
    assert "creation-time guess" in doc
    reference = (ROOT / "docs/REFERENCE.md").read_text()
    for word in ("placements", "--attest-dock", "--attest-apply", "unobserved"):
        assert word in reference, word


def _example(label, fence):
    text = DOC.read_text(encoding="utf-8")
    start, end = f"<!-- {label}:start -->", f"<!-- {label}:end -->"
    body = text.split(start, 1)[1].split(end, 1)[0].strip()
    closing = re.match(r"`+", fence)[0]
    assert body.startswith(fence + "\n") and body.endswith("\n" + closing)
    return body.split("\n", 1)[1].rsplit("\n", 1)[0]


def test_operator_examples_use_real_forms():
    page = B.parse_return_page(_example("return-example", "````markdown"), "[ap:PAGE]")
    run = page["run"]
    assert set(run) == B.RUN_KEYS
    assert run["next"]["mode"] == "self" and run["next"]["carry"]["threads"] == ["fixture"]
    start = B.compile_start(run["start"], {"program": "[ap:PROG]", "socket": "[ap:PAGE]", "page": "[ap:PAGE]"})
    assert start["command"] == "seat.quick" and start["parsed"]["no_wait"]
    request = B.parse_handoff_file(_example("handoff-example", "```yaml"), "[ap:PROG]")
    assert set(request) == B.HANDOFF_KEYS
    assert request["occasion"] == "handoff" and request["tidy"]["inventory"] == {}
    assert request["report"]["observed_state"] == "in_progress"
