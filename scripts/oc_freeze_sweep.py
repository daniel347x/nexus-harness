#!/usr/bin/env python3
"""The sweep (MasterSpec [ap:NMAS6N] §7.3): freeze what a program's own records already show as finished.

    oc.sh freeze_sweep "[ap:PROG]"            dry run: every node each rule S1–S4 matches, the gate that holds it
                                              (control record, pin, live socket, no work day, the rule's window),
                                              and the live-session reader's list (§8.3)
    oc.sh freeze_sweep "[ap:PROG]" --apply    freeze the matches no gate holds (basis sweep_S1 … sweep_S4)
    oc.sh freeze_sweep … --json               the same as one JSON object

The rules are a closed list; each freeze carries its rule as basis, so a rule that misfires shows as contested freezes.
S1 a node whose own gate record is an accepted FINAL: its scope. S2 records in the prog-steer and prog-closed families,
finished Navigator accounts and Conductor Reports, one work day old. S3 a page ending in a Result, not titled as
continuing, untouched for W work days. S4 a typed record directly beneath the root (a decision, a verdict, a handoff),
untouched for W work days. The sweep never freezes a control record, a pinned page, a page holding a live session's
socket, or anything in a program with no work day since the page's last write. It is the one place that reads headings
and gate records, and it can only freeze (A-5). It never moves, exports or deletes anything.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
import json
import re
import sys

import oc_freeze
from oc_archive_inventory import HandleIndex, decode_record, handle_tokens, title

CONTINUING = re.compile(r"\bcontinu(?:es|ing)\b", re.I)
STEER_KINDS = ("exchange_record", "declared_closed", "navigator_account", "conductor_report")
ROOT_KINDS = ("typed_gate_record", "closed_audit_dock")
# Write-once records closed by their own tag family at their own record time, at any depth (C-6 §6.5 kind 4 and its
# proposed siblings). The readers below moved here from the cut (MasterSpec §7.3: the sweep is the one place that
# reads headings and gate records); the cut reads none of them (A-2).
TAG_CLOSURES = (("prog-steer", "exchange_record"), ("prog-closed", "declared_closed"))
NAVIGATOR_STEER_RE = re.compile(r"^Steer:\s*(?:no|review_audit|ask_human)\b", re.I)
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})([^\n]*)\n(.*?)^[ \t]*\1[ \t]*$", re.M | re.S)
STRIP_FENCE_RE = re.compile(r"(```|~~~)[^\n]*\n.*?\1", re.S)


def handles(value):
    """Normalize only handle-valued fields; ordinary prose is not a handle list."""
    return handle_tokens(value)


def strip_fences(note):
    """Preserve legacy unanchored backtick stripping and extend it to tildes.

    Own-record parsing classifies genuine YAML fences before using this one
    stripper for its bare fallback, including indented genuine YAML fences.
    """
    return STRIP_FENCE_RE.sub("", note or "")


def completed_result(note):
    """A real Result section; legacy indented/inline fence stripping stays intact."""
    prose = strip_fences(note)
    sections = list(re.finditer(r"^##[ \t]+(Result|PARTIAL)\b", prose, re.M | re.I))
    return bool(sections and sections[-1][1].lower() == "result")


def record_time(row):
    return row.get("modified_at") if row.get("modified_at") is not None else row.get("created_at")


def own_record(note, key):
    """Read an own record; genuine YAML fences (also indented) still count."""
    if not isinstance(note,str) or key not in note:
        return None
    fences = list(FENCE_RE.finditer(note))
    found = False
    for fence in fences:
        if fence[2].strip().lower() not in ("","yaml","yml"):
            continue
        if not re.search(rf"^\s*{re.escape(key)}\s*:",fence[3],re.M):
            continue
        found = True
        prefix = note[:fence.start()].rstrip().splitlines()
        previous = prefix[-1].strip() if prefix else ""
        if re.match(r"^(?:#+\s*)?(?:for\s+)?(?:example|template|sample|schema)\b",previous,re.I):
            continue
        record = decode_record("```yaml\n"+fence[3]+"```",key)
        if record is not None:
            return record
    if found:
        return None
    # Shared reader handles genuinely bare record blocks. Blockquote prefixes
    # are not removed: they must never promote a quoted key into authority.
    bare_note = strip_fences(note)
    bare = re.search(rf"^{re.escape(key)}\s*:",bare_note,re.M)
    if bare:
        prefix = bare_note[:bare.start()].rstrip().splitlines()
        if prefix and re.match(r"^(?:#+\s*)?(?:for\s+)?(?:example|template|sample|schema)\b",prefix[-1].strip(),re.I):
            return None
    return decode_record(bare_note,key)


def navigator_finished(note):
    """The Navigator manual's finished socket: a `For the human →` pointer, its `Steer:` line last."""
    lines = [line.strip() for line in strip_fences(note).splitlines() if line.strip()]
    return bool(lines and NAVIGATOR_STEER_RE.match(lines[-1]) and
                any(line.startswith("For the human →") for line in lines))


# @beacon[
#   id=oc-freeze-sweep@close_evidence,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The sweep's reader of finished records (one definition site; the cut reads none of it, A-2): own accepted FINAL and Result close lineages, C1 typed root records and root audit Docks with one settled verdict child, then write-once records at any depth (prog-steer/prog-closed families, finished Navigator sockets), each at its own latest record time. Rules S1-S4 (matches) read it.,
# ]
def close_evidence(rows, index, members, root_id=None, warnings=None):
    """LG2 and C1 record-role evidence, never node-title or written-date proof.

    Then, at any depth, records written once: a node whose own tags carry the
    `prog-steer` family (exchange_record, C-6 §6.5 kind 4) or the `prog-closed`
    family (declared_closed), and a `prog-navigator` socket whose note ends with
    its role's `Steer:` line beside its `For the human →` pointer (the Navigator
    manual's finished shape). Their lineage is their own subtree and close_at its
    latest record time; with no record time there is no closure (record_time_missing).
    """
    gates = {r["id"]: own_record(r.get("note"), "gate_record") for r in rows}
    final_scopes, closures = {}, {}
    for row in rows:
        gate = gates[row["id"]] or {}
        if (gate.get("artifact"), gate.get("kind"), gate.get("status")) != ("Consolidation", "FINAL", "accepted"):
            continue
        scope_value = (gate.get("covers") or {}).get("scope") if isinstance(gate.get("covers"), dict) else None
        tokens = handles(scope_value if scope_value is not None else gate.get("scope"))
        scope = index.resolve(tokens[0]) if tokens else None
        if scope:
            final_scopes.setdefault(scope["id"], []).append(row["id"])

    def lineage(terminal):
        selected = {terminal}
        gate = gates.get(terminal) or {}
        accepted, covers = gate.get("accepted"), gate.get("covers")
        links = [accepted.get("decision") if isinstance(accepted, dict) else None,
                 covers.get("rows") if isinstance(covers, dict) else None, gate.get("sources"), gate.get("evidence")]
        def linked_handles(value):
            if isinstance(value, dict):
                return [h for v in value.values() for h in linked_handles(v)]
            if isinstance(value, list):
                return [h for v in value for h in linked_handles(v)]
            return handles(value)
        for field in links:
            for token in linked_handles(field):
                record = index.resolve(token)
                if record and (gates.get(record["id"]) or {}).get("artifact") == "Decision":
                    selected.add(record["id"])
        return set().union(*(members.get(i, {i}) for i in selected))

    def evidence(terminal, kind):
        ids = lineage(terminal) if kind == "accepted_final" else members[terminal]
        times = [record_time(index.rows[i]) for i in ids if i in index.rows and record_time(index.rows[i]) is not None]
        return {"terminal": terminal, "kind": kind, "lineage": sorted(ids), "close_at": max(times) if times else None}

    for scope, finals in final_scopes.items():
        candidates = [evidence(i, "accepted_final") for i in finals]
        closures[scope] = max(candidates, key=lambda c: (c["close_at"] if c["close_at"] is not None else -1, c["terminal"]))
    for row in rows:
        if row["id"] not in closures and completed_result(row.get("note")):
            closures[row["id"]] = evidence(row["id"], "completed_result")
    for row in rows:
        identifier = row["id"]
        if root_id is None or row.get("parent_id") != root_id or identifier in closures:
            continue
        if root_id in final_scopes:  # root children are already FINAL-covered
            continue
        if row.get("is_dock"):
            verdicts = [r for r in rows if r.get("parent_id") == identifier and
                        (gates[r["id"]] or {}).get("verdict") in ("GO","AMEND","NO-GO","REVISE","UPHOLD")]
            if len(verdicts) == 1:
                terminal = verdicts[0]["id"]
                ids = members[terminal]
                times = [record_time(index.rows[i]) for i in ids if record_time(index.rows[i]) is not None]
                closures[identifier] = {"terminal":terminal,"kind":"closed_audit_dock","lineage":sorted(ids),"close_at":max(times) if times else None}
            continue
        artifact = (gates[identifier] or {}).get("artifact")
        kind = "typed_gate_record" if artifact in ("Decision","Verdict","Result","Consolidation","Handoff") else None
        for key in ("conductor_report","program_seal"):
            if kind is None and own_record(row.get("note"),key) is not None:
                kind = key
        if kind:
            closures[identifier] = evidence(identifier,kind)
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
#   comment=Rules S1-S4 over the program's inventory (§7.3), each match with its rule, the record it rests on, its last write (the newest record time in its subtree) and the work days the rule needs: S1 an accepted FINAL's scope; S2 prog-steer/prog-closed records, finished Navigator accounts and Conductor Reports (1); S3 a page ending in a Result not titled as continuing (W); S4 a typed record or settled audit Dock directly beneath the root (W).,
# ]
def matches(rows, root_id, *, window):
    """[{'row', 'rule', 'ref', 'last', 'needs', 'kind'}] for every node a rule S1–S4 matches."""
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
            if CONTINUING.search(title(row)):
                continue  # a result titled as continuing gets its next round: never swept
            rule, needs = "S3", window
        elif kind in ROOT_KINDS and row.get("parent_id") == root_id:
            rule, needs = "S4", window
        else:
            continue
        found[identifier] = {"row": row, "rule": rule, "ref": ref, "kind": kind, "needs": needs}
    for row in rows:  # S2 names Conductor Reports: the prog-report family, however its note is shaped
        if row["id"] not in found and row["id"] != root_id and oc_freeze.in_family(row.get("tags"), oc_freeze.REPORT_FAMILY):
            found[row["id"]] = {"row": row, "rule": "S2", "ref": handle_of(row), "kind": "conductor_report", "needs": 1}
    for identifier, match in found.items():
        times = [record_time(by_id[i]) for i in members[identifier] if record_time(by_id[i]) is not None]
        match["last"] = max(times) if times else None
        match["members"] = members[identifier]
    return list(found.values())


def gate(match, *, rows, root_id, control, pinned, frozen, live, sockets, facts, zone, now=None):
    """§7.3's gate for one match, or None when nothing holds it: 'already frozen', 'control record', 'pin',
    'live socket' (or its unclear reading), 'facts unreadable', 'no work day', or 'window k/n'. `sockets` is
    oc_freeze.live_sockets: every live socket resolved to its node, whatever form it was recorded in."""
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
    if any(i in sockets["ids"] for i in ids):
        return "live socket"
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
    if days == 0:
        return "no work day"
    if days < match["needs"]:
        return f"window {days}/{match['needs']} work days"
    return None


# @beacon[
#   id=oc-freeze-sweep@sweep,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=One program's sweep (§7.3, rev 4's per-program dry run for B1): its inventory, its freeze facts (register, journal, work days) and its live sessions; every match of S1-S4 with the gate that holds it, plus the live-session list. Dry run by default; apply freezes only ungated outermost matches through the client, basis sweep_S1..S4, and never past a gate.,
# ]
async def sweep(wf, program, *, apply=False, now=None, inventory=None):
    """`inventory` = (root, rows) already read (the daily passes the cut's own read); else one scry here."""
    from oc_registry import read_registry
    root, rows = inventory or await oc_freeze.read_rows(wf, program)
    try:
        registry = (await read_registry(wf, root.get("note") or "", inventory=rows))[1]
    except Exception:  # noqa: BLE001 - the sessions are still found by their own labels
        registry = []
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
    control = oc_freeze.control_records(rows, root["id"])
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


def print_sweep(data, out=print):
    out(f"🧹 Sweep · {data['title']} · {data['program']} · {'apply' if data['apply'] else 'dry run'}")
    work = data.get("work")
    out("   work days: " + (", ".join(work["days"][-6:]) or "none" if work is not None else "unknown"))
    for match in sorted(data["matches"], key=lambda m: (m["rule"], m["row"].get("order", 0))):
        row = match["row"]
        verdict = "would freeze" if match["gate"] is None else f"held: {match['gate']}"
        out(f"   {match['rule']} {handle_of(row)} {title(row)[:70]} · ref {match['ref']} · {verdict}")
    for match, reply in data["applied"]:
        oc_freeze.report("freeze", reply, out=lambda line: out("   " + line))
    out("   live sessions:" + ("" if data["live"]["sessions"] else " none found"))
    for session in data["live"]["sessions"]:
        out(f"     {session['id']} {session.get('role') or ''} · socket {session.get('socket') or '—'} · "
            + (f"live: {session['why']}" if session["live"] else f"not live ({session['why']})"))
    for problem in data["problems"] + data["live"]["notes"]:
        out(f"   ⚠️ {problem}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("program")
    p.add_argument("--apply", action="store_true", help="freeze the matches no gate holds (default: dry run)")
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
        print_sweep(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
