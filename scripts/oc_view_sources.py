"""The boom's references block and tool mode's other-sources index: what a program's configuration and its DECISIONs
name, and who its agents are, built by script (specification [ap:GMOCN3] §5, contract [ap:547BDB] §3; the boom input
changes, Dan 2026-11-15/16).

``references(packet, wf=, packet_path=)`` returns the always-read references block every gatherer and tool mode's
answering agent get beside the frame (never the standing account's writer): ``{"text", "entries", "decisions",
"measure"}``, Markdown that begins ``### References: …``.

  A · the items the program's StageConfiguration names (a quick program: its root note's ``policy:`` block), one
      consolidated entry per item with every field it appears in, that entry's note and its qualifiers (handles,
      paths, slice-group names and ``{"tags", "root"}`` parcels);
  the curated DECISION list · each DECISION that names a reference the packet neither carries nor names elsewhere,
      with only those references (curated_decisions over decision_references).

``other_sources(packet, wf=, members=)`` is tool mode's: the same block (``references``) from the same reads, and the
index ``text`` that begins ``### Other sources``: B · the program's sessions (every live one, the newest 20
Conductors, the newest 30 others, one count line). Deterministic for the same inputs and never trimmed.

The parsers (stage_entries, policy_entries, decision_references, curated_decisions, consolidate) are pure;
session_lines reads only the usage database (read-only, two-second bound). The Workflowy reads: the StageConfiguration
when the packet does not carry it whole (found as oc_preflight finds it), one batched headings-only title read
(lightning_rod.render_nodes, archive-inclusive, scoped to the Workflowy root so an unresolved handle is listed rather
than failing the batch; unknown bare 8-hex tokens first use the cache-only node.resolve verb, so commit hashes and
other confirmed non-node tokens never enter the render batch) and, for a title the render marks 📦, one ancestry
read to tell an archived node from a live title that begins with 📦.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
from pathlib import Path
import re
import sqlite3

from oc_archive_inventory import HandleIndex

from oc_view import extract_yaml_block


TITLE_CHARS = 180          # a title is cropped here: real titles average 200 and most of their meaning is up front
LINE_CHARS = 180           # a prose value printed as a line (a quick program's authority) is cropped the same way
CONDUCTOR_LINES = 20       # Part B lists the newest 20 Conductors
OTHER_LINES = 30           # and the newest 30 other sessions (a helper only while live)
LIVE_SECONDS = 24 * 3600   # "live" for the always-listed set: busy now, or active within a day of the build
USAGE_DB_SECONDS = 2.0     # the usage database's read bound
BATCH = 150                # symbols per batched title read

# One general line per field, printed only for the fields a program populates (the catalogue [ap:QZHOPS], as listed
# in the sources check [ap:A7H46E] §2 and the specification §5.1).
FIELD_MEANINGS = {
    "deliverables": "where the output is meant to land",
    "working_directory": "the repository the workers work in",
    "orientation.source_map_roots": "the Cartographer map of that repository, for beacon.snippet and slices",
    "standing_estates": "saved views workers render",
    "standing_attachments": "material workers read directly (the program's Project Map is usually here)",
    "standing_worker_clauses": "instruction pages given to workers by role",
    "required_conductor_worker_clauses": "pages the Conductor itself follows",
    "seats.seat_clauses": "how lead seats and helpers are told to work",
    "helpers.worker_clauses": "how lead seats and helpers are told to work",
    "standing_inputs": "in-program records every worker gets first, usually the SkyView",
    "tethers": "the to-dos the program exists to serve",
    "audit_bar.bar": "the bar the program is judged by",
    "tests.protocol": "how its tests run",
    "role_manuals": "per-program manual overrides",
    "accepted.decision": "its acceptance DECISION",
    "accepted.by": "who accepted it, on what recorded authority",
    "cast": "the agent, model and level each role runs on",
    "standing_tabs": "the Workflowy tabs its workers expect",
    "job": "the job: the program's one bounded task, its contract and its first worker's prompt",
    "route": "how the worker gets its context (fork, fresh or scouted)",
    "map": "the job's Project Map",
    "maps": "the job's Project Maps",
    "worker": "the primary worker's agent",
    "authority": "Dan's words at launch, the recorded acceptance of the job",
    "row": "the job's codebook row: what kind of work it is",
}
QUALIFIERS = ("kind", "roles", "read", "load")
SKIP_KEYS = {"program", "model", "note", "revision_log"}     # the root itself, model ids, prose, history
SPLIT_FIELDS = {"accepted.decision", "accepted.by"}            # split into their handles, prose or not
POLICY_LINES = ("route", "worker", "row", "authority")
LEAF_KEYS = {"handle", "ref", "dock", "node", "subtree", "root", "location", "handles"}
GENERIC_AGENTS = {"build", "general", "plan", "explore", "conductor", "manager", "manager-gpt", "title", "summary"}

# The DECISION audit's reference grammar ([ap:PZKKRS]), so Part C counts what its census counted: a bracketed AP
# handle always; a full UUID, an 8-hex segment or a bare six-character core only when it resolves; slash-bearing paths.
AP = re.compile(r"\[ap:([A-Za-z0-9]+)\]", re.I)
UUID = re.compile(r"(?<![\w-])[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![\w-])")
SHORT = re.compile(r"(?<![\w-])[0-9a-fA-F]{8}(?![\w-])")
BARE = re.compile(r"(?<![\w-])(?=[A-Z0-9]*[A-Z])[A-Z0-9]{6}(?![\w-])")
ABSOLUTE_PATH = re.compile(r"(?<![\w:/~.-])(?:[A-Za-z]:[\\/][^\s`\"'<>|,;]+|(?:/mnt/[a-z]/|/home/|/tmp/|/var/|/opt/|"
                           r"/run/|/data/|/workspace/|/Volumes/|/etc/|/usr/|/srv/|/dev/|/root/|~/)[^\s`\"'<>|,;]+)")
RELATIVE_PATH = re.compile(r"(?<![\w:/.-])(?:\.\.?/)?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.@*+{}-]+)+\.(?:py|js|ts|tsx|jsx|md|"
                           r"txt|jsonl?|ya?ml|toml|csv|tsv|parquet|log|sh|ps1|sql|html|css|sqlite3?|db|png|pdf|zip|"
                           r"json\.gz)(?::\d+(?:[-–]\d+)?)?(?![\w])", re.I)
CODE_SPAN = re.compile(r"`([^`\n]+)`")
WHOLE_PATH = re.compile(r"^(?:/|~/|[A-Za-z]:[\\/]|\.\.?/)")
HEADING = re.compile(r"^#{1,6} \[([0-9a-f][0-9a-f-]{7,35})\] (.*)$")
METRICS = re.compile(r"\s+▸\S+(?:\s+·\s+\w+:\S+)*\s*$")
TAGS = re.compile(r"(?:\s+#[\w-]+)+\s*$")
ARCHIVE_MARK = re.compile(r"^📦\s*")
BANNER = "⚠️⚠️⚠️ ARCHIVED NODE"
_DEFAULT = object()


def _crop(text, width=TITLE_CHARS):
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[:width - 1].rstrip() + "…"


def _handle(value):
    """A whole-value Workflowy handle as written ([ap:CORE], an 8-hex segment or a UUID), normalized, or None. YAML
    reads an unquoted [ap:X] as the list ['ap:X'] (oc_preflight._handle_str); a bare 'ap:X' gets its brackets back."""
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str) \
            and re.fullmatch(r"\s*ap:[A-Za-z0-9]{3,}\s*", value[0]):
        value = f"[{value[0].strip()}]"
    if not isinstance(value, str):
        return None
    text = value.strip()
    if re.fullmatch(r"ap:[A-Za-z0-9]{3,}", text, re.I):
        text = f"[{text}]"
    if match := re.fullmatch(r"\[ap:([A-Za-z0-9]{3,})\]", text, re.I):
        return f"[ap:{match[1].upper()}]"
    if UUID.fullmatch(text) or re.fullmatch(r"[0-9a-fA-F]{8}", text):
        return text.lower()
    return None


def normal_path(value, base=None):
    """One canonical spelling of a path: Windows and WSL drives alike, `~` expanded, a trailing line suffix dropped,
    a relative path under `base` (the working directory) when one is known."""
    text = str(value).strip().strip("`\"'")
    text = re.sub(r":\d+(?:[-–]\d+)?(?::\d+)?$", "", text).replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", text):
        text = "/mnt/" + text[0].lower() + text[2:]
    elif text == "~" or text.startswith("~/"):
        text = str(Path.home()) + text[1:]
    elif not text.startswith("/") and base:
        text = base.rstrip("/") + "/" + re.sub(r"^\./", "", text)
    text = re.sub(r"/{2,}", "/", text)
    return os.path.normpath(text) if text.startswith("/") else text.rstrip("/")


def _path(value, base=None):
    """A whole-value path (an absolute WSL, Windows or home path, or a slash-bearing relative path under the working
    directory), normalized, or None. URIs, prose and anything with whitespace are not paths."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or re.search(r"\s", text) or re.match(r"^[a-z][a-z0-9+.-]*:(?://|[^\\/])", text, re.I):
        return None
    if WHOLE_PATH.match(text) or base and "/" in text:
        return normal_path(text, base)
    return None


def _field(path):
    """(the FIELD_MEANINGS key, the field as printed) for an entry's field path, list indices dropped."""
    bare = re.sub(r"\[\d+\]", "", path)
    if (".helpers.worker_clauses" in "." + bare):
        return "helpers.worker_clauses", "helpers.worker_clauses"
    parts = bare.split(".")
    for size in range(len(parts), 0, -1):
        key = ".".join(parts[:size])
        if key in FIELD_MEANINGS:
            return key, key
    while len(parts) > 1 and parts[-1] in LEAF_KEYS:
        parts.pop()
    return None, ".".join(parts)


def _split_handles(text):
    found = [f"[ap:{match[1].upper()}]" for match in AP.finditer(text)] + [match[0].lower() for match in UUID.finditer(text)]
    return list(dict.fromkeys(found))


def _walk(value, path, entries, base, context=None):
    """The generic parse: every scalar whose whole value is a handle or a path is an entry, with its entry's sibling
    note and qualifiers; the root itself, model ids, prose fields and removed-history keys are skipped."""
    if isinstance(value, dict):
        note = value.get("note") if isinstance(value.get("note"), str) and value["note"].strip() else None
        qualifiers = {key: value[key] for key in QUALIFIERS if value.get(key) not in (None, "", [], {})}
        taken = set()
        if isinstance(value.get("tags"), list) and value.get("root") not in (None, "", []):
            # A {"tags": […], "root": …} parcel is one entry, printed as written: its tags are the point.
            parcel = {"tags": [str(tag) for tag in value["tags"]], "root": _handle(value["root"]) or value["root"]}
            entries.append({"locator": json.dumps(parcel, ensure_ascii=False), "kind": "parcel", "path": path,
                            "note": note, "qualifiers": qualifiers})
            taken |= {"tags", "root"}
        if isinstance(value.get("group"), str) and value["group"].strip():
            entries.append({"locator": value["group"].strip(), "kind": "group", "path": f"{path}.group" if path else "group",
                            "note": note, "qualifiers": qualifiers})  # a slice group, by its name
            taken.add("group")
        for key, child in value.items():
            key = str(key)
            if key in taken or key in SKIP_KEYS or key in QUALIFIERS or re.search(r"removed|superseded", key, re.I):
                continue
            _walk(child, f"{path}.{key}" if path else key, entries, base, (note, qualifiers))
        return
    note, qualifiers = context or (None, {})
    if isinstance(value, list):
        if handle := _handle(value):
            entries.append({"locator": handle, "kind": "handle", "path": path, "note": note, "qualifiers": qualifiers})
            return
        for position, child in enumerate(value):
            _walk(child, f"{path}[{position}]", entries, base, None)
        return
    if re.sub(r"\[\d+\]", "", path) in SPLIT_FIELDS and isinstance(value, str):
        for handle in _split_handles(value):
            entries.append({"locator": handle, "kind": "handle", "path": path, "note": note, "qualifiers": qualifiers})
        return
    if handle := _handle(value):
        entries.append({"locator": handle, "kind": "handle", "path": path, "note": note, "qualifiers": qualifiers})
    elif target := _path(value, base):
        entries.append({"locator": target, "kind": "path", "path": path, "note": note, "qualifiers": qualifiers})


def _block(note, key):
    """(the parsed `key:` mapping, an error or None): the shared fenced-YAML reader (oc_view.extract_yaml_block, the
    fence-then-safe_load parse oc_preflight's field readers use), so one parser holds the format steady."""
    parsed = extract_yaml_block(note or "", key)
    if isinstance(parsed, dict) and isinstance(parsed.get(key), dict):
        return parsed[key], None
    if re.search(rf"^\s*{re.escape(key)}\s*:", note or "", re.M):
        return None, f"its `{key}:` block does not parse as YAML"
    return None, None


def _lines(block, keys):
    """The field-aware lines that are not handles: cast rows, standing tabs, a quick program's route and worker."""
    out = []
    for key in keys:
        value = block.get(key)
        if key == "cast" and isinstance(value, list):
            for row in value:
                if not isinstance(row, dict) or not row.get("role"):
                    continue
                text = f"{row['role']} → " + " · ".join(str(row[k]) for k in ("agent", "model", "variant") if row.get(k))
                fallback = row.get("fallback")
                if isinstance(fallback, dict) and fallback.get("agent"):
                    text += " · fallback " + " · ".join(str(fallback[k]) for k in ("agent", "variant") if fallback.get(k))
                elif isinstance(fallback, str) and fallback.strip():
                    text += " · fallback " + fallback.strip()
                out.append({"field": key, "text": text})
        elif key == "standing_tabs" and isinstance(value, list):
            for tab in value:
                if isinstance(tab, dict) and tab.get("alias"):
                    text = " · ".join(str(part) for part in (tab["alias"], tab.get("mode")) if part)
                    roles = tab.get("roles")
                    out.append({"field": key, "text": text + (" · roles: " + ", ".join(map(str, roles))
                                                             if isinstance(roles, list) and roles else "")})
                elif isinstance(tab, str) and tab.strip():
                    out.append({"field": key, "text": tab.strip()})
        elif key in POLICY_LINES and isinstance(value, (str, int, float)) and not isinstance(value, bool) \
                and str(value).strip() and not _handle(value):
            out.append({"field": key, "text": _crop(value, LINE_CHARS)})
    return out


def _parsed(block, source, line_keys, error=None):
    if block is None:
        return {"source": source, "entries": [], "lines": [], "fields": [], "workingDirectory": None, "error": error}
    base = _path(block.get("working_directory")) if isinstance(block.get("working_directory"), str) else None
    entries, lines = [], _lines(block, line_keys)
    _walk(block, "", entries, base)
    fields = list(dict.fromkeys([key for key in (_field(entry["path"])[0] for entry in entries) if key]
                                + [line["field"] for line in lines]))
    return {"source": source, "entries": entries, "lines": lines, "fields": fields, "workingDirectory": base,
            "error": error}


def stage_entries(note):
    """Part A of a full program: its StageConfiguration note's one `stage_configuration:` block, parsed.

    {"source", "entries": [{locator, kind (handle | path), path (the field path), note, qualifiers}], "lines":
    [{field, text}] (cast rows, standing tabs), "fields" (the populated FIELD_MEANINGS keys, first appearance first),
    "workingDirectory", "error" (a block that does not parse, else None)}."""
    block, error = _block(note, "stage_configuration")
    return _parsed(block, "stage_configuration", ("cast", "standing_tabs"), error)


def policy_entries(root_note):
    """Part A of a quick program: its root note's `policy:` block (its StageConfiguration instance, `profile: quick`),
    in stage_entries' shape; route, worker, row and a prose authority are lines."""
    block, error = _block(root_note, "policy")
    return _parsed(block, "policy", POLICY_LINES, error)


def consolidate(entries, titles):
    """Part A's rows: one per item, in first-appearance order. Entries are grouped by canonical identity
    (``titles[locator]["identity"]``: the resolved node for a handle, the normalized path for a path); a reference
    that cannot be resolved stays its own row. Each row is the JSON twin's shape: {part, kind, locator, title, fields:
    [{path, note, qualifiers}], owned, archived, exists, decision}."""
    rows, by_identity = [], {}
    for entry in entries:
        info = titles.get(entry["locator"]) or {}
        identity = info.get("identity") or ("locator", entry["locator"])
        row = by_identity.get(identity)
        if row is None:
            row = {"part": "A", "kind": entry["kind"], "locator": entry["locator"],
                   "title": None if info.get("owned") else info.get("title"), "fields": [],
                   "owned": bool(info.get("owned")), "archived": bool(info.get("archived")),
                   "exists": info.get("exists"), "decision": None}
            by_identity[identity] = row
            rows.append(row)
        row["fields"].append({"path": entry["path"], "note": entry.get("note"), "qualifiers": entry.get("qualifiers") or {}})
    return rows


def _decision_candidates(text, base=None):
    """Every reference a DECISION's title and note name, in order: (locator, kind). Kinds: ap (always a reference),
    uuid, short and bare (references only when they resolve), path (absolute, or slash-bearing relative)."""
    text = text or ""
    found, occupied = [], []

    def free(low, high):
        return not any(low < b and high > a for a, b in occupied)

    for match in CODE_SPAN.finditer(text):
        span = match[1]
        if re.fullmatch(r"(?:[A-Za-z]:[\\/]|/|~/|\.\.?/)[^\n]+", span) and not re.search(r"\s(?:&&|\|\||--\w|[A-Za-z]+\s)", span):
            occupied.append(match.span(1))
            found.append((match.start(1), normal_path(span.rstrip(".,;:)]}"), base), "path"))
    for pattern in (ABSOLUTE_PATH, RELATIVE_PATH):
        for match in pattern.finditer(text):
            if free(*match.span()):
                occupied.append(match.span())
                found.append((match.start(), normal_path(match[0].rstrip(".,;:)]}"), base), "path"))
    for match in AP.finditer(text):
        occupied.append(match.span())
        found.append((match.start(), f"[ap:{match[1].upper()}]", "ap"))
    for match in UUID.finditer(text):
        if free(*match.span()):
            occupied.append(match.span())
            found.append((match.start(), match[0].lower(), "uuid"))
    for match in SHORT.finditer(text):
        if free(*match.span()):
            found.append((match.start(), match[0].lower(), "short"))
    for match in BARE.finditer(text):
        if free(*match.span()):
            found.append((match.start(), f"[ap:{match[0]}]", "bare"))
    return list(dict.fromkeys((locator, kind) for _, locator, kind in sorted(found)))


# @beacon[
#   id=oc-view-sources@decision_references,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The DECISION reference parser behind the curated DECISION list (curated_decisions): walks every DECISION in history order (title and whole note, prose and fences alike) for bracketed handles, resolving UUIDs, 8-hex segments and bare cores, and slash-bearing paths; drops what its owned and known tests name (the list passes no owned test and a known test of everything the packet carries or names and Part A lists); the first naming decision introduces each reference; bare filenames and unresolved UUID-shaped strings are skipped.,
# ]
def decision_references(items, *, owned, known, identify=None, base=None):
    """Part C's references, one per item, the first naming decision first.

    ``items`` are the program's DECISIONs in history order ({id, handle, title, text}); ``owned`` and ``known`` are sets
    (or predicates) of identities: the nodes the program owns (its root's subtree, archive-inclusive, and its
    earlier-record Docks), and those already listed (Part A, the SkyView, the current Briefs, a quick assignment).
    ``identify(locator)`` gives a locator's identity, None when it does not resolve: a bracketed handle then stays
    a reference by its own spelling, anything else is skipped. ``base`` is the working directory for relative paths.
    Returns [{locator, kind (handle | path), identity, decision: {id, handle, title}}]."""
    owned_test = owned if callable(owned) else (lambda identity: identity in owned)
    known_test = known if callable(known) else (lambda identity: identity in known)
    seen, out = set(), []
    for item in items:
        text = f"{item.get('title') or ''}\n{item.get('text') or ''}"
        for locator, kind in _decision_candidates(text, base):
            # Without a resolver only a bracketed handle or a path stands for itself.
            identity = identify(locator) if identify else (locator if kind in ("ap", "path") else None)
            if identity is None:
                if kind != "ap":
                    continue  # an unresolved UUID-shaped string or bare core is not a reference
                identity = ("unresolved", locator)
            if identity in seen or owned_test(identity) or known_test(identity):
                continue
            seen.add(identity)
            out.append({"locator": locator, "kind": "path" if kind == "path" else "handle", "identity": identity,
                        "decision": {"id": item.get("id"), "handle": item.get("handle"), "title": item.get("title")}})
    return out


def _metadata(session):
    value = session.get("metadata")
    return value if isinstance(value, dict) else {}


def _ms(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


# @beacon[
#   id=oc-view-sources@_liveness,
#   slice_labels=opc-room-api,opc-boom,
#   kind=ast,
#   comment=Project collected boom status without I/O: gone or ended is ended and never busy, explicit canonical unknown stays unknown, and only a trimmed row is labelled trimmed; attention and done are idle rather than busy turns while absent-status wording stays unchanged.,
# ]
def _liveness(session):
    """Display canonical work separately from process presence; attention and done are not busy turns."""
    if session.get("trimmed"):
        return "trimmed"
    if "status" in session:
        state = session["status"]
    elif isinstance(session.get("claude"), dict):
        from oc_claude_view import status_token
        info = session["claude"]
        state = status_token(info.get("turn_phase") or info.get("phase"), list(info.get("reasons") or []),
                             busy_kinds=info.get("busy_kinds")) or "idle"
    else:
        return "live"
    if state in ("unknown", "UNKNOWN"):
        return "unknown"
    if state in ("gone", "ended", "not_found"):
        return "ended"
    if state is None:
        return "live"
    return "live idle" if state in ("idle", "idle?", "bg-wait", "attention", "done", "gone") else "live busy"


def _usage_rows(path, ids):
    """{session id: {row_code, seat_role, agent, model, thinking_level}} from the usage database, opened read-only with
    a two-second bound; an unreadable database is an empty answer, never a failure."""
    if not path or not ids:
        return {}
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=USAGE_DB_SECONDS)
    except sqlite3.Error:
        return {}
    out = {}
    try:
        db.execute(f"PRAGMA busy_timeout = {int(USAGE_DB_SECONDS * 1000)}")
        for start in range(0, len(ids), 500):
            part = ids[start:start + 500]
            marks = ",".join("?" * len(part))
            for sid, row_code, seat_role, agent, model, level in db.execute(
                    "SELECT s.id, r.row_code, coalesce(r.seat_role, s.seat_role), s.agent, s.model, s.thinking_level "
                    f"FROM sessions s LEFT JOIN session_rows r ON r.session_id = s.id WHERE s.id IN ({marks})", part):
                out[sid] = {"row_code": row_code, "seat_role": seat_role, "agent": agent, "model": model, "level": level}
    except sqlite3.Error:
        return out
    finally:
        db.close()
    return out


def _who(session, usage):
    """The agent (a registered quick agent's own name) or model#level."""
    agent = session.get("agent") or usage.get("agent")
    if agent and agent not in GENERIC_AGENTS:
        return str(agent)
    model = session.get("model") if isinstance(session.get("model"), dict) else {}
    name, level = model.get("id") or usage.get("model"), model.get("variant") or usage.get("level")
    if name and name != "?":
        return f"{name}#{level}" if level else str(name)
    return str(agent) if agent else "model unknown"


# @beacon[
#   id=oc-view-sources@session_lines,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Part B of the other-sources index: the program's sessions from the NOW snapshot's members plus registry-only Conductors (trimmed), one line each (id · row code and its oc_stamp label · agent or model#level · live idle | live busy | ended | unknown | trimmed, -NNN for a Conductor, the socket for a worker); the row from the launch stamp, else the usage database's session_rows (read-only, two-second bound), else the title-derived role marked (from title); lists busy or recently active sessions, the newest 20 Conductors and the newest 30 others (a helper only while busy or recent), then one count line; ended and unknown labels never set busy.,
# ]
def session_lines(members, registry, *, usage_db=None, now=None, program=None):
    """Part B: {"lines", "rows" (the JSON twin's part-B rows), "counts"}.

    ``members`` are the program's sessions as the NOW snapshot holds them (``oc_view_run._row_data``'s "members"):
    {id, title, agent, model {providerID, id, variant}, time {created, updated} in ms, metadata (OpenCode's, with its
    launch stamp; a Claude session's kind, socket, conductor_n …), parentID}, a Claude one with "backend": "claude"
    and "claude": {phase, reasons}; optionally "status" (the collected state: busy, retry, bg-wait, idle, gone or
    explicit unknown; None retains legacy unspecified wording) and "trimmed": True for a session History alone
    still holds. ``registry`` is the packet's normalized
    registry; its Conductors absent from ``members`` are listed as trimmed. ``usage_db`` is the usage database's
    path, or None. ``now`` (Unix seconds) defaults to the newest member activity, so the same inputs give the same
    lines. ``program`` is the handle the count line's command names."""
    from engine.meta.rules import is_conductor_session
    from oc_stamp import ROWS, read_launch_stamp
    numbers = {row.get("sessionId"): row.get("number") for row in registry or [] if row.get("sessionId")}
    universe, seen = [], set()
    for session in members or []:
        if isinstance(session, dict) and session.get("id") and session["id"] not in seen:
            seen.add(session["id"])
            universe.append(session)
    for row in sorted(registry or [], key=lambda row: (row.get("number") or 0, row.get("sessionId") or "")):
        sid = row.get("sessionId")
        if sid and sid not in seen:
            seen.add(sid)
            universe.append({"id": sid, "trimmed": True, "registryOnly": True,
                             "backend": row.get("backend")})
    usage = _usage_rows(usage_db, [session["id"] for session in universe])
    newest = max((_ms((session.get("time") or {}).get("updated")) for session in universe), default=0) / 1000
    now = newest if now is None else now
    facts = []
    for session in universe:
        sid, md, known = session["id"], _metadata(session), usage.get(session["id"], {})
        conductor = is_conductor_session(session, numbers)
        number = numbers.get(sid) or md.get("conductor_n") or (md.get("registry_n") if conductor else None)
        try:
            number = int(number) if conductor and number is not None else None
        except (TypeError, ValueError):
            number = None
        stamp = read_launch_stamp(session) or {}
        row, row_source = stamp.get("row"), "stamp"
        if not row and known.get("row_code"):
            row, row_source = known["row_code"], "read"
        if row:
            label = ROWS.get(row) or ROWS.get(str(row).split(".", 1)[0])
            role = f"{row} {label}" if label and label != row else str(row)
        else:
            row_source = "metadata"
            seat_role = known.get("seat_role")
            if not seat_role and not session.get("registryOnly"):
                from usage_db_sources import role as metadata_role
                seat_role = metadata_role(session, conductor=conductor)[0]
            seat_role = "Conductor" if conductor and seat_role in (None, "unknown") else seat_role
            role = seat_role or "role unknown"
        liveness = _liveness(session)
        updated = _ms((session.get("time") or {}).get("updated")) / 1000
        created = _ms((session.get("time") or {}).get("created")) / 1000
        helper = md.get("kind") == "helper" or str(row or "").startswith(("HELPER", "MEASURE_HELPER"))
        socket = md.get("socket") or stamp.get("socket")
        line = f"{sid} · {role} · {_who(session, known)} · {liveness}"
        if number is not None:
            line += f" · -{number:03d}"
        elif socket and not conductor:
            line += f" · socket {socket}"
        facts.append({"id": sid, "line": line, "conductor": conductor, "number": number, "helper": helper,
                      "live": liveness != "trimmed", "busy": liveness == "live busy",
                      "recent": liveness != "trimmed" and now - updated <= LIVE_SECONDS and updated > 0,
                      "created": created, "row": row, "rowSource": row_source, "who": _who(session, known),
                      "liveness": liveness, "socket": socket})
    always = {fact["id"] for fact in facts if fact["busy"] or fact["recent"]}
    conductors = sorted((fact for fact in facts if fact["conductor"]),
                        key=lambda fact: (-(fact["number"] if fact["number"] is not None else -1), -fact["created"], fact["id"]))
    others = sorted((fact for fact in facts if not fact["conductor"] and (not fact["helper"] or fact["id"] in always)),
                    key=lambda fact: (-fact["created"], fact["id"]))
    chosen = always | {fact["id"] for fact in conductors[:CONDUCTOR_LINES] + others[:OTHER_LINES]}
    listed = [fact for fact in conductors if fact["id"] in chosen]
    listed += sorted((fact for fact in facts if fact["id"] in chosen and not fact["conductor"]),
                     key=lambda fact: (-fact["created"], fact["id"]))
    rest = [fact for fact in facts if fact["id"] not in chosen]
    counts = {"sessions": len(facts), "listed": len(listed), "notListed": len(rest),
              "conductors": sum(fact["conductor"] for fact in rest), "helpers": sum(fact["helper"] for fact in rest),
              "others": sum(not fact["conductor"] and not fact["helper"] for fact in rest)}
    lines = [f"- {fact['line']}" for fact in listed]
    rows = [{"part": "B", "kind": "session", "locator": fact["id"], "title": None,
             "fields": [{"path": "session", "note": fact["line"],
                         "qualifiers": {key: fact[key] for key in ("row", "rowSource", "who", "liveness", "number", "socket")}}],
             "owned": None, "archived": False, "exists": None, "decision": None} for fact in listed]
    if rest:
        where = f'oc.sh view "{program}" --workers all' if program else "oc.sh view ‹program› --workers all"
        text = (f"{len(rest)} more not listed ({counts['conductors']} Conductors · {counts['helpers']} helpers · "
                f"{counts['others']} other sessions): every Conductor is in the packet's registry; `{where}` lists the "
                "workers; History keeps the trimmed conversations.")
        lines.append(f"- {text}")
        rows.append({"part": "B", "kind": "line", "locator": "sessions not listed", "title": None,
                     "fields": [{"path": "sessions", "note": text, "qualifiers": {key: counts[key] for key in
                                                                                ("notListed", "conductors", "helpers", "others")}}],
                     "owned": None, "archived": False, "exists": None, "decision": None})
    return {"lines": lines, "rows": rows, "counts": counts}


def _packet_rows(packet):
    """The packet's own observed rows, for identity and ownership: {id, name, inProgram} from its cut."""
    nodes = ((packet or {}).get("cut") or {}).get("nodes") or {}
    return [{"id": identifier, "name": version.get("name") or "",
             "ap_id": version.get("handle") if str(version.get("handle") or "").startswith("[ap:") else None,
             "inProgram": bool(version.get("inProgram", True) or version.get("programRecord"))}
            for identifier, version in nodes.items() if isinstance(version, dict)]


def _root_note(packet):
    for item in (packet or {}).get("items") or []:
        if item.get("class") == "program" and isinstance(item.get("text"), str):
            return item["text"]
    return ""


def _json(text):
    if not isinstance(text, str):
        return text
    body = text.split("\n", 1)[1] if text.startswith(BANNER) and "\n" in text else text
    return json.loads(body)


def _failure(text):
    """A tool's JSON error reply as one line, else None (a render's ordinary reply is Markdown)."""
    if not isinstance(text, str) or not text.lstrip().startswith("{"):
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if isinstance(value, dict) and (value.get("success") is False or value.get("error")):
        error = value.get("error")
        return str(error.get("message") if isinstance(error, dict) else error or value)
    return None


def parse_render(text, symbols):
    """{symbol: {"short", "ap", "title", "marked"}} for each symbol a render_nodes reply resolved; an unresolved or
    ambiguous symbol is absent. "marked": the title begins with the archive's 📦 (or a live 📦).

    Typed-first: if ``text`` is a structured dict (or JSON object string) carrying ``unresolved``/``ambiguous`` lists
    or ``headings``/``nodes`` records, read those typed fields directly. Flagged external-runtime fallback: NEXUS v1
    ``lightning_rod.render_nodes`` is Markdown-only (refuses ``as_markdown=False``), so this single reader parses
    its headings and ``## ⚠️`` unresolved tail.
    """
    payload = text if isinstance(text, dict) else None
    if payload is None and isinstance(text, str) and text.lstrip().startswith("{"):
        try:
            decoded = json.loads(text)
            if isinstance(decoded, dict):
                payload = decoded
        except ValueError:
            payload = None
    headings, unresolved = [], set()
    if isinstance(payload, dict):
        for key in ("unresolved", "ambiguous", "unresolved_symbols"):
            for item in payload.get(key) or ():
                if isinstance(item, str) and item.strip():
                    unresolved.add(item.strip())
                elif isinstance(item, dict) and item.get("symbol"):
                    unresolved.add(str(item["symbol"]).strip())
        for row in payload.get("headings") or payload.get("nodes") or ():
            if not isinstance(row, dict):
                continue
            short = str(row.get("short") or row.get("uuid") or row.get("id") or "").lower()
            if not short:
                continue
            ap_raw = row.get("ap") or row.get("ap_id")
            if isinstance(ap_raw, str):
                m_ap = re.fullmatch(r"(?:\[ap:)?([A-Za-z0-9]+)\]?", ap_raw.strip(), re.I)
                ap_val = m_ap[1].upper() if m_ap else None
            else:
                ap_val = None
            raw_title = str(row.get("title") or row.get("name") or "")
            if ap_val and raw_title.upper().startswith(f"[AP:{ap_val}]"):
                raw_title = raw_title[len(f"[ap:{ap_val}]"):].lstrip()
            title = TAGS.sub("", raw_title).strip()
            marked = bool(row.get("marked") or row.get("archived") or ARCHIVE_MARK.match(title))
            headings.append({"short": short, "ap": ap_val, "title": title, "marked": marked})
    else:
        # Flagged Markdown-only fallback for NEXUS v1 lightning_rod.render_nodes replies.
        tail = False
        for line in (text or "").splitlines():
            if line.startswith("## ⚠️"):
                tail = True
                continue
            if tail:
                if match := re.match(r"^\s*-\s+`([^`]+)`", line):
                    unresolved.add(match[1].strip())
                continue
            if match := HEADING.match(line):
                rest = METRICS.sub("", match[2])
                ap = re.match(r"\[ap:([A-Za-z0-9]+)\]\s*", rest)
                title = TAGS.sub("", rest[ap.end():] if ap else rest).strip()
                headings.append({"short": match[1].lower(), "ap": ap[1].upper() if ap else None, "title": title,
                                 "marked": bool(ARCHIVE_MARK.match(title))})
    by_ap = {heading["ap"]: heading for heading in headings if heading["ap"]}
    out = {}
    for symbol in symbols:
        if symbol in unresolved:
            continue
        if symbol.startswith("[ap:"):
            heading = by_ap.get(symbol[4:-1].upper())
        else:
            flat = symbol.replace("-", "").lower()
            hits = {heading["short"]: heading for heading in headings
                    if flat.startswith(heading["short"].replace("-", "")) or heading["short"].replace("-", "").startswith(flat)}
            heading = next(iter(hits.values())) if len(hits) == 1 else None
        if heading:
            out[symbol] = heading
    return out


async def _render_symbols(wf, symbols, known):
    """The symbols a title read may ask for: every AP handle, UUID and short token, except a bare 8-hex string that
    is confirmed not to be a node. Known handles need no check; unknown tokens use the node-only resolve verb,
    never code-symbol search. This covers Git objects and other hex noise without guessing from their spelling.
    Unique and ambiguous real handles survive, including a node whose prefix also names a Git object.
    Failed checks keep the token, so an unavailable daemon cannot silently hide a real handle."""
    unknown = {symbol.lower() for symbol in symbols
               if re.fullmatch(r"[0-9a-fA-F]{8}", symbol) and symbol.lower() not in known}
    if not unknown:
        return symbols

    async def non_node(token):
        try:
            reply = _json(await wf.call("node", "resolve", {"node_handle": token}))
        except Exception:  # noqa: BLE001 — no proof of absence means keep the handle
            return None
        if isinstance(reply, dict) and reply.get("success") is True and reply.get("match_count") == 0:
            return token
        return None  # a unique/ambiguous node or an unavailable read must survive

    absent = set(await asyncio.gather(*(non_node(token) for token in sorted(unknown))))
    return [symbol for symbol in symbols if symbol.lower() not in absent]


async def _titles(wf, symbols, program, notes):
    """One batched headings-only title read of the outside handles (in chunks of BATCH symbols), scoped to the
    Workflowy root (an unresolved symbol is listed, not fatal), then one ancestry read per title marked 📦."""
    resolved = {}
    if not symbols:
        return resolved
    try:
        ancestry = _json(await wf.call("node", "ancestors", {"node_handle": program, "detail": "full",
                                                              "metrics": False, "markers": False}))
        top = (ancestry.get("rows") or [{}])[0] if isinstance(ancestry, dict) else {}
        root = top.get("id") or top.get("uuid")
        if not root:
            raise RuntimeError(_failure(json.dumps(ancestry)) or "no ancestor rows")
    except Exception as error:  # noqa: BLE001 — titles degrade to handles; the index still stands
        notes.append(f"Titles unavailable: the Workflowy root could not be read ({_crop(error, 160)}).")
        return resolved
    for start in range(0, len(symbols), BATCH):
        part = symbols[start:start + BATCH]
        try:
            text = await wf.call("lightning_rod", "render_nodes", {"symbols": part, "root_handles": [root],
                                                                     "headings_only": True, "include_archives": True})
            if failure := _failure(text):
                raise RuntimeError(failure)
            resolved.update(parse_render(text, part))
        except Exception as error:  # noqa: BLE001
            notes.append(f"Titles unavailable for {len(part)} handles: the batched read failed ({_crop(error, 160)}).")
    archived = {}
    for heading in {value["short"]: value for value in resolved.values() if value["marked"]}.values():
        try:
            reply = await wf.call("node", "ancestors", {"node_handle": heading["short"], "uuids": "none"})
            archived[heading["short"]] = isinstance(reply, str) and reply.startswith(BANNER)
        except Exception:  # noqa: BLE001 — unknown stays unmarked, the render's own 📦 kept in the title
            archived[heading["short"]] = False
    for value in resolved.values():
        value["archived"] = archived.get(value["short"], False)
        if value["archived"]:
            value["title"] = ARCHIVE_MARK.sub("", value["title"], count=1)
    return resolved


# @beacon[
#   id=oc-view-sources@stage_source,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Part A's source from Room.policy: a quick program returns its policy block, a full one the StageConfiguration its stage_config_handle names (packet copy first, else one wf read); no seed.stage_configuration re-promotion and no quick_policy fallback.,
# ]
async def _stage_source(packet, wf, index, notes):
    """(parsed Part A source, its handle or None): a quick program's `policy:` block from Room.policy; else the
    StageConfiguration Room's `stage_config_handle` names, whole from the packet when it carries it, else read
    through `wf`. The root note stays a parse input only; a self-pointing seed is never re-promoted to policy."""
    root_note = _root_note(packet)
    prog_handle = _handle((packet or {}).get("handle"))
    if not prog_handle and (packet or {}).get("program"):
        found = index.resolve((packet or {}).get("program"))
        prog_handle = (found or {}).get("ap_id") if isinstance(found, dict) else None
    pdata = {}
    if prog_handle:

        try:
            from engine.room import Room

            def read_policy():
                room = Room.open()
                try:
                    return room.policy(prog_handle)
                finally:
                    room.store.close()
            pol_ans = await asyncio.to_thread(read_policy)
            pdata = (pol_ans.get("data") or {}) if isinstance(pol_ans, dict) else {}
        except Exception:  # noqa: BLE001 — an unreadable store never re-promotes the seed
            pdata = {}
    handle = _handle(pdata.get("stage_config_handle"))
    if not handle:
        # A fresh program admitted no policy yet: its launch seed's pointer still names the StageConfiguration,
        # and the pointer alone is read — its content is never re-promoted into policy authority.
        try:
            block = extract_yaml_block(root_note, "program_interface") or {}
        except Exception:  # noqa: BLE001 — a malformed root note names nothing
            block = {}
        interface = block.get("program_interface") if isinstance(block, dict) and "program_interface" in block else block
        seed = interface.get("seed") if isinstance(interface, dict) else None
        pointer = seed.get("stage_configuration") if isinstance(seed, dict) else None
        if isinstance(pointer, dict):
            handle = _handle(pointer.get("handle"))
        elif isinstance(pointer, str):
            handle = _handle(pointer)
    pol_dict = pdata.get("policy") if isinstance(pdata.get("policy"), dict) else None
    kind = pdata.get("kind")
    if kind == "quick" or pdata.get("policy_source") in ("quick_policy", "root_policy", "seed_stub"):
        return (_parsed(pol_dict, "policy", POLICY_LINES, None)
                if isinstance(pol_dict, dict) else policy_entries(root_note)), None
    if handle:
        target = index.resolve(handle)
        if target and target["id"] == (packet or {}).get("program"):
            return (_parsed(pol_dict, "policy", POLICY_LINES, None)
                    if isinstance(pol_dict, dict) else policy_entries(root_note)), None
        note = next((item["text"] for item in (packet or {}).get("items") or []
                     if target and item.get("id") == target["id"] and item.get("full") and isinstance(item.get("text"), str)), None)
        if note is None:
            try:
                if hasattr(wf, "read_note"):
                    _, note = await wf.read_note(handle)
                else:
                    text = await wf.read_note_text(handle)
                    note = (text.split("\n", 1)[1] if text.startswith(BANNER) else text).partition("\n")[2]
            except Exception as error:  # noqa: BLE001
                if isinstance(pol_dict, dict):
                    return _parsed(pol_dict, "stage_configuration", ("cast", "standing_tabs"), None), handle
                return _parsed(None, "stage_configuration", (), f"it could not be read ({_crop(error, 160)})"), handle
        return stage_entries(note), handle
    if isinstance(pol_dict, dict):
        return _parsed(pol_dict, "policy", POLICY_LINES, None), None
    return _parsed(None, "none", ()), None


def _identity_key(row):
    return "node:" + row["id"]


def _qualifier_text(qualifiers):
    parts = []
    for key in QUALIFIERS:
        value = qualifiers.get(key)
        if value in (None, "", [], {}):
            continue
        parts.append(f"{key}: " + (", ".join(map(str, value)) if isinstance(value, list) else str(value)))
    return " · ".join(parts)


def _item_text(row):
    locator = row["locator"]
    if row["kind"] == "group":
        return f"slice group `{locator}`"
    if row["kind"] == "parcel":
        return f"parcel `{locator}`"
    if row["kind"] == "path":
        exists = "on disk" if row["exists"] else "not on disk" if row["exists"] is False else "relative, place unknown"
        return f"`{locator}` · {row['title']} · {exists}"
    if row["owned"]:
        return f"{locator} · in this program's records"
    if not row["title"]:
        return f"{locator} · title unavailable"
    return f"{locator} · " + ("📦 archived · " if row["archived"] else "") + row["title"]


def _part_a(parsed, handle, rows):
    if parsed["source"] == "policy":
        heading = "#### A · What its root note's `policy:` block names (this quick program's StageConfiguration)"
    else:
        heading = "#### A · What its StageConfiguration names" + (f" · {handle}" if handle else "")
    out = [heading, ""]
    if parsed.get("error"):
        out.append(f"The {'StageConfiguration ' + handle if handle else 'configuration'}: {parsed['error']}.")
    if parsed["source"] == "none":
        out.append("No StageConfiguration or `policy:` block was found for this program.")
    if parsed["fields"]:
        out.append("What each field means:")
        out.extend(f"- `{key}`: {FIELD_MEANINGS[key]}" for key in parsed["fields"])
        out.append("")
    for row in rows:
        if row["kind"] == "line":
            out.append(f"- `{row['locator']}`:")
            out.extend(f"  - {field['note']}" for field in row["fields"])
            continue
        out.append(f"- {_item_text(row)}")
        for field in row["fields"]:
            shown = _field(field["path"])[1]
            qualifiers = _qualifier_text(field["qualifiers"])
            text = f"  - `{shown}`" + (f" ({qualifiers})" if qualifiers else "")
            out.append(text + (f": {_crop(field['note'], LINE_CHARS * 2)}" if field.get("note") else ""))
    if len(out) == 2:
        out.append("Nothing outside the program.")
    return "\n".join(out).rstrip()


def _part_b(lines):
    out = ["#### B · The program's sessions", "",
           "Live idle: ask it directly. Live busy: ask its Conductor to relay. Trimmed: read its history "
           "(`oc.sh peek --sid ‹id› --index`).", ""]
    out.extend(lines or ["- No sessions are known for this program."])
    return "\n".join(out).rstrip()


DECISIONS_HEAD = "#### DECISIONs that bring in new references"


def decisions_head_line(packet_path=None):
    """The curated DECISION list's head line: what it is, and where a reference it leaves out can be found."""
    where = f"the packet file, {packet_path}" if packet_path else "the packet file"
    return ("Each line is one of this program's DECISIONs that names an Anchor Point or file path the deterministic "
            "packet neither carries nor names anywhere else (nor lists above): the DECISION's handle and name, then "
            "only those new references. Every DECISION is whole in the packet, and every other reference a DECISION "
            f"names is already in the packet, carried or named in another block: one not in front of you can be found "
            f"with `rg -n` in {where}.")


def _spellings(locator, kind):
    """The spellings a reference is matched by: a bracketed handle as written, a UUID or 8-hex lower-case, a path."""
    return {locator if kind in ("ap", "bare", "path") else locator.lower()}


# @beacon[
#   id=oc-view-sources@curated_decisions,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Dan's curated DECISION list, Part C regrouped by DECISION (decision_references, no new parser): each DECISION in history order with only the references it names that the packet neither carries (a block's own node) nor names in any other block (one more _decision_candidates pass over the non-DECISION blocks) and that Part A does not list; a program's own node the packet omits and nothing else names counts as new; matched by spelling, 8-hex segment and UUID; only DECISIONs with at least one.,
# ]
def curated_decisions(packet, *, identify, forms, known=(), base=None) -> list:
    """Dan's curated DECISION list ([ap:821M2R], [ap:6JMN0Y]), Part C regrouped by DECISION: the packet's DECISIONs in
    history order, each with only the references it names that are new: not carried by the packet (a block's own
    node), not named in any other block (one more _decision_candidates pass over the non-DECISION blocks), not in
    `known` (spellings already listed, Part A's), and not introduced by an earlier DECISION. A program's own node the
    packet omits and no other block names counts as new. `identify(locator)` → identity or None (decision_references'),
    `forms(identity)` → its spellings (handle, UUID, 8-hex segment, path). → [{"decision": {id, handle, title},
    "references": [{locator, kind, identity}]}], only DECISIONs with at least one."""
    items = [item for item in (packet or {}).get("items") or [] if isinstance(item.get("text"), str)]
    named = set(known)
    for item in items:
        named |= forms("node:" + str(item.get("id") or ""))
        if item.get("class") == "decision":
            continue
        for locator, kind in _decision_candidates(f"{item.get('title') or ''}\n{item.get('text') or ''}", base):
            named |= _spellings(locator, kind)
            if (identity := identify(locator)) is not None:
                named |= forms(identity)
    decisions = [item for item in items if item.get("class") == "decision"]
    found = decision_references(decisions, owned=lambda identity: False,
                                known=lambda identity: bool(forms(identity) & named), identify=identify, base=base)
    out, by = [], {}
    for reference in found:
        key = reference["decision"]["id"]
        if key not in by:
            by[key] = {"decision": reference["decision"], "references": []}
            out.append(by[key])
        by[key]["references"].append({name: reference[name] for name in ("locator", "kind", "identity")})
    return out


def _decisions_text(entries, packet_path=None, decisions=0):
    out = [DECISIONS_HEAD, "", decisions_head_line(packet_path), ""]
    for entry in entries:
        decision = entry["decision"]
        refs = ", ".join(f"`{ref['locator']}`" if ref["kind"] == "path" else ref["locator"] for ref in entry["references"])
        out.append(f'- DECISION {decision.get("handle") or "?"} "{_crop(decision.get("title"), 128)}" → {refs}')
    if not entries:
        out.append(f"- None: every reference this program's {decisions} DECISION{'s' if decisions != 1 else ''} name "
                   "is already in the packet or listed above.")
    return "\n".join(out).rstrip()


REFERENCES_HEAD = "### References: what the program's configuration and its DECISIONs name"
REFERENCES_INTRO = ("*Built by script from the program's own records, never interpreted, and never the records "
                    "themselves: (A) every Anchor Point, Dock, slice group, parcel and file path its StageConfiguration "
                    "(a quick program: its root note's `policy:` block) names, and the DECISIONs that bring in a "
                    "reference the packet neither carries nor names. Each entry only points: read one when the "
                    "question turns on it (node.read; a Dock with anchor.dock.peek; a slice group or parcel with "
                    "glimpse estate); a gatherer hands one over with an `ap`, `dock` or `estate` manifest line.*")


async def _reference_parts(packet, wf, notes):
    """The reads and parses the references block shares with the other-sources index: Part A's source (the
    StageConfiguration as oc_preflight finds it, or a quick program's `policy:` block), one batched headings-only title
    read of the outside handles Part A, the orientation and the DECISIONs name (less unknown bare 8-hex tokens
    confirmed not to be nodes by the cache-only identity pre-check), Part A's rows and the curated DECISION
    entries. → {"parsed", "stageHandle", "partA", "decisions", "decisionCount", "resolved"}."""
    rows = _packet_rows(packet)
    index = HandleIndex(rows)
    by_id = {row["id"]: row for row in rows}
    owned_rows = {row["id"]: row for row in rows if row["inProgram"]}
    parsed, stage_handle = await _stage_source(packet, wf, index, notes)
    base = parsed.get("workingDirectory")

    def packet_row(locator):
        return index.resolve(locator) if not locator.startswith("/") else None

    decisions = [item for item in (packet or {}).get("items") or []
                 if item.get("class") == "decision" and isinstance(item.get("text"), str)]
    orientation = [item for item in (packet or {}).get("items") or [] if item.get("section") == "orientation"
                   and item.get("class") in ("skyview", "brief", "assignment")]
    candidates = [locator for item in decisions
                  for locator, kind in _decision_candidates(f"{item.get('title') or ''}\n{item.get('text') or ''}", base)
                  if kind != "path"]
    symbols = []
    known = {entry["locator"].lower() for entry in parsed["entries"] if entry["kind"] == "handle"}
    known |= {str(item.get("handle") or item.get("id") or "").lower() for item in orientation}
    for locator in ([entry["locator"] for entry in parsed["entries"] if entry["kind"] == "handle"]
                    + [item.get("handle") or item.get("id") for item in orientation] + candidates):
        if not locator or "/" in locator:
            continue  # a path is never a render symbol (it could name a mapped file)
        row = packet_row(locator)
        if row is not None:
            known.add(locator.lower())  # a packet row is a real node, whatever hex string spells its segment
        if row is None or row["id"] not in owned_rows:
            symbols.append(locator)
    symbols = await _render_symbols(wf, list(dict.fromkeys(symbols)), known)
    resolved = await _titles(wf, symbols, (packet or {}).get("program") or (packet or {}).get("handle"), notes)
    aps = {value["short"]: value["ap"] for value in resolved.values() if value.get("ap")}

    def identify(locator):
        if "/" in locator:
            return "path:" + locator  # a handle never holds a slash
        row = packet_row(locator)
        if row is not None and row["id"] in owned_rows:
            return _identity_key(row)
        if locator in resolved:
            return "short:" + resolved[locator]["short"]
        return None

    def forms(identity):
        if isinstance(identity, tuple):
            return {identity[1]}  # an unresolved bracketed handle, by its spelling
        kind, _, value = str(identity).partition(":")
        if kind == "node":
            row = by_id.get(value) or {}
            return {value, value[:8]} | ({row["ap_id"]} if row.get("ap_id") else set())
        if kind == "short":
            return {value} | ({f"[ap:{aps[value].upper()}]"} if aps.get(value) else set())
        return {value} if kind == "path" else {str(identity)}

    titles = {}
    for entry in parsed["entries"]:
        locator = entry["locator"]
        if entry["kind"] == "path":
            titles[locator] = {"identity": "path:" + locator, "title": os.path.basename(locator) or locator,
                               "exists": os.path.exists(locator) if locator.startswith("/") else None}
            continue
        if entry["kind"] in ("group", "parcel"):
            titles[locator] = {"identity": f"{entry['kind']}:{locator}", "title": None, "exists": None}
            continue
        identity = identify(locator)
        info = resolved.get(locator) or {}
        titles[locator] = {"identity": identity, "owned": bool(identity and identity.startswith("node:")),
                           "title": _crop(info["title"]) if info.get("title") else None,
                           "archived": bool(info.get("archived")), "exists": None}
    part_a_rows = consolidate(parsed["entries"], titles)
    for line in parsed["lines"]:
        row = next((row for row in part_a_rows if row["kind"] == "line" and row["locator"] == line["field"]), None)
        if row is None:
            row = {"part": "A", "kind": "line", "locator": line["field"], "title": None, "fields": [], "owned": None,
                   "archived": False, "exists": None, "decision": None}
            part_a_rows.append(row)
        row["fields"].append({"path": line["field"], "note": line["text"], "qualifiers": {}})
    # Part A's references are listed in the same block: a DECISION naming one brings nothing new.
    listed = set()
    for entry in parsed["entries"]:
        identity = titles[entry["locator"]]["identity"]
        listed |= forms(identity) if identity else {entry["locator"]}
    entries = curated_decisions(packet, identify=identify, forms=forms, known=listed, base=base)
    return {"parsed": parsed, "stageHandle": stage_handle, "partA": part_a_rows, "decisions": entries,
            "decisionCount": len(decisions), "resolved": resolved}


def _references_block(parts, notes, packet_path=None):
    """The references block's text, entries (Part A's rows and one row per new reference, part "C") and measure."""
    part_a = _part_a(parts["parsed"], parts["stageHandle"], parts["partA"])
    blocks = [REFERENCES_HEAD, REFERENCES_INTRO, part_a]
    listed = _decisions_text(parts["decisions"], packet_path, parts["decisionCount"]) if parts["decisionCount"] else ""
    if listed:
        blocks.append(listed)
    if notes:
        blocks.append("Notes: " + " ".join(dict.fromkeys(notes)))
    text = "\n\n".join(blocks) + "\n"
    resolved = parts["resolved"]
    rows_c = [{"part": "C", "kind": "path" if ref["kind"] == "path" else "handle", "locator": ref["locator"],
               "title": (os.path.basename(ref["locator"]) or ref["locator"]) if ref["kind"] == "path" else
               (_crop(resolved[ref["locator"]]["title"]) if (resolved.get(ref["locator"]) or {}).get("title") else None),
               "fields": [], "owned": False, "archived": bool((resolved.get(ref["locator"]) or {}).get("archived")),
               "exists": None, "decision": {"handle": entry["decision"].get("handle"),
                                            "title": _crop(entry["decision"].get("title"))}}
              for entry in parts["decisions"] for ref in entry["references"]]
    from oc_view_cache import opus_tokens
    return {"text": text, "entries": parts["partA"] + rows_c,
            "decisions": [entry["decision"].get("id") for entry in parts["decisions"]],
            "measure": {"characters": len(text), "estimatedTokens": opus_tokens(text),
                        "parts": {"A": len(part_a), "decisions": len(listed)},
                        "items": {"A": sum(row["kind"] in ("handle", "path", "group", "parcel") for row in parts["partA"]),
                                  "decisions": len(parts["decisions"]), "references": len(rows_c)}}}


# @beacon[
#   id=oc-view-sources@references,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The always-read references block every gatherer and tool mode's answering agent get beside the frame, never the standing account's writer (Dan, 2026-11-15/16): Part A (every Anchor Point, Dock, slice group, tags/root parcel and file path the StageConfiguration or a quick program's policy: block names, with one batched title read) and the curated DECISION list (curated_decisions: each DECISION with only the references it names that the packet neither carries nor names and Part A does not list; bare locators, its head line naming the packet file for rg -n); reference lines only, never a record's text → {text, entries, decisions, measure}; the standing account's gatherer gets it through prepare_research, tool mode through other_sources.,
# ]
async def references(packet, *, wf, packet_path=None) -> dict:
    """The references block for one packet (the standing account's gatherer; tool mode builds it in other_sources from
    the same reads): {"text", "entries", "decisions" (the listed DECISIONs' ids), "measure"}. Never raises for a read
    that fails: its notes say what is missing."""
    notes = []
    parts = await _reference_parts(packet, wf, notes)
    return _references_block(parts, notes, packet_path)


# @beacon[
#   id=oc-view-sources@other_sources,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The tool mode's other-sources index for one packet (gather_program with earlier_records=True): Part B the program's sessions (session_lines), after the frame and the references block it builds from the same reads (Part A from the StageConfiguration, found as oc_preflight finds it, or a quick program's policy: block, one consolidated entry per item; the curated DECISION list in Part C's place: _reference_parts, one batched headings-only, archive-inclusive title read, titles cropped at 180, 📦 confirmed by one ancestry read) → {text (the index: Part B), references (the block), entries (A, B and C rows), measure}, byte-identical for the same inputs; neither part is ever listed twice.,
# ]
async def other_sources(packet, *, wf, members, usage_db=_DEFAULT, now=None, packet_path=None):
    """The other-sources index for one packet, and the references block beside it (contract [ap:547BDB] §3; the
    boom input changes): {"text" (the index: Part B), "references" (references' result), "entries", "measure"}.

    ``packet`` is ``gather_program(…, earlier_records=True)``'s result; ``members`` the program's sessions as the NOW
    snapshot holds them (session_lines). ``usage_db`` overrides the usage database's path (None skips it); ``now``
    (Unix seconds) is the reference for Part B's "active within a day". Never trimmed; never raises for a read that
    fails: the part says what is missing instead."""
    notes = []
    parts = await _reference_parts(packet, wf, notes)
    block = _references_block(parts, notes, packet_path)
    sessions = session_lines(members, (packet or {}).get("registry") or [],
                             usage_db=_default_usage_db() if usage_db is _DEFAULT else usage_db, now=now,
                             program=(packet or {}).get("handle"))
    part_b = _part_b(sessions["lines"])
    intro = ("*Built by script from this program's own records, never interpreted: who its agents are (B). What its "
             "configuration and its DECISIONs name outside it is in the references block above.*")
    text = "\n\n".join(["### Other sources", intro, part_b]) + "\n"
    from oc_view_cache import opus_tokens
    measure = {"characters": len(text), "estimatedTokens": opus_tokens(text), "parts": {"B": len(part_b)},
               "items": {"B": sum(row["kind"] == "session" for row in sessions["rows"])},
               "references": block["measure"]}
    return {"text": text, "references": block, "entries": block["entries"] + sessions["rows"], "measure": measure}


def _default_usage_db():
    from oc_usage_ledger import db_path
    return db_path()
