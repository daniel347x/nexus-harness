#!/usr/bin/env python3
"""The frozen state's companion side (MasterSpec [ap:NMAS6N] §4, §5, §7.1, §8.1).

One client for the daemon's freeze verbs, the commands behind `oc.sh freeze | unfreeze | frozen | pin | unpin |
release`, the program's control-record identities, and the one work-day reader (§5.2–§5.4) that `frozen`, the cut
and the sweep share. The daemon only records; this module classifies (A-6).

Before Dan's attended daemon restart the verbs do not exist: the daemon answers `unknown_operation`, which `call`
raises as FreezeUnavailable. A record writer that freezes or pins as a side effect calls `mark_quietly`, which never
fails the record and returns one line saying what was not done.

    oc.sh freeze "[ap:X]" … --basis accepted_final [--basis-ref "[ap:FINAL]"] [--by …]
    oc.sh unfreeze "[ap:X]" … --reason TEXT         oc.sh pin | unpin "[ap:X]" … --reason TEXT
    oc.sh frozen "[ap:PROG]" [--all] [--json]       oc.sh release "[ap:PROG]" --by Dan --reason TEXT [--revoke] [--json]

Every --reason also takes --reason-file FILE ('-' is stdin): use it, or a quoted heredoc, for long prose and
for any text holding $, a backtick or a quote.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
import contextlib
from datetime import datetime, timezone
import io
import json
import re
import sys
from zoneinfo import ZoneInfo

import nexus_vocab
import oc_history_settings
import record_kinds
from oc_archive_inventory import (CONDUCTOR_HISTORY, WORKING, decode_record, inventory_row,
                                  is_conductor_history, leading_ap, title, unix_time)
from oc_common import cap_line, cap_list, prose_flag

# W4-A P8: the typed child record key of the pre-cutover Conductor sessions archive. Its rows now live in
# seats_tenures, and the node stays a frozen history fixture, so the freeze planner must still recognise it; the
# key lives here because oc_registry no longer owns an archive reader.
ARCHIVE_KEY = "conductor_sessions_archive"

UNKNOWN_VERB = "unknown_operation"  # NEXUS mcp_api_registry: a verb the running daemon does not know
UNKNOWN_PARAMETER = "forbidden_parameter"  # NEXUS validate_params: a parameter the running daemon does not know
FREEZE_TAG, PIN_TAG = "frozen", "pinned"  # the daemon's default freeze_tag and pin_tag (§4.1)


def _program_root_tag():
    """The configured program-root tag (H05+H16), never a local literal."""
    return record_kinds.program_root_tag()
# §5.2: a call of the freeze family is never work (the verbs as the journal names them).
FREEZE_FAMILY = frozenset({"node.freeze", "node.unfreeze", "node.pin", "node.unpin", "node.freeze.reaffirm",
                           "node.freeze.release", "node.freeze.release_revoked"})
STEER_FAMILY, REPORT_FAMILY = "prog-steer", "prog-report"
# §5.2's control records that fixture_marks does not name: root children by title.
CONTROL_TITLES = ("⚙️ StageConfiguration", "🧹 Development artifacts")
# A create line names its parent, not the node it made: the new node is the parent's child whose createdAt lies
# this many seconds before or after the line's time (Workflowy's clock against the daemon's).
CREATE_WINDOW = (120, 30)
ACTIVITY_LIMIT = 100000


def window_settings():
    """§5.3–§5.5 from the one settings loader: W, the day zone, the release grace, idle release (0 = off)."""
    s = oc_history_settings.load()
    return {"window_work_days": int(s.window_work_days), "day_zone": s.day_zone,
            "release_grace_days": s.release_grace_days, "idle_release_after_days": s.idle_release_after_days}


# ---------------------------------------------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------------------------------------------


class FreezeUnavailable(RuntimeError):
    """The running daemon does not know this freeze-family verb (unknown_operation): Unit N is not live yet."""

    def __init__(self, verb):
        self.verb = verb
        super().__init__(f"the daemon has no node.{verb} yet")


def error_code(reply):
    error = reply.get("error") if isinstance(reply, dict) else None
    return error.get("code") if isinstance(error, dict) else None


# @beacon[
#   id=oc-freeze@call,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The one companion client of the daemon's node freeze verbs (freeze, unfreeze, pin, unpin, freeze.status, freeze.verify, freeze.reaffirm, activity, freeze.release[_revoked]): returns the daemon's reply whatever its success; unknown_operation (a daemon before the restart) raises FreezeUnavailable.,
# ]
async def call(wf, verb, params):
    """One node freeze-family call → the daemon's reply dict, whatever its success; unknown_operation raises."""
    text = await wf.call("node", verb, params)
    try:
        reply = json.loads(text)
    except (TypeError, ValueError) as error:
        raise RuntimeError(f"node.{verb}: unreadable reply: {str(text)[:300]}") from error
    if not isinstance(reply, dict):
        raise RuntimeError(f"node.{verb}: unexpected reply: {str(text)[:300]}")
    if error_code(reply) == UNKNOWN_VERB:
        raise FreezeUnavailable(verb)
    return reply


def _handles(handles):
    return [handles] if isinstance(handles, str) else [str(h) for h in handles]


async def freeze(wf, handles, *, basis, basis_ref=None, by=None):
    return await call(wf, "freeze", {"handles": _handles(handles), "basis": basis, "basis_ref": basis_ref, "by": by})


async def unfreeze(wf, handles, *, reason, by=None):
    return await call(wf, "unfreeze", {"handles": _handles(handles), "reason": reason, "by": by})


async def pin(wf, handles, *, reason, by=None, unpin=False):
    return await call(wf, "unpin" if unpin else "pin", {"handles": _handles(handles), "reason": reason, "by": by})


async def status(wf, handle=None):
    return await call(wf, "freeze.status", {"handle": handle} if handle else {})


async def verify(wf, handles):
    return await call(wf, "freeze.verify", {"handles": _handles(handles)})


async def activity(wf, program, *, since=None, limit=ACTIVITY_LIMIT):
    return await call(wf, "activity", {"program": program, "since": since, "limit": limit})


async def release(wf, program, *, by, reason, revoke=False):
    verb = "freeze.release_revoked" if revoke else "freeze.release"
    return await call(wf, verb, {"program": program, "by": by, "reason": reason})


# @beacon[
#   id=oc-freeze@mark_quietly,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Freeze or pin as a record writer's side effect (Q&A and steer records, a halt's pins): never raises and never fails the record; returns the reply and, when nothing was marked, one line saying what was not done (the daemon has no node.freeze yet, a refusal, a failed call).,
# ]
async def mark_quietly(wf, verb, handles, **params):
    """(reply or None, None when every handle was marked, else one line saying what was not done)."""
    word = {"freeze": "frozen", "pin": "pinned"}[verb]
    try:
        reply = await call(wf, verb, {"handles": _handles(handles), **params})
    except FreezeUnavailable:
        return None, f"(not {word}: the daemon has no node.{verb} yet)"
    except Exception as error:  # noqa: BLE001 - a side effect never fails the record it follows
        return None, f"(not {word}: node.{verb} failed: {str(error)[:200]})"
    if reply.get("success") is True:
        return reply, None
    refused = (reply.get("detail") or {}).get("refused") if isinstance(reply.get("detail"), dict) else None
    why = "; ".join(f"{r.get('handle')}: {r.get('reason')}" for r in refused or []) or \
        json.dumps(reply.get("error"), ensure_ascii=False)[:200]
    return reply, f"(not {word}: {why})"


# ---------------------------------------------------------------------------------------------------------------
# Deleting archived material (§4.8): the cut's archive step and the whole-program paths share these
# ---------------------------------------------------------------------------------------------------------------

def marked_ids(records, tag=FREEZE_TAG):
    """The ids of the records (raw export records or inventory rows) whose name carries `tag` as a trailing tag."""
    out = set()
    for record in records.values() if isinstance(records, dict) else records:
        name = str(record.get("name", record.get("nm")) or "")
        if tag in _norm(nexus_vocab.trailing_tags(name)):
            out.add(str(record.get("id") or record.get("uuid")))
    return out


class ArchiveRefused(RuntimeError):
    """§4.8: frozen material that may not be deleted now; nothing was deleted (A-3)."""


async def check_frozen(wf, roots):
    """§4.7/§4.8 after the archive step's one refresh, before any delete: every frozen root answers `equal` to
    freeze.verify, else ArchiveRefused naming each root and its answer. A daemon without freeze.verify refuses."""
    roots = sorted({str(r) for r in roots})
    try:
        reply = await verify(wf, roots)
    except FreezeUnavailable as error:
        raise ArchiveRefused(f"{error}: frozen material is never deleted unverified") from None
    if reply.get("success") is not True:
        raise ArchiveRefused(f"freeze.verify failed: {json.dumps(reply.get('error'), ensure_ascii=False)[:200]}")
    answers = {}
    for result in reply.get("results") or ():
        for key in (result.get("root"), result.get("handle")):
            if key:
                answers[str(key)] = result.get("answer")
    bad = [f"{root[:8]} {answers.get(root) or 'no answer'}" for root in roots if answers.get(root) != "equal"]
    if bad:
        raise ArchiveRefused("freeze.verify does not answer equal (" + "; ".join(bad) + ")")
    return reply


# @beacon[
#   id=oc-freeze@archive_delete,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The one node.delete of archived material (§4.8): the cut's archive step, the sealed heads and carry_forward. First the nexus-data checkpoint (oc_export.checkpoint): what is leaving is committed to Git, or ArchiveRefused and nothing is deleted; with the export not set up it lets the delete through as before. With no frozen root exactly the old plain delete; with frozen roots (after check_frozen) it names the verified export file node.export wrote. forbidden_parameter (a daemon before the restart) or a frozen_target refusal raises ArchiveRefused, led by the daemon's rule (export_mismatch: the file's fingerprint is not the live subtree's): nothing deleted, never retried without verified_export (A-3).,
# ]
async def archive_delete(wf, handle, *, export=None):
    """node.delete of one archived subtree → the daemon's reply. `export` (the verified file, as the daemon's path)
    is passed only for frozen material; without it the call is the plain delete the archive paths always made.
    Nothing leaves Workflowy before nexus-data has committed it (plan [ap:UGRFST] §C): the checkpoint runs first."""
    try:
        import oc_export
        await oc_export.checkpoint(wf, handle, archive=export)
    except Exception as error:  # noqa: BLE001 — fail closed: a set-up export that did not commit deletes nothing
        raise ArchiveRefused(f"the nexus-data checkpoint did not commit what is leaving ({str(error)[:300]}); "
                             "nothing deleted") from None
    params = {"node_handle": handle}
    if export is not None:
        params["verified_export"] = str(export)
    text = await wf.call("node", "delete", params)
    try:
        reply = json.loads(text)
    except (TypeError, ValueError):
        reply = None
    if not isinstance(reply, dict):
        raise RuntimeError(f"node.delete: {str(text)[:400]}")
    code = error_code(reply)
    if export is not None and code in (UNKNOWN_PARAMETER, UNKNOWN_VERB):
        raise ArchiveRefused("the daemon does not know node.delete verified_export yet (it arrives with Dan's "
                             "attended restart): frozen material is never deleted without it")
    if code == "frozen_target":  # the rule first: the receipts shorten the message
        error = reply.get("error") or {}
        rule = (error.get("extra") or {}).get("rule")
        raise ArchiveRefused(f"node.delete refused the frozen material{f' ({rule})' if rule else ''}: "
                             f"{(error.get('message') or '')[:300]}")
    if reply.get("error") or reply.get("success") is not True:
        from workflowy_invocation import WorkflowyToolError, tool_error
        raise WorkflowyToolError(f"node.delete: {str(text)[:400]}", error=tool_error(reply))
    return reply


# ---------------------------------------------------------------------------------------------------------------
# Control records (§5.2) and placements (§4.1)
# ---------------------------------------------------------------------------------------------------------------


def tag_family(tag):
    return str(tag).lstrip("#").split("--")[0].lower()


def in_family(tags, family):
    return any(tag_family(t) == family for t in tags or ())


def is_working_notes(row, root_id):
    """C-6 §6.7: a root child titled exactly `📁 Working notes`, or that plus ` · ‹scope›`.

    Placement only (connective, the Working-notes lane), never closure. Near misses
    (`📁 Working notes2`, a bare ` ·`, no folder emoji, a deeper node) do not match.
    """
    if row.get("parent_id") != root_id:
        return False
    text = row.get("title")
    if text is None:
        name = row.get("name") or ""
        ap = leading_ap(name)
        text = re.sub(r"(?:\s+#[\w-]+)+\s*$", "", name[ap.end():] if ap else name)
    text = text.strip()
    return text == WORKING or (text.startswith(WORKING + " · ") and bool(text[len(WORKING) + 3:].strip()))


# @beacon[
#   id=oc-freeze@fixture_marks,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The companion's fixture identities: root control records (ConductorState, Ledger, card, Program Seal, the typed Conductor sessions archive, prog-ledger) and SkyViews keep their subtree; Doctrine-pointers, Working-notes and Conductor-history placement is connective; standing Briefs at any depth. The base of control_records (§5.2), for the work-day reader and the sweep; the cut reads none of it (A-2).,
# ]
def fixture_marks(row, root_id):
    """Keep writable control fixtures, including registry history, without planning descendants."""
    marks, tags = [], row["tags"]
    if row.get("parent_id") == root_id:
        if (decode_record(row["note"], "conductor_state") is not None or
                decode_record(row["note"], ARCHIVE_KEY) is not None or
                title(row).startswith(("⚙️ ConductorState", "📒 Ledger")) or
                re.match(r"^\W*Program Seal(?:\s|·|$)", title(row)) or "#prog-card" in tags):
            marks.append(("fixture", "subtree"))
        if (title(row).startswith("📚 Doctrine pointers") or is_working_notes(row, root_id)
                or is_conductor_history(row, root_id)):
            marks.append(("placement_fixture", "connective"))
        if any(t.lstrip("#").split("--")[0] == "prog-ledger" for t in tags):
            marks.append(("fixture", "subtree"))
        if any(t.lstrip("#").split("--")[0] == "prog-skyview" for t in tags):
            marks.append(("SkyView", "subtree"))
    if "Brief" in title(row) and re.search(r"\bstanding\b", title(row), re.I):
        marks.append(("Brief", "subtree"))
    return marks


# @beacon[
#   id=oc-freeze@control_records,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=§5.2's control records from the program's inventory → {id: extent}: fixture_marks (subtree, or connective for the Working-notes, Doctrine-pointers and Conductor-history placements, which hold only the node itself), the StageConfiguration and Development-artifacts root records, and the prog-report family. Writes there never make a work day, and the sweep never freezes them.,
# ]
def control_records(rows, root_id):
    """{node id: 'subtree' | 'connective'} for every control record in the program's rows."""
    out = {}
    for row in rows:
        extents = [extent for _reason, extent in fixture_marks(row, root_id)]
        if row.get("parent_id") == root_id and title(row).startswith(CONTROL_TITLES):
            extents.append("subtree")
        if in_family(row.get("tags"), REPORT_FAMILY):
            extents.append("subtree")
        if extents:
            out[row["id"]] = "subtree" if "subtree" in extents else "connective"
    return out


async def placement(wf, handle):
    """§4.1 (rev 2): the Toolkit placement a node holds, or None: a program's Working-notes, Doctrine-pointers or
    Conductor-history container, a direct child of a #prog-root (only the companion knows a placement, A-6)."""
    try:
        reply = json.loads(await wf.call("node", "ancestors", {"node_handle": handle, "detail": "full",
                                                               "metrics": False, "markers": False}))
    except (TypeError, ValueError):
        return None
    rows = reply.get("rows") if isinstance(reply, dict) and reply.get("success") else None
    if not rows or len(rows) < 2:
        return None  # an unresolved handle is the daemon's to refuse (not_found)
    parent = rows[-2]
    if _program_root_tag() not in _norm(parent.get("tags")):
        return None
    node = inventory_row({**rows[-1], "note": None})
    if is_working_notes(node, parent.get("id")):
        return "Working notes"
    if is_conductor_history(node, parent.get("id")):
        return "Conductor history"
    if title(node).startswith("📚 Doctrine pointers"):
        return "Doctrine pointers"
    return None


# ---------------------------------------------------------------------------------------------------------------
# The work-day reader (§5.2–§5.4)
# ---------------------------------------------------------------------------------------------------------------


def _epoch(value):
    try:
        return unix_time(value)
    except (TypeError, ValueError):
        return None


def _norm(tags):
    return {str(t).lstrip("#").lower() for t in tags or ()}


class _Facts:
    """What the reader knows of the program: identities from its inventory, frozen roots from the register."""

    def __init__(self, rows, root_id, frozen_roots, freeze_tag):
        self.root, self.freeze_tag = str(root_id), freeze_tag
        self.rows = {r["id"]: r for r in rows}
        self.control = control_records(rows, self.root)
        self.steer = {r["id"] for r in rows if in_family(r.get("tags"), STEER_FAMILY)}
        self.children = defaultdict(list)
        for row in rows:
            self.children[row.get("parent_id")].append(row)
        self.frozen = {}
        for entry in frozen_roots or ():
            at = _epoch(entry.get("frozen_at"))
            if entry.get("root") and at is not None and entry.get("status", "frozen") == "frozen":
                self.frozen[str(entry["root"])] = at

    def beneath(self, chain):
        """A write beneath these ids: control under a subtree control record, steer under a prog-steer record."""
        if any(self.control.get(a) == "subtree" for a in chain):
            return "control"
        if any(a in self.steer for a in chain):
            return "steer"
        return None

    def at_or_beneath(self, chain):
        node = chain[-1]
        if node in self.control:
            return "control"
        return self.beneath(chain[:-1]) or ("steer" if node in self.steer else None)

    def frozen_by(self, chain, t):
        return any(a in self.frozen and self.frozen[a] <= t for a in chain)

    def created(self, parent, t):
        low, high = t - CREATE_WINDOW[0], t + CREATE_WINDOW[1]
        return [r for r in self.children.get(parent, ()) if r.get("created_at") is not None
                and low <= r["created_at"] <= high]


def line_reason(line, facts):
    """§5.2: why one journal line is not a work write, or None when it is one. A fact the reader cannot read is
    `unknown`, never work (A-3): it can only make a page wait longer."""
    if line.get("outcome") != "accepted":
        return "not_accepted"
    if str(line.get("verb") or "") in FREEZE_FAMILY:
        return "freeze_family"
    t = _epoch(line.get("t"))
    if t is None:
        return "unknown"
    kind, target, parent = line.get("kind"), line.get("target"), line.get("parent")
    if target is not None and str(target) == facts.root:
        return "program_root"  # its name or note, or the program root moved or deleted whole
    if kind == "delete":
        return "delete"  # its target is gone: a §4.8 archive delete cannot be told from an agent's
    ancestors = [str(a) for a in line.get("ancestors") or ()]
    if kind == "create":
        chain = ancestors or ([str(parent)] if parent else [])
        why = facts.beneath(chain)
        if why:
            return why
        made = facts.created(str(parent) if parent else None, t)
        if not made:
            return "unknown"
        for row in made:
            if row["id"] in facts.control:
                return "control"
            if row["id"] in facts.steer:
                return "steer"
        return None
    chain = ancestors or ([str(target)] if target else [])
    if not chain:
        return "unknown"
    node = facts.rows.get(chain[-1])
    own_tags = line.get("tags") if isinstance(line.get("tags"), list) else (node.get("tags") if node else None)
    if kind == "move":
        if (own_tags is not None and facts.freeze_tag in _norm(own_tags)) or facts.frozen_by(chain[-1:], t):
            return "frozen_root_moved"  # a frozen root moved whole: the cut, housekeeping (§4.3)
        dest = [str(a) for a in line.get("parent_ancestors") or ()]
        why = facts.at_or_beneath(chain) or facts.beneath(dest)
    else:
        why = facts.at_or_beneath(chain)
    if why:
        return why
    if own_tags is None:
        return "unknown"
    if in_family(own_tags, STEER_FAMILY):
        return "steer"
    if kind in ("tags", "complete") and (facts.freeze_tag in _norm(own_tags) or facts.frozen_by(chain, t)):
        return "frozen_page"  # another tag or a completion on a frozen page (§4.3)
    return None


# @beacon[
#   id=oc-freeze@work_days,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The one work-day reader (§5.2–§5.3) the frozen listing, the cut and the sweep share: a program's node.activity lines plus its inventory → the calendar days (day_zone) with at least one accepted work write, the newest work write, and the newest line it could not classify (the cut's release check, §5.5). Never work: control records, prog-steer records, the program root node, freeze-family calls, allowed writes to frozen pages, the archive machinery (frozen roots moved, deletes); a fact it cannot read is unknown, never work (A-3).,
# ]
def work_days(lines, rows, root_id, *, zone, frozen_roots=(), freeze_tag=FREEZE_TAG):
    """{'days': sorted ISO dates with a work write, 'counted', 'excluded': {reason: lines}, 'lines', 'last': the
    newest work write (epoch) or None, 'last_unknown': the newest line it could not classify or None, 'untimed':
    unclassified lines with no readable time}. A release ends at a work write after it (§5.5); an unknown line after
    it may be one, so the cut never takes a release past one (A-3)."""
    facts = _Facts(rows, root_id, frozen_roots, freeze_tag)
    tz = ZoneInfo(zone)
    days, excluded, counted = set(), Counter(), 0
    last = last_unknown = None
    untimed = 0
    for line in lines:
        why = line_reason(line, facts)
        if why:
            excluded[why] += 1
            if why == "unknown":
                t = _epoch(line.get("t"))
                if t is None:
                    untimed += 1
                else:
                    last_unknown = t if last_unknown is None else max(last_unknown, t)
            continue
        counted += 1
        t = _epoch(line.get("t"))
        last = t if last is None else max(last, t)
        days.add(datetime.fromtimestamp(t, tz).date().isoformat())
    return {"days": sorted(days), "counted": counted, "excluded": dict(excluded), "lines": len(lines),
            "last": last, "last_unknown": last_unknown, "untimed": untimed}


def day_of(moment, zone):
    return datetime.fromtimestamp(moment, ZoneInfo(zone)).date().isoformat()


def today_in(zone, now=None):
    return (datetime.fromtimestamp(now, ZoneInfo(zone)) if now is not None else datetime.now(ZoneInfo(zone))).date()


def waited(since, days, *, zone, now=None):
    """§5.4: the complete work days after the day of `since` (epoch seconds); today's day never counts."""
    start, today = day_of(since, zone), today_in(zone, now).isoformat()
    return sum(1 for d in days if start < d < today)


# @beacon[
#   id=oc-freeze@program_facts,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The freeze facts of one program as the cut reads them (§6.1, A-2): the register's frozen roots, pins and release (freeze.status), the program's journal (activity, starting from the day before the earlier of its earliest freeze and any standing release so post-release work writes are always seen) folded through work_days over its inventory rows. Any fact it cannot read is named in problems and readable is False (A-3: the caller holds the program); it writes nothing.,
# ]
async def program_facts(wf, program, rows, root_id, *, journal="frozen"):
    """{'readable', 'problems', 'status', 'roots', 'pins', 'release', 'work', 'settings'} for one program.

    journal='frozen' reads the program's journal from the day before the earlier of its earliest freeze and any
    standing release (nothing when nothing is frozen); journal='all' reads all of it (the sweep's rules count work
    days since a page's last write)."""
    settings, problems = window_settings(), []
    facts = {"readable": False, "problems": problems, "status": None, "roots": [], "pins": [], "release": None,
             "work": None, "settings": settings}
    st = await status(wf, program)
    if st.get("success") is not True:
        problems.append(f"register: {json.dumps(st.get('error'), ensure_ascii=False)[:300]}")
        return facts
    facts["status"] = st
    register = st.get("register") or {}
    if not register.get("readable"):
        problems.append(f"register unreadable: {register.get('path')}")
    facts["roots"] = [dict(r) for r in st.get("frozen_roots") or []] + \
        [dict(r, unmarked=True) for r in st.get("registered_without_mark") or []]
    facts["pins"] = list(st.get("pins") or [])
    facts["release"] = st.get("release")
    since = None
    if journal == "frozen":
        times = [t for t in (_epoch(r.get("frozen_at")) for r in facts["roots"]) if t is not None]
        if not times:
            facts["work"] = {"days": [], "counted": 0, "excluded": {}, "lines": 0, "last": None,
                             "last_unknown": None, "untimed": 0}
            facts["readable"] = bool(register.get("readable"))
            return facts
        rel = _epoch((facts["release"] or {}).get("at")) if (facts["release"] or {}).get("released") else None
        start = min(times) if rel is None else min(min(times), rel)
        since = datetime.fromtimestamp(start - 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    act = await activity(wf, program, since=since)
    if act.get("success") is not True:
        problems.append(f"journal: {json.dumps(act.get('error'), ensure_ascii=False)[:300]}")
        return facts
    if not act.get("journal"):
        problems.append("journal unavailable: the daemon has no archive folder")
    if act.get("truncated"):
        problems.append(f"journal truncated: the oldest {act['truncated']} lines were not read")
    if act.get("malformed"):
        problems.append(f"journal: {act['malformed']} malformed lines skipped")
    facts["work"] = work_days(act.get("lines") or [], rows, root_id, zone=settings["day_zone"],
                              frozen_roots=facts["roots"], freeze_tag=(st.get("settings") or {}).get("freeze_tag") or FREEZE_TAG)
    facts["readable"] = bool(register.get("readable")) and bool(act.get("journal"))
    return facts


# ---------------------------------------------------------------------------------------------------------------
# Live sessions (§8.3, rev 3)
# ---------------------------------------------------------------------------------------------------------------

# The closed durability fault set (CF-20, rev 4 §8): every code a held socket's assessment may carry that must be
# read as a hold BEFORE state/end_reason may call the session landed. `turn_interrupted_by_exit` is deliberately
# absent: an ordinary crashed-neon-turn episode on a `durability == 'verified'` session is not a durability fault.
SESSION_DURABILITY_CODES = frozenset({
    "infrastructure_error",
    "incident_unpersisted",
    "escalations_pending",
    "recovery_failed",
    "input_undelivered",
    "uncertain_input",
    "delivery_incomplete",
    "writer_stalled",
    "writer_behind",
})


# @beacon[
#   id=oc-freeze@live_sessions,
#   slice_labels=opc-basic,opc-archive,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Room is the one reader: paged room.program(sessions=True, include_history=True), paged room.tenures() and room.session() for every bound extra id, joined with room.health()'s keeper and host-durability facts and the typed coverage bridge (listing=True, include_linked=True). A silent or not-offered backend is the typed host_unreachable hold; stale, unknown or not-indexed coverage, incomplete OpenCode backfill, a stopped keeper, unhealthy durability or an unread store/workflowy/index/linked source is the typed live_sessions_unclear hold. A session's assessment diagnostics are checked against the closed SESSION_DURABILITY_CODES set before ended/gone, with zero end_reason exemption (CF-20), and the full precedence ladder keeps running turns, unanswered inputs, recovery and background work live.,
# ]
def live_sessions(program, registry=()):
    """{'readable', 'sessions': [{'id', 'backend', 'role', 'socket', 'live', 'why'}], 'notes', 'hold_codes'}.

    Room is the one reader. `registry` rows contribute their bound session ids only; the session's own facts come
    from Room. Nothing here calls a runtime privately: a backend whose coverage is not ok makes its sessions unclear
    and the program held (A-3)."""
    import oc_meta
    from anchor_ids import ap_core
    from engine.meta import rules
    from engine.meta.views import coverage_state, format_coverage, is_incomplete
    from oc_binding import row_binding

    def backend_of(sid, data=None):
        """The row's own backend, else the shared codec; a malformed id names no backend (it is not_found anyway)."""
        backend = (data or {}).get("backend")
        if backend:
            return backend
        try:
            return rules.backend_of(sid)
        except ValueError:
            return None

    core = ap_core(program)
    canonical_prog = f"[ap:{core.upper()}]" if core else program
    notes, out, readable = [], [], True
    hold_codes: set[str] = set()
    silent_backends: set[str] = set()
    degraded_backends: set[str] = set()
    bound = [row_binding(row) for row in registry or ()]
    known = [sid for backend, sid in (b for b in bound if b) if backend in ("claude", "opencode", "antigravity")]
    room_items: dict[str, dict] = {}
    not_found_sids: list[str] = []
    watch_wait_ids: set[str] = set()
    envelopes: list[dict] = []
    try:
        with oc_meta.open_room() as room:
            health_ans = room.health()
            envelopes.append(health_ans)
            h_data = health_ans.get("data") or {}
            keeper = h_data.get("keeper") or {}
            host_dur = ((h_data.get("closes") or {}).get("host_durability") or {})
            prog_rows, prog_pages = oc_meta._room_pages(
                lambda cursor: room.program(canonical_prog, sessions=True, include_history=True, cursor=cursor))
            envelopes.extend(prog_pages)
            if not all((p.get("error") or {}).get("code") == "not_found" for p in prog_pages):
                for row in prog_rows:
                    if row.get("id"):
                        room_items[row["id"]] = row
            tenure_rows, tenure_pages = oc_meta._room_pages(
                lambda cursor: room.tenures(canonical_prog, cursor=cursor))
            envelopes.extend(tenure_pages)
            extra = [t.get("session") or t.get("session_id") for t in tenure_rows] + known
            for sid in dict.fromkeys(s for s in extra if s):
                if sid in room_items:
                    continue
                ans = room.session(sid)
                envelopes.append(ans)
                err = ans.get("error") or {}
                data = ans.get("data")
                if err.get("code") == "not_found":
                    not_found_sids.append(sid)
                elif data:
                    room_items[sid] = data
                else:
                    room_items[sid] = {"id": sid, "backend": backend_of(sid),
                                       "state": "unknown", "phase": "unknown"}
            for sid, data in room_items.items():
                if oc_meta._room_watch_wait(room, data):
                    watch_wait_ids.add(sid)
            typed_cov = oc_meta._room_typed_coverage(room, envelopes, listing=True, include_linked=True)
    except Exception as error:  # noqa: BLE001 — unreadable Room holds cuts conservatively
        notes.append(f"Room unreadable ({' '.join(str(error).split())[:160]}): sessions are unclear")
        hold_codes.add("live_sessions_unclear")
        for sid in list(dict.fromkeys([*known, *room_items])):
            out.append({"id": sid, "backend": backend_of(sid, room_items.get(sid)), "role": None, "socket": None,
                        "live": True, "why": "unclear (Room unreadable)"})
        return {"readable": False, "sessions": out, "notes": notes, "hold_codes": hold_codes}

    backend_labels = {
        "claude": "the Claude host does not answer",
        "antigravity": "the Antigravity host does not answer",
        "opencode": "OpenCode sessions unreadable",
    }
    for name, prefix in backend_labels.items():
        state = coverage_state(typed_cov.get(name))
        if state in ("silent", "not_offered"):
            silent_backends.add(name)
            readable = False
            hold_codes.add("host_unreachable")
            notes.append(f"{prefix} ({format_coverage(typed_cov.get(name))}): its sessions are unclear")
        elif state in ("stale", "unknown", "not_indexed"):
            degraded_backends.add(name)
            readable = False
            hold_codes.add("live_sessions_unclear")
            notes.append(f"{prefix} ({format_coverage(typed_cov.get(name))}): its sessions are unclear")
    if is_incomplete(typed_cov.get("opencode")):
        degraded_backends.add("opencode")
        readable = False
        hold_codes.add("live_sessions_unclear")
        notes.append("OpenCode backfill is incomplete "
                     f"({format_coverage(typed_cov.get('opencode'))}): its sessions are unclear")
    if coverage_state(typed_cov.get("store")) != "ok":
        readable = False
        hold_codes.add("live_sessions_unclear")
        notes.append(f"Room store coverage is not ok ({format_coverage(typed_cov.get('store'))}): sessions are unclear")
    if coverage_state(typed_cov.get("workflowy")) in ("silent", "unknown"):
        readable = False
        hold_codes.add("live_sessions_unclear")
        notes.append(f"Room Workflowy coverage is not readable "
                     f"({format_coverage(typed_cov.get('workflowy'))}): sessions are unclear")
    if coverage_state(typed_cov.get("index")) in ("absent", "not_indexed"):
        readable = False
        hold_codes.add("live_sessions_unclear")
        notes.append(f"Room index coverage is not available "
                     f"({format_coverage(typed_cov.get('index'))}): sessions are unclear")
    if coverage_state(typed_cov.get("linked")) in ("silent", "stale"):
        readable = False
        hold_codes.add("live_sessions_unclear")
        notes.append(f"Room linked coverage is not current ({format_coverage(typed_cov.get('linked'))}): "
                     "sessions are unclear")
    if keeper.get("present") is False or keeper.get("stale") is True:
        readable = False
        hold_codes.add("live_sessions_unclear")
        notes.append(f"the keeper's duty watch is not current (present={keeper.get('present')}, "
                     f"stale={keeper.get('stale')}): sessions are unclear")
    if host_dur.get("status") == "unhealthy":
        readable = False
        hold_codes.add("live_sessions_unclear")
        notes.append("the host durability is unhealthy: sessions are unclear")

    for sid in not_found_sids:
        if readable:  # a clean, complete Room proves the session ended; a degraded one cannot say
            room_items[sid] = {"id": sid, "backend": backend_of(sid), "state": "ended", "phase": "gone",
                               "socket_occupied": False,
                               "assessment": {"observation": {"status": "current"},
                                              "diagnostics": {"codes": []},
                                              "work": {"settlement_blockers": []}}}
        else:
            room_items[sid] = {"id": sid, "backend": backend_of(sid), "state": "unknown", "phase": "unknown"}

    for sid, data in room_items.items():
        if data.get("kind") == "manager" or str(data.get("role") or "").lower() == "manager":
            continue
        backend = backend_of(sid, data)
        assessment = data.get("assessment") or {}
        obs = assessment.get("observation") or {}
        work = assessment.get("work") or {}
        diag = assessment.get("diagnostics") or {}
        diag_codes = {c["code"] if isinstance(c, dict) else str(c) for c in (diag.get("codes") or ())
                      if (isinstance(c, dict) and c.get("code")) or isinstance(c, str)}
        blocker_codes = {b["code"] if isinstance(b, dict) else str(b)
                         for b in (work.get("settlement_blockers") or ())
                         if (isinstance(b, dict) and b.get("code")) or isinstance(b, str)}
        if (backend in silent_backends or backend in degraded_backends or data.get("state") == "unknown"
                or data.get("phase") == "unknown" or obs.get("status") != "current"):
            live, why = True, "unclear (Room state unknown — cannot verify)"
        else:
            fault_hits = diag_codes & SESSION_DURABILITY_CODES
            if fault_hits:  # CF-20: a durability fault always precedes ended/gone, whatever end_reason says
                live, why = True, f"unclear (durability fault: {', '.join(sorted(fault_hits))})"
            elif ((data.get("state") == "ended" or data.get("phase") == "gone")
                  and data.get("socket_occupied") is not True):
                live, why = False, "landed, nothing pending"
            elif (data.get("phase") in ("starting", "running") or data.get("turn_live") is True
                  or "turn_in_progress" in blocker_codes):
                live, why = True, "turn running"
            elif "pending_inputs" in blocker_codes:
                live, why = True, "input unanswered"
            elif data.get("phase") == "recovering" or "recovery" in blocker_codes:
                live, why = True, "recovery pending"
            elif (data.get("phase") == "waiting" or sid in watch_wait_ids
                  or bool(blocker_codes & {"work_running", "wake_pending", "retry", "not_native_idle",
                                           "episode_open", "watched"})):
                live, why = True, "background work pending"
            elif (data.get("socket_occupied") is True
                  or bool(blocker_codes & {"turn_unknown", "episode_unknown", "work_unknown", "wake_unknown",
                                           "observation_unknown"})):
                live, why = True, "unclear (socket occupied or work coverage incomplete)"
            else:
                live, why = False, "landed, nothing pending"
        out.append({"id": sid, "backend": backend, "role": data.get("role") or data.get("kind"),
                    "socket": data.get("socket"), "live": live, "why": why})
    return {"readable": readable, "sessions": out, "notes": notes, "hold_codes": hold_codes}


def daemon_handle(token):
    """The daemon's spelling of a recorded handle: UUID-shaped stays, any AP form becomes `[ap:CORE]`."""
    value = str(token).strip().strip("`'\"")
    if re.fullmatch(r"[a-f0-9]{8,}(?:-[a-f0-9]+)*", value, re.I):
        return value
    return "[ap:" + re.sub(r"^(?:\[ap:|ap:|\[)|\]$", "", value, flags=re.I).upper() + "]"


# @beacon[
#   id=oc-freeze@live_sockets,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=One reading of where live sessions write, for the cut's §6.2 item 4 and the sweep's live-socket gate: each live session's recorded socket, in whatever form it was recorded ([ap:CORE] in any case, ap:CORE, an 8-hex or full UUID), resolved to a node id through the program's inventory, else asked of the daemon (node.ancestors, a read). A socket that resolves nowhere or to several nodes is unclear, and unclear holds (A-3).,
# ]
async def live_sockets(wf, live, rows):
    """{'ids': {node id: [session, …]}, 'unresolved': [{'session', 'socket', 'why'}]} for the live sessions of
    `live` (live_sessions) that record a socket. A node the inventory lacks resolves through the daemon: wherever
    it is, it protects only its own subtree (socket_overlap), so a node outside the program protects nothing in it."""
    from oc_archive_inventory import HandleIndex
    index = HandleIndex(rows)
    out = {"ids": {}, "unresolved": []}
    for session in (live or {}).get("sessions") or ():
        socket = session.get("socket")
        if not session.get("live") or not socket:
            continue
        token = str(socket).strip().strip("`'\"")
        found = index.candidates(daemon_handle(token)) or index.candidates(token)
        if len(found) > 1:
            out["unresolved"].append({"session": session.get("id"), "socket": socket,
                                      "why": f"names {len(found)} nodes of the program"})
            continue
        if not found:
            try:
                reply = json.loads(await wf.call("node", "ancestors", {"node_handle": daemon_handle(token),
                                                                       "detail": "full", "metrics": False,
                                                                       "markers": False}))
            except Exception as error:  # noqa: BLE001 - an unread socket is unclear
                reply = {"error": str(error)[:160]}
            chain = reply.get("rows") if isinstance(reply, dict) and reply.get("success") else None
            if not chain or not chain[-1].get("id"):
                why = (reply.get("error") or {}).get("message") if isinstance(reply.get("error"), dict) else reply.get("error")
                out["unresolved"].append({"session": session.get("id"), "socket": socket,
                                          "why": f"resolves to no node ({str(why or 'no answer')[:120]})"})
                continue
            found = [str(chain[-1]["id"])]
        out["ids"].setdefault(found[0], []).append(session)
    return out


# @beacon[
#   id=oc-freeze@socket_overlap,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=CF-21 (MasterSpec §6.2(4) and §7.3, rev 5): the one reading of overlap with a live or unclear session's socket subtree, shared by the sweep's gate and the cut's ripeness at plan time and in the per-move recheck. A socket inside the candidate's subtree (the candidate is that socket or encloses it) and a socket above it (the candidate lies beneath that socket) both overlap; a sibling does not. Unresolved and unreadable readings keep their own whole-program holds.,
# ]
def socket_overlap(sockets, members, above=()):
    """[(where, node, session)] for live_sockets' `sockets`: 'inside' for a socket in `members` (the candidate's own
    subtree, itself included), 'above' for one in `above` (the nodes between the candidate and the program root,
    the root included). Empty when the candidate and every live socket's subtree are disjoint."""
    ids = (sockets or {}).get("ids") or {}
    found = []
    for where, nodes in (("inside", members), ("above", above)):
        for node in sorted(set(ids) & set(nodes or ())):
            found.extend((where, node, session) for session in ids[node])
    return found


async def read_rows(wf, program):
    """The program's inventory: one complete scry, read the way the cut reads it (ids, parents, names, tags, times)."""
    from oc_archive_cut import scry_source  # the cut owns the scry transport and its file cleanup
    from oc_archive_inventory import inventory_from_scry
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            reply, terrain, _output = await scry_source(wf, program)
    finally:
        for line in buf.getvalue().splitlines():
            if line.startswith("WARN:") and not line.startswith("WARN: keystone identification"):
                print(line, file=sys.stderr)
    inventory = inventory_from_scry(reply, terrain=terrain)
    return inventory["root"], inventory["rows"]


# ---------------------------------------------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------------------------------------------


def report(verb, reply, out=print):
    """Print what the daemon answered; 0 when it succeeded, 1 otherwise."""
    if reply.get("error"):
        error = reply["error"]
        out(f"⛔ node.{verb}: {error.get('code')}: {error.get('message')}")
        return 1
    detail = reply.get("detail") if isinstance(reply.get("detail"), dict) else reply
    for row in detail.get("frozen") or []:
        out(f"❄️ frozen {row.get('handle')} → {row.get('ap_id') or row.get('root')}"
            + (" (already frozen)" if row.get("already") else "")
            + (f" · {row['node_count']} nodes" if row.get("node_count") is not None else "")
            + (f" · at {row['frozen_at']}" if row.get("frozen_at") else "")
            + ("" if row.get("registered", True) else " · NOT registered: the mark stands, the next refresh adopts it"))
    for row in detail.get("thawed") or []:
        out(f"💧 unfrozen {row.get('handle')} → {row.get('root')}"
            + ("" if row.get("mark_removed", True) else " (no mark was on the page)")
            + ("" if row.get("registered", True) else " · thaw NOT registered"))
    for key, word in (("pinned", "📌 pinned"), ("unpinned", "unpinned")):
        for row in detail.get(key) or []:
            out(f"{word} {row.get('handle')} → {row.get('node')}" + (" (already)" if row.get("already") else ""))
    for row in detail.get("refused") or []:
        roots = row.get("frozen_roots") or row.get("pins")
        out(f"⛔ refused {row.get('handle')}: {row.get('reason')}: {row.get('detail')}"
            + (f" ({', '.join(map(str, roots))})" if roots else ""))
    if reply.get("event"):
        out(f"📝 {reply['event']} recorded for {reply.get('program')} at {reply.get('at')}")
    return 0 if reply.get("success") is True else 1


def _when(value, zone):
    t = _epoch(value)
    return datetime.fromtimestamp(t, ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M") if t is not None else "—"


# @beacon[
#   id=oc-freeze@frozen_report,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=oc.sh frozen "[ap:PROG]": every frozen root of the program (registered or only marked, contested or not) with the complete work days it has waited of W (§5.4), its pins and release, and the work-day evidence (journal lines counted and excluded by reason). Pure read.,
# ]
async def frozen_report(wf, program, *, now=None):
    """The listing's data: {'program', 'settings', 'roots': [...], 'pins', 'release', 'work', 'problems'}."""
    root, rows = await read_rows(wf, program)
    facts = await program_facts(wf, program, rows, root["id"])
    zone, need = facts["settings"]["day_zone"], facts["settings"]["window_work_days"]
    days = (facts["work"] or {}).get("days")
    roots = []
    for entry in facts["roots"]:
        at = _epoch(entry.get("frozen_at"))
        roots.append({**entry, "waited": waited(at, days, zone=zone, now=now) if at is not None and days is not None
                      else None, "window": need})
    return {"program": program, "title": title(root), "root": root["id"], "settings": facts["settings"],
            "roots": roots, "pins": facts["pins"], "release": facts["release"], "work": facts["work"],
            "problems": facts["problems"]}


DEFAULT_FROZEN_RIPE_SHOW = 20
DEFAULT_FROZEN_WAITING_SHOW = 10


def _dedup_title(handle, raw_title, *, limit=90):
    text = str(raw_title or "").strip()
    if handle and text.startswith(str(handle)):
        text = text[len(str(handle)):].lstrip()
    if limit and len(text) > limit:
        text = text[:limit - 1] + "…"
    return text


def _format_frozen_row(row, zone, need):
    state = []
    if row.get("unmarked"):
        state.append("registered, mark missing")
    elif not row.get("registered", True):
        state.append("marked, not registered")
    if row.get("contested"):
        contest = row.get("contest") or {}
        state.append(f"contested ({contest.get('event')} {contest.get('at')}: {contest.get('verb') or ''})")
    handle = row.get("handle") or row.get("root")
    label = _dedup_title(handle, row.get("title"))
    waited_text = "unknown" if row.get("waited") is None else f"{row['waited']}/{need}"
    ref = row.get("basis_ref")
    ref_text = f", ref {ref}" if ref and ref != handle else ""
    head = f"{handle} {label}" if label else str(handle)
    return (f"   {head} · frozen {_when(row.get('frozen_at'), zone)}"
            f" ({row.get('basis') or '—'}, by {row.get('by') or '—'}{ref_text}) · waited {waited_text} work days"
            + (" · " + "; ".join(state) if state else ""))


def print_frozen(data, out=print, *, show_all=False):
    zone, need = data["settings"]["day_zone"], data["settings"]["window_work_days"]
    out(f"❄️ Frozen · {data['title']} · {data['program']}")
    out(f"   window: {need} complete work days after the freeze day (zone {zone}; today never counts)")
    roots = data["roots"]
    if not roots:
        out("   no frozen roots")
    else:
        def _is_anomaly(r):
            return bool(r.get("contested") or r.get("unmarked") or not r.get("registered", True)
                        or r.get("waited") is None)

        anomalies = [r for r in roots if _is_anomaly(r)]
        normal = [r for r in roots if not _is_anomaly(r)]
        ripe = sorted((r for r in normal if r["waited"] >= need),
                      key=lambda r: (-r["waited"], str(r.get("frozen_at") or ""), str(r.get("handle") or r.get("root") or "")))
        waiting = sorted((r for r in normal if r["waited"] < need),
                         key=lambda r: (-r["waited"], str(r.get("frozen_at") or ""), str(r.get("handle") or r.get("root") or "")))
        wait_bins = Counter(r["waited"] for r in waiting)
        wait_detail = (" (" + ", ".join(f"{n} at {d}/{need}" for d, n in sorted(wait_bins.items(), reverse=True)) + ")"
                       if wait_bins else "")
        parts = [f"{len(roots)} total", f"{len(ripe)} ripe (≥{need} work days)", f"{len(waiting)} waiting{wait_detail}"]
        if anomalies:
            parts.append(f"{len(anomalies)} need attention")
        out("   roots: " + " · ".join(parts))
        if show_all:
            for row in (*anomalies, *ripe, *waiting):
                out(_format_frozen_row(row, zone, need))
        else:
            for row in anomalies:
                out(_format_frozen_row(row, zone, need))
            shown_ripe, ripe_cap = cap_list(ripe, DEFAULT_FROZEN_RIPE_SHOW, flag="--all", noun="ripe roots")
            for row in shown_ripe:
                out(_format_frozen_row(row, zone, need))
            if ripe_cap:
                out(f"   {ripe_cap}")
            if waiting:
                if ripe:
                    out(f"   {cap_line(len(waiting), flag='--all', noun='waiting roots')}")
                else:
                    shown_wait, wait_cap = cap_list(waiting, DEFAULT_FROZEN_WAITING_SHOW,
                                                    flag="--all", noun="waiting roots")
                    for row in shown_wait:
                        out(_format_frozen_row(row, zone, need))
                    if wait_cap:
                        out(f"   {wait_cap}")
    for row in data["pins"] or []:
        handle = row.get("handle") or row.get("node")
        label = _dedup_title(handle, row.get("title"), limit=0)
        out(f"   📌 {handle} {label}" if label else f"   📌 {handle}")
    release = data.get("release") or {}
    out("   release: " + (f"{'released' if release.get('released') else 'revoked'} {release.get('at')} by "
                         f"{release.get('by')} ({release.get('reason')})" if release else "none"))
    work = data.get("work")
    if work is not None:
        excluded = ", ".join(f"{k} {v}" for k, v in sorted(work["excluded"].items())) or "none"
        out(f"   work days: {', '.join(work['days']) or 'none'} · journal {work['lines']} lines, "
            f"{work['counted']} work writes; not work: {excluded}")
    for problem in data["problems"]:
        out(f"   ⚠️ {problem}")


def default_by(command):
    try:
        from oc_launch import launched_by
        who = launched_by()
    except Exception:  # noqa: BLE001 - only a stamp
        who = None
    return who or f"oc.sh {command}"


# @beacon[
#   id=oc-freeze@release_reply,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Adapts Release and Revoke release to the existing seal Reply and write-class contract: one final JSON line for the App's one queue, including daemon refusals, unavailable verbs and lost replies. It creates no release store and changes no archive rule.,
# ]
def release_reply(args, *, daemon_reply=None, error=None):
    """Use the seal queue's existing reply owner, not a second JSON contract."""
    from oc_seal import Reply, Refusal, write_class
    core = re.fullmatch(r"(?:\[ap:)?([A-Z0-9]{6})\]?", args.program)
    reply = Reply("release_revoke" if args.revoke else "release", core[1] if core else args.program,
                  args.via or "manager", True, getattr(args, "_json_out", None))
    if error is not None:
        cls = "unavailable" if isinstance(error, FreezeUnavailable) else write_class(error, lost=True)
        return reply.refuse(Refusal(cls, f"Release was not confirmed: {error}"))
    if daemon_reply.get("success") is True:
        return reply.done("release_revoked" if args.revoke else "released",
                          "Release revoked for pages that have not moved." if args.revoke else
                          "Release recorded. Already-frozen pages may leave after the two-day grace when an archive runs.")
    detail = daemon_reply.get("detail") or daemon_reply
    message = json.dumps(daemon_reply.get("error") or detail, ensure_ascii=False)
    return reply.refuse(Refusal(write_class(daemon_reply), f"Release was refused: {message}"))


def parser():
    p = argparse.ArgumentParser(prog="oc.sh freeze | unfreeze | frozen | pin | unpin | release",
                                description="The frozen state (MasterSpec [ap:NMAS6N] §4, §5.5, §7.1, §8.1): each "
                                            "command prints what the daemon answered.")
    sub = p.add_subparsers(dest="command", required=True)
    f = sub.add_parser("freeze", help="mark finished pages #frozen: every write to them is then refused")
    f.add_argument("handles", nargs="+")
    f.add_argument("--basis", required=True,
                   help="why, as a short code: accepted_final, behind_prefix, accepted, locked_lineage, write_once, backfill …")
    f.add_argument("--basis-ref", help="the handle of the record the freeze rests on")
    f.add_argument("--by", help="who freezes (default: the calling session)")
    for name, text in (("unfreeze", "reopen pages whose work continues (only pages you own and still work)"),
                       ("pin", "mark pages that will still be written: a pinned page cannot be frozen"),
                       ("unpin", "remove pins")):
        s = sub.add_parser(name, help=text)
        s.add_argument("handles", nargs="+")
        prose_flag(s, "--reason", required=True, help="why, in your own words")
        s.add_argument("--by", help="who (default: the calling session)")
    fr = sub.add_parser("frozen", help="summarize a program's frozen roots (ripe vs waiting, top 20 ripe; --all for every root)")
    fr.add_argument("program")
    fr.add_argument("--all", action="store_true", help="list every frozen root without capping")
    fr.add_argument("--json", action="store_true")
    r = sub.add_parser("release", help="Dan's word only: let a program that is not running empty after the grace")
    r.add_argument("program")
    r.add_argument("--by", required=True, help="Dan, or the Manager on his standing word")
    prose_flag(r, "--reason", required=True, help="Dan's word, and where it was said")
    r.add_argument("--revoke", action="store_true", help="revoke the release for whatever has not moved")
    r.add_argument("--via", choices=["app:phone", "app:desktop"],
                   help="record the Manager App's device alongside --by")
    r.add_argument("--json", action="store_true", help="one seal-queue JSON reply on stdout; transcript on stderr")
    return p


# @beacon[
#   id=oc-freeze@run,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The commands behind oc.sh freeze | unfreeze | frozen | pin | unpin | release: frozen prints group counts (ripe vs waiting), anomalies, and top 20 ripe roots via oc_common.cap_list (--all lists every root; --json keeps full data); release also accepts bare program cores, stamps its App device beside --by and uses the seal queue's JSON reply when requested. freeze refuses, before the call, a program's Working-notes, Doctrine-pointers or Conductor-history placement (§4.1 rev 2); a daemon without the verbs is named and nothing is changed.,
# ]
async def run(args, wf):
    if args.command == "frozen":
        data = await frozen_report(wf, args.program)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        else:
            print_frozen(data, show_all=bool(getattr(args, "all", False)))
        return 0 if not data["problems"] else 1
    if args.command == "release":
        program = f"[ap:{args.program}]" if re.fullmatch(r"[A-Z0-9]{6}", args.program) else args.program
        by = f"{args.by} via {args.via}" if args.via else args.by
        try:
            answer = await release(wf, program, by=by, reason=args.reason, revoke=args.revoke)
        except Exception as error:
            if args.json:
                return release_reply(args, error=error)
            raise
        if args.json:
            return release_reply(args, daemon_reply=answer)
        return report("freeze.release_revoked" if args.revoke else "freeze.release",
                      answer)
    by = args.by or default_by(args.command)
    if args.command == "freeze":
        handles, code = [], 0
        for handle in args.handles:
            place = await placement(wf, handle)
            if place:
                print(f"⛔ refused {handle}: placement: a program's {place} container is never frozen "
                      "(§4.1, §9.3); freeze the finished pages inside it instead")
                code = 1
            else:
                handles.append(handle)
        if not handles:
            return code
        return max(code, report("freeze", await freeze(wf, handles, basis=args.basis, basis_ref=args.basis_ref, by=by)))
    if args.command == "unfreeze":
        return report("unfreeze", await unfreeze(wf, args.handles, reason=args.reason, by=by))
    return report(args.command, await pin(wf, args.handles, reason=args.reason, by=by, unpin=args.command == "unpin"))


async def _main(args):
    from oc_common import WorkflowyHTTP
    async with WorkflowyHTTP() as wf:
        return await run(args, wf)


def main(argv=None):
    args = parser().parse_args(argv)
    release_json = args.command == "release" and args.json
    if release_json:
        args._json_out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr) if release_json else contextlib.nullcontext():
        try:
            return asyncio.run(_main(args))
        except FreezeUnavailable as error:
            if release_json:
                return release_reply(args, error=error)
            print(f"oc.sh {args.command}: {error} (it arrives with Dan's attended daemon restart); nothing was changed.",
                  file=sys.stderr)
            return 1
        except Exception as error:  # noqa: BLE001
            if release_json:
                return release_reply(args, error=error)
            print(f"oc.sh {args.command}: {error}", file=sys.stderr)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
