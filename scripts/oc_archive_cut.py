#!/usr/bin/env python3
"""Plan a live program's earlier-record cut; --apply moves it, never exports/deletes it."""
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
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import oc_history_settings
from oc_view import Workflowy, extract_yaml_block
from oc_archive_inventory import (HANDLE_RE, HandleIndex, decode_cut_state, decode_record,
                                  handle_tokens, inventory_row, parent_cycles, scope_entry_handles, structured_scope,
                                  subtree_ids, target_field)
from oc_archive_inventory import inventory_from_snapshot
from oc_archive_inventory import DOCK_TAGS, InventoryIncomplete, history_locator_references, inventory_from_scry, is_keep_history
from oc_archive_inventory import WORKING, is_working_notes
from oc_archive_inventory import unix_time as timestamp
from oc_registry import ARCHIVE_KEY, POINTER, read_registry, registry_in_inventory
SCRY_DIR = Path("/mnt/c/tmp")
_SCRY_ARTIFACTS = ContextVar("archive_cut_scry_artifacts", default=None)


# @beacon[
#   id=oc-archive-cut@fixture_marks,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The planner and narrow recheck keep root control records and the typed Conductor sessions archive writable; Doctrine-pointers and Working-notes placement stays connective and standing Briefs keep at any depth. The archive has no human-view or expanded program tag.,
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
        if title(row).startswith("📚 Doctrine pointers") or is_working_notes(row, root_id):
            marks.append(("placement_fixture", "connective"))
        if any(t.lstrip("#").split("--")[0] == "prog-ledger" for t in tags):
            marks.append(("fixture", "subtree"))
        if any(t.lstrip("#").split("--")[0] == "prog-skyview" for t in tags):
            marks.append(("SkyView", "subtree"))
    if "Brief" in title(row) and re.search(r"\bstanding\b", title(row), re.I):
        marks.append(("Brief", "subtree"))
    return marks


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


FINAL = "⚖️ CONSOLIDATION · accepted · FINAL"
EARLIER_WORKING = WORKING + " · earlier"
# Write-once records closed by their own tag family at their own record time, at any
# depth (C-6 §6.5 kind 4 and its proposed siblings). Keeps, writers and scopes still win.
TAG_CLOSURES = (("prog-steer", "exchange_record"), ("prog-closed", "declared_closed"))
NAVIGATOR_STEER_RE = re.compile(r"^Steer:\s*(?:no|review_audit|ask_human)\b", re.I)
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})([^\n]*)\n(.*?)^[ \t]*\1[ \t]*$", re.M | re.S)
STRIP_FENCE_RE = re.compile(r"(```|~~~)[^\n]*\n.*?\1", re.S)


def title(row):
    """Ordinary title, without its AP-ID or trailing tags."""
    text = row.get("title") or row.get("name") or ""
    return re.sub(r"\s+#[\w-]+", "", re.sub(r"^\[ap:[^\]]+\]\s*", "", text)).strip()


def handles(value):
    """Normalize only handle-valued fields; ordinary prose is not a keep-list."""
    return handle_tokens(value)


def resolved_in_flight(row):
    """LG2: only Boolean true or the initial word in the status FIELD resolves."""
    return isinstance(row, dict) and (row.get("resolved") is True or
        isinstance(row.get("status"), str) and re.match(r"^resolved\b", row["status"], re.I) is not None)


def selected_scopes(state):
    numbered = [(int(m[1]), k) for k in state if (m := re.fullmatch(r"active_scopes_(\d+)", str(k)))]
    key = max(numbered)[1] if numbered else "active_scopes" if "active_scopes" in state else None
    value = state.get(key) if key else None
    return key, value, [value] if isinstance(value, str) else value if isinstance(value, list) else None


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


# @beacon[
#   id=oc-archive-cut@close_evidence,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Finds own accepted FINAL and Result close lineages, C1 typed root records and root audit Docks with one settled verdict child, then write-once records at any depth: prog-steer/prog-closed tag families and finished Navigator sockets, each at its own latest record time; child subtrees count in close time and later non-lineage edits retain candidates.,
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


def navigator_finished(note):
    """The Navigator manual's finished socket: a `For the human →` pointer, its `Steer:` line last."""
    lines = [line.strip() for line in strip_fences(note).splitlines() if line.strip()]
    return bool(lines and NAVIGATOR_STEER_RE.match(lines[-1]) and
                any(line.startswith("For the human →") for line in lines))


# @beacon[
#   id=oc-archive-cut@plan_cut,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Plans maximal closed subtrees with shared fixtures and scope roles; the Conductor registry archive stays writable and its full rows preserve newest Briefs and cut numbering. Unresolved tokens retain their existing diagnostics; per-run keep overrides stay explicit and reported.,
# ]
def plan_cut(root, rows, interface, state, finished=False, narrow=(), empty_keep=False):
    """Pure row planner: hard subtree keeps win; connective keeps expose siblings.

    narrow (one explicit run, --narrow-keep): a node the keep list names is kept as
    placement, not as its whole subtree; each handle must name exactly one program
    node that the list names. empty_keep (--empty-keep): see decode_cut_state. Both
    are returned in keep_overrides/keep_source for the printout and the receipts.

    Multi-handle entries resolve or diagnose every identifier-shaped target,
    including mnemonic continuations and explicit subtree wrappers. There is
    no global written-date retention and no title-based scope closure. With
    missing note/state evidence the affected candidate is retained and reported.
    --finished ignores frozen scope/writer rows, not fixtures or explicit keeps.
    Fixture reasons/extents are shared unchanged with the current-ancestry recheck.
    Scope roles are also shared: unresolved tokens never select the primary;
    newly recognized primaries stay terminal and never soften another old keep.
    A non-Dock primary ancestor needs the same candidate-local FINAL proof as
    read_move_evidence; enclosing a different anchor alone cannot authorize a move.
    """
    root = inventory_row(root)
    all_rows = [inventory_row(r, i) for i, r in enumerate(rows)]
    interface = registry_in_inventory(interface, all_rows)
    index = HandleIndex([*all_rows, root])
    root_id = root["id"]
    program = {r["id"]: r for r in all_rows if r.get("in_program", True)}
    program[root_id] = root
    children = defaultdict(list)
    for identifier, row in program.items():
        if identifier != root_id:
            children[row.get("parent_id")].append(identifier)
    for identifiers in children.values():
        identifiers.sort(key=lambda i: program[i]["order"])
    reachable = list(subtree_ids(root_id, children))
    program = {i: program[i] for i in reachable}
    members = {i: set(subtree_ids(i, children)) for i in program}
    decoded = decode_cut_state(state, list(index.rows.values()), finished=finished, empty_keep=empty_keep)
    state, keep = decoded["state"], decoded["keep"]
    warnings = decoded["warnings"][:]
    warnings.extend("parent_pointer_cycle: " + " -> ".join(c) for c in parent_cycles(list(program.values())))
    closures, finals = close_evidence(list(program.values()), index, members,root_id=root_id, warnings=warnings)
    working_notes = [i for i in children.get(root_id, []) if is_working_notes(program[i], root_id)]
    if len(working_notes) > 1:
        warnings.append("working_notes_duplicate: " + ", ".join(label(program[i]) for i in working_notes))
    narrowed = {}
    for handle in narrow:
        ids = [i for i in index.candidates(handle) if i in program]
        if len(ids) != 1:
            raise ValueError(f"--narrow-keep {handle}: " + ("ambiguous" if ids else "not a node of this program"))
        narrowed[ids[0]] = handle
    marks, tokens_read = defaultdict(list), []

    def ancestors(identifier):
        seen = set()
        current = program.get(identifier, {}).get("parent_id")
        while current in program and current not in seen:
            seen.add(current)
            yield current
            current = program[current].get("parent_id")

    def mark(identifier, reason, extent="subtree", source=None):
        if identifier not in program:
            return
        source = source or identifier
        targets = members[identifier] if extent == "subtree" else {identifier}
        for target in targets:
            entry = {"reason": reason, "extent": extent, "source": source}
            if entry not in marks[target]:
                marks[target].append(entry)
        for ancestor in ancestors(identifier):
            entry = {"reason": "connective_path", "extent": "connective", "source": identifier}
            if entry not in marks[ancestor]:
                marks[ancestor].append(entry)

    def resolve_targets(value, context):
        tokens = list(dict.fromkeys(handle_tokens(value, index.ap)))
        if not tokens:
            warnings.append(f"{context}: no handle in entry {value!r}")
        result = []
        for token in tokens:
            resolved = index.resolve(token, warnings, context)
            candidates = [resolved["id"]] if resolved else index.candidates(token)
            tokens_read.append({"field": context, "token": token, "ids": candidates[:], "ambiguous": len(candidates) > 1})
            result.extend(candidates)
        return list(dict.fromkeys(result))

    def hard_targets(value, reason):
        for identifier in resolve_targets(value, reason):
            mark(identifier, reason)

    mark(root_id, "program_root", "connective")
    if keep is None:
        mark(root_id, "keep_writable_unavailable")
    keep_targets, overrides = {}, []
    for value in (keep or {}).get("nodes", []):
        for identifier in resolve_targets(value, "keep_writable"):
            keep_targets.setdefault(identifier, []).append(value)
            if identifier in narrowed:
                mark(identifier, "keep_writable_narrowed", "connective")
            else:
                mark(identifier, "keep_writable")
    for identifier, handle in narrowed.items():
        if identifier not in keep_targets:
            raise ValueError(f"--narrow-keep {handle}: the keep list does not name {label(program[identifier])}")
        overrides.append({"override": "--narrow-keep", "handle": handle, "id": identifier, "label": label(program[identifier]),
                          "entries": keep_targets[identifier], "keep_source": decoded["keep_source"]})
    if decoded["keep_source"] == "--empty-keep":
        overrides.append({"override": "--empty-keep", "keep_source": "--empty-keep"})

    def finished_pieces(identifier):
        """Maximal closed descendants under a keep target: what that keep alone holds back."""
        found, stack = [], list(children.get(identifier, []))
        while stack:
            current = stack.pop()
            if (closures.get(current) or {}).get("close_at") is not None:
                found.append(current)
            else:
                stack.extend(children.get(current, []))
        return found

    for identifier in keep_targets:
        if identifier in narrowed or identifier not in program:
            continue
        row = program[identifier]
        kind = ("the program root" if identifier == root_id else "Working notes" if is_working_notes(row, root_id)
                else "Doctrine pointers" if title(row).startswith("📚 Doctrine pointers") else "a Dock" if row.get("is_dock") else None)
        pieces = finished_pieces(identifier)
        if kind in ("the program root", "Working notes") or pieces and (kind or len(pieces) >= 2):
            size = sum(program[i]["self_bytes"] for p in pieces for i in members[p])
            warnings.append(f"keep_writable_names_folder: {label(row)} ({kind or 'a folder'}) keeps {len(pieces)} finished "
                            f"pieces ({size_text(size)}) beneath it whole; name living pages one by one, or narrow it "
                            f"for one run with --narrow-keep {identifier[:8]}")
    seed = interface.get("seed") or {}
    sessions = interface.get("sessions") or []
    newest = max(sessions, key=lambda r: int(r.get("number") or 0), default={})
    for value, reason in ((state.get("stage_configuration"), "fixture"), (seed.get("stage_configuration"), "fixture"),
                          (interface.get(POINTER), "registry_fixture"), (seed.get("skyview"), "SkyView"),
                          (seed.get("master_spec"), "MasterSpec"), (newest.get("briefs"), "Brief")):
        if value:
            hard_targets(value, reason)
    for row in program.values():
        identifier = row["id"]
        if row["note"] is None and identifier != root_id:
            mark(identifier, "note_not_read")
        for reason, extent in fixture_marks(row, root_id):
            mark(identifier, reason, extent)

    scope_key, scope_value, entries = selected_scopes(state)
    missing_scopes = entries is None and not finished
    scope_rows, in_flight_rows = [], []
    if missing_scopes:
        warnings.append("active_scopes_missing" if scope_key is None else f"active_scopes_malformed: {scope_key}")
    if not finished:
        primaries = []
        for entry in entries or []:
            scope = scope_entry_handles(entry, index)
            scope["ids"] = resolve_targets(structured_scope(entry, index.ap), "active_scope")  # all diagnostics remain visible
            primaries.extend(scope["anchor_primary_ids"])
            scope_rows.append(scope)
        anchors = set(primaries) | set(finals)
        for entry in scope_rows:
            for identifier in entry["ids"]:
                row = index.rows[identifier]
                enclosing = any(other != identifier and other in members.get(identifier, ()) for other in anchors)
                if identifier in entry["explicit_subtree_ids"]:
                    reason, extent = "active_scope_explicit", "subtree"
                elif identifier not in entry["primary_ids"]:
                    reason, extent = "active_scope_support", "connective"
                elif identifier in entry["terminal_primary_ids"]:
                    reason, extent = "active_scope_terminal", "subtree"
                elif identifier == root_id or row.get("is_dock") or enclosing:
                    reason, extent = "active_scope_enclosing", "connective"
                else:
                    reason, extent = "active_scope_terminal", "subtree"
                mark(identifier, reason, extent)
                entry["classifications"].append({"id": identifier, "reason": reason, "extent": extent})
        raw_flight = state.get("in_flight", [])
        if not isinstance(raw_flight, list):
            warnings.append("in_flight_malformed: expected top-level list")
            raw_flight = [raw_flight]
        for n, raw in enumerate(raw_flight):
            resolved, targets = resolved_in_flight(raw), []
            if not resolved and isinstance(raw, dict):
                for key in raw:
                    if target_field(key):
                        targets.extend(resolve_targets(raw[key], f"in_flight[{n}].{key}"))
            if not resolved:
                if not targets:
                    warnings.append(f"in_flight_target_missing: row {n}: {raw!r}")
                for identifier in targets:
                    mark(identifier, "in_flight")
            in_flight_rows.append({"raw": raw, "resolved": resolved, "targets": list(dict.fromkeys(targets))})

    # Effective extent is read AFTER all hard scopes/writers have been applied.
    for entry in scope_rows:
        for item in entry["classifications"]:
            if any(m["extent"] == "subtree" for m in marks[item["id"]]):
                item["extent"] = "subtree"

    primary_scopes = {i for entry in scope_rows for i in entry["primary_ids"]}
    moves, stays, visited = [], [], set()
    stack = [root_id]
    while stack:
        identifier = stack.pop()
        if identifier in visited:
            continue
        visited.add(identifier)
        row, subtree = program[identifier], members[identifier]
        # A retained unit's FINAL/certifications are not independently closed
        # scopes. Descending exposes other actual finished units/sockets, not an
        # arbitrary fragment blessed by an enclosing unit's old close evidence.
        closure = closures.get(identifier)
        blocked = [i for i in subtree if marks[i]]
        why = list(marks[identifier])
        if not closure or closure["close_at"] is None:
            why.append({"reason": "close_evidence_missing", "extent": "connective", "source": identifier})
        elif missing_scopes and closure["kind"] != "accepted_final" and not any(a in finals for a in ancestors(identifier)):
            why.append({"reason": "active_scopes_missing", "extent": "connective", "source": identifier})
        else:
            late = [i for i in subtree if i not in closure["lineage"] and record_time(program[i]) is not None and record_time(program[i]) > closure["close_at"]]
            if late:
                why.append({"reason": "later_edit_after_close", "extent": "connective", "source": identifier, "witnesses": sorted(late)})
        if blocked and not marks[identifier]:
            why.append({"reason": "contains_kept_descendant", "extent": "connective", "source": identifier})
        if not why and not set(finals) & subtree:
            for ancestor in ancestors(identifier):
                if ancestor in primary_scopes and ancestor != root_id and not program[ancestor].get("is_dock"):
                    why.append({"reason": "active_scope_ancestor_not_proven_connective", "extent": "connective",
                                "source": ancestor})
                    break
        if identifier != root_id and not why:
            parent_id = row.get("parent_id")
            # Preserve the existing two destination lanes; deeper scopes go to
            # the earlier-record Dock, nested program Working notes to its lane.
            working = any(is_working_notes(program[a], root_id) for a in ancestors(identifier))
            moves.append({"row": row, "level": "Working notes" if working else "program", "nodes": len(subtree),
                          "bytes": sum(program[i]["self_bytes"] for i in subtree), "reasons": [],
                          "member_ids": sorted(subtree), "close": closure, "original_parent": parent_id})
            visited.update(subtree)
        else:
            stays.append({"row": row, "level": "program", "nodes": 1, "bytes": row["self_bytes"],
                          "reasons": list(dict.fromkeys(m["reason"] for m in why)), "keeps": why,
                          "extent": "subtree" if any(m["extent"] == "subtree" for m in marks[identifier]) else "connective"})
            stack.extend(reversed(children.get(identifier, [])))
    summary = {"eligible": {"nodes": 0, "bytes": 0, "by_reason": {}}, "kept": {"nodes": 0, "bytes": 0, "by_reason": {}}}
    priorities = ("keep_writable", "in_flight", "fixture", "SkyView", "MasterSpec", "Brief", "active_scope_explicit",
                  "active_scope_terminal", "keep_writable_unavailable", "note_not_read", "keep_writable_narrowed", "placement_fixture",
                  "active_scope_enclosing", "active_scope_support", "program_root", "later_edit_after_close", "connective_path", "close_evidence_missing")
    for kind, entries in (("eligible", moves), ("kept", stays)):
        for entry in entries:
            reason = entry["close"]["kind"] if kind == "eligible" else next((r for r in priorities if r in entry["reasons"]), entry["reasons"][0])
            entry["accounting_reason"] = reason
            total = summary[kind]
            bucket = total["by_reason"].setdefault(reason, {"nodes": 0, "bytes": 0})
            for target in (total, bucket):
                target["nodes"] += entry["nodes"]
                target["bytes"] += entry["bytes"]
    return {"written": (keep or {}).get("written"), "closed": (keep or {}).get("closed"), "keep_source": decoded["keep_source"],
            "keep_nodes": list((keep or {}).get("nodes") or []),  # the entries as written, for the daily's hold reasons
            "keep_overrides": overrides,
            "number": int(newest.get("number") or 0), "finished": finished, "program": [e for e in moves if e["level"] == "program"],
            "working": [e for e in moves if e["level"] == "Working notes"], "stays": stays,
            "scope_key": scope_key, "scope_value": scope_value, "scope_entries": scope_rows, "in_flight_rows": in_flight_rows,
            "tokens_read": tokens_read, "closures": closures, "summary": summary, "warnings": list(dict.fromkeys(warnings))}


def plan_from_snapshot(snapshot, program, dock_tags, narrow=(), empty_keep=False):
    """Offline entry through the same row interface and planner as the live path."""
    inventory = inventory_from_snapshot(snapshot, program, dock_tags)
    root, rows = inventory["root"], inventory["rows"]
    interface = decode_record(root.get("note"), "program_interface") or {}
    state_rows = [r for r in rows if r.get("parent_id") == root["id"] and decode_record(r.get("note"), "conductor_state") is not None]
    state = decode_record(state_rows[0]["note"], "conductor_state") if state_rows else None
    output = plan_cut(root, rows, interface, state, narrow=narrow, empty_keep=empty_keep)
    output["warnings"] = list(dict.fromkeys(inventory["warnings"] + output["warnings"]))
    output["warnings"] = list(dict.fromkeys(snapshot.get("read_warnings",[]) + output["warnings"]))
    output["snapshot_timestamp"] = inventory["snapshot_timestamp"]
    output["state_records"] = [{"id": r["id"], "name": r["name"]} for r in state_rows]
    return output


def label(row):
    return f"{row.get('ap_id') or row['uuid'][:8]} {title(row)}"


def size_text(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.1f} {unit}"
        n /= 1024


def override_lines(plan):
    """The per-run keep-list overrides, worded once for the printout, the Dock note and the receipts."""
    lines = []
    for o in plan.get("keep_overrides") or []:
        if o["override"] == "--narrow-keep":
            lines.append(f"KEEP OVERRIDE (--narrow-keep {o['handle']}, this run only): {o['label']} is kept as placement, "
                         "not as its whole subtree; its children are judged one by one")
        else:
            lines.append("KEEP OVERRIDE (--empty-keep, this run only): ConductorState records no keep list, so an empty "
                         "list is used; scopes, writers and fixtures still keep")
    return lines


def print_plan(plan, list_all=False):
    print(f"keep_writable.written: {plan['written']}\nclosed: {plan['closed']}\nkeep source: {plan.get('keep_source')}")
    for line in override_lines(plan):
        print(line)
    print(f"live scope field: {plan.get('scope_key')} = {plan.get('scope_value')!r}")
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
                print(f"  {label(e['row'])} · {e['nodes']} nodes · {size_text(e['bytes'])}")
        elif entries:
            print("  (--list for every title)")
    print("STAYS:")
    for e in plan["stays"]:
        details = "; ".join(f"{k['reason']} [{k['extent']}, source {k['source']}]" for k in e["keeps"])
        print(f"  {label(e['row'])} · {e['bytes']} B · {e['extent']} — " + details)
    for warning in plan["warnings"]:
        print("WARN: " + warning)


async def jcall(wf, family, verb, params, *, on_reply=None):
    text = await wf.call(family, verb, params)
    data = json.loads(text)
    if isinstance(data, dict) and on_reply is not None:
        on_reply(data)
    if not isinstance(data, dict) or data.get("error") or data.get("success") is not True:
        raise RuntimeError(f"{family}.{verb}: {text[:400]}")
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


def shallow_scry_rows(reply, terrain):
    """Validate a depth projection, not a complete inventory/plan.

    The root child set is complete. Deeper truncation stamps are retained;
    only an individually proven complete candidate enters the adapter below.
    Available records' own full notes and timestamps are still evidence.
    """
    if terrain is not None:
        root = {"id":terrain.get("export_root_id"),"name":terrain.get("export_root_name"),"note":terrain.get("export_root_note")}
        children, status = terrain.get("nodes"), terrain.get("export_root_children_status")
    else:
        root, children, status = reply.get("root"), reply.get("children"), reply.get("export_root_children_status")
    if not isinstance(root,dict) or not root.get("id") or status != "complete" or not isinstance(children,list):
        raise InventoryIncomplete("inventory_incomplete: recheck immediate-child set")
    rows, stack, seen = [], [(root,None,children)], set()
    while stack:
        row,parent,kids = stack.pop()
        if not isinstance(row,dict) or not row.get("id") or row["id"] in seen or not isinstance(row.get("note"),str) or not isinstance(kids,list):
            raise InventoryIncomplete("inventory_incomplete: recheck identities/notes/children")
        if parent is not None and row.get("parent_id") != parent:
            raise InventoryIncomplete("inventory_incomplete: recheck immediate parent")
        seen.add(row["id"])
        rows.append(row)
        stack.extend((r,row["id"],r.get("children") if isinstance(r,dict) else None) for r in reversed(kids))
    return [inventory_row(r,n,DOCK_TAGS) for n,r in enumerate(rows)]


def projected_candidate(row):
    """Reuse a candidate only if EVERY nested child-set stamp proves complete."""
    if row is None:
        return None
    count, stack = 0, [row]
    while stack:
        child = stack.pop()
        if child.get("children_status") != "complete" or not isinstance(child.get("children"),list):
            return None
        count += 1
        stack.extend(child["children"])
    return inventory_from_scry({"root":row,"children":row["children"],"node_count":count,
                                "export_root_children_status":"complete"},DOCK_TAGS)


async def state_role_matches(wf, program):
    """Exhaustive paged role-key discovery; no title inference or note previews."""
    result, offset = {}, 0
    while True:
        text = await wf.call("node","search",{"root_handle":program,
            "query":r"^\s*conductor_state(?:_[a-zA-Z0-9_]+)?\s*:","is_regex":True,
            "context_lines":0,"match_width":0,"max_matches":200,"offset":offset,"include_completed":True})
        for identifier,name in re.findall(r'^Matched \d+ lines in ([\w-]+) "(.*)":$',text,re.M):
            result[identifier] = {"id":identifier,"name":name}
        footer = re.search(r'has_more=(true|false); next_offset=(\d+|null)',text)
        if footer is None or any(line.startswith("Matched ") and not re.match(r'^Matched \d+ lines in [\w-]+ ".*":$',line) for line in text.splitlines()):
            raise InventoryIncomplete("inventory_incomplete: recheck role-search report")
        if footer[1] == "false":
            return list(result.values())
        if footer[2] == "null" or int(footer[2]) <= offset:
            raise InventoryIncomplete("inventory_incomplete: recheck role-search pagination")
        offset = int(footer[2])


# @beacon[
#   id=oc-archive-cut@read_program,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Reads validated complete tab-free scry with Q3 note-role history and frozen witnesses, and the shared full Conductor registry for newest Brief and cut numbering; registry history remains a writable fixture. The run owner cleans raw files and exact keystones unless kept.,
# ]
@with_scry_artifacts
async def read_program(wf, program, *, read_route="file", scry_dir=None, keep_scry=False):
    """One complete cached scry, file transport by default; no tab/preview use.

    The shared run owner cleans raw files and returned or uniquely fingerprinted
    keystones on success and failure. Only explicit keep leaves a read-artifact path.
    """
    started = time.perf_counter()
    reply, terrain, output = await scry_source(wf,program,read_route=read_route,scry_dir=scry_dir)
    inventory = inventory_from_scry(reply,DOCK_TAGS,terrain=terrain)
    del reply
    root, rows = inventory["root"], inventory["rows"]
    state_row = next((r for r in rows if r.get("parent_id") == root["id"] and decode_record(r["note"],"conductor_state") is not None),None)
    state = decode_record(state_row["note"],"conductor_state") if state_row else None
    interface = (await read_registry(wf, root["note"]))[0] or {}
    index, warnings = HandleIndex(rows), []
    if decode_cut_state(state,rows)["keep_source"] != "live":
        for handle in history_locator_references(state):
            if index.candidates(handle):
                continue
            try:
                _, note = await wf.read_note(handle)
                if not is_keep_history(note):
                    continue
                ancestry = await jcall(wf,"node","ancestors",{"node_handle":handle,"detail":"full","metrics":False,"markers":False})
                raw = {**ancestry["rows"][-1],"note":note}
                history = {**inventory_row(raw,len(rows),DOCK_TAGS),"in_program":False}
                if history["id"] not in index.rows:
                    rows.append(history)
                    inventory["records"].append(raw)
                    index = HandleIndex(rows)
            except (ValueError,RuntimeError,KeyError) as error:
                warnings.append(f"history_reference_unavailable: {handle}: {error}")
    ancestry = await jcall(wf,"node","ancestors",{"node_handle":root["id"],"detail":"full","metrics":False,"markers":False})
    parent = ancestry["rows"][-2] if len(ancestry["rows"]) > 1 else {"id":root.get("parent_id"),"name":""}
    root["parent_id"] = ancestry["rows"][-1].get("parent_id",parent.get("id"))
    inventory["records"][0]["parent_id"] = root["parent_id"]
    root["_snapshot_records"] = inventory["records"]
    root["_read_warnings"] = warnings
    root["_read_seconds"] = time.perf_counter()-started
    root["_read_route"] = read_route
    root["_read_artifact"] = str(output) if output is not None else None
    root["_state_records"] = [{"id":state_row["id"],"name":state_row["name"]}] if state_row else []
    return root, parent, rows, interface, state


# @beacon[
#   id=oc-archive-cut@read_move_evidence,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Rechecks one frozen move with shared fixtures and scope roles; reads full registry history for newest Briefs and keeps the sessions archive writable. Unresolved and newly recognized primaries retain existing conservative behavior; a narrowed keep blocks only its own node.,
# ]
@with_scry_artifacts
async def read_move_evidence(wf, root, entry, *, finished=False, scry_dir=None, keep_scry=False, narrow=(), empty_keep=False):
    """A conservative proof for ONE already-planned move, never a second planner.

    Every candidate record must equal its frozen witness, including timestamps
    on the candidate ROOT (sourced from its parent's shallow scry, not the
    timestamp-less candidate wrapper). A depth-two program projection often
    already contains complete small candidates and the referenced keep history;
    only truncated candidates or absent history notes need additional scry.
    New/removed/lineage edits also keep it.
    Current state/keep history uses note roles and the shared history locator set.
    All hard references
    touching the complete candidate or its current ancestors block the move.
    An ancestor primary is treated as subtree unless its connective extent is
    proved by Dock/root identity or an unchanged FINAL anchor in this candidate.
    Missing witnesses keep more; they never authorize a move. Partial factual
    projections are NOT complete inventories and never enter plan_cut.
    All projections share the run's cleanup owner, including failed reads.
    Current ancestors use the planner's same subtree fixture predicate; placement
    fixtures alone never keep their descendants.
    Handle diagnostics may use frozen identities outside the factual projection,
    never as current keep evidence; unresolved new tokens warn, not invent keeps.
    The shared scope helper selects the first real primary; unresolved tokens
    never demote it and newly recognized terminal primaries keep their subtrees.
    """
    started, artifacts = time.perf_counter(), _SCRY_ARTIFACTS.get()
    initial_bytes = artifacts.scry_bytes
    identifier, program = entry["row"]["uuid"], root["uuid"]
    result = {"eligible":False,"reasons":[],"warnings":[],"read_seconds":0,"artifact_bytes":0}

    async def source(handle, depth=None):
        reply, terrain, _ = await scry_source(wf,handle,scry_dir=scry_dir,depth=depth)
        return reply,terrain

    async def ancestry(handle):
        return (await jcall(wf,"node","ancestors",{"node_handle":handle,"detail":"full","markers":False,"metrics":False}))["rows"]

    def kept(reason):
        result["reasons"].append(reason)
        return result

    try:
        path = await ancestry(identifier)
        if not path or path[-1].get("id") != identifier or program not in [r.get("id") for r in path[:-1]]:
            return kept("no longer under program")
        witnesses = {r["id"]:inventory_row(r,dock_tags=DOCK_TAGS) for r in root.get("_snapshot_records",[])}
        ids = set(entry.get("member_ids",[]))
        if not ids or not ids <= witnesses.keys() or not set(entry.get("close",{}).get("lineage",[])) <= ids:
            return kept("recheck_witness_missing_or_external_lineage")
        if path[-1].get("parent_id") != witnesses[identifier].get("parent_id"):
            return kept("candidate parent changed since plan")
        top = shallow_scry_rows(*(await source(program,2)))
        if top[0]["id"] != program:
            return kept("recheck program identity missing")
        state_row = next((r for r in top[1:] if r.get("parent_id") == program and decode_record(r["note"],"conductor_state") is not None),None)
        state = decode_record(state_row["note"],"conductor_state") if state_row else None
        history_rows = []
        decoded = decode_cut_state(state,history_rows,finished=finished,empty_keep=empty_keep)
        if decoded["keep_source"] != "live" and not finished and state is not None:
            # Discover ALL current in-program role keys, including a referenced
            # record that acquired a history role after the original plan.
            matches = HandleIndex(await state_role_matches(wf,program))
            locators = history_locator_references(state)
            read_ids = set()
            for handle in locators:
                try:
                    chain = await ancestry(handle)  # original handle: ambiguity may not be shaved away
                except (ValueError,RuntimeError,KeyError) as error:
                    return kept(f"history_reference_unavailable: {handle}: {error}")
                if not chain:
                    return kept("history_reference_unavailable: " + handle)
                record_id = chain[-1]["id"]
                # In-program non-role locator records cannot supply Q3. For
                # external locators preserve read_program's note-role fallback.
                if record_id in read_ids or program in [r["id"] for r in chain] and record_id not in matches.rows:
                    continue
                record = next((r for r in top if r["id"] == record_id),None)
                if record is None:
                    try:
                        if program not in [r["id"] for r in chain]:
                            # Match read_program's external-history authority:
                            # the live semantic note, not an older cached copy.
                            _,note = await wf.read_note(handle)
                            record = inventory_row({**chain[-1],"note":note},dock_tags=DOCK_TAGS)
                        else:
                            reply,terrain = await source(record_id,1)
                            record = shallow_scry_rows(reply,terrain)[0]
                    except (ValueError,RuntimeError,KeyError) as error:
                        return kept(f"history_reference_unavailable: {handle}: {error}")
                if record["id"] != record_id:
                    return kept("history identity changed")
                history_rows.append(record)
                read_ids.add(record_id)
            decoded = decode_cut_state(state,history_rows,finished=finished,empty_keep=empty_keep)
        keep = decoded["keep"]
        if keep is None:
            return kept("keep_writable_unavailable: " + "; ".join(decoded["warnings"]))

        own = next((r for r in top[1:] if r["id"] == identifier),None)
        current = projected_candidate(own)
        if current is None:
            reply,terrain = await source(identifier)
            current = inventory_from_scry(reply,DOCK_TAGS,terrain=terrain)
        rows = current["rows"]
        if current["root"]["id"] != identifier or {r["id"] for r in rows} != ids:
            return kept("candidate membership changed since plan")
        parent_id = path[-1]["parent_id"]
        if own is None:
            parent_rows = shallow_scry_rows(*(await source(parent_id,1)))
            own = next((r for r in parent_rows[1:] if r["id"] == identifier),None)
        if own is None or record_time(own) is None:
            return kept("candidate root timestamps unavailable")
        if (own["name"],own["note"]) != (rows[0]["name"],rows[0]["note"]):
            return kept("candidate root changed during recheck")
        rows[0] = own
        for row in rows:
            before = witnesses[row["id"]]
            if record_time(row) is None or record_time(before) is None or any(row.get(k) != before.get(k) for k in ("name","note","parent_id","created_at","modified_at","completed")):
                return kept("changed since plan: " + row["id"])

        # Ancestry carries no note. Prefer the later depth-two rows so it cannot
        # erase a root fixture's role note (or its newly designated name/tags).
        local = {r["id"]:inventory_row(r,dock_tags=DOCK_TAGS) for r in [*path,*top,*rows]}
        index = HandleIndex(list(local.values()))
        diagnostic_index = HandleIndex([*witnesses.values(), *local.values()])
        ancestors = {r["id"] for r in path[:-1]}
        path_ids = [r["id"] for r in path]
        for current_id in path_ids[path_ids.index(program):]:
            if any(extent == "subtree" for _, extent in fixture_marks(local[current_id], program)):
                return kept("fixture")
        def targets(value):
            targets = set()
            for token in handle_tokens(value, diagnostic_index.ap):
                warnings = []
                diagnostic_index.resolve(token, warnings, "recheck handle (frozen/current projection)")
                for warning in warnings:
                    if warning not in result["warnings"]:
                        result["warnings"].append(warning)
                        print("WARN: " + warning, flush=True)
                targets.update(index.candidates(token))
            return targets
        def blocks(value):
            return bool(targets(value) & (ids|ancestors))
        narrowed = set(narrow)  # the plan's --narrow-keep targets: placement, so they block only themselves
        for value in keep.get("nodes",[]):
            hits = targets(value)
            if hits & ids or (hits - narrowed) & ancestors:
                return kept("keep_writable")
        interface = (await read_registry(wf, top[0]["note"]))[0] or {}
        seed = interface.get("seed") or {}
        newest = max(interface.get("sessions") or [],key=lambda r:int(r.get("number") or 0),default={})
        for value in (state_row["id"] if state_row else None,(state or {}).get("stage_configuration"),interface.get(POINTER),seed.get("stage_configuration"),seed.get("skyview"),seed.get("master_spec"),newest.get("briefs")):
            if value and blocks(value):
                return kept("fixture")
        if not finished:
            flight = (state or {}).get("in_flight",[])
            for raw in flight if isinstance(flight,list) else [flight]:
                if not resolved_in_flight(raw) and isinstance(raw,dict) and any(blocks(v) for k,v in raw.items() if target_field(k)):
                    return kept("in_flight")
            _,_,entries = selected_scopes(state or {})
            if entries is None and entry["close"]["kind"] != "accepted_final":
                return kept("active_scopes_missing")
            children = defaultdict(list)
            for row in rows[1:]:
                children[row["parent_id"]].append(row["id"])
            members = {i:set(subtree_ids(i,children)) for i in ids}
            _,finals = close_evidence(rows,index,members)
            for scope in entries or []:
                roles = scope_entry_handles(scope, index)
                primary = set(roles["primary_ids"])
                scope_ids = targets(structured_scope(scope, diagnostic_index.ap))
                if scope_ids & ids:
                    return kept("active_scope")
                explicit = set(roles["explicit_subtree_ids"])
                if explicit & ancestors:
                    return kept("active_scope_explicit")
                if set(roles["terminal_primary_ids"]) & ancestors:
                    return kept("active_scope_terminal")
                for target in primary & ancestors:
                    if target != program and not local[target].get("is_dock") and not set(finals) & ids:
                        return kept("active_scope_ancestor_not_proven_connective")
        result["eligible"] = True
        return result
    finally:
        result["read_seconds"] = time.perf_counter()-started
        result["artifact_bytes"] = artifacts.scry_bytes - initial_bytes


def created_id(ack):
    detail = ack.get("detail") or {}
    return detail.get("uuid") or (detail.get("root_node_ids") or [None])[0]


# @beacon[
#   id=oc-archive-cut@apply_cut,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Rechecks sequential governed moves with the plan's per-run overrides and creates or resumes the earlier-record Dock and Working-notes lane only for an eligible move; no confirmed moves means no cut receipt or pending export. Confirmed moves retain interruption accounting and shared raw-file and keystone cleanup.,
# ]
@with_scry_artifacts
async def apply_cut(wf, root, parent, plan, print_next=True):
    """Sequential confirmed moves with current evidence and run-owned read cleanup.

    Creates destinations only after a candidate passes its current-evidence
    recheck. Returns None when nothing moves, without a cut ledger entry or export
    instructions; otherwise returns the pending-export receipt. Overrides are
    written into the Dock note beside the machine sentence.
    """
    narrow = [o["id"] for o in plan.get("keep_overrides") or [] if o["override"] == "--narrow-keep"]
    empty_keep = plan.get("keep_source") == "--empty-keep"
    dock, earlier, name, path = None, None, None, None
    moved = []

    async def destination_for(lane):
        nonlocal dock, earlier, name, path
        if dock is None:
            name, path, _ = archive_target(root, plan["number"])
            siblings = (await peek(wf, parent["id"]))["rows"]
            dock = next((r for r in siblings if title(r) == name), None)
            if dock is None:
                note = (f"Moved out of {root.get('ap_id') or root['uuid']} at the close of {plan['closed']} "
                        f"(Conductor -{plan['number']:03d}, {datetime.now(timezone.utc).date()}), from {title(parent)}: "
                        "this program's earlier record, part of its history ([ap:IABDLR]).")
                if override_lines(plan):
                    note += "\n\n" + "\n".join(override_lines(plan))
                ack = await jcall(wf, "anchor", "dock.create", {"topic": name, "description": note,
                    "parent_handle": parent["id"], "local": True,
                    "extra_tags": [t for t in root.get("tags", []) if t.lstrip("#") != "prog-root"]})
                uuid = created_id(ack)
                if not uuid:
                    raise RuntimeError(f"dock.create returned no UUID: {ack}")
                dock = {"uuid": uuid, "name": name}
                print(f"Created earlier-record Dock: {uuid}", flush=True)
            else:
                print(f"Resuming earlier-record Dock: {label(dock)}", flush=True)
            if not dock.get("ap_id"):
                ack = await jcall(wf, "anchor", "point.assign_id", {"node_handle": dock["uuid"], "ap_id": "auto"})
                ap = ack.get("ap_id") or (ack.get("detail") or {}).get("ap_id")
                dock["ap_id"] = (ap if ap.startswith("[ap:") else f"[ap:{ap}]") if ap else dock["uuid"]
            print(f"Earlier record: {dock['ap_id']}", flush=True)
        if lane == "program":
            return dock["uuid"]
        if earlier is None:
            children = (await peek(wf, dock["uuid"]))["rows"]
            earlier = next((r["uuid"] for r in children if title(r) == EARLIER_WORKING), None)
            if earlier is None:
                ack = await jcall(wf, "node", "etch", {"parent_handle": dock["uuid"], "nodes": [{"name": EARLIER_WORKING}]})
                earlier = created_id(ack)
                if not earlier:
                    raise RuntimeError(f"etch returned no UUID: {ack}")
        return earlier

    async def move_current(entry, lane):
        identifier = entry["row"]["uuid"]
        if "_snapshot_records" in root:
            proof = await read_move_evidence(wf,root,entry,finished=plan.get("finished",False),narrow=narrow,empty_keep=empty_keep)
            allowed, reasons = proof["eligible"], proof["reasons"]
            print("RECHECK: " + json.dumps({"candidate":identifier,"route":"narrow-file","seconds":proof["read_seconds"],"scratch_bytes":proof["artifact_bytes"]}),flush=True)
        else:
            current_root, _, current_rows, interface, state = await read_program(wf, root["uuid"])
            current = plan_cut(current_root, current_rows, interface, state, finished=plan.get("finished", False),
                               narrow=narrow, empty_keep=empty_keep)
            eligible = {i for e in current["program"] + current["working"] for i in e["member_ids"]}
            allowed = identifier in eligible
            reasons = next((e["reasons"] for e in current["stays"] if e["row"]["uuid"] == identifier), ["no longer under program"])
        if not allowed:
            print(f"KEPT NOW ({lane}): {label(entry['row'])} — " + "; ".join(reasons), flush=True)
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
        print_next_calls(root, dock_id, name, plan["number"], path)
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


def record_cut(root, plan, dock, name, path, moved, stopped=False, dock_nodes=None):
    """The cut's receipt, appended to the ledger as pending export; dock_nodes is the whole Dock's count."""
    receipt = {"event": "cut", "program": root.get("ap_id") or root["uuid"], "root": root["uuid"],
               "program_title": title(root), "dock": dock["uuid"], "dock_ap": dock.get("ap_id"), "name": name,
               "file": str(path), "number": plan["number"], "moved": len(moved),
               "nodes": sum(e.get("nodes", 0) for e in moved), "bytes": sum(e.get("bytes", 0) for e in moved),
               "working_lane": sum(1 for e in moved if e.get("level") == "Working notes"),
               "keep_source": plan.get("keep_source"), "overrides": override_lines(plan), "stopped": stopped,
               "dock_nodes": dock_nodes}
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


def print_next_calls(root, dock_id, name, number, path=None):
    path = str(path or archive_target(root, number)[1])
    print("Next calls (export/delete are the Manager's, not this script's):")
    for family, verb, params in (
        ("system", "cache.refresh", {}),
        ("node", "export", {"node_handle": dock_id, "output_file": path, "archive_name": name}),
        ("node", "delete", {"node_handle": dock_id}),
        ("system", "archives.list", {}),
    ):
        print(f"  {family}(verb={verb!r}, params={json.dumps(params, ensure_ascii=False)})")
        if verb == "export":
            print("  Only after export returns verified: true, delete the Dock:")


async def run(args):
    if getattr(args, "snapshot", None):
        snapshot = json.loads(Path(args.snapshot).read_text(encoding="utf-8"))
        plan = plan_from_snapshot(snapshot, args.program, args.dock_tags or DOCK_TAGS,
                                  narrow=getattr(args, "narrow_keep", None) or (), empty_keep=getattr(args, "empty_keep", False))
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
            root, parent, rows, interface, state = await read_program(wf, args.program,**read_options)
            first_read = time.perf_counter()-started
            plan = plan_cut(root, rows, interface, state, finished=args.finished,
                            narrow=getattr(args, "narrow_keep", None) or (), empty_keep=getattr(args, "empty_keep", False))
            plan["warnings"] = root.get("_read_warnings",[])+plan["warnings"]
            plan["state_records"] = root.get("_state_records",[])
            plan["read_route"] = root.get("_read_route","file")
            plan["read_artifact"] = root.get("_read_artifact")
            plan["timings"] = {"first_read_seconds":first_read,"full_plan_seconds":time.perf_counter()-started,
                               "reader_seconds":root.get("_read_seconds")}
            print("TIMING: " + json.dumps(plan["timings"]),flush=True)
            if getattr(args,"inventory_out",None):
                frozen = {"snapshot_timestamp":datetime.now(timezone.utc).isoformat(),"inventory_complete":True,"read_warnings":root.get("_read_warnings",[]),
                          "nodes_export":{"nodes":root["_snapshot_records"]}}
                Path(args.inventory_out).write_text(json.dumps(frozen,ensure_ascii=False),encoding="utf-8")
            if getattr(args,"plan_out",None):
                Path(args.plan_out).write_text(json.dumps(plan_manifest(plan),ensure_ascii=False,indent=2,default=str)+"\n",encoding="utf-8")
            print_plan(plan, args.list)
            if args.move_root_to:
                print(f"THEN: move the slimmed root {label(root)} from {title(parent)} to the bottom of {args.move_root_to}; "
                      "the earlier-record Dock stays where the root was.")
            if args.apply:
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
    result = {k:v for k,v in plan.items() if k not in ("program","working","stays")}
    for key in ("program","working","stays"):
        result[key] = [{**{k:v for k,v in e.items() if k != "row"},
                        "row":{k:e["row"].get(k) for k in ("id","uuid","name","parent_id","created_at","modified_at","completed","self_bytes")}} for e in plan[key]]
    return result


# @beacon[
#   id=oc-archive-cut@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Previews closed-piece cuts from tab-free scry or offline rows and optionally applies rechecked moves, recording each cut in the ledger for archive_daily's export; per-run keep overrides (--narrow-keep, --empty-keep) are explicit and printed; raw reads and exact keystones are cleaned by default with explicit keep-scry retention and no new prompt or gate.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--apply", action="store_true", help="move the planned subtrees (default: dry run)")
    source.add_argument("--snapshot", metavar="FILE", help="offline dry run from a frozen nodes-export snapshot; no daemon connection")
    parser.add_argument("--dock-tags", action="append", help="offline Dock base vocabulary (repeatable); defaults to wfy-ns and mealplan-docks")
    parser.add_argument("--inventory-out",metavar="FILE",help="save the exact complete live inventory as an offline snapshot")
    parser.add_argument("--plan-out",metavar="FILE",help="save compact dry-run plan evidence without note bodies")
    parser.add_argument("--read-route",choices=("file","inband"),default="file",help="live scry transport (default file; inband is an explicit diagnostic alternative)")
    parser.add_argument("--scry-dir",help="Windows-accessible temporary root (or OC_ARCHIVE_CUT_SCRY_DIR; default /mnt/c/tmp); cleaned unless --keep-scry")
    parser.add_argument("--keep-scry",action="store_true",help="keep this run's raw scry files and owned keystone copies for inspection")
    parser.add_argument("--list", action="store_true", help="list every Working-notes title to move")
    parser.add_argument("--move-root-to", metavar="HANDLE",
                        help="after the cut, move the slimmed program root under this node (e.g. the current Manager "
                             "Session Dock), so the session it was born in can be exported whole")
    parser.add_argument("--finished", action="store_true",
                         help="a program no Conductor will run again (done, stopped or sealed): with no keep_writable "
                              "in ConductorState, use an empty list; frozen active_scopes/in_flight are ignored, "
                              "but actual close evidence is still required. Never for a running program.")
    parser.add_argument("--narrow-keep", action="append", metavar="HANDLE",
                        help="this run only, printed and written into the Dock note: a node the keep list names "
                             "(e.g. the whole Working notes) is kept as placement, not its whole subtree; its children "
                             "are judged one by one; hard keeps still win (repeatable)")
    parser.add_argument("--empty-keep", action="store_true",
                        help="this run only, printed: ConductorState records no keep list (absent or null, no history "
                             "list), so use an empty one; scopes, writers and fixtures still keep. Refused for a "
                             "malformed recorded list or unreadable state")
    args = parser.parse_args(argv)

    def interrupted(signum, frame):
        raise KeyboardInterrupt(f"signal {signum}")  # asyncio cancels the cut, which records its confirmed moves
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupted)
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


if __name__ == "__main__":
    raise SystemExit(main())
