#!/usr/bin/env python3
"""Plan a live program's earlier-record cut (MasterSpec [ap:NMAS6N] §6); --apply moves it, never exports/deletes it.

A page leaves only when it is frozen and nothing has tried to write it through the whole window (A-1). The cut
reads the mark on the page, the freeze register, the journal's work days, pins, releases, the host's live sessions
and the inventory's own facts (ids, parents, bytes); it reads no ConductorState, keep list, scope, title or gate
record (A-2). A candidate is a frozen root with no frozen ancestor beneath the program root; it is ripe when the
register holds it frozen and uncontested with its mark on the page, it has waited out W work days (or its program is
released and the grace has passed), freeze.verify answers equal, and its subtree holds no pin and no live session's
socket (§6.2). Anything else stays, with its reason. A program whose facts cannot be read is held (A-3).
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

import nexus_adapter
import oc_freeze
import oc_history_settings
import record_kinds
from oc_view import Workflowy
from oc_common import extract_yaml_block
from oc_archive_inventory import decode_record, inventory_row, parent_cycles, subtree_ids, unix_time
from oc_archive_inventory import inventory_from_snapshot
from oc_archive_inventory import InventoryIncomplete, inventory_from_scry
from oc_archive_inventory import WORKING, title
from oc_freeze import is_working_notes
from published_source import stable_entry
SCRY_DIR = Path("/mnt/c/tmp")
_SCRY_ARTIFACTS = ContextVar("archive_cut_scry_artifacts", default=None)


# @beacon[
#   id=oc-archive-cut@ScryArtifacts,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Owns one run directory and each read's returned keystone or unique new size-and-SHA256-identical copy; cleanup is silent for expected disappearance while real identification and cleanup failures warn without masking work.,
# ]
class ScryArtifacts:
    """One lifecycle for main/recheck files and reply- or fingerprint-owned copies.

    A reply path wins. Otherwise only one new name with the terrain's exact size
    and SHA-256 is owned; pre-existing names and nonmatching bytes are never ours.
    Already-removed owned paths measure as zero, not as a cleanup failure.
    """

    def __init__(self, directory=None, keep=False):
        self.base = Path(directory or os.environ.get("OC_ARCHIVE_CUT_SCRY_DIR") or SCRY_DIR)
        self.keep = keep
        self.directory = None
        self.directories, self.keystones = set(), set()
        self.scry_bytes = self.removed_scry_bytes = self.removed_keystone_bytes = 0
        self.backup_directory = None

    def output(self):
        if self.directory is None:
            self.base.mkdir(parents=True, exist_ok=True)
            self.directory = Path(tempfile.mkdtemp(prefix="oc-archive-cut-", dir=self.base))
        directory = Path(tempfile.mkdtemp(prefix="scry-", dir=self.directory))
        self.directories.add(directory)  # own it before the daemon can write or fail
        return directory / "inventory.terrain.json"

    @staticmethod
    def local_path(value):
        """Translate a daemon drive path without resolving its leaf symlink."""
        windows = PureWindowsPath(str(value))
        path = (Path("/mnt", windows.drive[0].lower(), *windows.parts[1:])
                if re.fullmatch(r"[a-zA-Z]:", windows.drive) else Path(str(value)))
        # Normalize '..' for the named-directory rule, but do not resolve the
        # leaf symlink into a different file: only the returned path is ours.
        return Path(os.path.abspath(path))

    def keystone_directory(self):
        """Resolve the Windows daemon's NEXUS runtime root, without creating it.

        The explicit cut override names nexus_backups itself. Otherwise query
        the Windows environment, not WSL HOME: NEXUS uses its test-runtime
        override, then LOCALAPPDATA / APPDATA / home-AppData-Local, in that order.
        Cache the resolved path for this run, not its per-read names listing.
        """
        if self.backup_directory is None:
            explicit = os.environ.get("OC_ARCHIVE_CUT_KEYSTONE_DIR")
            if explicit:
                self.backup_directory = self.local_path(explicit)
            else:
                command = (
                    "$ErrorActionPreference='Stop';"
                    "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
                    "$runtime=$env:WORKFLOWY_MCP_TEST_RUNTIME_DIR;"
                    "if($runtime){$runtime=[Environment]::ExpandEnvironmentVariables($runtime);"
                    "if($runtime -eq '~'){$runtime=$env:USERPROFILE}"
                    "elseif($runtime -match '^~[\\\\/]'){$runtime=Join-Path $env:USERPROFILE $runtime.Substring(2)}};"
                    "@{runtime=$runtime;local=$env:LOCALAPPDATA;roaming=$env:APPDATA;home=$env:USERPROFILE}"
                    "|ConvertTo-Json -Compress"
                )
                reply = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                                       check=True, capture_output=True, text=True, encoding="utf-8")
                env = json.loads(reply.stdout.lstrip("\ufeff"))
                if not isinstance(env, dict):
                    raise ValueError("Windows runtime environment is not a mapping")
                if env.get("runtime"):
                    base = PureWindowsPath(env["runtime"])
                else:
                    appdata = env.get("local") or env.get("roaming")
                    if not appdata:
                        appdata = str(PureWindowsPath(env["home"]) / "AppData" / "Local")
                    base = PureWindowsPath(appdata) / "workflowy-mcp"
                self.backup_directory = self.local_path(base / "nexus_backups")
        return self.backup_directory

    def before_scry(self):
        """Names only, immediately before one call; defer errors for reply priority."""
        try:
            directory = self.keystone_directory()
            return directory, set(os.listdir(directory)), None
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            return None, None, str(error)

    @staticmethod
    def fingerprint(path):
        """Count bytes and hash in one streamed pass, without a whole-file copy."""
        digest, size = hashlib.sha256(), 0
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
                size += len(block)
        return size, digest.hexdigest()

    def identify_keystone(self, output, before):
        """Own only the unique new byte-identical copy; never sweep earlier reads."""
        directory, names, error = before
        if error is not None:
            print(f"WARN: keystone identification unavailable: {error}; nothing deleted", flush=True)
            return None
        try:
            new_names = set(os.listdir(directory)) - names
            size, digest = self.fingerprint(output)
            matches = []
            for name in sorted(new_names):
                path = directory / name
                if path.is_file() and path.stat().st_size == size and self.fingerprint(path) == (size, digest):
                    matches.append(path)
        except OSError as error:
            print(f"WARN: keystone identification unavailable: {error}; nothing deleted", flush=True)
            return None
        if len(matches) != 1:
            print(f"WARN: keystone identification: {len(matches)} new byte-identical matches; nothing deleted", flush=True)
            return None
        path = matches[0]
        self.keystones.add(path)
        print(f"KEYSTONE: {path} (identified: new, {size} B, sha256 {digest})", flush=True)
        return path

    def keystone(self, reply):
        """Preferred authority: only the exact path in this call's own reply."""
        value = reply.get("keystone_backup_path")
        if not value:
            return None
        path = self.local_path(value)
        print(f"KEYSTONE: {path} (reply: {value})", flush=True)
        if "nexus_backups" not in path.parts[:-1]:
            print(f"WARN: keystone outside nexus_backups; not deleted: {path}", flush=True)
            return None
        self.keystones.add(path)
        return path

    def size(self, path):
        try:
            return path.stat().st_size
        except FileNotFoundError:
            return 0
        except OSError as error:
            print(f"WARN: cleanup size unavailable: {path}: {error}", flush=True)
            return 0

    def directory_bytes(self, directory):
        """Measure owned bytes; expected disappearance is zero, real errors warn."""
        total = 0
        def unreadable(error):
            if not isinstance(error, FileNotFoundError):
                print(f"WARN: cleanup listing unavailable: {error}", flush=True)
        for parent, _, files in os.walk(directory, onerror=unreadable):
            total += sum(self.size(Path(parent) / name) for name in files)
        return total

    def remove_directory(self, directory):
        before = self.directory_bytes(directory)
        try:
            shutil.rmtree(directory)
        except FileNotFoundError:
            self.directories.discard(directory)
        except OSError as error:
            print(f"WARN: scry cleanup failed: {directory}: {error}", flush=True)
        else:
            self.directories.discard(directory)
        after = self.directory_bytes(directory)
        self.removed_scry_bytes += max(0, before - after)

    def remove_keystone(self, path):
        size = self.size(path)
        try:
            path.unlink()
        except FileNotFoundError:
            self.keystones.discard(path)
        except OSError as error:
            print(f"WARN: keystone cleanup failed: {path}: {error}", flush=True)
        else:
            self.removed_keystone_bytes += size
            self.keystones.discard(path)

    def consumed(self, output, keystone):
        self.scry_bytes += self.directory_bytes(output.parent)
        if not self.keep:
            self.remove_directory(output.parent)
            if keystone is not None:
                self.remove_keystone(keystone)

    def close(self):
        if self.directory is None:
            return
        if self.keep:
            print(f"KEPT SCRY: {self.directory} (including owned keystones)", flush=True)
            return
        # Retry this run's failed removals, independently; never sweep another run.
        for directory in list(self.directories):
            self.remove_directory(directory)
        for path in list(self.keystones):
            self.remove_keystone(path)
        self.remove_directory(self.directory)
        print(f"CLEANUP: removed {self.removed_scry_bytes + self.removed_keystone_bytes} B "
              f"(scry {self.removed_scry_bytes} B; keystones {self.removed_keystone_bytes} B)", flush=True)


@contextmanager
def scry_artifacts(directory=None, keep=False):
    """Reuse the run owner, or give an imported reader its own finally cleanup."""
    existing = _SCRY_ARTIFACTS.get()
    if existing is not None:
        yield existing
        return
    owner = ScryArtifacts(directory, keep)
    token = _SCRY_ARTIFACTS.set(owner)
    try:
        yield owner
    finally:
        try:
            owner.close()
        finally:
            _SCRY_ARTIFACTS.reset(token)


def with_scry_artifacts(function):
    """Keep standalone API calls on the same lifecycle as a full CLI run."""
    @wraps(function)
    async def wrapped(*args, **kwargs):
        with scry_artifacts(kwargs.get("scry_dir"), kwargs.get("keep_scry", False)):
            return await function(*args, **kwargs)
    return wrapped


EARLIER_WORKING = WORKING + " · earlier"
DAY = 86400
OFFLINE = ("offline snapshot: the freeze register, the journal and the live sessions are not in a snapshot, so "
           "nothing ripens offline (A-3)")


def label(row):
    return f"{row.get('ap_id') or row['uuid'][:8]} {title(row)}"


def size_text(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.1f} {unit}"
        n /= 1024


def _date(moment, zone="UTC"):
    return datetime.fromtimestamp(moment, timezone.utc).astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------------------------------------------------------
# §6.2: candidates and ripeness, from the freeze facts only (A-2)
# ---------------------------------------------------------------------------------------------------------------


def program_tree(root, rows):
    """The program's rows reachable from its root: (root row, {id: row} in document order, child ids by parent)."""
    root = inventory_row(root)
    root_id = root["id"]
    program = {r["id"]: r for r in (inventory_row(r, i) for i, r in enumerate(rows)) if r.get("in_program", True)}
    program[root_id] = root
    children = defaultdict(list)
    for identifier, row in program.items():
        if identifier != root_id:
            children[row.get("parent_id")].append(identifier)
    for identifiers in children.values():
        identifiers.sort(key=lambda i: program[i]["order"])
    return root, {i: program[i] for i in subtree_ids(root_id, children)}, children


def order_anchors(children, parent_id, node_id):
    """(the sibling immediately before node_id, the one immediately after) under parent_id in document
    order; each is None at an end. One source for the cut receipt's order anchors, live plans and
    snapshot attestations alike."""
    siblings = children.get(parent_id) or []
    try:
        at = siblings.index(node_id)
    except ValueError:
        return None, None
    return (siblings[at - 1] if at else None,
            siblings[at + 1] if at + 1 < len(siblings) else None)


def mark_tags(facts):
    """(freeze tag, pin tag): the daemon's settings as freeze.status reports them, else its defaults (§4.1)."""
    settings = ((facts or {}).get("status") or {}).get("settings") or {}
    return (str(settings.get("freeze_tag") or oc_freeze.FREEZE_TAG).lstrip("#").lower(),
            str(settings.get("pin_tag") or oc_freeze.PIN_TAG).lstrip("#").lower())


def frozen_ids(program, facts):
    """Every node of the program that is frozen by its mark on the page or held frozen by the register: either
    counts, so a root the page and the register disagree on is a candidate that is not ripe (A-3)."""
    tag = mark_tags(facts)[0]
    out = {i for i, row in program.items() if tag in oc_freeze._norm(row.get("tags"))}
    out |= {str(e["root"]) for e in (facts or {}).get("roots") or ()
            if e.get("root") and str(e["root"]) in program and e.get("status") == "frozen"}
    return out


def candidate_ids(root, rows, facts):
    """§6.2: the frozen roots with no frozen ancestor beneath the program root, in document order. A program root
    that is itself frozen, or lies inside a frozen page, has none: its pages leave with that page."""
    root, program, children = program_tree(root, rows)
    frozen = frozen_ids(program, facts)
    if root["id"] in frozen or ((facts or {}).get("status") or {}).get("enclosing_frozen_roots"):
        return []
    found, stack = [], list(reversed(children.get(root["id"], [])))
    while stack:
        identifier = stack.pop()
        if identifier in frozen:
            found.append(identifier)  # an outer frozen root: everything inside it moves with it
            continue
        stack.extend(reversed(children.get(identifier, [])))
    return found


def release_state(facts, frozen_at, now):
    """§5.5 for one root frozen at `frozen_at`: (True, why) when its program's recorded release ripens it, else
    (False, why or None). The release ends at a work write after it; a journal line after it that cannot be read may
    be one, so it never stands past one (A-3). A root frozen while the release still stands (such as by the freeze
    sweep on a paused program) waits out the full grace from its freeze time."""
    release = (facts or {}).get("release") or {}
    if not release.get("released"):
        return False, None
    at = oc_freeze._epoch(release.get("at"))
    settings = facts["settings"]
    grace = float(settings.get("release_grace_days") or 0)
    zone = settings["day_zone"]
    if at is None:
        return False, "a release whose time cannot be read"
    if frozen_at is None:
        return False, "a freeze whose time cannot be read"
    work = facts.get("work") or {}
    if work.get("last") is not None and work["last"] > at:
        return False, f"the release of {_date(at, zone)} ended at a work write on {_date(work['last'], zone)}"
    if (work.get("last_unknown") or 0) > at or work.get("untimed") or facts.get("problems"):
        return False, f"the release of {_date(at, zone)} is unconfirmed: the journal after it is not read whole"
    since = max(at, frozen_at)
    if now - since < grace * DAY:
        return False, f"released {_date(at, zone)}; its grace of {grace:g} days ends {_date(since + grace * DAY, zone)}"
    return True, f"released {_date(at, zone)} by {release.get('by')}; grace of {grace:g} days passed"


def ripeness_details(identifier, *, entry, marked, members, facts, pinned, sockets, verified, now, above=()):
    """(path 'window' | 'release' when ripe else None, why it is ripe, [reasons], [typed reason_codes]). `above` is
    the candidate's ancestors within the program, the root included: a live socket there holds it (CF-21)."""
    reasons, reason_codes, settings = [], [], facts["settings"]

    def stay(code, text):
        reason_codes.append(code)
        reasons.append(text)
    need, zone = int(settings["window_work_days"]), settings["day_zone"]
    status = (entry or {}).get("status")
    if entry is None:
        stay("not_registered",
             "marked, but the register holds no freeze for it (a hand mark is adopted at the next refresh)")
    elif status != "frozen":
        stay("not_registered", f"marked, but the register holds it {status}")
    elif not marked or entry.get("unmarked"):
        stay("mark_missing", "the register holds it frozen, but its mark is not on the page")
    if entry is not None and entry.get("contested"):
        contest = entry.get("contest") or {}
        stay("contested", f"contested ({contest.get('event')} {contest.get('at')}"
             + (f", {contest['verb']}" if contest.get("verb") else "") + "): unfreeze or reaffirm settles it")
    path, why = None, None
    frozen_at = oc_freeze._epoch((entry or {}).get("frozen_at"))
    if status == "frozen":
        days = ((facts.get("work") or {}).get("days")) or []
        waited = oc_freeze.waited(frozen_at, days, zone=zone, now=now) if frozen_at is not None else 0
        released, release_why = release_state(facts, frozen_at, now)
        if frozen_at is not None and waited >= need:
            path, why = "window", f"waited {waited}/{need} work days"
        elif released:
            path, why = "release", release_why
        else:
            stay("window", f"window {waited}/{need} work days" + (f"; {release_why}" if release_why else ""))
    answer = (verified or {}).get(identifier)
    if answer != "equal":
        stay("verify", f"verify: {answer or 'not verified'}")
    pins = sorted(set(pinned) & members)
    if pins:
        stay("pinned", "pinned: " + ", ".join(p[:8] for p in pins))
    for where, _node, session in oc_freeze.socket_overlap(sockets, members, above):
        stay("live_socket", f"live session {session.get('id')} ({session.get('why')}) writes {session.get('socket')}"
             + (", above this root" if where == "above" else ""))
    return (None, None, reasons, reason_codes) if reasons else (path, why, [], [])


# @beacon[
#   id=oc-archive-cut@ripeness,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=§6.2 for one candidate, from facts only (A-2): 1 the register holds it frozen and uncontested with its mark on the page; 2 W complete work days after its freeze day (§5.4, oc_freeze.waited over the one work-day reader), or a recorded release whose grace has passed since the later of the release and its freeze (§5.5); 3 freeze.verify answers equal; 4 no pin in its subtree, and no overlap with a live or unclear session's socket subtree in either direction (CF-21 rev 5, oc_freeze.socket_overlap): no socket at or inside it, none above it. Delegates to ripeness_details which also emits typed reason_codes so callers never parse reason prose. The plan and the per-move recheck both call it on the facts they read.,
# ]
def ripeness(identifier, *, entry, marked, members, facts, pinned, sockets, verified, now, above=()):
    """(path 'window' | 'release' when ripe else None, why it is ripe, [every reason it stays])."""
    path, why, reasons, _codes = ripeness_details(
        identifier, entry=entry, marked=marked, members=members, facts=facts,
        pinned=pinned, sockets=sockets, verified=verified, now=now, above=above)
    return path, why, reasons


# @beacon[
#   id=oc-archive-cut@plan_cut,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The cut's pure planner (§6): candidates are frozen roots with no frozen ancestor beneath the program root; each is ripe by ripeness_details (§6.2, given its ancestors within the program so a live or unclear socket above it holds it, CF-21) or stays with its reasons and typed reason_codes (G7); every candidate piece records its original parent and its after/before order anchors from the document-order children, so a moved receipt can be reconstructed. It reads the inventory, the freeze facts (read_facts' bundle, None offline) and the registry only for the Dock's Conductor number; no ConductorState, keep list, scope, title or gate record (A-2). Unreadable facts, an unresolved live socket or a parent cycle hold the whole program with typed hold_records alongside holds (A-3).,
# ]
def plan_cut(root, rows, facts, *, interface=None, now=None):
    """Pure row planner over the freeze facts → the plan (moves by lane, frozen roots that stay, holds, hold_records, summary)."""
    import oc_archive_alerts as alerts
    now = time.time() if now is None else now
    root, program, children = program_tree(root, rows)
    root_id = root["id"]
    bundle = facts or {}
    freeze = bundle.get("freeze")
    holds, hold_records, warnings = [], [], []

    def add_hold(kind, text):
        holds.append(text)
        hold_records.append(alerts.hold_record(kind, text))

    if any(parent_cycles(list(program.values()))):
        add_hold("parent_cycle", "parent-pointer cycle in the inventory")
    readable = False
    if facts is None:
        add_hold("offline", OFFLINE)
    elif bundle.get("unavailable"):
        add_hold("freeze_unavailable",
                 f"{bundle['unavailable']} (Unit N is not live): nothing ripens before Dan's attended daemon restart")
    elif freeze is None or not freeze.get("readable"):
        add_hold("freeze_facts_unread",
                 "the freeze facts cannot be read: " + ("; ".join((freeze or {}).get("problems") or []) or "unknown"))
    else:
        readable = True
        register = (freeze.get("status") or {}).get("register") or {}
        if register.get("malformed"):
            add_hold("freeze_register_malformed",
                     f"the freeze register has {register['malformed']} malformed lines: a contest or a thaw may be unread")
        live = bundle.get("live")
        if live is None or not live.get("readable"):
            live_codes = set((live or {}).get("hold_codes") or ())
            hold_kind = "host_unreachable" if live_codes == {"host_unreachable"} else "live_sessions_unclear"
            add_hold(hold_kind,
                     "live sessions unclear: " + ("; ".join((live or {}).get("notes") or []) or "not read"))
        for gap in (bundle.get("sockets") or {}).get("unresolved") or ():
            add_hold("live_socket_unclear",
                     f"live session {gap['session']}'s socket {gap['socket']} {gap['why']}: unclear, so every page stays")
        if bundle.get("verify_problem"):
            add_hold("verify_failed", bundle["verify_problem"])
        warnings.extend(f"journal: {p}" for p in freeze.get("problems") or ())
    settings = (freeze or {}).get("settings") or oc_freeze.window_settings()
    if settings.get("idle_release_after_days"):
        warnings.append(f"idle_release_after_days = {settings['idle_release_after_days']} is set, but this build applies "
                        "only recorded releases (oc.sh release): nothing ripens by it ([ap:08D1A2])")
    found = candidate_ids(root, rows, freeze)
    if not found and (root_id in frozen_ids(program, freeze) or ((freeze or {}).get("status") or {}).get("enclosing_frozen_roots")):
        warnings.append("the program root is itself frozen or lies inside a frozen page: its pages leave with that page")
    freeze_tag, pin_tag = mark_tags(freeze)
    entries = {str(e["root"]): e for e in (freeze or {}).get("roots") or () if e.get("root")}
    pinned = {i for i, row in program.items() if pin_tag in oc_freeze._norm(row.get("tags"))}
    pinned |= {str(p.get("node")) for p in (freeze or {}).get("pins") or () if p.get("node")}

    def lane(identifier):
        current = program[identifier].get("parent_id")
        while current in program and current != root_id:
            if is_working_notes(program[current], root_id):
                return "Working notes"
            current = program[current].get("parent_id")
        return "program"

    def ancestors(identifier):
        """The candidate's ancestors within the program, the root included (CF-21's direction above it)."""
        chain, current = [], program[identifier].get("parent_id")
        while current in program and current not in chain:
            chain.append(current)
            current = None if current == root_id else program[current].get("parent_id")
        return chain

    moves, stays = [], []
    for identifier in found:
        row = program[identifier]
        members = set(subtree_ids(identifier, children))
        entry = entries.get(identifier)
        after, before = order_anchors(children, row.get("parent_id"), identifier)
        piece = {"row": row, "level": lane(identifier), "nodes": len(members),
                 "bytes": sum(program[i]["self_bytes"] for i in members), "member_ids": sorted(members),
                 "original_parent": row.get("parent_id"), "after": after, "before": before,
                 "marked": freeze_tag in oc_freeze._norm(row.get("tags")),
                 "frozen": {k: entry.get(k) for k in ("frozen_at", "basis", "basis_ref", "by", "status", "contested",
                                                      "fingerprint", "node_count")} if entry else None}
        path, why, reasons, reason_codes = None, None, [], []
        if readable:
            path, why, reasons, reason_codes = ripeness_details(
                identifier, entry=entry, marked=piece["marked"], members=members,
                facts=freeze, pinned=pinned, sockets=bundle.get("sockets"),
                verified=bundle.get("verified"), now=now, above=ancestors(identifier))
        if holds:
            path = None
            reasons = [*reasons, "the program is held: " + holds[0]]
            reason_codes = [*reason_codes, "held"]
        if path:
            moves.append({**piece, "ripe": path, "why": why})
        else:
            stays.append({**piece, "reasons": reasons, "reason_codes": reason_codes})
    interface = interface or {}
    sessions = interface.get("sessions") or []
    newest = max(sessions, key=lambda r: int(r.get("number") or 0), default={})
    total = {"nodes": len(program), "bytes": sum(r["self_bytes"] for r in program.values())}
    summary = {"eligible": {"nodes": 0, "bytes": 0, "by_reason": {}}, "kept": {"nodes": 0, "bytes": 0, "by_reason": {}}}
    for kind, entries_, reason in (("eligible", moves, lambda e: e["ripe"]), ("kept", stays, lambda e: "frozen, waiting")):
        for e in entries_:
            bucket = summary[kind]["by_reason"].setdefault(reason(e), {"nodes": 0, "bytes": 0})
            for target in (summary[kind], bucket):
                target["nodes"] += e["nodes"]
                target["bytes"] += e["bytes"]
    rest = {"nodes": total["nodes"] - summary["eligible"]["nodes"] - summary["kept"]["nodes"],
            "bytes": total["bytes"] - summary["eligible"]["bytes"] - summary["kept"]["bytes"]}
    if rest["nodes"]:
        summary["kept"]["by_reason"]["not frozen"] = rest
        summary["kept"]["nodes"] += rest["nodes"]
        summary["kept"]["bytes"] += rest["bytes"]
    live = bundle.get("live") or {}
    return {"program": [e for e in moves if e["level"] == "program"],
            "working": [e for e in moves if e["level"] == "Working notes"], "stays": stays, "holds": holds,
            "hold_records": hold_records, "candidates": found, "number": int(newest.get("number") or 0),
            "registry": sessions, "summary": summary, "warnings": list(dict.fromkeys(warnings)),
            "facts": {"window_work_days": settings.get("window_work_days"), "day_zone": settings.get("day_zone"),
                      "release_grace_days": settings.get("release_grace_days"),
                      "work_days": ((freeze or {}).get("work") or {}).get("days"),
                      "release": (freeze or {}).get("release"), "pins": sorted(pinned), "now": now,
                      "live": [{k: s.get(k) for k in ("id", "role", "socket", "live", "why")}
                               for s in live.get("sessions") or ()]}}


def plan_from_snapshot(snapshot, program, dock_tags=None):
    """Offline entry through the same row interface and planner as the live path. A snapshot holds no register,
    journal or live sessions, so every candidate stays and the program is held (A-3). ``dock_tags=None`` uses
    the configured Dock vocabulary; an explicit ``--dock-tags`` sequence overrides the bases."""
    inventory = inventory_from_snapshot(snapshot, program, dock_tags)
    root, rows = inventory["root"], inventory["rows"]
    interface = decode_record(root.get("note"), "program_interface") or {}  # the Dock's Conductor number only
    output = plan_cut(root, rows, None, interface=interface)
    if any(w.startswith("parent_pointer_cycle") for w in inventory["warnings"]):
        import oc_archive_alerts as alerts
        msg = "parent-pointer cycle in the snapshot"
        output["holds"].append(msg)
        output.setdefault("hold_records", []).append(alerts.hold_record("parent_cycle", msg))
    output["warnings"] = list(dict.fromkeys(snapshot.get("read_warnings", []) + inventory["warnings"] + output["warnings"]))
    output["snapshot_timestamp"] = inventory["snapshot_timestamp"]
    return output


def print_plan(plan, list_all=False):
    facts = plan.get("facts") or {}
    zone, need = facts.get("day_zone"), facts.get("window_work_days")
    days = facts.get("work_days")
    print(f"window: {need} complete work days after the freeze day (zone {zone}; today never counts) · work days: "
          + ("unknown" if days is None else ", ".join(days[-6:]) or "none"))
    release = facts.get("release") or {}
    print("release: " + (f"{'released' if release.get('released') else 'revoked'} {release.get('at')} by "
                         f"{release.get('by')} ({release.get('reason')})" if release else "none"))
    print(f"candidates: {len(plan['candidates'])} frozen roots with no frozen ancestor")
    for hold in plan["holds"]:
        print("HOLD: " + hold)
    for kind, totals in plan["summary"].items():
        print(f"{kind.upper()}: {totals['nodes']} nodes, {totals['bytes']} B ({totals['bytes'] / 1_000_000:.6f} MB)")
        for reason, bucket in totals["by_reason"].items():
            print(f"  {reason}: {bucket['nodes']} nodes, {bucket['bytes']} B ({bucket['bytes'] / 1_000_000:.6f} MB)")
    for key, name in (("program", "program"), ("working", "Working notes")):
        entries = plan[key]
        print(f"MOVE ({name}): {len(entries)} subtrees, {sum(e['nodes'] for e in entries)} nodes, "
              f"{size_text(sum(e['bytes'] for e in entries))}")
        if key == "program" or list_all:
            for e in entries:
                print(f"  {label(e['row'])} · {e['nodes']} nodes · {size_text(e['bytes'])} · {e['why']}")
        elif entries:
            print("  (--list for every title)")
    print("WAITING (frozen, staying):")
    for e in plan["stays"]:
        print(f"  {label(e['row'])} · {e['nodes']} nodes · {size_text(e['bytes'])} — " + "; ".join(e["reasons"]))
    for session in facts.get("live") or ():
        if session.get("live"):
            print(f"LIVE: {session['id']} {session.get('role') or ''} · socket {session.get('socket') or '—'} · {session['why']}")
    for warning in plan["warnings"]:
        print("WARN: " + warning)


async def jcall(wf, family, verb, params, *, on_reply=None):
    from workflowy_invocation import WorkflowyToolError, tool_error
    text = await wf.call(family, verb, params)
    data = json.loads(text)
    if isinstance(data, dict) and on_reply is not None:
        on_reply(data)
    err = tool_error(data)
    if not isinstance(data, dict) or err or data.get("success") is not True:
        raise WorkflowyToolError(f"{family}.{verb}: {text[:400]}", error=err or None)
    return data


async def peek(wf, handle, recursive=False):
    return await jcall(wf, "anchor", "dock.peek", {"dock_handle": handle, "detail": "full",
                       "recursive": recursive, "descend_policy": "all", "include_completed": True})


@with_scry_artifacts
async def scry_source(wf, program, *, read_route="file", scry_dir=None, depth=None, keep_scry=False):
    """Consume one scry and clean its files plus its returned or proven own copy."""
    params = {"root_handle":program,"allow_anchor_dock":True,"size_limit":0}
    terrain, output = None, None
    if depth is not None:
        params["depth"] = depth
    if read_route == "file":
        artifacts = _SCRY_ARTIFACTS.get()
        output = artifacts.output()
        params.update({"size_limit":sys.maxsize,"output_file":str(output)})
        before = artifacts.before_scry()
    keystone, received = None, False
    def returned(reply):
        nonlocal keystone, received
        received = True
        keystone = artifacts.keystone(reply)
        if not reply.get("keystone_backup_path"):
            keystone = artifacts.identify_keystone(output, before)
    try:
        reply = await jcall(wf,"node","scry",params,on_reply=returned if output is not None else None)
        if output is not None:
            terrain = json.loads(output.read_text(encoding="utf-8"))
        return reply, terrain, output if output is not None and artifacts.keep else None
    finally:
        if output is not None:
            if not received:
                keystone = artifacts.identify_keystone(output, before)
            artifacts.consumed(output, keystone)


def _all_room_tenures(scope: str) -> list[dict]:
    """Every seats_tenures row for one program, drained fail-closed through oc_common.all_tenures."""
    from engine.room import Room
    from oc_common import all_tenures
    room = Room.open()
    try:
        rows = all_tenures(room, scope, index_only=True)
    finally:
        room.store.close()
    return [{**row, "execution": {"backend": row.get("backend"), "id": row.get("session")}}
            for row in rows]


async def _ancestors(wf, handle):
    """One scale-free ancestry read; a rows-only success envelope is accepted, an error reply is not."""
    from workflowy_invocation import WorkflowyToolError, tool_error
    text = await wf.call("node", "ancestors", {"node_handle": handle, "detail": "full",
                                              "metrics": False, "markers": False})
    data = json.loads(text)
    err = tool_error(data)
    if not isinstance(data, dict) or err or data.get("success") is False or not isinstance(data.get("rows"), list):
        raise WorkflowyToolError(f"node.ancestors: {text[:400]}", error=err or None)
    return data


# @beacon[
#   id=oc-archive-cut@read_program,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Reads the program's inventory: one validated complete tab-free scry (ids, parents, names, notes, bytes, times) and the root's parent, plus the root's pure raw program_interface block, read only to name the earlier-record Dock (its recent Conductor rows) and never for eligibility; the complete tenure history is read by read_facts. No ConductorState (A-2). The run owner cleans raw files and exact keystones unless kept.,
# ]
@with_scry_artifacts
async def read_program(wf, program, *, read_route="file", scry_dir=None, keep_scry=False):
    """One complete cached scry, file transport by default; no tab/preview use → (root, parent, rows, interface).

    The shared run owner cleans raw files and returned or uniquely fingerprinted
    keystones on success and failure. Only explicit keep leaves a read-artifact path.
    """
    started = time.perf_counter()
    reply, terrain, output = await scry_source(wf,program,read_route=read_route,scry_dir=scry_dir)
    inventory = inventory_from_scry(reply,terrain=terrain)
    del reply
    root, rows = inventory["root"], inventory["rows"]
    interface = (extract_yaml_block(root["note"], "program_interface") or {}).get("program_interface") or {}  # the raw block: the Dock's number only
    ancestry = await _ancestors(wf, root["id"])
    parent = ancestry["rows"][-2] if len(ancestry["rows"]) > 1 else {"id":root.get("parent_id"),"name":""}
    root["parent_id"] = ancestry["rows"][-1].get("parent_id",parent.get("id"))
    inventory["records"][0]["parent_id"] = root["parent_id"]
    root["_snapshot_records"] = inventory["records"]
    root["_rows"] = rows
    root["_read_warnings"] = []
    root["_read_seconds"] = time.perf_counter()-started
    root["_read_route"] = read_route
    root["_read_artifact"] = str(output) if output is not None else None
    return root, parent, rows, interface


# @beacon[
#   id=oc-archive-cut@read_facts,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Read each program's cut facts once: frozen roots, pins and release, work days, Room-backed live sessions and resolved sockets with typed host_unreachable or live_sessions_unclear hold codes, and freeze.verify for every candidate. Name unreadable facts and unavailable daemon verbs in the bundle so plan_cut retains the typed hold record.,
# ]
async def read_facts(wf, program, root, rows, interface=None):
    """{'freeze', 'unavailable', 'live', 'sockets', 'verified', 'verify_problem'}: plan_cut's facts bundle."""
    bundle = {"freeze": None, "unavailable": None, "live": None, "sockets": None, "verified": {}, "verify_problem": None}
    try:
        bundle["freeze"] = facts = await oc_freeze.program_facts(wf, program, rows, root["id"])
    except oc_freeze.FreezeUnavailable as error:
        bundle["unavailable"] = str(error)
        return bundle
    if not facts["readable"]:
        return bundle
    bundle["live"] = live = oc_freeze.live_sessions(root.get("ap_id") or program,
                                                    _all_room_tenures(root.get("ap_id") or program))
    bundle["sockets"] = await oc_freeze.live_sockets(wf, live, rows)
    found = candidate_ids(root, rows, facts)
    if found:
        try:
            reply = await oc_freeze.verify(wf, found)  # §4.7: the plan-time verify; a change contests the root
        except oc_freeze.FreezeUnavailable as error:
            bundle["unavailable"] = str(error)
            return bundle
        if reply.get("success") is not True:
            bundle["verify_problem"] = "freeze.verify failed: " + json.dumps(reply.get("error"), ensure_ascii=False)[:200]
        else:
            bundle["verified"] = {str(r["root"]): r.get("answer") for r in reply.get("results") or () if r.get("root")}
    return bundle


# @beacon[
#   id=oc-archive-cut@read_move_evidence,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Before one planned move, asks again for the facts of §6.2 and re-runs no planner: still beneath the program root under the same parent, no frozen page above it, the program's freeze facts read afresh (register, pins, release, work days), freeze.verify of it, the live sessions and their sockets; then ripeness on those facts, with the ancestors the daemon just answered, so a live or unclear socket at, inside or above the root keeps it (CF-21). Any fact it cannot read keeps the root (A-3).,
# ]
async def read_move_evidence(wf, root, entry, plan):
    """{'eligible', 'reasons', 'hold_codes', 'read_seconds'} for ONE planned move: the facts asked again, never
    a second planner. `hold_codes` carries the typed reason each unreadable fact kept it for (W7-P5b's wire)."""
    started = time.perf_counter()
    identifier, program = entry["row"]["uuid"], root["uuid"]
    result = {"eligible": False, "reasons": [], "hold_codes": [], "read_seconds": 0}

    def kept(reason, code=None):
        result["reasons"].append(reason)
        if code is not None:
            result["hold_codes"].append(code)
        return result

    try:
        path = (await jcall(wf, "node", "ancestors", {"node_handle": identifier, "detail": "full", "markers": False,
                                                     "metrics": False}))["rows"]
        if not path or path[-1].get("id") != identifier or program not in [r.get("id") for r in path[:-1]]:
            return kept("no longer under the program")
        if path[-1].get("parent_id") != entry.get("original_parent"):
            return kept("moved since the plan")
        rows = root.get("_rows") or []
        try:
            facts = await oc_freeze.program_facts(wf, program, rows, program)
            reply = await oc_freeze.verify(wf, identifier)
        except oc_freeze.FreezeUnavailable as error:
            return kept(str(error), code="freeze_unavailable")
        if not facts["readable"]:
            return kept("the freeze facts cannot be read: " + "; ".join(facts["problems"]),
                        code="freeze_facts_unread")
        if ((facts.get("status") or {}).get("register") or {}).get("malformed"):
            return kept("the freeze register has malformed lines", code="freeze_register_malformed")
        freeze_tag, pin_tag = mark_tags(facts)
        registered = {str(e["root"]) for e in facts["roots"] if e.get("root") and e.get("status") == "frozen"}
        above = path[path.index(next(r for r in path if r.get("id") == program)):-1]
        for row in above:
            if row.get("id") in registered or freeze_tag in oc_freeze._norm(inventory_row({**row, "note": None})["tags"]):
                return kept(f"now inside the frozen page {str(row.get('id'))[:8]}")
        if reply.get("success") is not True:
            return kept("freeze.verify failed", code="verify_failed")
        live = oc_freeze.live_sessions(root.get("ap_id") or program, plan.get("registry") or ())
        sockets = await oc_freeze.live_sockets(wf, live, rows)
        if not live["readable"]:
            for code in sorted(live.get("hold_codes") or {"live_sessions_unclear"}):
                if code not in result["hold_codes"]:
                    result["hold_codes"].append(code)
            return kept("live sessions unclear: " + "; ".join(live["notes"]))
        if sockets["unresolved"]:
            if "live_socket_unclear" not in result["hold_codes"]:
                result["hold_codes"].append("live_socket_unclear")
            return kept("live sessions unclear: " + "; ".join(
                live["notes"] + [f"{u['socket']} {u['why']}" for u in sockets["unresolved"]]))
        entries = {str(e["root"]): e for e in facts["roots"] if e.get("root")}
        own = entries.get(identifier)
        pinned = {str(p.get("node")) for p in facts["pins"] if p.get("node")}
        pinned |= {r["id"] for r in rows if pin_tag in oc_freeze._norm(r.get("tags"))}
        verified = {str(r["root"]): r.get("answer") for r in reply.get("results") or () if r.get("root")}
        ripe, _why, reasons = ripeness(identifier, entry=own, marked=bool(own and own.get("marked")),
                                       members=set(entry["member_ids"]), facts=facts, pinned=pinned, sockets=sockets,
                                       verified=verified, now=time.time(),
                                       above=[str(row.get("id")) for row in above])
        if not ripe:
            return kept("; ".join(reasons))
        result["eligible"] = True
        return result
    finally:
        result["read_seconds"] = time.perf_counter()-started


def created_id(ack):
    detail = ack.get("detail") or {}
    return detail.get("uuid") or (detail.get("root_node_ids") or [None])[0]


# @beacon[
#   id=oc-archive-cut@apply_cut,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Moves each ripe frozen root, one governed node.move at a time, after its per-move recheck (read_move_evidence: the §6.2 facts asked again); creates or resumes the scope-kind earlier-record Dock beside the root and its note-kind Working-notes lane with ap_id auto only for a move the recheck allows; no confirmed moves means no cut receipt or pending export. The receipt names every moved frozen root for the archive step's verify.,
# ]
async def apply_cut(wf, root, parent, plan, print_next=True):
    """Sequential confirmed moves, each after its recheck of the §6.2 facts.

    Creates destinations only after a candidate passes its recheck. Returns None when
    nothing moves, without a cut ledger entry or export instructions; otherwise returns
    the pending-export receipt.
    """
    dock, earlier, name, path = None, None, None, None
    moved = []
    kept_codes = plan.setdefault("recheck_kept_codes", [])

    async def destination_for(lane):
        nonlocal dock, earlier, name, path
        if dock is None:
            name, path, _ = archive_target(root, plan["number"])
            siblings = (await peek(wf, parent["id"]))["rows"]
            dock = next((r for r in siblings if title(r) == name), None)
            if dock is None:
                note = (f"Moved out of {root.get('ap_id') or root['uuid']} (Conductor -{plan['number']:03d}, "
                        f"{datetime.now(timezone.utc).date()}), from {title(parent)}: frozen pages that waited out "
                        "their window (MasterSpec [ap:NMAS6N] §6), this program's earlier record, part of its "
                        "history ([ap:IABDLR]).")
                root_tag = record_kinds.program_root_tag()
                ack = await jcall(wf, "anchor", "dock.create", {"topic": name, "description": note,
                    "parent_handle": parent["id"], "local": True, "record_kind": "scope",
                    "extra_tags": [t for t in root.get("tags", []) if t.lstrip("#") != root_tag]})
                uuid = created_id(ack)
                if not uuid:
                    raise RuntimeError(f"dock.create returned no UUID: {ack}")
                dock = {"uuid": uuid, "name": name}
                print(f"Created earlier-record Dock: {uuid}", flush=True)
            else:
                print(f"Resuming earlier-record Dock: {label(dock)}", flush=True)
            if not dock.get("ap_id"):
                ack = await jcall(wf, "anchor", "point.assign_id", {"node_handle": dock["uuid"], "ap_id": "auto",
                                                                  "record_kind": "scope"})
                ap = ack.get("ap_id") or (ack.get("detail") or {}).get("ap_id")
                dock["ap_id"] = (ap if ap.startswith("[ap:") else f"[ap:{ap}]") if ap else dock["uuid"]
            print(f"Earlier record: {dock['ap_id']}", flush=True)
        if lane == "program":
            return dock["uuid"]
        if earlier is None:
            children = (await peek(wf, dock["uuid"]))["rows"]
            earlier = next((r["uuid"] for r in children if title(r) == EARLIER_WORKING), None)
            if earlier is None:
                ack = await jcall(wf, "node", "etch", {"parent_handle": dock["uuid"], "record_kind": "note",
                    "nodes": [{"name": EARLIER_WORKING, "ap_id": "auto"}]})
                earlier = created_id(ack)
                if not earlier:
                    raise RuntimeError(f"etch returned no UUID: {ack}")
        return earlier

    async def move_current(entry, lane):
        identifier = entry["row"]["uuid"]
        proof = await read_move_evidence(wf, root, entry, plan)
        print("RECHECK: " + json.dumps({"candidate": identifier, "seconds": proof["read_seconds"],
                                        "eligible": proof["eligible"],
                                        "hold_codes": sorted(set(proof.get("hold_codes") or ()))}), flush=True)
        if not proof["eligible"]:
            for code in proof.get("hold_codes") or ():
                if code not in kept_codes:
                    kept_codes.append(code)
            print(f"KEPT NOW ({lane}): {label(entry['row'])} — " + "; ".join(proof["reasons"]), flush=True)
            return
        destination = await destination_for(lane)
        await jcall(wf, "node", "move", {"node_handle": identifier, "parent_handle": destination, "position": "bottom"})
        moved.append(entry)
        print(f"MOVED ({lane}): " + label(entry["row"]), flush=True)

    try:
        for e in plan["program"]:
            await move_current(e, "program")
        for e in plan["working"]:
            await move_current(e, "Working notes")
    except BaseException:
        print(f"STOPPED: {len(moved)} confirmed moves above; inspect the last attempted move before rerunning. "
              f"Earlier-record Dock: {dock['uuid'] if dock else 'not created'}", file=sys.stderr, flush=True)
        if moved:
            record_cut(root, plan, dock, name, path, moved, stopped=True)
        raise
    if not moved:
        return None
    dock_id = dock["uuid"]
    try:  # the whole Dock as it stands, earlier resumed runs included: what its export must hold
        dock_nodes = 1 + len((await peek(wf, dock_id, recursive=True))["rows"])
    except (RuntimeError, ValueError, KeyError, TypeError):
        dock_nodes = None
    receipt = record_cut(root, plan, dock, name, path, moved, dock_nodes=dock_nodes)
    if print_next:
        print(f"Cut complete: {len(moved)} subtrees moved. Root note was not edited; add its earlier-record link.")
        print_next_calls(root, dock_id, name, plan["number"], path, frozen=receipt["frozen_roots"])
        print("Or export every pending cut in one batch: oc.sh archive_daily --export-only --apply")
    return receipt


def ledger_path():
    """The cut ledger: one JSON line per cut, export and delete (OC_ARCHIVE_LEDGER overrides)."""
    return Path(os.environ.get("OC_ARCHIVE_LEDGER") or
                Path.home() / ".local/state/opencode-companion/archive/cuts.jsonl")


def ledger_append(event):
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), **event}, ensure_ascii=False) + "\n")


def ledger_read():
    try:
        lines = ledger_path().read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except ValueError:
            continue  # a torn last line from a killed writer is not a record
    return events


def recorded_placements(events, root_id, program_ap):
    """Everything the ledger records about one program's moved roots' original placement, plus each
    Dock's moved-root order.

    Returns ({root: [{"placement": {"original_parent", "after", "before"}, "source": "cut" | "placement",
                     "dock": <uuid>, "position": <ledger line index>}, ...]},
             {dock: [moved root, ... in recorded order]}).
    Items pass through exactly as recorded, well-formed or not; the history reader judges validity. A
    line with no attributable root (a torn line, an event without `placements`) contributes nothing,
    as does an older receipt without the field. Cut receipts carry source "cut", attestation events
    "placement". When one root has several different placements they are all returned: a conflict
    stays visible here and is never resolved. The moved-root order prefers the Dock's `cut` receipts'
    `frozen_roots` in ledger order and falls back, for a Dock with no receipt order, to its `placement`
    events' roots in ledger order."""
    by_root, cut_order, event_order = {}, {}, {}
    for position, event in enumerate(events):
        if not isinstance(event, dict) or event.get("program") not in (program_ap, root_id):
            continue
        dock = event.get("dock")
        items = event.get("placements")
        if not isinstance(items, list):
            items = []
        source = "placement" if event.get("event") == "placement" else "cut"
        for item in items:
            if not isinstance(item, dict) or not item.get("root"):
                continue
            by_root.setdefault(str(item["root"]), []).append(
                {"placement": {key: item.get(key) for key in ("original_parent", "after", "before")},
                 "source": source, "dock": dock, "position": position})
        if dock is None:
            continue
        order = event.get("frozen_roots") or [item.get("root") for item in items
                                              if isinstance(item, dict) and item.get("root")]
        target = cut_order if event.get("event") == "cut" else event_order
        merged = target.setdefault(str(dock), [])
        merged.extend(str(root) for root in order if str(root) not in merged)
    dock_order = dict(event_order)
    for dock, order in cut_order.items():
        if order:
            dock_order[dock] = order
    return by_root, dock_order


def record_cut(root, plan, dock, name, path, moved, stopped=False, dock_nodes=None):
    """The cut's receipt, appended to the ledger as pending export; dock_nodes is the whole Dock's count.

    `placements` records each moved entry's original parent and after/before order anchors, in move
    order, so the history reader can reconstruct where each frozen root stood; an entry without an
    original parent (an older plan, a test fixture) is left out, never filled in."""
    receipt = {"event": "cut", "program": root.get("ap_id") or root["uuid"], "root": root["uuid"],
               "program_title": title(root), "dock": dock["uuid"], "dock_ap": dock.get("ap_id"), "name": name,
               "file": str(path), "number": plan["number"], "moved": len(moved),
               "nodes": sum(e.get("nodes", 0) for e in moved), "bytes": sum(e.get("bytes", 0) for e in moved),
               "working_lane": sum(1 for e in moved if e.get("level") == "Working notes"),
               "frozen_roots": [e["row"]["uuid"] for e in moved],  # what the archive step verifies (§4.8)
               "stopped": stopped, "dock_nodes": dock_nodes,
               "placements": [{"root": e["row"]["uuid"], "original_parent": e.get("original_parent"),
                               "after": e.get("after"), "before": e.get("before")}
                              for e in moved if e.get("original_parent")]}
    ledger_append(receipt)
    return receipt


def archive_target(root, number, now=None):
    """(Archive name, Windows path, local path) for a cut at -NNN or a sealed head (number=None).

    The frozen name and file come first; a repeat cut under the same Conductor
    number (daily cuts) gains the UTC date, then the time, so no archive file is
    ever overwritten and each piece keeps its own name.
    """
    now = now or datetime.now(timezone.utc)
    base = title(root) if number is None else f"{title(root).split(' — ', 1)[0]} · earlier record, cut at -{number:03d}"
    slug = re.sub(r"[^a-z0-9]+", "-", title(root).split(" — ", 1)[0].lower()).strip("-")
    if len(slug) > 60:  # a whole program title would push the Windows path past 260 characters
        slug = slug[:60].rsplit("-", 1)[0]
    ap = re.search(r"\[ap:([^\]]+)\]", root.get("ap_id") or "")
    ident = ap[1] if ap else root["uuid"][:8]
    stem = f"program-{slug or 'untitled'}-{ident}" if number is None else f"{slug}-{ident}-earlier-record-{number:03d}"
    local = Path(oc_history_settings.load().library_dir) / "workflowy"
    for name_suffix, file_suffix in (("", ""), (f" · {now:%Y-%m-%d}", f"-{now:%Y%m%d}"),
                                     (f" · {now:%Y-%m-%d %H%M%S}Z", f"-{now:%Y%m%dT%H%M%S}Z")):
        file = stem + file_suffix + ".json"
        if not os.path.lexists(local / file):
            return base + name_suffix, workflowy_folder() / file, local / file
    raise RuntimeError(f"archive file names for {base} are all taken in {local}")


def workflowy_folder():
    """The Manager Library's workflowy/ folder (settings library_dir) as the Windows path the daemon writes to."""
    parts = PurePosixPath(oc_history_settings.load().library_dir, "workflowy").parts
    if len(parts) > 3 and parts[:2] == ("/", "mnt") and len(parts[2]) == 1:
        return PureWindowsPath(parts[2].upper() + ":\\", *parts[3:])
    return PureWindowsPath(*parts)


def print_next_calls(root, dock_id, name, number, path=None, frozen=()):
    """The archive step by hand (§6.3, §4.8): a refresh first (the moves just made keep their former sibling
    positions in the daemon's cache until one, and the delete's fingerprint includes child order), export, the one
    refresh, verify every moved frozen root, commit what is leaving to nexus-data (the hand path's checkpoint, plan
    [ap:UGRFST] §C), then the delete that names its verified export."""
    path = str(path or archive_target(root, number)[1])
    print("Next calls (export/delete are the Manager's, not this script's):")
    print("  First a refresh, so the export holds Workflowy's order for the roots just moved:")
    for family, verb, params in (
        ("system", "cache.refresh", {}),
        ("node", "export", {"node_handle": dock_id, "output_file": path, "archive_name": name}),
        ("system", "cache.refresh", {}),
        ("node", "freeze.verify", {"handles": list(frozen)}),
        ("node", "delete", {"node_handle": dock_id, "verified_export": path}),
        ("system", "archives.list", {}),
    ):
        if verb == "delete":
            command = shlex.join(["bash", str(stable_entry("scripts/oc.sh", origin=__file__)), "export", "now",
                                  dock_id, "--reason", name])
            print(f'  {command} '
                  "(nexus-data: exit 1 stops here, nothing deleted; exit 2, not set up: go on)")
            print("  Only after export returns verified: true and freeze.verify answers equal for every root, "
                  "and the export now line above, delete the Dock:")
        print(f"  {family}(verb={verb!r}, params={json.dumps(params, ensure_ascii=False)})")


async def run(args):
    if getattr(args, "attest_snapshot", None):
        return run_attestation(args)
    if getattr(args, "snapshot", None):
        snapshot = json.loads(Path(args.snapshot).read_text(encoding="utf-8"))
        plan = plan_from_snapshot(snapshot, args.program, args.dock_tags)
        if getattr(args,"plan_out",None):
            Path(args.plan_out).write_text(json.dumps(plan_manifest(plan),ensure_ascii=False,indent=2,default=str)+"\n",encoding="utf-8")
        print_plan(plan, args.list)
        print("OFFLINE DRY RUN: snapshot only; nothing written.")
        return 0
    started = time.perf_counter()
    with scry_artifacts(getattr(args,"scry_dir",None), getattr(args,"keep_scry",False)):
        async with Workflowy() as wf:
            read_options = {}
            if getattr(args,"read_route","file") != "file":
                read_options["read_route"] = args.read_route
            if getattr(args,"scry_dir",None):
                read_options["scry_dir"] = args.scry_dir
            print(f"READ: node.scry ({getattr(args,'read_route','file')}), complete notes, supplied Dock vocabulary; no tab required",flush=True)
            root, parent, rows, interface = await read_program(wf, args.program,**read_options)
            first_read = time.perf_counter()-started
            facts = await read_facts(wf, args.program, root, rows, interface)
            plan = plan_cut(root, rows, facts, interface=interface)
            plan["warnings"] = root.get("_read_warnings",[])+plan["warnings"]
            plan["read_route"] = root.get("_read_route","file")
            plan["read_artifact"] = root.get("_read_artifact")
            plan["timings"] = {"first_read_seconds":first_read,"full_plan_seconds":time.perf_counter()-started,
                               "reader_seconds":root.get("_read_seconds")}
            print("TIMING: " + json.dumps(plan["timings"]),flush=True)
            if getattr(args,"inventory_out",None):
                frozen = {"snapshot_schema_version":1,"snapshot_timestamp":datetime.now(timezone.utc).isoformat(),"inventory_complete":True,"read_warnings":root.get("_read_warnings",[]),
                          "nodes_export":{"nodes":root["_snapshot_records"]}}
                Path(args.inventory_out).write_text(json.dumps(frozen,ensure_ascii=False),encoding="utf-8")
            if getattr(args,"plan_out",None):
                Path(args.plan_out).write_text(json.dumps(plan_manifest(plan),ensure_ascii=False,indent=2,default=str)+"\n",encoding="utf-8")
            print_plan(plan, args.list)
            if args.move_root_to:
                print(f"THEN: move the slimmed root {label(root)} from {title(parent)} to the bottom of {args.move_root_to}; "
                      "the earlier-record Dock stays where the root was.")
            if args.apply:
                if plan["holds"]:
                    print("HELD: nothing moves (A-3): " + "; ".join(plan["holds"]), flush=True)
                else:
                    await apply_cut(wf, root, parent, plan)
                if args.move_root_to:
                    await jcall(wf, "node", "move", {"node_handle": root["uuid"], "parent_handle": args.move_root_to,
                                                     "position": "bottom"})
                    print(f"MOVED ROOT: {label(root)} → {args.move_root_to}", flush=True)
            else:
                print("DRY RUN: nothing written. Use --apply to move.")
    return 0


def plan_manifest(plan):
    """Evidence JSON without duplicating note bodies or frozen source records."""
    result = {k:v for k,v in plan.items() if k not in ("program","working","stays") and not k.startswith("_")}
    for key in ("program","working","stays"):
        result[key] = [{**{k:v for k,v in e.items() if k != "row"},
                        "row":{k:e["row"].get(k) for k in ("id","uuid","name","parent_id","created_at","modified_at","completed","self_bytes")}} for e in plan[key]]
    return result


def attest_placements(snapshot, program, dock, frozen_roots, *, cut_at=None, cut_ats=(),
                      snapshot_path=None, sha256=None):
    """One append-only `placement` event for older cuts, attested from a retained pre-cut inventory
    snapshot (the `--inventory-out` shape, read through inventory_from_snapshot and program_tree).

    Mechanical checks, each refusing by name: the snapshot is marked complete and the adapter raises
    nothing; it holds no parent-pointer cycle; its root is this program's root; its timestamp is
    strictly earlier than the `at` of every cut receipt whose roots it attests — a snapshot taken at
    or after a cut proves nothing; each frozen root present under a parent inside the program gets
    exactly the placement the planner would have computed from that snapshot (order_anchors); a root
    absent from the snapshot, or whose snapshot parent lies outside the program, is reported in
    `unplaced` with its reason. The snapshot proves each node's parent and sibling order at its
    `snapshot_timestamp`, nothing later: `evidence.placement_as_of` names that moment beside
    `evidence.cut_at`, and the window up to the cut is unobserved. Nothing is appended here;
    appending is the caller's explicit act."""
    if not snapshot.get("inventory_complete"):
        raise ValueError("attestation refused: the snapshot is not marked inventory_complete")
    records = nexus_adapter.parse_inventory_snapshot(snapshot).nodes
    if parent_cycles(records):
        raise ValueError("attestation refused: parent-pointer cycle in the snapshot")
    try:
        inventory = inventory_from_snapshot(snapshot, program)
    except ValueError as error:
        raise ValueError(f"attestation refused: the snapshot inventory cannot be read: {error}") from error
    if any(w.startswith("parent_pointer_cycle") for w in inventory["warnings"]):
        raise ValueError("attestation refused: parent-pointer cycle in the snapshot")
    root_row = inventory["root"]
    if program not in (root_row.get("ap_id"), root_row["id"], root_row["uuid"]):
        raise ValueError(f"attestation refused: the snapshot's root {root_row['id']} is not this "
                         f"program's root ({program})")
    stamp = snapshot.get("snapshot_timestamp")
    moment = unix_time(stamp)
    if moment is None:
        raise ValueError("attestation refused: the snapshot has no readable snapshot_timestamp")
    checked = []
    for at in cut_ats:
        cut_moment = unix_time(at)
        if cut_moment is None:
            raise ValueError(f"attestation refused: the cut receipt's time is unreadable ({at!r})")
        if moment >= cut_moment:
            raise ValueError(f"attestation refused: the snapshot ({stamp}) is not earlier than the cut "
                             f"receipt at {at}; a snapshot taken after the cut proves nothing")
        checked.append((cut_moment, at))
    _proot, program_by_id, children = program_tree(root_row, inventory["rows"])
    placements, unplaced = [], []
    for identifier in frozen_roots:
        row = program_by_id.get(str(identifier))
        if row is None:
            unplaced.append({"root": str(identifier), "why": "absent from the snapshot"})
            continue
        parent = row.get("parent_id")
        if parent is None or parent not in program_by_id:
            unplaced.append({"root": str(identifier), "why": "its snapshot parent lies outside the program"})
            continue
        after, before = order_anchors(children, parent, row["id"])
        placements.append({"root": row["id"], "original_parent": parent, "after": after, "before": before})
    if cut_at is None and checked:
        cut_at = max(checked)[1]
    evidence = {"snapshot": snapshot_path, "sha256": sha256, "snapshot_timestamp": stamp,
                "placement_as_of": stamp, "cut_at": cut_at}
    return {"event": "placement", "program": root_row.get("ap_id") or root_row["id"], "root": root_row["id"],
            "dock": dock, "placements": placements, "unplaced": unplaced, "evidence": evidence}


# @beacon[
#   id=oc-archive-cut@run_attestation,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The older-cut attestation command path: offline (no daemon connection), reads one retained pre-cut inventory snapshot plus the ledger's own cut receipts for the named Dock, refuses a Dock no receipt names, prints the append-only placement event as a dry run by default, and appends it through ledger_append only on --attest-apply; it never plans or moves anything and never edits the original receipt line.,
# ]
def run_attestation(args):
    """Dry-run by default: build and print the placement event; --attest-apply appends it."""
    receipts = [e for e in ledger_read()
                if isinstance(e, dict) and e.get("event") == "cut" and e.get("dock") == args.attest_dock
                and args.program in (e.get("program"), e.get("root"))]
    if not receipts:
        raise ValueError(f"attestation refused: no cut receipt names Dock {args.attest_dock} for "
                         f"{args.program}; its moved-root set is not recorded")
    source = Path(args.attest_snapshot)
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    snapshot = json.loads(data)
    roots = list(dict.fromkeys(str(root) for receipt in receipts for root in receipt.get("frozen_roots") or ()))
    event = attest_placements(snapshot, args.program, args.attest_dock, roots,
                              cut_ats=[receipt.get("at") for receipt in receipts],
                              snapshot_path=str(source), sha256=digest)
    print(json.dumps(event, ensure_ascii=False, indent=2))
    print(f"Placement is as of the snapshot ({event['evidence']['placement_as_of']}); the window from "
          "the snapshot up to the cut is unobserved.")
    if args.attest_apply:
        ledger_append(event)
        print(f"APPENDED: one placement event for Dock {args.attest_dock} "
              f"({len(event['placements'])} placed, {len(event['unplaced'])} unplaced).")
    else:
        print("DRY RUN: nothing written. Add --attest-apply to append this event.")
    return 0


# @beacon[
#   id=oc-archive-cut@main,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Previews the cut of ripe frozen roots (§6) from tab-free scry plus the freeze facts, or offline rows (where nothing ripens), and optionally applies rechecked moves, recording each cut in the ledger for archive_daily's export; a held program moves nothing. --attest-snapshot attests an older cut's placements offline from a retained pre-cut inventory snapshot (dry run by default, --attest-apply appends). Raw reads and exact keystones are cleaned by default with explicit keep-scry retention. SIGTERM/SIGHUP interrupt the cut only while it runs: the caller's handlers come back on return.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("program")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--apply", action="store_true", help="move the planned subtrees (default: dry run)")
    source.add_argument("--snapshot", metavar="FILE", help="offline dry run from a frozen nodes-export snapshot; no daemon connection")
    source.add_argument("--attest-snapshot", metavar="FILE",
                        help="attest an older cut's placements from a retained pre-cut inventory snapshot "
                             "(offline, no daemon connection; dry run prints the placement event)")
    parser.add_argument("--attest-dock", metavar="HANDLE",
                        help="the earlier-record Dock whose cut receipts the snapshot attests (needs --attest-snapshot)")
    parser.add_argument("--attest-apply", action="store_true",
                        help="append the attested placement event to the ledger (default: dry run)")
    parser.add_argument("--dock-tags", action="append", help="offline Dock base vocabulary (repeatable); default: config/nexus_vocab.toml")
    parser.add_argument("--inventory-out",metavar="FILE",help="save the exact complete live inventory as an offline snapshot")
    parser.add_argument("--plan-out",metavar="FILE",help="save compact dry-run plan evidence without note bodies")
    parser.add_argument("--read-route",choices=("file","inband"),default="file",help="live scry transport (default file; inband is an explicit diagnostic alternative)")
    parser.add_argument("--scry-dir",help="Windows-accessible temporary root (or OC_ARCHIVE_CUT_SCRY_DIR; default /mnt/c/tmp); cleaned unless --keep-scry")
    parser.add_argument("--keep-scry",action="store_true",help="keep this run's raw scry files and owned keystone copies for inspection")
    parser.add_argument("--list", action="store_true", help="list every Working-notes title to move")
    parser.add_argument("--move-root-to", metavar="HANDLE",
                        help="after the cut, move the slimmed program root under this node (e.g. the current Manager "
                             "Session Dock), so the session it was born in can be exported whole")
    args = parser.parse_args(argv)
    if (getattr(args, "attest_dock", None) or getattr(args, "attest_apply", False)) \
            and not getattr(args, "attest_snapshot", None):
        parser.error("--attest-dock and --attest-apply need --attest-snapshot")

    def interrupted(signum, frame):
        raise KeyboardInterrupt(f"signal {signum}")  # asyncio cancels the cut, which records its confirmed moves
    # Restored on return: an in-process caller (tests, the daily) must not inherit a handler that turns
    # its own later SIGTERM into a KeyboardInterrupt.
    previous = {signum: signal.signal(signum, interrupted) for signum in (signal.SIGTERM, signal.SIGHUP)}
    try:
        if args.apply:
            # oc.sh runs in WSL. Serialize cuts, waiting rather than overlapping writes.
            import fcntl
            with open(f"{tempfile.gettempdir()}/oc_archive_cut.lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                return asyncio.run(run(args))
        return asyncio.run(run(args))
    except (ValueError, RuntimeError, KeyError, OSError) as error:
        print(f"archive_cut: {error}", file=sys.stderr)
        return 1
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)


if __name__ == "__main__":
    raise SystemExit(main())
