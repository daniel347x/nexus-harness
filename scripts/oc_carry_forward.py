#!/usr/bin/env python3
"""carry_forward: move the live work out of old Manager Sessions, then archive those sessions to one file.

    oc.sh carry_forward --from ‹container or one session Dock› --to ‹current primary's Dock›   dry run: the plan
    oc.sh carry_forward --from … --to … --apply                                               do that plan
    oc.sh carry_forward … --forward "[ap:X]"     (repeatable) also move this root or page forward

The dry run prints one combined plan and writes nothing in Workflowy: every program root under --from with its
session and size, on one of two lists, each with its reason, plus totals. It opens with the 🚩 red flags: every
program root of 4 MiB or more (oc_archive_alerts.LARGE_BYTES, the peek's tree size) that moves forward while the
newest whole daily run held it, failed on it or cut little from it (the daily's own still-large rule), or never
planned it; each is a failure to archive the Manager looks into, as the daily's notice names it.
  Moves forward (into one container created inside --to; every handle unchanged): every root that is live or may be
  continued (not Finished, a session that may be live, owing Dan anything but its seal, a Keep mark, an owed quick
  follow-up, or a Residue line outside its 🧵 session records pointing at or into it), every root it cannot judge,
  every page such a Residue line points at, the external keep-list targets of the programs moving forward, and the
  newest 🔖 curation checkpoint when it is in the block.
  Archived with the block: everything else, finished programs (done, only awaiting a seal) included, on the Board or
  not (marked ⚠️ when the Board follows them): they can still be sealed from the Manager App, never resumed.

--apply needs a dry run of the same --from in the last 24 hours and stops when a node that dry run planned to move
would now be archived, or a root it never showed would be. Then, in order: never within an hour before the daily's
19:00 UTC slot or while it runs, never while a Seal all is queued or running, the daily's own cut lock held
(/tmp/oc_archive_cut.lock), the current primary read again; the moves (each read live first: gone or already moved
is normal); then, holding the block's programs' seal locks, one verified export of the block into a private folder,
installed in the Manager Library's workflowy/ folder under a new name (never replacing a file) and its records checked
again; one system.cache.refresh; a second export compared with the first, so an edit between export and delete stops
the run with nothing deleted; node.delete; system.archives.list. One receipt per run in
~/.local/state/opencode-companion/archive/carry/; each move row keeps the root's clock from before the move
(modified_before) and when it moved (moved_at), because Workflowy stamps a moved node's modifiedAt and the daily's
two-quiet-days seal must not read the move as activity. A re-run after any interruption finishes the job.

Exit 0 planned, done or nothing left to do · 1 stopped (a refusal or a failure, said plainly with who fixes it; nothing
is deleted unless the output says so) · 2 not now (the cut lock is held, a Seal all is queued or running, or the
daily's slot is near or running): nothing done.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from contextlib import AsyncExitStack, contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

import anchor_ids
import manager_session_ids
import nexus_adapter
import oc_archive_alerts as alerts
import oc_archive_cut as cut
import oc_archive_sealed as sealed
import oc_freeze
from oc_archive_inventory import HandleIndex, decode_record, handle_tokens, subtree_ids
from oc_common import MANAGER_SESSIONS_DOCK, SUB_SESSIONS_CONTAINER, find_yaml_key, note_json, program_short_name
import oc_seal as seal
import oc_seal_ledger as ledger
import oc_seal_status as status
from oc_registry import state_record

ARCHIVES_DOCK = "e48fa9bb-0230-417b-990a-d23bf73b18d8"   # ARCHIVES (local Dock in Manager Sessions)
RESIDUE = "[ap:3J7T4A]"                                   # 📌 RESIDUE, the Manager's live agenda
WHO_FIXES = "The Manager fixes this (Dan's standing ruling [ap:G5MLJR])."
HINT = "This is a hint. It might not be correct."
DRY_RUN_HOURS = 24
WINDOW = timedelta(hours=1)                               # never start --apply this close to the daily's slot
SLOT_UTC_HOUR = 19
CHECKPOINT = re.compile(r"🔖\s*curated\s*·\s*(\d{4}-\d{2}-\d{2})")
RECORD_LINE = re.compile(r"^\s*(?:[-*+]\s+)?(?:\*\*)?\s*🧵")
SEAL_ONLY = re.compile(r"^\W*(?:dan\s*[:—–-]\s*)?(?:please\s+)?(?:the\s+)?seal(?:\s+it)?"
                       r"(?:\s*[,—–-]?\s*(?:in|from)\s+the\s+(?:manager\s+)?app)?(?:\s*\([^()]*\))?\W*$", re.I)
TETHER = re.compile(r"\btether\s+(\[ap:[A-Z0-9]{6}\]|`?[a-f0-9]{8}`?)", re.I)
UUID_HEX = re.compile(r"(?<![\w-])[a-f0-9]{8}(?:-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})?(?![\w-])")


class Stop(RuntimeError):
    """Stop the whole run with a plain message; `code` 1 = stopped, 2 = not now."""

    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


# ----------------------------------------------------------------------------- small helpers

def size(n):
    n = n or 0
    return f"{n / 1048576:.1f} MiB" if n >= 1048576 else f"{n / 1024:.1f} KiB"


def short(ident):
    return (ident or "")[:8]


def raw_bytes(row):
    return len((row.get("name") or "").encode("utf-8")) + len((row.get("note") or "").encode("utf-8"))


def read_export(path):
    """One export file's records document through nexus_adapter, which is the only decoder of the format."""
    try:
        export = nexus_adapter.read_archive_export(path)
    except nexus_adapter.NexusAdapterError as error:
        raise Stop(f"the archive export {path} cannot be read ({error})") from None
    return {"archive": export.archive, "nodes": export.nodes}


def session_of(title):
    """('274', None) / ('314', 'a') for a session Dock's title (tags and AP-ID already off), else None."""
    found = manager_session_ids.extract_from_dock_name(title or "")
    return (str(found.ordinal), found.sub_ordinal or None) if found else None


def session_label(title):
    found = session_of(title)
    return f"{found[0]}-{found[1]}" if found and found[1] else (found[0] if found else "?")


def receipt_dir():
    return cut.ledger_path().parent / "carry"


def daily_dir():
    """The daily's receipts (oc_archive_daily.report_dir)."""
    return cut.ledger_path().parent / "daily"


def library_folder():
    return Path(cut.oc_history_settings.load().library_dir) / "workflowy"


def lock_paths():
    """The daily's cut lock (its system unit sets no TMPDIR) and, when this shell's differs, that one too."""
    return list(dict.fromkeys(["/tmp/oc_archive_cut.lock", f"{tempfile.gettempdir()}/oc_archive_cut.lock"]))


@contextmanager
def cut_locks(paths, probe=False):
    """Hold every path non-blocking; a held one raises Stop(code 2). probe=True releases at once."""
    handles = []
    try:
        for path in paths:
            handle = open(path, "a")
            handles.append(handle)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Stop(f"another archive run holds {path} (the daily archive or an archive_cut --apply): nothing "
                           "done; run again when it has finished", 2) from None
        yield
    finally:
        for handle in handles:
            handle.close()


def seal_all_busy():
    """Entries queued or running in the engine's Seal Queue (Seal all and single presses alike); an unmigrated or
    unreadable store is a Stop, never 'idle'."""
    import sqlite3
    from engine.room import Room
    from engine.store import StoreError
    room = None
    try:
        try:
            room = Room.open()
        except (StoreError, sqlite3.Error, OSError) as error:
            raise Stop(f"the engine seal queue cannot be read ({error}): cannot tell whether a Seal all is "
                       f"running. {WHO_FIXES}") from None
        entries, cursor = [], None
        while True:
            answer = room.seal_queue(active_only=True, cursor=cursor)
            if not answer.get("ok"):
                problem = answer.get("error") or {}
                raise Stop(f"the engine seal queue is unavailable ({problem.get('code')}: "
                           f"{problem.get('message')}): cannot tell whether a Seal all is running. {WHO_FIXES}")
            entries.extend(answer.get("items") or [])
            if not answer.get("has_more") or not answer.get("next_cursor"):
                return entries
            cursor = answer["next_cursor"]
    finally:
        if room is not None:
            room.store.close()


def slot_state():
    import oc_archive_schedule
    path = oc_archive_schedule.schedule_dir() / "slot.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def service_active():
    try:
        import subprocess
        done = subprocess.run(["systemctl", "is-active", "oc-archive-daily.service"], capture_output=True, text=True,
                              timeout=20, stdin=subprocess.DEVNULL)
        return done.stdout.strip() in ("active", "activating")
    except (OSError, ValueError):
        return False


def window_problem(now, slot=None, active=False):
    """Why --apply must not start now (the daily's 19:00 UTC slot), or None."""
    if active or (slot or {}).get("running"):
        return "the daily archive is running now"
    today = now.date()
    start = datetime(today.year, today.month, today.day, SLOT_UTC_HOUR, tzinfo=timezone.utc)
    try:
        due = datetime.fromisoformat(str((slot or {})["next_due"])).date()
    except (KeyError, ValueError, TypeError):
        due = None
    if due is None:
        if start - WINDOW <= now < start + timedelta(hours=3):
            return "the daily slot's state is unreadable and its 19:00 UTC run is near or may be running"
        return None
    if due > today:
        return None   # today's slot has run; tomorrow's is more than an hour away until tomorrow
    if now >= start - WINDOW:
        return (f"the daily archive's {start:%H:%M} UTC slot has not run yet today; start at least an hour before it "
                "or after it has finished")
    return None


# ----------------------------------------------------------------------------- the block

class Block:
    """The export's records of --from, indexed: parents, children, sizes, session Docks and roots."""

    def __init__(self, records, from_id):
        # The export reader answers a mapping (sealed.records_of); a plain list of records is
        # indexed here too, so one entry point serves both shapes.
        if not isinstance(records, dict):
            records = {row['id']: row for row in records}
        self.records, self.from_id = records, from_id
        self.children = defaultdict(list)
        for ident, row in records.items():
            self.children[sealed.parent_id(row)].append(ident)
        self.bytes, self.count = {}, {}
        for ident in reversed(list(subtree_ids(from_id, self.children))):
            self.bytes[ident] = raw_bytes(records[ident]) + sum(self.bytes[k] for k in self.children[ident])
            self.count[ident] = 1 + sum(self.count[k] for k in self.children[ident])
        self.index = HandleIndex(list(records.values()))

    def title(self, ident):
        return sealed.title_of(self.records[ident])

    def parent(self, ident):
        parent = sealed.parent_id(self.records[ident])
        return parent if parent in self.records else None

    def chain(self, ident):
        """ident and its ancestors inside the block, nearest first."""
        out = []
        while ident is not None:
            out.append(ident)
            ident = self.parent(ident)
        return out

    def session(self, ident):
        for node in self.chain(ident):
            if session_of(self.title(node)):
                return session_label(self.title(node))
        return "?"

    def is_session(self, ident):
        return ident == self.from_id or session_of(self.title(ident)) is not None

    def resolve(self, handle):
        row = self.index.resolve(handle)
        return row["id"] if row else None


def find_roots(block, known):
    """Program roots: a #prog-root name, a parseable program_interface in the note, or a known program core."""
    roots = {}
    for ident, row in block.records.items():
        if block.is_session(ident):
            continue
        core = sealed.core_of(row)
        note = status.unescape(row.get("note"))
        tagged = bool(sealed.root_tag_pattern().search(sealed.name_of(row)))
        interface = "program_interface" in note and status.parse_root(note)["program"]
        if tagged or interface or (core and core in known):
            roots[ident] = {"core": core, "tagged": tagged, "interface": bool(interface)}
    return roots


def cited_lines(note):
    """[(line number, text, is a 🧵 session-record line, handles)] for every line citing a handle."""
    out = []
    for number, line in enumerate(status.unescape(note).splitlines(), 1):
        handles = list(anchor_ids.find_ap_citations(line)) + UUID_HEX.findall(line)
        if handles:
            out.append((number, line.strip(), bool(RECORD_LINE.match(line)), list(dict.fromkeys(handles))))
    return out


def seal_only(item):
    return bool(SEAL_ONLY.match(str(item or "").strip()))


def keep_targets(block, root_id):
    """The live ConductorState's keep_writable handles (MasterSpec §9.2: the root's program_interface.state pointer,
    else the one root child titled `⚙️ ConductorState ·`; never another page) → (ids, problem or None)."""
    def row(identifier, parent):
        record = block.records[identifier]
        return {**record, "id": identifier, "parent_id": parent, "name": status.unescape(record.get("name")),
                "note": status.unescape(record.get("note"))}
    record = state_record(row(root_id, None), [row(c, root_id) for c in block.children[root_id]])
    state = record["state"]
    if isinstance(state, dict):
        keep = state.get("keep_writable")
        nodes = keep.get("nodes") if isinstance(keep, dict) else None
        if not isinstance(nodes, list):
            return [], None
        ids = [block.resolve(token) for token in handle_tokens(nodes, block.index.ap)]
        return [i for i in ids if i], None
    if record["node"] is not None:
        return [], "its ConductorState does not parse: its external write targets are unknown (none moved for it)"
    if record["error"]:
        return [], f"its ConductorState cannot be found ({record['error']}): its external write targets are unknown (none moved for it)"
    return [], None


# ----------------------------------------------------------------------------- the plan

# @beacon[
#   id=oc-carry-forward@Planner,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The carry_forward plan from one witness export: roots by #prog-root, program_interface or a known core; forward when not Finished, owing anything but the seal, Keep-marked, a quick follow-up owed, a session possibly live, Residue (outside 🧵 record lines) pointing at or into it, or unjudgeable; pages Residue cites, Board-named tethers, keep-list targets and the newest checkpoint follow; everything else archives (Board-followed marked).,
# ]
class Planner:
    """Judge every root and page of the block; the result is one plan dictionary (also the receipt's core)."""

    def __init__(self, wf, block, *, primary, to_id, forward=(), checkpoint_outside=None, residue="", board="",
                 known=(), sealed_cores=(), cards=None, marks=None, live_check=None):
        self.wf, self.block, self.primary, self.to_id = wf, block, primary, to_id
        self.forward_handles, self.checkpoint_outside = list(forward), checkpoint_outside
        self.residue, self.board = residue, board
        self.known, self.sealed_cores = set(known), set(sealed_cores)
        self.cards, self.marks = cards or {}, marks or {}
        self.live_check = live_check
        self.roots = {}
        self.side, self.reasons, self.board_marks, self.notes = {}, defaultdict(list), set(), []

    def nearest_root(self, ident):
        return next((node for node in self.block.chain(ident) if node in self.roots), None)

    def promote(self, ident, reason):
        """Move a node forward: its nearest enclosing root, or the page itself; never a session Dock."""
        if self.block.is_session(ident):
            self.notes.append(f"{reason}: it names the session Dock {self.block.title(ident)} itself; not moved")
            return
        target = self.nearest_root(ident) or ident
        self.side[target] = "forward"
        self.reasons[target].append(reason)

    async def judge_root(self, ident):
        info, row = self.roots[ident], self.block.records[ident]
        core = info["core"]
        if not core:
            return "forward", ["unsure: a program root with no AP-ID, so its records cannot be read"]
        note = status.unescape(row.get("note"))
        parsed = status.parse_root(note)
        card = self.cards.get(core)
        # Dan's Keep holds a program: it moves forward even with its seal in force (A3/§6.3).
        kept = (self.marks.get(f"program:{core}") or {}).get("mark") == "keep"
        if core in self.sealed_cores:
            return ("forward", ["a Keep mark"]) if kept else ("archive", ["sealed"])
        try:
            state, why = await status.sealed_now(core, note, self.wf.read_note)
        except Exception as error:  # noqa: BLE001
            return "forward", [f"unsure: its seal could not be read ({sealed.error_line(error)[:160]})"]
        if state == "sealed":
            return ("forward", ["a Keep mark"]) if kept else ("archive", [f"sealed ({why})"])
        if state == "unknown":
            return "forward", [f"unsure: {why}"]
        # Dan's pause (U03 §6.5): never archived as finished; like a Keep it moves forward. The typed engine store
        # decides first, and only a program holding a typed pause row asks Program Core fresh; an answer it cannot give
        # counts as in force (oc_seal_status.pause_hold, §5.4)
        paused = await status.pause_hold(core, note)
        if paused:
            return "forward", [paused["why"]]
        word = status.status_word(parsed if parsed["program"] else None, card, None)
        if word != status.FINISHED:
            return "forward", [f"not Finished: {word}"]
        reasons = []
        owed = ((card or {}).get("owed") or {}).get("items") or []
        others = [item for item in owed if not seal_only(item)]
        if others:
            reasons.append("owes Dan: " + "; ".join(str(i) for i in others))
        if (self.marks.get(f"program:{core}") or {}).get("mark") == "keep":
            reasons.append("a Keep mark")
        quick = sealed.done_quick(note)
        if quick is not None:
            try:
                followups = sealed.owed_followups(self.block.records, ident, quick.get("job"))
            except sealed.Hold as error:
                followups = None
                reasons.append(f"unsure: {error}")
            if followups:
                reasons.append("follow-up owed: " + "; ".join(followups))
        if reasons:
            return "forward", reasons
        if self.live_check is not None:
            blockers = await self.live_check(core, note)
            if blockers:
                return "forward", ["a session may be live: " + "; ".join(blockers)]
        done = "only its seal is owed" if owed else "nothing owed"
        return "archive", [f"Finished: done, {done}; its sessions are quiet"]

    async def plan(self):
        block = self.block
        self.roots = find_roots(block, self.known)
        for ident in self.roots:
            side, reasons = await self.judge_root(ident)
            self.side[ident] = side
            self.reasons[ident].extend(reasons)
        # Residue outside its 🧵 session-record lines is the Manager's live agenda: what it points at moves forward.
        self.residue_lines = cited_lines(self.residue)
        for number, text, record, handles in self.residue_lines:
            if record:
                continue
            for handle in handles:
                ident = block.resolve(handle)
                if ident:
                    self.promote(ident, f"Residue line {number} points at {handle}")
        self.board_lines = cited_lines(self.board)
        for number, text, _, handles in self.board_lines:
            for handle in handles:
                ident = block.resolve(handle)
                root = self.nearest_root(ident) if ident else None
                if root:
                    self.board_marks.add(root)
            for handle in TETHER.findall(text):   # a tether the Board names still receives receipts
                ident = block.resolve(handle.strip("`"))
                if ident:
                    self.promote(ident, f"the Board names it a tether (line {number})")
        for handle in self.forward_handles:
            ident = block.resolve(handle)
            if not ident:
                raise Stop(f"--forward {handle} is not in --from's block (or is ambiguous there)")
            self.promote(ident, "--forward (asked)")
        self.checkpoint()
        # The programs moving forward keep writing to their external keep-list targets: those move too.
        seen = set()
        while True:
            fresh = [r for r in self.roots if self.side.get(r) == "forward" and r not in seen]
            if not fresh:
                break
            for root in fresh:
                seen.add(root)
                targets, problem = keep_targets(block, root)
                if problem:
                    self.notes.append(f"{self.label(root)}: {problem}")
                for target in targets:
                    if self.nearest_root(target) != root:
                        self.promote(target, f"the keep list of {self.label(root)} names it")
        return self.result()

    def checkpoint(self):
        found = []
        for ident, row in self.block.records.items():
            match = CHECKPOINT.search(sealed.name_of(row))
            if match and not self.block.is_session(ident):
                found.append((match[1], row.get("createdAt") or 0, ident))
        outside = self.checkpoint_outside
        if not found:
            self.notes.append(f"no 🔖 curation checkpoint in the block (newest outside: {outside or 'none found'})")
            return
        date, _, ident = max(found)
        if outside is None or date >= outside:
            self.promote(ident, f"the newest 🔖 curation checkpoint ({date}; newest outside the block: "
                                f"{outside or 'none found'}): its creation time is the curation cursor")
        else:
            self.notes.append(f"the newest 🔖 curation checkpoint is outside the block ({outside}; the newest inside "
                              f"is {date}): the curation cursor is unaffected")

    def label(self, ident):
        row = self.block.records[ident]
        core = sealed.core_of(row)
        name = program_short_name(sealed.name_of(row), f"[ap:{core}]" if core else short(ident))
        return f"{name} [ap:{core}]" if core else f"{name} `{short(ident)}`"

    def result(self):
        block = self.block
        forward = {i for i, side in self.side.items() if side == "forward"}
        top = [i for i in forward if not any(a in forward for a in block.chain(i)[1:])]
        travels = sorted(i for i in self.roots if i not in top and any(a in forward for a in block.chain(i)))
        archived = sorted(i for i in self.roots if i not in top and i not in travels)

        def entry(ident, side):
            row = block.records[ident]
            return {"id": ident, "core": sealed.core_of(row), "label": self.label(ident),
                    "kind": "root" if ident in self.roots else "page", "session": block.session(ident),
                    "bytes": block.bytes[ident], "nodes": block.count[ident], "side": side,
                    "reasons": self.reasons.get(ident) or [], "board": ident in self.board_marks,
                    "modified_at": row.get("modifiedAt") or row.get("modified_at") or row.get("modified")}

        order = lambda e: (e["kind"] != "root", e["session"], -e["bytes"])  # noqa: E731
        moving = sorted((entry(i, "forward") for i in top), key=order)
        carried = sorted((entry(i, "travels") for i in travels), key=order)
        for item in carried:
            outer = next(a for a in block.chain(item["id"])[1:] if a in forward)
            item["reasons"] = [f"inside {self.label(outer)}, which moves forward"]
        staying = sorted((entry(i, "archive") for i in archived), key=order)
        moved_ids = {i for e in moving for i in subtree_ids(e["id"], block.children)}
        total, moved_bytes = block.bytes[block.from_id], sum(e["bytes"] for e in moving)
        sessions = [session_of(block.title(i)) for i in [block.from_id] + block.children[block.from_id]]
        numbers = sorted({int(s[0]) for s in sessions if s and not s[1]})
        return {
            "from": {"id": block.from_id, "title": block.title(block.from_id), "nodes": block.count[block.from_id],
                     "bytes": total, "sessions": [numbers[0], numbers[-1]] if numbers else None},
            "to": {"id": self.to_id, "primary": self.primary},
            "forward": moving, "travels": carried, "archive": staying, "notes": self.notes,
            "forward_ids": sorted(moved_ids), "archive_roots": [e["id"] for e in staying],
            "totals": {"forward_bytes": moved_bytes, "forward_nodes": sum(e["nodes"] for e in moving),
                       "archive_bytes": total - moved_bytes, "archive_nodes": block.count[block.from_id] - len(moved_ids),
                       "archive_root_bytes": sum(e["bytes"] for e in staying),
                       "board_archived": [e["label"] for e in staying if e["board"]],
                       "board_archived_bytes": sum(e["bytes"] for e in staying if e["board"])},
            "pointers": self.pointers(moved_ids)}

    def pointers(self, moved_ids):
        """Residue and Board lines that will point at a moved (live, new place) or archived (read-only) node."""
        out = []
        for page, lines in (("Residue", self.residue_lines), ("Board", self.board_lines)):
            for number, text, record, handles in lines:
                moved, archived = [], []
                for handle in handles:
                    ident = self.block.resolve(handle)
                    if ident and not self.block.is_session(ident):
                        (moved if ident in moved_ids else archived).append(handle)
                if moved or archived:
                    out.append({"page": page, "line": number, "record_line": record, "moved": moved,
                                "archived": archived, "text": text[:160]})
        return out


# @beacon[
#   id=oc-carry-forward@red_flags,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Dan's red flag (Manager-Session-325): every program root of LARGE_BYTES or more (the peek's tree size) moving forward that the newest whole daily run held (a freeze fact it could not read), failed on or left still large (nothing frozen and ripe: oc_archive_alerts' own rule, with its program_issue line and labelled hint), or never planned (a quick program is never cut). Printed first in the plan and kept in the receipt; read-only.,
# ]
def red_flags(plan, folder=None):
    """[{id, core, label, bytes, line}]: the forward program roots the daily cut is not slimming."""
    path, report = alerts.newest_receipt(folder or daily_dir())
    rows = {r.get("program"): r for r in (report or {}).get("programs") or () if isinstance(r, dict)}
    where = f"newest whole daily run {path.name}" if path else "no whole daily run recorded"
    flags = []
    for entry in plan["forward"]:
        if entry["kind"] != "root" or entry["bytes"] < alerts.LARGE_BYTES:
            continue
        row = rows.get(f"[ap:{entry['core']}]") if entry.get("core") else None
        if row is None:
            why = (f"{entry['label']} · no daily run planned it ({where}): the daily cuts only the full programs the "
                   "Library knows; a quick program is never cut, only sealed and archived whole")
        elif alerts.hold_class(row) or alerts.still_large(row):
            why = f"{alerts.program_issue(row)} ({where})"
        else:
            continue   # the daily is cutting it, or will at its next apply
        flags.append({"id": entry["id"], "core": entry.get("core"), "label": entry["label"], "bytes": entry["bytes"],
                      "line": f"🚩 {size(entry['bytes'])} moves forward · {why}"})
    return flags


# ----------------------------------------------------------------------------- the plan, printed

def plan_lines(plan, *, apply, preconditions):
    f, t = plan["from"], plan["totals"]
    span = f"Manager Sessions {f['sessions'][0]}–{f['sessions'][1]}" if f.get("sessions") else f["title"]
    lines = [f"carry_forward · {'APPLY' if apply else 'DRY RUN'} · --from `{short(f['id'])}` {f['title']} "
             f"({span}: {f['nodes']} nodes, {size(f['bytes'])}) → --to `{short(plan['to']['id'])}` "
             f"Manager-Session-{plan['to']['primary']} (the current primary)", "", "Preconditions:"]
    lines += [f"  {mark} {text}" for mark, text in preconditions]
    flags, large = plan.get("red_flags") or [], size(alerts.LARGE_BYTES)
    if flags:
        lines += ["", f"🚩 RED FLAGS · {len(flags)} program{'s' if len(flags) != 1 else ''} of {large} or more move forward "
                      f"while the daily cut takes little or nothing from them ({size(sum(x['bytes'] for x in flags))}): "
                      "finished material is not leaving Workflowy. Look into each as you would a failed program; "
                      "oc.sh archive_cut HANDLE (a dry run) shows which frozen pages wait and why, oc.sh freeze_sweep "
                      "HANDLE what is finished and not frozen:"]
        lines += [f"  {x['line']}" for x in flags]
    else:
        lines += ["", f"🚩 Red flags: none (no program of {large} or more moves forward with little cut)"]
    lines += ["", f"MOVES FORWARD into one container inside Manager-Session-{plan['to']['primary']} "
                  f"({len(plan['forward'])} items, {size(t['forward_bytes'])}):"]
    for e in plan["forward"]:
        lines.append(f"  → {e['label']} · {size(e['bytes'])} · in {e['session']} · " + "; ".join(e["reasons"])
                     + (" · on the Board" if e["board"] else ""))
    if plan["travels"]:
        lines += ["", "Travels with a root moving forward (not judged on its own):"]
        lines += [f"  ↳ {e['label']} · {size(e['bytes'])} · " + "; ".join(e["reasons"]) for e in plan["travels"]]
    lines += ["", f"ARCHIVED with the block ({len(plan['archive'])} program roots, {size(t['archive_root_bytes'])}; "
                  "each can still be sealed from the Manager App, never resumed):"]
    for e in plan["archive"]:
        lines.append(f"  🗄️ {e['label']} · {size(e['bytes'])} · in {e['session']} · " + "; ".join(e["reasons"])
                     + (" · ⚠️ ON THE BOARD" if e["board"] else ""))
    lines += ["", f"Totals: moves forward {size(t['forward_bytes'])} ({t['forward_nodes']} nodes) · archived "
                  f"{size(t['archive_bytes'])} ({t['archive_nodes']} nodes; program roots {size(t['archive_root_bytes'])}, "
                  f"the rest session records and pages) · Board-followed roots archived: {len(t['board_archived'])} "
                  f"({size(t['board_archived_bytes'])}) · 🚩 red flags: {len(flags)}"
                  + (f" ({size(sum(x['bytes'] for x in flags))})" if flags else "")]
    if plan["notes"]:
        lines += ["", "Notes:"] + [f"  · {n}" for n in plan["notes"]]
    pointers = plan["pointers"]
    if pointers:
        lines += ["", "For the Manager after --apply: Residue and Board lines that will point at a moved node (still "
                      "live, now in the container) or an archived one (read-only, still readable by handle):"]
        for p in pointers:
            parts = ([f"moved {', '.join(p['moved'])}"] if p["moved"] else []) + (
                [f"archived {', '.join(p['archived'])}"] if p["archived"] else [])
            kind = " (🧵 session records)" if p["record_line"] else ""
            lines.append(f"  {p['page']} line {p['line']}{kind}: " + " · ".join(parts))
    return lines


# ----------------------------------------------------------------------------- reads

async def export_records(wf, from_id, purpose):
    """One verified file export of the block into a private hidden folder of the archive folder → records."""
    folder_root = library_folder()
    with tempfile.TemporaryDirectory(dir=folder_root, prefix=f".carry-{purpose}-") as folder:
        local = Path(folder) / "block.json"
        target = cut.workflowy_folder() / local.parent.name / local.name
        try:
            ack = await sealed.write_export(wf, from_id, target, local)
        except sealed.Hold as error:
            raise Stop(f"the {purpose} export of the block was not verified ({error}); nothing written. Run again; if "
                       "it repeats, the daemon's export is at fault") from None
        records = sealed.records_of(read_export(local), from_id)
        if ack["node_count"] != len(records):
            raise Stop(f"the {purpose} export says {ack['node_count']} nodes but holds {len(records)}; nothing written")
        return records, ack


# @beacon[
#   id=oc-carry-forward@primary_dock,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The current primary Manager Session from Room only: Room.holder("primary") names its number and session, Room.tenures("primary") paged to the last page names the tenure's record Dock and every open sub-session page across all Manager Session numbers; each open page is normalized with an `id` (NNN-ordinal) and `uuid` from its record Dock while its tenure fields are kept. A missing holder, tenure or record Dock is a plain stop; no registry or Dock read happens here.,
# ]
async def primary_dock():
    """(number, Dock uuid, sub-session pages) of the current primary, from Room.holder and Room.tenures."""
    import oc_meta
    with oc_meta.open_room() as room:
        answer = room.holder("primary")
        data = answer.get("data") if isinstance(answer, dict) and answer.get("ok") else None
        if not isinstance(data, dict) or not isinstance(data.get("number"), int):
            raise Stop("the current primary Manager Session cannot be read from Room")
        number, primary_sid = int(data["number"]), data.get("session")
        rows, cursor = [], None
        while True:
            page = room.tenures("primary", limit=100, cursor=cursor)
            if page.get("ok") is not True:
                detail = (page.get("error") or {}).get("message") or "no answer"
                raise Stop(f"the current primary's tenures cannot be read from Room ({detail})")
            rows.extend(page.get("items") or ())
            cursor = page.get("next_cursor") if page.get("has_more") else None
            if not cursor:
                break
    primary = [t for t in rows if t.get("number") == number and t.get("sub_ordinal") is None]
    primary.sort(key=lambda t: (t.get("session") != primary_sid, t.get("ended_at") is not None))
    row = primary[0] if primary else {}
    dock = row.get("record_dock_uuid") or row.get("dock_ap")
    if not dock:
        raise Stop(f"the current primary Manager Session {number:03d}'s record Dock cannot be read from Room")
    pages = [
        {
            **t,
            "id": f"{int(t['number']):03d}-{str(t['sub_ordinal']).strip().lower()}",
            "uuid": t.get("record_dock_uuid"),
        }
        for t in rows
        if (t.get("number") is not None
            and t.get("sub_ordinal") not in (None, "")
            and str(t.get("sub_ordinal")).strip() != ""
            and t.get("ended_at") is None)
    ]
    return f"{number:03d}", dock, pages


async def outside_checkpoint(wf, from_id):
    """The newest 🔖 curated date among the session Docks directly under Manager Sessions, outside --from."""
    from oc_common import cached_children
    _, docks = await cached_children(wf, MANAGER_SESSIONS_DOCK)
    dates = []
    for row in docks:
        title = re.sub(r"\s+#\S+", "", sealed.name_of(row)).strip()
        if row.get("uuid") == from_id or not session_of(re.sub(r"^\[ap:[^\]]+\]\s*", "", title)):
            continue
        _, kids = await cached_children(wf, row["uuid"])
        dates += [m[1] for k in kids if (m := CHECKPOINT.search(sealed.name_of(k)))]
    return max(dates) if dates else None


# @beacon[
#   id=oc-carry-forward@live_blockers,
#   slice_labels=opc-basic,opc-archive,opc-room-api,
#   kind=ast,
#   comment=The seal's own quiescence check read through Room's live sessions (oc_freeze.live_sessions): [] when every session of the program is quiet, one named line per live session otherwise, and the reader's own notes when it cannot read them (never quiet).,
# ]
async def live_blockers(wf, core, note):
    """The seal's quiescence check: [] when every session of the program is quiet; a reason otherwise."""
    live = oc_freeze.live_sessions(f"[ap:{core}]")
    if not live.get("readable"):
        return list(live.get("notes") or ["live sessions unreadable"])
    return [f"{s['id']}: {s.get('why') or 'live'}" for s in (live.get("sessions") or ()) if s.get("live")]


# ----------------------------------------------------------------------------- receipts

def write_receipt(started, report):
    folder = receipt_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"carry-{started:%Y%m%dT%H%M%SZ}{'' if report.get('apply') else '-dry'}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return path


def newest_dry_run(from_id, now):
    """The newest dry-run plan for this --from in the last DRY_RUN_HOURS, or None."""
    for path in sorted(receipt_dir().glob("carry-*-dry.json"), reverse=True)[:50]:
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        plan = report.get("plan") or {}
        if report.get("outcome") != "planned" or (plan.get("from") or {}).get("id") != from_id:
            continue
        try:
            started = datetime.fromisoformat(report["started"])
        except (KeyError, ValueError, TypeError):
            continue
        return (path, plan) if now - started <= timedelta(hours=DRY_RUN_HOURS) else None
    return None


def drift(reviewed, plan, block):
    """What the reviewed dry run planned to move forward, still in the block, that would now be archived; and roots
    it never showed that would now be archived."""
    forward_now = set(plan["forward_ids"])
    lost = [i for i in reviewed.get("forward_ids") or () if i in block.records and i not in forward_now]
    seen = set(reviewed.get("archive_roots") or ()) | set(reviewed.get("forward_ids") or ())
    new = [e["label"] for e in plan["archive"] if e["id"] not in seen]
    return [block.title(i) + f" `{short(i)}`" for i in lost], new


# ----------------------------------------------------------------------------- apply

def archive_file_name(numbers):
    if not numbers:
        return "manager-sessions-block"
    return (f"manager-session-{numbers[0]}" if numbers[0] == numbers[1]
            else f"manager-sessions-{numbers[0]}-{numbers[1]}")


def choose_file(stem, from_id, now):
    """(name, local path); an earlier verified export of this very block (still live, so a stale copy of ours from an
    interrupted run) is removed first; any other file of that name is never touched: a dated name is used instead."""
    folder = library_folder()
    base = folder / f"{stem}.json"
    if os.path.lexists(base):
        try:
            sealed.records_of(read_export(base), from_id)
            ours = True
        except Exception:  # noqa: BLE001 — anything else is somebody else's file
            ours = False
        if ours:
            base.unlink()
            return base.name, base, f"removed {base.name}: an earlier export of this same block, which is still live"
    for suffix in ("", f"-{now:%Y%m%d}", f"-{now:%Y%m%dT%H%M%S}Z"):
        path = folder / f"{stem}{suffix}.json"
        if not os.path.lexists(path):
            return path.name, path, None
    raise Stop(f"archive file names for {stem} are all taken in {folder}")


async def as_local_dock(wf, node_id):
    """Make the container a local Anchor Dock (a no-op when it already is one), before anything moves into it. The
    daily archive cut lists a program root's siblings with anchor.dock.peek on the root's parent
    (oc_archive_cut.peek), which refuses a plain node: every program carried into a plain container would be held
    whole by the daily, run after run."""
    again = "nothing more was moved; run again: it finds the container by its name"
    try:
        reply = await wf.call("anchor", "dock.promote", {"node_handle": node_id, "local": True})
    except Exception as error:  # noqa: BLE001
        raise Stop(f"the container {short(node_id)} could not be made a local Anchor Dock "
                   f"({sealed.error_line(error)[:160]}); {again}") from None
    data = note_json(reply)
    if not data or data.get("success") is False:
        raise Stop(f"the container {short(node_id)} could not be made a local Anchor Dock ({str(reply)[:200]}); "
                   f"{again}")


async def container(wf, to_id, from_id, span, now, receipt):
    """The one container inside --to, found again by its name's (‹from uuid8›) on a re-run, else created; either
    way a local Anchor Dock, so the daily archive cut can work on the programs carried into it."""
    from oc_common import cached_children
    marker = f"({short(from_id)})"
    _, kids = await cached_children(wf, to_id)
    found = [k for k in kids if "📦 Carried forward from" in (k.get("name") or "") and marker in (k.get("name") or "")]
    if len(found) > 1:
        raise Stop(f"{len(found)} containers named {marker} inside --to: cannot tell which to use. {WHO_FIXES}")
    if found:
        await as_local_dock(wf, found[0]["uuid"])
        return found[0]["uuid"], "reused"
    name = f"📦 Carried forward from {span} · {now:%Y-%m-%d} {marker}"
    content = (f"Carried forward by `oc.sh carry_forward --from {short(from_id)} --to {short(to_id)} --apply` on "
               f"{now:%Y-%m-%d %H:%M} UTC, before {span} (`{short(from_id)}`) were archived to one file: the program "
               f"roots that are live or may be continued, the pages Residue points at and the live tethers, every handle "
               f"unchanged. Receipt: {receipt}")
    try:
        reply = await wf.call("anchor", "point.capture", {"parent_handle": to_id, "name": name, "content": content,
                                                          "ap_id": "auto"})
    except Exception as error:  # noqa: BLE001
        raise Stop(f"the container's capture reply was lost ({sealed.error_line(error)[:160]}); nothing moved. Run "
                   f"again: it finds the container by {marker} if it was made") from None
    data = note_json(reply)
    handle = str(find_yaml_key(data, "ap_id") or "") if data and data.get("success") is not False else ""
    if not handle:
        raise Stop(f"the container could not be created ({str(reply)[:200]}); nothing moved")
    node = await status.read_root(wf, handle)
    if node["error"] or not node.get("id"):
        raise Stop(f"the new container {handle} cannot be read back ({node.get('detail')}); nothing moved. Run again")
    await as_local_dock(wf, node["id"])
    return node["id"], "created"


# @beacon[
#   id=oc-carry-forward@move_forward,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Moves each planned item into the container by node.move, handle unchanged, after a live re-read: gone, already moved or moved elsewhere is a normal outcome; a refused move stops the whole run with every earlier move recorded. Each move row keeps the item's clock from before the move and the move's time, so the daily's quiet-days seal never reads the move as activity (oc_archive_sealed.quiet_clock).,
# ]
async def move_forward(wf, plan, box, from_id, rows, out=print):
    """Each item read first (the daemon's cache, current for every daemon write; a GUI edit since the last refresh is
    caught by the refresh-and-compare before any delete): gone, already moved or moved elsewhere is normal; a refused
    move stops the run. Each outcome is recorded and printed as it happens; a moved row also records modified_before
    (the witness export's clock) and moved_at, since Workflowy stamps the moved node's modifiedAt."""
    memo = {}
    for item in plan["forward"]:
        row = {"id": item["id"], "label": item["label"], "bytes": item["bytes"],
               "modified_before": item.get("modified_at")}
        rows.append(row)
        live = await status.read_root(wf, item["id"])
        if live["error"] == "unreadable" or live.get("archived"):
            row["outcome"] = "gone (no longer live): nothing to move"
        elif live["error"]:
            row["outcome"] = f"not readable: {live['detail']}"
            raise Stop(f"{item['label']} could not be read before its move ({live['detail']}); every move before it is "
                       "confirmed and nothing was deleted. Run again")
        elif live.get("parent_id") == box:
            row["outcome"] = "already moved"
        elif from_id not in await status.ancestors_of(wf, live.get("parent_id"), memo, limit=40):
            row["outcome"] = "no longer in the block (moved elsewhere): left where it is"
        else:
            try:
                await cut.jcall(wf, "node", "move", {"node_handle": item["id"], "parent_handle": box,
                                                     "position": "bottom"})
            except Exception as error:  # noqa: BLE001
                row["outcome"] = f"move failed: {sealed.error_line(error)[:300]}"
                raise Stop(f"moving {item['label']} failed ({sealed.error_line(error)[:300]}); every move before it is "
                           f"confirmed and nothing was deleted. Run again once Workflowy accepts writes. {WHO_FIXES}"
                           ) from None
            row.update(outcome="moved", moved_at=time.time())
        out(f"  {row['outcome']}: {row['label']} · {size(row['bytes'])}")


def rescan(records, plan, protected, from_id, known):
    """The exported block holds nothing that moves forward, no protected node and no root the plan did not show."""
    problems = []
    ids = set(records)
    left = [e["label"] for e in plan["forward"] if e["id"] in ids]
    if left:
        problems.append("still in the block, though planned to move forward: " + "; ".join(left))
    hit = [i for i in protected if i in ids]
    if hit:
        problems.append("a protected node is inside: " + ", ".join(short(i) for i in hit))
    block = Block(records, from_id)
    planned = set(plan["archive_roots"])
    unseen = [block.title(i) + f" `{short(i)}`" for i in find_roots(block, known) if i not in planned]
    if unseen:
        problems.append("program roots the plan did not show: " + "; ".join(unseen))
    return problems


# @beacon[
#   id=oc-carry-forward@archive_block,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Under the archived programs' seal locks: a verified export into a private folder, installed by os.link under a fresh name (a stale export of this same live block is replaced, any other file never), its records re-scanned; one cache refresh, a second export compared with comparable(); node.delete only then, and for a block holding a frozen root only after freeze.verify answers equal, naming its verified export (§4.8). A stop before the delete removes its own file; after it, the file is kept for the re-run.,
# ]
async def archive_block(wf, plan, report, *, from_id, protected, known, now):
    """Export, check, refresh, compare, delete. Every failure before node.delete removes our file and stops."""
    stem = archive_file_name(plan["from"].get("sessions"))
    name, final, removed = choose_file(stem, from_id, now)
    if removed:
        report["notes"].append(removed)
    span = report["span"]
    target_folder = library_folder()
    installed = False
    out = report["archive"] = {"file": str(final), "outcome": "started"}
    try:
        async with AsyncExitStack() as locks:
            cores = sorted({e["core"] for e in plan["archive"] if e["core"]})
            for core in cores:
                try:
                    await locks.enter_async_context(seal.program_lock(core))
                except seal.Refusal as error:
                    raise Stop(f"a seal of [ap:{core}] holds its lock ({error.message}); nothing deleted. Run again "
                               "when it has finished", 2) from None
            out["seal_locks"] = len(cores)
            if seal_all_busy():
                raise Stop("a Seal all is queued or running in the Manager App: nothing deleted. Run again when it has "
                           "finished", 2)
            with tempfile.TemporaryDirectory(dir=target_folder, prefix=".carry-export-") as folder:
                temporary = Path(folder) / name
                target = cut.workflowy_folder() / temporary.parent.name / name
                try:
                    ack = await sealed.write_export(wf, from_id, target, temporary,
                                                    archive_name=f"{span} · {plan['from']['title']}")
                except sealed.Hold as error:
                    raise Stop(f"the export was not verified ({error}); nothing installed or deleted") from None
                records = sealed.records_of(read_export(temporary), from_id)
                if ack["node_count"] != len(records):
                    raise Stop(f"the export says {ack['node_count']} nodes but the file holds {len(records)}: not "
                               "installed, nothing deleted")
                problems = rescan(records, plan, protected, from_id, known)
                if problems:
                    raise Stop("the final scan of the exported block found: " + " · ".join(problems)
                               + ". Nothing deleted; read the plan again (a dry run).")
                os.link(temporary, final)
                installed = True
            out.update(outcome="installed", nodes=ack["node_count"], bytes_written=ack["bytes_written"],
                       nodes_sha256=ack.get("nodes_sha256"), verified=ack.get("verified"))
            refresh = await cut.jcall(wf, "system", "cache.refresh", {})
            out["refresh"] = {k: refresh.get(k) for k in ("success", "deduplicated", "duration_seconds", "node_count")
                              if k in refresh}
            if refresh.get("deduplicated"):
                raise Stop("the cache refresh joined an earlier download, so it is no witness after the export; nothing "
                           "deleted. Run again")
            witness, _ = await export_records(wf, from_id, "witness")
            if (len(witness) != len(records) or sealed.newest_modified(witness) != sealed.newest_modified(records)
                    or sealed.comparable(witness) != sealed.comparable(records)):
                changed = sorted(set(witness) ^ set(records)) or [
                    i for i in records if sealed.comparable({i: records[i]}) != sealed.comparable({i: witness[i]})]
                raise Stop(f"the block changed between the export and the delete ({len(changed)} nodes differ, e.g. "
                           + ", ".join(short(i) for i in changed[:5]) + "); nothing deleted. Run again: it exports "
                           "the refreshed block")
            if seal_all_busy():
                raise Stop("a Seal all started in the Manager App during the run: nothing deleted. Run again when it "
                           "has finished", 2)
            frozen = oc_freeze.marked_ids(records)  # §4.8: a block holding a frozen root goes only verified
            if frozen:
                try:
                    await oc_freeze.check_frozen(wf, frozen)
                except oc_freeze.ArchiveRefused as error:
                    raise Stop(f"{error}: nothing deleted. A frozen page in the block changed or cannot be verified; "
                               "settle it (oc.sh frozen, unfreeze or reaffirm), then run again") from None
                out["frozen_roots"] = len(frozen)
            out["outcome"] = "exported_not_deleted"
            try:
                ack = await oc_freeze.archive_delete(wf, from_id, export=str(cut.workflowy_folder() / final.name)
                                                     if frozen else None)
            except oc_freeze.ArchiveRefused as error:
                raise Stop(f"{error}: nothing deleted; the verified file {final.name} is kept. Run again after Dan's "
                           "attended daemon restart") from None
            except Exception as error:  # noqa: BLE001
                raise Stop(f"node.delete did not confirm ({sealed.error_line(error)[:300]}); the verified file "
                           f"{final.name} is kept. Run again: it finishes (or re-exports if the block is still live)") from None
            detail = ack.get("detail", ack)
            if not isinstance(detail, dict) or detail.get("deleted_id") != from_id:
                raise Stop(f"the delete receipt does not name the block ({str(ack)[:200]}); the file {final.name} is "
                           "kept. Run again")
            out["outcome"] = "archived"
    except BaseException:
        if installed and out.get("outcome") == "installed":
            final.unlink(missing_ok=True)
            out["outcome"] = "stopped; own file removed"
        raise
    return out


async def archive_states(wf):
    from workflowy_read import archive_states as read_archive_states
    return await read_archive_states(wf)


# ----------------------------------------------------------------------------- the run

def _mark_page_rows(page):
    """The rows of one Room mark page: Room answers `items=[...]` at the top level, `data` is null or carries the same list."""
    holders = [page.get("data"), page] if isinstance(page, dict) else [page]
    for holder in holders:
        if isinstance(holder, list):
            return holder
        if isinstance(holder, dict):
            for name in ("rows", "marks", "notes", "items", "results"):
                if isinstance(holder.get(name), list):
                    return holder[name]
    return []


def _page_more(page):
    """Whether one Room mark page names another page after it."""
    data = page.get("data") if isinstance(page, dict) else None
    marker = page.get("has_more", page.get("more")) if isinstance(page, dict) else None
    if marker is None and isinstance(data, dict):
        marker = data.get("has_more", data.get("more"))
    return bool(marker)


def _page_cursor(page):
    """The cursor one Room mark page names for the next page."""
    data = page.get("data") if isinstance(page, dict) else None
    for holder in (page, data):
        if isinstance(holder, dict):
            for name in ("next_cursor", "cursor"):
                if holder.get(name) is not None:
                    return holder[name]
    return None


def _raise_mark_page(page):
    """Fail closed on one refused Room mark page; a pending migration keeps its own error."""
    from engine.mark import MarkMigrationPendingError
    error = page.get("error") if isinstance(page, dict) else None
    code = error.get("code") if isinstance(error, dict) else error
    message = error.get("message") if isinstance(error, dict) else page.get("message")
    if code == "mark_migration_pending" or message == "mark_migration_pending":
        raise MarkMigrationPendingError(message or "mark_migration_pending")
    raise RuntimeError(message or code or "the mark store could not be read")


# @beacon[
#   id=oc-carry-forward@_room_marks,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The carry planner's active Keep/star document read only through Room.marks, paged to the last page and converted to wire keys (program:CORE, session:<backend>:<sid>). A refused page raises MarkMigrationPendingError instead of an empty or JSON result, so an unmigrated store refuses the run rather than moving programs it cannot see.,
# ]
def _room_marks():
    """The active star/Keep document via Room.marks only; an unmigrated store fails closed."""
    from engine.mark import addresses
    from engine.room import Room
    room = Room.open()
    try:
        pinned, kept = {}, set()
        for kind in ('star', 'keep'):
            cursor = None
            while True:
                page = room.marks(kind=kind, limit=100, cursor=cursor)
                if page.get('ok') is False or page.get('error'):
                    _raise_mark_page(page)
                for row in _mark_page_rows(page):
                    subject = row.get('subject')
                    if not isinstance(subject, str):
                        continue
                    if kind == 'keep':
                        kept.add(subject)
                    elif subject.startswith(('program:', 'session:')):
                        pinned[addresses.to_wire(subject)] = {'pinned_at': row.get('set_at')}
                if not _page_more(page):
                    break
                cursor = _page_cursor(page)
        for subject in kept:
            if not subject.startswith(('program:', 'session:')):
                continue
            wire = addresses.to_wire(subject)
            if wire in pinned:
                pinned[wire]['mark'] = 'keep'
        return pinned
    finally:
        room.store.close()


def _same_primary_dock(target, primary):
    """True when live Workflowy target dict matches primary_dock()'s UUID or [ap:CORE] dock_ap fallback."""
    if not primary or not isinstance(target, dict):
        return False
    if target.get("id") == primary:
        return True
    primary_core = anchor_ids.ap_core(primary)
    if not primary_core:
        return False
    target_core = sealed.core_of(target) or anchor_ids.ap_core(target.get("ap_id"))
    return target_core == primary_core


# @beacon[
#   id=oc-carry-forward@carry,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=One carry_forward run: preconditions (--to is the current primary's Dock — Room.holder and Room.tenures —, --from holds only older session Docks under Manager Sessions and no protected node; with --apply the daily's slot window, Seal all, the cut lock and a recent unchanged dry run), one witness export of the block decoded by nexus_adapter, the plan (Planner) with its red flags (red_flags: large programs moving forward that the daily is not slimming, printed first), then with --apply the moves into one container and the verified archive; one receipt per run. The plan's active stars and Keeps, and each root's live blockers, come only from Room and fail closed pre-migration.,
# ]
async def carry(args, wf, started, report, out=print):
    """The whole run, filling `report` as it goes (so a stop keeps every confirmed move); raises Stop for a plain
    refusal. Returns (exit code, report)."""
    report.update(argv={"from": args.source, "to": args.to, "forward": args.forward or []}, notes=[], moves=[])
    preconditions = report["preconditions"] = []
    source = await status.read_root(wf, args.source)
    if source["error"] == "unreadable" or source.get("archived"):
        report["outcome"] = "already archived"
        out(f"carry_forward: --from {args.source} is no longer live (" + ("answered from an archive file"
            if source.get("archived") else "it resolves nowhere") + "): nothing to do.")
        if args.apply:
            report["archive_states"] = await archive_states(wf)
        return 0, report
    if source["error"]:
        raise Stop(f"--from {args.source} could not be read ({source['detail']}); nothing written. Run again")
    from_id = source["id"]
    number, primary, pages = await primary_dock()
    target = await status.read_root(wf, args.to)
    if target["error"] or target.get("archived") or not _same_primary_dock(target, primary):
        label = primary if anchor_ids.ap_core(primary) else short(primary)
        raise Stop(f"--to {args.to} is not the current primary's Dock: that is Manager-Session-{number} "
                   f"(`{label}`). Nothing written")
    primary_id = target["id"]
    preconditions.append(("✅", f"--to is the current primary's Dock (Manager-Session-{number})"))
    chain = await status.ancestors_of(wf, source.get("parent_id"), {}, limit=40)
    if MANAGER_SESSIONS_DOCK not in chain:
        raise Stop("--from is not inside 🛰️ MANAGER SESSIONS: carry_forward only archives old Manager Sessions")
    settings = cut.oc_history_settings.load()
    open_ids = {p["id"] for p in pages}
    protected = {primary_id, MANAGER_SESSIONS_DOCK, ARCHIVES_DOCK, SUB_SESSIONS_CONTAINER, settings.seals_dock,
                 *(p["uuid"] for p in pages if p.get("uuid"))}
    if from_id in protected:
        raise Stop(f"--from `{short(from_id)}` is itself protected (the current primary, Manager Sessions, ARCHIVES, "
                   "the sub-sessions or the 🔒 Seals Dock)")

    if args.apply:
        busy = seal_all_busy()
        if busy:
            raise Stop(f"a Seal all is running in the Manager App ({len(busy)} seals queued or running): nothing done. "
                       "Run again when it has finished", 2)
    records, ack = await export_records(wf, from_id, "inventory")
    block = Block(records, from_id)
    preconditions.append(("✅", f"one witness export of the block read: {ack['node_count']} nodes"))
    title = block.title(from_id)
    if session_of(title):
        if int(session_of(title)[0]) >= int(number):
            raise Stop(f"--from is Manager-Session-{session_label(title)}, not older than the current primary {number}")
    else:
        odd = [block.title(k) for k in block.children[from_id] if not session_of(block.title(k))]
        if odd or not block.children[from_id]:
            raise Stop("--from must be one session Dock or a container holding only session Docks; it also holds: "
                       + ("; ".join(odd[:10]) or "nothing at all"))
    blocked = []
    for ident, row in block.records.items():
        found = session_of(block.title(ident))
        core = sealed.core_of(row)
        if ident in protected and ident != from_id:
            blocked.append(f"{block.title(ident)} `{short(ident)}`")
        elif found and not found[1] and int(found[0]) >= int(number):
            blocked.append(f"Manager-Session-{found[0]} (not older than the current primary)")
        elif found and found[1] and f"{int(found[0]):03d}-{found[1]}" in open_ids:
            blocked.append(f"Manager-Session-{session_label(block.title(ident))} (a sub-session still open or not folded)")
        elif core and f"[ap:{core}]" in (RESIDUE, settings.seal_board):
            blocked.append(f"{block.title(ident)} (the Manager's own page)")
    if blocked:
        raise Stop("protected nodes are inside --from: " + "; ".join(blocked) + ". Nothing written")
    preconditions.append(("✅", "--from holds only older session Docks under Manager Sessions, and no protected node "
                                "(the current primary, an open sub-session, the 🔒 Seals Dock, ARCHIVES, Residue, the "
                                "Board)"))

    known = (await status.program_cores()) | set(ledger.read())
    roots_cores = {sealed.core_of(block.records[i]) for i in find_roots(block, known)} - {None}
    from program_cards import ProgramCards
    residue = (await wf.read_note(RESIDUE))[1]
    board = (await wf.read_note(settings.seal_board))[1]
    planner = Planner(wf, block, primary=number, to_id=primary_id, forward=args.forward or (),
                      checkpoint_outside=await outside_checkpoint(wf, from_id), residue=residue, board=board,
                      known=known, sealed_cores=set(ledger.read()), cards=ProgramCards().all(sorted(roots_cores)),
                      marks=_room_marks(), live_check=lambda core, note: live_blockers(wf, core, note))
    plan = report["plan"] = await planner.plan()
    plan["red_flags"] = red_flags(plan)
    span = report["span"] =(f"Manager Sessions {plan['from']['sessions'][0]}–{plan['from']['sessions'][1]}"
                             if plan["from"].get("sessions") else plan["from"]["title"])
    if not args.apply:
        busy = seal_all_busy()
        preconditions.append(("⚠️" if busy else "✅", f"Seal all: {len(busy)} seals queued or running now"
                              + (" (--apply would refuse)" if busy else "")))
        problem = window_problem(datetime.now(timezone.utc), slot_state(), service_active())
        preconditions.append(("⚠️" if problem else "✅", f"the daily's 19:00 UTC slot: {problem or 'not near'}"
                              + (" (--apply would refuse)" if problem else "")))
        if problem:   # never touch the daily's lock near its slot, not even for a moment
            preconditions.append(("⚠️", "the archive cut lock was not probed (the daily's slot is near)"))
        else:
            try:
                with cut_locks(lock_paths(), probe=True):
                    preconditions.append(("✅", "the archive cut lock is free now"))
            except Stop as error:
                preconditions.append(("⚠️", f"{error} (--apply would refuse)"))
        for line in plan_lines(plan, apply=False, preconditions=preconditions):
            out(line)
        report["outcome"] = "planned"
        return 0, report

    reviewed = newest_dry_run(from_id, started)
    if reviewed is None:
        raise Stop(f"no dry run of --from `{short(from_id)}` in the last {DRY_RUN_HOURS} hours: run it without --apply, "
                   "read its plan, then apply")
    lost, new = drift(reviewed[1], plan, block)
    if lost or new:
        raise Stop("the plan changed since the dry run you read (" + reviewed[0].name + "): "
                   + (("now archived instead of moved forward: " + "; ".join(lost) + ". ") if lost else "")
                   + (("newly archived roots: " + "; ".join(new) + ". ") if new else "")
                   + "Nothing written; run the dry run again and read it")
    preconditions.append(("✅", f"the plan matches the dry run {reviewed[0].name} (nothing newly archived)"))
    for line in plan_lines(plan, apply=True, preconditions=preconditions):
        out(line)
    # The primary may have changed while the plan was read: --to must still be it.
    number_now, primary_now, _ = await primary_dock()
    if number_now != number or not _same_primary_dock(target, primary_now):
        raise Stop(f"the current primary changed during the run (now Manager-Session-{number_now}); nothing moved. "
                   "Tell the Conductor, then run the dry run again with the new --to")
    receipt = receipt_dir() / f"carry-{started:%Y%m%dT%H%M%SZ}.json"
    if plan["forward"]:
        box, how = await container(wf, primary_id, from_id, span, started, receipt)
        report["container"] = {"id": box, "how": how}
        out(f"\nContainer: `{short(box)}` ({how}); moving:")
        await move_forward(wf, plan, box, from_id, report["moves"], out)
    out("\nArchiving the block: export, check, one cache refresh, compare, delete …")
    result = await archive_block(wf, plan, report, from_id=from_id, protected=protected - {from_id}, known=known,
                                 now=started)
    states = report["archive_states"] = await archive_states(wf)
    counts = defaultdict(int)
    for state in states.values():
        counts[state] += 1
    report["archive_counts"] = dict(counts)
    name = Path(result["file"]).name
    out(f"🗄️ archived {result['nodes']} nodes, {size(result['bytes_written'])} → {name} "
        f"({states.get(name, 'state unknown')}; a new archive reads dormant until the daemon's next refresh) · "
        f"sha256 {result.get('nodes_sha256')} · archives: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())))
    report["outcome"] = "archived"
    return 0, report


# @beacon[
#   id=oc-carry-forward@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh carry_forward --from ‹old session Dock or a container of them› --to ‹current primary's Dock› [--apply] [--forward H]: dry run by default (the combined plan: what moves forward, what is archived, sizes and reasons); --apply holds the daily's cut lock for the whole run and does that plan. Exit 0 done or planned, 1 stopped (said plainly), 2 not now.,
# ]
def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(prog="oc.sh carry_forward", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="source", required=True, metavar="HANDLE",
                        help="one old session Dock, or one container holding only old session Docks")
    parser.add_argument("--to", required=True, metavar="HANDLE", help="the current primary's session Dock")
    parser.add_argument("--apply", action="store_true", help="move, export, verify and delete (default: dry run)")
    parser.add_argument("--forward", action="append", metavar="HANDLE",
                        help="also move this root or page forward (repeatable); printed with its reason")
    args = parser.parse_args(argv)
    started = datetime.now(timezone.utc).replace(microsecond=0)
    report = {"started": started.isoformat(), "apply": args.apply}

    async def run():
        from oc_view import Workflowy
        async with Workflowy() as wf:
            return await carry(args, wf, started, report)

    code = 0
    try:
        if args.apply:
            # The window first, before the lock is touched: holding it at 19:00 UTC would cost Dan that day's run.
            problem = window_problem(datetime.now(timezone.utc), slot_state(), service_active())
            if problem:
                raise Stop(f"not now: {problem}. Nothing done", 2)
            with cut_locks(lock_paths()):
                code, _ = asyncio.run(run())
        else:
            code, _ = asyncio.run(run())
    except Stop as error:
        code = error.code
        report.update(outcome="stopped" if code == 1 else "not now", stop=str(error))
        print(f"\n⛔ carry_forward {'STOPPED' if code == 1 else 'NOT NOW'}: {error}", file=sys.stderr)
        if code == 1:
            print(f"   {WHO_FIXES}", file=sys.stderr)
    except Exception as error:  # noqa: BLE001
        code = 1
        report.update(outcome="failed", stop=f"{type(error).__name__}: {error}")
        print(f"\n⛔ carry_forward FAILED: {type(error).__name__}: {error}\n   Nothing was deleted unless a line above "
              f"says 'archived'. {WHO_FIXES}", file=sys.stderr)
    report["finished"] = datetime.now(timezone.utc).isoformat()
    try:
        path = write_receipt(started, report)
        print(f"receipt: {path}")
    except OSError as error:
        print(f"carry_forward: the receipt could not be written: {error}", file=sys.stderr)
        code = code or 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
