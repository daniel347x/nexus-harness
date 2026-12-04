"""Unit S Leg 1 · adversarial acceptance tests for the sweep and the cut (MasterSpec [ap:NMAS6N] rev 5).

Written before the production fix by the dedicated test author Dan asked for (Unit S [ap:CQNCE6], adopted by
[ap:OWA38Y]). The contract is rev 5's §6.2(4) and §7.3: CF-12 (S3 reads the report outside fenced examples), CF-13
and CF-19 (S4 anywhere beneath the root, bare verdict and decision layouts), CF-16 (S1's legacy layouts; a stale DRAFT
payload needs its matching explicit acceptance), CF-21 (everything at or beneath a live or unclear socket stays, in
the sweep's gate and in the cut's ripeness), the replacement of CF-22's title exclusions by the page's own markers,
and S5 (pages directly in a Working-notes placement, five complete work days). S5 is an independent five-work-day
rule; nested S4 never lets a typed Result or a DRAFT Consolidation FINAL
bypass S3 or S1; root-level S4 behaviour is left as it is here.

Every case drives public behaviour or an existing seam (oc_freeze_sweep.matches and sweep, oc_archive_cut.plan_cut and
read_move_evidence) over synthetic inventories, fake freeze facts and fake daemons. Nothing here reads a historic
program, the live Workflowy daemon, the Claude host, a freeze register, the export repository or systemd; conftest's
autouse guards (OC_EXPORT_SETTINGS among them) stay in force. Each case states the interpretation it expects. Which
cases fail on the unchanged production code, and why, is recorded in the Unit S Leg 1 Result [ap:KV0NVX], so this
file stays true once the fix lands.
"""
import asyncio
import json
from unittest.mock import patch

import pytest

import oc_archive_cut as A
import oc_freeze as F
import oc_freeze_sweep as S
import oc_registry
from oc_archive_inventory import inventory_row
from test_oc_archive_frozen import (DAYS as CUT_DAYS, FROZEN_AT, NOW as CUT_NOW, ROOT as CUT_ROOT,
                                    ROOT_ID as CUT_ROOT_ID, FreezeDaemon, moved_ids, node, ripe_facts, stays, uid)

ROOT, VAULT = "5a000000-0000-4000-8000-000000000000", "5f000000-0000-4000-8000-000000000000"
# Every page's last write unless a case says otherwise: Friday 2026-11-20, 10:00 in America/New_York.
T0 = F._epoch("2026-11-20T15:00:00Z")
# Today, Monday 2026-11-30, 10:00 in America/New_York. Today is never a complete work day (§5.4).
NOW = F._epoch("2026-11-30T15:00:00Z")
# The program's complete work days after T0's day, in order; the calendar days between them are idle time (A-8).
WORK = ["2026-11-21", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"]


def work_days(n):
    """n complete work days after T0's day, listed with T0's own day and today, neither of which ever counts."""
    return ["2026-11-20", *WORK[:n], "2026-11-30"]


# ---------------------------------------------------------------------------------------------------------------
# Synthetic programs, facts and daemons
# ---------------------------------------------------------------------------------------------------------------

def page(identifier, name, parent=ROOT, note="", *, modified=T0, is_dock=False):
    return inventory_row({"id": identifier, "name": name, "note": note, "parent_id": parent, "is_dock": is_dock,
                          "createdAt": modified, "modifiedAt": modified})


def program_root():
    return page(ROOT, "[ap:PROGRM] 🧊 PROGRAM · a synthetic program #prog-root", VAULT)


def folder(identifier="impl", name="📁 Implementation · Unit S", parent=ROOT, **kw):
    """An ordinary folder: no Working-notes placement, no control record, no typed record."""
    return page(identifier, name, parent, **kw)


def working_notes(identifier="wn", name="[ap:WNOTES] 📁 Working notes · synthetic #wfy-ns--local", is_dock=True):
    """A Working-notes placement (C-6 §6.7, oc_freeze.is_working_notes): a root child titled 📁 Working notes[ · ‹scope›],
    usually a local Anchor Dock."""
    return page(identifier, name, ROOT, is_dock=is_dock)


def gate_record(**fields):
    return "```yaml\ngate_record: " + json.dumps(fields) + "\n```\n"


def facts(days, *, readable=True, problems=()):
    """program_facts' answer for one program: the work days its journal shows (§5.3), nothing frozen, no pin, no
    release. The settings start from the one loader, so any setting the fix adds keeps its default."""
    settings = {**F.window_settings(), "window_work_days": 2, "day_zone": "America/New_York",
                "release_grace_days": 2, "idle_release_after_days": 0}
    work = {"days": list(days), "counted": len(days), "excluded": {}, "lines": len(days), "last": None,
            "last_unknown": None, "untimed": 0}
    return {"readable": readable, "problems": list(problems), "status": None, "work": work if readable else None,
            "roots": [], "pins": [], "release": None, "settings": settings}


NOBODY = {"readable": True, "notes": [], "sessions": []}


def live(*sessions):
    """The live-session reader's answer (§8.3) from (id, socket, why); why None is a session whose turn landed."""
    return {"readable": True, "notes": [], "sessions": [
        {"id": sid, "backend": "claude", "role": "worker", "socket": socket, "live": why is not None,
         "why": why or "landed, nothing pending"} for sid, socket, why in sessions]}


class Daemon:
    """The daemon as the sweep meets it: node.freeze answers what it froze, node.ancestors resolves nothing (a socket
    the inventory lacks is then unclear), and any other call fails the test, so nothing reaches Workflowy."""

    def __init__(self):
        self.calls = []

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if verb == "freeze":
            return json.dumps({"success": True, "operation": "node.freeze", "changed": True, "warnings": [],
                               "detail": {"success": True, "refused": [], "frozen": [
                                   {"handle": h, "root": h, "already": False, "frozen_at": "t", "registered": True}
                                   for h in params["handles"]]}})
        if verb == "ancestors":
            return json.dumps({"success": False, "error": {"code": "not_found", "message": "resolves to no node"}})
        raise AssertionError(("unexpected daemon call", family, verb, params))


def run(monkeypatch, rows, days, *, sessions=NOBODY, fact=None, apply=False, daemon=None):
    """One program's sweep over `rows` (rows[0] is the root), as oc.sh freeze_sweep runs it, on fakes."""
    async def read_rows(wf, handle):
        return rows[0], rows

    async def program_facts(wf, handle, rows_, root_id, *, journal="frozen"):
        assert journal == "all"
        return fact if fact is not None else facts(days)

    async def read_registry(wf, note, **kw):
        return None, []
    monkeypatch.setattr(F, "read_rows", read_rows)
    monkeypatch.setattr(F, "program_facts", program_facts)
    monkeypatch.setattr(F, "live_sessions", lambda program, registry=(): sessions)
    monkeypatch.setattr(oc_registry, "read_registry", read_registry)
    return asyncio.run(S.sweep(daemon or Daemon(), "[ap:PROGRM]", apply=apply, now=NOW))


def verdicts(data):
    """{handle: (rule, gate)} for every match of one sweep; gate None means it would freeze."""
    return {S.handle_of(m["row"]): (m["rule"], m["gate"]) for m in data["matches"]}


def free(data):
    """The handles the sweep would freeze (or froze): the outermost matches no gate holds."""
    return sorted(S.handle_of(m["row"]) for m in data["would_freeze"])


def frozen_by(daemon):
    return [(p["handles"], p["basis"]) for _family, verb, p in daemon.calls if verb == "freeze"]


def rules(rows):
    """{handle: rule} for every node S.matches lists beneath ROOT, before any gate (time, pins, sockets)."""
    return {S.handle_of(m["row"]): m["rule"] for m in S.matches(rows, ROOT, window=2)}


def filed(note, title="[ap:SOCKET] ⚡ QUICK · a job"):
    """The rule one socket gets when it is filed in an ordinary folder (outside Working notes), or None."""
    return rules([folder(), page("socket", title, "impl", note)]).get("[ap:SOCKET]")


# ---------------------------------------------------------------------------------------------------------------
# CF-12 · S3 reads the substantive report outside fenced examples, in both directions (§7.3 S3, rev 5)
# ---------------------------------------------------------------------------------------------------------------

# The lead: H2PH8R's [ap:50XXUZ], reduced to its shape. The prompt mentions ```yaml inside a sentence (its line 105),
# shows a fenced gate-record template (lines 381-400), and the worker's real `## Result` and record follow (421-442).
# Pairing every triple backtick with the next one joins the prose mention to the template's opening fence and the
# template's closing fence to the real record's opening fence, so the real Result vanishes and S3 misses the page.
REPRO = (
    "## The job\n\n"
    "**e. The queue page [ap:QUEUE1].** Make exactly two changes:\n"
    "- Add `spikes: []` as the last top-level key **inside the same ```yaml fence** as `allocator_queue:`.\n\n"
    "Touch no entry, no comment and no other byte.\n\n"
    "**2. Beneath this prompt, which stays untouched:** `## Result`, then the gate record:\n\n"
    "```yaml\n"
    "gate_record:\n"
    "  artifact: Result\n"
    "  target: ‹this socket›\n"
    "  steers_received: ‹one line each, or none›\n"
    "```\n\n"
    "**3. Then the body.** Its first line is `For the human → [ap:‹child›]`.\n\n\n"
    "## Result\n\n"
    "```yaml\n"
    "gate_record:\n"
    "  artifact: Result\n"
    "  target: '[ap:SOCKET]'\n"
    "  ledger_items: none\n"
    "```\n\n"
    "For the human → [ap:HUMAN1]\n\n"
    "**Outcome:** done.\n")

# The report's constructed opposite ([ap:1HBQKJ], CF-12's new finding): ```yaml mentioned in prose, then a fenced
# template that holds `## Result`. The same pairing exposes the template's heading, so an unfinished prompt reads
# as finished work.
CONSTRUCTED = ("Write your gate record inside a ```yaml fence, beneath the heading below.\n\n"
               "Copy this template when you finish:\n\n"
               "```markdown\n## Result\n\n(your report)\n```\n")

RESULT_RECORD = "```yaml\ngate_record: {artifact: Result}\n```\n"


@pytest.mark.parametrize("note", [
    # Triple backticks inside a sentence, with words after them on the line, open nothing.
    pytest.param(REPRO, id="lead-H2PH8R-prose-yaml-then-template-then-real-result"),
    pytest.param(REPRO.replace("\n", "\r\n"), id="lead-H2PH8R-with-CRLF-line-ends"),
    pytest.param("Wrap the record in ``` marks, never in quotes.\n\n## Result\n\n" + RESULT_RECORD + "Done.\n",
                 id="bare-backticks-inside-a-sentence"),
    pytest.param("A line of ~~~ closes a tilde fence.\n\n## Result\n\n~~~yaml\ngate_record: {artifact: Result}\n~~~\n"
                 "Done.\n", id="bare-tildes-inside-a-sentence"),
    pytest.param("Keep the two `inline ```markdown` cases green.\n\n## Result\n\n" + RESULT_RECORD + "Done.\n",
                 id="backticks-inside-a-code-span"),
    # A code span that ends the line is still no fence: a backtick fence's info string never holds a backtick.
    pytest.param("Its fence opens with `` ```yaml ``\n\n## Result\n\n" + RESULT_RECORD + "Done.\n",
                 id="double-backtick-code-span-ending-the-line"),
    pytest.param("Its fence opens with `" + "```yaml" + "`\n\n## Result\n\n" + RESULT_RECORD + "Done.\n",
                 id="single-backtick-code-span-ending-the-line"),
    # Repeated, adjacent and longer fences close where Markdown closes them, and a real Result after them stays.
    pytest.param("```yaml\na: 1\n```\n```markdown\n## PARTIAL\n(how an unfinished round looks)\n```\n## Result\nDone.\n",
                 id="adjacent-closed-fences-then-the-result"),
    pytest.param("## Result\nDelivered.\n```markdown\n## PARTIAL\nexample only\n```\n",
                 id="line-start-fenced-partial-after-the-result"),
    pytest.param("````markdown\nan example with ``` inside\n```\n````\n## Result\nDone.\n" + RESULT_RECORD,
                 id="four-backtick-example-holding-three"),
    pytest.param("```markdown\n## Result\n(template)\n````\n## Result\nThe real report.\n",
                 id="a-longer-closing-fence-closes"),
    pytest.param("~~~~markdown\n## Result\n~~~\n(still the example)\n~~~~\n## Result\nThe real report.\n",
                 id="four-tilde-example-holding-three"),
    pytest.param("```yaml\r\na: 1\r\n```\r\n## Result\r\nDone.\r\n", id="CRLF-closed-fence-then-the-result"),
    pytest.param("Write the record in a ```yaml block.\n\n````markdown\n## Result\n\n```yaml\ngate_record: ‹fields›\n```\n"
                 "````\n\n## Result\n\n" + RESULT_RECORD + "Done.\n",
                 id="prose-mention-then-a-four-backtick-template-then-the-real-result"),
    # The two inline language-fence compatibility examples (test_oc_freeze_sweep.py, kept unchanged there) and their
    # consequence: an inline-labelled example closes at its inline closing fence, so a real Result after it stays.
    pytest.param("## Result\nDelivered.\ninline ```markdown\n## PARTIAL\nexample\ninline ```\n",
                 id="compat-inline-fenced-partial-cannot-cancel-the-result"),
    pytest.param("inline ```markdown\n## Result\nexample\ninline ```\n\n## Result\nThe real report.\n",
                 id="compat-inline-example-then-a-real-result"),
])
def test_a_real_result_stays_visible_whatever_fences_and_backticks_stand_before_or_after_it(note):
    """A page whose last real heading is `## Result` is S3, whatever prose mentions of fences, code spans, examples
    or CRLF line ends surround it: fence handling never erases the substantive report."""
    assert filed(note) == "S3"


@pytest.mark.parametrize("note", [
    pytest.param(CONSTRUCTED, id="report-constructed-prose-yaml-then-template"),
    pytest.param(CONSTRUCTED.replace("\n", "\r\n"), id="report-constructed-with-CRLF-line-ends"),
    pytest.param("Close a tilde block with ~~~ on its own line.\n\n~~~markdown\n## Result\n(template)\n~~~\n",
                 id="prose-tildes-then-a-tilde-template"),
    pytest.param("Start the block with `` ```markdown `` and end it with `` ``` ``.\n\n```markdown\n## Result\n"
                 "(template)\n```\n", id="code-spans-then-a-template"),
    pytest.param("Use ``` for code and ``` again for its end.\n```markdown\n## Result\n(template)\n```\n",
                 id="two-mentions-on-one-line-then-a-template"),
    pytest.param("Use ``` for code.\nNever put ``` in a table.\n```markdown\n## Result\n(template)\n```\n",
                 id="two-mentions-on-two-lines-then-a-template"),
    pytest.param("Mention ``` in prose.\ninline ```markdown\n## Result\nexample\ninline ```\n",
                 id="a-prose-mention-then-the-compat-inline-example"),
    pytest.param("Write the record in a ```yaml block.\n\n````markdown\n## Result\n\n```yaml\ngate_record: ‹fields›\n```\n"
                 "````\n", id="prose-mention-then-a-four-backtick-template-with-its-record"),
    pytest.param("inline ```markdown\n## Result\nexample\ninline ```\n", id="compat-inline-fenced-result"),
    # Inside a fence opened at the start of a line, only a fence line closes it; prose ending in backticks does not.
    pytest.param("```markdown\nTemplate: close a fence with ```\n## Result\n(fill in)\n```\n",
                 id="prose-ending-in-backticks-inside-an-open-fence-closes-nothing"),
    # A fence is closed only by the same character, at least as long; an unclosed example runs to the note's end.
    pytest.param("Template:\n```markdown\n## Result\n(fill in)\n~~~\n", id="a-backtick-fence-is-not-closed-by-tildes"),
    pytest.param("Template:\n```markdown\n## Result\n(fill in)\n", id="an-unclosed-template-runs-to-the-end"),
    pytest.param("````markdown\n## Result\n(template)\n```\n", id="a-shorter-fence-does-not-close-a-longer-one"),
    pytest.param("```markdown\r\n## Result\r\n(template)\r\n```\r\n", id="CRLF-template"),
    pytest.param("> ## Result\n> (a quoted template)\n", id="a-blockquoted-template"),
    # Escaped literal text: `\n## Result` inside a code span is an instruction, not a heading.
    pytest.param("When finished, end the note with `\\n## Result` and your report.\n",
                 id="escaped-newline-in-a-code-span"),
])
def test_a_quoted_or_fenced_template_never_makes_an_unfinished_page_finished(note):
    """A page whose only `## Result` sits in a fenced, quoted or escaped example is not finished: no rule takes it."""
    assert filed(note) is None


@pytest.mark.parametrize("note", [
    pytest.param("## Result\nRound 1 landed.\n\nRound 2 note: wrap new records in ``` fences.\n\n## PARTIAL\n"
                 "Round 2 is still running.\n\n```yaml\nprogress: {done: 3, of: 7}\n```\n",
                 id="a-prose-mention-never-hides-a-later-partial"),
    pytest.param("## PARTIAL\nStopped at step 3.\n\nWhen done, put the record in a ```yaml block under this heading:\n\n"
                 "```markdown\n## Result\n(the final report)\n```\n",
                 id="a-prose-mention-never-exposes-a-template-result-after-a-partial"),
    pytest.param("## Result\nround 1\n## PARTIAL\nround 2 running\n", id="a-genuine-partial-after-the-result"),
    pytest.param("## PARTIAL\nround 1 stopped\n```markdown\n## Result\n(template)\n```\n",
                 id="a-fenced-result-after-a-genuine-partial"),
])
def test_a_genuine_later_partial_stays_the_last_word(note):
    """S3 takes a page ending in a Result: a real `## PARTIAL` after the Result keeps the page unfinished."""
    assert filed(note) is None


def test_the_lead_case_end_to_end_freezes_the_finished_socket_and_never_the_unfinished_prompt(monkeypatch):
    """--apply over both CF-12 directions, three complete work days after the last write: the H2PH8R-shaped socket
    is finished work (basis sweep_S3); the constructed prompt, whose only `## Result` is its template's, is not."""
    rows = [program_root(), folder(),
            page("socket", "[ap:SOCKET] ⚖️ RESULT · stage 0 · done", "impl", REPRO),
            page("prompt", "[ap:PROMPT] ⚡ QUICK · a job still being written", "impl", CONSTRUCTED)]
    daemon = Daemon()
    run(monkeypatch, rows, work_days(3), apply=True, daemon=daemon)
    assert frozen_by(daemon) == [(["[ap:SOCKET]"], "sweep_S3")]


# ---------------------------------------------------------------------------------------------------------------
# S3 reads the page's newest marker, never a status word in its title
# ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "[ap:SOCKET] ⚖️ DISPATCHED · RESULT · QUICK · Leg 5 · a background pass",  # GOK2NZ's shape ([ap:ZW6WXA])
    "[ap:SOCKET] ⚖️ RESULT · Leg 3 · RUNNING",
    "[ap:SOCKET] ⚖️ RESULT · Leg 4 · PARTIAL",
    "[ap:SOCKET] ⚖️ RESULT · Leg 14 · HELD",
    "[ap:SOCKET] ⚖️ RESULT · Leg 1 · continues",
    "[ap:SOCKET] ⚖️ RESULT · Leg 2 · continuing"])
def test_s3_takes_a_finished_page_whatever_continuing_dispatched_running_partial_or_held_title_it_has(title):
    """A finished leg's newest real Result wins over every former title exclusion."""
    assert filed("prompt\n\n## Result\n\nThe finished leg's report.\n", title) == "S3"


@pytest.mark.parametrize("marker", ["PARTIAL", "Continuation"])
def test_a_newest_unfinished_marker_is_neither_s3_nor_s4(marker):
    note = "## Result\nThe earlier report.\n" + gate_record(artifact="Decision") + f"\n## {marker}\nWork resumed.\n"
    assert filed(note, "[ap:SOCKET] ⚖️ DECISION · done") is None


@pytest.mark.parametrize("title", [
    "[ap:SOCKET] ⚖️ DECISION · on a leg that continues",
    "[ap:SOCKET] ⚖️ DECISION · accept the DISPATCHED result",
    "[ap:SOCKET] ⚖️ DECISION · RUNNING",
    "[ap:SOCKET] ⚖️ DECISION · PARTIAL",
    "[ap:SOCKET] ⚖️ DECISION · HELD",
])
def test_s4_reads_a_completed_decision_not_its_title_status_words(title):
    assert filed(gate_record(artifact="Decision", status="accepted"), title) == "S4"


def test_s3_still_takes_a_page_titled_done():
    assert filed("prompt\n\n## Result\n\nDone.\n", "[ap:SOCKET] ⚖️ RESULT · Leg 6 · done") == "S3"


# ---------------------------------------------------------------------------------------------------------------
# CF-16 · S1 recognizes the established layouts of an accepted FINAL, and nothing less (§7.3 S1, rev 5)
# ---------------------------------------------------------------------------------------------------------------

UNIT = "[ap:UNITS1] 📁 Unit U17 · One ordered marks client"


def final_title(status="accepted", rev=1, unit="U17"):
    return f"[ap:FINAL1] ⚖️ CONSOLIDATION · {status} · FINAL · covers {unit} · rev {rev} · SYNTHESIZE"


def consolidator_dispatch(status="DRAFT"):
    """The Conductor's dispatch on top of a FINAL socket. Its consolidation_assignment says what the FINAL should
    become (DRAFT, or U17's planned `accepted`): an instruction, never an acceptance."""
    return ("```yaml\n"
            "dispatch:\n"
            "  role: CONSOLIDATOR\n"
            "  mode: CONSOLIDATE\n"
            "  target: {ap: 'this socket', version: 'rev 1 of this planned FINAL'}\n"
            "consolidation_assignment:\n"
            "  kind: FINAL\n"
            "  form: SYNTHESIZE\n"
            "  rev: 1\n"
            f"  status: {status}\n"
            "  covers:\n"
            "    scope: '[ap:UNITS1]'\n"
            "    rows: ['[ap:LEGS01]']\n"
            "```\n"
            "Fill this socket in place and never mark it accepted: the Conductor's acceptance DECISION follows.\n\n"
            "---\n\n")


# The established layout S1 reads today.
GATE_RECORD_LAYOUT = gate_record(artifact="Consolidation", kind="FINAL", status="accepted", rev=1,
                                 covers={"scope": "[ap:UNITS1]"},
                                 accepted={"by": "C", "decision": "[ap:ACCEPT]"})

# U32's layout ([ap:V737AK]): the account's record under `consolidation:`, beneath the preserved dispatch; its prose
# status line still says DRAFT.
CONSOLIDATION_LAYOUT = consolidator_dispatch() + (
    "For the human → [ap:HUMAN1]\n\n"
    "```yaml\n"
    "consolidation:\n"
    "  form: SYNTHESIZE\n"
    "  kind: FINAL\n"
    "  covers:\n"
    "    scope: '[ap:UNITS1]'\n"
    "    absorbs: []\n"
    "    rows: ['[ap:LEGS01]']\n"
    "  rev: 3\n"
    "  status: accepted\n"
    "  evidence: ['[ap:CERT01]']\n"
    "  accepted: {by: C, decision: '[ap:ACCEPT]', cites: '[ap:GOGO01]'}\n"
    "```\n\n"
    "# U32 · One Refine settings resolver · unit FINAL\n\n## 1 · Status\n\n"
    "- **kind FINAL · covers U32 [ap:UNITS1] · rev 3 · DRAFT.**\n")

# U16's layout ([ap:N162W2]): the record's fields bare in the account's Status fence, no `gate_record:` key and no
# artifact; a stale DRAFT line, with an escaped quote, still closes the note.
BARE_LAYOUT = consolidator_dispatch() + (
    "For the human → [ap:HUMAN1]\n\n"
    "# ⚖️ U16 · Server mark operations · unit FINAL · SYNTHESIZE\n\n"
    "## Status\n\n"
    "```yaml\n"
    "form: SYNTHESIZE\n"
    "kind: FINAL\n"
    "covers: {scope: '[ap:UNITS1] U16 · Server mark operations', absorbs: [], rows: ['[ap:LEGS01] Leg 1 RESULT']}\n"
    "rev: 2\n"
    "status: accepted\n"
    "accepted: {by: C, decision: '[ap:ACCEPT]', cites: '[ap:GOGO01]'}\n"
    "register: '[ap:REGIST]'\n"
    "```\n\n"
    "## 1 · What now exists\n\nThe account.\n\n"
    "*Status: **DRAFT** — awaiting the fidelity audit and the Conductor\\'s acceptance DECISION.*\n")


def stale_draft(rev, *, linked=True):
    """U17's layout ([ap:2KS75K]): one gate_record still at `status: DRAFT` under a title flipped to accepted; its
    `accepted:` names the acceptance DECISION, and the dispatch above planned `accepted`."""
    return consolidator_dispatch(status="accepted") + (
        "```yaml\n"
        "gate_record:\n"
        "  artifact: Consolidation\n"
        "  verdict: CONSOLIDATION\n"
        "  target: '[ap:FINAL1]'\n"
        "  kind: FINAL\n"
        "  form: SYNTHESIZE\n"
        f"  rev: {rev}\n"
        "  status: DRAFT\n"
        "  covers:\n"
        "    scope: '[ap:UNITS1]'\n"
        "    rows: ['[ap:LEGS01]']\n"
        + ("  accepted: {by: C, decision: '[ap:ACCEPT]', cites: '[ap:GOGO01]'}\n" if linked else "")
        + "```\n\nFor the human → [ap:HUMAN1]\n")


def acceptance(rev, *, verb="ACCEPT", word="accepted", unit="U17"):
    """The Conductor's DECISION beside the FINAL, in the shape of U17's [ap:3GSGA1]."""
    return page("accept", f"[ap:ACCEPT] ⚖️ DECISION · CONSOLIDATION {word} @rev {rev} · on [ap:FINAL1] · cites "
                          "[ap:GOGO01] · conductor 205 #prog-decision--expand", "unit",
                "For the human → [ap:HUMAN2]\n"
                "```yaml\n"
                "gate_record:\n"
                "  artifact: Decision\n"
                f"  target: '[ap:FINAL1] {unit} FINAL rev {rev}'\n"
                "  on: '[ap:GOGO01] fidelity GO'\n"
                "  authority: 'conductor L1'\n"
                f"  decision: '{verb} {unit} FINAL [ap:FINAL1] at rev {rev}, citing fidelity GO [ap:GOGO01].'\n"
                "  halt_flags: []\n"
                "```\n")


def unit_with(note, title, *extra):
    return [folder("unit", UNIT),
            page("leg", "[ap:LEGS01] ⚖️ RESULT · Leg 1 · done", "unit", "prompt\n\n## Result\ndone"),
            page("final", title, "unit", note), *extra]


@pytest.mark.parametrize("unit, note, rev", [
    pytest.param("U17", GATE_RECORD_LAYOUT, 1, id="gate_record-layout"),
    pytest.param("U32", CONSOLIDATION_LAYOUT, 3, id="U32-consolidation-layout"),
    pytest.param("U16", BARE_LAYOUT, 2, id="U16-bare-layout"),
    pytest.param("U17", stale_draft(1), 1, id="U17-stale-draft-with-its-matching-acceptance"),
])
def test_s1_takes_the_scope_of_an_accepted_final_in_each_established_layout(unit, note, rev):
    """The FINAL's scope is S1 when the FINAL is accepted in the gate_record, consolidation or bare layout, or when a
    stale DRAFT payload has its matching explicit acceptance DECISION at the same revision."""
    rows = unit_with(note, final_title(rev=rev, unit=unit), acceptance(rev, unit=unit))
    assert rules(rows).get("[ap:UNITS1]") == "S1"


@pytest.mark.parametrize("title, note, extra", [
    pytest.param(final_title(rev=1), stale_draft(1, linked=False), (), id="accepted-title-alone"),
    pytest.param(final_title(rev=1), stale_draft(1), (), id="names-an-acceptance-that-is-not-there"),
    pytest.param(final_title(rev=2), stale_draft(2), (acceptance(1),), id="acceptance-of-an-older-revision"),
    pytest.param(final_title(rev=1), stale_draft(1), (acceptance(1, verb="REVISE", word="REVISE"),),
                 id="a-revise-decision-is-no-acceptance"),
    pytest.param(final_title("DRAFT"), stale_draft(1, linked=False), (), id="an-unresolved-draft"),
    pytest.param(final_title("DISPATCHED"), consolidator_dispatch(status="accepted"), (),
                 id="only-the-dispatch-plans-accepted"),
    pytest.param(final_title("DRAFT", rev=2, unit="U16"), BARE_LAYOUT.replace("status: accepted", "status: DRAFT"),
                 (), id="bare-layout-still-draft"),
    pytest.param(final_title(), "Example:\n```yaml\nconsolidation:\n  kind: FINAL\n  status: accepted\n"
                                "  covers: {scope: '[ap:UNITS1]'}\n```\n", (), id="an-example-consolidation"),
    pytest.param(final_title(), "```markdown\nkind: FINAL\nstatus: accepted\ncovers: {scope: '[ap:UNITS1]'}\n```\n",
                 (), id="a-markdown-fenced-bare-record"),
    pytest.param(final_title(), "The FINAL was accepted; see the Conductor's DECISION.\n", (), id="prose-only"),
])
def test_s1_never_takes_acceptance_from_a_title_a_plan_an_older_revision_or_a_quoted_record(title, note, extra):
    """A DRAFT payload under an accepted title is accepted only by its matching explicit acceptance at the same
    revision; a plan, a quoted record, prose or the title alone never makes the scope S1."""
    assert "[ap:UNITS1]" not in rules(unit_with(note, title, *extra))


@pytest.mark.parametrize("status, accepted", [("DRAFT", False), ("PARTIAL", False), ("accepted", True)])
def test_s1_reads_the_acceptance_decisions_own_status_not_its_title(status, accepted):
    decision = acceptance(1)
    decision["note"] = decision["note"].replace("  artifact: Decision", f"  artifact: Decision\n  status: {status}")
    decision["name"] += " · on a leg that continues"
    got = rules(unit_with(stale_draft(1), final_title(), decision))
    assert (got.get("[ap:UNITS1]") == "S1") is accepted


# ---------------------------------------------------------------------------------------------------------------
# CF-13 and CF-19 · S4 takes typed decisions, verdicts and handoffs anywhere beneath the root (§7.3 S4, rev 5)
# ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("fields", [
    pytest.param({"artifact": "Decision"}, id="Decision"),
    pytest.param({"artifact": "Verdict", "verdict": "GO"}, id="Verdict"),
    pytest.param({"artifact": "Handoff"}, id="Handoff"),
])
def test_s4_takes_a_typed_record_filed_below_the_root(fields):
    """A typed decision, verdict or handoff filed in a folder, or a folder deeper, is S4 (rev 5: anywhere)."""
    rows = [folder(), page("record", "[ap:RECORD] record", "impl", gate_record(**fields)),
            folder("unit", "📁 Unit B", "impl"), page("deep", "[ap:DEEPRC] record", "unit", gate_record(**fields))]
    got = rules(rows)
    assert (got.get("[ap:RECORD]"), got.get("[ap:DEEPRC]")) == ("S4", "S4")


def test_s4_takes_the_closing_decision_filed_in_an_implementation_dock():
    """CF-13's lead, in the shape of DOKHV9's closing record [ap:QOKOVG]."""
    rows = [folder("dock", "📁 Implementation · Relay series", is_dock=True),
            page("decision", "[ap:CLOSE1] ⚖️ DECISION · P6 accepted · the build is complete #prog-decision--expand",
                 "dock", "For the human → [ap:HUMAN1]\n\n```yaml\ngate_record:\n  artifact: Decision\n"
                         "  target: \"[ap:RESLT1]\"\n  verdict: DECISION\n  decided_by: \"Conductor -002\"\n"
                         "  halt_flags: []\n```\n\n## Verification\n\nChecked.\n")]
    assert rules(rows).get("[ap:CLOSE1]") == "S4"


# Audits 1-2 on DOKHV9 ([ap:6FIP28], [ap:I10YI5]): a bare verdict block, no gate_record.
BARE_VERDICT = ("```yaml\nverdict: AMEND\ntarget: {ap: \"[ap:SPEC01]\", version: \"rev 1\"}\n"
                "stands_for: SPEC_AUDITOR\nconfidence: high\nhalt: \"—\"\n```\n")


def test_s4_closes_an_audit_dock_whatever_layout_records_its_one_verdict():
    """CF-13's cause: Audit 3's verdict sits in a gate_record and S4 closes its Dock; Audits 1-2's are bare
    `verdict: AMEND` and must close theirs the same way."""
    rows = [folder("audit1", "[ap:AUDIT1] 📁 Audit 1 · UnitSpec @rev 1 · fresh-eye", is_dock=True),
            page("v1", "[ap:VERDT1] ⚖️ AMEND · UnitSpec @rev 1 · FOUNDATION #prog-verdict--expand", "audit1",
                 BARE_VERDICT),
            folder("audit3", "[ap:AUDIT3] 📁 Audit 3 · UnitSpec @rev 3", is_dock=True),
            page("v3", "[ap:VERDT3] ⚖️ GO · UnitSpec @rev 3 #prog-verdict--expand", "audit3",
                 gate_record(artifact="Verdict", verdict="GO"))]
    got = rules(rows)
    assert (got.get("[ap:AUDIT3]"), got.get("[ap:AUDIT1]")) == ("S4", "S4")


def test_s4_takes_a_settled_bare_verdict_filed_below_the_root():
    """A unit's own audit Dock with one bare settled verdict: the Dock or its verdict is S4."""
    rows = [folder("unit", "📁 Unit B"), folder("audit", "[ap:AUDITN] 📁 Audit 1 · Unit B @rev 1", "unit", is_dock=True),
            page("verdict", "[ap:VERDTN] ⚖️ AMEND · Unit B @rev 1 #prog-verdict--expand", "audit", BARE_VERDICT)]
    got = rules(rows)
    assert "S4" in (got.get("[ap:AUDITN]"), got.get("[ap:VERDTN]"))


# Sample Swarm's root DECISIONs (CF-19): a `decision:` mapping in a yaml fence, beneath the For-the-human line.
DECISION_BLOCK = ("For the human → [ap:HUMAN1]\n\n```yaml\ndecision:\n  on: '[ap:RESLT1]'\n"
                  "  authority: 'Conductor -082, conductor L1'\n  adopt: 'StageConfiguration rev 27 as the live policy'\n"
                  "  next: 'none'\n```\n")


def test_s4_takes_the_decision_block_layout_at_the_root_and_below_it():
    rows = [page("rootdec", "[ap:ROOTDC] ⚖️ DECISION · adopt the policy · Conductor -082 #prog-decision--expand",
                 ROOT, DECISION_BLOCK),
            folder(), page("nesteddec", "[ap:NESTDC] ⚖️ DECISION · adopt the next policy #prog-decision--expand",
                           "impl", DECISION_BLOCK)]
    got = rules(rows)
    assert (got.get("[ap:ROOTDC]"), got.get("[ap:NESTDC]")) == ("S4", "S4")


def test_s4_takes_a_prose_decision_under_its_structured_title_at_the_root():
    """CF-19's other legacy shape: a root `⚖️ DECISION · …` whose note is plain prose, with no record block."""
    rows = [page("prose", "[ap:PROSED] ⚖️ DECISION · open Unit B on the pre-pass reading · conductor L1 "
                          "#prog-decision--expand", ROOT,
                 "For the human → [ap:HUMAN1]\n\nWe open Unit B on the pre-pass reading. Next: dispatch its first leg.\n")]
    assert rules(rows).get("[ap:PROSED]") == "S4"


@pytest.mark.parametrize("where", ["root", "filed"])
@pytest.mark.parametrize("note", [
    pytest.param("```markdown\ndecision:\n  on: '[ap:RESLT1]'\n```\n", id="markdown-fenced-decision"),
    pytest.param("Example:\n```yaml\ndecision:\n  on: '[ap:RESLT1]'\n```\n", id="example-decision"),
    pytest.param("> ```yaml\n> decision:\n>   on: '[ap:RESLT1]'\n> ```\n", id="blockquoted-decision"),
    pytest.param("Template:\ndecision:\n  on: '[ap:RESLT1]'\n", id="template-bare-decision"),
    pytest.param("```yaml\ndispatch:\n  role: DECIDER\n  decision: '[ap:RESLT1]'\n  verdict: GO\n```\n"
                 "Decide, then write your DECISION beneath.\n", id="a-dispatch-carrying-decision-and-verdict-keys"),
    pytest.param("Example:\n```yaml\ngate_record: {artifact: Decision}\n```\n", id="example-gate-record"),
    pytest.param("```markdown\ngate_record:\n  artifact: Decision\n```\n", id="markdown-fenced-gate-record"),
    pytest.param("> ```yaml\n> gate_record: {artifact: Decision}\n> ```\n", id="blockquoted-gate-record"),
    pytest.param("````markdown\n```yaml\ngate_record: {artifact: Decision}\n```\n````\n", id="nested-quoted-gate-record"),
])
def test_s4_never_counts_a_quoted_template_or_a_dispatch_as_a_record(note, where):
    rows = [folder(), page("socket", "[ap:SOCKET] ⚡ QUICK · DECIDER · a job", ROOT if where == "root" else "impl", note)]
    assert rules(rows) == {}


@pytest.mark.parametrize("note", [
    pytest.param("```markdown\nverdict: GO\n```\n", id="markdown-fenced"),
    pytest.param("Example:\n```yaml\nverdict: GO\n```\n", id="example"),
    pytest.param("> ```yaml\n> verdict: GO\n> ```\n", id="blockquoted"),
    pytest.param("Return your verdict in this shape:\n```yaml\nverdict: ‹GO | AMEND | NO-GO›\n```\n", id="unsettled"),
])
def test_an_audit_dock_whose_only_verdict_is_quoted_or_unsettled_stays_open(note):
    rows = [folder("audit", "[ap:AUDIT1] 📁 Audit 1 · UnitSpec @rev 1", is_dock=True),
            page("verdict", "[ap:VERDT1] ⚡ QUICK · AUDITOR · UnitSpec @rev 1", "audit", note)]
    assert rules(rows) == {}


@pytest.mark.parametrize("title", ["[ap:SOCKET] 📝 notes on the decision",
                                   "[ap:SOCKET] ⚡ QUICK · DECIDER · write the DECISION"])
def test_a_title_that_merely_mentions_a_decision_is_no_record(title):
    assert rules([page("p", title, ROOT, "Plain prose about the decision to come.\n")]) == {}


@pytest.mark.parametrize("title, note, expected", [
    pytest.param("[ap:LEGBYP] ⚖️ RESULT · Leg 2 · continues", "prompt\n\n## Result\n\n" + RESULT_RECORD + "round 1\n",
                 "S3", id="a-typed-result-in-a-leg-titled-continues"),
    pytest.param("[ap:LEGBYP] ⚖️ DISPATCHED · RESULT · QUICK · Leg 5", "prompt\n\n## Result\n\n" + RESULT_RECORD,
                 "S3", id="a-typed-result-in-a-leg-titled-dispatched"),
    pytest.param("[ap:LEGBYP] ⚖️ RESULT · Leg 3", "prompt\n\n## Result\n\n" + RESULT_RECORD + "\n## PARTIAL\n"
                                                  "round 2 running\n", None, id="a-typed-result-above-a-later-partial"),
    pytest.param("[ap:LEGBYP] ⚖️ CONSOLIDATION · DRAFT · FINAL · covers Unit S · rev 1",
                 gate_record(artifact="Consolidation", kind="FINAL", status="DRAFT", rev=1,
                             covers={"scope": "[ap:UNITS1]"}), None, id="a-draft-consolidation-final"),
])
def test_s4_below_the_root_never_bypasses_s3_or_s1(title, note, expected):
    """Nested S4 never substitutes for S3's actual ending or S1's acceptance; title words decide neither."""
    assert rules([folder(), page("leg", title, "impl", note)]).get("[ap:LEGBYP]") == expected


# ---------------------------------------------------------------------------------------------------------------
# CF-21 · everything at or beneath a live or unclear socket stays, in the sweep's gate (§7.3) ...
# ---------------------------------------------------------------------------------------------------------------

FINAL_UNIT01 = gate_record(artifact="Consolidation", kind="FINAL", status="accepted", covers={"scope": "[ap:UNIT01]"})


def overlap_program():
    """A worker's socket with its helper's work beneath it, an unrelated sibling, and a unit whose FINAL is accepted
    while one of its legs is still somebody's socket."""
    return [program_root(), folder(),
            page("worker", "[ap:WORKER] ⚡ QUICK · a worker's leg", "impl", "prompt only, still working"),
            page("helper", "[ap:HELPER] ⚡ HELPER · its legwork", "worker", "prompt\n\n## Result\ndone"),
            page("helpqa", "[ap:HELPQA] 💬 Q&A · the helper asks #prog-steer--expand", "helper", "**Question:** q"),
            page("workqa", "[ap:WORKQA] 💬 Q&A · the worker asks #prog-steer--expand", "worker", "**Question:** q"),
            folder("notes", "📁 the worker's notes", "worker"),
            page("deep", "[ap:DEEPRS] ⚡ a result two levels down", "notes", "prompt\n\n## Result\ndone"),
            page("sibling", "[ap:SIBLNG] ⚡ QUICK · an unrelated job", "impl", "prompt\n\n## Result\ndone"),
            folder("unit", "[ap:UNIT01] 📁 Unit A"),
            page("final", "[ap:FINAL1] ⚖️ CONSOLIDATION · accepted · FINAL", "unit", FINAL_UNIT01),
            page("leg", "[ap:INUNIT] ⚡ RESULT · Leg 2 of Unit A", "unit", "prompt\n\n## Result\nround 1")]


BENEATH = ("[ap:HELPER]", "[ap:HELPQA]", "[ap:WORKQA]", "[ap:DEEPRS]")


@pytest.mark.parametrize("why", ["turn running", "input unanswered", "background work pending", "unclear"])
def test_the_sweep_holds_every_match_at_or_beneath_a_live_or_unclear_socket_and_nothing_beside_it(monkeypatch, why):
    """Dan's whole-subtree rule (CF-21, [ap:OWA38Y] reading 2): the socket itself, an enclosing candidate and every
    descendant of the socket (a helper's Result, Q&As, deeper pages) stay; an unrelated sibling is not held by it."""
    data = run(monkeypatch, overlap_program(), work_days(3),
               sessions=live(("cc-worker", "[ap:WORKER]", why), ("cc-leg", "[ap:INUNIT]", why)))
    got = verdicts(data)
    beneath = {h: got.get(h, (None, None)) for h in BENEATH}
    assert all(rule is not None and gate is not None for rule, gate in beneath.values()), beneath
    assert got.get("[ap:UNIT01]") == ("S1", "live socket")     # an enclosing candidate
    assert got.get("[ap:INUNIT]") == ("S3", "live socket")     # the socket itself
    assert got.get("[ap:SIBLNG]") == ("S3", None)              # beside it: free
    assert free(data) == ["[ap:SIBLNG]"]


def test_apply_never_freezes_beneath_an_unclear_socket(monkeypatch):
    daemon = Daemon()
    run(monkeypatch, overlap_program(), work_days(3), apply=True, daemon=daemon,
        sessions=live(("cc-worker", "[ap:WORKER]", "unclear"), ("cc-leg", "[ap:INUNIT]", "unclear")))
    assert frozen_by(daemon) == [(["[ap:SIBLNG]"], "sweep_S3")]


def test_a_landed_sessions_socket_holds_nothing(monkeypatch):
    """§8.3: a session whose last turn landed with nothing pending is not live, however resumable."""
    data = run(monkeypatch, overlap_program(), work_days(3),
               sessions=live(("cc-worker", "[ap:WORKER]", None), ("cc-leg", "[ap:INUNIT]", None)))
    assert free(data) == ["[ap:DEEPRS]", "[ap:HELPER]", "[ap:SIBLNG]", "[ap:UNIT01]", "[ap:WORKQA]"]


def test_a_socket_that_resolves_nowhere_still_holds_every_match(monkeypatch):
    """The existing unresolved-socket hold stays (A-3): it holds the whole program's matches, siblings included."""
    data = run(monkeypatch, overlap_program(), work_days(3), sessions=live(("cc-lost", "[ap:GONE01]", "unclear")))
    assert data["matches"] and free(data) == []
    assert all("unclear" in m["gate"] for m in data["matches"]), verdicts(data)


# ---------------------------------------------------------------------------------------------------------------
# ... and in the cut's ripeness, at plan time and in the per-move recheck (§6.2(4), §6.3)
# ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("why", ["turn running", "input unanswered", "unclear"])
def test_the_cut_keeps_a_frozen_root_at_or_beneath_a_live_or_unclear_socket_and_moves_its_neighbour(why):
    """§6.2(4) rev 5: a candidate neither contains a live or unclear socket nor lies at or beneath one. A frozen
    helper Result beneath the worker's socket, one two levels down, an enclosing unit and a frozen socket all stay,
    each with its session named; an unrelated frozen sibling moves."""
    rows = [node(1, "[ap:WORKER] ⚡ QUICK · a worker's leg"),
            node(2, "⚡ HELPER · its result #frozen", parent=uid(1)), node(3, "child", parent=uid(2)),
            node(4, "📁 the worker's notes", parent=uid(1)), node(5, "⚡ two levels down #frozen", parent=uid(4)),
            node(6, "⚡ QUICK · an unrelated job #frozen"),
            node(7, "📁 Unit A #frozen"), node(8, "[ap:INUNIT] ⚡ a leg still live", parent=uid(7)),
            node(9, "[ap:SELFSK] ⚡ a socket frozen by mistake #frozen")]
    sessions = [{"node": uid(1), "id": "cc-worker", "socket": "[ap:WORKER]", "live": True, "why": why},
                {"node": uid(8), "id": "cc-leg", "socket": "[ap:INUNIT]", "live": True, "why": why},
                {"node": uid(9), "id": "cc-self", "socket": "[ap:SELFSK]", "live": True, "why": why}]
    plan = A.plan_cut(CUT_ROOT, rows, ripe_facts([uid(2), uid(5), uid(6), uid(7), uid(9)], live=sessions),
                      now=CUT_NOW)
    assert moved_ids(plan) == [uid(6)]
    kept = stays(plan)
    assert set(kept) == {uid(2), uid(5), uid(7), uid(9)}
    for root, session in ((uid(2), "cc-worker"), (uid(5), "cc-worker"), (uid(7), "cc-leg"), (uid(9), "cc-self")):
        assert any(session in reason for reason in kept[root]), (root, kept[root])


@pytest.mark.parametrize("reading", ["a socket resolving nowhere", "sessions unreadable"])
def test_the_cut_still_holds_the_whole_program_on_an_unresolved_or_unreadable_live_reading(reading):
    """The existing conservative holds stay (A-3): with them, nothing moves, an unrelated frozen job included."""
    rows = [node(1, "[ap:WORKER] ⚡ QUICK · a worker's leg"), node(2, "⚡ HELPER · its result #frozen", parent=uid(1)),
            node(6, "⚡ QUICK · an unrelated job #frozen")]
    facts_ = ripe_facts([uid(2), uid(6)], unresolved=[{"session": "cc-lost", "socket": "[ap:GONE01]",
                                                         "why": "resolves to no node (not found)"}]
                        if reading == "a socket resolving nowhere" else ())
    if reading == "sessions unreadable":
        facts_["live"] = {"readable": False, "sessions": [], "notes": ["the Claude host does not answer"]}
    plan = A.plan_cut(CUT_ROOT, rows, facts_, now=CUT_NOW)
    assert moved_ids(plan) == [] and plan["holds"] and set(stays(plan)) == {uid(2), uid(6)}


def test_the_cut_moves_a_frozen_root_beneath_a_pinned_page():
    """A pin holds a candidate that contains the pinned page; it is no claim that every descendant is pinned."""
    rows = [node(1, "📌 a long-lived page #pinned"), node(2, "⚡ a finished job filed beneath it #frozen", parent=uid(1))]
    assert moved_ids(A.plan_cut(CUT_ROOT, rows, ripe_facts([uid(2)]), now=CUT_NOW)) == [uid(2)]


class Ancestry(FreezeDaemon):
    """Unit N's verbs over an in-memory register (FreezeDaemon), with node.ancestors answering each node's whole
    chain from the inventory, as the daemon reads it before each move."""

    def __init__(self, rows, **kw):
        super().__init__(**kw)
        self.rows = {r["id"]: r for r in rows}

    async def call(self, family, verb, params=None):
        if verb != "ancestors":
            return await super().call(family, verb, params)
        self.calls.append((family, verb, params))
        chain, current = [], params["node_handle"]
        while current in self.rows:
            row = self.rows[current]
            chain.insert(0, {"id": row["id"], "name": row["name"], "parent_id": row.get("parent_id")})
            current = row.get("parent_id")
        return json.dumps({"success": True, "rows": [{"id": "vault", "name": "Workflowy"}, *chain]})


@pytest.mark.parametrize("why", ["input unanswered", "unclear"])
def test_the_per_move_recheck_keeps_a_root_beneath_a_socket_that_went_live_after_the_plan(why):
    """§6.3: before each move the cut asks again for §6.2's facts. A session that now writes the worker's socket keeps
    the frozen helper Result beneath it; the unrelated frozen job still moves."""
    rows = [inventory_row(r) for r in (CUT_ROOT, node(1, "[ap:WORKER] ⚡ QUICK · a worker's leg"),
                                       node(2, "⚡ HELPER · its result #frozen", parent=uid(1)),
                                       node(6, "⚡ QUICK · an unrelated job #frozen"))]
    plan = A.plan_cut(CUT_ROOT, rows, ripe_facts([uid(2), uid(6)]), now=CUT_NOW)
    planned = {e["row"]["id"]: e for e in plan["program"]}
    assert set(planned) == {uid(2), uid(6)}  # nobody wrote the socket at plan time
    roots = [{"root": i, "status": "frozen", "registered": True, "marked": True, "contested": False,
              "frozen_at": FROZEN_AT} for i in (uid(2), uid(6))]
    lines = [{"t": f"{d}T15:00:00Z", "verb": "node.edit", "kind": "edit", "outcome": "accepted", "target": uid(99),
              "ancestors": ["vault", CUT_ROOT_ID, uid(99)], "tags": []} for d in CUT_DAYS]
    wf = Ancestry(rows, roots=roots, lines=lines)
    root = {**inventory_row(CUT_ROOT), "_rows": rows}
    now_live = {"readable": True, "notes": [], "sessions": [
        {"id": "cc-worker", "socket": "[ap:WORKER]", "live": True, "why": why}]}
    with patch.object(F, "live_sessions", return_value=now_live), patch.object(A.time, "time", return_value=CUT_NOW):
        beneath = asyncio.run(A.read_move_evidence(wf, root, planned[uid(2)], plan))
        beside = asyncio.run(A.read_move_evidence(wf, root, planned[uid(6)], plan))
    assert beneath["eligible"] is False and any("cc-worker" in reason for reason in beneath["reasons"]), beneath
    assert beside["eligible"] is True, beside


# ---------------------------------------------------------------------------------------------------------------
# S5 · a page directly inside a Working-notes placement, untouched for five complete work days (§7.3 S5, rev 5)
# ---------------------------------------------------------------------------------------------------------------

# [ap:02TBTY]'s shape (CF-16's S3 half): the worker appended its heading after a literal `\n`, so S3 sees no
# `## Result`; S5 covers it either way.
ESCAPED = ("Call `context_status` as you go. End this socket with `## Result`: the covered window and cleanup. "
           "Reply `done` and this socket's handle.\\n## Result\n\nFor the human → [ap:HUMAN1]\n\n**Outcome:** done.\n")


def quiet_working_notes():
    """Quiet pages directly in two Working-notes placements, a recently touched folder, pages deeper down, and quiet
    pages in places that are no Working-notes placement."""
    return [program_root(), working_notes(),
            page("note", "[ap:NOTE05] 📝 a scratch page of notes", "wn", "Notes, and no report heading."),
            page("below", "[ap:DEEP02] 📝 an old page beneath it", "note"),
            page("report", "[ap:REPRT1] ⚡ QUICK · reading · the U17 numbers", "wn", "prompt\n\n## Report\n\nThe numbers."),
            page("ready", "[ap:READY1] ⚡ QUICK · READINESS · Unit U21", "wn",
                 "prompt\n\n## Readiness\n\nReady.\n\n## Dispositions\n\nNone."),
            page("escaped", "[ap:ESCAPE] ⚡ QUICK · TEST_ANALYST · done", "wn", ESCAPED),
            page("touched", "[ap:FOLDR1] 📁 a folder of notes", "wn", modified=F._epoch("2026-11-26T15:00:00Z")),
            page("deep", "[ap:DEEP01] 📝 an old page inside it", "touched"),
            working_notes("wnbare", "📁 Working notes", is_dock=False),
            page("bare", "[ap:BAREWN] 📝 a quiet page in the bare placement", "wnbare"),
            folder("doctrine", "📚 Doctrine pointers · synthetic"),
            page("pointer", "[ap:DOCTR1] 📝 a quiet pointer page in the other connective placement", "doctrine"),
            folder(), page("filed", "[ap:IMPL01] 📝 an old page in an ordinary folder", "impl"),
            folder("near", "📁 Working notes2"), page("nearpg", "[ap:NEAR01] 📝 an old page in a near miss", "near"),
            folder("unit", "📁 Unit A"), folder("unitwn", "📁 Working notes", "unit"),
            page("unitpg", "[ap:UNITWN] 📝 an old page in a unit's own notes", "unitwn")]


QUIET = ("[ap:BAREWN]", "[ap:NOTE05]", "[ap:READY1]", "[ap:REPRT1]")
NEVER_S5 = ("[ap:WNOTES]", "wnbare", "[ap:DEEP01]", "[ap:DEEP02]", "[ap:DOCTR1]", "[ap:IMPL01]", "[ap:NEAR01]",
            "[ap:UNITWN]")


def test_s5_takes_quiet_pages_directly_in_working_notes_after_five_complete_work_days(monkeypatch):
    """Five complete work days after a page's last write, a page directly inside a Working-notes placement freezes
    with basis S5, with no Result ending required. Never the container, a deeper page by S5 alone, a page in the
    Doctrine-pointers placement (the other connective placement), an ordinary folder, a near-miss title or a unit's
    own nested notes folder (a placement is a root child)."""
    data = run(monkeypatch, quiet_working_notes(), work_days(5))
    got = verdicts(data)
    assert {h: got.get(h) for h in QUIET} == dict.fromkeys(QUIET, ("S5", None))
    escaped_rule, escaped_gate = got.get("[ap:ESCAPE]", (None, "not matched"))
    assert escaped_rule in ("S3", "S5") and escaped_gate is None
    touched_rule, touched_gate = got.get("[ap:FOLDR1]", (None, None))
    assert touched_rule == "S5" and touched_gate is not None   # written since: its own five days restart
    assert [h for h in NEVER_S5 if h in got] == []
    assert free(data) == sorted([*QUIET, "[ap:ESCAPE]"])


def test_s5_waits_for_the_fifth_complete_work_day(monkeypatch):
    """Four complete work days are not five: each page is listed as S5 and held."""
    data = run(monkeypatch, quiet_working_notes(), work_days(4))
    got = verdicts(data)
    listed = {h: got.get(h, (None, None)) for h in QUIET}
    assert all(rule == "S5" and gate is not None for rule, gate in listed.values()), listed
    assert not set(QUIET) & set(free(data))


def test_s5_counts_work_days_never_idle_calendar_days(monkeypatch):
    """A-8, Dan's vacation: four weeks untouched with four work days is still waiting; the fifth work day ends it."""
    rows = [program_root(), working_notes(),
            page("idle", "[ap:IDLE01] 📝 untouched for four weeks", "wn", modified=F._epoch("2026-11-02T15:00:00Z"))]
    four = ["2026-11-03", "2026-11-10", "2026-11-17", "2026-11-24"]
    rule, gate = verdicts(run(monkeypatch, rows, four)).get("[ap:IDLE01]", (None, None))
    assert rule == "S5" and gate is not None
    assert verdicts(run(monkeypatch, rows, [*four, "2026-11-25"])).get("[ap:IDLE01]") == ("S5", None)


def test_s5_measures_untouched_over_the_whole_page(monkeypatch):
    """A write anywhere inside the page restarts its five days, as every rule's last write does."""
    rows = [program_root(), working_notes(), page("page", "[ap:TOUCHD] 📝 a page", "wn"),
            page("child", "a child edited later", "page", modified=F._epoch("2026-11-24T15:00:00Z"))]
    rule, gate = verdicts(run(monkeypatch, rows, work_days(5))).get("[ap:TOUCHD]", (None, None))
    assert rule == "S5" and gate is not None


@pytest.mark.parametrize("title, note, expected", [
    pytest.param("[ap:TITLED] ⚖️ RESULT · Leg 1 · continues", "prompt\n\n## Result\nround 1", "S3", id="continues"),
    pytest.param("[ap:TITLED] ⚖️ DISPATCHED · RESULT · QUICK · Leg 5", "prompt\n\n## Result\ndone", "S3", id="DISPATCHED"),
    pytest.param("[ap:TITLED] ⚖️ RESULT · Leg 3 · RUNNING", "prompt only", "S5", id="RUNNING"),
    pytest.param("[ap:TITLED] ⚖️ RESULT · Leg 4 · PARTIAL", "prompt\n\n## PARTIAL\nstopped", "S5", id="PARTIAL"),
    pytest.param("[ap:TITLED] ⚖️ RESULT · Leg 14 · HELD", "prompt\n\n## PARTIAL\nheld", "S5", id="HELD"),
])
def test_s5_remains_independent_while_finished_pages_are_s3_whatever_their_title(monkeypatch, title, note, expected):
    """A real Result uses S3's window; other pages directly in Working notes still use S5's five days."""
    rows = [program_root(), working_notes(), page("titled", title, "wn", note)]
    three = run(monkeypatch, rows, work_days(3))
    rule, gate = verdicts(three).get("[ap:TITLED]", (None, None))
    assert rule == expected
    assert (gate is None and "[ap:TITLED]" in free(three)) is (expected == "S3")
    assert verdicts(run(monkeypatch, rows, work_days(5))).get("[ap:TITLED]") == (expected, None)


def test_s5_keeps_every_ordinary_gate(monkeypatch):
    """Pins, control records and live or unclear sockets hold an S5 page exactly as they hold every rule's match."""
    rows = [program_root(), working_notes(),
            page("ok", "[ap:OKPAGE] 📝 a quiet page", "wn"),
            page("pin", "[ap:PINNED] 📝 a hot list #pinned", "wn"),
            page("haspin", "[ap:HASPIN] 📝 a page holding a pinned one", "wn"),
            page("pinkid", "[ap:PINKID] 📝 the pinned one #pinned", "haspin"),
            page("brief", "[ap:BRIEF1] 📄 Standing Brief · the program", "wn"),
            page("sock", "[ap:LIVEPG] ⚡ QUICK · a live worker's socket", "wn"),
            page("hassock", "[ap:HASLIV] 📝 a page holding a helper's socket", "wn"),
            page("helper", "[ap:HELPER] ⚡ HELPER · unclear", "hassock"),
            page("frozen", "[ap:FROZE1] 📝 already frozen #frozen", "wn")]
    data = run(monkeypatch, rows, work_days(5),
               sessions=live(("cc-worker", "[ap:LIVEPG]", "turn running"), ("cc-helper", "[ap:HELPER]", "unclear")))
    got = verdicts(data)
    assert got.get("[ap:OKPAGE]") == ("S5", None)
    assert {h: got.get(h) for h in ("[ap:PINNED]", "[ap:HASPIN]", "[ap:BRIEF1]", "[ap:LIVEPG]", "[ap:HASLIV]")} == {
        "[ap:PINNED]": ("S5", "pin"), "[ap:HASPIN]": ("S5", "pin"), "[ap:BRIEF1]": ("S5", "control record"),
        "[ap:LIVEPG]": ("S5", "live socket"), "[ap:HASLIV]": ("S5", "live socket")}
    assert free(data) == ["[ap:OKPAGE]"]


@pytest.mark.parametrize("hold", ["sessions unreadable", "a socket resolving nowhere", "facts unreadable",
                                  "no work day"])
def test_s5_unreadable_or_missing_facts_hold(monkeypatch, hold):
    """A-3: an unread host, an unresolved socket, an unreadable register or journal, or no work day keeps the page."""
    rows = [program_root(), working_notes(), page("ok", "[ap:OKPAGE] 📝 a quiet page", "wn")]
    sessions, fact, days = NOBODY, None, work_days(5)
    if hold == "sessions unreadable":
        sessions = {"readable": False, "notes": ["the Claude host does not answer"], "sessions": []}
    elif hold == "a socket resolving nowhere":
        sessions = live(("cc-lost", "[ap:GONE01]", "unclear"))
    elif hold == "facts unreadable":
        fact = facts(days, readable=False, problems=["journal unavailable: the daemon has no archive folder"])
    else:
        days = []
    data = run(monkeypatch, rows, days, sessions=sessions, fact=fact)
    rule, gate = verdicts(data).get("[ap:OKPAGE]", (None, None))
    assert rule == "S5" and gate is not None and free(data) == []


def test_s5_apply_freezes_only_the_quiet_pages_directly_inside(monkeypatch):
    daemon = Daemon()
    run(monkeypatch, quiet_working_notes(), work_days(5), apply=True, daemon=daemon)
    sent = {handle: basis for handles, basis in frozen_by(daemon) for handle in handles}
    assert {h: sent.get(h) for h in QUIET} == dict.fromkeys(QUIET, "sweep_S5")
    assert sent.get("[ap:ESCAPE]") in ("sweep_S3", "sweep_S5")
    assert not set(sent) & {*NEVER_S5, "[ap:FOLDR1]"}


# ---------------------------------------------------------------------------------------------------------------
# Pins, and independence from historic backfill
# ---------------------------------------------------------------------------------------------------------------

def test_a_pin_holds_what_contains_it_never_what_lies_beneath_it_or_elsewhere(monkeypatch):
    """§4.1 and §7.3 rev 5: a pin holds a candidate containing the pinned page; it is no program-wide gate and no
    claim that every descendant of the pinned page is pinned."""
    rows = [program_root(), folder(),
            page("pinpar", "[ap:PINPAR] 📌 a long-lived page #pinned", "impl", "prompt\n\n## Result\ndone"),
            page("under", "[ap:UNDERP] ⚡ QUICK · a job filed beneath it", "pinpar", "prompt\n\n## Result\ndone"),
            folder("unit", "[ap:UNIT01] 📁 Unit A"),
            page("final", "[ap:FINAL1] ⚖️ CONSOLIDATION · accepted · FINAL", "unit", FINAL_UNIT01),
            page("kept", "[ap:KEEPIT] 📝 a page the program will write again #pinned", "unit"),
            page("other", "[ap:OTHER1] ⚡ QUICK · an unrelated job", "impl", "prompt\n\n## Result\ndone")]
    data = run(monkeypatch, rows, work_days(3))
    got = verdicts(data)
    assert {h: got.get(h) for h in ("[ap:PINPAR]", "[ap:UNIT01]", "[ap:UNDERP]", "[ap:OTHER1]")} == {
        "[ap:PINPAR]": ("S3", "pin"), "[ap:UNIT01]": ("S1", "pin"),
        "[ap:UNDERP]": ("S3", None), "[ap:OTHER1]": ("S3", None)}
    assert free(data) == ["[ap:OTHER1]", "[ap:UNDERP]"]


def test_neither_the_sweep_nor_the_cut_needs_historic_backfill_state(monkeypatch):
    """Unit S's coupling stop ([ap:OWA38Y] reading 6; rev 5 §7.3, §11.7): the gate and ripeness read the inventory,
    freeze facts, pins and live sockets, never B1's certification, its unit pin or how much of a historic program is
    frozen. With nothing frozen or registered, a finished page is swept as usual and a pinned historic unit holds only
    itself; the cut has no candidate and no hold."""
    rows = [program_root(), folder(),
            page("job", "[ap:JOB001] ⚡ QUICK · a finished job", "impl", "prompt\n\n## Result\ndone"),
            folder("b1", "[ap:B1UNIT] 📁 Unit B1 · historic backfill #pinned"),
            page("b1leg", "[ap:B1LEG9] ⚖️ RESULT · B1 Leg 9 · continues", "b1", "prompt\n\n## Result\nround 1")]
    assert free(run(monkeypatch, rows, work_days(3))) == ["[ap:B1LEG9]", "[ap:JOB001]"]
    plan = A.plan_cut(CUT_ROOT, [node(1, "⚡ a finished job"), node(2, "📁 Unit B1 #pinned")], ripe_facts([]),
                      now=CUT_NOW)
    assert (plan["candidates"], plan["holds"], moved_ids(plan)) == ([], [], [])
