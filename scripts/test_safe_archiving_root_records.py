"""Unit S Leg 2 · the root-level S4 bypass, closed at every depth (DECISION [ap:TZBKKU] items 1 and 2).

Leg 1's probe ([ap:KV0NVX], "Root-level S4 bypasses") showed root S4 typing a Result or a Consolidation gate record,
so an unfinished page could freeze around S3's ending and title rules or S1's acceptance. Its five shapes, P1 to P5,
are asserted here with their authorized outcome: no rule takes them, at the root and filed below it. Valid completed
root records keep their rules. Each case sits outside Working notes, so S5's independent five-day rule never applies.
Synthetic inventories and fakes only (the dedicated file's helpers): no Workflowy, register, export or systemd.
"""
import json

import pytest

import oc_freeze_sweep as S
from test_safe_archiving_sweep_v5 import (ROOT, Daemon, folder, frozen_by, gate_record, page, program_root, run,
                                          work_days)

RESULT_RECORD = "```yaml\ngate_record: {artifact: Result}\n```\n"

# The probe's shapes, verbatim in substance (Leg 1's HANDOFF.md, probe_root_bypass.py).
BYPASSES = [
    pytest.param("[ap:PROBE1] ⚖️ RESULT · Leg 3",
                 "prompt\n\n## Result\n\n" + RESULT_RECORD + "\n## PARTIAL\nround 2 running\n",
                 id="P1-a-typed-result-above-a-later-partial"),
    pytest.param("[ap:PROBE1] ⚡ QUICK · a job still being written",
                 "Beneath this prompt, which stays untouched: `## Result`, then the gate record:\n\n```yaml\n"
                 "gate_record:\n  artifact: Result\n  target: ‹this socket›\n```\n",
                 id="P2-a-result-template-introduced-by-prose"),
    pytest.param("[ap:PROBE1] ⚖️ DECISION · DISPATCHED · a decider's socket",
                 "Decide, then write beneath:\n\n```yaml\ngate_record:\n  artifact: Decision\n"
                 "  decision: ‹ACCEPT or REVISE›\n```\n",
                 id="P2-a-decision-template-in-a-dispatched-decider-socket"),
    pytest.param("[ap:PROBE1] ⚖️ CONSOLIDATION · DRAFT · FINAL · covers the program · rev 1",
                 "```yaml\ngate_record: " + json.dumps({"artifact": "Consolidation", "kind": "FINAL", "status": "DRAFT",
                                                       "rev": 1, "covers": {"scope": "[ap:PROGRM]"}}) + "\n```\n",
                 id="P3-a-draft-consolidation-final"),
    pytest.param("[ap:PROBE1] ⚖️ CONSOLIDATION · DRAFT · PREFIX · rev 1",
                 "```yaml\ngate_record: " + json.dumps({"artifact": "Consolidation", "kind": "PREFIX",
                                                       "status": "DRAFT"}) + "\n```\n",
                 id="P3-a-draft-prefix"),
    pytest.param("[ap:PROBE1] ⚖️ RESULT · Leg 2 · continues", "prompt\n\n## Result\n\n" + RESULT_RECORD + "round 1\n",
                 id="P4-a-continuing-leg-with-a-typed-result"),
    pytest.param("[ap:PROBE1] ⚖️ DISPATCHED · RESULT · QUICK · Leg 5", "prompt\n\n## Result\n\n" + RESULT_RECORD,
                 id="P5-a-dispatched-leg-with-a-typed-result"),
    # The same boundary for the other S4 shapes (Unit S Leg 2's judgment, recorded in its Result): a typed Decision
    # whose last real heading is a PARTIAL, and one titled RUNNING, are explicitly unfinished.
    pytest.param("[ap:PROBE1] ⚖️ DECISION · accept Leg 4",
                 gate_record(artifact="Decision", decision="ACCEPT Leg 4") + "\n## PARTIAL\nstill checking the receipt\n",
                 id="a-typed-decision-above-a-later-partial"),
    pytest.param("[ap:PROBE1] ⚖️ DECISION · RUNNING · accept Leg 4", gate_record(artifact="Decision"),
                 id="a-typed-decision-titled-running"),
]


def rule_of(title, note, where):
    rows = [program_root(), folder(), page("probe", title, ROOT if where == "root" else "impl", note)]
    return {S.handle_of(m["row"]): m["rule"] for m in S.matches(rows, ROOT, window=2)}.get("[ap:PROBE1]")


@pytest.mark.parametrize("where", ["root", "filed"])
@pytest.mark.parametrize("title, note", BYPASSES)
def test_no_rule_takes_an_unfinished_page_through_s4_at_the_root_or_below_it(title, note, where):
    """DECISION [ap:TZBKKU] item 1: a typed Result is S3's to judge and a Consolidation S1's; a template, a later
    PARTIAL and an unfinished title keep a page unfinished. The same rule holds at the root and below it."""
    assert rule_of(title, note, where) is None


def test_a_draft_final_at_the_root_closes_no_scope():
    """P3 from S1's side: the DRAFT FINAL's scope is not S1 either (no matching explicit acceptance)."""
    rows = [program_root(), folder("unit", "[ap:UNITS1] 📁 Unit S"),
            page("final", "[ap:FINAL1] ⚖️ CONSOLIDATION · DRAFT · FINAL · covers Unit S · rev 1", ROOT,
                 gate_record(artifact="Consolidation", kind="FINAL", status="DRAFT", rev=1,
                             covers={"scope": "[ap:UNITS1]"}))]
    assert {S.handle_of(m["row"]): m["rule"] for m in S.matches(rows, ROOT, window=2)} == {}


@pytest.mark.parametrize("title, note, rule", [
    pytest.param("[ap:PROBE1] ⚖️ DECISION · accept Leg 4", gate_record(artifact="Decision"), "S4", id="typed-decision"),
    pytest.param("[ap:PROBE1] ⚖️ GO · Unit B @rev 2", gate_record(artifact="Verdict", verdict="GO"), "S4",
                 id="typed-verdict"),
    pytest.param("[ap:PROBE1] 🤝 HANDOFF · to Conductor 012", gate_record(artifact="Handoff"), "S4", id="typed-handoff"),
    pytest.param("[ap:PROBE1] ⚖️ RESULT · Leg 6 · done", "prompt\n\n## Result\n\n" + RESULT_RECORD + "Done.\n", "S3",
                 id="a-real-result-is-s3"),
    pytest.param("[ap:PROBE1] Conductor report", "```yaml\nconductor_report: {version: 1}\n```\n", "S2",
                 id="a-conductor-report-block"),
])
def test_valid_completed_root_records_keep_their_rules(title, note, rule):
    """DECISION [ap:TZBKKU]: preserve valid completed root records. A completed decision, verdict or handoff stays S4
    at the root; a real Result is S3; a root report block is S2, as before."""
    assert rule_of(title, note, "root") == rule


def test_apply_at_the_root_freezes_the_completed_decision_and_none_of_the_unfinished_pages(monkeypatch):
    """--apply over P1 to P5 beside a completed root DECISION, three complete work days after the last write: only
    the DECISION freezes (basis sweep_S4)."""
    rows = [program_root(), page("done", "[ap:DONE01] ⚖️ DECISION · accept Leg 4", ROOT, gate_record(artifact="Decision"))]
    for n, probe in enumerate(BYPASSES[:7]):
        title, note = probe.values
        rows.append(page(f"p{n}", title.replace("[ap:PROBE1]", f"[ap:PROBE{n}]"), ROOT, note))
    daemon = Daemon()
    run(monkeypatch, rows, work_days(3), apply=True, daemon=daemon)
    assert frozen_by(daemon) == [(["[ap:DONE01]"], "sweep_S4")]
