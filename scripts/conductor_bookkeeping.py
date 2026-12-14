"""Conductor-authored bookkeeping: forms, read-only plans and resumable effects.

The Conductor supplies the rulings, classifications and assignments. This module
carries them; it never selects a worker, accepts work or interprets U2's rules.
The runtime supplies Workflowy and native-owner boundaries, not another transport.
The public step and hand-over adapters share these forms, projections and receipts.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import fcntl
import inspect
import io
import json
import os
import re
import shlex
import shutil
import sys
import tarfile
import tempfile
from collections import defaultdict
from contextlib import ExitStack, asynccontextmanager, contextmanager, redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path

import yaml

from nexus_adapter import NexusAdapterError, parse_archive_export, parse_inventory_snapshot

SCHEMA_VERSION = 1
SECTIONS = ("What came back", "Decided", "For the next seat", "If it happens again", "For the human", "Run")
CLASSES = ("threads", "rules", "owed")
MEMORY_FIELDS = {"scope", "fact", "next", "source", "leaves"}
FULL_FIELDS = {
    "stage", "active_scopes", "last_decision", "pending_halt", "allocator", "last_human_ruling",
    "next_step", "ledger_last", "context", "keep_writable", "cost_so_far",
}
QUICK_FIELDS = {"state", "result", "results", "question", "record", "allocator", "next_step",
                "last_human_ruling", "pending_halt", "context", "keep_writable"}
STATE_KEYS = FULL_FIELDS | QUICK_FIELDS | {
    "version", "updated", "program", "stage_configuration", "in_flight", "memory", "log_head", "handoff",
    "active_socket", "worker_sessions", "support", "history_summary",
}
RUN_KEYS = {"schema_version", "id", "program", "scope", "producer", "returned", "state",
            "next", "start", "then", "on_return", "tidy", "card"}
HANDOFF_KEYS = {
    "schema_version", "id", "session_number", "occasion", "reason", "stopped_at", "next_step",
    "next_reads", "waits", "unhandled_returns", "chat_only_notes", "tidy", "report",
    "tethers", "development_artifacts", "card", "successor",
}
SUCCESSOR_SEAT_KEYS = ("model", "variant")
COMMANDS = {"seat.dispatch", "seat.quick", "seat.fork", "seat.resume", "relay.start", "relay.resume"}
HANDLE = re.compile(r"(?:\[ap:[A-Za-z0-9]+\]|[0-9a-fA-F]{8}(?:[0-9a-fA-F-]{0,28}))")
AP_ID = re.compile(r"^\[ap:[A-Za-z0-9]+\]$")
FENCE_OPEN = re.compile(r"^(`{3,}|~{3,})")
FENCE_INFO_OK = re.compile(r"(?:yaml|yml)?[ \t]*")
RECORD_INFOS = ("", "yaml", "yml")
# A scope's own title begins with its kind (optionally decorated). `Session S\d+`
# keeps multi-digit legacy session numbers scoping (Ledger U1-A4-F5: the one-digit
# `S\d` read `Session S01`, `S12` and `S120` as nothing, and their handoffs went
# missing from the derived inputs).
SCOPE_TITLE = re.compile(r"^[^A-Za-z]*(?:Chain|Unit|Wave|Session S\d+|Waypoint)\b")
# One record row's canonical title head, anchored at the title's start (C4-1 of
# [ap:4KJOJA]; WorkOrder [ap:LWFDUA] WO-2 and WO-5): optional leading decoration and the
# row's own AP-ID, then the ⚖️ mark, an optional in-flight status prefix, and one kind
# word — `⚖️ [DISPATCHED · | PARTIAL · | DRAFT · ]KIND · …`. A kind or status word
# anywhere later in a title is never this predicate's business: `re.search` is what made
# a DECISION titled with "RESULT" a completed row and an incidental exit word a closure.
ROW_TITLE_HEAD = re.compile(
    r"^[^A-Za-z\u2696]*(?:\[ap:[A-Za-z0-9]+\]\s*)?[^A-Za-z\u2696]*"
    r"\u2696\uFE0F?\s*(?:(DISPATCHED|PARTIAL|DRAFT)\s*·\s*)?"
    r"(RESULT|DECISION|CONSOLIDATION|GO|AMEND|NO-GO|REVISE|UPHOLD|AGREE|DISAGREE)(?![A-Za-z-])")
# The status prefixes a socket carries while its worker is still working; a row whose
# status is one of these is dispatched work, never a landed record (RESULT [ap:XJNC7N];
# CONSOLIDATION [ap:VL689Q] §3).
ROW_OPEN_STATUSES = ("DISPATCHED", "PARTIAL", "DRAFT")
# The canonical ⚖️ DECISION · head, anchored at the title's start (C4-2 of
# [ap:4KJOJA]; WorkOrder [ap:LWFDUA] WO-4): the text after it is the record's own
# act, and a word anywhere later in the title is never read by the exit predicate.
# The census guard pins every exit-bearing DECISION head the four real snapshots
# carry (test_census_exit_acts).
DECISION_ACT_HEAD = re.compile(
    r"^[^A-Za-z\u2696]*(?:\[ap:[A-Za-z0-9]+\]\s*)?[^A-Za-z\u2696]*"
    r"\u2696\uFE0F?\s*DECISION\s*·\s*")
# An exit DECISION's act forms — the head's first field begins with one (exit ·
# bound reached · abandon · re-charter · sizing; CONSOLIDATION [ap:VL689Q] §3
# Rule 4, REMEDIATION CHAIN [ap:TRNPMZ] exit′). An incidental word elsewhere in
# the title (`the cancelled exit`, `exit 0` mid-title, `exits`) never counts.
EXIT_ACT_FORMS = re.compile(r"(?:exit|bound\s+reached|abandon|re-charter|sizing)\b", re.I)
# A certification act: a unit token (`unit`/`wave`/`session`/`U\d+`) and CERTIFIED
# together in the head's first field, or the ordinary `unit|wave|session
# certified` — with the census's future and negative forms excluded in code
# (`→ … then CERTIFIED` routes to a later certification; `not certified` refuses
# one). The four snapshots' real certifications are all the uppercase form with a
# commit pin; `U32 not certified on its full event` and `…, full event, CERTIFIED`
# after an arrow are the negative shapes the guards exist for.
CERT_ACT_FORMS = re.compile(
    r"\b(?:(?:unit|wave|session)\b|U\d+\b)[^→·]*?\bCERTIFIED\b(?![A-Za-z-])"
    r"|\b(?:unit|wave|session)\s+[Cc]ertified\b(?![A-Za-z-])")
# An activity-preserving title family, not an exit identity: a DECISION whose
# title mentions its scope's certification or an exit form anywhere stays an
# activity row (a calibration that routes to a later certification, a ruling on a
# cancelled exit — the census's TW3OZZ/HQ3220/DCIWEJ shapes; implementation_side
# only classifies activity, never closure). Scope-closing exit identity is
# exit_decision's act plus exit_witness's scope kind and R6 placement.
EXIT_ROW_TITLE = re.compile(
    r"\b(?:CERTIFIED|certified)\b|\b(?:exit|bound\s+reached|abandon|re-charter|sizing)\b",
    re.I)
# A consolidation socket's kind, named in its canonical socket title (WO-r2-3 of
# [ap:DR2ULZ]; CONSOLIDATION [ap:VL689Q] §3: the socket `⚖️ DISPATCHED ·
# CONSOLIDATION · ‹kind› · covers …`, the landed account `⚖️ CONSOLIDATION ·
# accepted · ‹kind› through …`): the third resolution of the kind, after the
# typed record and the `dispatch:` block — where a socket's kind is written must
# not decide anything.
CONSOLIDATION_KIND_TITLE = re.compile(
    r"^[^A-Za-z\u2696]*(?:\[ap:[A-Za-z0-9]+\]\s*)?[^A-Za-z\u2696]*"
    r"\u2696\uFE0F?\s*(?:(?:DISPATCHED|PARTIAL|DRAFT)\s*·\s*)?CONSOLIDATION"
    r"(?:\s*·\s*(?:accepted|DISPATCHED|PARTIAL|DRAFT))?\s*·\s*(FINAL|PREFIX)\b")
SPEC_ARTIFACT_TITLE = re.compile(r"^[^A-Za-z]*(?:SkyView|UnitSpec|WaveSpec|Instrument|MasterSpec)\b")
# The audit family a row can belong to: the word `audit` with any qualifier
# before it — hyphenated (`Lump-B audit`) or several words (`Whole unit audit`)
# — and a word boundary after it, so `📁 Auditor notes` is not an audit
# (U1-ROWS2, Desk-143 DR-20261204-142; Chain 3 WO-3 item 4 of [ap:RBM605]).
AUDIT_ROW_TITLE = re.compile(r"📁\s*(?:(?:[\w-]+\s+)*[Aa]udit\b|Consensus\b)")
# The canonical spec-audit title words, anywhere in a dock's title (`📁 Spec audit`,
# `· spec audit`): the recipes' name for the authoring lineage's own review docks.
SPEC_AUDIT_PHRASE = re.compile(r"[Ss]pec\s+audit")

# A prose prompt's own typed role line (Chain 3 O1 of [ap:7F81NT]): the column-0
# `session_role:` header a dispatched dock carries when its note is the prompt
# itself, with no dispatch block. The token right after the colon, quotes
# stripped.
SESSION_ROLE_HEADER = re.compile(r"^session_role[ \t]*:[ \t]*['\"]?([A-Za-z][\w-]*)", re.M)
REMINDER = (
    "Reminder: follow the Primary Worker Clause [ap:6EKDRI] — load what the dispatch above marks load: before "
    "(worker clauses, then tabs, then estates, then attachments), then continue reading what follows; "
    "load in_prose items where the text below says, and after items once you reach its end."
)


class BookkeepingError(Exception):
    """A named malformed/preflight/effect outcome, never an inferred launch result."""
    def __init__(self, message: str, *, code="malformed_input", step="check", outcome="failed"):
        super().__init__(message)
        self.code, self.step, self.outcome = code, step, outcome


class _HandoffRequest(dict):
    """A normal request mapping retaining the exact file text for its operation receipt."""
    def __init__(self, value, submitted_text):
        super().__init__(value)
        self.submitted_text = submitted_text


def _require(condition, message, *, code="malformed_input", step="check", outcome="failed"):
    if not condition:
        raise BookkeepingError(message, code=code, step=step, outcome=outcome)


class _UniqueLoader(yaml.SafeLoader):
    """YAML mappings have exactly one value for each key; merges cannot hide duplicates."""


def _unique_mapping(loader, node, deep=False):
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in result
        except TypeError as error:
            raise BookkeepingError("A YAML mapping key must be a scalar.") from error
        _require(not duplicate, f"Duplicate YAML key: {key}.")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)
_UniqueLoader.add_constructor("tag:yaml.org,2002:timestamp", lambda loader, node: loader.construct_scalar(node))


# The plain (duplicable) fenced-YAML reads: libyaml's CSafeLoader when the
# interpreter has it, the pure-Python SafeLoader otherwise — chosen once at import,
# so a Python without libyaml falls back instead of breaking ([ap:KFRCJ7] R1).
_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _yaml(text):
    try:
        return yaml.load(text, Loader=_UniqueLoader)
    except yaml.YAMLError as error:
        raise BookkeepingError(f"Malformed YAML: {error}") from error


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as error:
        raise BookkeepingError(f"The form must contain JSON-compatible values: {error}") from error


def _digest(value):
    return sha256((value if isinstance(value, str) else _json(value)).encode("utf-8")).hexdigest()


def _mapping(value, where, allowed=None, required=()):
    _require(isinstance(value, dict), f"{where} must be a mapping.")
    _require(all(isinstance(k, str) for k in value), f"{where} has a non-text schema key.")
    if allowed is not None:
        _require(not (value.keys() - allowed), f"{where} has unknown fields: {sorted(value.keys() - allowed)}.")
    _require(not (set(required) - value.keys()), f"{where} is missing fields: {sorted(set(required) - value.keys())}.")
    return value


def _text(value, where):
    _require(isinstance(value, str) and bool(value.strip()), f"{where} must be non-empty text.")
    return value


def _list(value, where):
    _require(isinstance(value, list), f"{where} must be an ordered list.")
    return value


def _handle(value, where, *, locator=False):
    _text(value, where)
    match = HANDLE.match(value)
    _require(bool(match) and (locator or match.end() == len(value)), f"{where} must name a concrete handle.")
    return match.group()


def _strings(value, where):
    for item in _list(value, where):
        _text(item, where)
    return value


def _fenced(value):
    return "```yaml\n" + yaml.safe_dump(value, allow_unicode=True, sort_keys=False) + "```\n"


def _fence_blocks(note):
    """Complete fenced blocks as (info, body, body_start, start, end).

    Markdown boundaries: an opening line is 3+ backticks or tildes with an
    optional info string; the block ends at the next line of the same character,
    at least as long, carrying no info. A closing fence therefore never opens
    another block, so fenced examples around a record cannot make the reader
    parse intervening prose as YAML. start/end span the block's exact source
    bytes (opener through the closing marker, without its line ending);
    body_start is where the body begins; info is the opener's info string.
    """
    blocks, fence, offset = [], None, 0
    for line in note.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        if fence is None:
            mark = FENCE_OPEN.match(stripped)
            if mark:
                marks = mark[1]
                rest = stripped[len(marks):]
                info = rest if FENCE_INFO_OK.fullmatch(rest) else rest.strip()
                fence = (marks, info, offset, offset + len(line), [])
        else:
            marks, info, start, body_start, body = fence
            if (len(stripped) >= len(marks) and stripped.startswith(marks[0] * len(marks))
                    and not (set(stripped) - {marks[0], " ", "\t"})):
                blocks.append((info, "".join(body), body_start, start, offset + len(stripped)))
                fence = None
            else:
                body.append(line)
        offset += len(line)
    return blocks


def _verdict_record(note):
    """The existing top-level focused-verdict record: one fenced YAML mapping
    whose root carries `verdict:` (the audit GO form, unwrapped). Decoded with
    the archive reader's gate tolerance: absent, malformed or ambiguous forms
    yield no record and the caller's existing rules decide."""
    found = []
    for info, body, *_ in _fence_blocks(note):
        if info in RECORD_INFOS and re.search(r"\bverdict\s*:", body):
            try:
                value = yaml.load(body, Loader=_SAFE_LOADER)
            except yaml.YAMLError:
                continue
            if isinstance(value, dict) and "verdict" in value:
                found.append(value)
    return found[0] if len(found) == 1 else None


def _record(note, key, *, required=False, skip_quoted_scalar=False):
    """Read one typed mapping, fenced or bare, without reserializing its surroundings.

    Only yaml, yml and bare fenced blocks are records; a closing fence never
    opens another block, and a key-looking line inside a plain fenced example is
    not a bare top-level record. With skip_quoted_scalar=True — the history
    classifier's optional dispatch read only — a candidate block whose every
    column-0 `<key>:` key line carries an inline quoted scalar is skipped before
    parsing: it is a pointer at the record preserved elsewhere in the note (a
    consolidation's account-metadata block), provably not the record itself, so
    the strict loader never meets its unrelated prose. The outside-fence bare
    fallback, the one-record check and `required` are unchanged.
    """
    found = []
    blocks = _fence_blocks(note)
    for info, body, *_ in blocks:
        if info in RECORD_INFOS and re.search(rf"\b{re.escape(key)}\s*:", body):
            if skip_quoted_scalar:
                key_line = re.compile(rf"^{re.escape(key)}[ \t]*:")
                quoted_line = re.compile(
                    rf"{re.escape(key)}[ \t]*:[ \t]*(?:'(?:[^'\n]|'')*'|\"(?:[^\"\\\n]|\\.)*\")[ \t]*$")
                key_lines = [line for line in body.splitlines() if key_line.match(line)]
                if key_lines and all(quoted_line.fullmatch(line) for line in key_lines):
                    continue  # a pointer at the preserved record, never parsed for this read
            value = _yaml(body)
            if isinstance(value, dict) and key in value:
                found.append(value[key])
    if not found:
        pieces, cursor = [], 0
        for _info, _body, _body_start, start, end in blocks:
            pieces.append(note[cursor:start])
            cursor = end
        outside = "".join(pieces) + note[cursor:] if pieces else note
        if re.search(rf"^{re.escape(key)}\s*:", outside, re.M):
            # Bare records are used by live ConductorState notes too.
            value = _yaml(note)
            if isinstance(value, dict) and key in value:
                found.append(value[key])
    _require(len(found) <= 1, f"There must be only one {key} block.")
    if required:
        _require(len(found) == 1 and isinstance(found[0], dict), f"The {key} block is absent or malformed.")
    return found[0] if found else None


def _visible_headings(note):
    """Find Markdown headings outside fences; nested assignment headings stay intact."""
    fenced, out, offset = None, [], 0
    for line in note.splitlines(keepends=True):
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            if fenced is None:
                fenced = marker[1][0]
            elif marker[1][0] == fenced:
                fenced = None
        elif fenced is None:
            match = re.match(r"^(#{1,6})[ \t]+(.+?)[ \t]*\r?\n?$", line)
            if match:
                out.append((len(match[1]), match[2], offset, offset + len(line)))
        offset += len(line)
    return out


def _memory(value, where="state.memory"):
    _mapping(value, where, {"schema_version", *CLASSES})
    if "schema_version" in value:
        _require(value["schema_version"] == 1, f"{where}.schema_version must be 1.")
    for cls in CLASSES:
        for identifier, entry in _mapping(value.get(cls, {}), f"{where}.{cls}").items():
            _text(identifier, f"{where}.{cls} id")
            _mapping(entry, f"{where}.{cls}.{identifier}", MEMORY_FIELDS, MEMORY_FIELDS)
            for key in MEMORY_FIELDS:
                _text(entry[key], f"{where}.{cls}.{identifier}.{key}")
            _handle(entry["scope"], f"{where}.{cls}.{identifier}.scope", locator=True)
            _handle(entry["source"], f"{where}.{cls}.{identifier}.source", locator=True)


def _tidy(value):
    if value is None:
        return
    _mapping(value, "tidy", {"inventory", "keep", "retire"})
    for identifier, digest in _mapping(value.get("inventory", {}), "tidy.inventory").items():
        _text(identifier, "tidy.inventory id")
        _require(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest), "tidy.inventory needs SHA-256 digests.")
    _strings(value.get("keep", []), "tidy.keep")
    for entry in _list(value.get("retire", []), "tidy.retire"):
        _mapping(entry, "tidy.retire entry", {"id", "reason", "source"}, {"id", "reason", "source"})
        _text(entry["id"], "tidy.retire.id")
        _text(entry["reason"], "tidy.retire.reason")
        _handle(entry["source"], "tidy.retire.source", locator=True)
    ids = list(value.get("keep", [])) + [r["id"] for r in value.get("retire", [])]
    _require(len(ids) == len(set(ids)), "Each tidy id has only one keep or retire disposition.")
    _require(not (set(ids) - value.get("inventory", {}).keys()), "A tidy selection must name an id in its inventory.")


def _next(value):
    _mapping(value, "next", {"key", "mode", "form", "parent", "title", "node_type", "tags", "dispatch", "carry",
                             "handle", "record_kind"},
             {"mode"})
    _require(value["mode"] in ("self", "create", "none", "existing"),
             "next.mode must be self, create, none or existing.")
    if value["mode"] != "none":
        _require(value.get("form") in ("full", "quick"), "next.form must be full or quick.")
    if value["mode"] == "create":
        _mapping(value, "next.create", required=("parent", "title", "node_type", "tags"))
        _handle(value["parent"], "next.parent")
        _text(value["title"], "next.title")
        _require(not re.search(r"(?:^|\s)#[\w-]+(?:\s|$)|^\s*\[ap:", value["title"]),
                 "next.title carries no AP-ID or tags; use the tags parameter.")
        _require(value["node_type"] in ("ordinary", "dock"), "next.node_type must be ordinary or dock.")
        _strings(value["tags"], "next.tags")
        if value["form"] == "full":
            _mapping(value.get("dispatch"), "next.dispatch")
    if value["mode"] == "existing":
        # U2 §6.3: adopt exactly the named pre-made socket; it must already hold
        # its assignment, so this descriptor carries no authored copy of it.
        _require("handle" in value, "next.mode existing requires the pre-made socket's exact handle.")
        _handle(value["handle"], "next.handle")
        _require("carry" not in value,
                 "§6.3: carry is omitted for an existing-mode descriptor; its prompt already contains what it reads.")
    elif "handle" in value:
        _require(False, "next.handle belongs to an existing-mode descriptor only.")
    carry = value.get("carry") or {}
    _mapping(carry, "next.carry", set(CLASSES))
    for cls, ids in carry.items():
        _strings(ids, f"next.carry.{cls}")
        _require(len(ids) == len(set(ids)), f"next.carry.{cls} has duplicate ids.")


# @beacon[
#   id=conductor-bookkeeping@parse_return_page,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Parse the one authored return page with strict YAML fixed sections explicit memory and opaque U2 slots; no effects or classification are performed.,
# ]
def parse_return_page(note: str, page: str) -> dict:
    """Parse U1 v1, preserving the exact submitted note and the Conductor's words."""
    _handle(page, "page")
    headings = [h for h in _visible_headings(note) if h[0] == 2 and h[1] in SECTIONS]
    _require([h[1] for h in headings] == list(SECTIONS), "The six return-page sections must occur once in their fixed order.")
    sections = {h[1]: note[h[3]:headings[i + 1][2] if i + 1 < len(headings) else len(note)].strip()
                for i, h in enumerate(headings)}
    for name in SECTIONS[:-1]:
        _text(sections[name], f"The {name} section")
    blocks = _fence_blocks(sections["Run"])
    outside = (sections["Run"][:blocks[0][3]] + sections["Run"][blocks[0][4]:]) if blocks else sections["Run"]
    _require(len(blocks) == 1 and blocks[0][0] in RECORD_INFOS and not outside.strip(),
             "Run must contain exactly one fenced YAML block.")
    envelope = _mapping(_yaml(blocks[0][1]), "Run", {"run"}, {"run"})
    run = _mapping(envelope["run"], "run", RUN_KEYS,
                   {"schema_version", "id", "program", "scope", "producer", "returned", "next", "start"})
    _require(type(run["schema_version"]) is int and run["schema_version"] == 1, "run.schema_version must be 1.")
    _text(run["id"], "run.id")
    _handle(run["program"], "run.program")
    _handle(run["scope"], "run.scope")
    producer = _mapping(run["producer"], "run.producer", {"kind", "session", "conductor_number", "base_session"},
                        {"kind", "session", "conductor_number"})
    _require(producer["kind"] in ("conductor", "fork"), "producer.kind must be conductor or fork.")
    _text(producer["session"], "producer.session")
    _require(type(producer["conductor_number"]) is int and producer["conductor_number"] > 0,
             "producer.conductor_number must be a positive integer.")
    if producer["kind"] == "fork":
        _text(producer.get("base_session"), "producer.base_session")
    for returned in _list(run["returned"], "run.returned"):
        _mapping(returned, "returned entry", {"socket", "version", "disposition", "observation"},
                 {"socket", "version", "disposition"})
        _handle(returned["socket"], "returned.socket")
        _text(returned["version"], "returned.version")
        _require(returned["disposition"] in ("resolved", "partial", "draft", "unchanged"), "Invalid returned disposition.")
        if "observation" in returned:
            _mapping(returned["observation"], "returned.observation")
    sockets = [r["socket"] for r in run["returned"]]
    _require(len(set(sockets)) == len(sockets), "A returned socket occurs only once.")
    state = _mapping(run.get("state", {}), "run.state", {"set", "memory", "closes", "retires"})
    _mapping(state.get("set", {}), "run.state.set", FULL_FIELDS | QUICK_FIELDS)
    _memory(state.get("memory", {}))
    for item in _list(state.get("closes", []), "state.closes"):
        _mapping(item, "state.closes entry", {"id", "source"}, {"id", "source"})
        _text(item["id"], "state.closes.id")
        _handle(item["source"], "state.closes.source", locator=True)
    for item in _list(state.get("retires", []), "state.retires"):
        _mapping(item, "state.retires entry", {"class", "id", "reason", "source"}, {"class", "id", "reason", "source"})
        _require(item["class"] in ("rules", "owed"), "state.retires.class must be rules or owed.")
        _text(item["id"], "state.retires.id")
        _text(item["reason"], "state.retires.reason")
        _handle(item["source"], "state.retires.source", locator=True)
    jobs = run["next"] if isinstance(run["next"], list) else [run["next"]]
    keys = []
    for job in jobs:
        _next(job)
        keys.append(job.get("key", "main"))
    _require(len(set(keys)) == len(keys), "Fan-out jobs need unique keys.")
    _require(sum(j["mode"] == "self" for j in jobs) <= 1, "A page can be only one self-mode instruction.")
    if isinstance(run["next"], list):
        _require(all(j.get("key") for j in jobs), "Every fan-out next descriptor needs its key.")
    starts = run["start"] if isinstance(run["start"], list) else [run["start"]] if run["start"] is not None else []
    for start in starts:
        _mapping(start, "start", {"command", "argv", "job"}, {"command", "argv"})
        _require(start["command"] in COMMANDS, "start.command must be one of the six U1 commands.")
        _strings(start["argv"], "start.argv")
    header = note[:headings[0][2]]
    dispatch = _record(header, "dispatch")
    if any(j["mode"] == "self" and j["form"] == "full" for j in jobs):
        _mapping(dispatch, "The self-mode dispatch header")
        _dispatch_check(dispatch, {})
    for job in jobs:
        if job["mode"] == "create" and job["form"] == "full":
            _dispatch_check(job["dispatch"], {})
    for key in ("then", "on_return"):
        _require(run.get(key) is None or isinstance(run[key], dict), f"run.{key} must be null or an opaque mapping.")
    _tidy(run.get("tidy"))
    _mapping(run.get("card", {}), "run.card", {"progress"})
    if "progress" in run.get("card", {}):
        _text(run["card"]["progress"], "card.progress")
    _json(run)
    return {"page": page, "note": note, "header": header, "sections": sections, "run": run, "dispatch": dispatch}


# @beacon[
#   id=conductor-bookkeeping@parse_handoff_file,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Parse the small hand-over request without a root-note dump or inferred ruling; an optional successor mapping (model and/or variant text) is accepted only on occasion handoff; terminal card choices retain their existing report rule.,
# ]
def parse_handoff_file(text: str, program: str) -> dict:
    """Read the v1 facts-only hand-over file; parsing has no domain effects.

    An optional ``successor: {model, variant}`` names the next Conductor's seat
    for the existing self-resume (either key alone); only ``occasion: handoff``
    seats a successor, so the key is malformed input on any other occasion.
    """
    _handle(program, "program")
    outer = _mapping(_yaml(text), "handoff file", {"handoff_request"}, {"handoff_request"})
    request = _mapping(outer["handoff_request"], "handoff_request", HANDOFF_KEYS, {
        "schema_version", "id", "session_number", "occasion", "reason", "stopped_at", "next_step",
        "report", "tidy", "card"})
    _require(type(request["schema_version"]) is int and request["schema_version"] == 1, "handoff_request.schema_version must be 1.")
    _require(type(request["session_number"]) is int and request["session_number"] > 0, "session_number must be a positive integer.")
    for key in ("id", "reason", "stopped_at", "next_step"):
        _text(request[key], f"handoff_request.{key}")
    _require(request["occasion"] in ("handoff", "halt", "work_complete", "seal"), "Invalid hand-over occasion.")
    if "successor" in request:
        _require(request["occasion"] == "handoff",
                 "handoff_request.successor names the next Conductor's seat; only occasion handoff seats one.")
        seat = _mapping(request["successor"], "handoff_request.successor", set(SUCCESSOR_SEAT_KEYS))
        _require(bool(seat), "handoff_request.successor names a model, a variant or both.")
        for key in seat:
            _text(seat[key], f"handoff_request.successor.{key}")
    for handle in _list(request.get("next_reads", []), "next_reads"):
        _handle(handle, "next_reads entry")
    for wait in _list(request.get("waits", []), "waits"):
        _mapping(wait, "waits entry", {"kind", "target", "socket", "expected"}, {"kind", "target", "expected"})
        _require(wait["kind"] in ("seat", "relay"), "wait.kind must be seat or relay.")
        _text(wait["target"], "wait.target")
        _text(wait["expected"], "wait.expected")
        if wait.get("socket"):
            _handle(wait["socket"], "wait.socket")
    for key in ("unhandled_returns", "chat_only_notes", "tethers", "development_artifacts"):
        for item in _list(request.get(key, []), key):
            _mapping(item, f"{key} entry")
    _tidy(request["tidy"])
    report = _mapping(request["report"], "report", {
        "summary", "observed_state", "deliverables", "evidence", "direct_worker_steers", "allocator_lines", "human"},
        {"summary", "observed_state", "human"})
    for key in ("summary", "observed_state", "human"):
        _text(report[key], f"report.{key}")
    for key in ("deliverables", "evidence", "direct_worker_steers", "allocator_lines"):
        _list(report.get(key, []), f"report.{key}")
    card = _mapping(request["card"], "card", {"progress", "result", "owed", "report", "no_report"})
    for key in ("progress", "result", "report", "no_report"):
        if key in card:
            _text(card[key], f"card.{key}")
    if request["occasion"] != "handoff":
        _require("result" in card and "owed" in card, "A terminal stop needs card.result and card.owed.")
    if request["occasion"] in ("work_complete", "seal"):
        _require(("report" in card) != ("no_report" in card), "A done card needs exactly one of report or no_report.")
    _json(request)
    return _HandoffRequest(copy.deepcopy(request), text)


def _successor_seat(successor) -> dict:
    """The requested successor model/variant, in launch-flag order; empty when the file names none."""
    return {key: successor[key] for key in SUCCESSOR_SEAT_KEYS if key in (successor or {})}


def _seat_words(successor) -> list:
    """The existing launch owner's own --model/--variant flags for a requested seat; none when absent."""
    return [word for key, value in _successor_seat(successor).items() for word in (f"--{key}", value)]


# @beacon[
#   id=conductor-bookkeeping@compile_start,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compile the six named starts through the seat or relay parser with whole-token references; no shell evaluation owner execution fallback or U2 rule is introduced.,
# ]
def compile_start(start: dict | None, refs: dict) -> dict | None:
    """Compile the allowed argv with its real owner's parser, without executing it."""
    if start is None:
        return None
    _mapping(start, "start", {"command", "argv", "job"}, {"command", "argv"})
    _require(start["command"] in COMMANDS, "start.command must be one of the six U1 commands.")
    argv = _strings(start["argv"], "start.argv")
    replaced = []
    for arg in argv:
        if arg.startswith("$"):
            _require(arg in ("$socket", "$program", "$page") and arg[1:] in refs,
                     f"Unknown or unavailable whole-token reference: {arg}.")
            arg = _text(refs[arg[1:]], arg)
        replaced.append(arg)
    owner, verb = start["command"].split(".")
    # These are the short command grammar's exclusions, not new owner policy.
    flags = {arg.split("=", 1)[0] for arg in replaced if arg.startswith("--")}
    _require("--force" not in flags, "The U1 start grammar does not include --force.")
    if owner == "seat":
        import oc_seat
        parser = oc_seat.parser()
        _require("--no-wait" in flags, "Seat starts must use --no-wait; step owns the wait.")
        _require(not flags.intersection({"--self", "--fork-self", "--forklift", "--doorbell", "--check-only"}),
                 "A page names a worker start, not a Manager or Conductor self-fork or a check-only call.")
    else:
        import oc_relay
        parser = oc_relay.parser()
        _require("--foreground" not in flags, "The relay owner detaches; the U1 start grammar has no --foreground.")
    errors = io.StringIO()
    try:
        with redirect_stderr(errors), redirect_stdout(errors):
            args = parser.parse_args([verb, *replaced])
    except SystemExit as error:
        raise BookkeepingError(f"{start['command']} parser: {errors.getvalue().strip()}") from error
    if owner == "seat":
        _require(not any(getattr(args, key, False) for key in ("force", "fork_self", "forklift", "check_only")),
                 "The parsed start is outside the U1 worker command grammar.")
        _require(bool(getattr(args, "socket", None)), f"{start['command']} requires --socket.")
        if verb == "quick":
            _require(bool(args.agent or args.fork_from), "seat.quick requires the explicitly named --agent or worker --fork-from.")
        if verb == "fork":
            _require(bool(args.base), "seat.fork requires an explicitly named --base.")
    else:
        _require(not getattr(args, "foreground", False), "The relay start uses its existing detached owner.")
    # Namespace functions are not serialized and never called by compilation.
    parsed = {k: v for k, v in vars(args).items() if not callable(v)}
    _json(parsed)
    return {"command": start["command"], "owner": owner, "verb": verb,
            "argv": replaced, "parsed": parsed, "job": start.get("job", "main")}


class _Tree:
    """One ordered normalized snapshot, with the existing handle resolver vocabulary; its parent
    lookup and child order are the one virtual placement model, re-homing each moved root from its
    recorded placement ([ap:CJ00F8])."""
    def __init__(self, tree):
        from oc_archive_inventory import HandleIndex, inventory_row
        self.tree = tree
        raw = tree.get("nodes", tree.get("rows", []))
        self.nodes = list(raw.values()) if isinstance(raw, dict) else list(raw)
        self.nodes = [inventory_row({**n, "id": n.get("id") or n.get("uuid"),
                                    "parent_id": n.get("parent_id", n.get("parent"))}, i)
                      for i, n in enumerate(self.nodes)]
        _require(all(n.get("id") and isinstance(n.get("note"), str) for n in self.nodes),
                 "The normalized tree needs each exact id, parent, name and note.", code="history_unreadable")
        _require(len({n["id"] for n in self.nodes}) == len(self.nodes), "The normalized tree has duplicate ids.",
                 code="history_unreadable")
        self.index = HandleIndex(self.nodes)
        self.children = defaultdict(list)
        for node in self.nodes:
            self.children[node["parent_id"]].append(node)
        self._typed_cache = {}
        # Per-instance memo of the five pure reads (gate, dispatch, administrative,
        # rows, top-level lineage) — never module level ([ap:KFRCJ7] R1): only a
        # successful read enters a cache, and dict/list values are handed out as copies.
        self._gate_cache = {}
        self._dispatch_cache = {}
        self._administrative_cache = {}
        self._rows_cache = {}
        self._lineage_cache = {}
        root = tree.get("root")
        self.root = self.resolve(root.get("id") if isinstance(root, dict) else root)
        self._build_placements(tree)

    def _build_placements(self, tree):
        """One virtual placement model, built once before any consumer runs ([ap:CJ00F8]): every moved
        root goes back to its recorded original parent and sibling order; everything else keeps its
        physical parent and order; a retained archive root that a recorded placement uses as an anchor
        is first restored to its witnessed gap among the live siblings (_restore_retained_anchors) —
        NEXUS's archive serving order is a display projection, never chronology; a moved root's
        descendants travel with it; and a moved root without usable recorded placement stays physically
        under its earlier-record Dock, is named in self.unplaced and is never walked. The Dock's
        Working-notes lane is a container, never a moved root: it is recognised by its title with the
        archives' leading 📦 marks removed (oc_view_story._plain_title, the discovery owner's own
        normalisation), identically for a live-served and an archive-served Dock. Building never
        raises and never mutates the caller's tree."""
        from oc_archive_cut import EARLIER_WORKING
        from oc_view_story import _plain_title
        self.vparent = {node["id"]: node.get("parent_id") for node in self.nodes}
        self.unplaced = []
        self.placed_age = {}
        docks, lanes = [], {}
        for handle in tree.get("earlier_records") or ():
            try:
                dock = self.resolve(handle)
            except BookkeepingError:
                continue  # an unresolvable Dock holds no reachable rows either way
            lane = next((c for c in self.children.get(dock["id"], ())
                         if _plain_title(c["title"]) == EARLIER_WORKING), None)
            docks.append(dock)
            lanes[dock["id"]] = lane["id"] if lane else None
        processing = []
        for dock_index, dock in enumerate(docks):
            lane_id = lanes[dock["id"]]
            members = [c["id"] for c in self.children.get(dock["id"], ()) if c["id"] != lane_id]
            if lane_id:
                members += [c["id"] for c in self.children.get(lane_id, ())]
            recorded = tree.get("dock_root_order") or {}
            listed = {str(r) for r in recorded.get(str(dock["id"])) or ()}
            known = [r for r in dict.fromkeys(str(r) for r in recorded.get(str(dock["id"])) or ())
                     if r in set(members)]
            rest = [r for r in members if r not in listed]
            for place, root_id in enumerate(known + rest):
                processing.append(((dock_index, place), root_id, dock["id"]))
        placements = tree.get("placements") or {}
        containers = {dock["id"] for dock in docks} | {lane for lane in lanes.values() if lane}
        pending = {root_id for _age, root_id, _dock in processing}
        decided = {}

        def anchor_state(anchor, parent_id):
            if anchor is None:
                return "null"
            if anchor in self._retained_invalid:
                return "invalid"  # a retained archive anchor whose evidence failed a named check
            if anchor in decided:
                if decided[anchor][0] == "unplaced" or self.vparent.get(anchor) != parent_id:
                    return "gone"  # unplaced, or displaced under another parent
                return "stands"
            if anchor in pending:
                return "pending"
            if anchor not in self.index.rows:
                return "gone"
            return "stands" if self.vparent.get(anchor) == parent_id else "gone"

        def refuse(root_id, dock_id, why):
            decided[root_id] = ("unplaced", why)
            self.unplaced.append({"root": root_id, "ap": self.ref(self.index.rows[root_id]),
                                  "why": why, "dock": str(dock_id)})
            return "unplaced"

        def place(root_id, parent_id, index, step, age):
            node_row = self.index.rows[root_id]
            current = self.vparent.get(root_id)
            if current is not None and current in self.children:
                try:
                    self.children[current].remove(node_row)
                except ValueError:
                    pass
            siblings = self.children[parent_id]
            siblings.insert(index, node_row)
            self.vparent[root_id] = parent_id
            self.placed_age[root_id] = age
            target = index  # step past consecutive rows an older cut already placed at that point
            while 0 <= target + step < len(siblings):
                other = self.placed_age.get(siblings[target + step]["id"])
                if other is None or other >= age:  # same cut and live rows are never stepped past
                    break
                target += step
            if target != index:
                siblings.insert(target, siblings.pop(index))
            decided[root_id] = ("placed", age)
            return "placed"

        def decide(age, root_id, dock_id):
            pairs = []
            for item in placements.get(root_id) or []:
                item = item if isinstance(item, dict) else {}
                value = item.get("placement") if isinstance(item.get("placement"), dict) else {}
                source = str(item.get("source") or "unknown")
                parent = value.get("original_parent")
                ok = isinstance(parent, str) and bool(parent)
                for key in ("after", "before"):
                    if key not in value:
                        ok = False
                    elif value[key] is not None and (not isinstance(value[key], str) or not value[key]):
                        ok = False
                pairs.append((value if ok else None, source))
            if any(value is None for value, _source in pairs):
                sources = sorted({source for value, source in pairs if value is None})
                return refuse(root_id, dock_id,
                              f"malformed placement evidence ({', '.join(sources)})")
            if not pairs:
                return refuse(root_id, dock_id, "no recorded placement")
            distinct = {}
            for value, source in pairs:
                key = (value.get("original_parent"), value.get("after"), value.get("before"))
                distinct.setdefault(key, []).append(source)
            if len(distinct) > 1:
                sources = sorted({source for group in distinct.values() for source in group})
                return refuse(root_id, dock_id, f"conflicting placements ({', '.join(sources)})")
            parent, after, before = next(iter(distinct))
            if parent not in self.index.rows:
                return refuse(root_id, dock_id, "original parent missing")
            if parent in containers:
                return refuse(root_id, dock_id, "original parent is an archive container")
            seen, current = set(), parent
            while current and current not in seen:
                if current == root_id:
                    return refuse(root_id, dock_id, "virtual-parent cycle")
                seen.add(current)
                current = self.vparent.get(current)
            a_state, b_state = anchor_state(after, parent), anchor_state(before, parent)
            for value, state in ((after, a_state), (before, b_state)):
                if state == "invalid":  # before any other anchor test: bad evidence never stands at the tail
                    row = self.index.rows.get(value)
                    return refuse(root_id, dock_id, f"retained archive anchor {self.ref(row) if row else value} "
                                                    f"unusable: {self._retained_invalid[value]}")
            ids = [node["id"] for node in self.children[parent]]
            if after is None:  # it stood first under its parent (or was its only child)
                return place(root_id, parent, 0, +1, age)
            if a_state == "pending" or (a_state == "gone" and b_state == "pending"):
                return None  # waits for a later pass
            if a_state == "stands":
                if b_state == "stands" and ids.index(before) < ids.index(after):
                    return refuse(root_id, dock_id, "anchors contradict the current order")
                return place(root_id, parent, ids.index(after) + 1, +1, age)
            if a_state == "gone" and b_state == "stands":
                return place(root_id, parent, ids.index(before), -1, age)
            return refuse(root_id, dock_id, "anchors unresolved")

        self._retained_invalid = {}
        self._restore_retained_anchors(tree, processing)
        waiting = list(processing)
        while waiting:
            still = []
            for age, root_id, dock_id in waiting:
                if decide(age, root_id, dock_id) is None:
                    still.append((age, root_id, dock_id))
            if len(still) == len(waiting):  # a pass that decided nothing ends the loop
                for _age, root_id, dock_id in still:
                    refuse(root_id, dock_id, "anchor cycle")
                break
            waiting = still

    def _restore_retained_anchors(self, tree, processing):
        """Relocate each retained archive root that a recorded placement uses as an anchor from
        NEXUS's display tail to its witnessed gap among the live siblings, before any moved-root
        decision runs. Serving an archived subtree after its parent's live children is a display
        projection, never chronology. The tree's `retained_anchor_order` carries, per selected
        root, witnesses the inventory read from the root's own archive export and the snapshot
        the referring placement event cites. Only the virtual child lists change, only by moving
        a selected root within its unchanged parent — no node dict, priority, physical parent,
        caller row or moved root changes, and the recorded placements still decide each moved
        root's exact spot afterwards. A root whose evidence is unavailable, whose witnesses are
        unusable or contradict the current sibling order, that cannot be witnessed into one gap,
        or that shares a gap with another selected root without exactly one witnessed order, is
        recorded in self._retained_invalid and never stands at the display tail: the dependent
        moved-root decision is refused by name."""
        retained = tree.get("retained_anchor_order") or {}
        if not retained:
            return
        moved = {root_id for _age, root_id, _dock in processing}

        def archive_root(node):
            marker = node.get("_nexus_archive")
            return isinstance(marker, dict) and marker.get("archive_root") == node["id"]

        def sibling_ids(witness):
            return [str(s.get("id")) for s in witness.get("siblings") or () if isinstance(s, dict)]

        def witness_legs(witness, root_id):
            """(member id, before r) pairs over the live skeleton, or None when the witness is
            unusable: its retained priority is missing, equals a live sibling's current priority,
            or its sibling list does not hold the root it witnesses. The snapshot's document
            order constrains the members it lists; the retained priority constrains them all."""
            priority = witness.get("priority")
            if priority is None:
                return None
            order, legs = None, []
            ids = sibling_ids(witness)
            if witness.get("siblings"):
                if root_id not in ids:
                    return None
                order = {member: at for at, member in enumerate(ids)}
            for member in skeleton:
                served = member.get("priority")
                if served is None or served == priority:
                    return None  # an equal or missing priority makes that witness unusable
                if order is not None and member["id"] in order:
                    legs.append((member["id"], order[member["id"]] < order[root_id]))
                legs.append((member["id"], served < priority))
            return legs

        def ordered_after(stranger_id, group_ids):
            """Whether the group's own witnesses order an unselected root inside the gap after
            every selected root: False when a witness orders it before one or none orders it."""
            seen = False
            for root_id in group_ids:
                for witness in (retained.get(root_id) or {}).get("witnesses") or ():
                    ids = sibling_ids(witness)
                    if stranger_id not in ids or root_id not in ids:
                        continue
                    if ids.index(stranger_id) > ids.index(root_id):
                        seen = True
                    else:
                        return False
            return seen

        by_parent = defaultdict(list)
        for root_id, entry in retained.items():
            if root_id not in self.index.rows:
                self._retained_invalid[root_id] = "the retained anchor row is not in this tree"
                continue
            by_parent[self.vparent.get(root_id)].append(root_id)
        for parent_id, roots in by_parent.items():
            children = self.children.get(parent_id) or []
            skeleton = [n for n in children if n["id"] not in moved and not archive_root(n)]
            at = {n["id"]: i for i, n in enumerate(skeleton)}
            bounds = {}
            for root_id in roots:
                entry = retained.get(root_id) or {}
                unavailable = [str(reason) for reason in entry.get("unavailable") or ()]
                if unavailable:
                    self._retained_invalid[root_id] = "; ".join(unavailable)
                    continue
                before, after, usable = set(), set(), 0
                for witness in entry.get("witnesses") or ():
                    legs = witness_legs(witness, root_id)
                    if legs is None:
                        continue
                    usable += 1
                    for member, is_before in legs:
                        (before if is_before else after).add(member)
                if not usable:
                    self._retained_invalid[root_id] = "no usable retained-anchor witness"
                    continue
                lower = max((at[m] for m in before), default=-1) + 1
                upper = min((at[m] for m in after), default=len(skeleton))
                if lower > upper:
                    self._retained_invalid[root_id] = "witnessed bounds contradict the current sibling order"
                elif lower < upper:
                    self._retained_invalid[root_id] = "the witnessed gap is underdetermined among the live siblings"
                else:
                    bounds[root_id] = upper
            gaps = defaultdict(list)
            for root_id, gap in bounds.items():
                gaps[gap].append(root_id)
            for gap in sorted(gaps):
                group = gaps[gap]
                if len(group) == 1:
                    order, why = list(group), None
                else:
                    order, why = self._gap_order(group, retained)
                if order is None:
                    for root_id in group:
                        self._retained_invalid[root_id] = why
                    continue
                prev_id = skeleton[gap - 1]["id"] if gap else None
                span_end = next((i for i, n in enumerate(children) if n["id"] == skeleton[gap]["id"]),
                                len(children)) if gap < len(skeleton) else len(children)
                group_ids = set(order)
                ambiguous = None
                for stranger in children[((next((i for i, n in enumerate(children) if n["id"] == prev_id), -1)
                                           if prev_id else -1) + 1):span_end]:
                    if stranger["id"] in at or stranger["id"] in group_ids:
                        continue
                    if not ordered_after(stranger["id"], group_ids):
                        ambiguous = (f"ambiguous gap: the unselected root {self.ref(stranger)} inside it "
                                     f"is not ordered against the selected roots by their witnesses")
                        break
                if ambiguous:
                    for root_id in group:
                        self._retained_invalid[root_id] = ambiguous
                    continue
                rows = [self.index.rows[root_id] for root_id in order]
                for row in rows:
                    children.remove(row)
                slot = (next(i for i, n in enumerate(children) if n["id"] == prev_id) + 1) if prev_id else 0
                children[slot:slot] = rows

    def _gap_order(self, group, retained):
        """The one order of several selected roots sharing a witnessed gap, taken from their
        witnesses' own sibling lists: (order, None), or (None, reason) when the witnesses
        conflict, cycle, or leave more than one possible order. Never ordered by identifier,
        served priority, creation time or event arrival."""
        edges = defaultdict(set)
        for root_id in group:
            for witness in (retained.get(root_id) or {}).get("witnesses") or ():
                ids = [str(s.get("id")) for s in witness.get("siblings") or () if isinstance(s, dict)]
                if root_id not in ids:
                    continue
                for other in group:
                    if other == root_id or other not in ids:
                        continue
                    if ids.index(other) > ids.index(root_id):
                        edges[root_id].add(other)
                    else:
                        edges[other].add(root_id)
        for root_id in group:
            if any(root_id in edges[other] for other in edges[root_id]):
                return None, "conflicting retained-anchor witness order"
        indegree = {root_id: sum(root_id in edges[other] for other in group if other != root_id)
                    for root_id in group}
        placed, order = set(), []
        while len(order) < len(group):
            ready = [root_id for root_id in group if root_id not in placed and not indegree[root_id]]
            if len(ready) != 1:
                return None, ("cyclic retained-anchor witness order" if not ready
                              else "no unique retained-anchor order in the shared gap")
            placed.add(ready[0])
            order.append(ready[0])
            for other in edges[ready[0]]:
                indegree[other] -= 1
        return order, None

    def resolve(self, handle):
        if handle in self.index.rows:
            return self.index.rows[handle]
        found = self.index.candidates(_handle(str(handle), "tree handle", locator=True))
        _require(len(found) == 1, f"History handle {handle} resolves to {len(found)} nodes.", code="history_unreadable")
        return self.index.rows[found[0]]

    def ref(self, node):
        return node.get("ap_id") or node["id"]

    def gate(self, node):
        cached = self._gate_cache.get(node["id"])
        if cached is not None:
            return dict(cached)  # a copy; the memo value itself is never handed out
        from oc_archive_inventory import decode_record
        record = decode_record(node["note"], "gate_record")
        value = record if record else (_verdict_record(node["note"]) or {})
        self._gate_cache[node["id"]] = value  # only a successful read enters the memo
        return dict(value)

    # @beacon[
    #   id=conductor-bookkeeping@typed_record,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Read one record's own typed payload in the forms its writer left: the strict gate_record or top-level verdict record, then a genuine consolidation: record, then a bare unlabelled YAML fence carrying kind and covers — preferring an accepted record when several candidates exist; plain fenced bodies parse through libyaml's CSafeLoader when the interpreter has it; never a dispatch's consolidation_assignment, quoted prose or a title.,
    # ]
    def typed_record(self, node):
        """A record's own typed payload, in the forms its writer left (Chain 3 WO-3
        item 3, A2 of [ap:DOV5LP]): the strict `gate_record` — or a top-level
        verdict record — through gate(), else a genuine `consolidation:` record,
        else a bare unlabelled YAML fence carrying `kind` and `covers`, preferring
        an accepted record when a note carries several (a preserved DRAFT
        consolidation_assignment beside the accepted account record). Never the
        assignment as the record when an accepted record also exists; never
        quoted prose or a title."""
        cached = self._typed_cache.get(node["id"])
        if cached is not None:
            return cached
        record = self.gate(node)
        if not record:
            own = _record(node["note"], "consolidation")
            if isinstance(own, dict) and own.get("kind") in ("FINAL", "PREFIX"):
                record = own
        if not record:
            bare = []
            for info, body, *_ in _fence_blocks(node["note"]):
                if info not in RECORD_INFOS or not re.search(r"\bkind\s*:", body) \
                        or not re.search(r"\bcovers\s*:", body):
                    continue
                try:
                    value = yaml.load(body, Loader=_SAFE_LOADER)
                except yaml.YAMLError:
                    continue
                if isinstance(value, dict) and value.get("kind") in ("FINAL", "PREFIX") \
                        and isinstance(value.get("covers"), dict):
                    bare.append(value)
            if bare:
                record = next((m for m in bare if str(m.get("status", "")).lower() == "accepted"),
                              bare[0])
        record = record or {}
        self._typed_cache[node["id"]] = record
        return record

    def gate_on(self, gate):
        """A record's typed ruling `on`: under the string key, or under the True
        key an unquoted `on:` decodes to (Chain 3 WO-1 item 1)."""
        on = gate.get("on")
        return gate[True] if on is None and True in gate else on

    # @beacon[
    #   id=conductor-bookkeeping@gate_edges,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=One tolerant reader for a record's typed ruling edges — the gate's `on` under the string key or the True key an unquoted `on:` decodes to, and its `target` as a handle string, a handle-plus-title string or an {ap: …} mapping — shared by lineage and the acceptance test so every caller reads `on` the same way.,
    # ]
    def gate_edges(self, gate):
        """A record's typed ruling edges (Chain 3 WO-1 item 1): its `on` (see
        gate_on) and its `target`. Values pass through resolve_edge, which reads
        an {ap: …} mapping or a string's leading handle."""
        return [edge for edge in (self.gate_on(gate), gate.get("target")) if edge is not None]

    def title_edge(self, node):
        """The canonical title locator `on [ap:…]`, read only as the fallback
        witness it is; None when the title carries no locator."""
        match = re.search(r"\bon\s+(\[ap:[A-Za-z0-9]+\])", node["title"])
        return match.group(1) if match else None

    def resolve_edge(self, value):
        """One ruling edge as a tree node: an {ap: …} mapping, or a string whose
        leading handle names it (`[ap:…]`, also with the record's title trailing
        it); None when the value names nothing resolvable."""
        value = value.get("ap") if isinstance(value, dict) else value
        if not isinstance(value, str):
            return None
        match = HANDLE.match(value)
        if not match:
            return None
        try:
            return self.resolve(match.group())
        except BookkeepingError:
            return None

    def title_revision(self, node):
        """A title's one revision mention (`@rev N`, `accepted at rev N`,
        `… checkpoint rev N`) as a number; None when the title names several
        distinct revisions or none — an ambiguous title never supplies the
        citation (Chain 3 WO-1 item 2)."""
        mentioned = {int(n) for n in re.findall(r"\brev\.?\s*(\d+)\b", node["title"], re.I)}
        return mentioned.pop() if len(mentioned) == 1 else None

    def acceptance_witness(self, node):
        """Whether a DECISION is the acceptance of a consolidation: typed facts
        first — its own `decision` opens with ACCEPT — then the canonical title
        forms: `accepted`, or the verb (`accept ‹label› rev N`, the real
        [ap:KF3FBR]). A REVISE, adjudication, reopen or tail-cut DECISION at the
        same revision is not an acceptance (Chain 3 WO-1 item 3, F3's other
        face)."""
        gate = self.gate(node)
        decision = str(gate.get("decision") or "")
        if re.match(r"\s*ACCEPT", decision, re.I):
            return True
        if re.match(r"\s*(?:REVISE|ADJUDICATE|REOPEN|TAIL[\s-]*CUT)\b", decision, re.I):
            return False
        title = node["title"]
        if re.search(r"\b(?:REVISE|adjudicate|reopen|tail[\s-]*cut)\b", title, re.I):
            return False
        return bool(re.search(r"\baccept(?:ed)?\b", title, re.I))

    def audit_row(self, node):
        """Whether a node is audit-shaped by the row classifier's family rule
        (AUDIT_ROW_TITLE): the one audit test every consumer shares, so an audit
        is never recognized here and missed there (Chain 3 WO-2 item 2)."""
        return bool(AUDIT_ROW_TITLE.search(node["title"].split(" · ", 1)[0]))

    def is_scope(self, node):
        # A scope's own title begins with its kind (optionally decorated); a
        # decision, result or audit dock that mentions one in its interior is a
        # row, never a scope. [ap:VL689Q] host/§3.
        return node["id"] == self.root["id"] or bool(SCOPE_TITLE.match(node["title"]))

    def is_unit(self, node):
        """The node's own title names a unit scope — the anchored kind word, so a
        helper socket or a DECISION whose title mentions Unit mid-title is never
        one. The one unit test: the authoring phase's anchor (rows), the owed
        barrier's enclosing reach (unit_scope) and the hand-over size observer
        (`_open_prefix_sizes`, Ledger U1-A4-F9: every uncompleted title
        containing the word Unit read KAGHVA's helper sockets and ruling titles
        as phantom open units) all read it."""
        return bool(re.match(r"^[^A-Za-z]*Unit\b", node["title"]))

    def exit_decision(self, node):
        """The DECISION's own act, the one exit predicate (C4-2 of [ap:4KJOJA];
        WorkOrder [ap:LWFDUA] WO-4): `exit` for an exit DECISION, `certified` for
        a certification, None otherwise. The typed ruling states the act first
        (a `decision:` field beginning with a whole act word); otherwise the
        anchored ⚖️ DECISION · head decides — its first field beginning with an
        exit form (exit · bound reached · abandon · re-charter · sizing), or a
        certification (a unit token and CERTIFIED together in the field; the
        waves' `certified`). An incidental word anywhere later in a title never
        counts: `the cancelled exit`, `exit 0` mid-title, `exits`, `not
        certified` and `→ … then CERTIFIED` (a future certification) are all
        None. What closes a scope adds exit_witness's scope kind and R6
        placement on top of this act."""
        if "DECISION" not in node["title"]:
            return None
        typed = re.match(r"\s*(CERTIFIED|EXIT|ABANDON|BOUND\s+REACHED|RE-?CHARTER|SIZING)\b",
                         str(self.gate(node).get("decision") or ""), re.I)
        if typed:
            return "certified" if typed.group(1).upper() == "CERTIFIED" else "exit"
        match = DECISION_ACT_HEAD.match(node["title"])
        if not match:
            return None
        field = node["title"][match.end():].split(" · ", 1)[0]
        if EXIT_ACT_FORMS.match(field):
            return "exit"
        if CERT_ACT_FORMS.search(field) and "→" not in field \
                and not re.search(r"\bnot\s+certified\b", field, re.I):
            return "certified"
        return None

    def authoring(self, node):
        """Spec-class authoring lineage is never execution activity. Typed facts
        decide first: a decision whose dispatch names SPEC_AUTHOR, or whose
        ruling `on` — the gate's string key or the True key an unquoted `on:`
        decodes to — or the canonical title locator `on [ap:…]` names a
        specification-class artifact anywhere in its value, the whole value
        scanned for handles, not only its leading one (`on: UnitSpec U60
        [ap:7RTAGW] rev 1 LOCKED by …`; C4-3 of [ap:4KJOJA], WorkOrder
        [ap:LWFDUA] WO-3). Where no typed fact speaks, the recipes' canonical
        spec-lineage title forms decide: LOCK (a tail cut + LOCK cites its
        LOCK), a master REVISE, and `REVISE ‹spec-class artifact›`. The gate's
        `target` is deliberately not a route here: it is the decision's
        contract citation, and a decision that names the spec it builds against
        stays activity (the maintained authoring-lineage control) — in a
        unit's authoring phase placement decides instead (rows: rulings before
        the Implementation dock are authoring by placement), so the authoring
        phase's `target` needs no route of its own. An incidental `spec`,
        `LOCK` or `authoring` in an implementation decision whose typed facts
        say otherwise never retypes it. [ap:VL689Q] §3, [ap:IABDLR] §5, Chain 3
        WO-3 item 1 of [ap:RBM605]."""
        if "DECISION" not in node["title"]:
            return False
        dispatch = self.dispatch(node)  # the pointer-tolerant classifier read (see _Tree.dispatch)
        if dispatch.get("role") == "SPEC_AUTHOR":
            return True
        gate = self.gate(node)
        for value in (self.gate_on(gate), self.title_edge(node)):
            if self._names_spec_artifact(value):
                return True
        title = node["title"]
        return bool(re.search(r"\bLOCK\b", title)
                    or re.search(r"\bmaster\s+REVISE\b", title, re.I)
                    or re.search(r"\bREVISE\b[^·]*\b(?:SkyView|UnitSpec|WaveSpec|MasterSpec|Instrument)\b", title))

    def _names_spec_artifact(self, value):
        """Whether a typed ruling edge names a spec-class artifact anywhere in
        its value: the whole string is scanned for handles, each resolved, and
        any hit on a spec-class title counts (C4-3/WO-3: the real U60 ruling's
        `on: UnitSpec U60 [ap:7RTAGW] rev 1 LOCKED by …` names the spec after a
        title word, where the leading-handle read resolved nothing). An
        unresolvable handle simply does not name one."""
        if isinstance(value, dict):
            value = value.get("ap")
        if not isinstance(value, str):
            return False
        for match in HANDLE.finditer(value):
            try:
                if SPEC_ARTIFACT_TITLE.match(self.resolve(match.group())["title"]):
                    return True
            except BookkeepingError:
                continue
        return False

    def below(self, node, ancestor):
        seen = set()
        current = node["id"]
        while current:
            if current == ancestor["id"]:
                return True
            _require(current not in seen, "The history tree has an ancestor cycle.", code="history_unreadable")
            seen.add(current)
            current = self.vparent.get(current)
        return False

    def path(self, scope):
        node, path, seen = self.resolve(scope), [], set()
        while node:
            _require(node["id"] not in seen, "The history scope path has a cycle.", code="history_unreadable")
            seen.add(node["id"])
            if self.is_scope(node):
                path.append(node)
            if node["id"] == self.root["id"]:
                return list(reversed(path))
            node = self.index.rows.get(self.vparent.get(node["id"]))
        raise BookkeepingError("The assignment scope is outside this program.", code="history_unreadable")

    def unit_scope(self, node):
        """The node's own unit-level scope: itself when its title names a unit,
        else the nearest ancestor that does; None when no ancestor does. The
        owed barrier's enclosing reach stops there — a chain's owed FINAL holds
        its own unit (the next whole-unit or closure audit at the unit, the
        next chain), never a wave or the program root (Chain 3 R3 of
        [ap:QYUU9B]; the §5 classifier calls no program-scope row advanced
        past a chain's owed FINAL, and the planned check stays no stricter)."""
        current = node
        while current is not None:
            if self.is_unit(current):
                return current
            current = self.index.rows.get(self.vparent.get(current["id"]))
        return None

    def administrative(self, node):
        cached = self._administrative_cache.get(node["id"])
        if cached is None:
            cached = self._administrative_read(node)
            self._administrative_cache[node["id"]] = cached  # only a successful read
        return cached

    def _administrative_read(self, node):
        if str(self.gate(node).get("artifact", "")).lower() in ("result", "consolidation", "decision", "verdict"):
            return False  # An administrative type never launders an execution record.
        for key in ("conductor_report", "program_seal", "conductor_log", "conductor_run", "conductor_return"):
            value = _record(node["note"], key)
            if isinstance(value, dict) and value.get("program"):
                try:
                    if self.resolve(value["program"])["id"] == self.root["id"]:
                        return True
                except BookkeepingError:
                    pass
        return False

    def spec_audit(self, node):
        """A dock reviewing a spec-class artifact belongs to the spec's authoring
        lineage and is never execution activity. The canonical spec-audit title
        words (`📁 Spec audit`, `· spec audit`) and a SPEC_AUDITOR dispatch role
        decide as U1-ROWS1 pinned them — even when the target names a build
        commit (Desk-139 DR-20261204-133). Otherwise the dispatch decides: a
        target that resolves to a spec-class artifact at a revision or without
        a version is authoring lineage; an implementation target, or a
        spec-class target at a build commit (7–40 hexadecimal characters — it
        reviewed the code built at that commit, not the spec's text), is an
        activity row of its unit (U1-ROWS1; Chain 3 WO-3 item 4 of [ap:RBM605]).
        The descriptive title words (`spec`, a spec-class artifact's name)
        decide only when the dispatch names no target."""
        name = node["title"]
        if SPEC_AUDIT_PHRASE.search(name):
            return True
        dispatch = self.dispatch(node)  # the pointer-tolerant classifier read (see _Tree.dispatch)
        if dispatch.get("role") == "SPEC_AUDITOR":
            return True
        target = dispatch.get("target")
        if target is not None:
            at_commit = isinstance(target, dict) and re.fullmatch(
                r"[0-9a-f]{7,40}", str(target.get("version") or ""), re.I)
            target = target.get("ap") if isinstance(target, dict) else target
            if isinstance(target, str):
                match = HANDLE.match(target)
                if match:
                    try:
                        other = self.resolve(match.group())
                    except BookkeepingError:
                        return False  # An unresolvable target is simply not that route.
                    if SPEC_ARTIFACT_TITLE.match(other["title"]):
                        return not at_commit  # A rev or versionless spec target is authoring lineage.
            return False  # The dispatch named a target: it decides, not the descriptive title.
        return bool(re.search(r"\bspec\b", name, re.I)
                    or re.search(r"\b(?:UnitSpec|WaveSpec|MasterSpec|Instrument|SkyView)\b", name, re.I))

    def rows(self, scope):
        cached = self._rows_cache.get(scope["id"])
        if cached is None:
            cached = self._rows_walk(scope)
            self._rows_cache[scope["id"]] = cached  # only a successful walk enters the memo
        return list(cached)  # a copy; the memo list itself is never handed out

    def _rows_walk(self, scope):
        out = []
        def visit(parent):
            children = self.children[parent["id"]]
            # C4-3 (WorkOrder [ap:LWFDUA] WO-3; [ap:4KJOJA]): a unit's authoring
            # phase ends at its Implementation dock — rulings placed at unit
            # level before the dock are authoring lineage (placement is the
            # structural fact), never activity rows their accounts must cover
            # (U60's series-author seating and test-author correction, U25's
            # contract readings, the one engine's U04 spec revisions). Only
            # when the dock exists: a legacy unit whose chains sit at unit
            # level has no Implementation boundary and keeps today's reading.
            # The lifted set is authoring_phase_rulings' — the same list
            # validate_consolidation excuses by name.
            lifted = {r["id"] for r in self.authoring_phase_rulings(parent)}
            for pos, node in enumerate(children):
                name = node["title"]
                if re.search(r"📁\s*Authoring history", name):
                    continue  # Nothing beneath the authoring history is a row. [ap:VL689Q] §8
                # A 📁 dock is an audit when its lead words — its title before the
                # first ` · ` — name an audit: the word `audit` with any qualifier
                # before it, hyphenated or several words (`Audit 3`, `Focused
                # audit`, `Fidelity audit`, `General audit`, `Build audit`,
                # `Lump-B audit`, `Whole unit audit`), or a Consensus dock, with a
                # word boundary after `audit` so `Auditor notes` is not an audit.
                # Every audit of implementation-side work is an activity row of
                # its scope, so the test is written for the family of audit
                # titles, not one more title (U1-ROWS2, Desk-143 DR-20261204-142;
                # Chain 3 WO-3 item 4). A spec-class audit still drops out through
                # spec_audit below, and audit_row is the same test every other
                # consumer reads (WO-2 item 2).
                audit_shape = self.audit_row(node)
                if audit_shape and self.spec_audit(node):
                    continue  # A spec-class audit dock is authoring lineage, never activity.
                if re.search(r"📁\s*(?:Implementation|Series\b|Working history)", name):
                    visit(node)
                elif re.search(r"📁\s*Working notes|🧾\s*Running account", name) or self.administrative(node):
                    continue
                elif self.is_scope(node) or audit_shape \
                        or self.title_head(node)[1] in ("RESULT", "CONSOLIDATION"):
                    # A RESULT or CONSOLIDATION row by its anchored canonical head, so
                    # a DECISION titled with "RESULT" takes the DECISION branch below
                    # instead (C4-1, WO-2), and an in-flight socket stays a row: it is
                    # dispatched work its scope's checks must see. Collection stays
                    # with the ⚖️ head family — a typed record decides a row's kind
                    # and status, never whether a node is a record row at all (a
                    # report dock or a quick-job socket with a stale Result record
                    # is no ⚖️ row; the real corpus's closed programs must keep
                    # reading exactly as their consolidators wrote them).
                    out.append(node)
                elif "⚖️" in name and "DECISION" in name:
                    # A decision's class is its own typed facts (authoring above),
                    # never an incidental title word (Chain 3 WO-3 item 1); in a
                    # unit's authoring phase placement decides (C4-3, refined by
                    # WO-r2-1 of [ap:DR2ULZ]): a ruling placed at unit level
                    # before the Implementation dock is never an activity row —
                    # no typed `on` or `target` and no title keeps one (the
                    # 39b34e24 contract-citation exception removed: it kept a
                    # real spec revision of the one engine's U04, [ap:B31ZYM],
                    # as a row no Toolkit-faithful account may omit), so no
                    # account's span is ever required to cover a pre-dock
                    # ruling; an account that names one in covers.rows is not
                    # refused for naming it (validate_consolidation's
                    # authoring-phase exemption).
                    if node["id"] in lifted:
                        continue
                    if not self.authoring(node):
                        out.append(node)
        # A placed moved root is reached through its virtual parent; an unplaced root
        # stays physically under its Dock, which no walk ever visits.
        visit(scope)
        return out

    def authoring_phase_rulings(self, scope):
        """The ⚖️ DECISIONs a unit's authoring-phase placement lifts (rows, C4-3
        refined by WO-r2-1 of [ap:DR2ULZ]): the unit's children placed before
        its Implementation dock whose class is not authoring() — the rulings no
        account's span must cover, whatever their typed `on` or `target` names
        and whatever their title says. validate_consolidation's covers check
        excuses exactly these rows by id: an accepted account that names one in
        `covers.rows` (FEJ9TL's accounts naming the build-opening
        [ap:NAC4AJ]) is not refused for naming it. Empty for a non-unit scope
        and for a unit with no Implementation boundary (a legacy unit keeps
        today's reading)."""
        if not self.is_unit(scope):
            return []
        children = self.children[scope["id"]]
        impl_pos = next((i for i, child in enumerate(children)
                         if re.search(r"📁\s*Implementation", child["title"])), None)
        if impl_pos is None:
            return []
        return [child for child in children[:impl_pos]
                if self.title_head(child)[1] == "DECISION" and not self.authoring(child)]

    def consolidation(self, node):
        """A node's consolidation record, decided by its own typed payload first
        (Chain 3 WO-3 items 2–3): a record whose typed artifact says Decision,
        Result or Verdict is never a consolidation however its title reads; a
        typed artifact of Consolidation, or a FINAL/PREFIX kind, is one in
        whatever form its writer left it (typed_record's tolerant read); the
        canonical CONSOLIDATION title head — anchored, never a search anywhere
        in the title — decides only where no typed record speaks, and a socket
        whose note is still only its dispatch (the `dispatch:` block `oc.sh
        step` writes, with `kind` and `covers` inside it) is a pending
        consolidation of the kind its own dispatch names (WO-5, A3): the
        barrier applies from the moment the socket exists, and a dispatch is
        never read as an accepted account. The kind itself does not depend on
        where it is written (WO-r2-3 of [ap:DR2ULZ]): the typed record names
        it first, else the `dispatch:` block, else the socket's canonical
        title (`⚖️ DISPATCHED · CONSOLIDATION · ‹kind› · covers …`) — so a
        light (prose) or `consolidation_request`-form socket reads exactly as
        the typed form: a PREFIX is pending from the socket's creation, a
        FINAL keeps its chain's owed barrier."""
        record = self.typed_record(node)
        artifact = str(record.get("artifact", "")).upper()
        if artifact in ("DECISION", "RESULT", "VERDICT"):
            return None  # A decision is never a consolidation by its title.
        if artifact == "CONSOLIDATION" or record.get("kind") in ("FINAL", "PREFIX"):
            return record
        if self.title_head(node)[1] != "CONSOLIDATION":
            return None
        dispatch = self.dispatch(node)
        if dispatch.get("kind") in ("FINAL", "PREFIX"):
            return dispatch  # The socket is only its dispatch so far; it names kind and covers.
        match = CONSOLIDATION_KIND_TITLE.match(node["title"])
        if match:
            record = dict(record)
            record.setdefault("kind", match.group(1))  # the canonical socket title names the kind
        return record

    def accepted(self, node):
        gate = self.consolidation(node)
        return bool(gate and str(gate.get("status", "")).lower() == "accepted")

    def dispatch(self, node):
        """The classifier's own optional dispatch read: a fenced block whose column-0
        `dispatch:` key lines all carry inline quoted scalars is a pointer at the dispatch
        preserved elsewhere in the note (a consolidation's account-metadata block), never a
        dispatch record, and is not parsed here; every other candidate keeps the strict
        read's outcomes, including its malformed and one-record-only failures. Memoized
        per node id: only a successful read enters the memo, so a malformed block keeps
        raising on every call; a dict is returned as a copy, and a non-mapping parse is
        handed back unchanged, never coerced into a mapping."""
        cached = self._dispatch_cache.get(node["id"])
        if cached is not None:
            return dict(cached) if isinstance(cached, dict) else cached
        value = _record(node["note"], "dispatch", skip_quoted_scalar=True) or {}
        self._dispatch_cache[node["id"]] = value
        return dict(value) if isinstance(value, dict) else value

    def record_role(self, node, dispatch=None):
        """A record's own typed role, in the forms real records use (Chain 3 O1
        of [ap:7F81NT]): the dispatch block's `role`, else the note's column-0
        `session_role:` header — the prose prompt's own role line, a typed fact
        that reads ahead of title words. None when no typed role speaks."""
        role = (dispatch if dispatch is not None else self.dispatch(node)).get("role")
        if role:
            return str(role)
        match = SESSION_ROLE_HEADER.search(node["note"])
        return match[1] if match else None

    def implementation_side(self, node):
        """A DECISION whose own consequence is implementation-side for its
        scope ([ap:VL689Q] §3) is an activity row, never a consolidation's
        review lineage, however its ruling `on` chains (Chain 3 R2 of
        [ap:QYUU9B]): a certification or exit decision — by the act predicate
        (exit_decision), a typed CERTIFIED/EXIT ruling, or the
        activity-preserving title family (EXIT_ROW_TITLE: a calibration that
        routes to a later certification, a ruling on a cancelled exit — the
        census's shapes; this classifies activity, never closure) — whose
        typed target is absent or names a node that is not a consolidation;
        and a reopen whose typed target names a node that is not a
        consolidation (a leading-edge reopen of a certification names the
        scope; a reopen of an account targets only a consolidation, [ap:IABDLR]
        §6, so it stays lineage)."""
        if "DECISION" not in node["title"]:
            return False
        gate = self.gate(node)
        decision = str(gate.get("decision") or "")
        if self.exit_decision(node) or re.match(r"\s*(?:CERTIFIED|EXIT)\b", decision, re.I) \
                or EXIT_ROW_TITLE.search(node["title"]):
            target = gate.get("target")
            other = self.resolve_edge(target) if target is not None else None
            return other is None or not self.consolidation(other)
        if re.search(r"\breopen\b", node["title"], re.I) or re.match(r"\s*REOPEN\b", decision, re.I):
            target = gate.get("target")
            other = self.resolve_edge(target) if target is not None else None
            return other is not None and not self.consolidation(other)
        return False

    def fidelity_verdict(self, node, consolidation):
        """Whether a verdict record is one of a consolidation's own fidelity
        verdicts ([ap:IABDLR] §1(a)): a verdict whose own typed target names
        the consolidation, or which sits inside an audit dock whose dispatch
        target names it — so the DECISION whose `on` names it (the
        adjudication) reads as the FINAL's review lineage, not as activity
        beside it (Chain 3 R1 of [ap:QYUU9B]). The verdict's own row class is
        unchanged: it is never a consolidation and never a row here."""
        gate = self.gate(node)
        artifact = str(gate.get("artifact", "")).upper()
        if artifact and artifact != "VERDICT":
            return False
        if not artifact and "verdict" not in gate:
            return False
        for edge in self.gate_edges(gate):
            other = self.resolve_edge(edge)
            if other is not None and other["id"] == consolidation["id"]:
                return True
        parent = self.index.rows.get(self.vparent.get(node["id"]))
        if parent is not None and self.audit_row(parent):
            other = self.resolve_edge(self.dispatch(parent).get("target"))
            return other is not None and other["id"] == consolidation["id"]
        return False

    def lineage(self, node, consolidation, seen=()):
        if seen:  # recursion beneath a top-level read always walks uncached
            return self._lineage_walk(node, consolidation, seen)
        key = (node["id"], consolidation["id"])
        cached = self._lineage_cache.get(key)
        if cached is None:
            cached = self._lineage_walk(node, consolidation, seen)
            self._lineage_cache[key] = cached  # only a successful read enters the memo
        return cached

    def _lineage_walk(self, node, consolidation, seen=()):
        gate = self.gate(node)
        dispatch = self.dispatch(node)
        review = bool(self.record_role(node, dispatch) in ("CONSOLIDATION_AUDITOR", "VERDICT_REVIEWER") or
                      re.search(r"DECISION|Fidelity\s+audit", node["title"], re.I))
        if not review or node["id"] in seen:
            return False
        # A decision whose own consequence is implementation-side for its
        # scope — a certification or exit, or a reopen targeting a
        # non-consolidation (implementation_side, Chain 3 R2 of [ap:QYUU9B])
        # — is an activity row, never review lineage, whatever its ruling
        # edges name.
        if self.implementation_side(node):
            return False
        # A dispatch target is account lineage only for a decision whose whole
        # named consequence is the account itself. When the decision's ruling
        # edges already name a consequence outside this consolidation's review
        # lineage — implementation work beside the account revision it also
        # dispatched — that work stays activity, and the auxiliary witnesses
        # (the dispatch target and the canonical title locator `on [ap:…]`)
        # cannot launder it into this exemption. The ruling edges are read
        # tolerantly (gate_edges): the gate's `on` under the string key or the
        # True key an unquoted `on:` decodes to, and its `target`. Three kinds
        # of edge never count as outside: a consolidation; one of this
        # consolidation's own fidelity verdicts — §1(a) names the DECISION
        # whose `on` is the FINAL or one of those verdicts as review lineage,
        # and the verdict is read through its own typed target or its audit
        # dock's dispatch target (fidelity_verdict, Chain 3 R1); and an
        # implementation-side decision, whose citation is an authority, not a
        # consequence (implementation_side, Chain 3 R2 — the account revision
        # whose `on` names the re-certification stays lineage). The review
        # shape itself is read ahead of title words: a record whose typed role
        # (its dispatch block's role, or a prose prompt's `session_role:`
        # header) names a fidelity auditor is review-shaped however its title
        # reads (record_role, Chain 3 O1 of [ap:7F81NT]).
        ruling = []
        for edge in self.gate_edges(gate):
            other = self.resolve_edge(edge)
            if other is not None:
                ruling.append(other)
        mixed = any(not self.consolidation(other) and
                    not self.fidelity_verdict(other, consolidation) and
                    not self.implementation_side(other) and
                    not self.lineage(other, consolidation, (*seen, node["id"]))
                    for other in ruling)
        targets = list(self.gate_edges(gate))
        if not mixed:
            locator = self.title_edge(node)
            if locator:
                targets.append(locator)
            targets.append(dispatch.get("target"))
            if self.audit_row(node):
                # An audit dock's verdict children name the dock's own target
                # in their typed gate records ([ap:VL689Q] §3: the
                # CONSOLIDATION_AUDITOR's verdict beneath its dock) — the prose
                # prompt's form of the dispatch target a fenced dispatch block
                # names (Chain 3 O1 of [ap:7F81NT]).
                targets.extend(self.gate(child).get("target")
                               for child in self.children[node["id"]])
        for target in targets:
            other = self.resolve_edge(target)
            if other is None:
                continue
            if other["id"] == consolidation["id"]:
                return True
            # A consolidation is never another consolidation's review lineage, so
            # this recursion through one is always fruitless; skipping it also
            # keeps the walk out of dispatch reads of consolidations whose
            # preserved dispatch is a bare block. The verdict chains recurse as
            # before (a fidelity verdict's dispatch target names the FINAL).
            if not self.consolidation(other) and self.lineage(other, consolidation, (*seen, node["id"])):
                return True
        return False

    # @beacon[
    #   id=conductor-bookkeeping@record_row,
    #   slice_labels=opc-basic,opc-program-core,opc-cards-reports,
    #   kind=ast,
    #   comment=Classify the authored return once for the RowsStore projection with the existing kind/status tuple; typed artifacts lead canonical title heads and DISPATCHED PARTIAL and DRAFT stay open without changing W4-D state ownership.,
    # ]
    def record_row(self, node):
        """A row's kind and status, in one read (C4-1 of [ap:4KJOJA]; WorkOrder
        [ap:LWFDUA] WO-2 and WO-5). Returns (kind, status): kind is one of the
        recipes' record kinds — RESULT, DECISION, CONSOLIDATION, GO, AMEND,
        NO-GO, REVISE, UPHOLD, AGREE, DISAGREE — or None when the title is no
        canonical record head; status is None when the record is landed, or
        DISPATCHED, PARTIAL, DRAFT while its socket is in flight. The typed
        record decides first: a typed Result is a RESULT whatever its title
        carries, PARTIAL or otherwise in flight while its own status says so; a
        typed Decision or verdict record is never a RESULT or a consolidation
        socket by its title. Where no typed record speaks, the anchored title
        head (ROW_TITLE_HEAD) decides. result, row_in_flight, consolidation,
        rows and the pending-PREFIX loop all read this predicate. The step's
        RowsStore projection uses this same tuple to commit returned-row facts;
        no second title classifier or W4-D state replacement is introduced."""
        record = self.typed_record(node)
        artifact = str(record.get("artifact", "")).upper()
        status = str(record.get("status", "")).upper()
        typed_open = status if status in ROW_OPEN_STATUSES else None
        title_status, title_kind = self.title_head(node)
        if artifact == "RESULT":
            return "RESULT", typed_open
        if artifact == "CONSOLIDATION" or record.get("kind") in ("FINAL", "PREFIX"):
            return "CONSOLIDATION", typed_open
        if artifact == "DECISION":
            return "DECISION", None
        if artifact == "VERDICT":
            if title_kind in ("RESULT", "CONSOLIDATION"):
                return None, None  # A verdict record is neither, whatever its title says.
            return title_kind, None
        return title_kind, title_status

    def title_head(self, node):
        """The canonical ⚖️ title head, anchored at the title's start: after its
        leading decoration and its own AP-ID, the ⚖️ mark, an optional
        DISPATCHED/PARTIAL/DRAFT prefix, and one kind word. (status, kind);
        (None, None) when the title is no canonical record head — a kind or
        status word anywhere later in a title is never read (C4-1)."""
        match = ROW_TITLE_HEAD.match(node["title"])
        return (match.group(1), match.group(2)) if match else (None, None)

    def row_in_flight(self, node):
        """A RESULT row still only dispatched or partial — a socket in flight
        (RESULT [ap:XJNC7N] names the canonical `⚖️ DISPATCHED · RESULT · …`
        and interrupted `⚖️ PARTIAL · RESULT · …` forms). Dispatched work:
        never a completed RESULT row, never a leaf, and never a row a covers
        span can skip; it still counts for the owed and advanced-past checks
        (WO-2)."""
        kind, status = self.record_row(node)
        return kind == "RESULT" and status is not None

    def result(self, node):
        """A completed RESULT: a landed Result — its typed record says Result
        and is not PARTIAL or otherwise in flight, or, with no typed record,
        its title is an anchored `⚖️ RESULT · …` head with no status prefix.
        A DECISION is never a RESULT, whatever words its title carries; an
        in-flight socket is dispatched work, not a landed row (WO-2, F3)."""
        kind, status = self.record_row(node)
        return kind == "RESULT" and status is None

    def leaf(self, node):
        details = node.get("report_details") or any(not re.search(r"PARTIAL|DISPATCHED|Working history", c["title"])
                                                   for c in self.children[node["id"]])
        value = {"ap": self.ref(node), "how": "subtree" if details else "note"}
        gate = self.gate(node)
        if gate.get("rev") is not None:
            value["version"] = f"rev {gate['rev']}"
        return value


def _clock_seconds(value):
    """A node clock (created_at / modified_at) as epoch seconds, or None: the
    snapshots carry strings, the fixtures carry numbers, and a missing or
    unreadable clock never witnesses anything (C4-4's leading-edge window)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _revision_number(value):
    """A cited revision as a number, in the spellings Conductors write:
    `rev N`, a bare integer or digit string, `FINAL rev N`, `PREFIX rev N`,
    `running PREFIX rev N`. None when the value carries no number (Chain 3
    WO-1 item 2)."""
    if value is None or isinstance(value, bool):
        return None
    match = re.search(r"\brev\.?\s*(\d+)\b", str(value), re.I)
    if match:
        return int(match[1])
    text = str(value).strip()
    return int(text) if text.isdigit() else None


def _canonical_running_policy(policy):
    """The decoded policy as its history readers read it: an unquoted running_prefix
    on/off really decodes to True/False, and both spellings carry the same canonical
    meaning. Absent keys, checkpoint stamps and every other field are untouched."""
    value = (policy or {}).get("running_prefix")
    if value is True or value is False:
        return {**policy, "running_prefix": "on" if value else "off"}
    return policy or {}


class _History:
    """The §4 walk and §5 classifier; authored independence only changes delivery. The leading
    edge refuses; sealed history is read, and what fails in an absorbed account's own validation
    is reported as history_note. Once a scope is frozen — its node, or an ancestor through the
    virtual placement model (archived records included: the archive cut moves only frozen
    pages), carries #frozen, read from the inventory's own name parse of the same snapshot —
    it is read, never judged again ([ap:9I6ZUZ]; [ap:4KJOJA] §3): every finding raised while
    judging inside it is a history_note, at any scope kind — a SELECT's read-level findings
    included, labelled by the account's own scope's frozen state (reads() raises the frame to
    self.frozen or self.is_frozen(scope), restored before it returns), so the frozen scope's
    accepted SELECT FINAL that scope()'s child loop or validate_consolidation's SELECT branch
    reads again from an open parent frame is a note there too, never judged twice (WorkOrder
    [ap:PXZX3O] item 1; [ap:GWJB6N]/F1) — and its owed handoff that execution
    has already advanced past lifts the owed barrier, its note naming the scope for the Ledger
    (U17 [ap:PWI0GY]; DR-20261205-111); with nothing dispatched past it, the barrier stands.
    What stays judged: the leading edge of every open scope exactly as before, a parent's
    "covers a child without its accepted FINAL" in the parent's frame, and the absorption chain
    itself (coverage()), whose findings refuse at open scopes for every account, wherever the
    account sits in its scope's order ([ap:7HAQOY] item 1), and are Ledger notes inside a frozen
    scope like every finding there. An open scope's owed handoff is advanced past only by a
    dispatch that reads its FINAL (past_owed; DR-20261206-081, [ap:Q0E8CY]): a later sibling
    scope with rows, unless it is a unit already open at the exit witness (open_beside), or a
    whole-scope or closure audit created after the witness — never a leg."""
    def __init__(self, tree, assignment, policy):
        self.t, self.assignment, self.policy = tree, assignment, _canonical_running_policy(policy)
        self.diagnostics, self.frontiers, self.barriers = [], [], []
        self.cover_cache, self.scope_cache, self.visiting = {}, {}, set()
        self.sealed = False  # True while checking an account behind its scope's leading edge
        self.frozen = False  # True while judging inside a #frozen scope: read, never judged
        self.frozen_cache = {}      # node id -> is the node or a virtual ancestor #frozen
        self.double_finals = set()  # scopes whose duplicate-FINALs finding was reported once
        self._exit_witness_cache = {}  # (node id, scope id) -> exit_witness verdict

    def invalid(self, scope, message, code=None):
        if code is None:
            # The caller has not said: the account's own sealed state and the frozen
            # frame decide whether its finding is a stop or a Ledger note. A finding
            # raised while judging inside a frozen scope — its accounts, spans, exit
            # witness, competing consolidations, unresolvable handles — is a note at
            # any scope kind ([ap:9I6ZUZ]; [ap:4KJOJA] §3); the absorption chain's
            # integrity never is (it passes an explicit code).
            code = "history_note" if (self.sealed or self.frozen) else "history_invalid"
        self.diagnostics.append({"code": code, "scope": self.t.ref(scope), "message": message})

    def is_frozen(self, node):
        """Whether this page is finished: the node itself, or any ancestor through the
        virtual placement model (a moved root's recorded original parent chain, so a
        record under an earlier-record Dock still reads its true ancestors — the cut
        moves only frozen pages), carries the #frozen tag. Tags come from the
        inventory's own name parse of the same snapshot (inventory_row's trailing-tag
        read, its record tags as fallback): no kinds store, no new read, Workflowy
        alone. [ap:9I6ZUZ]; [ap:4KJOJA] §3."""
        if node["id"] in self.frozen_cache:
            return self.frozen_cache[node["id"]]
        seen, frozen = set(), False
        current = node
        while current is not None and current["id"] not in seen:
            seen.add(current["id"])
            if "frozen" in {str(tag).lstrip("#") for tag in current.get("tags") or ()}:
                frozen = True
                break
            parent = self.t.vparent.get(current["id"])
            current = self.t.index.rows.get(parent) if parent else None
        self.frozen_cache[node["id"]] = frozen
        return frozen

    def coverage(self, node, scope, stack=()):
        # The absorption chain is what the leading edge's transitive coverage is built
        # from, so its integrity findings are stops (history_invalid) for every account
        # at an open scope, wherever the account sits in its scope's order ([ap:7HAQOY]
        # item 1) — the sealed flag is deliberately not read here, so a memoized
        # finding's label never depends on whichever account's validate_consolidation
        # ran when the coverage was first computed. The frozen frame is read,
        # deliberately (Dan's M4, [ap:9I6ZUZ]; [ap:4KJOJA] §3; DR-20261205-111): inside
        # a #frozen scope every finding is a Ledger note, coverage's included — its
        # label still depends only on the frame of the scope the account belongs to,
        # which is the frame that computes it.
        label = "history_note" if self.frozen else "history_invalid"
        if node["id"] in self.cover_cache:
            return self.cover_cache[node["id"]]
        if node["id"] in stack:
            self.invalid(scope, "A consolidation absorption cycle exists.", code=label)
            return set()
        gate = self.t.consolidation(node) or {}
        covers = gate.get("covers") or {}
        covered = set()
        try:
            if self.t.resolve(covers.get("scope"))["id"] != scope["id"]:
                self.invalid(scope, "The consolidation covers a different scope.", code=label)
            for handle in covers.get("rows", []):
                covered.add(self.t.resolve(handle)["id"])
            for handle in covers.get("absorbs", []):
                prior = self.t.resolve(handle)
                prior_gate = self.t.consolidation(prior) or {}
                if not self.t.accepted(prior) or prior_gate.get("kind") != "PREFIX":
                    self.invalid(scope, "An absorption does not name an accepted PREFIX.", code=label)
                if self.t.resolve((prior_gate.get("covers") or {}).get("scope"))["id"] != scope["id"]:
                    self.invalid(scope, "An absorbed PREFIX belongs to another scope.", code=label)
                covered.add(prior["id"])
                covered |= self.coverage(prior, scope, (*stack, node["id"]))
        except BookkeepingError as error:
            self.invalid(scope, str(error), code=label)
        self.cover_cache[node["id"]] = covered
        return covered

    def exit_witness(self, node, scope, rows=None):
        """The scope's exit forms, the one shared predicate (C4-2 of
        [ap:4KJOJA]; WorkOrder [ap:LWFDUA] WO-4, exits by kind refined by
        WO-r2-2 of [ap:DR2ULZ]; [ap:IABDLR] §5, §6): a chain: its focused GO
        (decoded verdict record or the canonical GO/focused title in either
        order, with the record's real target inside the chain when it names
        one; an audit-shaped dock is also the witness of its GO verdict
        children, Chain 3 WO-2 item 1) or an R6-placed exit DECISION; a unit:
        a certification act; a wave: its certification; the program root:
        never — no title, act, typed ruling or GO makes the root owed, and an
        exit act at a unit, a wave or the root is an ordinary row there. For
        an exit DECISION its own act (exit_decision) decides, plus R6
        placement ([ap:6CKACG]): it is the scope's last execution row before
        its handoff, so an in-place re-charter followed by more work is not
        an exit (FEJ9TL's [ap:7F81NT]). `rows` is the scope's row list when
        the caller has it (scope's own walk); the verdict is memoized per
        node and scope."""
        key = (node["id"], scope["id"])
        if key not in self._exit_witness_cache:
            self._exit_witness_cache[key] = self._exit_witness(node, scope, rows)
        return self._exit_witness_cache[key]

    def _exit_witness(self, node, scope, rows):
        name, gate = node["title"], self.t.gate(node)
        act = self.t.exit_decision(node)
        if act is not None:
            # Exits by scope kind (WO-r2-2 of [ap:DR2ULZ]; [ap:IABDLR] §5, §6):
            # a chain exits on its focused GO or on an R6-placed exit DECISION;
            # a unit only on a certification act; a wave only on its
            # certification; the program root never — no title, act, typed
            # ruling or GO makes the root owed (the Desk's sizing rulings
            # included). An exit act at a unit, a wave or the root is an
            # ordinary row there. The SELECT restriction and the FINAL-evidence
            # check read the same predicate; the root's FINAL keeps its own
            # acceptance beside it (_root_final_witness).
            kind = self._scope_kind(scope)
            if act == "exit":
                return kind == "chain" and self._placed_as_exit(node, scope, rows)
            return kind in ("unit", "wave")  # a certification act
        if gate.get("verdict") != "GO" and not re.search(r"\bGO\b.*\bfocused\b|\bfocused\b.*\bGO\b", name, re.I):
            if self.t.audit_row(node):
                return any(self.exit_witness(child, scope) for child in self.t.children[node["id"]])
            return False
        if self._scope_kind(scope) != "chain":
            return False
        target = gate.get("target")
        target = target.get("ap") if isinstance(target, dict) else target
        match = re.search(r"\[ap:[A-Za-z0-9]+\]", str(target)) if target else None
        if not match:
            return True  # no node-target in the record; the caller's ancestry checks decide
        try:
            return self.t.below(self.t.resolve(match.group()), scope)
        except BookkeepingError:
            return False

    def _scope_kind(self, scope):
        """The scope's kind for the exit forms ([ap:IABDLR] §5): chain, unit (a
        legacy `Session S…` included), wave (a `📁 Waypoint` included), the
        program root, or None where the recipes name no exit."""
        if scope["id"] == self.t.root["id"]:
            return "root"
        match = re.match(r"^[^A-Za-z]*(Chain|Unit|Wave|Session|Waypoint)\b", scope["title"])
        if not match:
            return None
        return {"Chain": "chain", "Unit": "unit", "Session": "unit",
                "Wave": "wave", "Waypoint": "wave"}[match.group(1)]

    def _placed_as_exit(self, node, scope, rows):
        """R6 placement ([ap:6CKACG]; refined by WO-r2-3 of [ap:DR2ULZ], its
        reach corrected by WO-r3-1 of [ap:OX46TF]): the exit DECISION is the
        scope's last execution row before its handoff — after it may follow
        only its scope's FINAL in any status (the dispatched socket, the
        DRAFT, a PARTIAL or the accepted account, identified by
        consolidation()'s kinds, so a light socket counts exactly as the
        typed form), that FINAL's own review lineage, or the review lineage
        (as lineage() reads it: an acceptance, adjudication, tail-cut or
        reopen DECISION, a fidelity audit dock) of a consolidation placed
        before the exit — in practice a running PREFIX commissioned before
        the exit and accepted after it (CONSOLIDATION [ap:VL689Q] §3a: a
        pending running PREFIX holds back its scope's FINAL, so its
        acceptance DECISION lands after the exit ruling). A PREFIX placed
        after the exit never closes a scope ([ap:IABDLR] §1): the scope
        continues; nor does any execution row — an in-place re-charter
        followed by more work is not an exit (probe v3 of [ap:5NEYEF])."""
        if rows is None:
            rows = self.t.rows(scope)
        if node not in rows:
            return False  # not a row of this scope: never its last execution row
        index = rows.index(node)
        after = rows[index + 1:]
        finals = [n for n in after if (self.t.consolidation(n) or {}).get("kind") == "FINAL"]
        earlier = [c for c in rows[:index] if self.t.consolidation(c)]
        return all(n in finals
                   or any(self.t.lineage(n, f) for f in finals)
                   or any(self.t.lineage(n, c) for c in earlier)
                   for n in after)

    def _root_final_witness(self, node, scope, rows):
        """The program root's FINAL-evidence acceptance, kept from before the
        exits became kind-bound (WO-r2-2 of [ap:DR2ULZ]: the FINAL-evidence
        check keeps accepting at the root what it accepted at 803b1c40; the
        maintained root-FINAL fixtures cite a unit CERTIFIED DECISION): a
        certification anywhere below the root, or an exit DECISION at the
        root's end — placed as 803b1c40 placed it, only consolidations and
        their lineage after it (the open scope's stricter FINAL-centred reach
        of _placed_as_exit is a chain's reading, never the root's evidence)
        — or an audit dock
        whose child witnesses so. Never a GO (a GO witnesses chains only),
        and never a barrier: no row makes the root owed (exit_witness answers
        False for every root row)."""
        act = self.t.exit_decision(node)
        if act == "certified":
            return True
        if act == "exit":
            if rows is None:
                rows = self.t.rows(scope)
            if node not in rows:
                return False
            consolidations = [n for n in rows if self.t.consolidation(n)]
            return all(self.t.consolidation(n) or any(self.t.lineage(n, c) for c in consolidations)
                       for n in rows[rows.index(node) + 1:])
        gate = self.t.gate(node)
        if gate.get("verdict") != "GO" \
                and not re.search(r"\bGO\b.*\bfocused\b|\bfocused\b.*\bGO\b", node["title"], re.I) \
                and self.t.audit_row(node):
            return any(self._root_final_witness(child, scope, rows)
                       for child in self.t.children[node["id"]])
        return False

    def exit_clock(self, scope):
        """When the scope reached its exit (DR-20261206-081, [ap:Q0E8CY]): the
        earliest creation clock among its exit witnesses — an audit dock that
        witnesses through its GO verdict reads the verdict's own clock, never the
        dock's earlier one. None when no witness carries a usable clock: a missing
        or unreadable clock never witnesses anything."""
        def clock(node):
            if self.t.audit_row(node):
                inner = [clock(child) for child in self.t.children[node["id"]] if self.exit_witness(child, scope)]
                inner = [c for c in inner if c is not None]
                if inner:
                    return min(inner)
            return _clock_seconds(node.get("created_at"))
        clocks = [clock(n) for n in self.t.rows(scope) if self.exit_witness(n, scope)]
        clocks = [c for c in clocks if c is not None]
        return min(clocks) if clocks else None

    def open_beside(self, sibling, scope):
        """Whether a later sibling unit was already open when `scope` reached its
        exit (DR-20261206-081, [ap:Q0E8CY]): it holds a dispatched activity row — a
        RESULT, landed or in flight, an audit, a consolidation, or one inside one of
        its chains — created before exit_clock(scope). Its legs, its integration
        and its own audits then go on beside the owed handoff, reading the last
        accepted frontier. A unit with no such row at the witness stays held, a
        chain or a wave is never open beside, and an unreadable clock opens
        nothing: the reader never judges independence."""
        at = self.exit_clock(scope)
        if at is None or self._scope_kind(sibling) != "unit":
            return False

        def opened(container):
            for row in self.t.rows(container):
                if self.t.is_scope(row):
                    if opened(row):
                        return True
                elif self.t.result(row) or self.t.row_in_flight(row) or self.t.audit_row(row) \
                        or self.t.consolidation(row):
                    created = _clock_seconds(row.get("created_at"))
                    if created is not None and created < at:
                        return True
            return False
        return opened(sibling)

    def past_owed(self, node, scope):
        """Whether a later row at an open scope's parent was dispatched past the
        scope's owed handoff ([ap:IABDLR] §5; DR-20261206-081, [ap:Q0E8CY]): only a
        dispatch that reads the closing scope's FINAL. A later sibling scope with
        rows is past it (the next chain, a later wave, a dependent unit's first
        dispatch) unless it is a unit already open at the exit witness
        (open_beside). An audit dock is past it when it is a whole-scope or closure
        audit created after the witness (a missing clock on either side keeps it
        past): its own typed role first, else its canonical title, names no focused
        or fidelity audit — those review one leg or one account. A RESULT, landed
        or in flight, is a leg and never past it by itself."""
        if self.t.is_scope(node):
            return bool(self.t.rows(node)) and not self.open_beside(node, scope)
        if not self.t.audit_row(node):
            return False
        at, created = self.exit_clock(scope), _clock_seconds(node.get("created_at"))
        if at is not None and created is not None and created < at:
            return False
        role = self.t.record_role(node)
        if role:
            return role not in ("FOCUSED_AUDITOR", "CONSOLIDATION_AUDITOR")
        lead, *fields = [field.strip() for field in node["title"].split(" · ")]
        return not (re.search(r"\b(?:Focused|Fidelity)\s+audit\b", lead, re.I)
                    or any(field.lower() in ("focused", "fidelity") for field in fields))

    def final(self, scope):
        finals = [n for n in self.t.rows(scope) if self.t.accepted(n) and
                  (self.t.consolidation(n) or {}).get("kind") == "FINAL"]
        if len(finals) > 1 and scope["id"] not in self.double_finals:
            # The finding belongs to the scope's own frame — scope() reports it when it
            # walks the scope; a later read of the same scope from a sealed or frozen
            # parent frame must not add a second, note-labelled line beside it
            # (SHA-L1, [ap:SM7WLR]).
            self.double_finals.add(scope["id"])
            self.invalid(scope, "Two accepted FINALs exist in one scope.")
        return finals[-1] if finals else None

    def reads(self, node, scope, stack=()):
        # A SELECT's read-level findings are judged in the account's own frame: the
        # frozen flag rises to the account's own scope's frozen state —
        # self.frozen or self.is_frozen(scope) — and is restored before the return.
        # The two re-read sites (scope()'s child loop, validate_consolidation's SELECT
        # branch) pass the child scope as `scope`; every other caller passes the scope
        # whose frame is already running, so this changes nothing for them. A frozen
        # scope's accepted SELECT FINAL judged again from an open parent therefore
        # reports its findings as history_note exactly as its own frame did, never a
        # second refusal over finished, frozen history (WorkOrder [ap:PXZX3O] item 1;
        # [ap:GWJB6N]/F1; [ap:9I6ZUZ]). An unfrozen scope's account keeps today's
        # label: history_invalid at an open scope, the sealed rule ([ap:7HAQOY])
        # untouched.
        keep, self.frozen = self.frozen, self.frozen or self.is_frozen(scope)
        try:
            gate = self.t.consolidation(node) or {}
            if gate.get("form") != "SELECT":
                return [self.t.leaf(node)]
            if node["id"] in stack:
                self.invalid(scope, "A SELECT names a SELECT or has a cycle.")
                return []
            reads = gate.get("reads") or []
            if len(reads) > 2 or not reads:
                self.invalid(scope, "A SELECT must transmit all of at most two leaves.")
            out = []
            for item in reads:
                ref = {"ap": item, "how": "note"} if isinstance(item, str) else copy.deepcopy(item)
                try:
                    leaf = self.t.resolve(ref.get("ap"))
                    other = self.t.consolidation(leaf)
                    if not (self.t.result(leaf) or self.t.accepted(leaf)) or other and other.get("form") == "SELECT":
                        self.invalid(scope, "A SELECT names a non-leaf or another SELECT.")
                    if self.t.leaf(leaf)["how"] == "subtree" and ref.get("how", "note") != "subtree":
                        self.invalid(scope, "A SELECT loses a leaf's report-detail subtree.")
                    out.append(ref)
                except BookkeepingError as error:
                    self.invalid(scope, str(error))
            if gate.get("grandfathered") and gate.get("kind") == "PREFIX":
                for item in gate.get("sources", []):
                    out.append(copy.deepcopy(item) if isinstance(item, dict) else {"ap": item, "how": "note"})
            return out
        finally:
            self.frozen = keep

    def validate_consolidation(self, node, scope, rows):
        gate = self.t.consolidation(node) or {}
        covered = self.coverage(node, scope)
        all_consolidations = [n for n in rows if self.t.consolidation(n)]
        activity = [n for n in rows if not self.t.consolidation(n) and
                    not any(self.t.lineage(n, c) for c in all_consolidations)]
        activity_ids = [n["id"] for n in activity]
        # A socket still in flight is dispatched work, not a landed row: a span can
        # neither skip it nor be read against it (WO-2). It stays in activity for the
        # whole-scope, chronology, closure and accepted-FINAL checks, which judge
        # dispatched work exactly as before.
        landed_ids = [n["id"] for n in activity if not self.t.row_in_flight(n)]
        # C4-4 (WorkOrder [ap:LWFDUA] WO-1): the account is judged by the
        # activity rows that existed when it was accepted. The witness is the
        # clocks: the acceptance flip was the account's last write, and a
        # socket's landing is its own last content write — a landed row whose
        # landing postdates the account's clock became a completed activity row
        # afterwards (a held socket filled in place): it neither invalidates
        # the span nor is a skipped row, and until a later account covers it,
        # it is an uncovered leaf of the current frontier (the frontier loop
        # delivers it). A row completed before the account's clock that the
        # account omitted is still refused; rows or accounts without clocks
        # keep today's reading.
        accepted_at = _clock_seconds(node.get("modified_at"))
        later_filled = set()
        if accepted_at is not None:
            for n in activity:
                if n["id"] in covered or self.t.row_in_flight(n):
                    continue
                landed_at = _clock_seconds(n.get("modified_at"))
                if landed_at is not None and landed_at > accepted_at:
                    later_filled.add(n["id"])
        try:
            direct = [self.t.resolve(h)["id"] for h in gate.get("covers", {}).get("rows", [])]
            positions = [activity_ids.index(identifier) for identifier in direct if identifier in activity_ids]
            if positions != sorted(set(positions)):
                self.invalid(scope, "covers.rows does not preserve activity chronology.")
        except BookkeepingError as error:
            self.invalid(scope, str(error))
        named = [i for i, identifier in enumerate(landed_ids) if identifier in covered]
        if named and not (set(landed_ids[:max(named) + 1]) - later_filled).issubset(covered):
            self.invalid(scope, "The covers span skips an activity row.")
        # WO-r2-1 ([ap:DR2ULZ]): an accepted account may name a lifted
        # authoring-phase ruling in covers.rows (FEJ9TL's accounts naming the
        # build-opening [ap:NAC4AJ]): naming it is not a fault — the ruling is
        # simply not required of the span.
        lifted = {r["id"] for r in self.t.authoring_phase_rulings(scope)}
        if covered - set(activity_ids) - {c["id"] for c in all_consolidations} - lifted:
            self.invalid(scope, "The covers span names a non-activity row or a row outside its scope.")
        for child in activity:
            if child["id"] in covered and self.t.is_scope(child) and not gate.get("grandfathered"):
                self.scope(child)
                if not self.final(child):
                    self.invalid(scope, "The covers span contains a child without its accepted FINAL.")
        if gate.get("kind") == "FINAL":
            if not (set(activity_ids) - later_filled).issubset(covered):
                self.invalid(scope, "A FINAL does not cover the whole scope.")
            evidence = []
            for handle in gate.get("evidence", []):
                try:
                    witness = self.t.resolve(handle)
                except BookkeepingError:
                    pass
                else:
                    if self.t.below(witness, scope):
                        evidence.append(witness)
            witnessed = any(self.exit_witness(e, scope, rows) for e in evidence)
            if not witnessed and self._scope_kind(scope) == "root":
                # The root's own acceptance, kept (WO-r2-2): the root has no
                # exit condition of its own — nothing makes it owed — and its
                # FINAL's evidence names the explicit act that ended the
                # program's work (_root_final_witness).
                witnessed = any(self._root_final_witness(e, scope, rows) for e in evidence)
            if not witnessed:
                self.invalid(scope, "A FINAL has no exit witness for its scope.")
            at = rows.index(node)
            if any(n in activity for n in rows[at + 1:]):
                self.invalid(scope, "An activity row follows the accepted FINAL.")
        if gate.get("form") == "SYNTHESIZE":
            decision = (gate.get("accepted") or {}).get("decision")
            try:
                accepted = self.t.resolve(decision)
            except BookkeepingError:
                accepted = None
            if accepted is None:
                self.invalid(scope, "An accepted SYNTHESIZE has no acceptance DECISION.")
            else:
                if not self.t.lineage(accepted, node):
                    self.invalid(scope, "The acceptance DECISION targets another consolidation.")
                decision_gate = self.t.gate(accepted)
                target = decision_gate.get("target") or {}
                stated = (target.get("version") if isinstance(target, dict) else None) \
                    or decision_gate.get("target_version")
                # The cited revision is a number from the typed spellings
                # Conductors write (`rev N`, a bare integer, `FINAL rev N`,
                # `PREFIX rev N`, `running PREFIX rev N`); a typed value that
                # names another number never falls through to the title. Only
                # when no typed value carries a number does the title's one
                # revision mention speak (Chain 3 WO-1 item 2).
                actual = _revision_number(stated)
                if actual is None:
                    actual = self.t.title_revision(accepted)
                # The DECISION must be an acceptance of this consolidation — a
                # REVISE, adjudication, reopen or tail cut at the same revision
                # is not (Chain 3 WO-1 item 3).
                if not self.t.acceptance_witness(accepted):
                    self.invalid(scope, "The acceptance DECISION is not an acceptance of this consolidation.")
                else:
                    try:
                        matched = actual is not None and int(actual) == int(gate.get("rev"))
                    except (TypeError, ValueError):
                        matched = False
                    if not matched:
                        self.invalid(scope, "The acceptance DECISION cites a different rev.")
        elif gate.get("form") == "SELECT":
            self.reads(node, scope)
            if not gate.get("grandfathered"):
                # An absorbed PREFIX already stands for the rows it covers
                # (coverage() is transitive): they are behind the leading edge, and
                # its own leaves replace them in the normalized leaf set. Only rows
                # the PREFIX does not already cover contribute their own leaves
                # after it ([ap:VL689Q] §2; Desk-187 DR-20261205-070).
                absorbed = set()
                for prior in gate.get("covers", {}).get("absorbs", []):
                    resolved = self.t.resolve(prior)
                    absorbed.add(resolved["id"])
                    absorbed |= self.coverage(resolved, scope)
                expected = []
                for row in activity:
                    if row["id"] not in covered or row["id"] in absorbed:
                        continue
                    if self.t.result(row):
                        expected.append(self.t.ref(row))
                    elif self.t.is_scope(row):
                        final = self.final(row)
                        expected += [i["ap"] for i in self.reads(final, row)] if final else []
                for prior in gate.get("covers", {}).get("absorbs", []):
                    expected[0:0] = [i["ap"] for i in self.reads(self.t.resolve(prior), scope)]
                actual = [i.get("ap") if isinstance(i, dict) else i for i in gate.get("reads", [])]
                if actual != expected:
                    self.invalid(scope, "A SELECT omits, chooses or reorders a normalized leaf.")
                if any(self.exit_witness(n, scope, rows) and self.t.exit_decision(n) == "exit"
                       for n in activity if n["id"] in covered):
                    # The shared exit predicate (C4-2, WO-4): a SELECT stands only
                    # on its scope's ordinary exit witness (a chain's focused GO, a
                    # unit's CERTIFIED, a wave's certified) — an exit DECISION
                    # (bound reached · abandon · re-charter · sizing · exit), R6-
                    # placed, forces a SYNTHESIZE so the ruling travels. The old
                    # bare-word `exit` read both missed every other exit form and
                    # refused a GO-closed chain whose covered DECISION says "the
                    # cancelled exit" (F2; [ap:3MBBWY]).
                    self.invalid(scope, "A scope closed by an exit DECISION cannot use SELECT.")

    def scope(self, scope):
        if scope["id"] in self.scope_cache:
            return self.scope_cache[scope["id"]]
        if scope["id"] in self.visiting:
            self.invalid(scope, "A scope/consolidation cycle exists.")
            return []
        self.visiting.add(scope["id"])
        outer = (self.sealed, self.frozen)
        # Once frozen, read ([ap:9I6ZUZ]; [ap:4KJOJA] §3): a scope whose page — or an
        # ancestor's, through the virtual placement model, so archived records count —
        # carries #frozen is judged inside a frozen frame: every finding raised while
        # judging it is a history_note, at any scope kind, and a frozen scope above
        # stays frozen all the way down. Sealed resets here exactly as before; both
        # flags restore on every return path (SHA-L1, [ap:SM7WLR]).
        self.sealed, self.frozen = False, outer[1] or self.is_frozen(scope)
        rows = self.t.rows(scope)
        consolidations = [n for n in rows if self.t.consolidation(n)]
        accepted = [n for n in consolidations if self.t.accepted(n)]
        for c in accepted:
            # An account a later accepted account absorbs is behind the leading edge: sealed, never
            # edited, an error there goes to the Ledger (CONSOLIDATION §3). Its own findings are
            # reported, never a stop; the absorption chain's integrity findings (coverage()) are
            # stops for every account ([ap:7HAQOY] item 1); its span is still checked, and
            # refused, through the absorbing account's transitive coverage.
            self.sealed = any(c["id"] in self.coverage(other, scope) for other in accepted if other is not c)
            self.validate_consolidation(c, scope, rows)
        self.sealed = False
        prefixes = [n for n in accepted if (self.t.consolidation(n) or {}).get("kind") == "PREFIX"]
        # Successive frontiers are identified by transitive absorption, not node position.
        maximal = [n for n in prefixes if not any(n["id"] in self.coverage(other, scope)
                                                for other in prefixes if other != n)]
        if len(maximal) > 1:
            self.invalid(scope, "Accepted PREFIXes compete instead of absorbing their predecessor.")
        prefix = maximal[-1] if maximal else None
        covered = self.coverage(prefix, scope) if prefix else set()
        leaves = self.reads(prefix, scope) if prefix else []
        final = self.final(scope)
        exits = [n for n in rows if self.exit_witness(n, scope)]
        if exits and not final:
            # A frozen scope's owed handoff stays a barrier while nothing has been
            # dispatched past it; once execution has advanced past it, the child loop
            # below lifts it ([ap:4KJOJA] §3 reading 2; DR-20261205-111).
            self.barriers.append(("owed", scope, None, False))
        for c in consolidations:
            if not self.t.accepted(c) and (self.t.consolidation(c) or {}).get("kind") == "PREFIX":
                # The policy's selection arrives canonical (see _canonical_running_policy):
                # the decode's True and the authored string on are the same running meaning.
                running = (self.t.consolidation(c) or {}).get("running_prefix") is True or self.policy.get("running_prefix") == "on"
                self.barriers.append(("pending PREFIX", scope, c, running))
                later = rows[rows.index(c) + 1:]
                # What counts as execution advanced past a pending PREFIX: a landed
                # RESULT row or an in-flight RESULT socket (dispatched work, WO-2), or a
                # child scope — and, for a pending NON-running PREFIX only (Ledger
                # U1-A4-F7), an audit dock or a dispatching DECISION (a DECISION row
                # carrying a dispatch block). A pending running PREFIX holds only its
                # own scope's next PREFIX and FINAL, so a later landed leg under the
                # running policy is not an advance; the checkpoint's own review lineage
                # (its acceptance and account-revision decisions) never counts either.
                illegal = [n for n in later if not self.t.lineage(n, c) and (
                    (not running and (self.t.result(n) or self.t.row_in_flight(n)
                                      or self.t.is_scope(n)
                                      or self.t.audit_row(n)
                                      or self.t.record_row(n)[0] == "DECISION"
                                      and self.t.dispatch(n))) or
                    (running and (self.t.consolidation(n) or {}).get("kind") in ("PREFIX", "FINAL")))]
                if illegal:
                    self.invalid(scope, "Execution advanced past a pending PREFIX.")
        for row in rows:
            if row["id"] in covered or self.t.consolidation(row) or any(self.t.lineage(row, c) for c in consolidations):
                continue
            if self.t.result(row):
                leaves.append(self.t.leaf(row))
            elif self.t.is_scope(row):
                self.scope(row)
                child_final = self.final(row)
                if child_final:
                    leaves += self.reads(child_final, row)
                elif any(self.exit_witness(n, row) for n in self.t.rows(row)):
                    later = rows[rows.index(row) + 1:]
                    if self.is_frozen(row):
                        # Reading 2 ([ap:4KJOJA] §3; DR-20261205-111): a frozen scope's
                        # owed handoff that execution has already moved past — any later
                        # leg, in-flight socket, scope with rows or audit at its parent —
                        # is a Ledger note, judged in the frozen child's frame, and the
                        # child's own owed barrier lifts; its message names the scope
                        # and the missing final account in words a Conductor can copy
                        # into a Ledger row. With nothing after it, the barrier stands.
                        if any(self.t.result(n) or self.t.row_in_flight(n) or
                               self.t.is_scope(n) and self.t.rows(n) or
                               self.t.audit_row(n) for n in later):
                            keep, self.frozen = self.frozen, True
                            self.invalid(scope, f"Frozen scope {self.t.ref(row)} closed without "
                                                "its final account; execution has moved past it: "
                                                "record in the Ledger.")
                            self.frozen = keep
                            self.barriers = [b for b in self.barriers
                                             if not (b[0] == "owed" and b[1]["id"] == row["id"])]
                    elif any(self.past_owed(n, row) for n in later):
                        # An open scope's owed handoff is advanced past only by a
                        # dispatch that reads its FINAL (past_owed; DR-20261206-081,
                        # [ap:Q0E8CY]): a sibling unit already open at the exit
                        # witness, a leg, and a focused or fidelity audit go on beside
                        # it, and its owed barrier stands. Never turned into a note here.
                        self.invalid(scope, f"Execution advanced past the owed handoff of {self.t.ref(row)}.")
                # An open active child is read by placement, never exported as an invented handoff.
        self.frontiers.append({"scope": self.t.ref(scope), "prefix": self.t.ref(prefix) if prefix else None,
                               "covered": [self.t.ref(self.t.index.rows[i]) for i in self.t.index.rows if i in covered],
                               "leaves": copy.deepcopy(leaves)})
        self.scope_cache[scope["id"]] = leaves
        self.visiting.remove(scope["id"])
        # SHA-L1 ([ap:SM7WLR]): both flags restore on every return path, so a parent
        # frame never inherits this scope's sealed or frozen state.
        self.sealed, self.frozen = outer
        return leaves


def _input(value):
    item = {"ap": value, "how": "note"} if isinstance(value, str) else copy.deepcopy(value)
    _mapping(item, "input", {"ap", "how", "version", "rev", "sections", "depth"}, {"ap"})
    _handle(item["ap"], "input.ap", locator=True)
    item.setdefault("how", "note")
    _require(item["how"] in ("note", "subtree", "consult"), "input.how must be note, subtree or consult.")
    return item


# @beacon[
#   id=conductor-bookkeeping@_core_mismatch,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Builds the ordered-core diagnostic detail shared by all three DISPATCH SCHEMA check 4 refusals: the first differing index with both entries' metadata keys, and the required core entries missing from the end.,
# ]
def _core_mismatch(supplied: list, expected: list) -> str:
    """The ordered-core diagnostic that follows a DISPATCH SCHEMA check 4 lead: the
    first index where the supplied inputs and the derived core differ, both entries
    shown by their ap, how, version, rev, sections and depth keys (only those
    present), and the required core entries missing from the end when the supplied
    list is shorter. Metadata only; a note body never appears."""
    def show(item):
        fields = []
        for key in ("ap", "how", "version", "rev", "sections", "depth"):
            if key in item:
                value = item[key]
                text = value if isinstance(value, str) else repr(value)
                fields.append(f"{key}: {text}")
        return "{" + ", ".join(fields) + "}"
    parts = []
    for index in range(min(len(supplied), len(expected))):
        if supplied[index] != expected[index]:
            parts.append(f"first difference at index {index}: "
                         f"expected {show(expected[index])}, supplied {show(supplied[index])}")
            break
    if len(supplied) < len(expected):
        count = len(expected) - len(supplied)
        missing = ", ".join(f"index {position} {show(expected[position])}"
                            for position in range(len(supplied), len(expected)))
        parts.append(f"{count} required core "
                     f"{'entry is' if count == 1 else 'entries are'} missing from the end: {missing}")
    return "; ".join(parts) or "the supplied list and the derived core differ"


# @beacon[
#   id=conductor-bookkeeping@derive_inputs,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Derive the ordered standing scope and accepted history core by exact covers and transitive absorption; the scope chain adds only anchored spec-class artifacts; one predicate reads each row's kind and status — typed record first, then the anchored canonical title head, a DECISION never a RESULT, an in-flight RESULT socket neither a completed row, a leaf nor a row a covers span can skip yet still dispatched work for the owed and advanced-past checks, a CONSOLIDATION socket pending of its kind — named by its typed record, else its dispatch block, else its canonical socket title, never by where the kind sits (a light PREFIX socket is pending, a light FINAL socket keeps its chain's owed barrier); preserve owed pending running-PREFIX blindness and authored independence semantics — an owed handoff bars a planned dispatch at its own scope and unit and at later siblings, the owed barrier's reach alone, except a later sibling unit already open at the exit witness (a dispatched activity row created before the witness's creation clock), whose legs, integration and own audits go on beside it reading the last accepted frontier, while a unit with no rows at the witness, a later chain and a later wave stay held; an open scope's owed handoff is advanced past, history_invalid, only by what reads its FINAL — a later sibling scope with rows other than such an open unit, or a whole-scope or closure audit created after the witness (its typed role first, then its canonical title, naming no focused or fidelity audit), never a leg; a pending PREFIX holds back only its own scope and its children, a pending running PREFIX only its scope's next PREFIX and FINAL, never a child scope or a later sibling; never an earlier sibling chain, a wave or the program root; history_invalid refuses at each scope's leading edge, an absorbed account's own validation findings are history_note while the absorption chain's coverage findings are history_invalid for every account at an open scope; a frozen scope (its node or a virtual ancestor carries #frozen, tags from the inventory's own name parse) is read, never judged — every finding there is a history_note, coverage's included, and its frozen SELECT FINAL read again from an open parent frame (scope()'s child loop, validate_consolidation's SELECT branch) keeps the note label there too, reads() labelling by the account's own scope's frozen state, so finished history is never judged twice, and its owed handoff that any later work at its parent has moved past lifts the owed barrier with a note that names the scope for the Ledger, while nothing after it keeps the barrier; exits are the shared predicate — an exit DECISION's own act (a typed ruling stating the act first, then the anchored DECISION head's exit form), exits by scope kind (a chain's focused GO or R6-placed exit DECISION, a unit only a certification act, a wave only its certification, the program root never — no title, act, ruling or GO makes it owed, while its accepted FINAL's evidence keeps the root's explicit-act acceptance) and R6 placement (after the exit its scope's FINAL in any status, that FINAL's review lineage, or the review lineage of a consolidation placed before the exit — a running PREFIX commissioned before the exit and accepted after the ruling keeps the exit, its acceptance DECISION landing there because a pending running PREFIX holds back the scope's FINAL, while a PREFIX or other consolidation account placed after the exit other than the FINAL still means the scope continues — so an in-place re-charter followed by work is not an exit); a unit's authoring phase is spec lineage — a ruling placed at unit level before the Implementation dock is never a row an account's span must cover, whatever its typed on or target names, and an account that names one is not refused for naming it, while inside the dock a typed on naming a spec-class artifact anywhere in its value is authoring and a target contract citation stays activity; an accepted account is judged by the activity rows that existed when it was accepted — a landed row whose clock postdates the account's acceptance clock is a later-filled socket, neither a skipped row nor a span fault, until a later account covers it; a moved root without usable recorded placement is the named history_unreadable failure, never a root or creation-time guess.,
# ]
def derive_inputs(tree: dict, assignment: dict, policy: dict) -> dict:
    """Return the tree-derived core and the existing four-state history classification.
    The scope chain adds a scope's SkyView and spec-class artifacts by the anchored
    SPEC_ARTIFACT_TITLE rule; a title that merely mentions them is never an input."""
    t = _Tree(tree)
    _mapping(assignment, "assignment")
    if t.unplaced:
        count = len(t.unplaced)
        first = "; ".join(f"{u['ap']} ({u['why']}, earlier-record Dock {str(u['dock'])[:8]})"
                          for u in t.unplaced[:3])
        raise BookkeepingError(
            f"This program's moved history is unreadable: {count} moved row(s) have no usable recorded "
            f"placement: {first}. Attest their original placement from a retained pre-cut inventory "
            "snapshot: bash scripts/oc.sh archive_cut \"<program>\" --attest-dock <dock handle> "
            "--attest-snapshot <snapshot.json> (add --attest-apply to append the event).",
            code="history_unreadable")
    path = t.path(assignment.get("scope", t.ref(t.root)))
    history = _History(t, {**assignment, "scope": t.ref(path[-1])}, policy)
    history.scope(t.root)  # Independence must never conceal an invalid record.
    inputs = [_input(v) for v in policy.get("standing_inputs", [])]
    for scope in reversed(path):
        for child in t.children[scope["id"]]:
            if SPEC_ARTIFACT_TITLE.match(child["title"]):
                item = t.leaf(child)
                match = re.search(r"\brev\s+(\d+)", child["title"])
                if match:
                    item["version"] = f"rev {match[1]}"
                inputs.append(item)
    independence = assignment.get("independence", policy.get("independence"))
    relevant = None
    if independence:
        _mapping(independence, "independence", required=("source", "predecessors", "symbol_note"))
        relevant = {t.resolve(v)["id"] for v in independence["predecessors"]}
    for scope in reversed(path[:-1]):
        for entry in history.scope_cache.get(scope["id"], []):
            if relevant is None or any(t.below(t.resolve(entry["ap"]), t.index.rows[r]) for r in relevant):
                inputs.append(_input(entry))
    if independence:
        inputs.append(_input(independence["symbol_note"]))
    inputs += [_input(v) for v in assignment.get("step_inputs", [])]
    forbidden = assignment.get("reads_forbidden", [])
    forbidden_nodes = []
    for value in forbidden:
        # Only explicit concrete targets are mechanically decidable; prose stays judgment.
        handle = HANDLE.match(value) if isinstance(value, str) else None
        if handle:
            forbidden_nodes.append(t.resolve(handle.group()))
    cleaned, seen = [], set()
    for item in inputs:
        try:
            node = t.resolve(item["ap"])
        except BookkeepingError:
            node = None  # Standing/step inputs can live outside this normalized program tree.
        mixed = False
        if node and t.consolidation(node):
            covers_scope = (t.consolidation(node).get("covers") or {}).get("scope")
            if covers_scope:
                covered = history.coverage(node, t.resolve(covers_scope))
                mixed = any(t.below(t.index.rows[c], f) for c in covered for f in forbidden_nodes)
        if node and (mixed or any(t.below(node, f) or item["how"] == "subtree" and t.below(f, node) for f in forbidden_nodes)):
            continue  # Blindness subtracts a mixed root; it never creates a sanitized substitute.
        identity = node["id"] if node else item["ap"]
        if identity not in seen:
            seen.add(identity)
            cleaned.append(item)
    invalid = any(d["code"] == "history_invalid" for d in history.diagnostics)
    status = "history_invalid" if invalid else "owed" if any(b[0] == "owed" for b in history.barriers) else (
        "pending PREFIX" if history.barriers else "valid")
    permitted = not invalid
    role = assignment.get("role")
    for kind, scope, checkpoint, running in history.barriers:
        # A plain pending PREFIX holds its own scope and its children ([ap:IABDLR]
        # §5). A pending RUNNING PREFIX holds only its own scope's next PREFIX and
        # FINAL (UnitSpec §6.5; Ledger U1-C3-R2-H1): its in_scope is the checkpoint's
        # own scope alone, never a child scope's consolidation and never a later
        # sibling — the child reach belongs to the plain pending PREFIX and to the
        # owed barrier alone.
        in_scope = (path[-1]["id"] == scope["id"]) if running else t.below(path[-1], scope)
        if kind == "owed":
            # §5's owed barrier also reaches a planned dispatch at the owed
            # scope's own unit — the unit's next whole-unit or closure audit,
            # a planned row at the unit — and never above it: not at an
            # earlier sibling chain (never dispatched past the handoff — the
            # classifier's chronology, held by the later-sibling rule below
            # since a625ae39), not at a wave or the program root. The §5
            # classifier calls no program-scope row advanced past a chain's
            # owed FINAL, and the planned check stays no stricter (UnitSpec
            # §6.5; Chain 3 R3 of [ap:QYUU9B]).
            unit = t.unit_scope(scope)
            if unit is not None:
                in_scope = in_scope or path[-1]["id"] == unit["id"]
            # A planned advance past an owed predecessor is blocked, not
            # reclassified as already-invalid history until an actual dispatch
            # exists past it. This later-sibling reach is the OWED barrier's
            # alone: a pending PREFIX holds back only its own scope and its
            # children ([ap:IABDLR] §5), and a pending running PREFIX only its
            # scope's next PREFIX and FINAL (UnitSpec §6.5; Chain 3 O2 of
            # [ap:7F81NT]) — the checkpoint's own scope is already in_scope,
            # and a sibling scope's dispatch is never past it. A later sibling
            # unit already open at the exit witness is not reached either
            # (open_beside; DR-20261206-081, [ap:Q0E8CY]): its legs, its
            # integration and its own audits go on beside the owed handoff,
            # while a unit with no rows at the witness, a later chain and a
            # later wave stay held — the classifier's past_owed, no stricter.
            for ancestor in path[:-1]:
                rows = t.rows(ancestor)
                if scope in rows:
                    active = next((r for r in rows if t.is_scope(r) and t.below(path[-1], r)), None)
                    in_scope |= bool(active and rows.index(scope) < rows.index(active)
                                     and not history.open_beside(active, scope))
        if not in_scope:
            continue
        own_checkpoint = False
        target = assignment.get("target") or {}
        target = target.get("ap") if isinstance(target, dict) else target
        if checkpoint and target:
            try:
                own_checkpoint = t.resolve(target)["id"] == checkpoint["id"]
            except BookkeepingError:
                pass
        lineage = role in ("CONSOLIDATOR", "CONSOLIDATION_AUDITOR") and (
            checkpoint is None or own_checkpoint or assignment.get("kind") not in ("PREFIX", "FINAL"))
        if kind == "owed":
            permitted &= lineage
        elif running:
            permitted &= assignment.get("kind") not in ("PREFIX", "FINAL") or lineage
        else:
            permitted &= lineage
    return {"inputs": cleaned, "frontier": [f for f in history.frontiers if f["prefix"] or f["leaves"]],
            "history_status": status, "diagnostics": history.diagnostics, "permitted": bool(permitted),
            "placement": t.ref(path[-1])}


def _document(note, key):
    """The exact YAML source document and AST containing one owned root key."""
    matches = []
    candidates = [(body, offset) for info, body, offset, _start, _end in _fence_blocks(note)
                  if info in RECORD_INFOS]
    if not candidates:
        candidates = [(note, 0)]
    for body, offset in candidates:
        if not re.search(rf"\b{re.escape(key)}\s*:", body):
            continue
        _yaml(body)
        root = yaml.compose(body)
        if not isinstance(root, yaml.MappingNode):
            continue
        for key_node, value_node in root.value:
            if key_node.value == key:
                matches.append((body, offset, key_node, value_node))
    _require(len(matches) == 1 and isinstance(matches[0][3], yaml.MappingNode),
             f"The {key} source window is missing, ambiguous or not a mapping.", code="state_invalid")
    return matches[0]


def _source_fields(note, key):
    body, offset, _, mapping = _document(note, key)
    return {k.value: {"start": offset + k.start_mark.index, "end": offset + v.end_mark.index,
                      "key": k, "value": v, "body_offset": offset}
            for k, v in mapping.value}


def _unique_source(note, source):
    """An exact W4-D edit witness, not a row or ledger concurrency token."""
    at = note.find(source)
    return bool(source) and at >= 0 and note.find(source, at + len(source)) < 0


def _exact_edit(note, start, end, replacement):
    """Grow unchanged context only until one exact search witness identifies the owned edit."""
    left, right = start, end
    while not _unique_source(note, note[left:right]):
        if left:
            left = note.rfind("\n", 0, max(0, left - 1)) + 1
        elif right < len(note):
            following = note.find("\n", right + 1)
            right = len(note) if following < 0 else following + 1
        else:
            raise BookkeepingError("The owned edit has no unique source witness.", code="state_conflict")
    return {"search": note[left:right], "replace": note[left:start] + replacement + note[end:right]}


def _field_edit(note, key, field, value, *, remove=False, row_socket=None):
    """Edit one owned field or row, indenting wrapped scalar text within its mapping."""
    body, offset, root_key, mapping = _document(note, key)
    if row_socket is not None:
        sequence = next((v for k, v in mapping.value if k.value == "in_flight"), None)
        _require(isinstance(sequence, yaml.SequenceNode), "The assignment list is not a sequence.", code="state_invalid")
        rows = [row for row in sequence.value if isinstance(row, yaml.MappingNode) and
                any(k.value == "socket" and v.value == row_socket for k, v in row.value)]
        _require(len(rows) == 1, "The assignment row is missing or ambiguous.", code="state_conflict")
        mapping = rows[0]
    found = [(k, v) for k, v in mapping.value if k.value == field]
    if found:
        k, v = found[0]
        if remove:
            if mapping.flow_style:
                index = mapping.value.index((k, v))
                start = k.start_mark.index if index == 0 else mapping.value[index - 1][1].end_mark.index
                end = mapping.value[index + 1][0].start_mark.index if index == 0 and len(mapping.value) > 1 else v.end_mark.index
                replacement = ""
            else:
                start = body.rfind("\n", 0, k.start_mark.index) + 1
                end = v.end_mark.index
                if isinstance(v, (yaml.MappingNode, yaml.SequenceNode)) and not v.flow_style:
                    end -= v.end_mark.column
                if end < len(body) and body[end] == "\n":
                    end += 1
                replacement = ""
        else:
            start, end = v.start_mark.index, v.end_mark.index
            dumped = yaml.safe_dump(value, allow_unicode=True, sort_keys=False,
                                    default_flow_style=bool(mapping.flow_style)).removesuffix("...\n").rstrip("\n")
            if isinstance(value, str):
                # A standalone scalar's continuation indent is relative to this owned key.
                dumped = dumped.replace("\n", "\n" + " " * (k.start_mark.column + 2))
            old_block = isinstance(v, (yaml.MappingNode, yaml.SequenceNode)) and not v.flow_style
            if old_block and v.end_mark.column <= k.start_mark.column:
                end -= v.end_mark.column  # The next key's indentation is not part of the old value.
            if not mapping.flow_style and (old_block or isinstance(value, (dict, list)) and value):
                indent = k.start_mark.column + 2
                if isinstance(value, (dict, list)) and value:
                    dumped = "\n" + "\n".join(" " * indent + line for line in dumped.splitlines()) + "\n"
                else:
                    dumped = " " + dumped + "\n"
                start = k.end_mark.index + 1  # Keep the key and colon, replacing its value's whitespace too.
            replacement = dumped
        return _exact_edit(note, offset + start, offset + end, replacement)
    _require(not remove, f"The retired field {field} is absent.", code="state_conflict")
    if mapping.flow_style:
        at = mapping.end_mark.index - 1
        text = yaml.safe_dump({field: value}, allow_unicode=True, sort_keys=False, default_flow_style=True).strip()[1:-1]
        replacement = (", " if mapping.value else "") + text
    else:
        at = mapping.end_mark.index
        indent = (mapping.value[0][0].start_mark.column if mapping.value else root_key.start_mark.column + 2)
        if mapping.value and mapping.end_mark.column < indent:
            at -= mapping.end_mark.column
        text = yaml.safe_dump({field: value}, allow_unicode=True, sort_keys=False)
        replacement = "".join(" " * indent + line + "\n" for line in text.rstrip("\n").splitlines())
        if at and body[at - 1] != "\n":
            replacement = "\n" + replacement
    # An insertion uses surrounding owned bytes as its non-empty exact witness.
    start = max(0, at - 1)
    return _exact_edit(note, offset + start, offset + at, body[start:at] + replacement)


def _apply_edit(note, edit):
    _require(_unique_source(note, edit["search"]), "An exact state edit does not have one source match.", code="state_conflict")
    return note.replace(edit["search"], edit["replace"], 1)


def _state_edits(state, changes, removals=()):
    note, edits = state["note"], []
    for field in [*changes, *removals]:
        if field in changes and state["value"].get(field) == changes[field] and field in state["value"]:
            continue
        edit = _field_edit(note, state["key"], field, changes.get(field), remove=field in removals)
        edit.update(field=field, before_sha256=_digest(note))
        note = _apply_edit(note, edit)
        edit["after_sha256"] = _digest(note)
        edits.append(edit)
    _record(note, state["key"], required=True)
    return edits, note


def _program_is_quick(program, *, room=None) -> bool:
    """Read Room's kind using the caller's bracketed program handle, never a scried row or authored record.

    Room's refusals retain their own code and message. Tests inject ``runtime.room``."""
    opened = None
    if room is None:
        from engine.room import Room
        try:
            opened = Room.open()
        except Exception as error:  # noqa: BLE001 — no authority is a refusal, never a note heuristic
            raise BookkeepingError(f"Room could not be opened to read the program kind: {error}",
                                   code="state_invalid") from error
        room = opened
    try:
        answer = room.program(program)
    except Exception as error:  # noqa: BLE001
        raise BookkeepingError(f"Room could not read the program kind: {error}", code="state_invalid") from error
    finally:
        if opened is not None:
            opened.store.close()
    _require(isinstance(answer, dict), "Room returned an unreadable program kind answer.", code="state_invalid")
    if not answer.get("ok"):
        error = answer.get("error")
        detail = ": ".join(str(error[key]) for key in ("code", "message") if error.get(key) is not None) if (
            isinstance(error, dict)) else str(error or "no error detail was returned")
        raise BookkeepingError(f"Room refused the program kind read for {program}: {detail}", code="state_invalid")
    data = answer.get("data")
    _require(data is None or isinstance(data, dict), "Room returned unreadable program kind data.",
             code="state_invalid")
    kind = data.get("kind") if data else None
    if kind is None:
        raise BookkeepingError("Room has no authoritative program kind.", code="state_invalid")
    _require(kind in ("quick", "full"), f"Room returned an unrecognized program kind: {kind!r}.",
             code="state_invalid")
    return kind == "quick"


# @beacon[
#   id=conductor-bookkeeping@state_adapter,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Select canonical ConductorState or the quick root state through Room's kind for the explicit caller program handle, never the scried row identity; preserve Room's refusals and retain the exact authored note and owned YAML window. The offline harness injects its Room seam; this is assignment bookkeeping rather than a native session inventory.,
# ]
def state_adapter(root, nodes, *, program, room=None):
    """Select the existing state owner by the caller's program handle and retain its exact note/window."""
    from oc_registry import state_record
    is_quick = _program_is_quick(program, room=room)
    if is_quick:
        key, node, kind = "quick_state", root, "quick"
        _record(root["note"], key, required=True)
    else:
        record = state_record(root, nodes)
        _require(not record["error"] and record["node"] is not None,
                 record["error"] or "No canonical ConductorState was found.", code="state_invalid")
        key, node, kind = "conductor_state", record["node"], "full"
        _record(node["note"], key, required=True)
    value = _record(node["note"], key, required=True)
    body, offset, key_node, value_node = _document(node["note"], key)
    start = offset + body.rfind("\n", 0, key_node.start_mark.index) + 1
    end = offset + value_node.end_mark.index
    window = node["note"][start:end]
    return {"kind": kind, "key": key, "handle": node.get("ap_id") or node["id"], "id": node["id"],
            "name": node["name"], "note": node["note"], "value": copy.deepcopy(value),
            "window": window, "window_start": start, "window_end": end,
            "bytes": len((window if is_quick else node["note"]).encode("utf-8")),
            "basis": "quick_state source window UTF-8" if is_quick else "ConductorState note UTF-8"}


# @beacon[
#   id=conductor-bookkeeping@tidy_inventory,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Inventory all live classified lines and exact unclassified legacy fields by content digest; print every entry without inferring retirement or imposing a size cap.,
# ]
def tidy_inventory(state):
    """Inventory every classified entry and exact unclassified legacy field, without pruning."""
    value, items = state["value"], {}
    memory = value.get("memory") or {}
    for cls in CLASSES:
        for identifier, entry in memory.get(cls, {}).items():
            content = yaml.safe_dump(entry, allow_unicode=True, sort_keys=False)
            # Retain the exact original node slice when this entry has a live YAML home.
            _, offset, _, root_map = _document(state["note"], state["key"])
            for key, child in root_map.value:
                if key.value == "memory" and isinstance(child, yaml.MappingNode):
                    for class_key, class_map in child.value:
                        if class_key.value == cls and isinstance(class_map, yaml.MappingNode):
                            for item_key, item_value in class_map.value:
                                if item_key.value == identifier:
                                    content = state["note"][offset + item_key.start_mark.index:offset + item_value.end_mark.index]
            items[f"{cls}:{identifier}"] = {"class": cls, "id": identifier, "content": content,
                                          "source": entry.get("source"), "leaves": entry.get("leaves"),
                                          "sha256": _digest(content)}
    fields = _source_fields(state["note"], state["key"])
    for key in value.keys() - STATE_KEYS:
        # Current script-read legacy fields remain live, even when explicitly selected.
        part = fields.get(key)
        if part is None:
            # The bounded display mirror dropped this key from a > 8 KiB baton; the planner's
            # unabridged value still owns it, so it is inventoried from the value, never lost.
            content = yaml.safe_dump({key: value[key]}, allow_unicode=True, sort_keys=False).strip()
            items[f"legacy:{key}"] = {"class": "legacy", "id": key, "content": content,
                                      "source": state["handle"], "leaves": "Unclassified; the Conductor decides.",
                                      "sha256": _digest(content)}
            continue
        content = state["note"][part["start"]:part["end"]]
        items[f"legacy:{key}"] = {"class": "legacy", "id": key, "content": content,
                                 "source": state["handle"], "leaves": "Unclassified; the Conductor decides.",
                                 "sha256": _digest(content)}
    return {"inventory": {identifier: item["sha256"] for identifier, item in items.items()},
            "items": items, "lines": [
                f"{identifier} · {item['source']} · {item['leaves']}" +
                (f" · unclassified: {item['content']}" if item["class"] == "legacy" else "")
                for identifier, item in items.items()]}


def _same_node(t, a, b):
    """One resolved node, however its handle is spelled: equal spellings, or
    two handles that resolve through the plan's own tree to the same node id.
    A resolution failure is not the same node."""
    if a == b:
        return True
    if t is None or not isinstance(a, str) or not isinstance(b, str):
        return False
    try:
        return t.resolve(a)["id"] == t.resolve(b)["id"]
    except BookkeepingError:
        return False


def _assignment_source(state, socket, fallback, same=None):
    body, offset, _, mapping = _document(state["note"], state["key"])
    for key, value in mapping.value:
        if key.value != "in_flight" or not isinstance(value, yaml.SequenceNode):
            continue
        for row in value.value:
            if not isinstance(row, yaml.MappingNode):
                continue
            if any(k.value == "socket" and (v.value == socket if same is None else same(v.value, socket))
                   for k, v in row.value):
                start = body.rfind("\n", 0, row.start_mark.index) + 1
                end = row.end_mark.index - row.end_mark.column
                if end <= start:
                    end = row.end_mark.index
                return state["note"][offset + start:offset + end]
    return yaml.safe_dump(fallback, allow_unicode=True, sort_keys=False)


# @beacon[
#   id=conductor-bookkeeping@project_state,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Project explicit memory and returned-work dispositions by socket identity; only resolved removes a full-program in_flight row while partial and draft retain it, with prior facts preserved for copy-before-retire and no inferred runtime completion.,
# ]
def project_state(state, change=None, *, returned=(), tidy=None, now=None, tree=None):
    """Plan explicit changes, retaining prior replaced/retired content for copy-before-remove.
    A returned socket matches its state row by resolved node identity, so a UUID, 8-hex or
    AP-ID spelling of the same node updates or removes the same row; unmatched sockets and
    non-node spellings keep today's behaviour, and stored spellings are never rewritten."""
    t = _Tree(tree) if tree else None
    same = lambda a, b: _same_node(t, a, b)
    change = change or {}
    before, after = state["value"], copy.deepcopy(state["value"])
    allowed = QUICK_FIELDS if state["kind"] == "quick" else FULL_FIELDS
    supplied = change.get("set", {})
    _require(not (supplied.keys() - allowed), "state.set names fields outside this state's owned schema.")
    _require("cost_so_far" not in supplied or "cost_so_far" in before, "Only an existing cost_so_far may be changed.")
    after.update(copy.deepcopy(supplied))
    inventory = tidy_inventory(state)
    retired, unreviewed = [], []
    memory = copy.deepcopy(before.get("memory") or {"schema_version": 1, **{c: {} for c in CLASSES}})
    memory.setdefault("schema_version", 1)
    _memory(memory, "live memory")
    additions = copy.deepcopy(memory)
    for cls in CLASSES:
        memory.setdefault(cls, {})
        additions.setdefault(cls, {})
        for identifier, entry in change.get("memory", {}).get(cls, {}).items():
            if identifier in memory[cls] and memory[cls][identifier] != entry:
                retired.append({**inventory["items"][f"{cls}:{identifier}"], "reason": "Explicit memory replacement.",
                                "retirement_source": entry["source"]})
            else:
                additions[cls][identifier] = copy.deepcopy(entry)
            memory[cls][identifier] = copy.deepcopy(entry)
    retirements = [{"class": "threads", "id": c["id"], "source": c["source"], "reason": "The Conductor closed this thread."}
                   for c in change.get("closes", [])] + change.get("retires", [])
    for item in retirements:
        cls, identifier = item["class"], item["id"]
        _require(identifier in memory[cls], f"The retired {cls} id {identifier} is not live.")
        stable = f"{cls}:{identifier}"
        old = inventory["items"].get(stable)
        _require(old is not None, "A new memory entry cannot be both created and retired in the same request.")
        retired.append({**old, "reason": item["reason"], "retirement_source": item["source"]})
        del memory[cls][identifier]
    removals = []
    reviewed = (tidy or {}).get("inventory", {})
    selection = set((tidy or {}).get("keep", [])) | {i["id"] for i in (tidy or {}).get("retire", [])}
    for stable, item in inventory["items"].items():
        if stable not in reviewed or reviewed[stable] != item["sha256"]:
            unreviewed.append(stable)
    for item in (tidy or {}).get("retire", []):
        stable = item["id"]
        old = inventory["items"].get(stable)
        if old is None or reviewed[stable] != old["sha256"]:
            continue  # An old selection never strikes a changed item or a new arrival.
        if old["class"] == "legacy":
            key = old["id"]
            active = sorted((k for k in before if re.fullmatch(r"active_scopes_\d+", k)),
                            key=lambda k: int(k.rsplit("_", 1)[1]))
            _require(not active or key != active[-1], "The highest-suffix live active scope field must remain.")
            removals.append(key)
            after.pop(key, None)
        else:
            memory[old["class"]].pop(old["id"], None)
        retired.append({**old, "reason": item["reason"], "retirement_source": item["source"]})
    if before.get("memory") is not None or change.get("memory") or retirements:
        after["memory"] = memory
    if state["kind"] == "full" and returned:
        rows = copy.deepcopy(before.get("in_flight", []))
        for item in returned:
            matches = [r for r in rows if same(r.get("socket"), item["socket"])]
            _require(len(matches) <= 1, f"The in_flight socket {item['socket']} is ambiguous.")
            if not matches or item["disposition"] == "unchanged":
                continue
            row = matches[0]
            if item["disposition"] == "resolved":
                retired.append({"class": "assignment", "id": item["socket"], "source": state["handle"],
                                "content": _assignment_source(state, item["socket"], row, same),
                                "reason": "The Conductor resolved the assignment.", "retirement_source": item["socket"]})
                rows.remove(row)
            else:
                row["status"] = item["disposition"]
        after["in_flight"] = rows
    after["version"] = int(before.get("version", 0)) + 1
    after["updated"] = now or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    changes = {k: v for k, v in after.items() if k not in before or before[k] != v}
    edits, note_after = _state_edits(state, changes, removals)
    before_start = copy.deepcopy(after)
    if "memory" in after:
        before_start["memory"] = additions
    for item in retired:
        if item["class"] == "legacy":
            before_start[item["id"]] = copy.deepcopy(before[item["id"]])
    if state["kind"] == "full":
        before_start["in_flight"] = copy.deepcopy(before.get("in_flight", []))
        for item in returned:
            if item["disposition"] in ("partial", "draft"):
                for row in before_start["in_flight"]:
                    if same(row.get("socket"), item["socket"]):
                        row["status"] = item["disposition"]
    return {"before": copy.deepcopy(before), "before_start": before_start, "after": after, "edits": edits,
            "note_after": note_after, "retired": retired, "inventory": inventory, "unreviewed_arrivals": unreviewed,
            "selection_complete": set(reviewed) == selection}


async def _await(value):
    return await value if inspect.isawaitable(value) else value


def _clock(runtime):
    clock = getattr(runtime, "now", None)
    return clock() if clock else datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _tenure_row(item: dict) -> dict:
    """One tenure in the shape the registry-shaped readers consume: Room's projection plus report, execution,
    the stored Briefs list and the legacy opencode_session_id an older reader matches an OpenCode base session by."""
    row = dict(item)
    row["report"] = item.get("report_ap")
    briefs = item.get("briefs")
    if not isinstance(briefs, (list, tuple)):
        raw = item.get("briefs_json")
        try:
            briefs = json.loads(raw) if isinstance(raw, str) and raw.strip() else []
        except (TypeError, ValueError):
            briefs = []
    row["briefs"] = [value for value in briefs if isinstance(value, str)] if isinstance(briefs, (list, tuple)) else []
    session = item.get("session")
    row["execution"] = {"backend": item.get("backend"), "id": session,
                        "model": item.get("model"), "variant": item.get("variant")}
    row["opencode_session_id"] = session if str(session or "").lower().startswith("ses_") else None
    return row


def _room_tenures(program: str) -> list[dict]:
    """Every tenure of one program, newest first, drained fail-closed through oc_common.all_tenures."""
    from engine.room import Room
    from oc_common import all_tenures
    room = Room.open()
    try:
        return [_tenure_row(item) for item in all_tenures(room, program, index_only=True)]
    finally:
        room.store.close()


def _runtime_store(runtime):
    """The engine store behind a runtime, opened lazily exactly once."""
    store = getattr(runtime, "store", None)
    if store is None:
        from engine.store import Store
        store = Store.open()
        runtime.store = store
    return store


def _runtime_bookkeeping(runtime):
    bookkeeping = getattr(runtime, "bookkeeping", None)
    if bookkeeping is None:
        from engine.prog.bookkeeping import Bookkeeping
        bookkeeping = Bookkeeping(_runtime_store(runtime))
        runtime.bookkeeping = bookkeeping
    return bookkeeping


def _runtime_room(runtime):
    room = getattr(runtime, "room", None)
    if room is None:
        from engine.room import Room
        room = Room.open()
        runtime.room = room
    return room


def _scry_value(reply, program=None):
    value = _reply(reply)
    error = value.get("error") if isinstance(value, dict) else None
    if value.get("success") is False or error:
        error = error or {}
        code = error.get("code", "inventory_unreadable") if isinstance(error, dict) else "inventory_unreadable"
        message = (error.get("message") or str(error)) if isinstance(error, dict) else str(error)
        raise BookkeepingError(f"The Workflowy node.scry failed for {program or 'the program'} ({code}): {message}", code=code)
    return value


def _scry_rows(value):
    """Flatten one node.scry reply into normalized rows with their exact note and parent."""
    rows = []

    def visit(raw, parent):
        row = dict(raw)
        identifier = row.get("id") or row.get("uuid")
        _require(bool(identifier), "A scried row has no identity.", code="inventory_unreadable")
        row["id"] = row["uuid"] = identifier
        row["ap_id"] = row.get("ap_id") or identifier
        row["parent_id"] = row.get("parent_id") or parent
        row["name"] = row.get("name") or row.get("title") or identifier
        row["title"] = row.get("title") or _ordinary(row["name"])
        if row.get("note") is None:
            row["note"] = ""
        _require(isinstance(row.get("note"), str), f"The scried row {identifier} carries no readable note.",
                 code="inventory_unreadable")
        rows.append(row)
        for child in row.pop("children", None) or []:
            if isinstance(child, dict):
                visit(child, identifier)

    root = value.get("root")
    if isinstance(root, dict):
        visit(root, None)
    else:
        for child in value.get("children") or []:
            if isinstance(child, dict):
                visit(child, None)
    return rows


def _is_history_row(row):
    title = str((row or {}).get("title") or (row or {}).get("name") or "")
    return bool(re.search(r"📁\s*Conductor history", title))


def _row_is_frozen(row):
    """Whether one shallow row is marked ``#frozen`` by its tag list or its own title."""
    tags = (row or {}).get("tags")
    if isinstance(tags, (list, tuple, set)) and any(str(tag).strip().lower() == "#frozen" for tag in tags):
        return True
    text = str((row or {}).get("name") or (row or {}).get("title") or "")
    return "#frozen" in text


def _excluded_identity(row, excluded):
    """Whether one row's UUID or [ap:CORE] appears in the resolved exclusion set."""
    return bool({value for value in ((row or {}).get("id"), (row or {}).get("ap_id"))
                 if isinstance(value, str)} & excluded)


def _under_excluded(row, by_id, excluded, root_id):
    """Whether one row is itself excluded or sits beneath an excluded node (never a program row)."""
    current, seen = row, set()
    while isinstance(current, dict):
        if _excluded_identity(current, excluded):
            return True
        parent = current.get("parent_id")
        if not isinstance(parent, str) or parent in seen or parent == root_id:
            return False
        seen.add(parent)
        current = by_id.get(parent)
    return False


async def _resolve_identity(runtime, handle):
    """One handle's (UUID, [ap:CORE]) pair through node.resolve; either side may be absent."""
    if not isinstance(handle, str) or not handle.strip():
        return None, None
    try:
        reply = _reply(await runtime.wf.call("node", "resolve", {"node_handle": handle}))
    except Exception:
        return None, None
    if reply.get("success") is False or reply.get("error"):
        return None, None
    detail = reply.get("detail") or {}
    uuid = reply.get("uuid") or detail.get("uuid")
    ap = reply.get("ap_id") or detail.get("ap_id")
    if not (isinstance(ap, str) and AP_ID.match(ap)):
        ap = _ap_from_text(reply.get("name")) or _ap_from_text(detail.get("name"))
    return (uuid if isinstance(uuid, str) else None), (ap if isinstance(ap, str) else None)


def _engine_backed(runtime):
    """Whether this runtime carries the engine store whose authority the saga enforces.

    A ``room`` alone is a read seam, not authority: W1-F3's offline fixtures carry a Room (kind and policy) with no
    store, so counting it would force the cutover gate onto every legacy double. The store is the authority."""
    return bool(getattr(runtime, "engine_authority", False)) or any(
        getattr(runtime, name, None) is not None for name in ("store", "bookkeeping"))


def _policy_reader_answer(reader, program):
    """Room.policy's index-only read; a fixture double that predates the keyword keeps its own signature."""
    try:
        return reader(program, index_only=True)
    except TypeError:
        return reader(program)


def _program_has_state(runtime, program):
    """Whether the engine already carries this program's state row (a migrated program, not a bare double)."""
    if not _engine_backed(runtime):
        return False
    try:
        return _runtime_bookkeeping(runtime).get_state(_runtime_store(runtime), program) is not None
    except Exception:
        return False


def _quick_root(note: str) -> tuple[dict, dict] | None:
    """(policy, quick_state) of a quick program root, read from its own policy block.

    W1-F3 retires the external ``oc_common.quick_policy`` reader for every production caller but its three named
    homes, so this shallow read stands in: only ``profile: quick`` counts, exactly as that reader decided."""
    policy = _record(note, "policy")
    if not isinstance(policy, dict) or str(policy.get("profile") or "").strip() != "quick":
        return None
    state = _record(note, "quick_state")
    return policy, (state if isinstance(state, dict) else {})


# @beacon[
#   id=conductor-bookkeeping@_light_context,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=O(1) startup context from SQLite prog_conductor_state plus open items and one shallow root depth=1 read: carry the caller's bracketed program handle for kind reads, resolving UUID-only input through node.resolve's AP-ID field. The planner value is the unabridged baton (never the <=8 KiB display mirror), the state note is the bounded renderer's output, and Room.policy (index-only over the runtime's own store) is the policy authority with a shallow pre-index fallback and a fail-closed migrated program; zero history-Dock children read and no Unit recursion. Bare test doubles keep the legacy inventory seam.,
# ]
async def _light_context(program, runtime):
    """O(1) startup context with the caller's AP-ID, resolved through node identity when given a UUID."""
    wf = runtime.wf
    if not isinstance(program, str) or not AP_ID.fullmatch(program):
        try:
            resolved = _reply(await wf.call("node", "resolve", {"node_handle": program}))
        except Exception as error:  # noqa: BLE001 — identity failure is not a title or note lookup
            raise BookkeepingError(f"Workflowy could not resolve the program {program}: {error}",
                                   code="state_invalid") from error
        error = resolved.get("error")
        if resolved.get("success") is False or error:
            detail = ": ".join(str(error[key]) for key in ("code", "message") if error.get(key) is not None) if (
                isinstance(error, dict)) else str(error or "no error detail was returned")
            raise BookkeepingError(f"Workflowy refused the program identity read for {program}: {detail}",
                                   code="state_invalid")
        ap = resolved.get("ap_id") or (resolved.get("detail") or {}).get("ap_id")
        _require(isinstance(ap, str) and AP_ID.fullmatch(ap),
                 f"The program {program} resolved without a bracketed AP-ID.", code="state_invalid")
        program = ap
    root_name, root_note = await wf.read_note(program)
    if not _engine_backed(runtime):
        inventory = getattr(runtime, "inventory", None)
        tree = await _await(inventory(program)) if callable(inventory) else \
            {"root": program, "nodes": [{"id": program, "ap_id": program, "parent": None,
                                         "name": root_name, "note": root_note}]}
        nodes = list(tree.get("nodes") or [])
        root_id = tree.get("root")
        root_id = root_id.get("id") if isinstance(root_id, dict) else (root_id or program)
        root = next((row for row in nodes if row.get("id") == root_id), None)
        if root is None:
            root = {"id": root_id, "ap_id": root_id, "parent": None, "name": root_name,
                    "title": root_name, "note": root_note}
            nodes = [root, *nodes]
        root = {**root, "name": root_name, "note": root_note}
        children = [row for row in nodes if (row.get("parent_id") or row.get("parent")) == root_id]
        quick = _quick_root(root_note)
        state = state_adapter(root, nodes, program=program, room=getattr(runtime, "room", None))
        policy = quick[0] if quick else _record(root_note, "policy")
        if not policy:
            handle = state["value"].get("stage_configuration")
            if handle:
                _, policy_note = await wf.read_note(handle)
                policy = _record(policy_note, "stage_configuration") or _record(policy_note, "policy")
        if not isinstance(policy, dict):
            policy = {}
        # W4-A: seats_tenures is the one tenure authority; a bare double has no store, so its registry rows are the
        # root's own bounded human-mirror rows, never a retired archive reader.
        interface = _record(root_note, "program_interface") or {}
        sessions = interface.get("sessions") if isinstance(interface.get("sessions"), list) else []
        registry = [row for row in sessions if isinstance(row, dict)]
        return {"program": program, "root": root, "tree": {"root": root_id, "nodes": nodes},
                "state": state, "policy": policy, "interface": interface, "registry": registry,
                "root_children": children}
    shallow = _scry_value(await wf.call("node", "scry", {
        "root_handle": program, "depth": 1, "allow_anchor_dock": True,
        "include_archives": True, "size_limit": 0}), program)
    rows = _scry_rows(shallow)
    _require(bool(rows), "The program root did not resolve.", code="state_invalid")
    root = rows[0]
    root.update(name=root_name, note=root_note)
    root_rows = [{**row, "parent_id": root["id"]} if index == 0 else row for index, row in enumerate(rows)]
    children = [row for row in root_rows if row.get("parent_id") == root["id"]]
    quick = _quick_root(root_note)
    bookkeeping = _runtime_bookkeeping(runtime)
    baton = bookkeeping.get_baton(_runtime_store(runtime), program)
    if baton is not None and not quick:
        from engine.prog.bookkeeping import render_conductor_state
        items = _baton_items(baton)
        rendered, _digest_note = render_conductor_state(baton, items)
        # The planner reads the unabridged SQLite baton; only the display note comes from the bounded renderer.
        value = _baton_state_value(baton)
        body, offset, key_node, value_node = _document(rendered, "conductor_state")
        window_start = offset + body.rfind("\n", 0, key_node.start_mark.index) + 1
        window_end = offset + value_node.end_mark.index
        state = {"kind": "full", "key": "conductor_state",
                 "handle": baton.get("state_handle") or program, "id": baton.get("state_handle") or program,
                 "name": "⚙️ ConductorState", "note": rendered, "value": value,
                 "version": int(baton.get("version") or 1),
                 "history_dock_ap": baton.get("history_dock_ap"),
                 "window": rendered[window_start:window_end], "window_start": window_start, "window_end": window_end,
                 "bytes": len(rendered.encode("utf-8")), "basis": "SQLite prog_conductor_state mirror UTF-8"}
    else:
        state = state_adapter(root, children, program=program, room=getattr(runtime, "room", None))
    # W1-F3 §6.1.4: Room is the one live policy authority. An authoritative answer is used exactly; an unreadable
    # one keeps the shallow quick/StageConfiguration fallback this O(1) startup read needs, and a migrated program
    # with no policy anywhere fails closed rather than running on a guessed policy.
    policy = None
    policy_source = stage_config_handle = None
    room = getattr(runtime, "room", None)
    authoritative_failed = False
    if bool(getattr(runtime, "engine_authority", False)) or room is not None:
        if room is None:
            from engine.room import Room
            room = Room.over(_runtime_store(runtime))
        reader = getattr(room, "policy", None)
        if callable(reader):
            try:
                answer = _policy_reader_answer(reader, program)
            except Exception:
                answer = None
            if isinstance(answer, dict) and answer.get("ok"):
                data = answer.get("data") or {}
                policy = data.get("policy") if isinstance(data, dict) else None
                if not isinstance(policy, dict):
                    raise BookkeepingError("The program policy is not authoritative: Room answered without a policy.",
                                           code="state_invalid")
                policy_source = data.get("policy_source")
                stage_config_handle = data.get("stage_config_handle")
            else:
                authoritative_failed = True
    if not policy:
        policy = quick[0] if quick else _record(root_note, "policy")
    if not policy:
        handle = (state.get("value") or {}).get("stage_configuration")
        if handle:
            _, policy_note = await wf.read_note(handle)
            policy = _record(policy_note, "stage_configuration") or _record(policy_note, "policy")
        elif authoritative_failed and _program_has_state(runtime, program):
            raise BookkeepingError("The program policy is not authoritative and no pre-index policy exists.",
                                   code="state_invalid")
        else:
            _require(False, "The current StageConfiguration is not named.", code="state_invalid")
    _require(isinstance(policy, dict), "The program policy does not parse.", code="state_invalid")
    registry = []
    try:
        store = _runtime_store(runtime)
        rows = store.read(
            "SELECT number, sub_ordinal, session, state, report_ap, version, agent, model, variant, backend, "
            "briefs_json FROM seats_tenures WHERE scope = ? AND role = 'conductor' "
            "ORDER BY number DESC, sub_ordinal DESC", (f"program:{program}",))
        registry = [_tenure_row(dict(row)) for row in rows]
    except Exception:
        registry = []
    if not registry:
        try:
            room = _runtime_room(runtime)
            cursor = None
            for _page in range(20):
                page = room.tenures(f"program:{program}", limit=500, cursor=cursor)
                if not isinstance(page, dict) or not page.get("ok"):
                    break
                registry.extend(_tenure_row(item) for item in (page.get("items") or []))
                cursor = page.get("next_cursor")
                if not page.get("has_more") or not cursor:
                    break
        except Exception:
            registry = []
    if not registry:
        try:
            registry = _room_tenures(program)
        except Exception:
            registry = []
    interface = _record(root_note, "program_interface") or {}
    return {"program": program, "root": root, "tree": {"root": root["id"], "nodes": root_rows},
            "state": state, "policy": policy, "policy_source": policy_source,
            "stage_config_handle": stage_config_handle, "interface": interface, "registry": registry,
            "root_children": children}


# @beacon[
#   id=conductor-bookkeeping@_context,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Route a caller to the O(1) light context, or to the bounded active-scope inventory when it names scope handles; bare test doubles keep the legacy full-inventory read.,
# ]
async def _context(program, runtime, *, scope_handles=()):
    """Read current root/state/registry shallowly; a scoped caller gets only its active subtree."""
    if not _engine_backed(runtime):
        return await _light_context(program, runtime)
    if scope_handles:
        context = await _light_context(program, runtime)
        tree = await _await(runtime.scope_inventory(program, scope_handles=tuple(scope_handles)))
        context["tree"] = {**tree}
        return context
    return await _light_context(program, runtime)


def _cast_rows(cast):
    """Read-time rows of the accepted cast forms, without mutating the supplied policy: the
    canonical list of role rows, a role→row-mapping, or a role→agent-string mapping. Any other
    non-empty shape yields no rows, so the membership check fails closed on it."""
    if isinstance(cast, dict):
        return [row if isinstance(row, dict) else {"role": role, "agent": row} for role, row in cast.items()]
    if isinstance(cast, list):
        return [row for row in cast if isinstance(row, dict)]
    return []


def _dispatch_check(dispatch, policy, *, note=None):
    """Mechanical DISPATCH SCHEMA checks; no prose authority or required-clause judgment.
    The declared cast is read at run time in its canonical list-of-role-rows form or the
    accepted role→row and role→agent mapping forms; membership compares the dispatch's own
    agent against registered row agents only (one agent may legitimately serve several roles)."""
    def check(number, condition, detail):
        _require(condition, f"DISPATCH SCHEMA check {number}: {detail}", code="dispatch_invalid")
    _mapping(dispatch, "dispatch")
    check(1, bool(dispatch.get("agent")) and dispatch["agent"] not in ("general", "explore"), "Name the cast agent.")
    role = dispatch.get("role")
    check(2, role and ("role_manual" in dispatch or role == "RECON") and
          ("recipe" in dispatch or role in ("RECON", "NAVIGATOR", "COMPARATOR", "PROMPT_AUTHOR",
                                          "TEST_ANALYST", "SPINE_PLANNER", "SUPPORT_PLANNER")),
          "The role manual and recipe must be stated where the role has them.")
    target = dispatch.get("target") or {}
    check(3, target.get("ap") and target.get("version") and dispatch.get("contract") and dispatch.get("placement"),
          "Pin the target and name the contract and output placement.")
    check(4, isinstance(dispatch.get("inputs"), list), "Supply the ordered input core.")
    directory = dispatch.get("working_directory")
    check(5, "working_directory" in dispatch and (role != "IMPLEMENTER" or bool(directory)),
          "Repository work needs its absolute working directory.")
    if directory:
        check(5, isinstance(directory, str) and (directory.startswith("/") or bool(re.match(r"^[A-Za-z]:[\\/]", directory))),
              "The working directory must be absolute.")
        check(7, bool(dispatch.get("baseline_version") or re.fullmatch(r"[0-9a-f]{7,40}", str(target.get("version", "")))),
              "Repository verification needs its repository pin.")
    if "AUDITOR" in str(role) or "REVIEWER" in str(role):
        check(6, all(dispatch.get(k) is not None for k in ("phase", "dial", "context", "blindness")),
              "An audit needs phase, dial, context and blindness.")
    check(8, bool(dispatch.get("authority")), "State the dispatch authority.")
    check(10, bool(dispatch.get("writes")), "Name the permitted write destinations.")
    for entry in dispatch.get("writes", []):
        check(10, isinstance(entry, dict) and entry.get("where") and entry.get("how"),
              "Each write needs where and how.")
    for field in ("tabs", "estates", "worker_clauses", "attachments"):
        for entry in dispatch.get(field, []):
            check(15, isinstance(entry, dict) and entry.get("load") in ("before", "after", "in_prose"),
                  f"Every {field} entry needs its load timing.")
            if field == "tabs":
                check(4, entry.get("alias") and entry.get("mode") in ("modal", "live"), "A tab needs alias and mode.")
    prompt_for = dispatch.get("prompt_for")
    if prompt_for:
        _dispatch_check(prompt_for, policy)
    cast = policy.get("cast")
    if cast:
        check(1, any(row.get("agent") == dispatch["agent"] for row in _cast_rows(cast)),
              "The named agent is not in this program's cast.")
    if note is not None:
        check(15, REMINDER in note, "The dispatch is followed by the unchanged reminder.")


async def _resolve_reference(runtime, handle, tree=None):
    atom = _handle(handle, "reference", locator=True)
    if tree:
        try:
            return _Tree(tree).resolve(atom)
        except BookkeepingError:
            pass
    reply = await runtime.wf.call("node", "resolve", {"node_handle": atom})
    value = json.loads(reply) if isinstance(reply, str) else reply
    _require(isinstance(value, dict) and value.get("success") is not False and not value.get("error"),
             f"The required destination {atom} did not resolve.", code="unresolved_destination")
    return value


async def _recipe_type(runtime, dispatch):
    recipe = dispatch.get("recipe")
    if recipe in (None, "none"):
        return "ordinary"
    name, _ = await runtime.wf.read_note(recipe)
    # This is the existing block's socket identity, not a new recipe or role policy.
    return "dock" if re.search(r"\bBlock\b.*\b(?:AUDIT|CONSENSUS)\b", name, re.I) else "ordinary"


def _home_check(parsed, page_name, jobs, tree):
    if "DECISION" in page_name:
        return
    needs_home = all(j["mode"] == "none" for j in jobs) or any(j.get("blinded") for j in jobs)
    if not needs_home:
        return
    run, t = parsed["run"], _Tree(tree)
    _require(_ordinary(page_name) == f"Conductor return · {run['id']}",
             "§6.1: HOME is the ordinary Conductor return page named for this operation.")
    typed = _record(parsed["header"], "conductor_return", required=True)
    _require(typed.get("schema_version") == 1 and typed.get("operation") == run["id"] and
             t.resolve(typed.get("program"))["id"] == t.root["id"],
             "§6.1: the routine page's conductor_return identity must match its run.")
    _require(bool(run["returned"]), "§6.1: HOME is beside the first returned socket.")
    first, page = t.resolve(run["returned"][0]["socket"]), t.resolve(parsed["page"])
    parent = first["parent_id"]
    for job in jobs:
        if job.get("blinded") and job["mode"] in ("create", "existing"):
            container = t.resolve(job["parent"] if job["mode"] == "create" else job["handle"])
            if container["id"] != t.root["id"] and t.below(first, container):
                parent = container["parent_id"]
                break
    _require(page["parent_id"] == parent, "§6.1: the routine page must be at HOME, outside a blinded reader's container.")


def _blinded(dispatch):
    return bool(dispatch and (dispatch.get("context") == "clean-room" or dispatch.get("blindness") not in (None, "", "none", "None.")
                              or dispatch.get("reads_forbidden")))


def _carry(job, state):
    lines = []
    for cls in CLASSES:
        for identifier in (job.get("carry") or {}).get(cls, []):
            entry = (state.get("memory") or {}).get(cls, {}).get(identifier)
            _require(entry is not None, f"next.carry names a non-live {cls} id: {identifier}.")
            lines.append(" · ".join((identifier, entry["fact"], entry["next"], entry["source"], entry["leaves"])))
    return lines


def _wait_bound(compiled, max_s):
    _require(max_s is None or type(max_s) is int, "--max is an integer number of seconds.")
    return max_s if max_s is not None else 6900 if compiled["owner"] == "relay" else 3000


def _card_preflight(card, *, kind, occasion=None, parts=None):
    from program_cards import replace_parts
    if not card:
        return
    # The real pure owner validates text and the terminal report choice. Its previous
    # Purpose is a placeholder only for validating this projection, never a write.
    parts = parts if parts is not None else {"purpose": {"text": "Existing program purpose.", "rev": 1}}
    kwargs = {k: v for k, v in card.items() if k in ("progress", "result", "owed", "report", "no_report")}
    if "result" in kwargs:
        kwargs["state"] = "halted" if occasion == "halt" else "done"
    try:
        replace_parts(parts, by="Conductor bookkeeping", at=0, warn=lambda text: None, **kwargs)
    except ValueError as error:
        raise BookkeepingError(f"Card preflight: {error}") from error


async def _check_write_destinations(runtime, dispatch, tree):
    """Every concrete handle in writes[].where resolves before effects
    (DISPATCH SCHEMA check 10); literal placements such as `this socket`,
    prose placements and filesystem paths are left as they are."""
    for entry in dispatch.get("writes") or []:
        where = entry.get("where") if isinstance(entry, dict) else None
        if isinstance(where, str) and HANDLE.fullmatch(where):
            try:
                await _resolve_reference(runtime, where, tree)
            except BookkeepingError as error:
                if error.code == "unresolved_destination":
                    raise BookkeepingError(
                        f"DISPATCH SCHEMA check 10: the write destination {where} did not resolve.",
                        code="dispatch_invalid") from error
                raise


async def _check_owed_core(runtime, prompt_for, tree, policy, scope):
    """A prompt_for's owed dispatch passes the same derived-core comparison and
    history classifier as a dispatch placed in its target socket, at its own
    scope when it names one, else the page's scope; a failure names
    DISPATCH SCHEMA check 4."""
    derived = derive_inputs(tree, {**prompt_for, "scope": prompt_for.get("scope") or scope,
                                   "step_inputs": prompt_for.get("step_inputs", [])}, policy)
    _require(derived["history_status"] != "history_invalid" and derived["permitted"],
             f"DISPATCH SCHEMA check 4: {derived['history_status']}: {derived['diagnostics']}",
             code=derived["history_status"])
    supplied = [_input(v) for v in prompt_for["inputs"]]
    _require(supplied[:len(derived["inputs"])] == derived["inputs"],
             "DISPATCH SCHEMA check 4: the prompt_for's inputs do not preserve the derived ordered "
             f"core: {_core_mismatch(supplied, derived['inputs'])}",
             code="dispatch_invalid")
    await _check_write_destinations(runtime, prompt_for, tree)


def _check_start_agent(compiled, dispatch, policy):
    """A seat start of a full-form job starts the dispatch's own agent, and a
    member of the program's cast when the policy declares one (DISPATCH SCHEMA
    check 1, exactly as _dispatch_check applies it to the dispatch agent). A
    start with no --agent — a resume, or a fork from a base — is untouched."""
    if not compiled or compiled["owner"] != "seat":
        return
    agent = compiled["parsed"].get("agent")
    if not agent:
        return
    _require(agent == dispatch.get("agent"),
             "DISPATCH SCHEMA check 1: the start's --agent does not match the job's dispatch agent.",
             code="dispatch_invalid")
    cast = policy.get("cast")
    if cast:
        _require(any(row.get("agent") == agent for row in _cast_rows(cast)),
                 "DISPATCH SCHEMA check 1: the starting agent is not in this program's cast.",
                 code="dispatch_invalid")


QUICK_PROGRAM_HISTORY = ("A quick program's job: no history classification applies (the quick profile keeps "
                         "no formal consolidation, UnitSpec §10.2).")


def _start_history(tree, assignment, policy):
    """The history decision for a start with no full dispatch, in a full program:
    derive_inputs' existing classifier over the plan's tree, refused exactly as the
    full-form branch refuses (DISPATCH SCHEMA check 4, the history status as code)."""
    derived = derive_inputs(tree, assignment, policy)
    _require(derived["history_status"] != "history_invalid" and derived["permitted"],
             f"DISPATCH SCHEMA check 4: {derived['history_status']}: {derived['diagnostics']}",
             code=derived["history_status"])
    return derived


# @beacon[
#   id=conductor-bookkeeping@plan_step,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Plan one authored return against live full or quick state with per-job briefings explicit carry HOME blind-copy projections and adoption of a pre-made existing socket; carry the context's resolved program handle into commands, return-loop reads and the plan while preserving the submitted run. Validate native commands write destinations start agents the prompt_for owed core the required history and the adopted then grammar before effects, each ordered-core refusal naming the first input that differs from the derived core; in a full program every start (created self adopted or relay-resume) is classified for history at the run's scope (a quick job with its own prompt's session_role line as its role) and refused as DISPATCH SCHEMA check 4 exactly as a full-form job while a quick program's job carries derived null with its reason.,
# ]
async def plan_step(page: str, *, runtime, max_s: int | None = None) -> dict:
    """Read-only preflight carrying the resolved caller program into every command and owner; no effects.

    In a full program preflight classifies history for every start it plans: a
    created job, a self-mode page, an adopted pre-made socket or a relay resume.
    derive_inputs runs over the same tree at the run's scope, and a history_invalid
    or not-permitted outcome refuses the step as DISPATCH SCHEMA check 4 with the
    history status as its code, exactly as for a full-form job. A quick-form job is
    classified with the role on its own prompt's column-0 session_role line (the
    submitted page for self, the projected socket for create, the adopted socket's
    note for existing; none when absent), and a next.mode none relay resume with no
    role; a quick prompt's reading set stays in its prose and is never compared with
    the derived core. In a quick program a quick job (created, self or adopted) or a
    relay resume carries derived None and a derived_reason saying no history
    classification applies; no derived value is ever one derive_inputs did not
    compute."""
    name, note = await runtime.wf.read_note(page)
    parsed = parse_return_page(note, page)
    run = parsed["run"]
    context = await _context(run["program"], runtime,
                             scope_handles=(run["scope"], *[item["socket"] for item in run["returned"]]))
    tree, state, policy = context["tree"], context["state"], context["policy"]
    t = _Tree(tree)
    for returned in run["returned"]:
        await _resolve_reference(runtime, returned["socket"], tree)
    await _resolve_reference(runtime, run["scope"], tree)
    change = run.get("state", {})
    for cls in CLASSES:
        for entry in change.get("memory", {}).get(cls, {}).values():
            for field in ("scope", "source"):
                await _resolve_reference(runtime, entry[field], tree)
    for item in [*change.get("closes", []), *change.get("retires", [])]:
        await _resolve_reference(runtime, item["source"], tree)
    state_plan = project_state(state, run.get("state"), returned=run["returned"], tidy=run.get("tidy"), now=_clock(runtime), tree=tree)
    jobs, waits = [], []
    descriptors = run["next"] if isinstance(run["next"], list) else [run["next"]]
    starts = run["start"] if isinstance(run["start"], list) else [run["start"]] if run["start"] else []
    start_by_job = {}
    for start in starts:
        key = start.get("job", "main")
        _require(key not in start_by_job, "A job has only one supplied start.")
        start_by_job[key] = start
    for descriptor in descriptors:
        job = copy.deepcopy(descriptor)
        key = job.setdefault("key", "main")
        briefing = parsed["sections"]["For the next seat"]
        if isinstance(run["next"], list) and job["mode"] not in ("none", "existing"):
            headings = [h for h in _visible_headings(briefing) if h[0] == 3 and h[1].startswith("Job · ")]
            selected = [i for i, h in enumerate(headings) if h[1] == f"Job · {key}"]
            _require(len(selected) == 1, f"For the next seat needs one ### Job · {key} subsection.")
            index = selected[0]
            briefing = briefing[headings[index][3]:headings[index + 1][2] if index + 1 < len(headings) else len(briefing)].strip()
        job["briefing"] = briefing
        dispatch = job.get("dispatch") if job["mode"] == "create" else parsed.get("dispatch")
        blinded = _blinded(dispatch)
        _require(not (job["mode"] == "self" and blinded),
                 "§6.1: a blinded next reader needs create mode from the separate routine page at HOME.")
        if job["mode"] == "none":
            requested = start_by_job.pop(key, None)
            _require(requested is None or requested["command"] == "relay.resume",
                     "next.mode none has no worker start; an existing relay may be resumed without a new socket.")
            if requested:
                compiled = compile_start(requested, {"program": context["program"], "page": page})
                job["compiled_start"] = compiled
                if state["kind"] == "full":
                    job["derived"] = _start_history(tree, {"scope": run["scope"]}, policy)
                else:
                    job.update(derived=None, derived_reason=QUICK_PROGRAM_HISTORY)
                waits.append({"job": key, "kind": "relay", "max_s": _wait_bound(compiled, max_s)})
            jobs.append(job)
            continue
        if job["mode"] == "existing":
            # U2 §6.3: adopt exactly the named pre-made recipe socket. Read its own
            # complete prompt/dispatch and run U1's normal preflight and input
            # derivation against it; never create a second socket, rewrite its note,
            # copy the mixed return page into it or reconstruct its assignment.
            handle = job["handle"]
            await _resolve_reference(runtime, handle, tree)
            _, existing_note = await runtime.wf.read_note(handle)
            existing_dispatch, blinded = None, False
            if job["form"] == "full":
                existing_dispatch = _record(existing_note, "dispatch")
                _require(isinstance(existing_dispatch, dict),
                         "§6.3: the existing socket must already hold its complete dispatch.")
                _dispatch_check(existing_dispatch, policy)
                for ref in (existing_dispatch.get("role_manual"), existing_dispatch.get("recipe")):
                    if ref and ref != "none":
                        await _resolve_reference(runtime, ref, tree)
                derived = derive_inputs(tree, {**existing_dispatch, "scope": run["scope"],
                                               "step_inputs": existing_dispatch.get("step_inputs", [])}, policy)
                _require(derived["history_status"] != "history_invalid" and derived["permitted"],
                         f"DISPATCH SCHEMA check 4: {derived['history_status']}: {derived['diagnostics']}",
                         code=derived["history_status"])
                supplied = [_input(v) for v in existing_dispatch["inputs"]]
                expected = derived["inputs"]
                _require(supplied[:len(expected)] == expected,
                         "DISPATCH SCHEMA check 4: the existing socket's inputs do not preserve the "
                         f"derived ordered core: {_core_mismatch(supplied, expected)}")
                if existing_dispatch.get("prompt_for"):
                    await _check_owed_core(runtime, existing_dispatch["prompt_for"], tree, policy, run["scope"])
                await _check_write_destinations(runtime, existing_dispatch, tree)
                blinded = _blinded(existing_dispatch)
                if blinded:
                    # A blinded existing reader never receives the mixed return page
                    # or its declared forbidden history as an input.
                    forbidden = [page, *(existing_dispatch.get("reads_forbidden") or [])]
                    for value in forbidden:
                        match = HANDLE.match(value) if isinstance(value, str) else None
                        if not match:
                            continue
                        for item in supplied:
                            _require(item["ap"] != match.group(),
                                     "DISPATCH SCHEMA check 6: a blinded existing socket names forbidden history.")
                            try:
                                source, blocked = t.resolve(item["ap"]), t.resolve(match.group())
                            except BookkeepingError:
                                continue
                            _require(not t.below(source, blocked) and not (
                                item["how"] == "subtree" and t.below(blocked, source)),
                                "DISPATCH SCHEMA check 6: a blinded existing socket includes forbidden history.")
            else:
                headings = {h[1] for h in _visible_headings(existing_note)}
                _require({"Task", "Purpose", "Materials", "Known", "Readings", "May change", "Bring back"}.issubset(
                    headings), "§6.3: the existing quick socket must already hold its complete prompt.")
                if state["kind"] == "full":
                    # Classified as a created or self quick job is: the history decision
                    # only, with the adopted socket's own column-0 session_role line as
                    # its role; its prose reading set is never compared with the core.
                    role = SESSION_ROLE_HEADER.search(existing_note)
                    derived = _start_history(tree, {"scope": run["scope"], **({"role": role[1]} if role else {})},
                                             policy)
                else:
                    derived = None
                    job["derived_reason"] = QUICK_PROGRAM_HISTORY
            # The $socket reference is that node; state registration, native start,
            # id recording, receipts and the wait are the same U1 steps.
            compiled = compile_start(start_by_job.pop(key, None),
                                     {"socket": handle, "program": context["program"], "page": page})
            if compiled:
                if compiled["owner"] == "seat":
                    _require(compiled["parsed"].get("socket") == handle,
                             "The supplied start does not target its job's pre-made socket.")
                    if compiled["parsed"].get("program"):
                        _require(compiled["parsed"]["program"] == context["program"] or
                                 t.resolve(compiled["parsed"]["program"])["id"] == t.root["id"],
                                 "The start names another program.")
                    if job["form"] == "full":
                        _check_start_agent(compiled, existing_dispatch, policy)
                waits.append({"job": key, "kind": compiled["owner"], "max_s": _wait_bound(compiled, max_s)})
            job.update(dispatch=existing_dispatch, derived=derived, compiled_start=compiled, blinded=blinded)
            jobs.append(job)
            continue
        carry = _carry(job, state_plan["after"])
        if job["mode"] == "create":
            await _resolve_reference(runtime, job["parent"], tree)
        if job["form"] == "full":
            _dispatch_check(dispatch, policy, note=note if job["mode"] == "self" else None)
            for handle in (dispatch.get("role_manual"), dispatch.get("recipe")):
                if handle and handle != "none":
                    await _resolve_reference(runtime, handle, tree)
            if job["mode"] == "create":
                _require(job["node_type"] == await _recipe_type(runtime, dispatch),
                         "DISPATCH SCHEMA check 3: next.node_type differs from the existing recipe's socket.")
            derived = derive_inputs(tree, {**dispatch, "scope": run["scope"],
                                          "step_inputs": dispatch.get("step_inputs", [])}, policy)
            _require(derived["history_status"] != "history_invalid" and derived["permitted"],
                     f"DISPATCH SCHEMA check 4: {derived['history_status']}: {derived['diagnostics']}",
                     code=derived["history_status"])
            supplied = [_input(v) for v in dispatch["inputs"]]
            expected = derived["inputs"]
            _require(supplied[:len(expected)] == expected,
                     "DISPATCH SCHEMA check 4: the supplied inputs do not preserve the derived "
                     f"ordered core: {_core_mismatch(supplied, expected)}")
            if dispatch.get("prompt_for"):
                await _check_owed_core(runtime, dispatch["prompt_for"], tree, policy, run["scope"])
            await _check_write_destinations(runtime, dispatch, tree)
            if blinded:
                forbidden = [page, *(dispatch.get("reads_forbidden") or [])]
                for value in forbidden:
                    match = HANDLE.match(value) if isinstance(value, str) else None
                    if not match:
                        continue
                    for item in supplied:
                        _require(item["ap"] != match.group(), "DISPATCH SCHEMA check 6: a blinded input names forbidden history.")
                        try:
                            source, blocked = t.resolve(item["ap"]), t.resolve(match.group())
                        except BookkeepingError:
                            continue
                        _require(not t.below(source, blocked) and not (
                            item["how"] == "subtree" and t.below(blocked, source)),
                            "DISPATCH SCHEMA check 6: a blinded input includes forbidden history.")
        else:
            headings = {h[1] for h in _visible_headings(briefing)}
            _require({"Task", "Purpose", "Materials", "Known", "Readings", "May change", "Bring back"}.issubset(headings),
                     "The quick assignment needs its complete Task/Purpose/Materials/Known/Readings/May change/Bring back prompt.")
            if state["kind"] == "full":
                # Only the history decision is applied: a quick prompt carries its
                # reading set in prose, never compared with the derived core. Its role
                # is its own prompt's column-0 session_role line, as record_role reads
                # it: the submitted page for self, the projected socket for create.
                prompt = note if job["mode"] == "self" else project_socket(
                    {"page": page, "tree": tree},
                    {**job, "carry_lines": carry, "dispatch": dispatch, "blinded": blinded})
                role = SESSION_ROLE_HEADER.search(prompt)
                derived = _start_history(tree, {"scope": run["scope"], **({"role": role[1]} if role else {})},
                                         policy)
            else:
                derived = None
                job["derived_reason"] = QUICK_PROGRAM_HISTORY
        socket = page if job["mode"] == "self" else "$created:" + key
        compiled = compile_start(start_by_job.pop(key, None), {"socket": socket, "program": context["program"], "page": page})
        if compiled:
            if compiled["owner"] == "seat":
                _require(compiled["parsed"].get("socket") == socket, "The supplied start does not target its job socket.")
                if compiled["parsed"].get("program"):
                    _require(compiled["parsed"]["program"] == context["program"] or
                             t.resolve(compiled["parsed"]["program"])["id"] == t.root["id"],
                             "The start names another program.")
                if job["form"] == "full":
                    _check_start_agent(compiled, dispatch, policy)
            bound = _wait_bound(compiled, max_s)
            waits.append({"job": key, "kind": compiled["owner"], "max_s": bound})
        job.update(carry_lines=carry, dispatch=dispatch, derived=derived, compiled_start=compiled, blinded=blinded)
        jobs.append(job)
    _require(not start_by_job, "A supplied start names no next job.")
    # U2 §6.3: validate this unit's then grammar only when the adopted path is
    # selected; otherwise U1's opaque mapping round trip stays byte for byte.
    enabled = getattr(runtime, "return_loop_enabled", None)
    if enabled is not None and await _await(enabled(context["program"])):
        import conductor_return_rules
        try:
            conductor_return_rules.parse_then(run.get("then"),
                                              jobs=[{"key": job["key"], "mode": job["mode"]} for job in jobs])
        except conductor_return_rules.ReturnRuleError as error:
            raise BookkeepingError(f"The adopted then grammar is refused: {error}",
                                   code="malformed_input", step="check") from error
    _home_check(parsed, name, jobs, tree)
    for job in jobs:
        if job["mode"] == "create":
            job["projected_note"] = project_socket({"page": page, "tree": tree}, job)
            from oc_records_check import check_note
            errors = [e for block in check_note(job["projected_note"]) for e in block["errors"]]
            _require(not errors, f"The proposed socket has records-check errors: {errors}", code="records_invalid")
    # A no-job return is administrative, not a defective worker dispatch.
    _card_preflight(run.get("card", {}), kind=state["kind"])
    hook = getattr(runtime, "preflight", None)
    if hook:
        await _await(hook(context, parsed, jobs))
    plan = {"kind": "step", "program": context["program"], "page": page, "page_name": name,
            "input": parsed, "context": context, "state": state, "state_plan": state_plan,
            "jobs": jobs, "waits": waits, "max_s": max_s, "then": run.get("then"), "on_return": run.get("on_return"),
            "steps": ["check", "socket", "state before start", "record and human", "start", "card and parse", "wait"]}
    # Include write-ahead rows in the read-only state-projection check. The real
    # created identities replace these placeholders only after capture/readback;
    # an existing-mode job is registered under its adopted pre-made socket.
    sockets = {job["key"]: page if job["mode"] == "self" else job["handle"] if job["mode"] == "existing"
               else "$created:" + job["key"]
               for job in jobs if job["mode"] != "none"}
    for final in (False, True):
        candidate = _assignment_projection(plan, sockets, final=final)
        changes = {key: value for key, value in candidate.items() if value != state["value"].get(key)}
        _state_edits(state, changes, state["value"].keys() - candidate.keys())
    return plan


# @beacon[
#   id=conductor-bookkeeping@plan_handoff,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Plan the facts-only hand-over against live full or quick state and the sole registry with complete tidy inventory exact candidate edits Report human HTML link startup facts and measuring-only state and accepted PREFIX sizes; carry the context's resolved caller program handle into the plan, journal, facts and self-resume preview, never the scried root identity. Continue only the numbered session's own Report page titled and placed per the recipe never a same-numbered dry-run capture; use the existing self-resume dry run without writes or starts and pass it a requested successor model/variant that the preview also records.,
# ]
async def plan_handoff(program: str, request: dict, *, runtime) -> dict:
    """Plan the stop, its journal and successor preview using the resolved caller identity in the context."""
    submitted_text = getattr(request, "submitted_text", None) or yaml.safe_dump(
        {"handoff_request": dict(request)}, sort_keys=False)
    request = parse_handoff_file(submitted_text, program)
    light = await _light_context(program, runtime)
    active = [handle for handle in (light["state"]["value"].get("active_scopes") or ())
              if isinstance(handle, str) and HANDLE.fullmatch(handle)]
    context = await _context(program, runtime, scope_handles=tuple(dict.fromkeys(active))) if active else light
    for handle in request.get("next_reads", []):
        await _resolve_reference(runtime, handle, context["tree"])
    state, now = context["state"], _clock(runtime)
    state_plan = project_state(state, {"set": {"next_step": request["next_step"]}}, tidy=request.get("tidy"), now=now,
                               tree=context["tree"])
    handoff = {
        "reason": request["reason"], "stopped_at": request["stopped_at"],
        "in_flight_note": copy.deepcopy(request.get("waits", [])),
        "pending_halt": copy.deepcopy(state["value"].get("pending_halt")),
        "chat_only_notes": [{"handle": f"$chat_note_{index + 1}",
                             **{key: item[key] for key in ("class", "speaker", "time", "at") if key in item}}
                            for index, item in enumerate(request.get("chat_only_notes", []))],
        "unhandled_returns": copy.deepcopy(request.get("unhandled_returns", [])),
        "next_step": request["next_step"], "next_reads": copy.deepcopy(request.get("next_reads", [])),
        "resume_sentence": f"You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. Resuming from {context['program']}.",
        "successor": None,
    }
    state_plan["after"]["handoff"] = handoff
    state_plan["after"]["log_head"] = "$new_log"
    # Log/tidy and the prepared baton are two acknowledged state updates.
    state_plan["after"]["version"] = int(state["value"].get("version", 0)) + 2
    changes = {k: v for k, v in state_plan["after"].items()
               if k not in state["value"] or state["value"][k] != v}
    removals = set(state["value"]) - state_plan["after"].keys()
    state_plan["edits"], state_plan["note_after"] = _state_edits(state, changes, removals)
    after_state = state_adapter({**context["root"], "note": state_plan["note_after"]},
                                context["tree"]["nodes"], program=context["program"],
                                room=getattr(runtime, "room", None)) if state["kind"] == "quick" else {
        "bytes": len(state_plan["note_after"].encode("utf-8"))}
    card = ({"progress": request["card"]["progress"]} if "progress" in request["card"] else {}) if (
        request["occasion"] == "handoff") else copy.deepcopy(request["card"])
    from program_cards import find_card, parse_note
    card_tree = _Tree(context["tree"])
    card_node = find_card(card_tree.children[card_tree.root["id"]], warn=lambda text: None)
    parts = parse_note(card_node["note"]) if card_node else None
    _card_preflight(card, kind=state["kind"], occasion=request["occasion"], parts=parts)
    plan = {"kind": "handoff", "program": context["program"],
             "input": request, "submitted_text": submitted_text,
             "context": context, "state": state,
             "state_plan": state_plan, "handoff": handoff, "report": copy.deepcopy(request["report"]),
             "sizes": {"state": {"handle": state["handle"], "basis": state["basis"],
                                 "bytes_before_tidy": state["bytes"], "bytes_after_tidy": after_state["bytes"],
                                "after_basis": "projected"}, "open_unit_prefixes": _open_prefix_sizes(context)},
             "card": card,
             "steps": ["export", "log and tidy", "write the baton", "check records", "file the account",
                       "link HTML", "freeze", "seat the successor", "record successor", "card"]}
    return await _complete_handoff_plan(plan, runtime=runtime)


def _open_prefix_sizes(context):
    """Use the existing frontier walk; open units are enumerated through the scope
    classifier (`tree.is_unit`, the anchored kind word — Ledger U1-A4-F9: every
    uncompleted title containing the word Unit read KAGHVA's helper sockets and
    DECISION titles as phantom open units with null bytes); unavailable measurement
    data never gates a stop."""
    if context["state"]["kind"] == "quick":
        return []
    tree = _Tree(context["tree"])
    if tree.unplaced:  # never walk: a walk that misses unplaced rows would claim a chronology
        return [{"unit": tree.ref(unit), "prefix": None, "bytes": None, "basis": "PREFIX note subtree UTF-8",
                 "reason": "The PREFIX measurement is unavailable: moved rows lack recorded placement."}
                for unit in tree.nodes
                if tree.is_unit(unit) and not unit.get("completed")]
    history = _History(tree, {}, context["policy"])
    out = []
    for unit in tree.nodes:
        if not tree.is_unit(unit) or unit.get("completed"):
            continue
        row = {"unit": tree.ref(unit), "prefix": None, "bytes": None, "basis": "PREFIX note subtree UTF-8"}
        try:
            if history.final(unit):
                continue
            history.scope(unit)
            frontier = next((f for f in history.frontiers if f["scope"] == tree.ref(unit)), {})
            if frontier.get("prefix"):
                prefix = tree.resolve(frontier["prefix"])
                row.update(prefix=tree.ref(prefix), bytes=sum(
                    len(node["note"].encode("utf-8")) for node in tree.nodes if tree.below(node, prefix)))
            else:
                row["reason"] = "This open unit has no accepted PREFIX."
        except Exception as error:
            row["reason"] = f"The PREFIX measurement is unavailable: {error}"
        out.append(row)
    return out


def _handoff_rows(state):
    """Copy unresolved full or quick rows; absent and null lists both mean no rows."""
    value = state["value"]
    if state["kind"] == "full":
        rows = copy.deepcopy(value.get("in_flight") or [])
    else:
        rows = copy.deepcopy(value.get("support") or [])
        if value.get("active_socket"):
            sessions = value.get("worker_sessions") or []
            rows.insert(0, {"socket": value["active_socket"], "session_id": sessions[-1] if sessions else None,
                            "status": value.get("state")})
    return [{**row, "socket": row.get("socket"), "session_id": row.get("session_id", row.get("session")),
             "status": row.get("status", row.get("state"))} for row in rows]


# @beacon[
#   id=conductor-bookkeeping@_startup_facts,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Pointer-only handoff facts (program, state handle/version/updated, predecessor, successor number) that point the successor at oc.sh room program --baton; the legacy verbose projection stays for bare test doubles.,
# ]
def _startup_facts(plan, state, *, observation_file, carried_ids=(), registry=None):
    from oc_binding import row_session_id
    rows = registry if registry is not None else plan["context"]["registry"]
    numbers = [int(r.get("number", r.get("n", 0))) for r in rows]
    reservations = [r for r in rows if not row_session_id(r) and r.get("state") == "registered"]
    return {
        "schema_version": 1, "program": plan["program"],
        "state": {"handle": state["handle"], "version": int(state["value"].get("version", 0)),
                  "updated": state["value"].get("updated")},
        "predecessor": {"number": plan["input"]["session_number"],
                        "session_id": (plan.get("session") or {}).get("session") or row_session_id(plan["session"])},
        "successor_number": max(numbers) if reservations else max(numbers, default=0) + 1,
    }


def _startup_facts_legacy(plan, state, *, observation_file, carried_ids=(), registry=None):
    from oc_binding import row_session_id
    from oc_archive_inventory import decode_record
    rows = registry if registry is not None else plan["context"]["registry"]
    numbers = [int(r.get("number", r.get("n", 0))) for r in rows]
    reservations = [r for r in rows if not row_session_id(r) and r.get("state") == "registered"]
    # Reuse the existing lexical handle decoder. Plain YAML can turn an
    # unquoted numeric UUID prefix such as 01234567 into a different integer.
    decoded = decode_record(state["note"], state["key"]) or state["value"]
    scopes = decoded.get("active_scopes", [])
    if not isinstance(scopes, list):
        scopes = [scopes] if scopes is not None else []
    return {
        "schema_version": 1, "program": plan["program"],
        "state": {"handle": state["handle"], "version": int(state["value"].get("version", 0)),
                  "updated": state["value"].get("updated")},
        "predecessor": {"number": plan["input"]["session_number"], "session_id": row_session_id(plan["session"])},
        "successor_number": max(numbers) if reservations else max(numbers, default=0) + 1,
        "unresolved": _handoff_rows(state), "next_step": state["value"].get("next_step") or plan["input"]["next_step"],
        "active_scopes": copy.deepcopy(scopes),
        "return_observations": {"path": str(observation_file), "carried_ids": list(carried_ids)},
        "unreviewed_arrivals": list(plan["state_plan"]["unreviewed_arrivals"]),
    }


def _handoff_report_body(plan, *, sizes, recorded_at, author, human=None, continuation=False):
    request, session = plan["input"], plan["session"]
    from oc_binding import row_session_id
    sid = (session or {}).get("session") or row_session_id(session) or ""
    header = {
        "schema_version": 1, "program": plan["program"], "session_number": request["session_number"],
        "opencode_session_id": sid if sid.startswith("ses_") else None,
        "recorded_at": recorded_at, "author": author,
        "reconstructed": False, "occasion": request["occasion"],
        "observed_state": request["report"]["observed_state"], "conductor_state": plan["state"]["handle"],
    }
    if sid.startswith("cc-"):
        header["execution"] = {"backend": "claude", "id": sid}
    elif sid.startswith("agy-"):
        header["execution"] = {"backend": "antigravity", "id": sid}
    pointer = f"For the human → {human}" if human else "<!-- handoff-human:" + request["id"] + " -->"
    text = (f"## Continuation · {recorded_at}\n\n" if continuation else "") + pointer + "\n\n"
    text += _fenced({"conductor_report_update" if continuation else "conductor_report": header})
    text += "\n" + request["report"]["summary"] + "\n"
    for key, heading in (("deliverables", "Deliverables"), ("evidence", "Evidence"),
                         ("direct_worker_steers", "Direct worker steers"), ("allocator_lines", "Allocator lines")):
        items = request["report"].get(key, [])
        if key in ("direct_worker_steers", "allocator_lines") and not items:
            continue
        text += "\n## " + heading + "\n\n" + (
            "\n".join("- " + (item if isinstance(item, str) else _json(item)) for item in items) if items else "None supplied.") + "\n"
    text += (f"\n## Continuation\n\nLive continuation → {plan['state']['handle']} · "
             "Its handoff and next step remain authoritative; successor facts are recorded there and in the run receipt.\n")
    text += "\n## Size observations\n\n" + _fenced({"sizes": sizes})
    return text


def _handoff_human_body(text, sizes, report):
    measured = sizes["state"]
    lines = [text, "", f"State: {measured['bytes_before_tidy']} → {measured['bytes_after_tidy']} UTF-8 bytes "
             f"({measured['after_basis']}; {measured['handle']})."]
    for prefix in sizes["open_unit_prefixes"]:
        lines.append(f"Open unit {prefix['unit']}: " + (
            f"PREFIX {prefix['prefix']} · {prefix['bytes']} UTF-8 note-subtree bytes." if prefix["prefix"] else
            "No accepted PREFIX byte observation; " + prefix.get("reason", "the measurement is unavailable.")))
    lines += ["", f"Full record → {report}"]
    return "\n".join(lines) + "\n"


async def _complete_handoff_plan(plan, *, runtime):
    from oc_binding import row_session_id
    request, context, state = plan["input"], plan["context"], plan["state"]
    sessions = [r for r in context["registry"] if int(r.get("number", r.get("n", 0))) == request["session_number"]]
    session_id = (sessions[0].get("session") if sessions else None) or (row_session_id(sessions[0]) if sessions else None)
    _require(len(sessions) == 1 and session_id,
             "The hand-over session number must name its existing bound registry row.", code="registry_invalid")
    plan["session"] = copy.deepcopy(sessions[0])
    _require(request["report"]["observed_state"] in ("in_progress", "blocked", "work_complete"),
             "report.observed_state must be in_progress, blocked or work_complete.")
    for index, note in enumerate(request.get("chat_only_notes", [])):
        _text(note.get("text", note.get("fact")), f"chat_only_notes[{index}] exact words or fact")
        _text(note.get("speaker"), f"chat_only_notes[{index}].speaker")
        _text(note.get("time", note.get("at")), f"chat_only_notes[{index}].time")
    for item in request.get("tethers", []):
        await _resolve_reference(runtime, _handle(item.get("handle"), "tether.handle"), context["tree"])
        _text(item.get("line"), "tether.line")
    if request["card"].get("report"):
        await _resolve_reference(runtime, _handle(request["card"]["report"], "card.report"), context["tree"])
    for item in request.get("development_artifacts", []):
        _text(item.get("root"), "development_artifacts.root")
        _require(Path(item["root"]).is_absolute() or re.match(r"^[A-Za-z]:[\\/]", item["root"]),
                 "A retained development root must be a literal absolute path.")
        _text(item.get("needs"), "development_artifacts.needs")
        _text(item.get("release"), "development_artifacts.release")
    tree = _Tree(context["tree"])
    work = [n for n in tree.nodes if n["parent_id"] == tree.root["id"] and
            re.search(r"📁\s*Working notes", n["title"])]
    plan["working_notes"] = tree.ref(work[0]) if work else plan["program"]
    artifacts = [n for n in tree.nodes if n["parent_id"] == tree.root["id"] and
                 "Development artifacts" in n["title"]]
    _require(len(artifacts) <= 1, "The program's development artifacts list is ambiguous.")
    plan["artifacts_home"] = tree.ref(artifacts[0]) if artifacts else None
    # The Report identity is the recipe's ([ap:USCX03]): one ordinary AP at the
    # program root per numbered session, titled "Conductor Report · NNN". A
    # registry link or a same-numbered conductor_report fence alone does not
    # make a page this session's Report — a captured dry-run plan carries both —
    # so only the Report page itself is ever continued.
    report_title = f"Conductor Report · {request['session_number']:03d}"
    reports = [n for n in tree.nodes if (_record(n["note"], "conductor_report") or {}).get(
        "session_number") == request["session_number"] and tree.administrative(n)
        and n["parent_id"] == tree.root["id"] and n["title"] == report_title]
    linked = sessions[0].get("report_ap") or sessions[0].get("report")
    if linked:
        name, note = await runtime.wf.read_note(linked)
        header = _record(note, "conductor_report", required=True)
        _require(header.get("session_number") == request["session_number"],
                 "The existing registry report belongs to another numbered session.")
        _require(_ordinary(name) == report_title,
                 "The registry row's report link is not this numbered session's Conductor Report "
                 f"'{report_title}': '{_ordinary(name)}'. Reconcile the registry link before filing the account.")
        plan["existing_report"] = {"handle": linked, "name": name, "note": note}
    else:
        _require(len(reports) <= 1, "This numbered session has several Conductor Reports; reconcile its registry link.")
        plan["existing_report"] = ({"handle": tree.ref(reports[0]), "name": reports[0]["name"],
                                    "note": reports[0]["note"]} if reports else None)
    # The old baton is record before its replacement, even when no memory line is retired.
    if state["value"].get("handoff"):
        part = _source_fields(state["note"], state["key"])["handoff"]
        plan["state_plan"]["retired"].append({
            "class": "record", "id": "handoff", "source": state["handle"],
            "content": state["note"][part["start"]:part["end"]],
            "reason": "This session supplied its next hand-over record.", "retirement_source": state["handle"]})
    journal = OperationJournal(plan, directory=getattr(runtime, "journal_directory", None))
    plan["export"] = {"handle": state["handle"], "note": state["note"], "window": state["window"],
                      "sha256": _digest(state["note"]), "window_sha256": _digest(state["window"])}
    plan["inventory"] = copy.deepcopy(plan["state_plan"]["inventory"])
    plan["candidate"] = {"note": plan["state_plan"]["note_after"], "handoff": plan["handoff"],
                         "basis": "Planned capture handles are symbolic until their acknowledged creation."}
    plan["log"] = log_note(plan, journal)
    plan["registry_link"] = {"program": plan["program"], "number": request["session_number"],
                             "report": "The numbered session's Report created or continued by this operation.",
                             "close_after_link": request["occasion"] != "handoff"}
    plan["html_link"] = ({"command": ["html", "land", request["card"]["report"], "--human", "$new_human"],
                          "before": "Freeze the new human child."} if request["occasion"] in ("work_complete", "seal")
                         and request["card"].get("report") else {"noop": "This stop has no supplied HTML report to link."})
    plan["tethers"], plan["development_artifacts"] = request.get("tethers", []), request.get("development_artifacts", [])
    plan["report_note"] = _handoff_report_body(plan, sizes=plan["sizes"], recorded_at=_clock(runtime),
                                               author=f"Conductor -{request['session_number']:03d}",
                                               continuation=bool(plan["existing_report"]))
    plan["human_note"] = _handoff_human_body(request["report"]["human"], plan["sizes"], "The numbered session's Report.")
    pins = []
    if request["occasion"] == "halt":
        pins = [state["handle"], *[r["socket"] for r in _handoff_rows(state) if r.get("socket")]]
        halt = state["value"].get("pending_halt")
        if isinstance(halt, dict):
            pins += [value for key, value in halt.items() if key in ("handle", "record", "page", "human") and
                     isinstance(value, str) and HANDLE.match(value)]
        writable = state["value"].get("keep_writable") or {}
        if isinstance(writable, dict):
            pins += [_handle(value, "keep_writable node", locator=True) for value in writable.get("nodes", [])]
    plan["halt_pins"] = list(dict.fromkeys(pins))
    known, limitations = _known_handoff_observations(journal.program_directory)
    carried = [identifier for identifier, row in known.items() if not row.get("handled_at")]
    carried += [item.get("observation", item).get("return_id") for item in request.get("unhandled_returns", [])]
    plan["observation_preview"] = {"path": str(journal.observation_file), "limitations": limitations}
    facts_hook = _startup_facts if plan.get("sqlite_authority") else _startup_facts_legacy
    plan["startup_facts"] = facts_hook(
        plan, {**state, "value": plan["state_plan"]["after"]}, observation_file=journal.observation_file,
        carried_ids=list(dict.fromkeys(i for i in carried if i)))
    # The dry-run launch owner is read-only; it does not require a throwaway facts file.
    # A requested successor seat reaches that dry run and is recorded in the preview.
    hook = getattr(runtime, "plan_self_resume", None)
    seat = _successor_seat(request.get("successor")) or None
    plan["self_resume"] = await _await(hook(plan["program"], successor=seat)) if request["occasion"] == "handoff" and hook else {
        "noop": "Only a context hand-over seats a successor."}
    if request["occasion"] == "handoff" and hook:
        if seat:
            plan["self_resume"]["successor"] = copy.deepcopy(seat)
        _require(plan["self_resume"].get("raw_exit") == 0,
                 "The existing self-resume dry run refused: " + plan["self_resume"].get("output", ""),
                 code="launch_preflight")
        actual = plan["self_resume"].get("predecessor")
        if actual:
            _require(actual["number"] == request["session_number"] and actual["session_id"] == row_session_id(plan["session"]),
                     "The file's numbered session differs from the existing self-resume owner's predecessor.",
                     code="launch_preflight")
    return plan


def _journal_values(value):
    """Historical YAML clocks serialize as their lexical ISO facts, not Python objects."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _journal_values(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_journal_values(v) for v in value]
    return value


def _atomic_json(path, value):
    """Publish one durable JSON value and verify the bytes that became visible."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (_json(_journal_values(value)) + "\n").encode("utf-8")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        _require(path.read_bytes() == payload, f"The atomic readback of {path} differs.",
                 code="journal_readback", step="receipt", outcome="unknown")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _operation_finished(data):
    """Old completed journals and newly published final receipts are finished."""
    return data.get("outcome") == "completed" and (
        "finished_at" not in data or data["finished_at"] is not None)


def _cut_input(path):
    """Atomically retain only the accepted identity, digest and submitted words."""
    path = Path(path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    plan, identity = saved["plan"], saved["identity"]
    reduced = {
        "kind": plan["kind"], "program": plan["program"],
        "context": {"root": {key: plan["context"]["root"].get(key) for key in ("id", "ap_id")}},
        "page": plan.get("page"), "instruction": identity[1], "operation": identity[2],
    }
    if plan == reduced:
        return False
    _atomic_json(path, {key: saved[key] for key in ("identity", "input_sha256", "submitted")} |
                 {"plan": reduced})
    return True


def _finish_operation(journal, *, runtime):
    """Date the successful final publication before cutting its accepted input."""
    if journal.data.get("outcome") == "completed":
        journal.data["finished_at"] = journal.data.get("finished_at") or _clock(runtime)
        journal.save()
        _cut_input(journal.input_path)


@asynccontextmanager
async def _file_lock(path):
    """A real local flock, acquired off the event loop so duplicate callers can join."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("a+b")
    task = asyncio.create_task(asyncio.to_thread(fcntl.flock, stream.fileno(), fcntl.LOCK_EX))
    try:
        try:
            await asyncio.shield(task)
        except BaseException:
            # Do not close or orphan a descriptor while its thread can still acquire it.
            await task
            raise
        yield
    finally:
        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()


# @beacon[
#   id=conductor-bookkeeping@OperationJournal,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Keep one atomically published full input only while an operation can resume; use the plan's caller program handle for owner calls and the program directory, retaining the root UUID only in the unchanged operation identity. Reject identity-only cut plans before constructing an executor. Execution and short mutation locks retain native ids waits return evidence and successor facts without a second registry.,
# ]
class OperationJournal:
    """Resume a full accepted plan, never a finished operation's identity-only input."""
    def __init__(self, plan, *, directory=None):
        """Use the plan's resolved program handle, with the root UUID only in the stable operation identity."""
        _require("tree" in plan.get("context", {}),
                 "This operation's input was cut to identity; read its final journal receipt instead.",
                 code="input_cut", step="receipt")
        self.plan = copy.deepcopy(plan)
        self.requested_max_s = plan.get("max_s")
        root = plan["context"]["root"]
        program_uuid = root["id"]
        self.program = plan["program"]
        if plan["kind"] == "step":
            instruction = _Tree(plan["context"]["tree"]).resolve(plan["page"])["id"]
            operation = plan["input"]["run"]["id"]
            submitted = plan["input"]["note"]
        else:
            instruction = plan["input"]["session_number"]
            operation = plan["input"]["id"]
            submitted = plan.get("submitted_text") or yaml.safe_dump({"handoff_request": plan["input"]}, sort_keys=False)
        self.identity = [program_uuid, instruction, operation]
        self.operation, self.input_sha256 = operation, _digest(submitted)
        self.submitted = submitted
        core = re.fullmatch(r"\[ap:([A-Za-z0-9]+)\]", self.program)[1]
        base = Path(directory) if directory is not None else Path.home() / ".local/state/opencode-companion/conductor-bookkeeping"
        self.program_directory = base / core
        self.directory = self.program_directory / _digest(self.identity)
        self.input_path = self.directory / "input.json"
        self.journal_path = self.directory / "journal.json"
        self.process_log = self.directory / "process.log"
        self.observation_file = self.program_directory / "returns.jsonl"
        self.data, self._owner, self._depth = None, None, 0

    @asynccontextmanager
    async def executing(self):
        """Join the same operation, including an already-running invocation's wait."""
        task = asyncio.current_task()
        if self._owner is task:
            self._depth += 1
            try:
                yield self
            finally:
                self._depth -= 1
            return
        async with _file_lock(self.directory / "execution.lock"):
            self._owner, self._depth = task, 1
            try:
                if self.journal_path.exists():
                    self.data = json.loads(self.journal_path.read_text(encoding="utf-8"))
                yield self
            finally:
                self._owner, self._depth = None, 0

    @asynccontextmanager
    async def mutating_program(self):
        """Keep the program mutation section short; a native wait never belongs here.

        Re-entrant on this journal: the start readback nests inside the error path's section,
        and a nested flock on a fresh descriptor would block against its own owner."""
        depth = getattr(self, "_mutation_depth", 0)
        if depth:
            self._mutation_depth = depth + 1
            try:
                yield self
            finally:
                self._mutation_depth = depth
            return
        async with _file_lock(self.program_directory / "mutation.lock"):
            self._mutation_depth = 1
            try:
                yield self
            finally:
                self._mutation_depth = 0

    # @beacon[
    #   id=conductor-bookkeeping@OperationJournal.initialize,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Persist and restore the full accepted input before resumable effects; refuse an identity-only cut input rather than re-executing a finished operation. Finished repeats return their journal before this method runs.,
    # ]
    def initialize(self):
        """Persist the accepted resume input; a cut input is never an executable plan."""
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.input_path.exists():
            saved = json.loads(self.input_path.read_text(encoding="utf-8"))
            _require("tree" in saved["plan"].get("context", {}),
                     "This operation's input was cut to identity; read its final journal receipt instead.",
                     code="input_cut", step="receipt")
            _require(saved["identity"] == self.identity, "The operation journal has a different identity.",
                     code="input_conflict", step="receipt")
            current_sha256 = self.input_sha256
            self.input_sha256 = saved["input_sha256"]
            self.plan, self.submitted = saved["plan"], saved["submitted"]
        else:
            current_sha256 = self.input_sha256
            _atomic_json(self.input_path, {"identity": self.identity, "input_sha256": self.input_sha256,
                                           "submitted": self.submitted, "plan": self.plan})
        if self.journal_path.exists():
            self.data = json.loads(self.journal_path.read_text(encoding="utf-8"))
        else:
            self.data = {
                "schema_version": 1, "identity": self.identity, "operation": self.operation,
                "kind": self.plan["kind"], "program": self.program, "instruction": self.plan.get("page"),
                "input_sha256": self.input_sha256, "journal": str(self.journal_path),
                "outcome": "in progress", "steps": {}, "effects": {}, "produce": {},
                "finished_at": None,
                "next": "Publish the operation receipt; no native work has started.",
            }
            self.save()
        # CAS protection is only real when the version this operation planned against is kept:
        # a later operation B may commit while this one is stopped, and its retry must fail closed.
        self.data.setdefault("expected_version", int((self.plan.get("state") or {}).get("version") or 1))
        self.process_log.touch(exist_ok=True)
        if current_sha256 != self.input_sha256:
            self.data["input_observation"] = {
                "current_sha256": current_sha256, "stored_sha256": self.input_sha256,
                "basis": "The same operation resumes its stored submitted snapshot, not the later live page.",
            }
            self.save()
        return self.data

    def save(self):
        _atomic_json(self.journal_path, self.data)

    def step(self, name, status, *, next_step=None):
        self.data["steps"].setdefault(name, {"effects": []})["status"] = status
        if status == "in progress":
            self.data["current_step"] = name
        elif self.data.get("current_step") == name:
            self.data.pop("current_step")
        if next_step is not None:
            self.data["next"] = next_step
        self.save()

    def failure(self, name, outcome, message):
        self.data.setdefault("pending", {})[name] = {"outcome": outcome, "message": message}
        self.data["outcome"] = "unknown" if any(p["outcome"] == "unknown" for p in self.data["pending"].values()) else "failed"
        self.data["next"] = f"Reconcile {name}: {message}"
        self.save()

    def recovered(self, name):
        pending = self.data.get("pending", {})
        if name in pending:
            pending.pop(name)
            self.data["outcome"] = ("unknown" if any(p["outcome"] == "unknown" for p in pending.values()) else
                                    "failed" if pending else "in progress")
            if not pending:
                self.data["next"] = "The uncertain effect is reconciled; continue the stored operation."
            self.save()

    # @beacon[
    #   id=conductor-bookkeeping@OperationJournal.summary,
    #   slice_labels=opc-basic,opc-program-core,
    #   kind=ast,
    #   comment=Project citable execution facts with SHA-256 digests and UTF-8 byte counts instead of raw before/after edit witnesses; retain the exact journal path and leave full local recovery evidence untouched.,
    # ]
    def summary(self):
        """Project receipt facts without raw edit text; the local journal remains the recovery source."""
        def compact_witness(value):
            if isinstance(value, list):
                return [compact_witness(item) for item in value]
            if not isinstance(value, dict):
                return copy.deepcopy(value)
            result = {}
            for key, item in value.items():
                if key in ("before", "after") and isinstance(item, str):
                    result[key + "_sha256"] = _digest(item)
                    result[key + "_bytes"] = len(item.encode("utf-8"))
                else:
                    result[key] = compact_witness(item)
            return result

        effects = []
        for name, effect in self.data["effects"].items():
            if name.startswith("receipt publication"):
                continue
            effects.append({
                "name": name, "status": effect["status"], "family": effect["family"], "verb": effect["verb"],
                "invocation_id": effect["invocation_id"], "target": effect.get("target"),
                "result": effect.get("result"), "readback": effect.get("readback"), "error": effect.get("error"),
                "witness": compact_witness(effect.get("witness")),
            })
        by_name = {effect["name"]: effect for effect in effects}
        value = {
            "schema_version": 1, "operation": self.operation, "kind": self.plan["kind"], "program": self.program,
            "instruction": self.plan.get("page"), "input_sha256": self.input_sha256, "journal": str(self.journal_path),
            "outcome": self.data["outcome"], "steps": [
                {"name": name, "status": value["status"], "effects": [
                    by_name[e] for e in value.get("effects", []) if e in by_name]}
                for name, value in self.data["steps"].items()],
            "effects": effects, "produce": copy.deepcopy(self.data["produce"]), "next": self.data["next"],
            "pending": copy.deepcopy(self.data.get("pending", {})),
        }
        for key in ("then", "on_return", "records_check", "waits", "observations", "state_handle",
                    "state_bytes_after", "state_bytes_basis", "state_bytes_measured_at", "tidy_inventory",
                    "sizes", "startup_facts", "registry_link", "owner_effects", "manual_resume"):
            if key in self.data:
                value[key] = copy.deepcopy(self.data[key])
        if "successor" in self.data:
            value["successor"] = {key: copy.deepcopy(item) for key, item in self.data["successor"].items()
                                  if key not in ("output", "native_evidence")}
            if self.data["successor"].get("native_evidence"):
                value["successor"]["native_evidence"] = {key: copy.deepcopy(item) for key, item in
                    self.data["successor"]["native_evidence"].items() if key != "record"}
        value["starts"] = {key: {k: copy.deepcopy(v) for k, v in receipt.items()
                                 if k not in ("output", "compiled", "evidence")}
                           for key, receipt in self.data.get("starts", {}).items()}
        return value


@contextmanager
def _retention_lock(path, *, wait=True, create=True):
    """Use the existing flock files; previews never create a lock file."""
    path = Path(path)
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stream = path.open("a+b" if create else "rb")
    except FileNotFoundError:
        if not create:
            yield True
            return
        raise
    try:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        stream.close()


def _pack_clock(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _pack_stamp(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _pack_seals(settings):
    """Read the seal ledger from the engine store: a store still pending its cutover fails closed, and any later
    store or read error is reported to the caller instead of reading as 'no seals'."""
    import sqlite3
    from engine.store import ProgNotMigrated, StoreError
    import oc_seal_ledger
    try:
        return oc_seal_ledger.read(), None
    except ProgNotMigrated:
        raise
    except (StoreError, sqlite3.Error, OSError, ValueError, UnicodeError) as error:
        return None, str(error)


def _pack_digest(stream):
    digest = sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _pack_signature(member, digest=None):
    return (member.name, member.type, member.size, member.linkname, digest)


def _verify_pack(path, expected):
    """Read every member, including prior monthly originals, before source removal."""
    actual = []
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            if member.isfile():
                with archive.extractfile(member) as stream:
                    digest = _pack_digest(stream)
            else:
                digest = None
            actual.append(_pack_signature(member, digest))
    _require(actual == expected, f"The Library pack readback differs: {path}.",
             code="pack_readback", step="pack", outcome="unknown")


def _publish_pack(path, sources):
    """Extend the one monthly Library file atomically, retaining every old member."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    expected, known = [], set()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".tmp",
                                         delete=False) as stream:
            temporary = Path(stream.name)
        with tarfile.open(temporary, "w:gz") as target:
            if path.exists():
                with tarfile.open(path, "r:gz") as previous:
                    for member in previous:
                        if member.isfile():
                            with previous.extractfile(member) as source:
                                digest = _pack_digest(source)
                                source.seek(0)
                                target.addfile(member, source)
                        else:
                            digest = None
                            target.addfile(member)
                        signature = _pack_signature(member, digest)
                        expected.append(signature)
                        known.add(signature)
            for name, source_path in sorted(sources.items()):
                member = target.gettarinfo(str(source_path), arcname=name)
                if member.isfile():
                    with source_path.open("rb") as source:
                        digest = _pack_digest(source)
                        signature = _pack_signature(member, digest)
                        if signature in known:
                            continue  # A prior verified publication may have preceded a crash.
                        source.seek(0)
                        target.addfile(member, source)
                else:
                    signature = _pack_signature(member)
                    if signature in known:
                        continue
                    target.addfile(member)
                expected.append(signature)
                known.add(signature)
        _verify_pack(temporary, expected)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        _verify_pack(path, expected)
        with path.open("rb") as stream:
            digest = _pack_digest(stream)
        return {"path": str(path), "sha256": digest, "bytes": path.stat().st_size}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


# @beacon[
#   id=conductor-bookkeeping@pack_finished,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Daily bookkeeping retention pass: cuts finished inputs, abandons sealed unfinished operations, and packs folders after 14 days or History's completed program trim into one verified Library file per program and month. Serializes on pack.lock, skips held execution locks, keeps unsealed resume inputs and return projections until final trim, and publishes pack-status.json atomically.,
# ]
def _sync_packed_journal(base, folder_name, operation, store=None):
    """Keep the SQLite ledger in step with a packed directory; only the live bookkeeping base syncs.

    ``base`` is the bookkeeping root the pack ran against, never the program folder; ``store`` is
    the test seam that skips the live-base comparison instead of opening the live engine store."""
    from engine.prog.bookkeeping import Bookkeeping, default_bookkeeping_dir
    if store is None and Path(base).resolve() != default_bookkeeping_dir().resolve():
        return
    owned = False
    if store is None:
        try:
            from engine.store import Store
            store = Store.open()
            owned = True
        except Exception:
            return
    try:
        if not Bookkeeping.is_migrated(store):
            return
        key = f"{folder_name}:{operation.name}"
        # `time` is not imported in this module (the old body's `time.time()` was a latent NameError
        # swallowed by the except below, so the sync never ran even where its gate let it through).
        stamp = datetime.now(timezone.utc).timestamp()
        with store.write("prog") as tx:
            tx.execute("UPDATE prog_operation_journals SET journal_dir = NULL, updated_at = ?, version = version + 1 "
                       "WHERE journal_key = ? AND journal_dir IS NOT NULL", (stamp, key))
            tx.execute("UPDATE prog_operation_journals SET outcome = 'abandoned', "
                       "finished_at = COALESCE(finished_at, ?), updated_at = ?, version = version + 1 "
                       "WHERE journal_key = ? AND outcome IN ('in_progress', 'unknown')", (stamp, stamp, key))
    except Exception:
        return
    finally:
        if owned:
            store.close()


def pack_finished(*, program=None, trimmed=False, directory=None, library_directory=None,
                  now=None, dry_run=False):
    """Pack confident operations under the shared migration lock and keep prog_operation_journals in step when migrated and the live base packs."""
    from engine.prog.bookkeeping import acquire_bookkeeping_shared_lock, default_bookkeeping_dir
    base = Path(directory) if directory is not None else default_bookkeeping_dir()
    if directory is None:
        with acquire_bookkeeping_shared_lock(base):
            return _pack_finished_locked(program=program, trimmed=trimmed, directory=directory,
                                         library_directory=library_directory, now=now, dry_run=dry_run)
    return _pack_finished_locked(program=program, trimmed=trimmed, directory=directory,
                                 library_directory=library_directory, now=now, dry_run=dry_run)


def _pack_finished_locked(*, program=None, trimmed=False, directory=None, library_directory=None,
                          now=None, dry_run=False):
    """Judge every stored operation; the first daily run is the activation pass."""
    import oc_history_settings
    from engine.prog.bookkeeping import default_bookkeeping_dir
    settings = oc_history_settings.load()
    base = Path(directory) if directory is not None else default_bookkeeping_dir()
    library = Path(library_directory if library_directory is not None else settings.library_dir) / "conductor-bookkeeping"
    now = _pack_clock(now) if now is not None else datetime.now(timezone.utc)
    result = {"kind": "pack", "dry_run": dry_run, "at": _pack_stamp(now), "ok": True,
              "cut": 0, "packed": 0, "abandoned": 0, "held_unreadable_seal": 0,
              "skipped_locked": 0, "error": None, "archives": []}
    errors = []
    seals, seal_error = _pack_seals(settings)
    match = re.fullmatch(r"\[ap:([A-Za-z0-9]+)\]", program) if program else None
    selected = match[1].upper() if match else program
    try:
        programs = [base / selected] if selected else sorted(p for p in base.iterdir() if p.is_dir()) if base.exists() else []
        for folder in programs:
            if not folder.is_dir():
                continue
            try:
                with _retention_lock(folder / "pack.lock", create=not dry_run):
                    with ExitStack() as locks:
                        groups = defaultdict(list)
                        operations = sorted({p.parent for pattern in ("*/input.json", "*/journal.json")
                                             for p in folder.glob(pattern)})
                        for operation in operations:
                            operation_locks = ExitStack()
                            try:
                                if not operation_locks.enter_context(_retention_lock(
                                        operation / "execution.lock", wait=False, create=not dry_run)):
                                    result["skipped_locked"] += 1
                                    continue
                                journal = operation / "journal.json"
                                data = json.loads(journal.read_text(encoding="utf-8"))
                                changed = False
                                if _operation_finished(data):
                                    if data.get("finished_at"):
                                        closed_at = _pack_clock(data["finished_at"])
                                    else:
                                        # Old journals have no finish clock. Their final
                                        # persisted modification predates this pass.
                                        closed_at = _pack_clock(journal.stat().st_mtime)
                                        data["finished_at"] = _pack_stamp(closed_at)
                                        changed = True
                                elif data.get("outcome") == "abandoned":
                                    closed_at = _pack_clock(data["abandoned_at"])
                                else:
                                    if seals is None:
                                        result["held_unreadable_seal"] += 1
                                        continue
                                    seal = seals.get(folder.name)
                                    if not seal:
                                        continue  # An unsealed operation's full input is resume state.
                                    closed_at = _pack_clock(seal["sealed_at"] / 1000)
                                    data.update(outcome="abandoned", abandoned_at=_pack_stamp(closed_at),
                                                next="The program was sealed; this operation was abandoned.")
                                    result["abandoned"] += 1
                                    changed = True
                                if changed and not dry_run:
                                    _atomic_json(journal, data)
                                input_path = operation / "input.json"
                                if dry_run:
                                    saved = json.loads(input_path.read_text(encoding="utf-8"))
                                    result["cut"] += int("tree" in saved["plan"]["context"])
                                else:
                                    result["cut"] += int(_cut_input(input_path))
                                if trimmed or (now - closed_at).total_seconds() >= 14 * 86400:
                                    groups[closed_at.strftime("%Y-%m")].append(operation)
                                    locks.enter_context(operation_locks.pop_all())
                            except Exception as error:
                                errors.append(f"{operation}: {error}")
                            finally:
                                operation_locks.close()
                        projection = folder / "returns.jsonl"
                        if trimmed and seals is not None and folder.name in seals and not operations and projection.exists():
                            groups[now.strftime("%Y-%m")] = []
                        preview_removed = set()
                        for month, members in sorted(groups.items()):
                            try:
                                sources = {}
                                for operation in members:
                                    for path in operation.rglob("*"):
                                        sources[str(path.relative_to(folder))] = path
                                remaining = {p.parent for pattern in ("*/input.json", "*/journal.json")
                                             for p in folder.glob(pattern)} - preview_removed
                                last_pack = trimmed and seals is not None and folder.name in seals and remaining <= set(members)
                                with _retention_lock(projection.with_suffix(".lock"),
                                                     create=not dry_run) if last_pack and projection.exists() else ExitStack():
                                    include_projection = last_pack and projection.exists()
                                    if include_projection:
                                        sources["returns.jsonl"] = projection
                                    path = library / folder.name / (month + ".tar.gz")
                                    if dry_run:
                                        result["archives"].append({"path": str(path), "operations": len(members),
                                                                   "returns": include_projection})
                                        result["packed"] += len(members)
                                        preview_removed.update(members)
                                        continue
                                    receipt = _publish_pack(path, sources)
                                    result["archives"].append({**receipt, "operations": len(members),
                                                               "returns": include_projection})
                                    for operation in members:
                                        shutil.rmtree(operation)
                                        _sync_packed_journal(base, folder.name, operation)
                                        result["packed"] += 1
                                    if include_projection:
                                        projection.unlink()
                            except Exception as error:
                                errors.append(f"{folder.name} {month}: {error}")
            except Exception as error:
                errors.append(f"{folder}: {error}")
    except Exception as error:
        errors.append(str(error))
    if result["held_unreadable_seal"]:
        errors.append(f"The seal state is unreadable: {seal_error}.")
    result["ok"], result["error"] = not errors, "; ".join(errors) or None
    if program is None and not dry_run:
        # A filtered History call must not make a stopped daily pass look fresh.
        fields = ("at", "ok", "cut", "packed", "abandoned", "held_unreadable_seal", "skipped_locked", "error")
        _atomic_json(base / "pack-status.json", {key: result[key] for key in fields})
    return result


def _reply(value):
    if isinstance(value, dict):
        return copy.deepcopy(value)
    from oc_common import note_json
    parsed = note_json(value) if isinstance(value, str) else None
    _require(isinstance(parsed, dict), "The Workflowy acknowledgement is unreadable.",
             code="acknowledgement_unknown", step="effect", outcome="unknown")
    return parsed


async def _checkpoint(runtime, boundary, name, journal):
    hook = getattr(runtime, "checkpoint", None)
    if hook:
        await _await(hook(boundary, name, journal))


# @beacon[
#   id=conductor-bookkeeping@keyed_effect,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Persist each Workflowy effect UUIDv4 intent key before sending and retain it through acknowledgement readback and recovery; resume applied effects without resending and reconcile unknown writes without a replacement capture or blind legacy replay.,
# ]
async def keyed_effect(journal, name, *, runtime, family, verb, params, witness=None, reconcile=None, verify=None):
    """Persist one UUIDv4 per effect and reuse its stored key without masking uncertainty."""
    async with journal.executing():
        journal.initialize()
        effects = journal.data["effects"]
        effect = effects.get(name)
        if effect and effect["status"] == "completed":
            return copy.deepcopy(effect)
        if effect is None:
            await _checkpoint(runtime, "before intent", name, journal)
            from workflowy_invocation import mint_invocation_id
            key = mint_invocation_id()
            effect = effects[name] = {
                "family": family, "verb": verb, "params": copy.deepcopy(params),
                "witness": copy.deepcopy(witness), "invocation_id": key, "status": "in progress",
                "keyed": bool(getattr(runtime.wf, "_invocation_capable", False)),
            }
            step = journal.data.get("current_step") or "receipt"
            effect["step"] = step
            row = journal.data["steps"].setdefault(step, {"status": "in progress", "effects": []})
            row["effects"].append(name)
            journal.save()
            await _checkpoint(runtime, "after intent", name, journal)
            resumed = False
        else:
            _require((effect["family"], effect["verb"], effect["params"]) == (family, verb, params),
                     f"The stored effect {name} has a different request.", code="effect_conflict", step=name)
            resumed = True
        if effect.get("invalid_acknowledgement"):
            raise BookkeepingError(f"The {name} acknowledgement was invalid; reconcile that exact invocation.",
                                   code="invalid_acknowledgement", step=name, outcome="unknown")
        if effect["status"] == "failed":
            raise BookkeepingError(f"The {name} effect failed: {effect.get('error')}",
                                   code="effect_failed", step=name, outcome="failed")
        if resumed and effect["status"] != "applied" and reconcile:
            proof = await _await(reconcile(effect))
            if proof:
                effect.update(proof, status="completed", reconciled=True)
                journal.save()
                journal.recovered(name)
                return copy.deepcopy(effect)
        if effect["status"] != "applied":
            if resumed and not (effect["keyed"] and getattr(runtime.wf, "_invocation_capable", False)):
                effect.update(status="unknown", error="The prior effect may have run; invocation recovery is unavailable.")
                journal.save()
                journal.failure(name, "unknown", effect["error"])
                raise BookkeepingError(effect["error"], code="effect_unknown", step=name, outcome="unknown")
            try:
                await _checkpoint(runtime, "before call", name, journal)
                reply = _reply(await runtime.wf.call(family, verb, copy.deepcopy(params),
                                                    invocation_id=effect["invocation_id"]))
                await _checkpoint(runtime, "after call", name, journal)
            except Exception as error:
                effect.update(status="unknown", error=str(error))
                journal.save()
                journal.failure(name, "unknown", str(error))
                raise BookkeepingError(f"The {name} reply is unknown: {error}",
                                       code="effect_unknown", step=name, outcome="unknown") from error
            if reply.get("success") is not True or reply.get("error"):
                error = reply.get("error") or {"message": "No positive acknowledgement."}
                unknown = error.get("code") in ("upstream_outcome_unknown", "invocation_key_conflict") or error.get("outcome") == "unknown"
                effect.update(result=reply, error=error, status="unknown" if unknown else "failed")
                journal.save()
                journal.failure(name, "unknown" if unknown else "failed", str(error))
                raise BookkeepingError(f"The {name} effect was not acknowledged: {error}", code=error.get("code", "effect_failed"),
                                       step=name, outcome="unknown" if unknown else "failed")
            effect.update(result=reply, status="applied")
            journal.save()
            await _checkpoint(runtime, "after acknowledgement", name, journal)
        try:
            proof = await _await(verify(effect)) if verify else {}
        except BookkeepingError as error:
            effect.update(status="unknown" if error.outcome == "unknown" else "failed", error=str(error))
            if error.code == "invalid_acknowledgement":
                effect["invalid_acknowledgement"] = True
            journal.save()
            journal.failure(name, error.outcome, str(error))
            raise
        if proof:
            effect.update(proof)
        await _checkpoint(runtime, "after verification", name, journal)
        effect.update(status="completed", error=None)
        journal.save()
        journal.recovered(name)
        await _checkpoint(runtime, "after completion", name, journal)
        return copy.deepcopy(effect)


def _capture_target(reply):
    """The one created root's AP identity, through the established acknowledgement shapes."""
    if isinstance(reply, dict):
        if isinstance(reply.get("ap_id"), str) and HANDLE.fullmatch(reply["ap_id"]):
            return reply["ap_id"]
        for key in ("node", "point", "created", "detail", "data", "nodes", "roots", "results"):
            value = reply.get(key)
            if isinstance(value, dict):
                found = _capture_target(value)
                if found:
                    return found
            elif isinstance(value, list) and len(value) == 1:
                found = _capture_target(value[0])
                if found:
                    return found
        for key in ("node_id", "uuid", "id"):
            if isinstance(reply.get(key), str) and HANDLE.fullmatch(reply[key]):
                return reply[key]
    return None


def _ordinary(name):
    from oc_archive_inventory import inventory_row
    name = re.sub(r"^\[name: not editable\]\s*", "", name)
    return inventory_row({"id": "name", "name": name, "note": ""})["title"]


def _unframed_readback(text):
    """Drop the one presentation newline the note reader keeps before a note.

    oc_view.Workflowy.read_note partitions node.read's text on the first
    newline: the name line goes, the blank separator between the name and
    the note stays, so the framed read-back of a note N is "\\n" + N. An
    exact comparison needs the note's own bytes: drop exactly that separator
    when present, never a broader strip.
    """
    return text[1:] if text.startswith("\n") else text


# @beacon[
#   id=conductor-bookkeeping@capture_artifact,
#   slice_labels=opc-basic,opc-record-kinds,
#   kind=ast,
#   comment=Capture and read back one artifact with its record_kind (log by default) and a durable create identity; an unknown capture adopts only a uniquely witnessed existing page and never creates a replacement. Readback drops the note reader's one presentation newline to compare exact bytes.,
# ]
async def capture_artifact(journal, name, *, runtime, parent, title, content, tags=(), record_kind="log"):
    """One typed AP capture, with an exact-content/create-identity recovery witness."""
    params = {"parent_handle": parent, "name": title, "content": content, "ap_id": "auto", "tags": list(tags),
              "record_kind": record_kind}
    witness = {"parent": parent, "title": title, "content_sha256": _digest(content)}

    async def verify(effect):
        target = effect.get("target") or _capture_target(effect.get("result"))
        _require(target, "The capture acknowledgement names no single created AP.",
                 code="capture_unknown", step=name, outcome="unknown")
        actual_name, actual_note = await runtime.wf.read_note(target)
        actual_note = _unframed_readback(actual_note)
        _require(actual_note == content and _ordinary(actual_name) == _ordinary(title),
                 "The captured artifact's readback differs from its submitted content.",
                 code="capture_readback", step=name, outcome="unknown")
        return {"target": target, "readback": {"name": actual_name, "note_sha256": _digest(actual_note)}}

    async def reconcile(effect):
        if effect.get("target"):
            return await verify(effect)
        children = getattr(runtime, "children", None)
        if children is None:
            return None
        candidates = [row for row in await _await(children(parent))
                      if row.get("note") == content and _ordinary(row.get("name", "")) == _ordinary(title)]
        if len(candidates) != 1:
            return None
        target = candidates[0].get("ap_id") or candidates[0].get("id") or candidates[0].get("uuid")
        return {"target": target, "readback": {"name": candidates[0]["name"], "note_sha256": _digest(content)},
                "reconciliation": "A unique parent, title and exact-content witness proves the capture."}

    effect = await keyed_effect(journal, name, runtime=runtime, family="anchor", verb="point.capture", params=params,
                                witness=witness, reconcile=reconcile, verify=verify)
    return effect["target"]


def _single_edit_ack(reply, name):
    edits = reply.get("edit_results")
    _require(reply.get("success") is True and reply.get("edits_applied") == 1 and
             isinstance(edits, list) and len(edits) == 1 and edits[0].get("matched") is True and
             edits[0].get("replacement_count", 1) == 1,
             f"The {name} acknowledgement must report one applied edit and one matched edit.",
             code="invalid_acknowledgement", step=name, outcome="unknown")


def _batch_edit_ack(reply, name, count):
    edits = reply.get("edit_results")
    _require(reply.get("success") is True and reply.get("edits_applied") == count and
             isinstance(edits, list) and len(edits) == count and
             all(edit.get("matched") is True and edit.get("replacement_count", 1) == 1 for edit in edits),
             f"The {name} acknowledgement must report every edit matched and applied once.",
             code="invalid_acknowledgement", step=name, outcome="unknown")


def _after_witness(note, search, replacement):
    return bool(_unique_source(note, replacement) and
                note.replace(replacement, "", 1).count(search) == 0)


# @beacon[
#   id=conductor-bookkeeping@exact_edit,
#   slice_labels=opc-basic,opc-cards-reports,
#   kind=ast,
#   comment=Preserve exact W4-D state and receipt edit witnesses with one matched acknowledgement and readback; row and ledger locks instead belong solely to the journaled RowsStore CAS batch.,
# ]
async def exact_edit(journal, name, *, runtime, target, search, replacement):
    """Apply one W4-D state or authored receipt edit; RowsStore alone locks semantic rows and ledger items."""
    async with journal.executing():
        journal.initialize()
        stored = journal.data["effects"].get(name)
        if stored and stored["status"] == "completed":
            return copy.deepcopy(stored)
        _, note = await runtime.wf.read_note(target)
        if stored is None:
            _require(_unique_source(note, search), f"The {name} source does not have one exact match.",
                     code="state_conflict", step=name)
            after = note.replace(search, replacement, 1)
            witness = {"before": search, "after": replacement, "note_before_sha256": _digest(note),
                       "note_after_sha256": _digest(after)}
        else:
            witness = stored["witness"]
        params = {"node_handle": target, "note_search": search, "note_replace": replacement,
                  "replace_all": False, "diff": "none"}

        async def reconcile(effect):
            _, live = await runtime.wf.read_note(target)
            if _digest(live) == witness["note_after_sha256"] or _after_witness(live, search, replacement):
                return {"target": target, "readback": {"note_sha256": _digest(live)},
                        "reconciliation": "The intended exact after-state is present; no write was repeated."}
            _require(live.count(search) == 1, f"The {name} source changed; neither exact before nor after is proven.",
                     code="state_conflict", step=name, outcome="unknown")
            return None

        async def verify(effect):
            _single_edit_ack(effect["result"], name)
            _, live = await runtime.wf.read_note(target)
            _require(_digest(live) == witness["note_after_sha256"] or _after_witness(live, search, replacement),
                     f"The {name} readback does not show the intended exact edit.",
                     code="state_readback", step=name, outcome="unknown")
            return {"target": target, "readback": {"note_sha256": _digest(live)}}

        return await keyed_effect(journal, name, runtime=runtime, family="node", verb="edit", params=params,
                                  witness=witness, reconcile=reconcile, verify=verify)


_ABSENT = object()


def _phase_field_states(live, saved, key):
    """Classify the phase's own top-level record fields on the live note: 'after', 'before' or 'neither'.

    The readback and reconcile decide on the phase's own fields only (W1): an
    `in_flight row N` edit counts as the `in_flight` field, a retired field proves
    its after-state by being absent and its before-state by holding its planned
    old value, and fields the phase does not edit — like any text outside the
    record — take no part in the decision.
    """
    value = _record(live, key) if live is not None else None
    value = value if isinstance(value, dict) else {}
    states = {}
    for field in sorted({edit["field"].split(" row ")[0] for edit in saved["edits"]}):
        shown = value.get(field, _ABSENT)
        if shown == saved["after_value"].get(field, _ABSENT):
            states[field] = "after"
        elif shown == saved["before_value"].get(field, _ABSENT):
            states[field] = "before"
        else:
            states[field] = "neither"
    return states


# @beacon[
#   id=conductor-bookkeeping@batch_state_edits,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Send one planned state phase as a single governed note_edits write: every edit acknowledges one matched applied result, the readback and reconcile prove or resend on the phase's own fields only, and a half-proved batch stays unknown.,
# ]
async def batch_state_edits(journal, phase, *, runtime, target, saved):
    """Apply one phase's planned edits as one governed note_edits write proving every field's after-state."""
    name = phase + " field batch"
    key = journal.plan["state"]["key"]
    params = {"node_handle": target, "replace_all": False, "diff": "none",
              "note_edits": [{"search": edit["search"], "replace": edit["replace"]} for edit in saved["edits"]]}
    witness = {"edits": [{"field": edit["field"], "before": edit["search"], "after": edit["replace"]}
                         for edit in saved["edits"]],
               "note_before_sha256": saved["basis_sha256"], "note_after_sha256": saved["after_sha256"]}

    async def reconcile(effect):
        _, live = await runtime.wf.read_note(target)
        states = _phase_field_states(live, saved, key)
        if _digest(live) == saved["after_sha256"] or all(state == "after" for state in states.values()):
            return {"target": target, "readback": {"note_sha256": _digest(live)},
                    "reconciliation": "Every field's intended after-state is proved on the live note; no write was repeated."}
        if all(state == "before" for state in states.values()):
            return None
        neither = sorted(field for field, state in states.items() if state == "neither")
        after = sorted(field for field, state in states.items() if state == "after")
        before = sorted(field for field, state in states.items() if state == "before")
        detail = (f"in neither state: {', '.join(neither)}" if neither else
                  f"after: {', '.join(after)}; before: {', '.join(before)}")
        _require(False, f"The {name} batch outcome is half-proved on the live note ({detail}); "
                        f"reconcile field by field, never certify the phase whole.",
                 code="state_conflict", step=name, outcome="unknown")

    async def verify(effect):
        _batch_edit_ack(effect["result"], name, len(saved["edits"]))
        _, live = await runtime.wf.read_note(target)
        states = _phase_field_states(live, saved, key)
        _require(_digest(live) == saved["after_sha256"] or all(state == "after" for state in states.values()),
                 f"The {name} readback does not prove every field's after-state.",
                 code="state_readback", step=name, outcome="unknown")
        return {"target": target, "readback": {"note_sha256": _digest(live)}}

    return await keyed_effect(journal, name, runtime=runtime, family="node", verb="edit", params=params,
                              witness=witness, reconcile=reconcile, verify=verify)


async def _freeze_artifact(journal, name, *, runtime, target, source):
    """Freeze one write-once artifact through its existing keyed effect and readback."""
    params = {"handles": [target], "basis": "write_once", "basis_ref": source,
              "by": "Conductor bookkeeping"}

    async def verify(effect):
        reply = effect["result"]
        detail = reply.get("detail", reply)
        _require(not detail.get("refused") and bool(detail.get("frozen")),
                 "The artifact freeze was not acknowledged.", code="freeze_refused", step=name, outcome="unknown")
        return {"target": target, "readback": {"frozen": copy.deepcopy(detail["frozen"])}}

    async def reconcile(effect):
        reply = _reply(await runtime.wf.call("node", "freeze.status", {"handle": target}))
        detail = reply.get("detail", reply)
        roots = detail.get("frozen_roots") or []
        if len(roots) == 1 and not roots[0].get("contested"):
            return {"target": target, "readback": {"frozen": roots},
                    "reconciliation": "The existing freeze owner reports the artifact frozen and uncontested."}
        return None

    return await keyed_effect(journal, name, runtime=runtime, family="node", verb="freeze", params=params,
                              witness={"target": target, "basis": "write_once"}, reconcile=reconcile, verify=verify)


# @beacon[
#   id=conductor-bookkeeping@log_note,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compose the new write-once log from source pointers whole retired bytes and the previous log link; earlier history pointers survive without rewriting an old page.,
# ]
def log_note(plan, journal, *, basis=None):
    """Write-once log content, keeping sole-home prior bytes rather than a new synopsis."""
    before = basis if basis is not None else plan["state_plan"]["before"]
    source = plan.get("page") or plan["state"]["handle"]
    header = {
        "schema_version": 1, "program": journal.program, "operation": journal.operation,
        "previous": before.get("log_head"), "source": source,
        "state_version_before": before.get("version", 0),
        "recorded_at": plan["state_plan"]["after"]["updated"],
    }
    text = _fenced({"conductor_log": header}) + f"\nRecord source: {source}\n"
    if not before.get("log_head"):
        prior = {key: value for key, value in before.items() if re.search(r"history|log", key, re.I) and value}
        if prior:
            text += "\n## Earlier history pointers\n\n" + _fenced(prior)
    for item in plan["state_plan"]["retired"]:
        text += (
            f"\n## Retired {item['class']} · {item['id']}\n\n"
            f"Source: {item['source']}\n\nRetirement: {item['reason']}\n\n"
            f"Retirement source: {item.get('retirement_source', source)}\n\n"
            "Exact prior content:\n\n~~~~text\n" + item["content"] + "\n~~~~\n"
        )
    return text


def _receipt_payload(journal):
    """The bounded digest facts a Conductor run receipt carries, never the submitted dumps."""
    produce = journal.data.get("produce") or {}
    return {
        "schema_version": 1,
        "identity": copy.deepcopy(journal.identity),
        "operation_id": journal.operation,
        "kind": journal.plan.get("kind"),
        "outcome": journal.data.get("outcome"),
        "input_sha256": journal.input_sha256,
        "input_bytes": len(journal.submitted.encode("utf-8")),
        "phase2_state_version": journal.data.get("phase2_state_version"),
        "produced_handles": {key: produce.get(key)
                             for key in ("log", "report", "human", "receipt", "history_dock", "sockets")},
        "warnings": list(journal.data.get("warnings") or []),
        "successor": {key: copy.deepcopy(item) for key, item in (journal.data.get("successor") or {}).items()
                      if key not in ("output", "native_evidence")},
        "next": journal.data.get("next"),
        "journal_path": str(journal.journal_path),
        "steps": [{"name": name, "status": (value or {}).get("status")}
                  for name, value in (journal.data.get("steps") or {}).items()],
    }


# @beacon[
#   id=conductor-bookkeeping@_receipt_note,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Emit only the compact conductor_run digest, deterministically trimmed to the 2,048-byte ceiling; never a raw submitted input or classifications dump.,
# ]
def _receipt_note(journal):
    """Emit only the compact conductor_run digest, always within the 2,048-byte ceiling."""
    payload = _receipt_payload(journal)
    while True:
        text = _fenced({"conductor_run": payload})
        if len(text.encode("utf-8")) <= 2048:
            return text
        if payload.get("steps"):
            payload["steps"] = []
            continue
        if payload.get("warnings"):
            payload["warnings"] = payload["warnings"][:-1]
            continue
        raise BookkeepingError("The receipt digest exceeds its byte budget.", code="receipt_overflow",
                               step="receipt", outcome="unknown")


# @beacon[
#   id=conductor-bookkeeping@publish_receipt,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Publish one compact citable receipt beneath the bounded history Dock (the submitted page or live state only for bare test doubles); preserve no raw input snapshot and create its intended receipt step before serializing the current block. A changed frozen receipt is unfrozen before its exact edit. The final publication of a completed pass freezes only a block equal to journal.summary; stale text stays writable with a process-log explanation. Return pages and their human children never freeze here.,
# ]
async def publish_receipt(journal, *, runtime, create_only=False, final=False):
    """Prepare the receipt row before publishing; only a completed pass's final exact readback freezes it alone."""
    async with journal.executing():
        journal.initialize()
        parent = (journal.data.get("produce") or {}).get("history_dock") or journal.plan.get("page") or \
            journal.plan["state"]["handle"]
        receipt = journal.data["produce"].get("receipt")
        if not receipt:
            # The submitted snapshot is immutable, even if a worker later fills its page.
            capture = journal.data["effects"].get("receipt capture")
            content = capture["params"]["content"] if capture else _receipt_note(journal)
            receipt = await capture_artifact(journal, "receipt capture", runtime=runtime, parent=parent,
                                             title=f"Conductor run · {journal.operation}", content=content)
            journal.data["produce"]["receipt"] = receipt
            journal.data["steps"].setdefault("receipt", {"effects": []})["status"] = "completed"
            journal.save()
        if create_only:
            return receipt
        receipt_name, note = await runtime.wf.read_note(receipt)
        matches = [block for block in _fence_blocks(note)
                   if block[0] in RECORD_INFOS and re.search(r"^conductor_run:", block[1], re.M)]
        _require(len(matches) == 1, "The citable receipt block is missing or ambiguous.",
                 code="receipt_conflict", step="receipt", outcome="unknown")
        replacement = _fenced({"conductor_run": _receipt_payload(journal)}).rstrip("\n")
        old = note[matches[0][3]:matches[0][4]]
        if old != replacement:
            base = "receipt publication"
            name = base if base not in journal.data["effects"] else base + ": " + _digest(replacement)
            # A pending publication retains its exact stored request and stable key.
            pending = next((n for n, e in journal.data["effects"].items()
                            if n.startswith(base) and e["verb"] == "edit" and e["status"] != "completed"), None)
            if pending:
                name = pending
                params = journal.data["effects"][name]["params"]
                old, replacement = params["note_search"], params["note_replace"]
            if re.search(r"(?:^|\s)#frozen\b", receipt_name):
                async def verify(effect):
                    detail = effect["result"].get("detail", effect["result"])
                    _require(not detail.get("refused") and detail.get("thawed"), "The owned receipt was not unfrozen.",
                             step="receipt publication unfreeze", outcome="unknown")
                    return {"target": receipt}
                unfreeze = next((n for n, e in journal.data["effects"].items()
                                 if n.startswith("receipt publication unfreeze:") and e["status"] != "completed"), None)
                await keyed_effect(
                    journal, unfreeze or f"receipt publication unfreeze: {len(journal.data['effects'])}",
                    runtime=runtime, family="node", verb="unfreeze",
                    params={"handles": [receipt], "reason": "The same operation updates its receipt.",
                            "by": "Conductor bookkeeping"}, verify=verify)
            await exact_edit(journal, name, runtime=runtime, target=receipt, search=old, replacement=replacement)
        if final and journal.data["outcome"] == "completed":
            receipt_name, live = await runtime.wf.read_note(receipt)
            if _record(live, "conductor_run") != _receipt_payload(journal):
                with journal.process_log.open("a", encoding="utf-8") as stream:
                    stream.write("Receipt remains writable: its conductor_run block differs from journal.summary().\n")
                return receipt
            # Publication's own effects stay outside summary(), including these freeze/thaw effects.
            freeze = next((n for n, e in journal.data["effects"].items()
                           if n.startswith("receipt publication freeze:") and e["status"] != "completed"), None)
            if freeze or not re.search(r"(?:^|\s)#frozen\b", receipt_name):
                await _freeze_artifact(
                    journal, freeze or f"receipt publication freeze: {len(journal.data['effects'])}", runtime=runtime,
                    target=receipt, source=journal.plan.get("page") or journal.plan["state"]["handle"])
        return receipt


def _projection_changes(state, planned):
    before, after = planned["state_plan"]["before"], planned["state_plan"]["after"]
    changes = {k: copy.deepcopy(v) for k, v in after.items() if k not in before or before[k] != v}
    removals = list(before.keys() - after.keys())
    for field in set(changes) | set(removals):
        if field in ("version", "updated"):
            continue
        current = state["value"].get(field)
        prepared = planned["state_plan"].get("before_start", {})
        _require(current == before.get(field) or current == after.get(field) or current == prepared.get(field),
                 f"The live owned field {field} changed after the plan; preserve it and reconcile.",
                 code="state_conflict", step="record and retire", outcome="unknown")
    changes["version"] = int(state["value"].get("version", 0)) + 1
    return changes, removals


def _state_title(name, value):
    """Project the acknowledged full state title, counting null assignment lists as empty."""
    title = _ordinary(name)
    if re.search(r"\bv\d+\b", title):
        title = re.sub(r"\bv\d+\b", f"v{value['version']}", title, count=1)
    else:
        title = title.replace("ConductorState", f"ConductorState · v{value['version']}", 1)
    if value.get("stage"):
        title = re.sub(r"(\bv\d+\s*·\s*)[^·]+(?=·)", lambda m: m[1] + value["stage"] + " ", title, count=1)
    title = re.sub(r"in flight:\s*\d+", f"in flight: {len(value.get('in_flight') or [])}", title)
    halt = value.get("pending_halt")
    halt = halt.get("flag", "—") if isinstance(halt, dict) else halt or "—"
    title = re.sub(r"halt:\s*[^·]+", f"halt: {halt}", title)
    return title


async def _project_state_title(journal, plan, *, runtime):
    if plan["state"]["kind"] != "full":
        return
    name, note = await runtime.wf.read_note(plan["state"]["handle"])
    value = _record(note, "conductor_state", required=True)
    stored = journal.data["effects"].get("state title")
    if stored and stored["status"] == "completed":
        return
    title = stored["params"]["name"] if stored else _state_title(name, value)
    if not stored and _ordinary(name) == title:
        return
    params = {"node_handle": plan["state"]["handle"], "name": title}

    async def verify(effect):
        actual, _ = await runtime.wf.read_note(plan["state"]["handle"])
        _require(_ordinary(actual) == title, "The ConductorState title readback differs.",
                 code="state_title_readback", step="state title", outcome="unknown")
        return {"target": plan["state"]["handle"], "readback": {"name": actual}}

    async def reconcile(effect):
        actual, _ = await runtime.wf.read_note(plan["state"]["handle"])
        return {"target": plan["state"]["handle"], "readback": {"name": actual}} if _ordinary(actual) == title else None

    await keyed_effect(journal, "state title", runtime=runtime, family="node", verb="edit",
                       params=params, witness={"before": name, "after": title}, verify=verify, reconcile=reconcile)


# @beacon[
#   id=conductor-bookkeeping@record_and_retire,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Publish and freeze the new linked log before exact state retirements and memory replacements; keep old logs immutable disjoint root bytes intact and every interrupted boundary resumable without starting native work.,
# ]
async def record_and_retire(journal, plan, *, runtime):
    """P2's record/state primitive. No worker, successor, card or notification is started."""
    async with journal.executing():
        try:
            # Always use the durable snapshot when the same operation is resumed.
            journal.initialize()
            return await _record_projection(journal, journal.plan, runtime=runtime)
        except BookkeepingError as error:
            journal.failure(error.step, error.outcome, str(error))
            if journal.data["produce"].get("receipt") and not error.step.startswith("receipt"):
                try:
                    await publish_receipt(journal, runtime=runtime)
                except BookkeepingError:
                    pass  # Its exact pending effect is already durable; never claim publication.
            raise


async def _record_projection(journal, plan, *, runtime):
    async with journal.executing():
        journal.initialize()
        if journal.data["steps"].get("record and retire", {}).get("status") == "completed":
            await publish_receipt(journal, runtime=runtime)
            return copy.deepcopy(journal.data)
        async with journal.mutating_program():
            await publish_receipt(journal, runtime=runtime, create_only=True)
            journal.step("record and retire", "in progress", next_step="Create and freeze the new log before removing any live content.")
            if "log_basis" not in journal.data:
                _, live = await runtime.wf.read_note(plan["state"]["handle"])
                state = {**plan["state"], "note": live, "value": _record(live, plan["state"]["key"], required=True)}
                _projection_changes(state, plan)
                journal.data["log_basis"] = copy.deepcopy(state["value"])
                journal.save()
            # Persist this exact log payload before its capture; later phases never append to it.
            content = journal.data["effects"].get("log capture", {}).get("params", {}).get("content") or log_note(
                plan, journal, basis=journal.data["log_basis"])
            log = await capture_artifact(journal, "log capture", runtime=runtime, parent=plan["program"],
                                         title=f"Conductor log · {journal.operation}", content=content)
            journal.data["produce"]["log"] = log
            journal.save()
            await _freeze_artifact(journal, "log freeze", runtime=runtime, target=log,
                                   source=plan.get("page") or plan["state"]["handle"])
            if "prepared_state_edits" not in journal.data:
                _, live = await runtime.wf.read_note(plan["state"]["handle"])
                state = {**plan["state"], "note": live, "value": _record(live, plan["state"]["key"], required=True)}
                _require(state["value"].get("log_head") in (journal.data["log_basis"].get("log_head"), log),
                         "The live log head changed after this log was frozen; preserve both records and reconcile.",
                         code="state_conflict", step="record and retire", outcome="unknown")
                changes, removals = _projection_changes(state, plan)
                changes["log_head"] = log
                edits, note_after = _state_edits(state, changes, removals)
                journal.data["prepared_state_edits"] = edits
                journal.data["prepared_state_after_sha256"] = _digest(note_after)
                journal.save()
            for edit in journal.data["prepared_state_edits"]:
                await exact_edit(journal, f"state field: {edit['field']}", runtime=runtime, target=plan["state"]["handle"],
                                 search=edit["search"], replacement=edit["replace"])
            await _project_state_title(journal, plan, runtime=runtime)
            _, final_note = await runtime.wf.read_note(plan["state"]["handle"])
            _record(final_note, plan["state"]["key"], required=True)
            journal.data["state_readback"] = {"handle": plan["state"]["handle"], "note_sha256": _digest(final_note)}
            journal.step("record and retire", "completed",
                         next_step="The record and state projection are complete; no native work was started by this primitive.")
            await publish_receipt(journal, runtime=runtime)
            return copy.deepcopy(journal.data)


def _carry_block(lines):
    return ("<!-- conductor-carry:start -->\n### Carried memory\n\n" + "\n".join(lines) +
            "\n<!-- conductor-carry:end -->\n") if lines else ""


def _entry_names_page(entry, page, tree):
    """True when a reads_forbidden entry names the submitted page itself: by its
    spelling, or by any handle in it that resolves to the page's node through
    the plan's own tree. Prose exclusions naming other material are delivered
    unchanged; a missing tree leaves the spelling drop alone."""
    if not isinstance(entry, str):
        return False
    if page in entry:
        return True
    if not tree:
        return False
    t = _Tree(tree)
    try:
        page_id = t.resolve(page)["id"]
    except BookkeepingError:
        return False
    for match in HANDLE.finditer(entry):
        try:
            if t.resolve(match.group())["id"] == page_id:
                return True
        except BookkeepingError:
            continue
    return False


# @beacon[
#   id=conductor-bookkeeping@project_socket,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Render the existing recipe with its checked input core and explicit carry; ordinary jobs reference the authored briefing while blind jobs receive the authored exclusion list whole minus an entry naming the mixed source itself, and never the mixed source identity.,
# ]
def project_socket(plan, job):
    """Mechanical instruction projection; the supplied briefing remains the only assignment.
    A blinded job's delivered dispatch keeps its authored reads_forbidden list; the one
    permitted difference is an entry naming the submitted page itself."""
    source = f"Assignment source: {plan['page']} §For the next seat. Read that section; it is the briefing, not a second account."
    text, dispatch = "", copy.deepcopy(job.get("dispatch"))
    if job["form"] == "full":
        if job["blinded"]:
            # §6.5: blindness subtracts, it never launders — the delivered blind
            # copy keeps the authored forbidden-read list whole and in order. The
            # one permitted difference: an entry naming the submitted page itself
            # is left out, because the socket must not cite the mixed source page;
            # the explicit check below still enforces exactly that.
            kept = [entry for entry in dispatch.get("reads_forbidden") or []
                    if not _entry_names_page(entry, plan["page"], plan.get("tree"))]
            if "reads_forbidden" in dispatch:
                dispatch["reads_forbidden"] = kept
        if not job["blinded"]:
            inputs = dispatch["inputs"]
            if not any(_input(v)["ap"] == plan["page"] for v in inputs):
                inputs.append({"ap": plan["page"], "how": "note", "sections": ["For the next seat"]})
        text = _fenced({"dispatch": dispatch}) + "\n" + REMINDER + "\n\n"
    if job["blinded"] or job["form"] == "quick":
        text += job["briefing"] + "\n\n"
    if not job["blinded"]:
        text += source + "\n\n"
    text += _carry_block(job.get("carry_lines", []))
    if job["blinded"]:
        # This is the existing explicit forbidden-handle check, not a prose sanitizer.
        forbidden = [plan["page"], *(job.get("dispatch") or {}).get("reads_forbidden", [])]
        for handle in forbidden:
            match = HANDLE.match(handle) if isinstance(handle, str) else None
            if match:
                # The declaration itself may name its forbidden target; no such target is
                # delivered as an input, provenance, briefing or carried lesson.
                body = job["briefing"] + "\n" + "\n".join(job.get("carry_lines", []))
                _require(match.group() not in body, "DISPATCH SCHEMA check 6: the blinded briefing or carry contains forbidden history.")
        _require(plan["page"] not in text, "DISPATCH SCHEMA check 6: the blind socket contains the mixed source page.")
    return text


def _is_support(plan, job, *, tree=None):
    """Use the supplied role/codebook row or an existing support row, never prompt prose.
    The existing-row check matches by resolved node identity through the plan's tree, so any
    valid spelling of the same socket finds its row; a resolution failure is not a match."""
    socket = plan["page"] if job["mode"] == "self" else None
    t = tree if tree is not None else (_Tree(plan["context"]["tree"]) if plan["context"].get("tree") else None)
    if any(_same_node(t, r.get("socket"), socket) for r in plan["state"]["value"].get("support", [])):
        return True
    role = (job.get("dispatch") or {}).get("role")
    if role:
        return role in {"PROMPT_AUTHOR", "TEST_ANALYST", "SUPPORT_PLANNER", "SPINE_PLANNER", "RECON"}
    compiled = job.get("compiled_start") or {}
    row = compiled.get("parsed", {}).get("row")
    return bool(row and row != plan["context"]["policy"].get("row") and row.split(".")[0] in
                {"PROMPT_AUTHOR", "TEST_ANALYST", "SUPPORT_PLANNER", "SPINE_PLANNER", "SURVEY", "PREPASS", "RECON_FALLBACK"})


def _assignment_projection(plan, sockets, *, final):
    """Project only named returned and next assignments by resolved socket identity, so one
    assignment keeps its one row under any valid spelling; never alter unrelated primary work."""
    state = copy.deepcopy(plan["state_plan"]["after" if final else "before_start"])
    t = _Tree(plan["context"]["tree"]) if plan["context"].get("tree") else None
    same = lambda a, b: _same_node(t, a, b)
    if plan["state"]["kind"] == "quick":
        support = state.get("support", [])
        for returned in plan["input"]["run"]["returned"]:
            matches = [r for r in support if same(r.get("socket"), returned["socket"])]
            for row in matches:
                if returned["disposition"] != "unchanged":
                    row["state"] = returned["disposition"]
            if returned["disposition"] == "resolved" and not matches and final:
                results = state.setdefault("results", [])
                if not any(same(value, returned["socket"]) for value in results):
                    results.append(returned["socket"])
                state["result"] = returned["socket"]
    for job in plan["jobs"]:
        if job["mode"] == "none" and not job.get("compiled_start"):
            continue
        compiled = job.get("compiled_start")
        socket = sockets.get(job["key"]) or compiled["parsed"]["series"]
        parsed = (compiled or {}).get("parsed", {})
        known = parsed.get("sid") if compiled and compiled["command"] == "seat.resume" else None
        status = "starting" if compiled else "dispatched"
        if plan["state"]["kind"] == "full":
            rows = state.setdefault("in_flight", [])
            row = next((r for r in rows if same(r.get("socket"), socket)), None)
            if row is None:
                row = {"socket": socket, "session_id": known}
                rows.append(row)
            row.update(role=(job.get("dispatch") or {}).get("role", parsed.get("row") or (
                "RELAY" if compiled and compiled["owner"] == "relay" else "QUICK_WORKER")),
                       agent=parsed.get("agent") or (job.get("dispatch") or {}).get("agent"),
                       since=state["updated"], status=status)
            if known:
                row["session_id"] = known
        elif _is_support(plan, job, tree=t):
            rows = state.setdefault("support", [])
            row = next((r for r in rows if same(r.get("socket"), socket)), None)
            if row is None:
                row = {"socket": socket, "session": known}
                rows.append(row)
            row.update(role=(job.get("dispatch") or {}).get("role") or parsed.get("row", "SUPPORT"), state=status)
        else:
            state["active_socket"] = socket
            state.setdefault("worker_sessions", [])
            state["state"] = "running"
    return state


def _flight_sequence(note, key):
    body, offset, _, mapping = _document(note, key)
    sequence = next((v for k, v in mapping.value if k.value == "in_flight"), None)
    _require(isinstance(sequence, yaml.SequenceNode), "The assignment list is not a sequence.", code="state_invalid")
    return body, offset, sequence


def _flight_edits(note, key, desired):
    """Keep unrelated row bytes and comments while changing exact assignment fields."""
    edits = []

    def apply(edit):
        nonlocal note
        edits.append(edit)
        note = _apply_edit(note, edit)

    current = _record(note, key, required=True).get("in_flight", [])
    _require(isinstance(current, list) and all(isinstance(row, dict) and row.get("socket") for row in current),
             "Every live assignment needs its existing socket.", code="state_invalid")
    _require(len({row["socket"] for row in current}) == len(current),
             "The live assignment list has duplicate sockets.", code="state_invalid")
    if not current or not desired:
        apply(_field_edit(note, key, "in_flight", desired))
        return edits, note
    desired_by_socket = {row["socket"]: row for row in desired}
    for row in current:
        if row["socket"] in desired_by_socket:
            continue
        body, offset, sequence = _flight_sequence(note, key)
        values = _record(note, key, required=True)["in_flight"]
        index = next(i for i, value in enumerate(values) if value["socket"] == row["socket"])
        node = sequence.value[index]
        if sequence.flow_style:
            start = node.start_mark.index if index == 0 else sequence.value[index - 1].end_mark.index
            end = sequence.value[index + 1].start_mark.index if index == 0 and len(values) > 1 else node.end_mark.index
        else:
            start = body.rfind("\n", 0, node.start_mark.index) + 1
            end = (body.rfind("\n", 0, sequence.value[index + 1].start_mark.index) + 1 if index + 1 < len(values)
                   else sequence.end_mark.index - sequence.end_mark.column)
        apply(_exact_edit(note, offset + start, offset + end, ""))
    for row in desired:
        values = _record(note, key, required=True).get("in_flight") or []
        previous = next((value for value in values if value["socket"] == row["socket"]), None)
        if previous is None:
            if not values:
                apply(_field_edit(note, key, "in_flight", [row]))
                continue
            body, offset, sequence = _flight_sequence(note, key)
            if sequence.flow_style:
                at = sequence.end_mark.index - 1
                text = ", " + yaml.safe_dump(row, sort_keys=False, allow_unicode=True, default_flow_style=True).strip()
            else:
                at = sequence.end_mark.index - sequence.end_mark.column
                dumped = yaml.safe_dump([row], sort_keys=False, allow_unicode=True)
                text = "".join(" " * sequence.start_mark.column + line + "\n" for line in dumped.splitlines())
                if at and body[at - 1] != "\n":
                    text = "\n" + text
            apply(_exact_edit(note, offset + at - 1, offset + at, body[at - 1:at] + text))
            continue
        for field, value in row.items():
            if field not in previous or previous[field] != value:
                apply(_field_edit(note, key, field, value, row_socket=row["socket"]))
        for field in previous.keys() - row.keys():
            apply(_field_edit(note, key, field, None, remove=True, row_socket=row["socket"]))
    _require(_record(note, key, required=True).get("in_flight") == desired,
             "The exact assignment edits did not produce the planned rows.", code="state_conflict")
    return edits, note


def _phase_state_edits(state, changes, removals):
    """P3 preserves assignment-row source text instead of serializing the entire list."""
    note, edits = state["note"], []
    for field in [*changes, *removals]:
        if field in changes and state["value"].get(field) == changes[field] and field in state["value"]:
            continue
        if field == "in_flight" and field in changes:
            generated, after = _flight_edits(note, state["key"], changes[field])
        else:
            generated = [_field_edit(note, state["key"], field, changes.get(field), remove=field in removals)]
            after = _apply_edit(note, generated[0])
        for index, edit in enumerate(generated):
            edit["field"] = field if index == 0 else f"{field} row {index + 1}"
            edits.append(edit)
        note = after
    _record(note, state["key"], required=True)
    return edits, note


# @beacon[
#   id=conductor-bookkeeping@_state_phase,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Plan one resumable phase of exact ConductorState field edits against the planning baseline and send them as one governed note_edits batch whose readback proves every field; the phase title stays its own keyed effect.,
# ]
async def _state_phase(journal, phase, desired, *, runtime, baseline=None):
    """Persist exact phase edits before effects as one governed batch write, preserving disjoint live fields on resume."""
    key = "state phase " + phase
    if journal.data.get(key, {}).get("completed"):
        return
    plan, target = journal.plan, journal.plan["state"]["handle"]
    saved = journal.data.get(key)
    if saved is None:
        name, note = await runtime.wf.read_note(target)
        live = _record(note, plan["state"]["key"], required=True)
        baseline = baseline if baseline is not None else plan["state_plan"]["before"]
        changes = {}
        for field, value in desired.items():
            if field in ("version", "updated") or value == baseline.get(field) and field in baseline:
                continue
            _require(live.get(field) in (baseline.get(field), value),
                     f"The live owned field {field} changed after planning; preserve it and reconcile.",
                     code="state_conflict", step=phase, outcome="unknown")
            changes[field] = copy.deepcopy(value)
        removals = list(baseline.keys() - desired.keys())
        for field in removals:
            _require(field not in live or live[field] == baseline[field],
                     f"The retired field {field} changed after planning.", code="state_conflict", step=phase, outcome="unknown")
        changes.update(version=int(live.get("version", 0)) + 1, updated=_clock(runtime))
        state = {**plan["state"], "name": name, "note": note, "value": live}
        edits, after = _phase_state_edits(state, changes, [f for f in removals if f in live])
        saved = journal.data[key] = {"edits": edits, "after_sha256": _digest(after), "completed": False,
                                     "basis_sha256": _digest(note), "before_value": copy.deepcopy(live),
                                     "after_value": _record(after, plan["state"]["key"], required=True)}
        journal.save()
    if saved["edits"]:
        await batch_state_edits(journal, phase, runtime=runtime, target=target, saved=saved)
    # Each phase's title is its own resumable effect, never P2's already-completed title.
    title_effect = "state title " + phase
    name, note = await runtime.wf.read_note(target)
    if plan["state"]["kind"] == "full":
        title = _state_title(name, _record(note, plan["state"]["key"], required=True))
        stored = journal.data["effects"].get(title_effect)
        if stored:
            title = stored["params"]["name"]
        if stored or title != _ordinary(name):
            async def verify(effect):
                actual, _ = await runtime.wf.read_note(target)
                _require(_ordinary(actual) == title, "The state title readback differs.", step=phase, outcome="unknown")
                return {"target": target, "readback": {"name": actual}}
            async def reconcile(effect):
                actual, _ = await runtime.wf.read_note(target)
                return {"target": target, "readback": {"name": actual}} if _ordinary(actual) == title else None
            await keyed_effect(journal, title_effect, runtime=runtime, family="node", verb="edit",
                               params={"node_handle": target, "name": title}, verify=verify, reconcile=reconcile)
    journal.data[key]["completed"] = True
    journal.save()


async def _self_carry(journal, job, *, runtime):
    name = "self carry " + job["key"]
    stored = journal.data["effects"].get(name)
    if stored:
        params = stored["params"]
        await exact_edit(journal, name, runtime=runtime, target=journal.plan["page"],
                         search=params["note_search"], replacement=params["note_replace"])
        return
    _, note = await runtime.wf.read_note(journal.plan["page"])
    block = _carry_block(job.get("carry_lines", []))
    old = re.search(r"<!-- conductor-carry:start -->.*?<!-- conductor-carry:end -->\n?", note, re.S)
    if old:
        search, replacement = old.group(), block
    elif block:
        search, replacement = "## If it happens again", block + "\n## If it happens again"
    else:
        return
    if search != replacement:
        await exact_edit(journal, name, runtime=runtime, target=journal.plan["page"], search=search, replacement=replacement)


async def _step_sockets(journal, *, runtime):
    plan = journal.plan
    journal.data["produce"].setdefault("sockets", {})
    journal.save()
    for job in plan["jobs"]:
        key = job["key"]
        if job["mode"] == "none" or key in journal.data["produce"]["sockets"]:
            continue
        if job["mode"] == "self":
            await _self_carry(journal, job, runtime=runtime)
            socket = plan["page"]
        elif job["mode"] == "existing":
            # U2 §6.3: adopt the pre-made socket exactly. No second socket is
            # created, its note is never rewritten or briefed, and the mixed
            # return page is not copied into it.
            socket = job["handle"]
        else:
            socket = await capture_artifact(journal, "socket " + key, runtime=runtime, parent=job["parent"],
                                            title=job["title"],
                                            content=project_socket({"page": plan["page"], "tree": plan["context"]["tree"]}, job),
                                            tags=job["tags"], record_kind=job.get("record_kind", "socket"))
            if job["node_type"] == "dock":
                await keyed_effect(journal, "socket dock " + key, runtime=runtime, family="anchor", verb="dock.promote",
                                   params={"node_handle": socket})
        journal.data["produce"]["sockets"][key] = socket
        journal.save()


# @beacon[
#   id=conductor-bookkeeping@_step_record,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Capture the immutable Conductor log beneath the bounded history Dock, freeze it, and record the human child and pointer; under SQLite authority no legacy state-phase write runs.,
# ]
async def _step_record(journal, *, runtime):
    plan = journal.plan
    if "step log basis" not in journal.data:
        _, live = await runtime.wf.read_note(plan["state"]["handle"])
        journal.data["step log basis"] = _record(live, plan["state"]["key"], required=True)
        journal.save()
    content = journal.data["effects"].get("step log capture", {}).get("params", {}).get("content") or log_note(
        plan, journal, basis=journal.data["step log basis"])
    log = await capture_artifact(journal, "step log capture", runtime=runtime,
                                 parent=journal.data.get("produce", {}).get("history_dock") or plan["program"],
                                 title=f"Conductor log · {journal.operation}", content=content)
    journal.data["produce"]["log"] = log
    journal.save()
    await _freeze_artifact(journal, "step log freeze", runtime=runtime, target=log, source=plan["page"])
    after = _assignment_projection(plan, journal.data["produce"]["sockets"], final=True)
    after["log_head"] = log
    before = _assignment_projection(plan, journal.data["produce"]["sockets"], final=False)
    if not journal.data.get("sqlite_authority"):
        await _state_phase(journal, "record and human", after, runtime=runtime, baseline=before)
    human = await capture_artifact(
        journal, "human capture", runtime=runtime, parent=plan["page"],
        title="🗣️ For the human · " + _ordinary(plan["page_name"]),
        content=plan["input"]["sections"]["For the human"] + f"\n\nFull record → {plan['page']}\n", tags=["prog-human"],
        record_kind="human")
    journal.data["produce"]["human"] = human
    journal.save()
    name = "human pointer"
    stored = journal.data["effects"].get(name)
    _, live = await runtime.wf.read_note(plan["page"])
    pointer = f"For the human → {human}\n\n"
    if stored:
        params = stored["params"]
        await exact_edit(journal, name, runtime=runtime, target=plan["page"],
                         search=params["note_search"], replacement=params["note_replace"])
    elif pointer not in live:
        first_body = live.index("## What came back")
        previous = list(re.finditer(r"^For the human → [^\n]+\n(?:\n)?", live[:first_body], re.M))
        search = previous[-1].group() if previous else "## What came back"
        replacement = pointer if previous else pointer + "## What came back"
        await exact_edit(journal, name, runtime=runtime, target=plan["page"],
                         search=search, replacement=replacement)


# @beacon[
#   id=conductor-bookkeeping@_record_start_id,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Publish a native start receipt's exact session or series id into authored state immediately and into its open prog_conductor_items in_flight row (a missing quick/support row is a no-op); keep full-program rows starting until the accepted start batch settles and use the existing verified state phase without resending work.,
# ]
async def _record_start_id(journal, job, receipt, *, runtime):
    target = receipt.get("target")
    if not target:
        return
    plan = journal.plan
    socket = (journal.data.get("produce") or {}).get("sockets", {}).get(job["key"])
    if journal.data.get("sqlite_authority"):
        journal.data.setdefault("start_ids", {})[job["key"]] = target
        journal.save()
        if isinstance(socket, str) and socket:
            running = receipt.get("status") == "running" and journal.data.get("starts_settled", False)
            payload = {"session_id": target, "status": "running" if running else "starting"}
            if receipt.get("kind") == "relay":
                payload["series"] = target
            async with journal.mutating_program():
                _runtime_bookkeeping(runtime).update_item(
                    journal.program, "in_flight", socket, session_id=target, payload_updates=payload)
        return
    t = _Tree(plan["context"]["tree"]) if plan["context"].get("tree") else None
    same = lambda a, b: _same_node(t, a, b)
    _, note = await runtime.wf.read_note(plan["state"]["handle"])
    live = _record(note, plan["state"]["key"], required=True)
    after = copy.deepcopy(live)
    socket = journal.data["produce"]["sockets"].get(job["key"]) or job["compiled_start"]["parsed"]["series"]
    # Publish every id immediately. The batch's running marks settle together after
    # its authored starts have been attempted, including a partial fan-out failure.
    running = receipt["status"] == "running" and journal.data.get("starts_settled", False)
    if plan["state"]["kind"] == "full":
        row = next(r for r in after["in_flight"] if same(r["socket"], socket))
        row["series" if receipt.get("kind") == "relay" else "session_id"] = target
        row["status"] = "running" if running else "starting"
    elif _is_support(plan, job, tree=t):
        row = next(r for r in after["support"] if same(r["socket"], socket))
        row.update(session=target, state="running" if running else "starting")
    else:
        if target not in after["worker_sessions"]:
            after["worker_sessions"].append(target)
    # A recovered acceptance can advance an earlier starting receipt, but never resend.
    phase = "start id " + job["key"] + (" accepted" if running else " known")
    await _state_phase(journal, phase, after, runtime=runtime, baseline=live)


async def _start_job(journal, job, *, runtime):
    key, plan = job["key"], journal.plan
    starts = journal.data.setdefault("starts", {})
    receipt = starts.get(key)
    refs = {"program": plan["program"], "page": plan["page"]}
    if key in journal.data["produce"]["sockets"]:
        refs["socket"] = journal.data["produce"]["sockets"][key]
    compiled = compile_start(
        next((s for s in (plan["input"]["run"]["start"] if isinstance(plan["input"]["run"]["start"], list) else
                         [plan["input"]["run"]["start"]]) if s and s.get("job", "main") == key), None),
        refs)
    if receipt is None:
        await _checkpoint(runtime, "before native intent", key, journal)
        receipt = starts[key] = {"status": "in progress", "compiled": compiled, "kind": compiled["owner"],
                                 "program": journal.program,
                                 "target": compiled["parsed"].get("sid") if compiled["verb"] == "resume" else None}
        if compiled["owner"] == "seat" and compiled["verb"] == "resume":
            # The resume's prior-input witness travels with the intent: one journal write
            # carries both, so no journal state ever holds the intent without its witness.
            # A read that fails is recorded as unknown, distinct from no earlier input.
            reader = getattr(runtime, "_latest_input", None)
            if reader is None:
                receipt.update(prior_input=None, prior_input_read=False,
                               prior_input_error="no prior-input reader")
            else:
                try:
                    receipt["prior_input"] = await _await(reader(compiled["parsed"]["sid"]))
                    receipt["prior_input_read"] = True
                except Exception as error:
                    receipt.update(prior_input=None, prior_input_read=False, prior_input_error=str(error))
        journal.save()
        await _checkpoint(runtime, "after native intent", key, journal)
        try:
            result = await _await(runtime.start(compiled, journal=journal, job=job))
            receipt.update(result)
            journal.save()
            await _checkpoint(runtime, "after native acknowledgement", key, journal)
        except Exception as error:
            receipt.update(status="unknown", error=str(error))
            journal.save()
    if receipt["status"] != "running":
        reconcile = getattr(runtime, "reconcile_start", None)
        proof = await _await(reconcile(compiled, journal=journal, job=job, receipt=receipt)) if reconcile else None
        if proof:
            # Persist factual id/send evidence even when the first reply was lost.
            receipt.update(proof)
            journal.save()
        await _record_start_id(journal, job, receipt, runtime=runtime)
        if receipt["status"] != "running":
            # The owner's raw refusal stays visible: it reaches the stored receipt's pending
            # start message and the printed "Unfinished effect" line; status stays unknown.
            message = receipt.get("error") or "The native start needs reconciliation; no replacement was launched."
            output = receipt.get("output")
            if output:
                lines = output.splitlines()
                if len(lines) > 40:
                    output = "\n".join(lines[-40:]) + f"\n[full owner output: {receipt.get('output_path')}]"
                message += f"\nOwner output (raw exit {receipt.get('raw_exit')}):\n{output}"
            raise BookkeepingError(message, step="start " + key, code="native_start",
                                   outcome="unknown" if receipt["status"] != "failed" else "failed")
    await _record_start_id(journal, job, receipt, runtime=runtime)
    # The start is established and recorded: its own pending entry is settled, and a bare
    # "start" entry an older journal left for it is settled with it.
    journal.recovered("start " + key)
    journal.recovered("start")
    return journal.data["starts"][key]


# @beacon[
#   id=conductor-bookkeeping@observe_return,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Append complete consumer-shaped return observations under a short lock preserving stable completion clocks identities and paid-call unions; no launch classification or model wake is authorized by this projection.,
# ]
def observe_return(observation: dict, *, observation_file: str) -> dict:
    """Append a full factual episode/update, retaining known facts and its first clock."""
    value = copy.deepcopy(observation)
    _mapping(value, "return observation")
    for key in ("program", "return_id", "returned_at", "kind"):
        _text(value.get(key), "return observation " + key)
    _require(value["kind"] in ("seat", "relay", "in_series_piece_check"), "The observation needs an established completion kind.")
    _text(value.get("series" if value["kind"] == "relay" else "target_session"), "The actual return target")
    if value["kind"] == "in_series_piece_check":
        _text(value.get("series"), "The proved piece-check series")
    _require(value.get("handler", "Conductor") in ("Conductor", "fork", "script"), "The observation handler is invalid.")
    if value.get("handler") == "fork":
        _text(value.get("fork_session"), "The actual fork handler")
    if value.get("handler") == "script":
        _require(not any(key in value for key in ("base_session", "fork_session", "input_id", "base_call_ids", "fork_call_ids")),
                 "A script-only observation has no paid-call identities.")
    path = Path(observation_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            raw = path.read_bytes() if path.exists() else b""
            complete = raw[:raw.rfind(b"\n") + 1]
            tail = raw[len(complete):]
            rows = [json.loads(line) for line in complete.splitlines() if line]
            previous = next((r for r in reversed(rows) if r["return_id"] == value["return_id"]), {})
            for key in ("program", "kind", "target_session", "series"):
                if key in previous and key in value:
                    _require(value[key] == previous[key], f"The stable return id changed its {key}.")
            merged = {**previous, **value}
            if previous:
                merged["returned_at"] = previous["returned_at"]
                if previous.get("handled_at") and not value.get("handled_at"):
                    for key in ("handler", "base_session", "fork_session", "input_id", "handled_at"):
                        if key in previous:
                            merged[key] = previous[key]
            for key in ("base_call_ids", "fork_call_ids"):
                if key in previous or key in value:
                    merged[key] = list(dict.fromkeys([*previous.get(key, []), *value.get(key, [])]))
            payload = (_json(merged) + "\n").encode("utf-8")
            if tail:
                _require(payload.startswith(tail), "The incomplete observation line needs its exact durable journal record.",
                         code="observation_pending", step="observations")
            with path.open("r+b" if path.exists() else "w+b") as stream:
                stream.seek(len(complete))
                if tail:
                    stream.truncate()
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
                stream.seek(len(complete))
                _require(stream.read() == payload, "The return observation append readback differs.", step="observations")
            return merged
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _observation_status(journal):
    records = journal.data.get("observation_records", {})
    limitations = []
    for message in journal.data.get("observation_limitations", []):
        repaired = next((key for key, row in records.items() if row.get("published") and
                         message.startswith(f"Return observation {key} is pending:")), None)
        limitations.append(f"Repaired return observation {repaired} after its earlier publication failure."
                           if repaired else message)
    return {"path": str(journal.observation_file),
            "ids": list(dict.fromkeys(r["value"]["return_id"] for r in records.values() if r.get("published"))),
            "pending": [key for key, row in records.items() if not row.get("published")],
            "limitations": limitations}


async def _flush_observations(journal):
    # Publishing evidence is deliberately outside the domain-effect failure path.
    records = journal.data.get("observation_records", {})
    failed = []
    for key, row in records.items():
        try:
            merged = await asyncio.to_thread(observe_return, row["value"], observation_file=str(journal.observation_file))
            row.update(value=merged, published=True, error=None)
        except Exception as error:
            failed.append(key)
            row.update(published=False, error=str(error))
            limitation = f"Return observation {key} is pending: {error}"
            if limitation not in journal.data.setdefault("observation_limitations", []):
                journal.data["observation_limitations"].append(limitation)
        journal.save()
    # A later durable record can repair a torn tail that an earlier update did
    # not own. Finish those deferred earlier appends after that proven repair.
    if failed and any(row.get("published") for row in records.values()):
        for key in failed:
            row = records[key]
            try:
                merged = await asyncio.to_thread(observe_return, row["value"], observation_file=str(journal.observation_file))
                row.update(value=merged, published=True, error=None)
            except Exception:
                pass
        journal.save()
    journal.data["observations"] = _observation_status(journal)
    journal.save()


async def _incoming_observations(journal, *, runtime):
    plan = journal.plan
    for index, returned in enumerate(plan["input"]["run"]["returned"]):
        key = "incoming " + str(index)
        records = journal.data.setdefault("observation_records", {})
        if key in records:
            continue
        try:
            value = copy.deepcopy(returned.get("observation"))
            if value is None:
                hook = getattr(runtime, "returned_observation", None)
                value = await _await(hook(returned, plan=plan)) if hook else None
            if value:
                producer = plan["input"]["run"]["producer"]
                value["program"] = journal.program
                value.setdefault("handler", "fork" if producer["kind"] == "fork" else "Conductor")
                value.setdefault("base_session", producer.get("base_session") or producer["session"])
                if producer["kind"] == "fork":
                    value["handler"], value["fork_session"] = "fork", producer["session"]
                records[key] = {"value": value, "published": False}
            else:
                journal.data.setdefault("observation_limitations", []).append(
                    f"The completion episode for {returned['socket']} is unavailable; no return was fabricated.")
        except Exception as error:
            journal.data.setdefault("observation_limitations", []).append(f"The incoming episode is unavailable: {error}")
        journal.save()
    await _flush_observations(journal)


async def _handling_observations(journal, *, runtime):
    if "handled_at" not in journal.data:
        journal.data["handled_at"] = _clock(runtime)
        journal.save()
    join = {}
    hook = getattr(runtime, "handler_join", None)
    if hook:
        try:
            join = await _await(hook(journal.plan["input"]["run"]["producer"])) or {}
        except Exception as error:
            journal.data.setdefault("observation_limitations", []).append(f"The paid-call join is unavailable: {error}")
    if not join.get("input_id") and not join.get("base_call_ids") and not join.get("fork_call_ids"):
        message = "The native handling input and ledger call join are unavailable; paid calls were not measured as zero."
        if message not in journal.data.setdefault("observation_limitations", []):
            journal.data["observation_limitations"].append(message)
    size = {k: journal.data[k] for k in ("state_handle", "state_bytes_after", "state_bytes_basis", "state_bytes_measured_at")}
    for key, row in list(journal.data.get("observation_records", {}).items()):
        if key.startswith("incoming "):
            journal.data["observation_records"].setdefault("handled " + key, {
                "value": {**row["value"], **join, **size, "handled_at": journal.data["handled_at"]}, "published": False})
    journal.save()
    await _flush_observations(journal)


def _wait_target(journal, job, max_s):
    receipt = journal.data.get("starts", {}).get(job["key"], {})
    if not receipt.get("target"):
        return None
    from published_source import stable_entry
    kind = receipt.get("kind", "seat")
    bound = _wait_bound(job["compiled_start"], max_s)
    words = ["bash", str(stable_entry("scripts/oc.sh", origin=__file__)), "relay" if kind == "relay" else "seat", "wait"]
    words += ["--series", receipt["target"]] if kind == "relay" else [receipt["target"]]
    words += ["--max", str(bound)]
    return {"job": job["key"], "kind": kind, "target": receipt["target"], "max_s": bound,
            "rearm": shlex.join(words), "start": copy.deepcopy(receipt)}


def _return_arm_request(journal, max_s):
    """U2 §5.2/§6.3's arming request: the stored U1 identity, exact targets and opaque slots."""
    plan = journal.plan
    targets = []
    for job in plan["jobs"]:
        receipt = journal.data.get("starts", {}).get(job["key"], {})
        if not receipt.get("target"):
            continue
        kind = receipt.get("kind", "seat")
        target = {"job": job["key"], "label": "job:" + job["key"], "kind": kind,
                  "socket": journal.data["produce"]["sockets"].get(job["key"])}
        target["series" if kind == "relay" else "session"] = receipt["target"]
        if job.get("compiled_start"):
            target["max_s"] = _wait_bound(job["compiled_start"], max_s)
        targets.append(target)
    return {"schema_version": 1, "program": journal.program, "page": plan["page"],
            "operation": journal.operation, "input_sha256": journal.input_sha256,
            "targets": targets, "then": plan.get("then"), "on_return": plan.get("on_return")}


async def _step_wait(journal, *, runtime, max_s):
    plan = journal.plan
    journal.data.setdefault("wait_owner", "caller")
    # U2 §6.3: an adopted stage-2 operation arms all its exact targets through the
    # return loop's owner; only an acknowledged arming omits the old caller-owned
    # wait, and an arming failure retains every bounded observer with its re-arm.
    enabled = getattr(runtime, "return_loop_enabled", None)
    if enabled is not None and await _await(enabled(plan["program"])):
        try:
            armed = await _await(runtime.arm_returns(_return_arm_request(journal, max_s)))
        except Exception as error:
            armed = {"armed": False, "reason": f"The return loop's owner could not be consulted: {error}"}
        if isinstance(armed, dict) and armed.get("armed"):
            journal.data["wait_owner"] = armed.get("owner", "return loop")
            journal.data["waits"] = {"owner": journal.data["wait_owner"], "watches": armed.get("watches", []),
                                     "observed": [], "remaining": [],
                                     "note": "Custody was acknowledged by the return loop; "
                                             "no completion has yet been observed."}
            journal.step("wait", "completed")
            journal.save()
            return
        journal.data["arming_failure"] = armed if isinstance(armed, dict) else {"armed": False, "reason": str(armed)}
        journal.save()
    targets = [value for job in journal.plan["jobs"] if job.get("compiled_start") and
               (value := _wait_target(journal, job, max_s))]
    if not targets:
        journal.data["waits"] = {"observed": [], "remaining": []}
        journal.step("wait", "completed")
        return
    journal.step("wait", "in progress")
    async def one(target):
        try:
            result = await _await(runtime.wait(target["target"], kind=target["kind"], max_s=target["max_s"], start=target["start"]))
        except Exception as error:
            result = {"raw_exit": 5, "output": str(error)}
        return {**{k: v for k, v in target.items() if k != "start"}, **result}
    tasks = {asyncio.create_task(one(t)): t for t in targets}
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    winner = next(task for task in tasks if task in done)
    observed = [winner.result()]
    others = [task for task in tasks if task is not winner]
    remaining = [{k: v for k, v in tasks[task].items() if k != "start"} for task in others]
    for task in others:
        task.cancel()  # Only the bounded observation stops; no worker is signalled.
    await asyncio.gather(*others, return_exceptions=True)
    journal.data["waits"] = {"observed": observed, "remaining": remaining}
    producer = journal.plan["input"]["run"]["producer"]
    for value in observed:
        if value.get("observation"):
            observation = copy.deepcopy(value["observation"])
            observation.update(program=journal.program)
            observation.setdefault("handler", "Conductor")
            observation.setdefault("base_session", producer.get("base_session") or producer["session"])
            key = "wait " + observation["return_id"]
            journal.data.setdefault("observation_records", {}).setdefault(key, {"value": observation, "published": False})
        elif value["raw_exit"] not in (2, 5):
            limitation = f"The wait on {value['target']} returned raw exit {value['raw_exit']}, but its completion episode is unavailable."
            if limitation not in journal.data.setdefault("observation_limitations", []):
                journal.data["observation_limitations"].append(limitation)
    journal.save()
    await _flush_observations(journal)
    journal.step("wait", "completed")


def _step_outcome(journal):
    """One rule (Desk-134 DR-20261204-127 · X1 and Ledger U1-C2-R3-H1): a step is
    `completed` only when every step of the plan completed and the pass journaled no
    failure; such a pass settles every pending entry an earlier pass left, under any
    name (the settle half lives in execute_step's final else). Pending entries still
    decide unknown and failed first, and the wait codes still decide their own
    outcomes; the plain fall-through additionally requires the plan's last step
    (`wait`) to have completed. The plan's steps run in order, so an unfinished `wait`
    row means some step never ran, however empty the pending list is: a publication
    that settled its own earlier failure must not seal `completed` over steps that
    never ran. A native start reconciled with conclusive evidence journals no failure
    and completes its pass as before."""
    if journal.data.get("pending"):
        return "unknown" if any(p["outcome"] == "unknown" for p in journal.data["pending"].values()) else "failed"
    codes = [r["raw_exit"] for r in journal.data.get("waits", {}).get("observed", [])]
    if 5 in codes:
        return "observation unknown"
    if 2 in codes:
        return "still running"
    if any(code != 0 for code in codes):
        return "failed"
    if journal.data.get("steps", {}).get("wait", {}).get("status") != "completed":
        return "in progress"
    return "completed"


# @beacon[
#   id=conductor-bookkeeping@_saved_step,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Match a stored step by its journal identity before reading any input; return a finished receipt directly and load a full plan only for an unfinished operation. Worker-filled pages and resolved instruction aliases retain the same operation.,
# ]
def _journal_key_for(program, directory_name):
    """One operation's journal key: the program core and the operation's own directory name."""
    core = re.search(r"\[ap:([A-Za-z0-9]+)\]", str(program or ""))
    return f"{core[1].upper()}:{directory_name}" if core else None


def _finished_at_value(raw):
    """One disk journal's finished stamp as epoch seconds; None when absent or unreadable."""
    if isinstance(raw, (int, float)):
        return float(raw)
    if raw:
        try:
            return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


async def _guard_saved_journal(journal_key, plan, runtime):
    """Refuse an abandoned journal and reconcile a disk-finished one SQLite still holds open.

    The pre-check runs before any disk plan executes, so a refused operation has zero Workflowy
    and zero native effects; the reconcile only flips the row's own terminal outcome."""
    if not journal_key or not _engine_backed(runtime):
        return
    bookkeeping = _runtime_bookkeeping(runtime)
    store = _runtime_store(runtime)
    try:
        row = bookkeeping.get_journal(store, journal_key)
    except Exception:
        return
    if row is None:
        return
    outcome = str(row.get("outcome") or "")
    if outcome == "abandoned":
        raise BookkeepingError(
            f"The operation journal {journal_key} was abandoned; it is never executed or revived.",
            code="journal_abandoned", step="receipt", outcome="failed")
    if outcome == "completed" or not _operation_finished(plan):
        return
    data = plan
    program = data.get("program") or ""
    if not program:
        return
    summary = {key: copy.deepcopy(value) for key, value in data.items() if key in (
        "operation", "kind", "identity", "instruction", "steps", "effects", "next", "observations",
        "recorded_at", "outcome")}
    summary.setdefault("outcome", data.get("outcome"))
    journal_path = str(data.get("journal") or (Path(str(row.get("journal_path") or "")) if row.get("journal_path") else ""))
    bookkeeping.record_journal(
        journal_key=journal_key, program=program, operation_id=str(data.get("operation") or ""),
        kind=data.get("kind") or "step", instruction_ref=data.get("instruction"),
        input_sha256=str(data.get("input_sha256") or row.get("input_sha256") or _digest("")), input_bytes=0,
        outcome="completed",
        receipt_ap=(data.get("produce") or {}).get("receipt"), journal_dir=str(Path(journal_path).parent)
        if journal_path else None, journal_path=journal_path or str(row.get("journal_path") or "journal.json"),
        summary=summary, finished_at=_finished_at_value(data.get("finished_at")))


async def _saved_step(page, *, runtime):
    """Read the journal first: a finished receipt needs neither input nor an executor."""
    _, note = await runtime.wf.read_note(page)
    run = _record(note, "run")
    directory = Path(getattr(runtime, "journal_directory", None) or
                     Path.home() / ".local/state/opencode-companion/conductor-bookkeeping")
    candidates, keys = [], []
    identity = None
    for path in directory.glob("*/*/input.json") if directory.exists() else ():
        saved = None
        try:
            data = json.loads(path.with_name("journal.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            # An interruption between the accepted input and the first journal
            # leaves no effects, but still retains that exact submitted snapshot.
            saved = json.loads(path.read_text(encoding="utf-8"))
            plan = saved["plan"]
            data = {"kind": plan["kind"], "operation": saved["identity"][2],
                    "identity": saved["identity"], "instruction": plan.get("page")}
        if data["kind"] != "step" or run and data["operation"] != run.get("id"):
            continue
        if data["instruction"] != page:
            if identity is None:
                try:
                    identity = await _resolve_reference(runtime, page)
                except BookkeepingError:
                    identity = {}
            if data["identity"][1] not in (identity.get("uuid"), identity.get("id")):
                continue
        candidates.append(data if _operation_finished(data) else
                          (saved or json.loads(path.read_text(encoding="utf-8")))["plan"])
        plan = candidates[-1]
        keys.append(_journal_key_for(data.get("program") or plan.get("program"), path.parent.name))
    _require(len(candidates) <= 1, "The filled page names several operations; retain its Run id to select the continuation.",
             code="input_conflict", step="receipt")
    if not candidates:
        return None
    await _guard_saved_journal(keys[0], candidates[0], runtime)
    return candidates[0]


async def _cleanup_superseded_root_stub(plan, runtime) -> None:
    """Strip a superseded root policy stub once a distinct StageConfiguration is the live authority (best effort)."""
    state = plan.get("state") or {}
    if state.get("kind") != "full":
        return
    stage_config = (state.get("value") or {}).get("stage_configuration")
    if not stage_config:
        return
    from oc_common import ap_core
    program = plan["program"]
    config = ap_core(str(stage_config))
    if not config or config == ap_core(program):
        return
    context = plan.get("context") or {}
    if context.get("policy_source") != "stage_config" or ap_core(str(context.get("stage_config_handle") or "")) != config:
        return
    import oc_policy
    try:
        await oc_policy.cleanup_superseded_root_stub(runtime.wf, program, str(stage_config))
    except Exception as error:  # noqa: BLE001 — the operation's receipt stands; the keeper retries the stub
        print(f"⚠️ the superseded root policy stub waits for the keeper: {' '.join(str(error).split())[:160]}",
              file=sys.stderr)

def _journal_key(journal):
    core = re.search(r"\[ap:([A-Za-z0-9]+)\]", journal.program)
    _require(core is not None, "The program needs an AP identity for bookkeeping.", code="state_invalid")
    return f"{core[1].upper()}:{journal.directory.name}"


def _require_execution_store(runtime):
    """Fail closed before cutover for the engine-backed runtime; bare test doubles keep their legacy seam."""
    if not _engine_backed(runtime):
        return
    _runtime_bookkeeping(runtime).require_migrated()


def _baton_items(baton):
    return [row for kind in ("in_flight", "wait", "scope_entry", "unreviewed_arrival")
            for row in (baton or {}).get("items", {}).get(kind, [])]


def _iso_utc(value):
    """One epoch-seconds stamp as the UTC ISO-8601 text the state readers compare."""
    if isinstance(value, str):
        return value
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OSError):
        return None


def _baton_state_value(baton):
    """The planner's unabridged state value, straight from the SQLite baton and its open items.

    Never parsed from ``render_conductor_state``: that text is the bounded display mirror only,
    so a capped ``next_step``/``next_reads`` or a ``{count, newest}`` arrivals summary never
    flows back into SQLite through a later step or hand-off."""
    extra = {key: copy.deepcopy(value) for key, value in (baton.get("state_extra") or {}).items()
             if key not in ("truncated", "baton_cmd")}
    schema_version = extra.pop("schema_version", 1)
    items = (baton or {}).get("items") or {}
    in_flight = []
    for row in items.get("in_flight", []):
        payload = dict(row.get("payload") or {})
        in_flight.append({
            **payload,
            "socket": row.get("socket_ap") or payload.get("socket"),
            "session_id": row.get("session_id") or payload.get("session_id"),
            "status": payload.get("status") if payload.get("status") is not None else row.get("status"),
        })
    waits = [dict(row.get("payload") or {}) for row in items.get("wait", [])]
    scopes = []
    for row in items.get("scope_entry", []):
        handle = (row.get("payload") or {}).get("handle") or row.get("item_key")
        if isinstance(handle, str):
            scopes.append(handle)
    arrivals = [dict(row.get("payload") or {}) for row in items.get("unreviewed_arrival", [])]
    value = dict(extra)
    value.update({
        "schema_version": int(schema_version or 1),
        "version": int(baton.get("version") or 1),
        "updated": _iso_utc(baton.get("updated_at")),
        "history_dock": baton.get("history_dock_ap"),
        "log_head": baton.get("log_head_ap"),
        "next_step": baton.get("next_step"),
        "next_reads": list(baton.get("next_reads") or []),
        "in_flight": in_flight,
        "waits": waits,
        "active_scopes": scopes,
        "unreviewed_arrivals": arrivals,
    })
    pending = baton.get("pending_halt")
    if isinstance(pending, dict):
        value["pending_halt"] = pending
    if baton.get("handoff_active"):
        value["handoff_status"] = {
            "active": True,
            "reason": baton.get("handoff_reason"),
            "predecessor_n": baton.get("handoff_predecessor_n"),
            "successor_n": baton.get("handoff_successor_n"),
            "stopped_at": _iso_utc(baton.get("handoff_stopped_at")),
        }
    return value


def _phase2_extra(desired):
    skip = {"schema_version", "version", "updated", "history_dock", "log_head", "pending_halt",
            "next_step", "next_reads", "in_flight", "waits", "active_scopes", "unreviewed_arrivals",
            "handoff_status", "handoff", "truncated", "baton_cmd"}
    return {key: copy.deepcopy(value) for key, value in (desired or {}).items() if key not in skip}


def _wait_item_key(wait, index=None):
    """One wait's canonical item key, from the one keying module (`engine.prog.bookkeeping`)."""
    from engine.prog.bookkeeping import wait_item_key
    return wait_item_key(wait, index)


def _arrival_item_key(arrival, index=0):
    """One unreviewed arrival's canonical item key, from the one keying module."""
    from engine.prog.bookkeeping import arrival_item_key
    return arrival_item_key(arrival, index)


def _open_baton_keys(bookkeeping, runtime, program):
    """The live baton's open ``wait``/``unreviewed_arrival`` keys, so a commit settles any it does not restate."""
    from engine.prog.bookkeeping import ProgNotMigrated
    try:
        baton = bookkeeping.get_baton(_runtime_store(runtime), program)
    except ProgNotMigrated:      # pre-cutover: no baton exists, so no carried key to settle
        return {}
    if not baton:
        return {}
    items = baton.get("items") or {}
    return {kind: {row["item_key"] for row in items.get(kind, []) if row.get("status") == "open"}
            for kind in ("wait", "unreviewed_arrival")}


def _phase2_items(desired, previous, *, previous_open_keys=None):
    upserts, settles = [], []
    current = {row.get("socket"): row for row in (previous.get("in_flight") or [])
               if isinstance(row, dict) and isinstance(row.get("socket"), str)}
    wanted = {}
    for row in desired.get("in_flight") or []:
        socket = row.get("socket") if isinstance(row, dict) else None
        if not isinstance(socket, str) or not HANDLE.fullmatch(socket):
            continue
        wanted[socket] = row
        upserts.append({"item_kind": "in_flight", "item_key": socket, "socket_ap": socket,
                        "session_id": row.get("session_id"), "status": "open",
                        "payload": copy.deepcopy(row)})
    settles.extend(("in_flight", socket) for socket in sorted(current.keys() - wanted.keys()))
    previous_scopes = {handle for handle in (previous.get("active_scopes") or []) if isinstance(handle, str)}
    wanted_scopes = {handle for handle in (desired.get("active_scopes") or []) if isinstance(handle, str)}
    upserts.extend({"item_kind": "scope_entry", "item_key": handle, "status": "open",
                    "payload": {"handle": handle}} for handle in sorted(wanted_scopes))
    settles.extend(("scope_entry", handle) for handle in sorted(previous_scopes - wanted_scopes))
    # The waits and unreviewed arrivals are items too: a step carries them forward from the state
    # projection (its run authors none), and a hand-off replaces them with the baton it authors,
    # so anything absent from the new desired set is settled — never silently kept or dropped.
    # ``previous_open_keys`` adds the keys the live baton still holds open under a spelling the
    # desired set no longer derives (a migrated legacy key): those settle too.
    previous_waits = {}
    for index, row in enumerate(previous.get("waits") or []):
        key = _wait_item_key(row, index)
        if key:
            previous_waits.setdefault(key, row)
    wanted_waits = {}
    for index, row in enumerate(desired.get("waits") or []):
        key = _wait_item_key(row, index)
        if key:
            wanted_waits.setdefault(key, row)
    upserts.extend({"item_kind": "wait", "item_key": key, "status": "open", "payload": copy.deepcopy(row)}
                   for key, row in sorted(wanted_waits.items()))
    previous_wait_keys = set(previous_waits) | set((previous_open_keys or {}).get("wait") or ())
    settles.extend(("wait", key) for key in sorted(previous_wait_keys - set(wanted_waits)))
    previous_arrivals = {}
    for index, row in enumerate(previous.get("unreviewed_arrivals") or []):
        key = _arrival_item_key(row, index)
        if key:
            previous_arrivals.setdefault(key, row)
    wanted_arrivals = {}
    for index, row in enumerate(desired.get("unreviewed_arrivals") or []):
        key = _arrival_item_key(row, index)
        if key:
            wanted_arrivals.setdefault(key, row)
    upserts.extend({"item_kind": "unreviewed_arrival", "item_key": key, "status": "open",
                    "payload": copy.deepcopy(row)} for key, row in sorted(wanted_arrivals.items()))
    previous_arrival_keys = set(previous_arrivals) | set(
        (previous_open_keys or {}).get("unreviewed_arrival") or ())
    settles.extend(("unreviewed_arrival", key) for key in sorted(previous_arrival_keys - set(wanted_arrivals)))
    return upserts, settles


def _record_phase0(journal, runtime):
    bookkeeping = _runtime_bookkeeping(runtime)
    journal_key = _journal_key(journal)
    bookkeeping.record_journal(
        journal_key=journal_key, program=journal.program, operation_id=journal.operation,
        kind=journal.plan["kind"], instruction_ref=journal.plan.get("page"),
        input_sha256=journal.input_sha256, input_bytes=len(journal.submitted.encode("utf-8")),
        outcome="in_progress", journal_dir=str(journal.directory), journal_path=str(journal.journal_path),
        summary=journal.summary())
    journal.data["journal_key"] = journal_key
    journal.save()
    return journal_key


def _record_terminal(journal, runtime):
    bookkeeping = _runtime_bookkeeping(runtime)
    outcome = journal.data.get("outcome") or "in progress"
    if outcome == "completed" and not journal.data.get("finished_at"):
        # The SQLite terminal row is written before the input is cut, so it must carry its own
        # completion stamp: _finish_operation runs only after this write succeeds.
        journal.data["finished_at"] = _clock(runtime)
        journal.save()
    finished = None
    if outcome == "completed":
        raw_finished = journal.data.get("finished_at")
        if isinstance(raw_finished, (int, float)):
            finished = float(raw_finished)
        elif raw_finished:
            try:
                finished = datetime.fromisoformat(str(raw_finished).replace("Z", "+00:00")).timestamp()
            except ValueError:
                finished = None
    bookkeeping.record_journal(
        journal_key=journal.data.get("journal_key") or _journal_key(journal),
        program=journal.program, operation_id=journal.operation, kind=journal.plan["kind"],
        instruction_ref=journal.plan.get("page"), input_sha256=journal.input_sha256,
        input_bytes=len(journal.submitted.encode("utf-8")), outcome=outcome,
        receipt_ap=(journal.data.get("produce") or {}).get("receipt"),
        journal_dir=str(journal.directory), journal_path=str(journal.journal_path),
        summary=journal.summary(), finished_at=finished)


def _ap_from_text(value):
    """The leading [ap:CORE] handle of one name or handle string, when it carries one."""
    if isinstance(value, str):
        match = re.match(r"^\[ap:[A-Za-z0-9]+\]", value.strip())
        if match:
            return match.group()
    return None


async def _resolve_ap(runtime, value):
    """The [ap:CORE] of one node UUID or handle, read through node.resolve; never a guessed UUID."""
    direct = _ap_from_text(value)
    if direct:
        return direct
    if not isinstance(value, str) or not value.strip():
        return None
    reply = _reply(await runtime.wf.call("node", "resolve", {"node_handle": value}))
    if reply.get("success") is False or reply.get("error"):
        return None
    detail = reply.get("detail") or {}
    for candidate in (reply.get("ap_id"), detail.get("ap_id"), _ap_from_text(reply.get("name")),
                      _ap_from_text(detail.get("name"))):
        if isinstance(candidate, str) and AP_ID.match(candidate):
            return candidate
    return None


async def _history_dock_ap(runtime, reply):
    """The [ap:CORE] a dock.create acknowledgement names: the AP first, else the UUID resolved to one."""
    detail = reply.get("detail") or {}
    for candidate in (detail.get("ap_id"), reply.get("ap_id")):
        if isinstance(candidate, str) and AP_ID.match(candidate):
            return candidate
    roots = detail.get("root_node_ids") or reply.get("root_node_ids") or []
    uuid = detail.get("uuid") or reply.get("uuid") or (roots[0] if roots else None)
    return await _resolve_ap(runtime, uuid) if uuid else None


async def _ensure_history_dock(journal, *, runtime):
    """Phase 1: one pinned local Conductor history Dock, reused with zero writes once recorded.

    The Dock is persisted as its [ap:CORE] handle, never a raw UUID: an acknowledgement that
    carries only a UUID is resolved through node.resolve before the pin and set_history_dock, and
    both Workflowy effects run under their Phase-1 names, acknowledged or refused before the row."""
    from engine.prog.bookkeeping import HISTORY_DOCK_PIN_REASON
    plan = journal.plan
    bookkeeping = _runtime_bookkeeping(runtime)
    state = bookkeeping.get_baton(_runtime_store(runtime), journal.program) or {}
    expected = int(journal.data.get("expected_version") or plan["state"].get("version") or 1)
    journal.data["expected_version"] = expected
    reused = bool(state.get("history_dock_ap"))
    if reused:
        dock = state["history_dock_ap"]
        version = int(state.get("version") or plan["state"].get("version") or 1)
    else:
        rows = await runtime.children(journal.program)
        existing = next((row for row in rows if _is_history_row(row)), None)
        if existing is not None:
            candidate = existing.get("ap_id")
            dock = candidate if isinstance(candidate, str) and AP_ID.match(candidate) else (
                _ap_from_text(existing.get("name")) or await _resolve_ap(
                    runtime, existing.get("id") or existing.get("uuid")))
            _require(bool(dock), "The existing history Dock did not resolve to an [ap:CORE] handle.",
                     code="history_dock_unavailable", step="history dock", outcome="unknown")
        else:
            async def verify_dock(effect):
                found = await _history_dock_ap(runtime, effect.get("result") or {})
                _require(bool(found), "The history Dock acknowledgement named no [ap:CORE] handle.",
                         code="history_dock_unavailable", step="history dock", outcome="unknown")
                return {"target": found}

            created = await keyed_effect(journal, "ensure history dock", runtime=runtime, family="anchor",
                                         verb="dock.create", params={
                                             "parent_handle": journal.program,
                                             "topic": f"📁 Conductor history · {journal.program}",
                                             "description": "Bounded Conductor logs, Reports, and run receipts (W4-D); "
                                                            "always writable, frozen children archive individually.",
                                             "local": True, "ap_id": "auto", "record_kind": "scope"},
                                         verify=verify_dock)
            dock = created["target"]
        # A refused pin raises here (keyed_effect's acknowledgement check) or below before any row is written.
        pinned = await keyed_effect(journal, "pin history dock", runtime=runtime, family="node", verb="pin", params={
            "handles": [dock], "reason": HISTORY_DOCK_PIN_REASON, "by": "Conductor bookkeeping"})
        refused = ((pinned.get("result") or {}).get("detail") or {}).get("refused") or []
        _require(not refused, "The history Dock pin was refused.", code="history_dock_unavailable",
                 step="history dock", outcome="unknown")
        result = bookkeeping.set_history_dock(journal.program, dock,
                                              state_handle=plan["state"].get("handle"))
        version = int(result["version"])
        # Advance only past this operation's own +1: a concurrent commit in between is never jumped.
        if version == expected + 1:
            journal.data["expected_version"] = version
    if not reused:
        plan["state"]["version"] = max(int(plan["state"].get("version") or 1), version)
    plan["state"]["history_dock_ap"] = dock
    journal.data.setdefault("produce", {})["history_dock"] = dock
    journal.save()
    return dock


async def _capture_step_log(journal, *, runtime, parent):
    plan = journal.plan
    if "step log basis" not in journal.data:
        journal.data["step log basis"] = copy.deepcopy(plan["state"]["value"])
        journal.save()
    content = journal.data["effects"].get("step log capture", {}).get("params", {}).get("content") or         log_note(plan, journal, basis=journal.data["step log basis"])
    log = await capture_artifact(journal, "step log capture", runtime=runtime, parent=parent,
                                 title=f"Conductor log · {journal.operation}", content=content)
    journal.data["produce"]["log"] = log
    journal.save()
    await _freeze_artifact(journal, "step log freeze", runtime=runtime, target=log, source=plan["page"])
    return log


# @beacon[
#   id=conductor-bookkeeping@_returned_rows,
#   slice_labels=opc-cards-reports,opc-program-core,
#   kind=ast,
#   comment=Project returned AP records through the existing record_row tuple and derive obligation openings or discharges from the exact state-plan memory.owed diff; retain compact evidence without adding U1 grammar or title-derived ledger semantics.,
# ]
def _returned_rows(plan):
    """Project only authored returned records and the before/after memory.owed diff; invent no input grammar."""
    from engine.prog.cards import anchor_point
    t = _Tree(plan["context"]["tree"])
    rows = []
    verdicts = {"GO", "AMEND", "NO-GO", "REVISE", "UPHOLD", "AGREE", "DISAGREE"}
    for returned in plan["input"]["run"]["returned"]:
        node = t.resolve(returned["socket"])
        ap = t.ref(node)
        if not AP_ID.fullmatch(ap):
            continue
        kind, status = t.record_row(node)
        row_kind = {"RESULT": "result", "DECISION": "decision",
                    "CONSOLIDATION": "consolidation"}.get(kind)
        act_kind = None
        if kind in verdicts:
            row_kind, act_kind = "verdict", kind.lower().replace("-", "_")
        if row_kind is None:
            continue
        role = t.record_role(node)
        rows.append({
            "ap": ap, "row_kind": row_kind, "status": status.lower() if status else "landed",
            "act_kind": act_kind, "session_role": role.strip() if role else None, "scope_kind": None, "human_ap": None,
            "payload": {"version": returned.get("version"), "disposition": returned["disposition"],
                        "scope": plan["input"]["run"]["scope"], "operation": plan["input"]["run"]["id"],
                        "title": node["title"]},
        })
    state_plan = plan["state_plan"]
    before = (state_plan["before"].get("memory") or {}).get("owed") or {}
    after = (state_plan["after"].get("memory") or {}).get("owed") or {}
    retired = {item["id"]: item for item in state_plan.get("retired", []) if item["class"] == "owed"}
    ledger = []
    for item_id in sorted(before.keys() | after.keys()):
        if item_id in before and item_id in after and before[item_id] == after[item_id]:
            continue
        removed = item_id not in after
        entry = before[item_id] if removed else after[item_id]
        payload = copy.deepcopy(entry)
        if removed:
            payload.update(retired=True, retirement_source=retired.get(item_id, {}).get("retirement_source"))
        source = entry.get("source")
        ledger.append({
            "item_id": item_id.strip(), "item_kind": "obligation", "status": "discharged" if removed else "open",
            "ref_ap": anchor_point(source) if isinstance(source, str) and AP_ID.fullmatch(source) else None,
            "payload": payload,
        })
    return rows, ledger


# @beacon[
#   id=conductor-bookkeeping@_commit_rows,
#   slice_labels=opc-cards-reports,opc-program-core,
#   kind=ast,
#   comment=Journal primary-key basis versions before one atomic RowsStore CAS batch for returned records and the memory.owed diff; recover an acknowledged or lost-ack whole batch by exact desired fields at basis plus one and never mutate W4-D tables.,
# ]
def _commit_rows(journal, runtime, *, rows, ledger):
    """Commit the whole semantic batch once, including crash recovery between SQLite commit and journal save."""
    from engine.prog.rows import RowsStore
    from engine.store import ProgConflict, ProgInvalidRecord

    store = _runtime_store(runtime)
    writer = RowsStore(store)
    desired_sha256 = _digest({"rows": rows, "ledger": ledger})
    try:
        saved = journal.data.get("rows_commit")
        replay = saved is not None
        if saved is None:
            basis = {"rows": {}, "ledger": {}}
            for row in rows:
                current = RowsStore.get_row(store, journal.program, row["ap"])
                basis["rows"][row["ap"]] = int(current["version"]) if current else 0
            for item in ledger:
                current = RowsStore.get_ledger_item(store, journal.program, item["item_id"])
                basis["ledger"][item["item_id"]] = int(current["version"]) if current else 0
            saved = journal.data["rows_commit"] = {
                "desired_sha256": desired_sha256, "basis": basis, "status": "pending"}
            journal.save()
        if saved["desired_sha256"] != desired_sha256:
            raise ProgConflict("The saved row batch differs from the operation's desired facts.")
        if saved["status"] == "committed":
            return copy.deepcopy(saved)

        states = []
        for family, entries, identity, reader in (
            ("rows", rows, "ap", RowsStore.get_row),
            ("ledger", ledger, "item_id", RowsStore.get_ledger_item),
        ):
            for entry in entries if replay else ():
                key = entry[identity]
                basis_version = saved["basis"][family][key]
                current = reader(store, journal.program, key)
                if (current is None and basis_version == 0) or (
                        current is not None and int(current["version"]) == basis_version):
                    states.append("before")
                elif current is not None and int(current["version"]) == basis_version + 1 and all(
                        current.get(field) == value for field, value in entry.items()):
                    states.append("after")
                else:
                    raise ProgConflict(f"The {family} fact {key} diverged from its saved CAS basis.")
        if states and all(state == "after" for state in states):
            saved["status"] = "committed"
            journal.save()
            return copy.deepcopy(saved)
        if any(state != "before" for state in states):
            raise ProgConflict("The row and ledger batch is only partially present at its saved versions.")

        result = writer.commit_batch(
            journal.program,
            rows=[{**row, "expected_version": saved["basis"]["rows"][row["ap"]]} for row in rows],
            ledger_items=[{**item, "expected_version": saved["basis"]["ledger"][item["item_id"]]} for item in ledger])
        saved["status"] = "committed"
        journal.save()
        return result
    except (ProgConflict, ProgInvalidRecord) as error:
        raise BookkeepingError(str(error), code="state_conflict" if isinstance(error, ProgConflict) else "state_invalid",
                               step="phase2", outcome="failed") from error


def _commit_sqlite_step(journal, runtime, *, log_handle):
    """Phase 2 for a step: one authoritative SQLite commit, then current-version readback."""
    from engine.prog.bookkeeping import BookkeepingConflict as ProgBookkeepingConflict
    plan = journal.plan
    bookkeeping = _runtime_bookkeeping(runtime)
    sockets = journal.data["produce"].get("sockets") or {}
    # The full projection, committed after the immutable log was captured and frozen: a resolved
    # returned assignment settles here, and the authored memory retirements reach SQLite too.
    desired = _assignment_projection(plan, sockets, final=True)
    previous = plan["state"]["value"]
    upserts, settles = _phase2_items(
        desired, previous, previous_open_keys=_open_baton_keys(bookkeeping, runtime, journal.program))
    try:
        result = bookkeeping.step(
            journal.program, journal_key=_journal_key(journal),
            expected_version=int(journal.data.get("expected_version") or plan["state"]["version"]),
            next_step=desired.get("next_step"), next_reads=desired.get("next_reads") or [],
            pending_halt=desired.get("pending_halt"), log_head_ap=log_handle,
            state_extra=_phase2_extra(desired), upsert_items=upserts, settle_items=settles)
    except ProgBookkeepingConflict as error:
        journal.failure("phase2", "failed", str(error))
        bookkeeping.record_journal(
            journal_key=_journal_key(journal), program=journal.program, operation_id=journal.operation,
            kind=plan["kind"], instruction_ref=plan.get("page"), input_sha256=journal.input_sha256,
            input_bytes=len(journal.submitted.encode("utf-8")), outcome="failed",
            journal_dir=str(journal.directory), journal_path=str(journal.journal_path),
            summary=journal.summary())
        raise BookkeepingError(str(error), code="state_conflict", step="phase2", outcome="failed") from error
    plan["state"]["version"] = int(result["current_state_version"])
    journal.data["phase2_state_version"] = int(result["state_version"])
    journal.data["sqlite_authority"] = True
    journal.save()
    return result


def _commit_sqlite_handoff(journal, runtime, *, log_handle):
    """Phase 2 for a handoff: the baton and its ledger commit in one SQLite transaction."""
    from engine.prog.bookkeeping import BookkeepingConflict as ProgBookkeepingConflict
    plan = journal.plan
    bookkeeping = _runtime_bookkeeping(runtime)
    desired = copy.deepcopy(plan["state_plan"]["after"])
    previous = plan["state_plan"]["before"]
    # A hand-off authors its baton: the request's waits and unreviewed returns replace the carried
    # set, so a wait or arrival the strip does not restate is settled by the same diff.
    desired["waits"] = copy.deepcopy(plan["input"].get("waits", []))
    desired["unreviewed_arrivals"] = copy.deepcopy(plan["input"].get("unhandled_returns", []))
    upserts, settles = _phase2_items(
        desired, previous, previous_open_keys=_open_baton_keys(bookkeeping, runtime, journal.program))
    chat_notes = journal.data.get("chat_captures") or []
    try:
        result = bookkeeping.handoff(
            journal.program, journal_key=_journal_key(journal),
            expected_version=int(journal.data.get("expected_version") or plan["state"]["version"]),
            reason=plan["input"]["reason"], predecessor_n=int(plan["input"]["session_number"]),
            successor_n=None, chat_notes=chat_notes,
            next_step=desired.get("next_step"), next_reads=list(plan["input"].get("next_reads", [])),
            pending_halt=desired.get("pending_halt"), log_head_ap=log_handle,
            state_extra=_phase2_extra(desired), upsert_items=upserts, settle_items=settles)
    except ProgBookkeepingConflict as error:
        journal.failure("phase2", "failed", str(error))
        bookkeeping.record_journal(
            journal_key=_journal_key(journal), program=journal.program, operation_id=journal.operation,
            kind=plan["kind"], instruction_ref=plan.get("page"), input_sha256=journal.input_sha256,
            input_bytes=len(journal.submitted.encode("utf-8")), outcome="failed",
            journal_dir=str(journal.directory), journal_path=str(journal.journal_path),
            summary=journal.summary())
        raise BookkeepingError(str(error), code="state_conflict", step="phase2", outcome="failed") from error
    plan["state"]["version"] = int(result["current_state_version"])
    journal.data["phase2_state_version"] = int(result["state_version"])
    journal.data["sqlite_authority"] = True
    journal.save()
    return result


async def _render_state_mirror(journal, *, runtime):
    """Phase 3 monotonic mirror: current SQLite state wins, a stray edit is only a warning.

    Every edit is acknowledged and every digest is version-checked: a refused edit never stamps
    the never-written SHA, and a concurrent version bump re-renders the newer state (bounded)."""
    plan = journal.plan
    if plan["state"]["kind"] != "full":
        return
    from engine.prog.bookkeeping import render_conductor_state
    bookkeeping = _runtime_bookkeeping(runtime)
    store = _runtime_store(runtime)
    async with journal.mutating_program():
        drift_checked = False
        for _attempt in range(3):
            _, live = await runtime.wf.read_note(plan["state"]["handle"])
            if not drift_checked:
                drift = bookkeeping.check_mirror_drift(store, journal.program, live)
                if drift["drifted"]:
                    warnings = journal.data.setdefault("warnings", [])
                    if "mirror_drift_detected" not in warnings:
                        warnings.append("mirror_drift_detected")
                    journal.save()
                drift_checked = True
            baton = bookkeeping.get_baton(store, journal.program)
            if baton is None:
                return
            rendered, digest = render_conductor_state(baton, _baton_items(baton))
            journal.data["state_readback"] = {"handle": plan["state"]["handle"], "note_sha256": digest}
            journal.save()
            if live != rendered:
                reply = _reply(await runtime.wf.call("node", "edit", {
                    "node_handle": plan["state"]["handle"], "note": rendered}))
                _require(reply.get("success") is True and not reply.get("error"),
                         "The ConductorState mirror edit was refused; its digest is not stamped.",
                         code="mirror_edit_failed", step="mirror", outcome="unknown")
            result = bookkeeping.set_rendered_sha256(journal.program, digest,
                                                     min_version=int(baton["version"]))
            if result.get("updated") is not False:
                return
        raise BookkeepingError("The ConductorState mirror kept moving under concurrent commits.",
                               code="mirror_edit_failed", step="mirror", outcome="unknown")


async def _flush_finished_observations(data):
    """A repeat of a finished operation repairs any observation publication left pending."""
    records = data.get("observation_records") or {}
    if data.get("kind") != "handoff" or not records or not (data.get("observations") or {}).get("pending"):
        return data
    path = data.get("journal")
    if not path:
        return data
    journal_path = Path(str(path))
    try:
        saved = json.loads(journal_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    stored = saved.get("observation_records") or {}
    observation_file = (saved.get("observations") or {}).get("path") or data.get("observations", {}).get("path") or ""
    for key, row in stored.items():
        if row.get("published"):
            continue
        try:
            merged = await asyncio.to_thread(observe_return, row["value"], observation_file=str(observation_file))
            row.update(value=merged, published=True, error=None)
        except Exception:
            continue
    pending = [key for key, row in stored.items() if not row.get("published")]
    limitations = list((saved.get("observation_limitations") or []))
    ids = [row.get("value", {}).get("return_id") for row in stored.values() if row.get("published")]
    saved["observations"] = {"path": str(observation_file), "ids": [i for i in ids if i],
                             "limitations": limitations, "pending": pending}
    _atomic_json(journal_path, saved)
    return saved


# @beacon[
#   id=conductor-bookkeeping@execute_step,
#   slice_labels=opc-basic,opc-cards-reports,
#   kind=ast,
#   comment=Keep the W4-D Phase 0-4 saga and quick legacy seam; full steps gate cards before effects and commit a journaled atomic RowsStore CAS batch immediately after the baton commit and before human mirrors, without changing state or journal ownership.,
# ]
async def execute_step(page: str, *, runtime, max_s: int | None = None) -> dict:
    """Run W4-D's saga plus the separate typed returned-row and owed-ledger commit before mirrors."""
    from engine.prog.bookkeeping import acquire_bookkeeping_shared_lock
    if not _engine_backed(runtime):
        return await _execute_step_legacy(page, runtime=runtime, max_s=max_s)
    _require_execution_store(runtime)
    with acquire_bookkeeping_shared_lock():
        plan = await _saved_step(page, runtime=runtime)
        if plan and _operation_finished(plan):
            return copy.deepcopy(plan)
        plan = plan or await plan_step(page, runtime=runtime, max_s=max_s)
        if plan["state"]["kind"] != "full":
            return await _execute_step_legacy(page, runtime=runtime, max_s=max_s)
        return await _execute_step_saga(plan, page, runtime=runtime, max_s=max_s)


async def _execute_step_saga(plan, page, *, runtime, max_s):
    from conductor_fence import require_conductor_hold
    require_conductor_hold(plan["program"])
    from engine.prog.cards import CardsStore
    CardsStore.require_migrated(_runtime_store(runtime))
    journal = OperationJournal(plan, directory=getattr(runtime, "journal_directory", None))
    journal.runtime = runtime
    async with journal.executing():
        if journal.data and _operation_finished(journal.data):
            return await _flush_finished_observations(copy.deepcopy(journal.data))
        journal.initialize()
        plan = journal.plan
        journal.data["sqlite_authority"] = True
        journal.save()
        try:
            _record_phase0(journal, runtime)
            dock = await _ensure_history_dock(journal, runtime=runtime)
            if journal.data["steps"].get("check", {}).get("status") != "completed":
                checked = await plan_step(page, runtime=runtime, max_s=max_s)
                _require(checked["input"]["note"] == plan["input"]["note"],
                         "The submitted page changed before effects; plan the current operation.",
                         code="input_conflict")
                journal.step("check", "completed")
                journal.recovered("check")
            await _step_sockets(journal, runtime=runtime)
            log = await _capture_step_log(journal, runtime=runtime, parent=dock)
            async with journal.mutating_program():
                _commit_sqlite_step(journal, runtime=runtime, log_handle=log)
                rows, ledger = _returned_rows(plan)
                _commit_rows(journal, runtime, rows=rows, ledger=ledger)
                journal.step("phase2", "completed")
                journal.recovered("phase2")
            await _step_record(journal, runtime=runtime)
            # The run receipt exists before check_records verifies it: a first production step
            # publishes its create-only receipt here, so the records check never reads a KeyError.
            await publish_receipt(journal, runtime=runtime, create_only=True)
            await _incoming_observations(journal, runtime=runtime)
            if journal.data["steps"].get("start", {}).get("status") != "completed":
                journal.step("start", "in progress")
                journal.data.pop("start_job", None)
                authored = plan["input"]["run"]["start"]
                authored = authored if isinstance(authored, list) else [authored] if authored else []
                by_key = {job["key"]: job for job in plan["jobs"]}
                for start in authored:
                    job = by_key[start.get("job", "main")]
                    journal.data["start_job"] = job["key"]
                    await _start_job(journal, job, runtime=runtime)
                journal.data["starts_settled"] = True
                journal.save()
                # §7.1: the program mutation section precedes every Store.write("prog"), and the
                # error path below already reads its start ids inside it.
                async with journal.mutating_program():
                    for job in plan["jobs"]:
                        if job["key"] in journal.data.get("starts", {}):
                            journal.data["start_job"] = job["key"]
                            await _record_start_id(journal, job, journal.data["starts"][job["key"]], runtime=runtime)
                journal.data.pop("start_job", None)
                journal.step("start", "completed")
                journal.recovered("start")
                journal.recovered("id readback")
            if journal.data["steps"].get("card and parse", {}).get("status") != "completed":
                journal.step("card and parse", "in progress")
                if not journal.data.get("card_completed"):
                    card = plan["input"]["run"].get("card", {})
                    if card:
                        journal.data.setdefault("card_intent", copy.deepcopy(card))
                        journal.save()
                        journal.data["card"] = await _await(runtime.write_card(plan["program"], card, journal=journal))
                    journal.data["card_completed"] = True
                    journal.save()
                checked = await _await(runtime.check_records(plan, journal=journal))
                journal.data["records_check"] = checked
                journal.save()
                _require(not checked.get("errors"), f"Records check failed: {checked.get('errors')}",
                         code="records_invalid", step="card and parse")
                journal.step("card and parse", "completed")
                journal.recovered("card and parse")
            journal.data["then"], journal.data["on_return"] = plan.get("then"), plan.get("on_return")
            journal.save()
            await _render_state_mirror(journal, runtime=runtime)
            await publish_receipt(journal, runtime=runtime, create_only=True)
            await _step_wait(journal, runtime=runtime, max_s=max_s)
        except Exception as error:
            start_job = journal.data.get("start_job")
            if isinstance(error, BookkeepingError):
                step, outcome = error.step, error.outcome
            elif start_job and journal.data.get("current_step") == "start":
                step, outcome = "start " + start_job, "unknown"
            else:
                step, outcome = journal.data.get("current_step", "execution"), "failed"
            journal.failure(step, outcome, str(error))
            if any(r.get("target") for r in journal.data.get("starts", {}).values()):
                journal.data["starts_settled"] = True
                journal.save()
                try:
                    async with journal.mutating_program():
                        for job in plan["jobs"]:
                            if job["key"] in journal.data.get("starts", {}):
                                await _record_start_id(journal, job, journal.data["starts"][job["key"]],
                                                       runtime=runtime)
                except Exception as follow_error:
                    journal.failure("id readback", "unknown", str(follow_error))
                await _step_wait(journal, runtime=runtime, max_s=max_s)
        else:
            for name in sorted(journal.data.get("pending", {})):
                journal.recovered(name)
        journal.recovered("wait")
        journal.data["outcome"] = _step_outcome(journal)
        journal.data["next"] = (
            "The supplied return was carried out; read its receipt and the native wait outcome."
            if journal.data["outcome"] == "completed"
            else "Reconcile the named unfinished bookkeeping and re-arm the retained exact wait commands; "
                 "do not repeat a start.")
        journal.save()
        try:
            await publish_receipt(journal, runtime=runtime)
        except BookkeepingError as error:
            journal.failure(error.step, error.outcome, str(error))
        else:
            settled = _step_outcome(journal)
            if settled != journal.data["outcome"] or settled == "completed":
                journal.data["outcome"] = settled
                journal.save()
                if settled == "completed":
                    try:
                        await publish_receipt(journal, runtime=runtime, final=True)
                    except BookkeepingError as error:
                        journal.failure(error.step, error.outcome, str(error))
        _record_terminal(journal, runtime)
        _finish_operation(journal, runtime=runtime)
        return copy.deepcopy(journal.data)


async def _execute_step_legacy(page: str, *, runtime, max_s: int | None = None) -> dict:
    """Replay or resume the plan, carrying its context's program handle through quick-state measurement."""
    plan = await _saved_step(page, runtime=runtime)
    if plan and _operation_finished(plan):
        return await _flush_finished_observations(copy.deepcopy(plan))
    plan = plan or await plan_step(page, runtime=runtime, max_s=max_s)
    from conductor_fence import require_conductor_hold
    require_conductor_hold(plan["program"])   # a retired Conductor cuts no step for the program
    journal = OperationJournal(plan, directory=getattr(runtime, "journal_directory", None))
    async with journal.executing():
        # A duplicate admitted while the first call was active joins its lock.
        # The first call may have finished and cut its input in the meantime.
        if journal.data and _operation_finished(journal.data):
            return copy.deepcopy(journal.data)
        journal.initialize()
        plan = journal.plan
        try:
            async with journal.mutating_program():
                if journal.data["steps"].get("check", {}).get("status") != "completed":
                    # Recheck a new plan under the mutation section, before persisting domain effects.
                    checked = await plan_step(page, runtime=runtime, max_s=max_s)
                    _require(checked["input"]["note"] == plan["input"]["note"],
                             "The submitted page changed before effects; plan the current operation.", code="input_conflict")
                    journal.step("check", "completed")
                    journal.recovered("check")
                await _cleanup_superseded_root_stub(plan, runtime)
                await publish_receipt(journal, runtime=runtime, create_only=True)
                if journal.data["steps"].get("socket", {}).get("status") != "completed":
                    journal.step("socket", "in progress")
                    await _step_sockets(journal, runtime=runtime)
                    journal.step("socket", "completed")
                    journal.recovered("socket")
                if journal.data["steps"].get("state before start", {}).get("status") != "completed":
                    journal.step("state before start", "in progress")
                    desired = _assignment_projection(plan, journal.data["produce"]["sockets"], final=False)
                    await _state_phase(journal, "state before start", desired, runtime=runtime)
                    journal.step("state before start", "completed")
                    journal.recovered("state before start")
                if journal.data["steps"].get("record and human", {}).get("status") != "completed":
                    journal.step("record and human", "in progress")
                    await _step_record(journal, runtime=runtime)
                    journal.step("record and human", "completed")
                    journal.recovered("record and human")
                await _incoming_observations(journal, runtime=runtime)
                if journal.data["steps"].get("start", {}).get("status") != "completed":
                    journal.step("start", "in progress")
                    journal.data.pop("start_job", None)
                    # Starts retain the authored order, not descriptor order.
                    authored = plan["input"]["run"]["start"]
                    authored = authored if isinstance(authored, list) else [authored] if authored else []
                    by_key = {j["key"]: j for j in plan["jobs"]}
                    for start in authored:
                        job = by_key[start.get("job", "main")]
                        # Attribute a failure while this job's start attempts, reconciles or
                        # records to the start itself: a non-bookkeeping escape is journaled
                        # as "start <key>" unknown, never the bare step name typed failed.
                        # The job key rides its own journal field, not current_step, so the
                        # start's Workflowy effects keep filing under the start step's row.
                        journal.data["start_job"] = job["key"]
                        await _start_job(journal, job, runtime=runtime)
                    journal.data["starts_settled"] = True
                    journal.save()
                    for job in plan["jobs"]:
                        if job["key"] in journal.data.get("starts", {}):
                            journal.data["start_job"] = job["key"]
                            await _record_start_id(journal, job, journal.data["starts"][job["key"]], runtime=runtime)
                    journal.data.pop("start_job", None)
                    journal.step("start", "completed")
                    # The step completed with every authored start established and its id
                    # recorded: its own entry, and any "id readback" entry an earlier failed
                    # pass left behind, are settled here, whatever outcome they carried.
                    journal.recovered("start")
                    journal.recovered("id readback")
                if journal.data["steps"].get("card and parse", {}).get("status") != "completed":
                    journal.step("card and parse", "in progress")
                    if not journal.data.get("card_completed"):
                        card = plan["input"]["run"].get("card", {})
                        if card:
                            journal.data.setdefault("card_intent", copy.deepcopy(card))
                            journal.save()
                            journal.data["card"] = await _await(runtime.write_card(plan["program"], card, journal=journal))
                        journal.data["card_completed"] = True
                        journal.save()
                    checked = await _await(runtime.check_records(plan, journal=journal))
                    journal.data["records_check"] = checked
                    journal.save()
                    _require(not checked.get("errors"), f"Records check failed: {checked.get('errors')}",
                             code="records_invalid", step="card and parse")
                    _, note = await runtime.wf.read_note(plan["state"]["handle"])
                    state = state_adapter({**plan["context"]["root"], "note": note},
                                          plan["context"]["tree"]["nodes"], program=plan["context"]["program"],
                                          room=getattr(runtime, "room", None)) if (
                        plan["state"]["kind"] == "quick") else {"bytes": len(note.encode("utf-8"))}
                    journal.data.update(state_handle=plan["state"]["handle"], state_bytes_after=state["bytes"],
                                        state_bytes_basis=plan["state"]["basis"], state_bytes_measured_at=_clock(runtime))
                    if state["bytes"] >= 40000:
                        live = {**plan["state"], "note": note, "value": _record(note, plan["state"]["key"], required=True)}
                        journal.data["tidy_inventory"] = tidy_inventory(live)
                    journal.save()
                    await _handling_observations(journal, runtime=runtime)
                    journal.step("card and parse", "completed")
                    journal.recovered("card and parse")
                # With the start step complete on this pass, every authored start is
                # established and its id recorded: a bare "start" or "id readback" entry
                # an older journal left is stale; clear them so the outcome comes only
                # from what else remains.
                journal.recovered("start")
                journal.recovered("id readback")
                journal.data["then"], journal.data["on_return"] = plan.get("then"), plan.get("on_return")
                journal.save()
            await _step_wait(journal, runtime=runtime, max_s=max_s)
        except Exception as error:
            start_job = journal.data.get("start_job")
            if isinstance(error, BookkeepingError):
                step, outcome = error.step, error.outcome
            elif start_job and journal.data.get("current_step") == "start":
                # A non-bookkeeping escape during one job's start attempt, reconciliation or
                # recording is journaled under that start's own name and does not overstate:
                # the receipt may still prove running on a later read, so unknown, not failed.
                # The job key rides the start_job field, not current_step, whose start row
                # stays the step plan's own name; the running-step guard keeps a stale key
                # from an earlier pass from naming a later step's failure.
                step, outcome = "start " + start_job, "unknown"
            else:
                step, outcome = journal.data.get("current_step", "execution"), "failed"
            journal.failure(step, outcome, str(error))
            if any(r.get("target") for r in journal.data.get("starts", {}).values()):
                journal.data["starts_settled"] = True
                journal.save()
                try:
                    async with journal.mutating_program():
                        for job in plan["jobs"]:
                            if job["key"] in journal.data.get("starts", {}):
                                await _record_start_id(journal, job, journal.data["starts"][job["key"]], runtime=runtime)
                except Exception as follow_error:
                    journal.failure("id readback", "unknown", str(follow_error))
                await _step_wait(journal, runtime=runtime, max_s=max_s)
        else:
            # A pass that reaches here completed every step of the plan and journaled
            # no failure: any failure journaled inside the try raises instead, so an
            # entry still pending at this point was left by an earlier pass. Settle
            # every one, under any name — a stale "execution" or "start id <key>
            # known" effect must not outlive the completing repeat (Ledger
            # U1-C2-R3-H1) — and let the outcome come only from what this pass did.
            for name in sorted(journal.data.get("pending", {})):
                journal.recovered(name)
        # Any path that reaches here saw the wait step complete: an entry an earlier
        # failed pass journaled under "wait" is settled with it, like every completed step.
        journal.recovered("wait")
        journal.data["outcome"] = _step_outcome(journal)
        journal.data["next"] = (
            "The supplied return was carried out; read its receipt and the native wait outcome." if journal.data["outcome"] == "completed"
            else "Reconcile the named unfinished bookkeeping and re-arm the retained exact wait commands; do not repeat a start.")
        journal.save()
        try:
            await publish_receipt(journal, runtime=runtime)
        except BookkeepingError as error:
            journal.failure(error.step, error.outcome, str(error))
        else:
            settled = _step_outcome(journal)
            if settled != journal.data["outcome"] or settled == "completed":
                journal.data["outcome"] = settled
                journal.save()
                try:
                    await publish_receipt(journal, runtime=runtime, final=True)
                except BookkeepingError as error:
                    journal.failure(error.step, error.outcome, str(error))
        _finish_operation(journal, runtime=runtime)
        return copy.deepcopy(journal.data)


# @beacon[
#   id=conductor-bookkeeping@_saved_handoff,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Match a hand-over by journal program session number and operation id; return a finished receipt before reading its input and restore the full snapshot only for unfinished work, even after predecessor archival.,
# ]
async def _saved_handoff(program, request, *, runtime):
    """A finished stop returns its journal; only unfinished stops need a full input."""
    base = Path(getattr(runtime, "journal_directory", None) or
                Path.home() / ".local/state/opencode-companion/conductor-bookkeeping")
    core = re.fullmatch(r"\[ap:([A-Za-z0-9]+)\]", program)
    directory = base / core[1].upper() if core else base
    candidates, keys = [], []
    identity = None
    for path in directory.glob("*/input.json" if core else "*/*/input.json") if directory.exists() else ():
        saved = None
        try:
            data = json.loads(path.with_name("journal.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            saved = json.loads(path.read_text(encoding="utf-8"))
            plan = saved["plan"]
            data = {"kind": plan["kind"], "operation": saved["identity"][2],
                    "identity": saved["identity"], "program": plan["program"]}
        if (data["kind"] != "handoff" or data["operation"] != request["id"] or
                data["identity"][1] != request["session_number"]):
            continue
        saved_core = re.fullmatch(r"\[ap:([A-Za-z0-9]+)\]", data["program"])
        same = program in (data["program"], data["identity"][0]) or bool(
            core and saved_core and core[1].upper() == saved_core[1].upper())
        if not same and not core:
            if identity is None:
                identity = await _resolve_reference(runtime, program)
            same = data["identity"][0] in (identity.get("uuid"), identity.get("id"))
        if same:
            candidates.append(data if _operation_finished(data) else
                              (saved or json.loads(path.read_text(encoding="utf-8")))["plan"])
            plan = candidates[-1]
            keys.append(_journal_key_for(data.get("program") or plan.get("program"), path.parent.name))
    _require(len(candidates) <= 1, "The hand-over identity names several stored operations.", code="input_conflict")
    if not candidates:
        return None
    await _guard_saved_journal(keys[0], candidates[0], runtime)
    return candidates[0]


async def _append_handoff_text(journal, name, *, runtime, target, text):
    """Append authored receipts without rewriting anyone else's existing note."""
    stored = journal.data["effects"].get(name)
    if stored and stored["verb"] == "edit":
        params = stored["params"]
        return await exact_edit(journal, name, runtime=runtime, target=target,
                                search=params["note_search"], replacement=params["note_replace"])
    _, note = await runtime.wf.read_note(target)
    if stored is None and note:
        edit = _exact_edit(note, len(note), len(note), text)
        return await exact_edit(journal, name, runtime=runtime, target=target,
                                search=edit["search"], replacement=edit["replace"])
    params = {"node_handle": target, "text": text, "separator": ""}
    async def proof(effect):
        _, live = await runtime.wf.read_note(target)
        _require(live.startswith(text), "The appended receipt readback differs.", step=name, outcome="unknown")
        return {"target": target, "readback": {"note_sha256": _digest(live)}}
    async def reconcile(effect):
        _, live = await runtime.wf.read_note(target)
        return await proof(effect) if live.startswith(text) else None
    return await keyed_effect(journal, name, runtime=runtime, family="node", verb="append_note",
                              params=params, verify=proof, reconcile=reconcile)


async def _handoff_owner(journal, name, call):
    """Retain an existing idempotent owner's intent, raw outcome and recovery receipt."""
    effects = journal.data.setdefault("owner_effects", {})
    if effects.get(name, {}).get("status") == "completed":
        return copy.deepcopy(effects[name]["result"])
    receipt = effects.setdefault(name, {"status": "in progress"})
    journal.save()
    await _checkpoint(journal.runtime, "before owner call", name, journal)
    try:
        result = await _await(call())
    except Exception as error:
        receipt.update(status="unknown", error=str(error))
        journal.save()
        raise BookkeepingError(f"The existing {name} owner needs reconciliation: {error}",
                               code="owner_incomplete", step=name, outcome="unknown") from error
    receipt.update(status="completed", result=_journal_values(result), error=None)
    journal.save()
    journal.recovered(name)
    await _checkpoint(journal.runtime, "after owner acknowledgement", name, journal)
    return result


def _known_handoff_observations(directory):
    """Read complete published lines and pending durable episodes without creating files."""
    directory = Path(directory)
    path, known, limitations = directory / "returns.jsonl", {}, []
    def retain(row):
        identifier = row.get("return_id")
        if not identifier:
            return
        previous = known.get(identifier, {})
        if previous.get("handled_at") and not row.get("handled_at"):
            return
        merged = {**previous, **copy.deepcopy(row)}
        if previous.get("returned_at"):
            merged["returned_at"] = previous["returned_at"]
        for key in ("base_call_ids", "fork_call_ids"):
            if key in previous or key in row:
                merged[key] = list(dict.fromkeys([*previous.get(key, []), *row.get(key, [])]))
        known[identifier] = merged
    if path.exists():
        lock = path.with_suffix(".lock")
        stream = lock.open("rb") if lock.exists() else None
        try:
            if stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
            raw = path.read_bytes()
            complete = raw[:raw.rfind(b"\n") + 1]
            for line in complete.splitlines():
                retain(json.loads(line))
            if len(complete) != len(raw):
                limitations.append("The final return-observation line is incomplete; its durable episode remains owed.")
        except Exception as error:
            limitations.append(f"The existing return projection could not be completely read: {error}")
        finally:
            if stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                stream.close()
    for source in directory.glob("*/journal.json") if directory.exists() else ():
        try:
            data = json.loads(source.read_text(encoding="utf-8"))
            for record in data.get("observation_records", {}).values():
                retain(record["value"])
        except Exception as error:
            limitations.append(f"Pending return evidence in {source} is unavailable: {error}")
    return known, limitations


async def _carry_handoff_observations(journal, *, runtime):
    """Flush known unhandled episodes, never the stop, successor or a running wait."""
    if not journal.data.get("handoff_observations_loaded"):
        known, limitations = _known_handoff_observations(journal.program_directory)
        for limitation in limitations:
            if limitation not in journal.data.setdefault("observation_limitations", []):
                journal.data["observation_limitations"].append(limitation)
        for identifier, row in known.items():
            if not row.get("handled_at"):
                journal.data.setdefault("observation_records", {})["carried " + identifier] = {
                    "value": row, "published": False}
        for index, item in enumerate(journal.plan["input"].get("unhandled_returns", [])):
            try:
                value = copy.deepcopy(item.get("observation"))
                if value is None and item.get("return_id"):
                    value = copy.deepcopy(item)
                if value is None and item.get("socket"):
                    hook = getattr(runtime, "returned_observation", None)
                    value = await _await(hook(item, plan=journal.plan)) if hook else None
                if value and value.get("return_id"):
                    value["program"] = journal.program
                    journal.data.setdefault("observation_records", {})["carried " + value["return_id"]] = {
                        "value": value, "published": False}
                else:
                    journal.data.setdefault("observation_limitations", []).append(
                        f"Unhandled return {index + 1} has no established completion episode; it remains in the baton.")
            except Exception as error:
                journal.data.setdefault("observation_limitations", []).append(
                    f"Unhandled return {index + 1} observation is unavailable: {error}")
        journal.data["handoff_observations_loaded"] = True
        journal.save()
    await _flush_observations(journal)


# @beacon[
#   id=conductor-bookkeeping@_handoff_log_and_tidy,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Capture and freeze the handoff log beneath the bounded history Dock and record the tidied projection; the legacy state-phase body remains only for bare test doubles.,
# ]
async def _handoff_log_and_tidy(journal, *, runtime):
    if not journal.data.get("sqlite_authority"):
        return await _handoff_log_and_tidy_legacy(journal, runtime=runtime)
    plan = journal.plan
    content = journal.data["effects"].get("handoff log capture", {}).get("params", {}).get("content") or \
        log_note(plan, journal)
    log = await capture_artifact(journal, "handoff log capture", runtime=runtime,
                                 parent=journal.data.get("produce", {}).get("history_dock") or plan["program"],
                                 title=f"Conductor log · {journal.operation}", content=content)
    journal.data["produce"]["log"] = log
    journal.save()
    await _freeze_artifact(journal, "handoff log freeze", runtime=runtime, target=log,
                           source=plan["state"]["handle"])
    journal.data["tidied_state"] = copy.deepcopy(plan["state_plan"]["after"])
    journal.data["tidy_inventory"] = copy.deepcopy(plan["inventory"])
    journal.save()


async def _handoff_log_and_tidy_legacy(journal, *, runtime):
    plan = journal.plan
    content = journal.data["effects"].get("handoff log capture", {}).get("params", {}).get("content") or log_note(plan, journal)
    log = await capture_artifact(journal, "handoff log capture", runtime=runtime, parent=plan["program"],
                                 title=f"Conductor log · {journal.operation}", content=content)
    journal.data["produce"]["log"] = log
    journal.save()
    await _freeze_artifact(journal, "handoff log freeze", runtime=runtime, target=log, source=plan["state"]["handle"])
    desired = copy.deepcopy(plan["state_plan"]["after"])
    for field in ("next_step", "handoff"):
        if field in plan["state_plan"]["before"]:
            desired[field] = copy.deepcopy(plan["state_plan"]["before"][field])
        else:
            desired.pop(field, None)
    desired["log_head"] = log
    await _state_phase(journal, "log and tidy", desired, runtime=runtime)
    journal.data["tidied_state"] = desired
    journal.data["tidy_inventory"] = copy.deepcopy(plan["inventory"])
    journal.save()


async def _link_handoff_report_legacy(journal, *, runtime, report):
    """Use the registry owner's exact row projection, not another sessions serializer."""
    name = "registry report link"
    stored = journal.data["effects"].get(name)
    if stored:
        params = stored["params"]
        await exact_edit(journal, name, runtime=runtime, target=journal.program,
                         search=params["note_search"], replacement=params["note_replace"])
    else:
        from oc_registry import sessions_block
        _, note = await runtime.wf.read_note(journal.program)
        _, _, records = sessions_block(note)
        matches = [(row, raw) for row, raw in records if int(row.get("number", row.get("n", 0))) ==
                   journal.plan["input"]["session_number"]]
        if not matches:
            activate = getattr(runtime, "activate_handoff_row", None)
            _require(activate and journal.plan["existing_report"],
                     "The stopping session's live registry row is unavailable; reconcile its existing row.",
                     step=name, outcome="unknown")
            await _handoff_owner(journal, "registry activate", lambda: activate(
                journal.program, journal.plan["input"]["session_number"], journal=journal))
            _, note = await runtime.wf.read_note(journal.program)
            _, _, records = sessions_block(note)
            matches = [(row, raw) for row, raw in records if int(row.get("number", row.get("n", 0))) ==
                       journal.plan["input"]["session_number"]]
        _require(len(matches) == 1, "The stopping session's registry row is ambiguous.", step=name, outcome="unknown")
        row, raw = matches[0]
        if row.get("report") != report:
            # sessions_block owns row identity. Change only this row's report
            # scalar, preserving flow style, comments, bindings and unknown keys.
            mapping = yaml.compose(raw).value[0]
            field = next((value for key, value in mapping.value if key.value == "report"), None)
            text = json.dumps(report, ensure_ascii=False)
            if field:
                replacement = raw[:field.start_mark.index] + text + raw[field.end_mark.index:]
            elif mapping.flow_style:
                at = mapping.end_mark.index - 1
                replacement = raw[:at] + (", " if mapping.value else "") + "report: " + text + raw[at:]
            else:
                indent = mapping.value[0][0].start_mark.column
                replacement = raw + "\n" + " " * indent + "report: " + text
            await exact_edit(journal, name, runtime=runtime, target=journal.program, search=raw, replacement=replacement)
    journal.data["registry_link"] = {"program": journal.program, "number": journal.plan["input"]["session_number"],
                                      "report": report}
    journal.save()


# @beacon[
#   id=conductor-bookkeeping@_handoff_baton,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Capture chat-only Working notes, and under SQLite authority record sizes without any direct state edit; the legacy YAML baton body measures quick state with the context's caller program handle and injected Room.,
# ]
async def _handoff_baton(journal, *, runtime):
    """Write the existing baton and measure quick state with the carried caller identity and Room."""
    plan, captures = journal.plan, []
    for index, item in enumerate(plan["input"].get("chat_only_notes", [])):
        target = await capture_artifact(
            journal, "chat note " + str(index), runtime=runtime, parent=plan["working_notes"],
            title=f"Working note · {journal.operation} · {index + 1}",
            content=_fenced({"conductor_chat_note": {"program": journal.program, "operation": journal.operation,
                                                      **copy.deepcopy(item)}}), record_kind="note")
        captures.append({"handle": target, **{key: item[key] for key in ("class", "speaker", "time", "at") if key in item}})
    if journal.data.get("sqlite_authority"):
        journal.data["sizes"] = copy.deepcopy(plan["sizes"])
        journal.data["chat_captures"] = captures
        journal.save()
        return
    desired = copy.deepcopy(plan["state_plan"]["after"])
    desired["log_head"] = journal.data["produce"]["log"]
    desired["handoff"]["chat_only_notes"] = captures
    desired["handoff"]["unhandled_returns"] = copy.deepcopy(plan["input"].get("unhandled_returns", []))
    await _state_phase(journal, "write the baton", desired, runtime=runtime, baseline=journal.data["tidied_state"])
    _, note = await runtime.wf.read_note(plan["state"]["handle"])
    measured = state_adapter({**plan["context"]["root"], "note": note}, plan["context"]["tree"]["nodes"],
                             program=plan["context"]["program"], room=getattr(runtime, "room", None)) if (
        plan["state"]["kind"] == "quick") else {"bytes": len(note.encode("utf-8"))}
    journal.data["sizes"] = copy.deepcopy(plan["sizes"])
    journal.data["sizes"]["state"].update(bytes_after_tidy=measured["bytes"], after_basis="actual")
    journal.data["state_readback"] = {"handle": plan["state"]["handle"], "note_sha256": _digest(note)}
    journal.save()


# @beacon[
#   id=conductor-bookkeeping@_link_handoff_report,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Attach the Report through W4-A tenures.set_report under expected_version, strictly scoped to the stopping session number, with the legacy registry-row projection only for bare test doubles.,
# ]
def _tenure_authority_live(runtime) -> bool:
    """Whether this runtime's store carries the wide ``seats_tenures`` authority (W4-A), not a bare test double."""
    try:
        store = _runtime_store(runtime)
        rows = store.read("SELECT sql FROM sqlite_master WHERE type='table' AND name='seats_tenures'")
    except Exception:  # noqa: BLE001 — no readable store: no authority to link through
        return False
    return bool(rows) and "scope" in str(rows[0][0] if isinstance(rows[0], dict) else rows[0][0]).lower()


async def _link_handoff_report(journal, *, runtime, report):
    """W4-A's sole (program, number)->Report link, CAS-scoped to the stopping session only."""
    if not journal.data.get("sqlite_authority") and not _tenure_authority_live(runtime):
        return await _link_handoff_report_legacy(journal, runtime=runtime, report=report)
    from engine.seats import tenures
    number = int(journal.plan["input"]["session_number"])
    scope = f"program:{journal.program}"
    tenure = tenures.get(_runtime_store(runtime), scope, "conductor", number)
    if tenure is None:
        journal.data.setdefault("warnings", []).append("report_link_tenure_missing")
        journal.save()
        return
    if tenure.report_ap != report:
        tenures.set_report(_runtime_store(runtime), scope, "conductor", number, report,
                           expected_version=tenure.version, overwrite=tenure.report_ap is not None)
    journal.data["registry_link"] = {"program": journal.program, "number": number, "report": report}
    journal.save()


# @beacon[
#   id=conductor-bookkeeping@_handoff_account,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Capture or continue the numbered Conductor Report beneath the bounded history Dock, add its human child, then link through W4-A CAS; tethers and development-artifact receipts keep their existing owners.,
# ]
async def _handoff_account(journal, *, runtime):
    plan, request = journal.plan, journal.plan["input"]
    for index, item in enumerate(request.get("tethers", [])):
        await _append_handoff_text(journal, "tether receipt " + str(index), runtime=runtime,
                                   target=item["handle"], text="\n" + item["line"] + "\n")
    if request.get("development_artifacts"):
        home = plan["artifacts_home"] or journal.data["produce"].get("artifacts")
        text = "\n" + "\n".join(f"- {item['root']} · {item['needs']} · {item['release']}"
                                for item in request["development_artifacts"]) + "\n"
        if home:
            await _append_handoff_text(journal, "development artifacts", runtime=runtime, target=home, text=text)
        else:
            home = await capture_artifact(journal, "development artifacts", runtime=runtime, parent=plan["program"],
                                          title="🧹 Development artifacts", content=text, record_kind="note")
        journal.data["produce"]["artifacts"] = home
        journal.save()
    existing = plan["existing_report"]
    if existing:
        report = existing["handle"]
        if re.search(r"(?:^|\s)#frozen\b", existing["name"]):
            async def verify(effect):
                detail = effect["result"].get("detail", effect["result"])
                _require(not detail.get("refused") and detail.get("thawed"), "The owned Report was not unfrozen.",
                         step="report continuation unfreeze", outcome="unknown")
                return {"target": report}
            await keyed_effect(journal, "report continuation unfreeze", runtime=runtime, family="node", verb="unfreeze",
                               params={"handles": [report], "reason": "The same numbered session continues its Report.",
                                       "by": f"Conductor -{request['session_number']:03d}"}, verify=verify)
        text = _handoff_report_body(plan, sizes=journal.data["sizes"], recorded_at=plan["state_plan"]["after"]["updated"],
                                    author=f"Conductor -{request['session_number']:03d}", continuation=True)
        await _append_handoff_text(journal, "report continuation", runtime=runtime, target=report, text="\n\n" + text)
    else:
        text = _handoff_report_body(plan, sizes=journal.data["sizes"], recorded_at=plan["state_plan"]["after"]["updated"],
                                    author=f"Conductor -{request['session_number']:03d}")
        report = await capture_artifact(journal, "report capture", runtime=runtime,
                                         parent=journal.data.get("produce", {}).get("history_dock") or plan["program"],
                                         title=f"Conductor Report · {request['session_number']:03d}", content=text,
                                         tags=["prog-report--expand"], record_kind="report")
    journal.data["produce"]["report"] = report
    journal.save()
    human = await capture_artifact(
        journal, "report human capture", runtime=runtime, parent=report,
        title=("🗣️ For the human · continuation " + plan["state_plan"]["after"]["updated"] if existing else
               f"🗣️ For the human · Conductor Report {request['session_number']:03d}"), tags=["prog-human"],
        content=_handoff_human_body(request["report"]["human"], journal.data["sizes"], report), record_kind="human")
    journal.data["produce"]["human"] = human
    journal.save()
    name = "report human pointer"
    stored = journal.data["effects"].get(name)
    marker = "<!-- handoff-human:" + request["id"] + " -->"
    await exact_edit(journal, name, runtime=runtime, target=report,
                     search=stored["params"]["note_search"] if stored else marker,
                     replacement=stored["params"]["note_replace"] if stored else f"For the human → {human}")
    await _link_handoff_report(journal, runtime=runtime, report=report)
    if request["occasion"] != "handoff":
        await _handoff_owner(journal, "registry close", lambda: runtime.close_handoff_row(
            journal.program, request["session_number"], report, journal=journal))
    if plan["halt_pins"]:
        async def verify(effect):
            detail = effect["result"].get("detail", effect["result"])
            _require(not detail.get("refused") and detail.get("pinned"), "The HALT pins were not acknowledged.",
                     step="halt pins", outcome="unknown")
            return {"readback": {"pinned": detail["pinned"]}}
        await keyed_effect(journal, "halt pins", runtime=runtime, family="node", verb="pin",
                           params={"handles": plan["halt_pins"], "reason": "These pages remain writable when the halted program resumes.",
                                   "by": f"Conductor -{request['session_number']:03d}"}, verify=verify)


async def _handoff_seat(journal, *, runtime):
    if journal.plan["input"]["occasion"] != "handoff":
        journal.data["successor"] = {"status": "not requested", "reason": "This is a terminal stop, not a context hand-over."}
        journal.save()
        return
    receipt = journal.data.get("successor")
    if receipt is None:
        context = await _context(journal.program, runtime)
        carried = list(dict.fromkeys(r["value"]["return_id"] for r in journal.data.get("observation_records", {}).values()))
        facts = _startup_facts(journal.plan, context["state"], observation_file=journal.observation_file,
                               carried_ids=carried, registry=context["registry"]) if journal.data.get("sqlite_authority") else \
            _startup_facts_legacy(journal.plan, context["state"], observation_file=journal.observation_file,
                                  carried_ids=carried, registry=context["registry"])
        journal.data["startup_facts"] = facts
        # The requested seat (if any) stays on the receipt beside its existing fields.
        journal.data["successor"] = receipt = {"status": "in progress", "phase": "intent",
                                               "number": facts["successor_number"],
                                               **_successor_seat(journal.plan["input"].get("successor"))}
        journal.save()
        await _checkpoint(runtime, "after native intent", "self-resume", journal)
        try:
            receipt.update(await _await(runtime.launch_handoff(journal=journal, facts=facts)))
            journal.save()
            await _checkpoint(runtime, "after native acknowledgement", "self-resume", journal)
        except Exception as error:
            receipt.update(status="unknown", error=str(error))
            journal.save()
    if receipt.get("status") != "bound":
        hook = getattr(runtime, "reconcile_handoff", None)
        proof = await _await(hook(journal=journal, receipt=receipt)) if hook else None
        if proof:
            receipt.update(proof)
            journal.save()
        if receipt.get("status") == "not sent" and receipt.get("not_sent") is True:
            receipt.update(await _await(runtime.launch_handoff(journal=journal, facts=journal.data["startup_facts"])))
            journal.save()
        elif receipt.get("status") == "dead" and receipt.get("dead_before_input"):
            # The stored successor is a start the launch owner's own rule proves dead before any input
            # (Claude: dead_before_input; Antigravity: agy_dead_before_input). Nothing of it exists to adopt
            # or preserve, so seat a fresh one exactly as the un-sent intent case does. The dead ids stay on
            # the receipt as the evidence they are; a start the rule cannot excuse never reaches this branch
            # and keeps today's doubt (no replacement, no absence).
            receipt["replaced_dead"] = {"ids": list(dict.fromkeys([
                *(receipt.get("replaced_dead") or {}).get("ids", []), *receipt["dead_before_input"]])),
                                        "basis": receipt.get("evidence", {}).get("basis")}
            journal.save()
            receipt.update(await _await(runtime.launch_handoff(journal=journal, facts=journal.data["startup_facts"])))
            journal.save()
    if receipt.get("status") != "bound":
        if receipt.get("status") == "absent" and receipt.get("absence_proven"):
            journal.data["manual_resume"] = journal.plan["handoff"]["resume_sentence"]
            journal.save()
        raise BookkeepingError(receipt.get("error") or "The successor outcome needs the existing launch reconciliation; no replacement was started.",
                               code="successor_incomplete", step="seat the successor",
                               outcome="failed" if receipt.get("status") == "absent" and receipt.get("absence_proven") else "unknown")
    journal.recovered("seat the successor")


async def _handoff_successor_record(journal, *, runtime):
    receipt = journal.data["successor"]
    if receipt["status"] != "bound":
        return
    if journal.data.get("sqlite_authority"):
        journal.data["successor_recorded"] = {"number": receipt.get("number"), "target": receipt.get("target")}
        journal.save()
        return
    _, note = await runtime.wf.read_note(journal.plan["state"]["handle"])
    live = _record(note, journal.plan["state"]["key"], required=True)
    _require(isinstance(live.get("handoff"), dict),
             "The live hand-over block changed before successor recording; preserve it and reconcile the bound successor.",
             code="state_conflict", step="record successor", outcome="unknown")
    desired = copy.deepcopy(live)
    target_backend = ("claude" if receipt["target"].startswith("cc-")
                      else "antigravity" if receipt["target"].startswith("agy-")
                      else "opencode")
    # A requested model/variant is recorded after the existing fields; absent, the record is unchanged.
    desired["handoff"]["successor"] = {
        "number": receipt["number"], "session_id": receipt["target"], "seated_at": receipt.get("seated_at") or _clock(runtime),
        "by": "self-resume", "backend": target_backend, **_successor_seat(journal.plan["input"].get("successor")),
    }
    if target_backend == "opencode":
        desired["handoff"]["successor"]["opencode_session_id"] = receipt["target"]
    else:
        desired["handoff"]["successor"]["execution"] = {"backend": target_backend, "id": receipt["target"]}
    await _state_phase(journal, "record successor", desired, runtime=runtime, baseline=live)
    if not receipt.get("predecessor_archived"):
        await _handoff_owner(journal, "predecessor archive", lambda: runtime.close_handoff_row(
            journal.program, journal.plan["input"]["session_number"], journal.data["produce"]["report"], journal=journal))
        receipt["predecessor_archived"] = True
        journal.save()


@asynccontextmanager
async def _handoff_mutation_section(journal, step):
    if step == "seat the successor":
        # The existing owner may wait on native readiness or a first send.
        # Keep the operation lock, not the program's short mutation section.
        yield
    else:
        async with journal.mutating_program():
            yield


# @beacon[
#   id=conductor-bookkeeping@execute_handoff,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Fail closed pre-cutover, hold the shared migration lock, and run the A->B-safe Phase 0-4 handoff saga for a full program: one pinned history Dock, one Phase-2 SQLite baton commit, Dock-parented log/Report/receipt, a W4-A CAS Report link scoped to the stopping session, a monotonic mirror and a compact <=2 KiB receipt. A Conductor that no longer holds the program is refused before the stop, the tidy or a seated successor, and a superseded root policy stub is stripped once a distinct StageConfiguration is live. After card and exact final publication the input is cut to identity; uncertain successors and return evidence are retained without replacing a doubtful launch. Quick programs and bare test doubles keep the legacy orchestration seam.,
# ]
async def execute_handoff(program: str, request: dict, *, runtime) -> dict:
    """Fail closed before cutover, then run the bounded Phase 0-4 handoff saga for a full program."""
    from engine.prog.bookkeeping import acquire_bookkeeping_shared_lock
    if not _engine_backed(runtime):
        return await _execute_handoff_legacy(program, request, runtime=runtime)
    _require_execution_store(runtime)
    with acquire_bookkeeping_shared_lock():
        submitted = getattr(request, "submitted_text", None) or yaml.safe_dump(
            {"handoff_request": dict(request)}, sort_keys=False)
        request = parse_handoff_file(submitted, program)
        plan = await _saved_handoff(program, request, runtime=runtime)
        if plan and _operation_finished(plan):
            return copy.deepcopy(plan)
        plan = plan or await plan_handoff(program, request, runtime=runtime)
        if plan["state"]["kind"] != "full":
            return await _execute_handoff_legacy(program, request, runtime=runtime)
        return await _execute_handoff_saga(plan, runtime=runtime)


async def _execute_handoff_saga(plan, *, runtime):
    from conductor_fence import require_conductor_hold
    require_conductor_hold(plan["program"])
    _require(plan["state_plan"]["selection_complete"],
             "Every entry in the reviewed tidy inventory needs its keep or retire disposition before execution.")
    journal = OperationJournal(plan, directory=getattr(runtime, "journal_directory", None))
    journal.runtime = runtime
    async with journal.executing():
        if journal.data and _operation_finished(journal.data):
            return await _flush_finished_observations(copy.deepcopy(journal.data))
        journal.initialize()
        plan = journal.plan
        plan["sqlite_authority"] = True
        journal.data["sqlite_authority"] = True
        journal.save()
        try:
            _record_phase0(journal, runtime)
            dock = await _ensure_history_dock(journal, runtime=runtime)
            for step in plan["steps"]:
                if journal.data["steps"].get(step, {}).get("status") == "completed":
                    continue
                async with _handoff_mutation_section(journal, step):
                    journal.step(step, "in progress")
                    if step == "export":
                        if not journal.data.get("sqlite_authority"):
                            _, note = await runtime.wf.read_note(plan["state"]["handle"])
                            _require(_digest(note) == plan["export"]["sha256"],
                                     "The state changed after preflight; preserve the live note and reconcile this plan.",
                                     code="state_conflict", step="export", outcome="unknown")
                        journal.data["export"] = copy.deepcopy(plan["export"])
                        journal.save()
                    elif step == "log and tidy":
                        await _handoff_log_and_tidy(journal, runtime=runtime)
                    elif step == "write the baton":
                        # The Working-note captures exist before the baton commits, so the baton row
                        # records their real APs, never the $chat_note placeholders.
                        await _handoff_baton(journal, runtime=runtime)
                        _commit_sqlite_handoff(journal, runtime=runtime,
                                               log_handle=journal.data["produce"].get("log"))
                        await _carry_handoff_observations(journal, runtime=runtime)
                        await publish_receipt(journal, runtime=runtime, create_only=True)
                    elif step == "check records":
                        checked = await _await(runtime.check_records(plan, journal=journal))
                        journal.data["records_check"] = checked
                        journal.save()
                        _require(not checked.get("errors"), f"Records check failed: {checked.get('errors')}",
                                 code="records_invalid", step=step)
                    elif step == "file the account":
                        await _handoff_account(journal, runtime=runtime)
                    elif step == "link HTML":
                        if plan["html_link"].get("command"):
                            await _handoff_owner(journal, "HTML landing", lambda: runtime.land_handoff_html(
                                plan["input"]["card"]["report"], journal.data["produce"]["human"], journal=journal))
                        else:
                            journal.data.setdefault("owner_effects", {})["HTML landing"] = {
                                "status": "completed", "result": copy.deepcopy(plan["html_link"])}
                            journal.save()
                    elif step == "freeze":
                        for kind in ("human", "report"):
                            await _freeze_artifact(
                                journal, "report human freeze" if kind == "human" else "report freeze",
                                runtime=runtime, target=journal.data["produce"][kind],
                                source=plan["state"]["handle"])
                    elif step == "seat the successor":
                        await _handoff_seat(journal, runtime=runtime)
                    elif step == "record successor":
                        await _handoff_successor_record(journal, runtime=runtime)
                    elif step == "card":
                        await _handoff_owner(journal, "card", lambda: runtime.write_card(
                            plan["program"], plan["card"], journal=journal))
                    journal.step(step, "completed")
                    journal.recovered(step)
                    await _checkpoint(runtime, "after handoff step", step, journal)
            await _render_state_mirror(journal, runtime=runtime)
        except Exception as error:
            step = error.step if isinstance(error, BookkeepingError) else journal.data.get("current_step", "handoff")
            journal.failure(step, error.outcome if isinstance(error, BookkeepingError) else "failed", str(error))
        journal.data["outcome"] = ("unknown" if any(v["outcome"] == "unknown" for v in journal.data.get("pending", {}).values())
                                    else "failed" if journal.data.get("pending") else "completed")
        journal.data["next"] = (
            "The authored stop is recorded; the live state and receipt hold the actual successor facts."
            if journal.data["outcome"] == "completed"
            else "Reconcile the named unfinished effect and the preserved successor evidence; "
                 "do not start a replacement.")
        journal.save()
        try:
            await publish_receipt(journal, runtime=runtime, final=True)
        except BookkeepingError as error:
            journal.failure(error.step, error.outcome, str(error))
        _record_terminal(journal, runtime)
        _finish_operation(journal, runtime=runtime)
        return copy.deepcopy(journal.data)


async def _execute_handoff_legacy(program: str, request: dict, *, runtime) -> dict:
    """Replay a finished stop, or resume its full input through the final receipt and cut."""
    submitted = getattr(request, "submitted_text", None) or yaml.safe_dump({"handoff_request": dict(request)}, sort_keys=False)
    request = parse_handoff_file(submitted, program)
    plan = await _saved_handoff(program, request, runtime=runtime)
    if plan and _operation_finished(plan):
        return await _flush_finished_observations(copy.deepcopy(plan))
    plan = plan or await plan_handoff(program, request, runtime=runtime)
    from conductor_fence import require_conductor_hold
    require_conductor_hold(plan["program"])   # before the stop, the tidy or a successor is seated
    _require(plan["state_plan"]["selection_complete"],
             "Every entry in the reviewed tidy inventory needs its keep or retire disposition before execution.")
    journal = OperationJournal(plan, directory=getattr(runtime, "journal_directory", None))
    journal.runtime = runtime
    async with journal.executing():
        if journal.data and _operation_finished(journal.data):
            return copy.deepcopy(journal.data)
        journal.initialize()
        plan = journal.plan
        try:
            for step in plan["steps"]:
                if journal.data["steps"].get(step, {}).get("status") == "completed":
                    continue
                async with _handoff_mutation_section(journal, step):
                    journal.step(step, "in progress")
                    if step == "export":
                        _, note = await runtime.wf.read_note(plan["state"]["handle"])
                        _require(_digest(note) == plan["export"]["sha256"],
                                 "The state changed after preflight; preserve the live note and reconcile this plan.",
                                 code="state_conflict", step="export", outcome="unknown")
                        await _cleanup_superseded_root_stub(plan, runtime)
                        journal.data["export"] = copy.deepcopy(plan["export"])
                        journal.save()
                        await publish_receipt(journal, runtime=runtime, create_only=True)
                    elif step == "log and tidy":
                        await _handoff_log_and_tidy(journal, runtime=runtime)
                    elif step == "write the baton":
                        await _handoff_baton(journal, runtime=runtime)
                        await _carry_handoff_observations(journal, runtime=runtime)
                    elif step == "check records":
                        checked = await _await(runtime.check_records(plan, journal=journal))
                        journal.data["records_check"] = checked
                        journal.save()
                        _require(not checked.get("errors"), f"Records check failed: {checked.get('errors')}",
                                 code="records_invalid", step=step)
                    elif step == "file the account":
                        await _handoff_account(journal, runtime=runtime)
                    elif step == "link HTML":
                        if plan["html_link"].get("command"):
                            await _handoff_owner(journal, "HTML landing", lambda: runtime.land_handoff_html(
                                plan["input"]["card"]["report"], journal.data["produce"]["human"], journal=journal))
                        else:
                            journal.data.setdefault("owner_effects", {})["HTML landing"] = {
                                "status": "completed", "result": copy.deepcopy(plan["html_link"])}
                            journal.save()
                    elif step == "freeze":
                        for kind in ("human", "report"):
                            await _freeze_artifact(
                                journal, "report human freeze" if kind == "human" else "report freeze", runtime=runtime,
                                target=journal.data["produce"][kind], source=plan["state"]["handle"])
                    elif step == "seat the successor":
                        await _handoff_seat(journal, runtime=runtime)
                    elif step == "record successor":
                        await _handoff_successor_record(journal, runtime=runtime)
                    elif step == "card":
                        await _handoff_owner(journal, "card", lambda: runtime.write_card(
                            plan["program"], plan["card"], journal=journal))
                    journal.step(step, "completed")
                    journal.recovered(step)
                    await _checkpoint(runtime, "after handoff step", step, journal)
        except Exception as error:
            step = error.step if isinstance(error, BookkeepingError) else journal.data.get("current_step", "handoff")
            journal.failure(step, error.outcome if isinstance(error, BookkeepingError) else "failed", str(error))
        journal.data["outcome"] = ("unknown" if any(v["outcome"] == "unknown" for v in journal.data.get("pending", {}).values())
                                    else "failed" if journal.data.get("pending") else "completed")
        journal.data["next"] = (
            "The authored stop is recorded; the live state and receipt hold the actual successor facts." if journal.data["outcome"] == "completed"
            else "Reconcile the named unfinished effect and the preserved successor evidence; do not start a replacement.")
        journal.save()
        try:
            await publish_receipt(journal, runtime=runtime, final=True)
        except BookkeepingError as error:
            journal.failure(error.step, error.outcome, str(error))
        _finish_operation(journal, runtime=runtime)
        return copy.deepcopy(journal.data)


def _utc(value, *, milliseconds=False):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000 if milliseconds else value, timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, str) and value:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return None


# @beacon[
#   id=conductor-bookkeeping@seat_return_evidence,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read the shared card verdict and retained terminal evidence for one stable seat completion episode: Claude exact result, Antigravity input receipt with generation and RPC cursor, or OpenCode own idle marker. Unavailable clocks and identities stay unavailable; no private phase reader, wait or model is started.,
# ]
def seat_return_evidence(target, *, program):
    """Native evidence only; repeated stopped-seat reads retain the same generation and clock. An Antigravity seat
    is identified as the return router's snapshot holds it: the host record's newest input, generation and RPC
    cursor, read through the one turn adapter, with that input's own receipt response clock."""
    if target.startswith("agy-"):
        import seat_turn
        turn = seat_turn.turn_end(target)
        record = (turn.evidence or {}).get("record") or {}
        mid, generation, cursor = record.get("last_input_uuid"), record.get("generation"), record.get("last_rpc_cursor")
        if turn.phase not in ("done", "attention") or not mid or generation is None or cursor is None:
            return None
        receipt = (turn.evidence or {}).get("receipt")
        if not isinstance(receipt, dict) or receipt.get("message_uuid") != mid:
            import oc_agy
            receipt = oc_agy.call(oc_agy.connect(wait=False), "receipt", execution_id=target, message_uuid=mid)
        if not isinstance(receipt, dict) or receipt.get("message_uuid") != mid or not receipt.get("responded"):
            return None
        clock = _utc(receipt.get("response_at"))
        if not clock:
            return None
        return {"program": program, "return_id": _digest([program, target, mid, generation, cursor]),
                "returned_at": clock, "kind": "seat", "target_session": target,
                "completion_basis": "Antigravity input receipt response_at with its host generation and RPC cursor",
                "completion_input_id": mid, "completion_generation": generation, "completion_cursor": cursor}
    if target.startswith("cc-"):
        import oc_claude
        status = oc_claude.status(target)
        record, result = status["record"], status.get("last_result")
        if status["phase"] not in ("done", "attention") or not result or not record.get("last_input_uuid"):
            return None
        clock = _utc(record.get("last_activity_at"))
        if not clock or not result.get("cursor"):
            return None
        return {"program": program, "return_id": _digest([program, target, record["last_input_uuid"], result["cursor"]]),
                "returned_at": clock, "kind": "seat", "target_session": target,
                "completion_basis": "Claude own terminal result cursor and host last_activity_at observation",
                "completion_input_id": record["last_input_uuid"], "completion_cursor": result["cursor"]}
    import seat_turn
    from oc_client import oc_get, msg_type
    turn = seat_turn.turn_end(target)
    phase, messages, reason = turn.phase, turn.evidence.get("messages"), "; ".join(turn.reasons)
    if phase != "done" or not messages:
        return None
    session = oc_get(f"/api/session/{target}")
    born = (session.get("time") or {}).get("created")
    idle = messages[-1]
    clock = (idle.get("time") or {}).get("created")
    if not idle.get("id") or clock is None or born is None or clock < born:
        return None
    own = [m for m in messages if msg_type(m) == "assistant" and (m.get("time") or {}).get("completed") and
           (m.get("time") or {}).get("created", 0) >= born]
    if not own:
        return None
    return {"program": program, "return_id": _digest([program, target, idle["id"], own[-1]["id"]]),
            "returned_at": _utc(clock, milliseconds=True), "kind": "seat", "target_session": target,
            "completion_basis": "OpenCode own closing idle marker time.created",
            "completion_id": idle["id"], "completion_call_id": own[-1]["id"], "completion_note": reason}


def _relay_state(series, *, room=None):
    """Read the migrated Room projection, borrowing a supplied Room and closing an owned reader."""
    if room is None:
        from engine.room import Room
        from engine.store import Store
        with Store.reader() as store:
            return _relay_state(series, room=Room(store))
    answer = room.relay_status(series)
    if not answer.get("ok"):
        error = answer.get("error") or {}
        if error.get("code") == "not_found":
            return None
        raise BookkeepingError(
            f"Room could not read relay {series}: {error.get('message') or error}",
            code=error.get("code") or "relay_unreadable")
    return answer["data"]


# @beacon[
#   id=conductor-bookkeeping@relay_return_evidence,
#   slice_labels=opc-basic,opc-program-core,opc-relay-series,
#   kind=ast,
#   comment=Read terminal and consumed interim evidence only through Room.relay_status on a read-only Store; preserve exact stop identities and real interim observation clocks, propagate migration pending and close only owned readers.,
# ]
def relay_return_evidence(series, *, program, observed_at=None, room=None):
    """Use SQLite's terminal stop identity; a consumed interim needs the actual wait observation clock."""
    state = _relay_state(series, room=room)
    if state is None:
        return None
    outcome = state.get("outcome")
    if not outcome or not state.get("ended"):
        interim = state.get("interim_return") or {}
        if interim.get("report") and interim.get("consumed") is True and observed_at:
            return {"program": program, "return_id": _digest([program, series, interim["report"], "interim"]),
                    "returned_at": observed_at, "kind": "relay", "series": series,
                    "completion_report": interim["report"],
                    "completion_basis": "The existing relay interim report and actual terminal wait observation clock"}
        return None
    clock = _utc(state["ended"])
    return {"program": program, "return_id": _digest([program, state.get("series", series), state["ended"], outcome]),
            "returned_at": clock, "kind": "relay", "series": series,
            "completion_basis": "The relay owner's terminal outcome and ended clock"}


def _native_id(output, compiled):
    if compiled["owner"] == "relay":
        return compiled["parsed"].get("series")
    if compiled["verb"] == "resume":
        return compiled["parsed"].get("sid")
    from oc_receipt import read_receipt
    receipt = read_receipt(output)
    session = receipt.get("session") if isinstance(receipt, dict) else None
    return session if isinstance(session, str) and session else None


def _send_evidence(target, socket, *, before=None, before_read=True):
    """Read the existing native receipt or stamped user input; never send for reconciliation.
    A resume is proved only by input newer than the prior-input witness `before`; an unread
    witness (`before_read` false) is unknown, not absent, and proves nothing."""
    if not before_read:
        return None
    if target.startswith("cc-"):
        import oc_claude
        from oc_backend import connect
        status = oc_claude.status(target)
        record = status["record"]
        mid = record.get("last_input_uuid")
        if not mid or (before is not None and mid == before):
            return None
        receipt = connect(require_seats=False).call("receipt", execution_id=target, message_uuid=mid)
        stamp = (receipt or {}).get("stamp") or {}
        if stamp.get("socket") != socket or receipt.get("status") in ("withheld", "uncertain", "cancelled", "stale"):
            return None
        if receipt.get("status") in ("accepted", "started", "completed") or receipt.get("acknowledged") or receipt.get("delivered"):
            return {"input_id": mid, "receipt": receipt, "basis": "The existing Claude durable input receipt."}
        return None
    from oc_client import oc_inbox, oc_messages, msg_type
    messages = oc_messages(target)
    inbox = oc_inbox(target)
    pending = inbox if isinstance(inbox, list) else (inbox.get("messages") or []) if isinstance(inbox, dict) else []
    history = messages
    if before is not None:
        # Accept history only after the recorded witness; a history without that id proves nothing.
        index = next((i for i, message in enumerate(messages) if message.get("id") == before), None)
        history = messages[index + 1:] if index is not None else []
    for message in reversed([*history, *pending]):
        stamp = (message.get("metadata") or {}).get("stamp") or message.get("stamp") or {}
        if msg_type(message) == "user" and stamp.get("socket") == socket:
            return {"input_id": message["id"], "basis": "The existing stamped OpenCode input in native history or inbox."}
    return None


_CUT_TITLE = re.compile(r"· earlier record, cut at -(\d+)(?: · (\d{4}-\d{2}-\d{2})(?: (\d{6})Z)?)?\s*$")
_ORDINAL_LINE = re.compile(r"^\W*earlier record\b", re.I)


def _earlier_record_key(record, root_note):
    """The cut-chronology key of one discovered earlier-record Dock: (numbered,
    NNN, date, time) from the cut owner's title suffix, else from the first
    `cut at -NNN` on the root-note line that names it, else the unnumbered
    fallback (not an age)."""
    match = _CUT_TITLE.search(record.get("title") or "")
    if match:
        return (1, int(match[1]), match[2] or "", match[3] or "")
    identifiers = {str(record.get("handle") or ""), str(record.get("dock") or ""),
                   str(record.get("dock") or "")[:8]} - {""}
    for line in (root_note or "").splitlines():
        if not _ORDINAL_LINE.match(line):
            continue
        number = re.search(r"cut at -(\d+)", line)
        if not number:
            continue
        from oc_view_story import _references
        if identifiers & set(_references(line)):
            return (1, int(number[1]), "", "")
    return (0, 0, "", "")


def _earlier_record_order(records, root_note):
    """One stable oldest-first order for the discovered earlier-record Docks.

    The discovery owner's order (cut ledger, root note, siblings) is not
    chronology. Numbered records are keyed by the cut owner's title suffix
    (`· earlier record, cut at -NNN`, then the date, then the time, added only
    when the plainer name was taken), so the key follows cut order; a
    hand-made record with a plain title takes its NNN from the root-note line
    that names it. A record with no ordinal in either place falls back, for
    compatibility only, before every numbered record — that place is not an
    established age, and no metadata proves an unnumbered Dock older. The
    owner's own discovery order breaks every remaining tie."""
    decorated = sorted(range(len(records)),
                       key=lambda index: _earlier_record_key(records[index], root_note))
    return [records[index] for index in decorated]


def _retained_anchor_order(nodes, events, root_id, program_ap, placements):
    """The inventory's in-memory retained-anchor evidence for every archived subtree root the
    recorded placements name as an anchor: the archive serving order is a display projection,
    and the root's own archive export plus the snapshot the referring placement event cites are
    what decide where it stands. Returns {root: {"witnesses": [...], "unavailable": [...]}} —
    one witness per distinct referring event, full (with the snapshot's ordered siblings) when
    that event cites a snapshot, else one priority-only witness from the archive export alone
    (the forward case, where only a cut receipt names the root and cites no snapshot). A root is
    selected only when its marker says it is an archive subtree root, it is not a cut-moved
    root, some placement's after or before names it, and its current physical parent equals that
    placement's original parent. Each failed check is one unavailable string naming the check
    and the file: nothing here raises for evidence it cannot read, writes anything, or searches
    for a file the marker and the event do not name. Parsed files are cached by exact path
    within one call, so every referring root shares one read of each file."""
    from oc_archive_cut import ScryArtifacts, program_tree
    from oc_archive_inventory import inventory_from_snapshot, parent_cycles, unix_time

    cache = {}

    def read_file(value):
        """One parsed read per exact path in this call, with its observed sha-256."""
        path = ScryArtifacts.local_path(value)
        key = str(path)
        if key in cache:
            return cache[key]
        try:
            data = path.read_bytes()
        except OSError as error:
            cache[key] = {"error": f"could not be read ({error})"}
            return cache[key]
        found = {"digest": sha256(data).hexdigest()}
        try:
            found["json"] = json.loads(data.decode("utf-8"))
        except (UnicodeError, ValueError) as error:
            cache[key] = {"error": f"is not readable JSON ({error})"}
            return cache[key]
        cache[key] = found
        return found

    def placement_of(item):
        return item.get("placement") if isinstance(item, dict) and isinstance(item.get("placement"), dict) else {}

    def archive_evidence(row, marker):
        """The archive export's root record and header, validated against the marker:
        ({record, digest, exported_at}, None), or (None, reason)."""
        found = read_file(marker.get("archive_file"))
        name = marker.get("archive_file")
        if found.get("error"):
            return None, f"the archive export named by the marker ({name}) {found['error']}"
        parsed = found["json"]
        try:
            exported = parse_archive_export(parsed, source_path=Path(name))
        except NexusAdapterError as error:
            return None, f"the archive export named by the marker ({name}) is not a verified export: {error}"
        header = exported.archive
        if str(row["id"]) not in [str(r) for r in header.get("root_ids") or ()]:
            return None, f"the archive export named by the marker ({name}) does not hold the root in its root_ids"
        if header.get("exported_at") != marker.get("exported_at"):
            return None, (f"the archive export named by the marker ({name}) was exported at "
                          f"{header.get('exported_at')!r}, not the marker's {marker.get('exported_at')!r}")
        claimed = [r for r in exported.nodes if r.get("id") == row["id"]]
        if len(claimed) != 1:
            return None, (f"the archive export named by the marker ({name}) holds {len(claimed)} "
                          f"records for the root, not exactly one")
        return {"record": claimed[0], "digest": found["digest"], "exported_at": header.get("exported_at")}, None

    def snapshot_witness(item, evidence, row, marker, archive):
        """One full witness from the placement event's cited snapshot, or (None, reason)."""
        found = read_file(evidence.get("snapshot"))
        name = evidence.get("snapshot")
        if found.get("error"):
            return None, f"the cited snapshot ({name}) {found['error']}"
        if found["digest"] != evidence.get("sha256"):
            return None, (f"the cited snapshot ({name}) does not match the placement event's "
                          f"evidence.sha256")
        parsed = found["json"]
        if not isinstance(parsed, dict) or not parsed.get("inventory_complete"):
            return None, f"the cited snapshot ({name}) is not marked inventory_complete"
        try:
            snapshot = parse_inventory_snapshot(parsed, source_path=Path(name))
        except NexusAdapterError as error:
            return None, f"the cited snapshot ({name}) cannot be read: {error}"
        if parent_cycles(snapshot.nodes):
            return None, f"the cited snapshot ({name}) holds a parent-pointer cycle"
        try:
            terrain = inventory_from_snapshot(parsed, root_id)
        except ValueError as error:
            return None, f"the cited snapshot ({name}) cannot be read: {error}"
        if root_id not in (terrain["root"].get("ap_id"), terrain["root"]["id"], terrain["root"]["uuid"]):
            return None, f"the cited snapshot ({name}) is not this program's inventory"
        stamp = terrain["snapshot_timestamp"]
        if unix_time(stamp) is None:
            return None, f"the cited snapshot ({name}) has no readable snapshot_timestamp"
        _proot, program, children = program_tree(terrain["root"], terrain["rows"])
        siblings = [{"id": i, "priority": program[i].get("priority")}
                    for i in children.get(row.get("parent_id")) or ()]
        held = next((s["priority"] for s in siblings if s["id"] == row["id"]), None)
        if held is None:
            return None, f"the cited snapshot ({name}) does not list the root under its original parent"
        if held != archive["record"].get("priority"):
            return None, (f"the cited snapshot ({name}) holds the root at priority {held!r}, not the "
                          f"archive record's {archive['record'].get('priority')!r}")
        return {"original_parent": row.get("parent_id"), "priority": archive["record"].get("priority"),
                "siblings": siblings, "snapshot": evidence.get("snapshot"),
                "snapshot_sha256": evidence.get("sha256"), "snapshot_timestamp": stamp,
                "dock": item.get("dock"), "position": item.get("position"),
                "archive_file": marker.get("archive_file"), "archive_sha256": archive["digest"],
                "archive_exported_at": archive["exported_at"]}, None

    def root_entry(row, named, marker):
        """One selected root's mapping entry: its witnesses and every named failure."""
        archive, reason = archive_evidence(row, marker)
        if reason:
            return {"witnesses": [], "unavailable": [reason]}
        record = archive["record"]
        if record.get("parent_id") != row.get("parent_id"):
            return {"witnesses": [], "unavailable": [
                f"the archive export named by the marker ({marker.get('archive_file')}) holds the root "
                f"under {record.get('parent_id')!r}, not the placement's original parent "
                f"{row.get('parent_id')!r}"]}
        citing = []
        for item in named:
            position = item.get("position")
            event = (events[position] if isinstance(position, int) and isinstance(events, list)
                     and 0 <= position < len(events) else None)
            evidence = event.get("evidence") if isinstance(event, dict) else None
            if isinstance(evidence, dict) and isinstance(evidence.get("snapshot"), str) and evidence["snapshot"]:
                citing.append((item, evidence))
        witnesses, unavailable = [], []
        if citing:
            seen = set()
            for item, evidence in citing:
                key = (item.get("dock"), item.get("position"))
                if key in seen:
                    continue  # one witness per distinct referring event
                seen.add(key)
                witness, reason = snapshot_witness(item, evidence, row, marker, archive)
                if witness:
                    witnesses.append(witness)
                if reason:
                    unavailable.append(reason)
        else:  # the forward case: no snapshot-citing event references the root
            item = named[0]
            witnesses.append({"original_parent": row.get("parent_id"), "priority": record.get("priority"),
                              "siblings": None, "snapshot": None, "snapshot_sha256": None,
                              "snapshot_timestamp": None, "dock": item.get("dock"),
                              "position": item.get("position"), "archive_file": marker.get("archive_file"),
                              "archive_sha256": archive["digest"],
                              "archive_exported_at": archive["exported_at"]})
        return {"witnesses": witnesses, "unavailable": unavailable}

    rows = {}
    for row in nodes or ():
        identifier = row.get("id") if isinstance(row, dict) else None
        if identifier and identifier not in rows:
            rows[identifier] = row
    referring = {}
    for moved_id, items in (placements or {}).items():
        for item in items or ():
            value = placement_of(item)
            for key in ("after", "before"):
                anchor = value.get(key)
                if isinstance(anchor, str) and anchor:
                    referring.setdefault(anchor, []).append(item)
    out = {}
    for anchor_id, items in referring.items():
        row = rows.get(anchor_id)
        if row is None:
            continue
        marker = row.get("_nexus_archive")
        if not isinstance(marker, dict) or marker.get("archive_root") != row["id"]:
            continue  # a live-served anchor keeps today's path
        if anchor_id in placements:
            continue  # a cut-moved root's own placement decides it; it anchors nothing here
        named = [item for item in items if placement_of(item).get("original_parent") == row.get("parent_id")]
        if not named:
            continue  # physically elsewhere: the existing gone behaviour stands
        try:
            out[anchor_id] = root_entry(row, named, marker)
        except (OSError, UnicodeError, ValueError, KeyError, TypeError, IndexError) as error:
            out[anchor_id] = {"witnesses": [],
                              "unavailable": [f"the retained-anchor evidence could not be read ({error})"]}
    return out


# @beacon[
#   id=conductor-bookkeeping@BookkeepingRuntime,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Adapt the shared Workflowy native start wait card and records owners to returns and hand-overs using stable launchers; relay reconciliation borrows Room or closes its own read-only Store without legacy state or relaunch. Preserve inventory refusals and native evidence; return_loop hands adopted waits to the Switchboard without adopting a program itself.,
# ]
class BookkeepingRuntime:
    """Reuse step and stop owners, SQLite relay evidence and a bounded active-scope inventory."""
    # A real runtime is the one class the saga trusts with the engine authority; a test double
    # monkeypatched onto this module name never carries it, so the return lane keeps its old seam.
    _IS_REAL_BOOKKEEPING_RUNTIME = True

    def __init__(self, wf=None, *, journal_directory=None, store=None, bookkeeping=None, room=None):
        from published_source import stable_entry
        self.wf = wf
        self.journal_directory = journal_directory
        self.launcher = str(stable_entry("scripts/oc.sh", origin=__file__))
        self.store = store
        self.bookkeeping = bookkeeping
        self.room = room

    async def children(self, parent):
        """Read only the direct depth-1 children of one node; never recurse."""
        value = _scry_value(await self.wf.call("node", "scry", {
            "root_handle": parent, "depth": 1, "allow_anchor_dock": True,
            "include_archives": True, "size_limit": 0}), parent)
        rows = _scry_rows(value)
        root_id = rows[0]["id"] if rows else parent
        return [row for row in rows if row.get("parent_id") == root_id]

# @beacon[
#   id=conductor-bookkeeping@BookkeepingRuntime.scope_inventory,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Normalize only the requested active scopes: ancestor spines clipped strictly at the program (never read above it), their depth-1 siblings and the target subtrees; every excluded identity is resolved to both UUID and AP before any deep read, program and excluded Docks are never deep-scried, completed/#frozen siblings outside the requested spines are excluded, and zero history-Dock children are read.,
# ]
    async def scope_inventory(self, program, *, scope_handles=(), exclude_docks=()):
        """Normalize only the active scope spines and their immediate context; zero history children.

        Ancestor spines are clipped strictly at ``program`` (never read above it), every excluded
        identity is resolved to both its UUID and its ``[ap:CORE]`` before any deep read, and a
        deep ``node.scry`` is skipped for the program itself and for an excluded Dock."""
        wf = self.wf
        root_name, root_note = await wf.read_note(program)
        shallow = _scry_value(await wf.call("node", "scry", {
            "root_handle": program, "depth": 1, "allow_anchor_dock": True,
            "include_archives": True, "size_limit": 0}), program)
        rows = _scry_rows(shallow)
        _require(bool(rows), "The program root did not resolve.", code="state_invalid")
        root = rows[0]
        root.update(name=root_name, note=root_note)
        root_ids = {value for value in (root.get("id"), root.get("ap_id")) if isinstance(value, str)}
        by_id, order = {}, []

        def add(row):
            identifier = row.get("id")
            if identifier and identifier not in by_id:
                row.setdefault("completed", False)
                by_id[identifier] = row
                order.append(identifier)

        add(root)
        try:
            state_row = _runtime_bookkeeping(self).get_state(_runtime_store(self), program)
        except Exception:
            state_row = None

        # 1. The requested spines, clipped at program: an ancestor above it is neither added nor
        #    descended into (the ancestors reply itself necessarily names the rows above it).
        spines, named, spine_ids = [], set(scope_handles), set()
        for handle in scope_handles:
            reply = _reply(await wf.call("node", "ancestors", {"node_handle": handle, "detail": "full"}))
            spine = reply.get("rows") or (reply.get("detail") or {}).get("rows") or []
            start = next((index for index, row in enumerate(spine)
                          if row.get("id") in root_ids or row.get("ap_id") in root_ids), None)
            clipped = [dict(row) for row in spine[start:]] if start is not None else []
            spines.append(clipped)
            for row in clipped:
                for value in (row.get("id"), row.get("ap_id")):
                    if isinstance(value, str):
                        spine_ids.add(value)
        for row in rows[1:]:
            if named & {value for value in (row.get("id"), row.get("ap_id")) if isinstance(value, str)}:
                named.update(value for value in (row.get("id"), row.get("ap_id")) if isinstance(value, str))

        # 2. Every excluded identity, in BOTH spellings, from the shallow rows first and only a
        #    node.resolve when a side is missing — before any deep scry can descend into it.
        excluded = set()
        for handle in (*exclude_docks, (state_row or {}).get("history_dock_ap")):
            if not isinstance(handle, str) or not handle:
                continue
            match = next((row for row in rows if handle in (row.get("id"), row.get("ap_id"))), None)
            if match is not None:
                excluded.update(value for value in (match.get("id"), match.get("ap_id")) if isinstance(value, str))
                continue
            uuid, ap = await _resolve_identity(self, handle)
            excluded.update(value for value in (handle, uuid, ap) if isinstance(value, str))
        for row in rows[1:]:
            identity = {value for value in (row.get("id"), row.get("ap_id")) if isinstance(value, str)}
            if identity & named or identity & spine_ids:
                continue
            if _is_history_row(row) or row.get("completed") is True or _row_is_frozen(row):
                excluded.update(identity)

        for row in rows[1:]:
            add(row)

        # 3. Each clipped ancestor's depth-1 context (sibling spec artifacts stay visible), then
        #    ONLY the target scope's own deep subtree.
        for clipped in spines:
            for row in clipped:
                if _excluded_identity(row, excluded):
                    continue
                add(row)
                sub = _scry_value(await wf.call("node", "scry", {
                    "root_handle": row.get("id"), "depth": 1, "allow_anchor_dock": True,
                    "include_archives": True, "size_limit": 0}), row.get("id"))
                for child in _scry_rows(sub):
                    if child.get("parent_id") == row.get("id") and not _excluded_identity(child, excluded):
                        add(child)
        for handle in scope_handles:
            if handle in root_ids or handle in excluded or _excluded_identity(
                    {"id": handle, "ap_id": handle}, excluded):
                continue
            deep = _scry_value(await wf.call("node", "scry", {
                "root_handle": handle, "allow_anchor_dock": True,
                "include_archives": True, "size_limit": 0}), handle)
            for row in _scry_rows(deep):
                add(row)
        nodes = [by_id[identifier] for identifier in order
                 if not _under_excluded(by_id[identifier], by_id, excluded, root.get("id"))]
        return {"root": root["id"], "nodes": nodes, "earlier_records": [], "placements": {},
                "dock_root_order": {}, "retained_anchor_order": {}}

    async def preflight(self, context, parsed, jobs):
        import oc_seat
        for job in jobs:
            compiled = job.get("compiled_start")
            if job["mode"] == "create":
                project_socket({"page": parsed["page"], "tree": context["tree"]}, job)
            if not compiled:
                continue
            if compiled["owner"] == "relay":
                await _resolve_reference(self, compiled["parsed"]["series"], context["tree"])
                continue
            args = compiled["parsed"]
            try:
                if args.get("agent") and job["form"] == "full":
                    await asyncio.to_thread(oc_seat.cast_agent, args["agent"])
                if args.get("row"):
                    oc_seat.checked_row(args["row"])
                if job["mode"] in ("self", "existing") and compiled["verb"] != "resume":
                    # An existing-mode start guards its adopted pre-made socket,
                    # exactly as a self-mode start guards the submitted page.
                    socket = parsed["page"] if job["mode"] == "self" else job["handle"]
                    backend = oc_seat.seat_backend(args.get("agent"), args.get("model")) if args.get("agent") else "opencode"
                    await asyncio.to_thread(oc_seat.guard_socket, socket, False, claude=backend == "claude")
            except SystemExit as error:
                raise BookkeepingError(f"The existing seat preflight refused: {error}") from error

    # @beacon[
    #   id=conductor-bookkeeping@BookkeepingRuntime.return_loop_enabled,
    #   slice_labels=opc-basic,opc-engine,
    #   kind=ast,
    #   comment=U2 §6.3 adoption boundary (ruled 53GJN0) for U1's step: reads the Switchboard's switch for the program (the switch field of oc.sh switchboard return-status --json, through oc_switchboard.run_verb) and, only when it is live in stage 2, the program's own policy (through _context, where the conductor_fork dial lives), then decides with the one shared rule conductor_return_rules.return_loop_adopted (the fork lane decides with the same function). The switch alone never adopts; a missing or unreadable field, an unknown switch or a failed read is simply not adopted, with no refusal or warning. One answer per runtime and program, so the plan's then check and the wait's arming agree.,
    # ]
    async def return_loop_enabled(self, program):
        """U2 §6.3 boundary: whether this program's return ownership is adopted.

        Adoption is the program's own DECISION, written as its policy field ``return_loop: adopted``; the
        existing stage-2 switch (``oc.sh switchboard on --program P``) must also have it live. The switch is
        read first (a local verb child), so a program not in stage 2 costs no policy read; anything missing,
        unreadable or unknown reads as not adopted. The decision itself is the one shared rule,
        ``conductor_return_rules.return_loop_adopted``. Installing this code adopts no program.
        """
        import conductor_return_rules
        import oc_switchboard
        cache = self.__dict__.setdefault("_return_loop", {})
        if str(program) in cache:
            return cache[str(program)]
        adopted = False
        try:
            code, out = await asyncio.to_thread(oc_switchboard.run_verb,
                                                ["return-status", "--program", str(program), "--json"])
            switch = json.loads(out).get("switch") if code == 0 else None
            if conductor_return_rules.return_loop_live(switch):
                policy = (await _context(program, self)).get("policy")
                adopted = conductor_return_rules.return_loop_adopted(policy, switch)
        except Exception:  # noqa: BLE001 — an unknown switch or unreadable policy is not adopted, never a refusal
            adopted = False
        cache[str(program)] = adopted
        return adopted

    # @beacon[
    #   id=conductor-bookkeeping@BookkeepingRuntime.arm_returns,
    #   slice_labels=opc-basic,opc-engine,
    #   kind=ast,
    #   comment=U2 §6.3 custody acknowledgement through return-arm and the external-script verb boundary, never the engine store: require the same operation and receipts for every native or explicit wait target, or the synthetic clock-only target. A no-start operation with no obligations accepts the exact empty receipt, without an arming failure or caller wait. Missing custody keeps the existing bounded observers and their re-arm commands.,
    # ]
    async def arm_returns(self, request):
        """U2 §6.3 boundary: arm U1's exact targets with the return loop's owner, the Switchboard.

        Acknowledge every requested native, explicit-wait or clock-only label, or exact empty custody for a
        no-obligation operation. Otherwise U1 keeps its observers with the verb's own missing-custody reason.
        """
        import oc_switchboard
        handle, path = tempfile.mkstemp(prefix="oc-return-arm-", suffix=".json")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(request, out, ensure_ascii=False)
            code, text = await asyncio.to_thread(oc_switchboard.run_verb, ["return-arm", "--file", path, "--json"])
        finally:
            Path(path).unlink(missing_ok=True)
        try:
            got = json.loads(text) if code == 0 else None
        except ValueError:
            got = None
        operation = request.get("operation")
        from conductor_return_rules import parse_then
        targets = request.get("targets") or []
        then = parse_then(request.get("then"), jobs=[{"key": t["job"]} for t in targets if t.get("job") is not None])
        labels = {t.get("label") or "job:" + str(t.get("job")) for t in targets}
        labels.update(f"wait:{wait['key']}" for wait in then.get("waits") or [])
        if not labels and any(rule["after"].get("kind") == "clock" and rule["action"]["kind"] in ("page", "start")
                              for rule in then.get("rules") or []):
            labels.add("clock")
        wanted = {f"{operation}:{label}" for label in labels}
        named = {r.get("armed") or r.get("adopted") for r in (got or {}).get("receipts") or [] if isinstance(r, dict)}
        if isinstance(got, dict) and got.get("operation") == operation and wanted <= named and (
                bool(got.get("watches")) if wanted else not got.get("watches") and not named):
            return {"armed": True, "owner": "Switchboard", "watches": list(got.get("watches") or []),
                    "commitments": list(got.get("commitments") or []), "receipts": got.get("receipts")}
        missing = sorted(wanted - named)
        why = (f"oc.sh switchboard return-arm exit {code}: {' '.join(str(text).split())[-400:]}" if code != 0
               else f"the Switchboard acknowledged no custody of {', '.join(missing) or 'its targets'}")
        return {"armed": False, "owner": "Switchboard", "reason": why, **({"missing": missing} if missing else {})}

    async def _command(self, words, *, output_path=None):
        if output_path:
            with Path(output_path).open("ab", buffering=0) as output:
                child = await asyncio.create_subprocess_exec("bash", self.launcher, *words, stdout=output, stderr=output)
                code = await child.wait()
            return code, Path(output_path).read_text(encoding="utf-8", errors="replace")
        child = await asyncio.create_subprocess_exec("bash", self.launcher, *words,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            output, _ = await child.communicate()
            return child.returncode, output.decode("utf-8", errors="replace")
        except asyncio.CancelledError:
            # The launcher execs the waiter. This signals only the observation process.
            if child.returncode is None:
                child.terminate()
                await child.wait()
            raise

    # @beacon[
    #   id=conductor-bookkeeping@BookkeepingRuntime.start,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Run exactly the compiled existing owner through oc.sh with durable child output pid; return its raw first-send outcome and created id without a fallback or replacement launch. The resume prior-input witness is recorded by _start_job with the intent, before this owner runs. A detached PAGE executor may set commitment_labels {job key: commitment label} first: each job then starts under its own OC_SB_COMMITMENT (U2 contract YTGG90 §6.11 piece D), and an unset mapping leaves the inherited env byte for byte.,
    # ]
    async def start(self, compiled, *, journal, job):
        """The existing launcher owns admission and sending; this boundary keeps its evidence."""
        key = job["key"]
        receipt = journal.data["starts"][key]
        log = journal.directory / ("start-" + _digest(key) + ".log")
        receipt.update(output_path=str(log), started_at=_clock(self))
        journal.save()
        labels = getattr(self, "commitment_labels", None) or {}
        env = {**os.environ, "OC_SB_COMMITMENT": labels[key]} if key in labels else None
        start_argv = list(compiled["argv"])
        if (compiled["owner"] == "seat"
                and compiled["verb"] in ("quick", "dispatch", "fork", "resume")
                and "--json" not in start_argv):
            start_argv.append("--json")
        with log.open("ab", buffering=0) as output:
            child = await asyncio.create_subprocess_exec("bash", self.launcher, compiled["owner"], compiled["verb"],
                                                         *start_argv, stdout=output, stderr=output, env=env)
            receipt["pid"] = child.pid
            journal.save()
            code = await child.wait()
        text = log.read_text(encoding="utf-8", errors="replace")
        with journal.process_log.open("a", encoding="utf-8") as output:
            output.write(f"\nJob {key} · native start · raw exit {code}\n{text}\n")
        target = _native_id(text, compiled)
        return {"status": "running" if code == 0 and target else "unknown", "target": target,
                "raw_exit": code, "output": text, "kind": compiled["owner"],
                **({"error": "The native owner did not establish an accepted first send; reconcile its stored output."}
                   if code != 0 or not target else {})}

    async def _latest_input(self, target):
        if target.startswith("cc-"):
            import oc_claude
            value = await asyncio.to_thread(oc_claude.status, target)
            return value.get("last_input_uuid")
        from oc_client import oc_messages, msg_type
        messages = await asyncio.to_thread(oc_messages, target)
        return next((m["id"] for m in reversed(messages) if msg_type(m) == "user"), None)

    # @beacon[
    #   id=conductor-bookkeeping@BookkeepingRuntime.reconcile_start,
    #   slice_labels=opc-basic,opc-program-core,opc-relay-series,
    #   kind=ast,
    #   comment=Reconcile an explicit start without launching again; relay evidence reads Room.relay_status and checks outcome or owner_alive is True (whereas Room.relay_status emits three-value owner_process), leaving absent or unmatched owners unknown and propagating migration pending.,
    # ]
    async def reconcile_start(self, compiled, *, journal, job, receipt):
        """Read the native start evidence; a completed relay proves admission, not ongoing execution."""
        text = Path(receipt["output_path"]).read_text(encoding="utf-8", errors="replace") if receipt.get("output_path") else ""
        target = receipt.get("target") or _native_id(text, compiled)
        if not target:
            return None
        if compiled["owner"] == "relay":
            # The relay owns its admission and detached owner. A terminal or live owner
            # for this explicit series is evidence, never another relay.start.
            state = await asyncio.to_thread(_relay_state, target, room=self.room)
            return {"status": "running", "target": target, "kind": "relay", "evidence": state} if (
                state is not None and (state.get("owner_alive") is True or state.get("outcome"))) else {
                    "status": "unknown", "target": target, "kind": "relay"}
        socket = journal.data["produce"]["sockets"][job["key"]]
        if compiled["owner"] == "seat" and compiled["verb"] == "resume":
            proof = await asyncio.to_thread(_send_evidence, target, socket,
                                            before=receipt.get("prior_input"),
                                            before_read=receipt.get("prior_input_read") is True)
        else:
            proof = await asyncio.to_thread(_send_evidence, target, socket)
        return {"status": "running" if proof else "unknown", "target": target, "kind": "seat", "evidence": proof}

    # @beacon[
    #   id=conductor-bookkeeping@BookkeepingRuntime.wait,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Observe the exact native seat or relay through its existing bounded wait with the caller bound unchanged; cancellation ends only this observer and established completions project factual episode evidence.,
    # ]
    async def wait(self, target, *, kind, max_s, start):
        """No worker is cancelled when this caller-owned observation is withdrawn."""
        words = ["relay", "wait", "--series", target, "--max", str(max_s)] if kind == "relay" else [
            "seat", "wait", target, "--max", str(max_s)]
        code, output = await self._command(words)
        observation = None
        if code not in (2, 5):
            try:
                extra = {"observed_at": _clock(self)} if kind == "relay" else {}
                observation = await asyncio.to_thread(
                    relay_return_evidence if kind == "relay" else seat_return_evidence,
                    target, program=start.get("program", "[ap:UNAVAILABLE]"), **extra)
            except Exception:
                pass
        return {"raw_exit": code, "output": output, "observation": observation}

    async def returned_observation(self, returned, *, plan):
        """Route one returned socket to its evidence: a relay series first, then
        the seat producer with the plan's resolved caller program; an unmatched row, or one
        without a session, stays None."""
        t = _Tree(plan["context"]["tree"])
        program = plan["program"]
        rows = plan["state"]["value"].get("in_flight", []) if plan["state"]["kind"] == "full" else [
            *plan["state"]["value"].get("support", []),
            *([{"socket": plan["state"]["value"].get("active_socket"),
                "session_id": plan["state"]["value"].get("worker_sessions", [None])[-1]}]
              if plan["state"]["value"].get("worker_sessions") else [])]
        row = next((r for r in rows if _same_node(t, r.get("socket"), returned["socket"])), {})
        target = row.get("session_id") or row.get("session")
        if row.get("series"):
            value = await asyncio.to_thread(relay_return_evidence, row["series"], program=program)
            if value:
                return value
            core = re.search(r"\[ap:([A-Za-z0-9]+)\]", program)
            if core:
                directory = Path(self.journal_directory or Path.home() / ".local/state/opencode-companion/conductor-bookkeeping")
                path = directory / core[1] / "returns.jsonl"
                if path.exists():
                    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
                    return next((r for r in reversed(records) if r.get("kind") == "relay" and r.get("series") == row["series"]), None)
            return None
        return await asyncio.to_thread(seat_return_evidence, target, program=program) if target else None

    async def handler_join(self, producer):
        # The page's author is provenance. Join only an actual matching native caller,
        # never impersonate that author when a detached script executes a fork's page.
        from oc_seat import own_session_id
        caller = own_session_id()
        if caller != producer["session"]:
            return {}
        value = await self._latest_input(caller)
        return {"input_id": value} if value else {}

    async def write_card(self, program, card, *, journal):
        from program_cards import ProgramCards, _terrain, find_card, parse_note, replace_parts
        # Read the existing owner's parts on hand-over recovery. Matching authored
        # fields adopt a lost write without changing its original card stamp.
        cards = ProgramCards()
        number = (journal.plan["input"]["run"]["producer"]["conductor_number"] if journal.plan["kind"] == "step"
                  else journal.plan["input"]["session_number"])
        by = f"Conductor -{number:03d}"
        terminal = journal.plan["kind"] == "handoff" and journal.plan["input"]["occasion"] != "handoff"
        kwargs = ({**card, "state": "halted" if journal.plan["input"]["occasion"] == "halt" else "done"}
                  if terminal else {"progress": card.get("progress")})
        if journal.plan["kind"] == "handoff":
            _, children = await _terrain(self.wf, program)
            node = find_card(children)
            if node:
                parts = parse_note(node["note"])
                expected = replace_parts(parts, by=by, at=0, warn=lambda text: None, **kwargs)
                semantic = lambda part: {k: v for k, v in (part or {}).items() if k != "at"}
                if all(semantic(parts.get(key)) == semantic(value) for key, value in expected.items()):
                    return {"reconciled": True, "card": node["id"], "parts": parts}
        if journal.plan["kind"] == "step" or journal.plan["input"]["occasion"] == "handoff":
            return await cards.write(self.wf, program, by=by, progress=card.get("progress"))
        return await cards.write(self.wf, program, by=by, **kwargs)

    async def check_records(self, plan, *, journal):
        from oc_records_check import check_note
        notes = [plan["program"], plan["state"]["handle"],
                 *([plan["page"], *journal.data["produce"]["sockets"].values()] if plan["kind"] == "step" else
                   [journal.data["produce"]["log"]]), journal.data["produce"]["receipt"]]
        results, errors = {}, []
        for handle in dict.fromkeys(notes):
            _, note = await self.wf.read_note(handle)
            checked = check_note(note)
            results[handle] = checked
            errors += [{"handle": handle, **e} for block in checked for e in block["errors"]]
        context = await _context(plan["program"], self)
        return {"notes": results, "state_handle": context["state"]["handle"], "errors": errors}

    async def plan_self_resume(self, program, successor=None):
        """The existing owner's read-only self-resume dry run, with a requested seat's --model/--variant."""
        from oc_receipt import read_receipt
        code, output = await self._command(["launch", program, "--self-resume", "--dry-run", "--json",
                                            *_seat_words(successor)])
        result = {"raw_exit": code, "output": output}
        receipt = read_receipt(output)
        predecessor = receipt.get("predecessor") if isinstance(receipt, dict) else None
        if (isinstance(predecessor, dict) and type(predecessor.get("row")) is int
                and isinstance(predecessor.get("session"), str) and predecessor["session"]):
            result["predecessor"] = {"number": predecessor["row"], "session_id": predecessor["session"]}
        return result

    async def close_handoff_row(self, program, number, report, *, journal):
        from engine.room import Room
        from engine.seats import mirror
        from engine.seats import tenures as seat_tenures
        n, scope = int(number), f"program:{program}"
        room = Room.open_commands()
        try:
            answer = room.tenure(program, n, index_only=True)
            row = answer.get("data") if isinstance(answer, dict) else None
            _require(answer.get("ok") and isinstance(row, dict),
                     "The hand-over session's tenure is unavailable.", step="registry close", outcome="unknown")
            if row.get("tenure_state") == "open":
                version = int(seat_tenures.end(room.store, room.seats.roles, scope=scope, role="conductor",
                                               expect=n, ending="handed_over").version)
            else:
                version = int(row["version"])
            if report and row.get("report_ap") != report:
                seat_tenures.set_report(room.store, scope, "conductor", n, report, expected_version=version)
        finally:
            room.store.close()
        await mirror._sync_root_mirror_async(self.wf, program, _room_tenures(program))
        return {"moved": [n], "closed": [n], "report": report}

    async def activate_handoff_row(self, program, number, *, journal):
        from oc_registry import activate
        return await activate(self.wf, program, number)

    async def land_handoff_html(self, report, human, *, journal):
        from oc_html import land_report
        lines = await land_report(self.wf, report, human=[human])
        _, note = await self.wf.read_note(human)
        _require(report in note, "The HTML owner did not establish its link on the new human child.",
                 code="html_link_incomplete", step="HTML landing", outcome="unknown")
        return {"lines": lines, "human": human, "report": report,
                "readback": {"note_sha256": _digest(note), "linked": True}}

    # @beacon[
    #   id=conductor-bookkeeping@BookkeepingRuntime.launch_handoff,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Run the existing self-resume launcher once with durable typed startup facts and child output then inspect its actual registry and native evidence; a requested successor model/variant goes to both its dry-run preflight and the launch as --model/--variant; preserve created ignited bound and incomplete archival phases rather than interpreting nonzero as absence.,
    # ]
    async def launch_handoff(self, *, journal, facts):
        """The existing owner alone reserves, verifies, ignites and binds the successor.

        A requested successor seat (the file's ``successor`` mapping) is passed to
        the owner as ``--model``/``--variant``; absent, the successor inherits.
        """
        path = journal.directory / "handoff-facts.json"
        _atomic_json(path, facts)
        from conductor_handoff_facts import parse_handoff_facts
        parse_handoff_facts(path.read_text(encoding="utf-8"))
        successor = journal.plan["input"].get("successor")
        current = await self.plan_self_resume(journal.program, successor)
        _require(current["raw_exit"] == 0 and current.get("predecessor") == facts["predecessor"],
                 "The existing launch owner's current predecessor no longer matches this stop; nothing was launched.",
                 code="launch_preflight", step="seat the successor")
        receipt = journal.data["successor"]
        output_path = journal.directory / "self-resume.log"
        words = ["launch", journal.program, "--self-resume", "--handoff-facts-file", str(path), "--json",
                 *_seat_words(successor)]
        receipt.update(argv=words, output_path=str(output_path), facts_file=str(path), started_at=_clock(self))
        journal.save()
        with output_path.open("ab", buffering=0) as output:
            child = await asyncio.create_subprocess_exec("bash", self.launcher, *words, stdout=output, stderr=output)
            receipt["pid"] = child.pid
            journal.save()
            receipt["raw_exit"] = await child.wait()
        receipt["child_finished"] = True
        receipt["output"] = output_path.read_text(encoding="utf-8", errors="replace")
        journal.save()
        with journal.process_log.open("a", encoding="utf-8") as stream:
            stream.write(f"\nSelf-resume · raw exit {receipt['raw_exit']}\n{receipt['output']}\n")
        return await self.reconcile_handoff(journal=journal, receipt=receipt)

    async def _handoff_native_evidence(self, target, *, number, program):
        from oc_common import ap_core
        if target.startswith("cc-"):
            import oc_claude
            value = await asyncio.to_thread(oc_claude.status, target)
            record = value.get("record") or {}
            labels = record.get("labels") or {}
            identity = (labels.get("registry_n") == number and
                        str(labels.get("program_core") or "").upper() == (ap_core(program) or "").upper() and
                        record.get("role") == "conductor")
            return {"identity_verified": identity, "first_send": record.get("last_input_uuid"),
                    "record": record, "phase": value.get("phase")}
        if target.startswith("agy-"):
            import oc_agy

            def _read_agy():
                host = oc_agy.connect(wait=False)
                return oc_agy.state(host, target)

            record = await asyncio.to_thread(_read_agy)
            if not isinstance(record, dict):
                return {"identity_verified": False, "first_send": None, "record": None, "phase": "gone"}
            labels = record.get("labels") or {}
            identity = (
                labels.get("registry_n") == number
                and str(labels.get("program_core") or "").upper() == (ap_core(program) or "").upper()
                and record.get("role") == "worker"
                and labels.get("standing_role") == "conductor"
                and str(labels.get("result_required") or "").strip().lower() == "false"
                and "kind" not in labels
            )
            return {"identity_verified": identity, "first_send": record.get("last_input_uuid"),
                    "record": record, "phase": record.get("phase")}
        from oc_client import oc_get, oc_messages, msg_type
        import oc_stamp
        record = await asyncio.to_thread(oc_get, f"/api/session/{target}")
        meta = record.get("metadata") or {}
        identity = (meta.get("kind") == "conductor" and meta.get("conductor_n") == number and
                    (ap_core(str(meta.get("program") or "")) or "").upper() == (ap_core(program) or "").upper())
        messages = await asyncio.to_thread(oc_messages, target)
        ignition = next((m for m in messages if msg_type(m) == "user"
                         and (stamp := oc_stamp.read_send_stamp(m))
                         and stamp.get("kind") == "launch"
                         and stamp.get("leg") in (None, 1)), None)
        return {"identity_verified": identity, "first_send": ignition.get("id") if ignition else None, "record": record}

    # @beacon[
    #   id=conductor-bookkeeping@BookkeepingRuntime.reconcile_handoff,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Observe self-resume through tenure identity and accepted ignition evidence; adopt a bound successor or retain its existing recovery instructions. Reuse the launch owner's row identity and no-input death rule for inventoried, stored or bound candidates: Claude uses dead_before_input, Antigravity uses agy_dead_before_input (a Neon no-input death is state closed, not exited). A proved no-input death is replaceable, not UNKNOWN or creation absence. The seat step retains the dead ids and uses the same operation without a new retry budget. Candidates and the row it binds to come from Room.tenures; the root's two-row mirror only widens the ids already seen.,
    # ]
    async def reconcile_handoff(self, *, journal, receipt):
        """Read evidence only: an unresolved native create or send never becomes a new launch, and a successor the
        launch owner's row identity and death rule apply equally to inventoried, stored and bound candidates.
        A proved no-input death is reported for replacement without a new retry budget."""
        from oc_binding import row_session_id
        from oc_common import ap_core, extract_yaml_block
        import oc_launch
        from oc_receipt import read_receipt
        from oc_registry import closed
        number = receipt["number"]
        text = receipt.get("output", "")
        if receipt.get("output_path") and Path(receipt["output_path"]).exists():
            text = Path(receipt["output_path"]).read_text(encoding="utf-8", errors="replace")
        result = {**receipt, "output": text, "status": "unknown"}
        if not receipt.get("argv") and not receipt.get("output_path") and not receipt.get("pid"):
            # This production boundary persists argv/output_path before it can spawn
            # the owner. Their absence proves that the local intent was never sent.
            return {**result, "status": "not sent", "not_sent": True, "phase": "intent",
                    "evidence": "The production launch boundary has no persisted subprocess intent."}
        try:
            _, note = await self.wf.read_note(journal.program)
            block = extract_yaml_block(note, "program_interface")
            interface = (block if isinstance(block, dict) else {}).get("program_interface") or {}
            rows = _room_tenures(journal.program)
            live = rows                    # tenures is the complete record now: nothing is archived
            mirror_rows = interface.get("sessions")
            row = next((r for r in rows if int(r.get("number") or 0) == number), None)
            target = row_session_id(row) if row else None
            owner_receipt = read_receipt(text)
            owner_session = (
                owner_receipt.get("session")
                if isinstance(owner_receipt, dict)
                and isinstance(owner_receipt.get("session"), str)
                and owner_receipt["session"]
                and (owner_receipt.get("allocation") in ("created", "adopted")
                     or owner_receipt.get("bound") is True)
                else None
            )
            ids = [owner_session] if owner_session else []
            if target and ids and target not in ids:
                return {**result, "error": "The stored native ids and registry binding disagree; preserve both and reconcile.",
                        "candidates": ids, "binding": row}
            target = target or receipt.get("target") or owner_session
            dead = []
            if not target:
                # Creation stamps these identities; a title is never read.
                predecessor = row_session_id(journal.plan["session"])
                core = (ap_core(journal.program) or "").upper()
                existing_sids = {row_session_id(r) for r in
                                 [*rows, *(mirror_rows if isinstance(mirror_rows, list) else [])]
                                 if isinstance(r, dict) and row_session_id(r)}
                if predecessor.startswith("cc-"):
                    import oc_launch
                    _, records, why = await asyncio.to_thread(
                        oc_launch.claude_records, None, required=True, program=journal.program)
                    _require(records is not None and not why, why or "The Claude inventory is unavailable.",
                             step="seat the successor", outcome="unknown")
                    labelled = [r for r in records.values() if
                                oc_launch.conductor_matches_row(r, program=journal.program, n=number, claude=True)]
                    loose = [r for r in records.values()
                             if r["execution_id"] not in existing_sids
                             and not oc_launch.conductor_matches_row(r, program=journal.program, n=number, claude=True)
                             and oc_launch.conductor_like((r.get("labels") or {}).get("kind"), r.get("role"))
                             and ((r.get("labels") or {}).get("launched_by") == predecessor
                                  or ((r.get("labels") or {}).get("registry_n") is None
                                      and (str((r.get("labels") or {}).get("program_core") or "").upper() == core
                                           or (ap_core(str(r.get("program") or "")) or "").upper() == core)))]
                    # A Claude start this row's own labels claim, which the launch owner's rule proves dead before
                    # any input, is neither a successor to adopt nor a doubtful one: dead_before_input excuses that
                    # exact record as no earlier Conductor and no clash (ff14711c), so the seat step replaces it.
                    # The rule is applied on its own boundary, the row-stamped records; every other record, and
                    # every row-stamped start the rule cannot excuse, keeps today's doubt (no absence, no replacement).
                    dead = [r["execution_id"] for r in labelled if oc_launch.dead_before_input(r)]
                    candidates = [r["execution_id"] for r in labelled if not oc_launch.dead_before_input(r)]
                    unverified = [r["execution_id"] for r in loose]
                elif predecessor.startswith("agy-"):
                    import oc_launch
                    _, records, why = await asyncio.to_thread(
                        oc_launch.agy_records, None, required=True, program=journal.program)
                    _require(records is not None and not why, why or "The Antigravity inventory is unavailable.",
                             step="seat the successor", outcome="unknown")
                    labelled = [r for r in records.values() if
                                oc_launch.conductor_matches_row(r, program=journal.program, n=number, antigravity=True)]
                    # The Antigravity half of the Claude rule above. agy_dead_before_input is the excuse
                    # earlier_conductor and the clash check already share; Claude's dead_before_input does not
                    # apply (a Neon no-input death is state closed, not exited). A row-stamped death is
                    # replaceable, never an unverified candidate. Every other record, and every row-stamped
                    # start the rule cannot excuse, keeps today's doubt.
                    dead = [r["execution_id"] for r in labelled if oc_launch.agy_dead_before_input(r)]
                    labelled_ids = {r["execution_id"] for r in labelled}
                    candidates = [eid for eid in labelled_ids if eid not in set(dead)]
                    unverified = [r["execution_id"] for r in records.values()
                                  if r["execution_id"] not in existing_sids and r["execution_id"] not in labelled_ids
                                  and oc_launch.conductor_like((r.get("labels") or {}).get("kind"), r.get("role"),
                                                               (r.get("labels") or {}).get("standing_role"))
                                  and ((r.get("labels") or {}).get("launched_by") == predecessor
                                       or ((r.get("labels") or {}).get("registry_n") is None
                                           and (str((r.get("labels") or {}).get("program_core") or "").upper() == core
                                                or (ap_core(str(r.get("program") or "")) or "").upper() == core)))]
                else:
                    from oc_client import oc_sessions
                    import oc_launch
                    records = await asyncio.to_thread(oc_sessions)
                    candidates = [r["id"] for r in records if
                                  oc_launch.conductor_matches_row(r, program=journal.program, n=number, claude=False)]
                    unverified = [r["id"] for r in records
                                  if r["id"] not in existing_sids and r["id"] not in candidates
                                  and not r.get("parentID")
                                  and oc_launch.conductor_like((r.get("metadata") or {}).get("kind"))
                                  and ((r.get("metadata") or {}).get("launched_by") == predecessor
                                       or ((r.get("metadata") or {}).get("conductor_n") is None
                                           and (ap_core(str((r.get("metadata") or {}).get("program") or "")) or "").upper() == core))]
                if len(candidates) == 1:
                    target = candidates[0]
                elif candidates:
                    return {**result, "candidates": candidates,
                            "error": "Several native identities name the expected successor row; no replacement was launched."}
                elif unverified:
                    return {**result, "candidates": unverified,
                            "error": "An unverified native Conductor candidate remains without its row stamp; neither a successor binding nor its absence is established."}
                elif receipt.get("child_finished"):
                    # The owner finished and the complete native inventory holds no live successor. A start it
                    # proves dead before any input is no absent successor either: it is the dead case the seat
                    # step replaces, never creation absence (which prints the manual resume sentence and stops).
                    if dead:
                        return {**result, "status": "dead", "phase": "dead before input",
                                "dead_before_input": dead, "lifecycle": "replaceable",
                                "evidence": {"registry_row": row, "native_candidates": [],
                                             "basis": "The owner finished; the only native start it names died before "
                                                      "any input was accepted, which the launch owner's own rule excuses."}}
                    return {**result, "status": "absent", "phase": "no successor created", "absence_proven": True,
                            "evidence": {"registry_row": row, "native_candidates": [],
                                         "basis": "The owner finished and the complete native inventory has no successor identity."}}
            if not target:
                return {**result, "error": "No successor identity is established; the stored launch may still be running."}
            result["target"] = target
            bound = bool(row and row_session_id(row) == target)
            owner_bound = bool(
                isinstance(owner_receipt, dict)
                and owner_receipt.get("row") == number
                and owner_receipt.get("session") == target
                and owner_receipt.get("bound") is True
            )
            owner_sent = bool(owner_bound and owner_receipt.get("ignited") is True)
            # A conclusive receipt from the existing owner already establishes its
            # checks. Do not add a new host-availability gate to a successful launch.
            proof = ({"identity_verified": True, "first_send": {
                "basis": "The existing launch owner's verified binding and accepted ignition receipt.",
                "receipt": {"row": owner_receipt["row"], "session": owner_receipt["session"],
                            "bound": True, "ignited": True, "allocation": owner_receipt.get("allocation")}},
                "owner_receipt": True}
                     if bound and owner_bound and owner_sent else
                     await self._handoff_native_evidence(target, number=number, program=journal.program))
            result["native_evidence"] = proof
            result["phase"] = "ignited" if proof.get("first_send") else "created"
            # The stored successor is a start the launch owner's own rule proves dead before any input: no
            # input was ever accepted, so this is no successor to preserve and no creation absence to report.
            # Claude uses dead_before_input (ff14711c); Antigravity uses agy_dead_before_input, the same excuse
            # earlier_conductor already applies. A Neon no-input death is state closed, not exited.
            record = proof.get("record") if isinstance(proof.get("record"), dict) else None
            excused = ""
            if (record and target.startswith("cc-")
                    and oc_launch.conductor_matches_row(record, program=journal.program, n=number, claude=True)
                    and oc_launch.dead_before_input(record)):
                excused = ("The stored successor's Claude record proves it died before any input "
                           "was accepted; the launch owner's own rule excuses that start.")
            elif (record and target.startswith("agy-")
                    and oc_launch.conductor_matches_row(record, program=journal.program, n=number, antigravity=True)
                    and oc_launch.agy_dead_before_input(record)):
                excused = ("The stored successor's Antigravity record proves it died before any input "
                           "was accepted; the launch owner's own rule excuses that start.")
            if excused:
                return {**result, "status": "dead", "phase": "dead before input",
                        "dead_before_input": [target], "lifecycle": "replaceable",
                        "evidence": {"registry_row": row, "native_candidates": [], "basis": excused}}
            if not (proof.get("identity_verified") and proof.get("first_send") and bound):
                return {**result, "error": "The existing successor is not yet proved ignited and bound; follow the stored launch owner's recovery instructions.",
                        "binding": row}
            predecessor = next((r for r in rows if int(r.get("number") or 0) == journal.plan["input"]["session_number"]), None)
            archived = not any(int(r.get("number") or 0) == journal.plan["input"]["session_number"] for r in live)
            return {**result, "status": "bound", "phase": "bound", "binding": row,
                    "first_send": proof["first_send"], "seated_at": receipt.get("seated_at") or _clock(self),
                    "predecessor_archived": archived and bool(predecessor and closed(predecessor))}
        except Exception as error:
            return {**result, "error": f"The stored successor needs reconciliation: {error}"}
