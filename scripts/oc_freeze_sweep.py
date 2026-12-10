#!/usr/bin/env python3
"""The sweep (MasterSpec [ap:NMAS6N] §7.3, rev 5): freeze what a program's own records already show as finished.

    oc.sh freeze_sweep "[ap:PROG]"            dry run: summary counts, actionable candidates (top 25; --all for
                                              every match), blocking holds (pin, live socket, facts unreadable),
                                              and live sessions (§8.3)
    oc.sh freeze_sweep "[ap:PROG]" --all      list every matched page, including already frozen and window holds
    oc.sh freeze_sweep "[ap:PROG]" --apply    freeze the matches no gate holds (basis sweep_S1 … sweep_S5)
    oc.sh freeze_sweep … --json               the same as one JSON object

The rules are a closed list; each freeze carries its rule as basis, so a rule that misfires shows as contested freezes.
S1 an accepted FINAL's scope (its gate_record, `consolidation:` or bare layout; a payload still saying DRAFT only with
its matching explicit acceptance at the same revision). S2 records in the prog-steer and prog-closed families, finished
Navigator accounts and Conductor Reports, one work day old. S3 a page whose newest real Result, PARTIAL or Continuation
heading is a Result, read outside fenced examples, untouched for W work days, whatever its title. S4 a completed
decision, settled verdict or completed handoff anywhere beneath the root (typed, a bare verdict, a `decision:` block,
a `⚖️ DECISION · …` title; never a typed Result or Consolidation, which S3 and S1 decide, nor a record whose own
status says DRAFT or PARTIAL or whose own verdict is unsettled), untouched for W work days.
S5 a page directly inside a Working-notes placement, untouched for five complete work days. The sweep never freezes a
control record, a pinned page, anything at, above or beneath a live or unclear session's socket, or anything in a
program with no work day since the page's last write. It is the one place that reads headings and gate records, and
it can only freeze (A-5). It never moves, exports or deletes anything.
Read a record's own typed block or facts first, a title only when it has none; that legacy fallback never grows.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
import json
import re
import sys

import oc_freeze
from oc_archive_inventory import HandleIndex, decode_record, handle_tokens, title
from oc_common import cap_line, cap_list
from oc_landing import read_landing, scan_note as _scan

DEFAULT_SWEEP_SHOW = 25

STEER_KINDS = ("exchange_record", "declared_closed", "navigator_account", "conductor_report")
# S4's records, anywhere beneath the root (rev 5, CF-13 and CF-19), and the settled root audit Dock.
RECORD_KINDS = ("typed_gate_record", "settled_verdict", "decision_block", "decision_title")
S4_KINDS = (*RECORD_KINDS, "closed_audit_dock")
RECORD_ARTIFACTS = ("Decision", "Verdict", "Handoff")
SETTLED_VERDICTS = ("GO", "AMEND", "NO-GO", "REVISE", "UPHOLD")
UNFINISHED_STATUSES = ("DRAFT", "PARTIAL")  # a record's own publication state, said outright (any case)
PLACEHOLDER_RE = re.compile(r"^(?:‹[^›]*›|<[^>]*>)$")  # unfilled template value in a gate record's own decision field
S5_WORK_DAYS = 5  # rev 5 S5 (Idea A, [ap:B3D8BB]): five complete work days of the program, a constant of the rule
# Write-once records closed by their own tag family at their own record time, at any depth (C-6 §6.5 kind 4 and its
# proposed siblings). The readers below moved here from the cut (MasterSpec §7.3: the sweep is the one place that
# reads headings and gate records); the cut reads none of them (A-2).
TAG_CLOSURES = (("prog-steer", "exchange_record"), ("prog-closed", "declared_closed"))
NAVIGATOR_STEER_RE = re.compile(r"^Steer:\s*(?:no|review_audit|ask_human)\b", re.I)
LABEL_RE = re.compile(r"(?:#+\s*)?(?:for\s+)?(?:example|template|sample|schema)\b", re.I)
DECISION_TITLE = re.compile(r"\W*DECISION\s*·")  # CF-19's structured title: `⚖️ DECISION · …`
ACCEPT_RE = re.compile(r"\s*ACCEPT(?:ED|S)?\b", re.I)
REVISION_RE = re.compile(r"\brev\.?\s*(\d+)\b", re.I)


def handles(value):
    """Normalize only handle-valued fields; ordinary prose is not a handle list."""
    return handle_tokens(value)


# ---------------------------------------------------------------------------------------------------------------
# CF-12: the note's fenced examples, read line by line
# ---------------------------------------------------------------------------------------------------------------


def strip_fences(note):
    """The note's prose (CF-12), using the shared fence scan; line ends read as LF."""
    lines, _blocks, hidden = _scan(str(note or ""))
    return "\n".join(line for i, line in enumerate(lines) if i not in hidden)


def final_heading(note):
    """The sweep's legacy labels, adapted from the one landing reader without a local grammar."""
    marker = read_landing(note)
    return marker.state if marker.state != "none" else ("continuation" if marker.line is not None else None)


def completed_result(note):
    """S3's ending (CF-12): the page's last real Result, PARTIAL or Continuation heading, outside fenced and inline-labelled
    examples, is a Result. A prose mention of backticks or tildes opens no fence, so it never hides the real report;
    a template's heading inside a fence, a blockquote or a code span is never one; a later PARTIAL or Continuation wins."""
    return final_heading(note) == "result"


def record_time(row):
    return row.get("modified_at") if row.get("modified_at") is not None else row.get("created_at")


def _labelled(lines, index, hidden=frozenset()):
    """Whether the nearest earlier non-blank line (fenced lines skipped when `hidden` names them) labels what follows
    as an example, a template, a sample or a schema."""
    for j in range(index - 1, -1, -1):
        if j not in hidden and lines[j].strip():
            return bool(LABEL_RE.match(lines[j].strip()))
    return False


def record_fences(note):
    """The note's genuine YAML fences → [(body, labelled)]: opened at a line start, closed, info '', 'yaml' or 'yml'.
    An inline-opened example, a quoted (`>`) fence, an unclosed fence, a Markdown fence and a fence inside another
    fence are never records."""
    lines, blocks, _hidden = _scan(note)
    return [("\n".join(lines[first + 1:last]), _labelled(lines, first))
            for first, last, info, inline, closed in blocks
            if closed and not inline and info.lower() in ("", "yaml", "yml")]


def own_record(note, key):
    """A node's own `key:` record (CF-12): a genuine YAML fence (also indented, also four backticks) holding `key` at
    its top level, unless an example, template, sample or schema label introduces it; else a bare `key:` block in
    the prose. Quoted, Markdown-fenced, inline-labelled or nested examples never count, and blockquote prefixes never
    promote a quoted key into authority."""
    if not isinstance(note, str) or key not in note:
        return None
    key_line = re.compile(rf"^\s*{re.escape(key)}\s*:", re.M)
    found = False
    for body, labelled in record_fences(note):
        if not key_line.search(body):
            continue
        found = True
        if labelled:
            continue
        record = decode_record("```yaml\n" + body + "\n```", key)
        if record is not None:
            return record
    if found:
        return None
    lines, _blocks, hidden = _scan(note)
    bare_key = re.compile(rf"{re.escape(key)}\s*:\s*")
    for k, line in enumerate(lines):
        if k in hidden or not bare_key.fullmatch(line):
            continue
        end = k + 1
        while end < len(lines) and end not in hidden and lines[end][:1] in (" ", "\t"):
            end += 1
        if end == k + 1:
            continue
        if _labelled(lines, k, hidden):
            return None
        return decode_record("```yaml\n" + "\n".join(lines[k:end]) + "\n```", key)
    return None


def fenced_mappings(note, key):
    """The top-level mappings of the note's genuine, unlabelled YAML fences that hold `key` at their top level."""
    import yaml
    if not isinstance(note, str) or key not in note:
        return []
    top, out = re.compile(rf"^{re.escape(key)}\s*:", re.M), []
    for body, labelled in record_fences(note):
        if labelled or not top.search(body):
            continue
        try:
            value = yaml.safe_load(body)
        except yaml.YAMLError:
            continue
        if isinstance(value, dict) and key in value:
            out.append(value)
    return out


def bare_verdict(note):
    """A settled verdict recorded bare (CF-13): a genuine YAML fence whose top-level `verdict:` is GO, AMEND, NO-GO,
    REVISE or UPHOLD. A quoted, labelled or placeholder verdict, or one nested in a dispatch, is not."""
    for mapping in fenced_mappings(note, "verdict"):
        value = mapping.get("verdict")
        if isinstance(value, str) and value.strip() in SETTLED_VERDICTS:
            return value.strip()
    return None


def unfinished_record(gate):
    """A node's own gate record that says outright it is not finished (revision [ap:Z02BI6]): its own `status:` is
    DRAFT or PARTIAL, or, for a typed Verdict, its own `verdict:` is present and not settled (PENDING, a placeholder),
    or, for a typed Decision, its own `decision:` is an unfilled angle-bracket template placeholder (`‹…›` / `<…>`).
    A record that omits those fields is a legacy completed record; a decision's settled outcome, a stage or any other
    payload field is never read as its state."""
    if not isinstance(gate, dict):
        return False
    status = gate.get("status")
    if isinstance(status, str) and status.strip().upper() in UNFINISHED_STATUSES:
        return True
    if gate.get("artifact") == "Decision":
        decision = gate.get("decision")
        if isinstance(decision, str) and PLACEHOLDER_RE.fullmatch(decision.strip()):
            return True
    verdict = gate.get("verdict")
    return gate.get("artifact") == "Verdict" and "verdict" in gate and not (
        isinstance(verdict, str) and verdict.strip() in SETTLED_VERDICTS)


def verdict_of(row, gate):
    """The settled verdict a node records: its gate record's `verdict:`, else a bare one; None when unsettled, or
    when its own record says it is unfinished (unfinished_record)."""
    if unfinished_record(gate):
        return None
    value = (gate or {}).get("verdict")
    if isinstance(value, str) and value in SETTLED_VERDICTS:
        return value
    return None if gate and gate.get("verdict") is not None else bare_verdict(row.get("note"))


def navigator_finished(note):
    """The Navigator manual's finished socket: a `For the human →` pointer, its `Steer:` line last."""
    lines = [line.strip() for line in strip_fences(note).splitlines() if line.strip()]
    return bool(lines and NAVIGATOR_STEER_RE.match(lines[-1]) and
                any(line.startswith("For the human →") for line in lines))


# ---------------------------------------------------------------------------------------------------------------
# S1's FINAL layouts and S4's record shapes
# ---------------------------------------------------------------------------------------------------------------


def final_record(note, gate):
    """The FINAL a node's own record states (CF-16): its gate_record (artifact Consolidation, kind FINAL), a genuine
    `consolidation:` record, or the bare fields of a genuine YAML fence (kind FINAL with its covers). Never a
    dispatch's consolidation_assignment, a quoted or labelled record, prose or a title."""
    if (gate or {}).get("artifact") == "Consolidation" and gate.get("kind") == "FINAL":
        return gate
    record = own_record(note, "consolidation")
    if isinstance(record, dict) and record.get("kind") == "FINAL":
        return record
    return next((m for m in fenced_mappings(note, "kind")
                 if m.get("kind") == "FINAL" and isinstance(m.get("covers"), dict)), None)


def matching_acceptance(row, record, index, gates):
    """CF-16: the explicit acceptance of a FINAL whose payload still says DRAFT → the DECISION's row, else None. The
    payload's `accepted.decision` must link a typed Decision whose own record is not unfinished, whose decision opens with
    ACCEPT and which names this FINAL and the payload's own revision. A title, a dispatch's plan, a quoted record, an
    older revision or a REVISE is no acceptance."""
    accepted, revision = record.get("accepted"), record.get("rev")
    if not isinstance(accepted, dict) or isinstance(revision, bool) or not str(revision).strip().isdigit():
        return None
    names = {str(row.get("ap_id") or "").lower()} - {""}
    if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f-]+", str(row["id"]), re.I):
        names |= {str(row["id"]).lower(), str(row["id"])[:8].lower()}
    for token in handles(accepted.get("decision")):
        decision = index.resolve(token)
        gate = gates.get(decision["id"]) if decision else None
        if not gate or gate.get("artifact") != "Decision" or unfinished_record(gate):
            continue
        said = " ".join(str(gate.get(field) or "") for field in ("decision", "target"))
        if (ACCEPT_RE.match(str(gate.get("decision") or "")) and any(name in said.lower() for name in names)
                and int(revision) in {int(r) for r in REVISION_RE.findall(said)}):
            return decision
    return None


def s4_record(row, gate):
    """S4's shapes (CF-13, CF-19; DECISION [ap:TZBKKU]) → kind, or None: a typed Decision, Verdict or Handoff, a
    settled bare verdict, a `decision:` block, or a structured `⚖️ DECISION · …` title over prose. A typed Result or
    Consolidation is never S4 (S3 and S1 decide them); neither is a page whose last real heading is a PARTIAL or
    Continuation, a quoted, fenced or labelled template, or a record whose own status says DRAFT or PARTIAL
    or whose own verdict is unsettled (unfinished_record): no title or prose fallback makes that record complete."""
    note = row.get("note")
    if final_heading(note) in ("partial", "continuation") or unfinished_record(gate):
        return None
    artifact = (gate or {}).get("artifact")
    if artifact in RECORD_ARTIFACTS:
        return "typed_gate_record"
    if artifact:
        return None
    if bare_verdict(note):
        return "settled_verdict"
    if own_record(note, "decision") is not None:
        return "decision_block"
    if DECISION_TITLE.match(title(row)):
        return "decision_title"
    return None


# @beacon[
#   id=oc-freeze-sweep@close_evidence,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The sweep's reader of finished records (the cut reads none of it, A-2): accepted FINALs in the gate_record, consolidation and bare layouts (a DRAFT payload only with its matching explicit acceptance at the same revision) close their scope; newest real Result/PARTIAL/Continuation headings decide S3, never title status words; root audit Docks with one settled verdict child; completed decisions, settled verdicts and handoffs anywhere (never a typed Result or Consolidation, an unfinished own record or a newest PARTIAL/Continuation, never inside a closure that already covers them); root report and seal blocks; then write-once records at any depth (prog-steer/prog-closed, finished Navigator sockets). Rules S1-S5 (matches) read it.,
# ]
def close_evidence(rows, index, members, root_id=None, warnings=None):
    """Record-role evidence, never node-title or written-date proof (the one title shape is CF-19's DECISION).

    S1: a node whose own record is an accepted FINAL closes the scope it covers, with its acceptance lineage. S3: a
    page whose last real heading is a Result. Root audit Docks close from one settled verdict child (a gate record's
    or a bare one), and that rule alone decides the verdicts directly inside them. S4 at any depth: a completed
    decision, settled verdict or handoff (s4_record), unless an accepted FINAL's scope or a closed audit Dock above it
    already covers it. Then, at any depth, records written once: a node whose own tags carry the `prog-steer` family
    (exchange_record, C-6 §6.5 kind 4) or the `prog-closed` family (declared_closed), and a `prog-navigator` socket
    whose note ends with its role's `Steer:` line beside its `For the human →` pointer (the Navigator manual's
    finished shape). Their lineage is their own subtree and close_at its latest record time; with no record time there
    is no closure (record_time_missing).
    """
    gates = {r["id"]: own_record(r.get("note"), "gate_record") for r in rows}
    by_id = {r["id"]: r for r in rows}
    finals, final_scopes, closures = {}, {}, {}
    for row in rows:
        record = final_record(row.get("note"), gates[row["id"]])
        if record is None or (record.get("status") != "accepted"
                              and matching_acceptance(row, record, index, gates) is None):
            continue
        covers = record.get("covers")
        scope_value = covers.get("scope") if isinstance(covers, dict) else None
        tokens = handles(scope_value if scope_value is not None else record.get("scope"))
        scope = index.resolve(tokens[0]) if tokens else None
        if scope:
            finals[row["id"]] = record
            final_scopes.setdefault(scope["id"], []).append(row["id"])

    def lineage(terminal):
        selected = {terminal}
        record = finals.get(terminal) or {}
        accepted, covers = record.get("accepted"), record.get("covers")
        links = [accepted.get("decision") if isinstance(accepted, dict) else None,
                 covers.get("rows") if isinstance(covers, dict) else None, record.get("sources"), record.get("evidence")]
        def linked_handles(value):
            if isinstance(value, dict):
                return [h for v in value.values() for h in linked_handles(v)]
            if isinstance(value, list):
                return [h for v in value for h in linked_handles(v)]
            return handles(value)
        for field in links:
            for token in linked_handles(field):
                linked = index.resolve(token)
                if linked and (gates.get(linked["id"]) or {}).get("artifact") == "Decision":
                    selected.add(linked["id"])
        return set().union(*(members.get(i, {i}) for i in selected))

    def evidence(terminal, kind):
        ids = lineage(terminal) if kind == "accepted_final" else members[terminal]
        times = [record_time(index.rows[i]) for i in ids if i in index.rows and record_time(index.rows[i]) is not None]
        return {"terminal": terminal, "kind": kind, "lineage": sorted(ids), "close_at": max(times) if times else None}

    for scope, terminals in final_scopes.items():
        candidates = [evidence(i, "accepted_final") for i in terminals]
        closures[scope] = max(candidates, key=lambda c: (c["close_at"] if c["close_at"] is not None else -1, c["terminal"]))
    for row in rows:
        if row["id"] not in closures and completed_result(row.get("note")):
            closures[row["id"]] = evidence(row["id"], "completed_result")
    root_docks = set()
    for row in rows:  # root audit Docks: one settled verdict child closes the Dock (rule of the root, as before)
        identifier = row["id"]
        if root_id is None or row.get("parent_id") != root_id or not row.get("is_dock"):
            continue
        root_docks.add(identifier)
        if identifier in closures or root_id in final_scopes:  # root children are already FINAL-covered
            continue
        verdicts = [r for r in rows if r.get("parent_id") == identifier and verdict_of(r, gates[r["id"]])]
        if len(verdicts) == 1:
            terminal = verdicts[0]["id"]
            ids = members[terminal]
            times = [record_time(index.rows[i]) for i in ids if record_time(index.rows[i]) is not None]
            closures[identifier] = {"terminal":terminal,"kind":"closed_audit_dock","lineage":sorted(ids),"close_at":max(times) if times else None}
    covering = set(final_scopes) | {i for i, c in closures.items() if c["kind"] == "closed_audit_dock"}

    def covered(row):
        """Already frozen whole with an accepted FINAL's scope or a closed audit Dock above it."""
        if root_id is not None and root_id in final_scopes:
            return True
        current, seen = row.get("parent_id"), set()
        while current in by_id and current not in seen:
            if current in covering:
                return True
            seen.add(current)
            current = by_id[current].get("parent_id")
        return False

    for row in rows:  # S4 anywhere beneath the root (rev 5): completed decisions, settled verdicts, handoffs
        identifier = row["id"]
        if identifier in closures or identifier == root_id or (root_id is not None and row.get("parent_id") == root_id
                                                               and row.get("is_dock")):
            continue
        gate = gates[identifier]
        if row.get("parent_id") in root_docks and ((gate or {}).get("artifact") == "Verdict" or verdict_of(row, gate)):
            continue  # a verdict directly inside a root Dock: the audit-Dock rule decides it
        kind = s4_record(row, gate)
        if kind and not covered(row):
            closures[identifier] = evidence(identifier, kind)
    for row in rows:  # the root's own report and seal blocks, as before
        identifier = row["id"]
        if root_id is None or row.get("parent_id") != root_id or identifier in closures or row.get("is_dock"):
            continue
        if root_id in final_scopes:  # root children are already FINAL-covered
            continue
        kind = next((key for key in ("conductor_report", "program_seal") if own_record(row.get("note"), key) is not None),
                    None)
        if kind:
            closures[identifier] = evidence(identifier, kind)
    for row in rows:
        identifier = row["id"]
        if identifier in closures:
            continue
        families = {str(t).lstrip("#").split("--")[0] for t in row.get("tags") or ()}
        kind = next((k for family, k in TAG_CLOSURES if family in families), None)
        if kind is None and "prog-navigator" in families and navigator_finished(row.get("note")):
            kind = "navigator_account"
        if kind is None:
            continue
        closure = evidence(identifier, kind)
        if closure["close_at"] is None:
            if warnings is not None:
                warnings.append(f"record_time_missing: {identifier} ({kind}): no closure")
            continue
        closures[identifier] = closure
    return closures, final_scopes


def _subtrees(rows):
    children = defaultdict(list)
    for row in rows:
        children[row.get("parent_id")].append(row["id"])
    members = {}
    for row in rows:
        seen, stack = set(), [row["id"]]
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(children.get(current, ()))
        members[row["id"]] = seen
    return members


def handle_of(row):
    return row.get("ap_id") or row["id"]


# @beacon[
#   id=oc-freeze-sweep@matches,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Rules S1-S5 over the program's inventory, each match with its rule, the record it rests on, its last write (the newest record time in its subtree) and the work days the rule needs: S1 an accepted FINAL's scope (1); S2 prog-steer/prog-closed records, finished Navigator accounts and Conductor Reports (1); S3 a page whose newest real Result/PARTIAL/Continuation heading is a Result, whatever its title (W); S4 a completed decision, settled verdict or handoff anywhere, or a settled root audit Dock (W); S5 any other page directly inside a Working-notes placement (5).,
# ]
def matches(rows, root_id, *, window):
    """[{'row', 'rule', 'ref', 'last', 'needs', 'kind'}] for every node a rule S1–S5 matches. S5 takes a page
    directly inside a Working-notes placement (oc_freeze.is_working_notes) that no other rule takes, whatever its
    title; never the placement itself or a page deeper down."""
    index, members = HandleIndex(rows), _subtrees(rows)
    closures, _finals = close_evidence(rows, index, members, root_id=root_id)
    by_id = {row["id"]: row for row in rows}
    found = {}
    for identifier, closure in closures.items():
        row, kind = by_id.get(identifier), closure["kind"]
        if row is None or identifier == root_id:
            continue
        ref = handle_of(by_id[closure["terminal"]]) if closure["terminal"] in by_id else handle_of(row)
        if kind == "accepted_final":
            rule, needs = "S1", 1
        elif kind in STEER_KINDS:
            rule, needs = "S2", 1
        elif kind == "completed_result":
            rule, needs = "S3", window
        elif kind in S4_KINDS:
            rule, needs = "S4", window
        else:
            continue
        found[identifier] = {"row": row, "rule": rule, "ref": ref, "kind": kind, "needs": needs}
    for row in rows:  # S2 names Conductor Reports: the prog-report family, however its note is shaped
        if row["id"] not in found and row["id"] != root_id and oc_freeze.in_family(row.get("tags"), oc_freeze.REPORT_FAMILY):
            found[row["id"]] = {"row": row, "rule": "S2", "ref": handle_of(row), "kind": "conductor_report", "needs": 1}
    for row in rows:  # S5: the pages directly inside a Working-notes placement, after five complete work days
        parent = by_id.get(row.get("parent_id"))
        if row["id"] not in found and row["id"] != root_id and parent is not None \
                and oc_freeze.is_working_notes(parent, root_id):
            found[row["id"]] = {"row": row, "rule": "S5", "ref": handle_of(row), "kind": "working_notes_page",
                                "needs": S5_WORK_DAYS}
    for identifier, match in found.items():
        times = [record_time(by_id[i]) for i in members[identifier] if record_time(by_id[i]) is not None]
        match["last"] = max(times) if times else None
        match["members"] = members[identifier]
    return list(found.values())


# @beacon[
#   id=oc-freeze-sweep@gate,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=§7.3's gate for one match, or None when nothing holds it: already frozen, a control record, a pin inside it, a live or unclear session's socket at, inside or above it (CF-21 rev 5, oc_freeze.socket_overlap: the whole socket subtree in both directions; a sibling is not held), sessions or a socket that cannot be read, unreadable facts, no work day, or the rule's window. A confirmed standing release (§5.5: no work write after it and the journal after it read whole) satisfies the work-day wait for matches whose last write is at or before the release.,
# ]
def gate(match, *, rows, root_id, control, pinned, frozen, live, sockets, facts, zone, now=None):
    """§7.3's gate for one match, or None when nothing holds it: 'already frozen', 'control record', 'pin',
    'live socket' (the socket is the match or inside it), 'live socket (above it: …)' (the match lies beneath a live
    or unclear socket, CF-21), the unclear readings, 'facts unreadable', 'no work day', or 'window k/n'. A confirmed
    standing release (§5.5) satisfies the work-day wait when the match's last write is at or before the release.
    `sockets` is oc_freeze.live_sockets: every live socket resolved to its node, whatever form it was recorded in."""
    by_id = {row["id"]: row for row in rows}
    chain, current = [], match["row"].get("parent_id")
    while current in by_id and current not in chain:
        chain.append(current)
        current = by_id[current].get("parent_id")
    ids = match["members"]
    if any(i in frozen for i in [*ids, *chain]):
        return "already frozen"
    report = match["kind"] == "conductor_report"  # S2 names Conductor Reports: the control gate is for the rest
    if not report and (any(i in control for i in ids) or any(control.get(a) == "subtree" for a in chain)):
        return "control record"
    if any(i in pinned for i in ids):
        return "pin"
    overlap = oc_freeze.socket_overlap(sockets, ids, [*chain, root_id])
    if any(where == "inside" for where, _node, _session in overlap):
        return "live socket"
    if overlap:
        return "live socket (above it: " + "; ".join(f"{s.get('socket')} of {s.get('id')} {s.get('why')}"
                                                     for _where, _node, s in overlap)[:200] + ")"
    if not live["readable"]:
        return "live socket (unclear: the sessions could not be read)"
    if sockets["unresolved"]:
        return "live socket (unclear: " + "; ".join(f"{u['socket']} of {u['session']} {u['why']}"
                                                     for u in sockets["unresolved"])[:200] + ")"
    if not facts["readable"] or facts["work"] is None:
        return "facts unreadable: " + "; ".join(facts["problems"])[:200]
    if match["last"] is None:
        return "no work day (no record time)"
    days = oc_freeze.waited(match["last"], facts["work"]["days"], zone=zone, now=now)
    if days < match["needs"]:
        release, work = facts.get("release") or {}, facts["work"]
        rel_at = oc_freeze._epoch(release.get("at")) if release.get("released") else None
        if (rel_at is not None and match["last"] <= rel_at
                and (work.get("last") is None or work["last"] <= rel_at)
                and (work.get("last_unknown") or 0) <= rel_at and not work.get("untimed")
                and not facts.get("problems")):
            return None
        return "no work day" if days == 0 else f"window {days}/{match['needs']} work days"
    return None


def _all_room_tenures(scope: str) -> list[dict]:
    """Every seats_tenures row for one program, drained through every cursor page and shaped for the registry
    readers ('execution' included, so rules.row_session_id and r['session'] both answer)."""
    from engine.room import Room
    try:
        room = Room.open()
    except Exception:  # noqa: BLE001 - an absent store has no tenures, never a crash
        return []
    try:
        rows, cursor, seen = [], None, set()
        while True:
            answer = room.tenures(scope, cursor=cursor, index_only=True)
            if not answer.get("ok"):
                break
            rows.extend(answer.get("items") or [])
            if not answer.get("has_more"):
                break
            cursor = answer.get("next_cursor")
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
        return [{**row, "execution": {"backend": row.get("backend"), "id": row.get("session")}}
                for row in rows]
    except Exception:  # noqa: BLE001 - the same degradation
        return []
    finally:
        room.store.close()


# @beacon[
#   id=oc-freeze-sweep@sweep,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=One program's sweep (§7.3 rev 5; rev 4's per-program dry run): its inventory, its freeze facts (register, journal, work days) and its live sessions from Room's complete tenure history; every match of S1-S5 with the gate that holds it, plus the live-session list. Dry run by default; apply freezes only ungated outermost matches through the client, basis sweep_S1..S5, and never past a gate.,
# ]
async def sweep(wf, program, *, apply=False, now=None, inventory=None):
    """`inventory` = (root, rows) already read (the daily passes the cut's own read); else one scry here."""
    root, rows = inventory or await oc_freeze.read_rows(wf, program)
    registry = _all_room_tenures(program)
    problems = []
    try:
        facts = await oc_freeze.program_facts(wf, program, rows, root["id"], journal="all")
    except oc_freeze.FreezeUnavailable as error:
        facts = {"readable": False, "problems": [f"{error} (Unit N is not live)"], "work": None, "roots": [],
                 "pins": [], "settings": oc_freeze.window_settings()}
    problems += facts["problems"]
    live = oc_freeze.live_sessions(program, registry)
    sockets = await oc_freeze.live_sockets(wf, live, rows)
    settings = facts["settings"]
    # An already-read inventory may carry minimal rows (no 'tags'); fixture_marks reads that key directly.
    control = oc_freeze.control_records(({**row, "tags": row.get("tags") or []} for row in rows), root["id"])
    pinned = {row["id"] for row in rows if oc_freeze.PIN_TAG in oc_freeze._norm(row.get("tags"))}
    pinned |= {p.get("node") for p in facts.get("pins") or []}
    frozen = {row["id"] for row in rows if oc_freeze.FREEZE_TAG in oc_freeze._norm(row.get("tags"))}
    frozen |= {r.get("root") for r in facts.get("roots") or [] if r.get("status", "frozen") == "frozen"}
    found = matches(rows, root["id"], window=settings["window_work_days"])
    for match in found:
        match["gate"] = gate(match, rows=rows, root_id=root["id"], control=control, pinned=pinned, frozen=frozen,
                             live=live, sockets=sockets, facts=facts, zone=settings["day_zone"], now=now)
    free = [m for m in found if m["gate"] is None]
    outer = [m for m in free if not any(m is not o and m["row"]["id"] in o["members"] for o in free)]
    applied = []
    if apply:
        for match in outer:
            reply = await oc_freeze.freeze(wf, handle_of(match["row"]), basis=f"sweep_{match['rule']}",
                                           basis_ref=match["ref"], by="oc.sh freeze_sweep")
            applied.append((match, reply))
    return {"program": program, "title": title(root), "root": root["id"], "apply": apply, "matches": found,
            "would_freeze": outer, "applied": applied, "live": live, "work": facts.get("work"),
            "problems": problems, "settings": settings}


def _gate_bucket(gate_text):
    if gate_text.startswith("window "):
        return "window"
    if gate_text.startswith("live socket"):
        return "live socket"
    if gate_text.startswith("facts unreadable"):
        return "facts unreadable"
    if gate_text.startswith("no work day"):
        return "no work day"
    return gate_text


def _is_blocking_gate(gate_text):
    return gate_text == "pin" or gate_text.startswith(("live socket", "facts unreadable"))


def print_sweep(data, out=print, *, show_all=False):
    out(f"🧹 Sweep · {data['title']} · {data['program']} · {'apply' if data['apply'] else 'dry run'}")
    work = data.get("work")
    out("   work days: " + (", ".join(work["days"][-6:]) or "none" if work is not None else "unknown"))
    matches_all = data["matches"]
    free_all = [m for m in matches_all if m["gate"] is None]
    would = list(data.get("would_freeze")) if data.get("would_freeze") is not None else free_all
    nested_free = max(0, len(free_all) - len(would))
    held = [m for m in matches_all if m["gate"] is not None]
    rule_counts = Counter(m["rule"] for m in would)
    rule_detail = ", ".join(f"{r} {n}" for r, n in sorted(rule_counts.items()))
    gate_counts = Counter(_gate_bucket(m["gate"]) for m in held)
    gate_detail = ", ".join(f"{n} {g}" for g, n in sorted(gate_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    would_word = f"{len(would)} {'eligible' if data['apply'] else 'would freeze'}"
    if rule_detail:
        would_word += f" ({rule_detail})"
    if nested_free:
        would_word += f" (+{nested_free} nested)"
    held_word = f"{len(held)} held" + (f" ({gate_detail})" if gate_detail else "")
    out(f"   summary: {would_word} · {held_word}")
    if show_all:
        for match in sorted(matches_all, key=lambda m: (m["rule"], m["row"].get("order", 0))):
            row = match["row"]
            verdict = "would freeze" if match["gate"] is None else f"held: {match['gate']}"
            out(f"   {match['rule']} {handle_of(row)} {title(row)[:70]} · ref {match['ref']} · {verdict}")
    else:
        if not data["apply"]:
            ordered_would = sorted(would, key=lambda m: (m["rule"], m["row"].get("order", 0)))
            shown_wf, wf_cap = cap_list(ordered_would, DEFAULT_SWEEP_SHOW, flag="--all", noun="candidates")
            for match in shown_wf:
                row = match["row"]
                out(f"   {match['rule']} {handle_of(row)} {title(row)[:70]} · ref {match['ref']} · would freeze")
            if wf_cap:
                out(f"   {wf_cap}")
        blocking = sorted((m for m in held if _is_blocking_gate(m["gate"])),
                          key=lambda m: (m["rule"], m["row"].get("order", 0)))
        for match in blocking:
            row = match["row"]
            out(f"   {match['rule']} {handle_of(row)} {title(row)[:70]} · ref {match['ref']} · held: {match['gate']}")
        routine_count = len(held) - len(blocking)
        if routine_cap := cap_line(routine_count, flag="--all", noun="held matches"):
            out(f"   {routine_cap}")
    applied = data.get("applied") or []
    shown_applied, applied_cap = cap_list(applied, None if show_all else DEFAULT_SWEEP_SHOW,
                                          flag="--all", noun="frozen")
    for match, reply in shown_applied:
        oc_freeze.report("freeze", reply, out=lambda line: out("   " + line))
    if applied_cap:
        out(f"   {applied_cap}")
    sessions = data["live"]["sessions"]
    live_only = [s for s in sessions if s.get("live")]
    ended_count = len(sessions) - len(live_only)
    if live_only:
        out(f"   live sessions ({len(live_only)} live" + (f", {ended_count} ended" if ended_count else "") + "):")
        for session in live_only:
            out(f"     {session['id']} {session.get('role') or ''} · socket {session.get('socket') or '—'} · "
                f"live: {session['why']}")
    else:
        out("   live sessions: none" + (f" ({ended_count} ended)" if ended_count else ""))
    for problem in data["problems"] + data["live"]["notes"]:
        out(f"   ⚠️ {problem}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("program")
    p.add_argument("--apply", action="store_true", help="freeze the matches no gate holds (default: dry run)")
    p.add_argument("--all", action="store_true", help="list every matched page, including already frozen and window holds")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)

    async def run():
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as wf:
            return await sweep(wf, args.program, apply=args.apply)
    try:
        data = asyncio.run(run())
    except oc_freeze.FreezeUnavailable as error:
        print(f"oc.sh freeze_sweep: {error}; nothing was frozen.", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001
        print(f"oc.sh freeze_sweep: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({**data, "matches": [{k: v for k, v in m.items() if k not in ("row", "members")}
                                              | {"node": handle_of(m["row"]), "title": title(m["row"])}
                                              for m in data["matches"]],
                          "would_freeze": [handle_of(m["row"]) for m in data["would_freeze"]],
                          "applied": [reply for _, reply in data["applied"]]}, ensure_ascii=False, indent=1,
                         default=str))
    else:
        print_sweep(data, show_all=args.all)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
