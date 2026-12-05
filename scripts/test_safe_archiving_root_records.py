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

# The probe's unfinished shapes (P1–P3 and a typed Decision above a later PARTIAL).
# Title-word cases (P4 `continues`, P5 `DISPATCHED`, and `RUNNING` on a completed Decision) were retired under D2
# ([ap:ITMXFU], [ap:F0LHJZ] Robustness): the sweep reads the page, never a status word in its title.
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
    pytest.param("[ap:PROBE1] ⚖️ DECISION · accept Leg 4",
                 gate_record(artifact="Decision", decision="ACCEPT Leg 4") + "\n## PARTIAL\nstill checking the receipt\n",
                 id="a-typed-decision-above-a-later-partial"),
]


def rule_of(title, note, where):
    rows = [program_root(), folder(), page("probe", title, ROOT if where == "root" else "impl", note)]
    return {S.handle_of(m["row"]): m["rule"] for m in S.matches(rows, ROOT, window=2)}.get("[ap:PROBE1]")


@pytest.mark.parametrize("where", ["root", "filed"])
@pytest.mark.parametrize("title, note", BYPASSES)
def test_no_rule_takes_an_unfinished_page_through_s4_at_the_root_or_below_it(title, note, where):
    """DECISION [ap:TZBKKU] item 1 (under D2): a typed Result is S3's to judge and a Consolidation S1's; an unfilled
    template placeholder and a later PARTIAL keep a page unfinished from facts on the page itself, at the root and below it."""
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
    pytest.param("[ap:PROBE1] ⚖️ RESULT · Leg 2 · continues", "prompt\n\n## Result\n\n" + RESULT_RECORD + "round 1\n", "S3",
                 id="d2-continuing-title-with-real-result-is-s3"),
    pytest.param("[ap:PROBE1] ⚖️ DISPATCHED · RESULT · QUICK · Leg 5", "prompt\n\n## Result\n\n" + RESULT_RECORD, "S3",
                 id="d2-dispatched-title-with-real-result-is-s3"),
    pytest.param("[ap:PROBE1] ⚖️ DECISION · RUNNING · accept Leg 4", gate_record(artifact="Decision"), "S4",
                 id="d2-running-title-with-completed-decision-is-s4"),
    pytest.param("[ap:PROBE1] Conductor report", "```yaml\nconductor_report: {version: 1}\n```\n", "S2",
                 id="a-conductor-report-block"),
])
def test_valid_completed_root_records_keep_their_rules(title, note, rule):
    """DECISION [ap:TZBKKU]: preserve valid completed root records. A completed decision, verdict or handoff stays S4
    at the root; a real Result is S3; a root report block is S2, as before."""
    assert rule_of(title, note, "root") == rule


def test_apply_at_the_root_freezes_the_completed_decision_and_none_of_the_unfinished_pages(monkeypatch):
    """--apply over unfinished root records beside a completed root DECISION, three complete work days after the last
    write: only the DECISION freezes (basis sweep_S4)."""
    rows = [program_root(), page("done", "[ap:DONE01] ⚖️ DECISION · accept Leg 4", ROOT, gate_record(artifact="Decision"))]
    for n, probe in enumerate(BYPASSES):
        title, note = probe.values
        rows.append(page(f"p{n}", title.replace("[ap:PROBE1]", f"[ap:PROBE{n}]"), ROOT, note))
    daemon = Daemon()
    run(monkeypatch, rows, work_days(3), apply=True, daemon=daemon)
    assert frozen_by(daemon) == [(["[ap:DONE01]"], "sweep_S4")]


# ---------------------------------------------------------------------------------------------------------------
# Revision ([ap:Z02BI6]): a typed record that says outright it is not finished is no completed S4 record
# ---------------------------------------------------------------------------------------------------------------

# Each record's own completion field says it is unfinished: a Verdict's `verdict:` is not settled, or the record's
# own `status:` (its publication state) is DRAFT or PARTIAL. Its other fields (a decision's outcome, a stage) are
# business payload, never read as its state.
EXPLICITLY_UNFINISHED = [
    pytest.param(gate_record(artifact="Verdict", verdict="PENDING"), id="a-typed-verdict-pending"),
    pytest.param("```yaml\ngate_record:\n  artifact: Verdict\n  target: '[ap:SPEC01] rev 1'\n"
                 "  verdict: ‹GO | AMEND | NO-GO›\n```\n", id="a-typed-verdict-carrying-the-instruction-placeholder"),
    pytest.param(gate_record(artifact="Handoff", status="DRAFT"), id="a-typed-handoff-marked-draft"),
    pytest.param(gate_record(artifact="Handoff", status="PARTIAL"), id="a-typed-handoff-marked-partial"),
    pytest.param(gate_record(artifact="Decision", status="DRAFT", decision="ACCEPT Leg 4"),
                 id="a-typed-decision-whose-own-status-is-draft"),
    pytest.param("```yaml\ngate_record:\n  artifact: Decision\n  decision: ‹ACCEPT or REVISE›\n```\n",
                 id="a-typed-decision-carrying-the-instruction-placeholder"),
    pytest.param(gate_record(artifact="Verdict", verdict="GO", status="DRAFT"), id="a-settled-value-in-a-draft-verdict"),
]


@pytest.mark.parametrize("where", ["root", "filed"])
@pytest.mark.parametrize("title", ["[ap:PROBE1] 📄 the record", "[ap:PROBE1] ⚖️ DECISION · accept Leg 4"],
                         ids=["plain-title", "decision-title"])
@pytest.mark.parametrize("note", EXPLICITLY_UNFINISHED)
def test_s4_never_takes_a_typed_record_that_says_it_is_unfinished(note, title, where):
    """S4 takes completed decisions, settled verdicts and completed handoffs: a typed record whose own verdict is
    unsettled or whose own status is DRAFT or PARTIAL is none of them, at the root or filed, and neither the
    `⚖️ DECISION · …` title shape nor any other fallback makes the same record complete."""
    assert rule_of(title, note, where) is None


@pytest.mark.parametrize("where", ["root", "filed"])
@pytest.mark.parametrize("note", [
    pytest.param(gate_record(artifact="Decision", status="accepted"), id="a-decision-accepted"),
    pytest.param(gate_record(artifact="Decision", decision="HOLD Unit B until Dan answers", stage="PARTIAL"),
                 id="a-decision-whose-outcome-and-stage-are-payload"),
    pytest.param(gate_record(artifact="Verdict", verdict="NO-GO"), id="a-settled-verdict"),
    pytest.param(gate_record(artifact="Verdict"), id="a-legacy-verdict-without-a-verdict-field"),
    pytest.param(gate_record(artifact="Handoff"), id="a-legacy-handoff-without-a-status"),
    pytest.param(gate_record(artifact="Handoff", status="done"), id="a-handoff-done"),
])
def test_completed_and_legacy_typed_records_stay_s4(note, where):
    """The correction reads only explicit unfinished states: completed records stay S4, a record that omits its
    status or verdict is a legacy completed record (no new mandatory field), and a decision's outcome or a stage
    is never read as its publication state."""
    assert rule_of("[ap:PROBE1] 📄 the record", note, where) == "S4"


def test_a_root_audit_dock_whose_only_verdict_record_is_a_draft_stays_open():
    """The root audit-Dock rule rests on one settled verdict: a verdict record still marked DRAFT settles nothing, so
    neither the Dock nor the draft is matched."""
    rows = [program_root(), folder("audit", "[ap:AUDIT1] 📁 Audit 1 · UnitSpec @rev 1", is_dock=True),
            page("verdict", "[ap:VERDT1] ⚖️ GO · UnitSpec @rev 1", "audit",
                 gate_record(artifact="Verdict", verdict="GO", status="DRAFT"))]
    assert {S.handle_of(m["row"]): m["rule"] for m in S.matches(rows, ROOT, window=2)} == {}
