"""U3's maintained operator docs and its Toolkit edit/readback inventory (contract [ap:1AJIEE] §§9.1, 10.2).

The docs are the operator reference; the Toolkit owns judgment. This test checks `docs/conductor-forks.md` and the
surgical references beside it against the real fork-lane constants and command parsers, and witnesses the captured
inventory of the Toolkit passages applied so far (U1's `_witness`): evidence of each edit and its readback, not a
second rule owner, and no claim that a live page still has its captured bytes. Every §10.2 destination is
dispositioned there, any held entry listed as held.
"""
import json
import re
from pathlib import Path

import pytest
import yaml

import conductor_fork_policy as policy
import oc_switchboard
from engine.switchboard import conductor_forks as forks
from test_conductor_bookkeeping_docs import _witness


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
FORKS = DOCS / "conductor-forks.md"
INVENTORY = ROOT / "scripts/fixtures/conductor_fork_toolkit_inventory.json"
DRAFT_ITEMS = {str(n) for n in range(1, 26)} | {"7b"}
# The section-load passages must keep the whole-note duty they touch (§6.8's whole-note ledger).
WHOLE_READ = {"8": "read whole", "14": "whole read", "15": "no summary stands in", "23": "no summary stands in"}


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.;:])\s+|\n", text) if s.strip()]


def _added(row) -> str:
    return "\n".join(edit["after"] for edit in row["edits"])


def _no_contrary_claim(name: str, text: str) -> None:
    assert not re.search(r"40\s?KB|40,000 (UTF-8 )?bytes", text), (name, "stale 40 KB heavy size")
    for sentence in _sentences(text):
        assert not ("`all`" in sentence and "45" in sentence), (name, "all subjected to heavy's 45%", sentence)
    assert not re.search(r"(?i)(hint|on_return)[^.]{0,60}\b(can|may|does|will) override", text), (name, "off override")
    assert not re.search(r"(?i)(fork|you) (must|then) (copy|fill|arm)[^.]{0,40}(id|wait)", text), (name, "clerical path")


def _real_verb(verb: str) -> None:
    with pytest.raises(SystemExit) as done:
        oc_switchboard.main([verb, "--help"])
    assert done.value.code == 0, verb


def test_runtime_surface_and_negative_postconditions(capsys):
    doc = FORKS.read_text(encoding="utf-8")

    # The operator reference: adoption, the dial, commands, the chain, the packet, the page, wakes, failures.
    for word in ("return_loop: adopted", "stage 2", "conductor_fork", "`off`", "`heavy`", "`all`", "45%",
                 "30,000 UTF-8 bytes", "fork_batch", "`HANDOVER`", "xhigh", "return-status", "return-action",
                 "return-fork-proof", "fork --return-action", "fork --self", "fork_point: return",
                 "conductor_fork_return_prompt", "start_conductor_return", "fork_return_proof",
                 "CONDUCTOR PAGE · [ap:PAGE]", "packet_material", "unrecorded", "--record", "conductor-loads.md",
                 "`fork:ID:delta`", "handler: fork", "paid-call ids",
                 "launch_unknown", "Nothing started", "No third attempt", "Handed back",
                 "[ap:KBE3LV]", "[ap:IFLO88]", "installing or restarting changes no program's policy"):
        assert word in doc, word
    # The documented numbers and words are the code's.
    assert policy.MODES == ("off", "heavy", "all") and policy.normalize_mode(None) == "heavy"
    assert policy.normalize_mode("on") == policy.normalize_mode(True) == "heavy" and policy.normalize_mode(False) == "off"
    assert policy.HEAVY_CONTEXT == 0.45 and policy.HEAVY_BYTES == 30_000
    assert forks.FORK_BATCH == 3 and forks.ATTEMPTS == 2 and forks.FORK_WAIT_S == 540
    page = yaml.safe_load(re.search(r"```yaml\n(conductor_fork_return:.*?)```", doc, re.S).group(1))
    control = page["conductor_fork_return"]
    assert control["schema_version"] == 1 and control["wake"] in forks.WAKES
    assert set(re.search(r"wake: none\s+# (.*)", doc).group(1).replace("·", " ").split()) == set(forks.WAKES)
    for verb in ("return-status", "return-action", "return-fork-proof"):
        _real_verb(verb)
    capsys.readouterr()

    # The surgical references point to it and name the real internal verbs.
    loop = (DOCS / "conductor-return-loop.md").read_text(encoding="utf-8")
    book = (DOCS / "conductor-bookkeeping.md").read_text(encoding="utf-8")
    reference = (DOCS / "REFERENCE.md").read_text(encoding="utf-8")
    host = (DOCS / "claude-headless-host.md").read_text(encoding="utf-8")
    assert "conductor-forks.md" in loop and "engine.switchboard.conductor_forks:ForkLane" in loop
    assert "launches no fork" in loop and "`off` is never an instruction to fork" in loop
    assert "conductor_fork_return" in book and "kind: fork" in book and "conductor-forks.md" in book
    assert "return-fork-proof" in reference and "return-action --id" in reference and "conductor-forks.md" in reference
    assert "Operator reference: [conductor-forks.md](conductor-forks.md)." in host

    # The Toolkit half: every applied passage witnessed, an adopted-path one adopted-only in its own words; every
    # draft item and every §10.2 destination dispositioned; any held one listed as held.
    inventory = json.loads(INVENTORY.read_text(encoding="utf-8"))
    assert inventory["schema_version"] == 1 and inventory["contract"] == "[ap:1AJIEE]"
    items = []
    for row in inventory["pages"]:
        _witness(row)
        items += row["draft_items"]
        for edit in row["edits"]:
            path = edit.get("path", row["path"])
            assert path in ("adopted", "both"), (row["handle"], edit["after_lines"], path)
            if path == "adopted":
                assert "adopted" in edit["after"], (row["handle"], edit["after_lines"])
        _no_contrary_claim(row["handle"], _added(row))
    held = [row["draft_item"] for row in inventory["held"]]
    assert all(row["disposition"] == "Held, untouched." and row["why"] for row in inventory["held"])
    assert sorted(items + held) == sorted(DRAFT_ITEMS) and len(items + held) == len(DRAFT_ITEMS)
    assert len(inventory["destinations"]) >= 12 and all(d["disposition"] for d in inventory["destinations"])
    by_item = {item: _added(row) for row in inventory["pages"] for item in row["draft_items"]}
    for item, words in WHOLE_READ.items():
        assert words in by_item[item], (item, words)
    # The adopted path keeps no separate account or base-clerical ritual, and names the load gaps it has.
    fork_page = by_item["2"]
    assert "No account comes to you" in fork_page and "without that record" in fork_page
    assert "could not read" in by_item["7"] and "conductor_loads summary" in by_item["7"] and "--record" in by_item["7"]
    _no_contrary_claim("conductor-forks.md", doc)
