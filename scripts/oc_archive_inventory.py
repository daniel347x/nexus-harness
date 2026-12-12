"""Pure archive-cut inventory rows; no daemon, filesystem or Workflowy writes.

``id`` is canonical (``uuid`` is the executor's compatibility alias). Names are
complete stored names, notes are strings or None when unread, timestamps are Unix
seconds, ``order`` is document preorder and ``is_dock`` is a vocabulary attribute.
Name+note sizes are UTF-8 bytes, not serialized JSON or renderer metrics.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import re
import unicodedata

import nexus_adapter
import nexus_vocab
from oc_view import extract_yaml_block


AP_RE = re.compile(r"\[ap:([a-z0-9]{3,})\]", re.I)
EMOJI_VS16_BASES = frozenset({0x203C, 0x2049, 0x2139, *range(0x2194, 0x219A), 0x2934, 0x2935, 0x3030, 0x303D})
TAGS_RE = re.compile(r"(?:^|\s)(#[\w-]+)(?=\s|$)")
HANDLE_RE = re.compile(r"\[ap:[a-z0-9]+\]|\[[a-z0-9]{3,}\]|ap:[a-z0-9]{3,}|(?<![\w-])[a-f0-9]{8,}(?:-[a-f0-9]+)*(?![\w-])", re.I)
TARGET_FIELDS = {"socket", "target", "targets", "target_handle", "target_handles", "region", "regions",
                 "write_region", "write_regions", "declared_write_region", "declared_write_regions"}
WORKING = "📁 Working notes"
CONDUCTOR_HISTORY = "📁 Conductor history"


class InventoryIncomplete(ValueError):
    """Observed incomplete source evidence; no plan may consume this inventory."""


def title(row):
    """Ordinary title, without its AP-ID or trailing tags."""
    text = row.get("title") or row.get("name") or ""
    return re.sub(r"\s+#[\w-]+", "", re.sub(r"^\[ap:[^\]]+\]\s*", "", text)).strip()


def is_conductor_history(row, root_id):
    """W4-D Inv. 8: a root child titled exactly `📁 Conductor history`, or that plus ` · ‹program›`.

    Placement only (connective, the Conductor-history lane), never closure. Near misses
    (`📁 Conductor history ·`, a bare ` ·`, a deeper node) do not match.
    """
    if not isinstance(row, dict) or root_id is None or row.get("parent_id") != root_id:
        return False
    text = title(row)
    return text == CONDUCTOR_HISTORY or (
        text.startswith(CONDUCTOR_HISTORY + " · ") and bool(text[len(CONDUCTOR_HISTORY) + 3:].strip()))


# @beacon[
#   id=oc-archive-cut@leading_ap,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Recognizes only an AP at the name's leading edge after NEXUS-supported whitespace emoji components keycaps and VS16 fallback bases; mid-title citations never become identity.,
# ]
def leading_ap(name):
    """Mirror NEXUS's _split_leading_ap_handle decoration scan on raw names.

    Keep the match's original offsets for title extraction. Ordinary text ends
    the scan; emoji content stays untouched when no leading AP follows it.
    """
    offset = 0
    while offset < len(name):
        ch = name[offset]
        if ch.isspace():
            offset += 1
        elif ch in "0123456789#*":
            end = offset + 1
            if end < len(name) and name[end] == "\ufe0f":
                end += 1
            if end >= len(name) or name[end] != "\u20e3":
                break
            offset = end + 1
        elif ord(ch) in EMOJI_VS16_BASES:
            if offset + 1 >= len(name) or name[offset + 1] != "\ufe0f":
                break
            offset += 2
        elif ch in "\u200d\ufe0f\ufe0e" or ord(ch) >= 0x1F000 or unicodedata.category(ch) in ("So", "Sk", "Mn", "Cs"):
            offset += 1
        else:
            break
    return AP_RE.match(name, offset)


def target_field(key):
    """Explicit spatial target fields, not role/what/on_return or target_version."""
    return key in TARGET_FIELDS or isinstance(key, str) and re.fullmatch(
        r"(?:(?:explicit|declared|write|target)_)*(?:target|region)s?(?:_(?:handles?|ids?|uuids?|nodes?|scopes?))?", key) is not None


# @beacon[
#   id=oc-archive-cut@handle_tokens,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Tokenizes handle-valued fields with diagnostic continuations (carry_forward's keep targets, the sweep's gate-record handles); ordinary description words after a handle are never mined into targets.,
# ]
def handle_tokens(value, known_cores=(), *, include_diagnostics=True):
    """Tokens in a handle-valued field, never a whole state's arbitrary prose.

    Bare entry-leading atoms use the shared >=3-base36 grammar (case-insensitive).
    Subsequent bracket/UUID references and exact known AP cores in any case or
    position are accepted too. Unknown mixed-alphanumeric or uppercase mnemonic
    continuations are returned for diagnostics, not silently dropped. A compact
    uppercase handle list also admits short cores; ordinary description words
    after a handle are not mined into new targets. Wrappers use this same grammar.
    include_diagnostics=False reproduces ccdbc59 admission (no mnemonic continuations).
    """
    if isinstance(value, dict):
        return [h for k in ("handle", "handles", "node_handle", "node") if k in value
                for h in handle_tokens(value[k], known_cores, include_diagnostics=include_diagnostics)]
    if isinstance(value, (list, tuple)):
        return [h for v in value for h in handle_tokens(v, known_cores, include_diagnostics=include_diagnostics)]
    if not isinstance(value, str):
        return []  # source-aware YAML decoding restores numeric handle spellings
    found = [(m.start(), m.group()) for m in HANDLE_RE.finditer(value)]
    compact = re.fullmatch(r"\s*[A-Z0-9]{3,}(?:[\s,;]+[A-Z0-9]{3,})*\s*", value) is not None
    for token in re.finditer(r"(?<![\w-])[a-z0-9]{3,}(?![\w-])", value, re.I):
        if any(start <= token.start() and token.end() <= start + len(text) for start, text in found):
            continue  # do not tokenize the interior of an explicit AP/UUID twice
        # Multiple bare handles may share an entry without commas. Exact known
        # AP cores work at every position/case. Unknown canonical uppercase
        # mnemonic cores are identifiers too, even with no digit. Description
        # words ("Ledger", "explanatory prose", "U35 OPEN, Implementation") are
        # not identifiers; a wholly compact uppercase list can name short cores.
        text = token.group()
        if (text.upper() in known_cores or
                len(text) >= 6 and re.search(r"[a-z]", text, re.I) and
                (re.search(r"\d", text) or include_diagnostics and text.isupper()) or
                include_diagnostics and compact and text.isupper()):
            found.append((token.start(), text))
    for segment in re.finditer(r"(?:^|[,;])\s*(?:subtree\(\s*)?([a-z0-9]{3,})(?=$|[\s,)])", value, re.I):
        # A later prose clause ('; Purpose [ap:...]') is not a bare handle.
        # Canonical bare AP entries are uppercase; the entry-leading atom is
        # case-insensitive just like the shared normalizer.
        if segment.start() == 0 or segment[1] == segment[1].upper():
            found.append((segment.start(1), segment[1]))
    for wrapper in re.finditer(r"\bsubtree\(\s*([^()]+?)\s*\)", value) if include_diagnostics else ():
        # Recurse only into the designated handle-valued wrapper, not prose.
        for token in handle_tokens(wrapper[1], known_cores):
            found.append((wrapper.start(1) + wrapper[1].index(token), token))
    return [h for _, h in sorted(set(found))]


class HandleIndex:
    """Frozen exact AP / normalized UUID-prefix lookup; never picks a collision."""
    def __init__(self, rows):
        self.rows = {r.get("id") or r["uuid"]: r for r in rows}
        self.ap = defaultdict(list)
        self.uuid_prefixes = defaultdict(list)
        for identifier, row in self.rows.items():
            self.uuid_prefixes[identifier.replace("-", "").lower()[:8]].append(identifier)
            m = leading_ap(row.get("name") or "")
            ap = m[1] if m else str(row.get("ap_id") or "").removeprefix("[ap:").removesuffix("]")
            if ap:
                self.ap[ap.upper()].append(identifier)

    def candidates(self, handle):
        value = str(handle).strip()
        explicit_ap = value.lower().startswith(("[ap:", "ap:"))
        core = re.sub(r"^(?:\[ap:|ap:|\[)|\]$", "", value, flags=re.I).upper()
        normalized = value.strip("[]").replace("-", "").lower()
        if not explicit_ap and re.fullmatch(r"[a-f0-9]{8,32}", normalized):
            exact = [value.lower()] if value.lower() in self.rows else []
            matches = exact or [i for i in self.uuid_prefixes.get(normalized[:8], ()) if i.replace("-", "").lower().startswith(normalized)]
            if matches:
                return matches
        return self.ap.get(core, [])

    def resolve(self, handle, warnings=None, context="handle"):
        matches = self.candidates(handle)
        if len(matches) == 1:
            return self.rows[matches[0]]
        if warnings is not None:
            warnings.append(f"{context}: {handle} " + ("ambiguous: " + ", ".join(matches) if matches else "not found (outside the inventory or a typo)"))
        return None


def decode_record(note, key):
    """Use the shared fenced-YAML reader, preserving source handle-valued scalars.

    PyYAML 1.1 converts all-digit and leading-zero 8-hex handles to decimal/octal
    integers. BaseLoader is used ONLY to recover those fields' lexical spelling;
    booleans, timestamps, versions and other record values retain safe_load types.
    """
    import yaml
    if not note or key + ":" not in note:
        return None
    block = extract_yaml_block(note, key)
    if not block or not isinstance(block.get(key), dict):
        return None
    candidates = [c for c in re.findall(r"```(?:yaml|yml)?\s*\n(.*?)```", note or "", re.S)
                  if re.search(rf"^\s*{re.escape(key)}\s*:", c, re.M)]
    if not candidates:
        m = re.search(rf"^{re.escape(key)}\s*:\s*\n((?:[ \t]+.*\n?)+)", note or "", re.M)
        candidates = [key + ":\n" + m[1]] if m else []
    raw = None
    for candidate in candidates:
        try:
            typed = block if len(candidates) == 1 else yaml.safe_load(candidate)
            if isinstance(typed, dict) and key in typed and typed[key] == block[key]:
                raw = yaml.load(candidate, Loader=yaml.BaseLoader)[key]
                break
        except yaml.YAMLError:
            continue

    def restore(typed, lexical, path=()):
        if isinstance(typed, dict) and isinstance(lexical, dict):
            return {k: restore(v, lexical.get(str(k)), path + (str(k),)) for k, v in typed.items()}
        if isinstance(typed, list) and isinstance(lexical, list):
            return [restore(v, lexical[i], path) for i, v in enumerate(typed)]
        handle_field = any(re.fullmatch(r"active_scopes(?:_\d+)?", p) for p in path) or "stage_configuration" in path
        handle_field |= "nodes" in path and any(re.fullmatch(r"keep_writable(?:_\d+)?", p) for p in path)
        handle_field |= "in_flight" in path and any(target_field(p) for p in path)
        if key == "gate_record":
            handle_field |= any(p in ("scope", "rows", "sources", "evidence", "decision") for p in path)
        if key == "program_interface":
            handle_field |= "seed" in path and any(p in ("skyview", "master_spec") for p in path)
            handle_field |= "sessions" in path and "briefs" in path
        return lexical if handle_field and isinstance(lexical, str) and typed is not None else typed

    return restore(block[key], raw) if raw is not None else block[key]


def unix_time(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()


def _dock_vocabulary(dock_tags):
    """ONE DockVocabulary for a whole walk: a snapshot passes through, ``None`` is the configured
    file, an explicit base sequence is the ``--dock-tags`` override, and ``()`` matches no base."""
    if isinstance(dock_tags, nexus_vocab.DockVocabulary):
        return dock_tags
    if dock_tags is None:
        return nexus_vocab.load_dock_vocabulary()
    return nexus_vocab.vocabulary_from_bases(dock_tags)


def inventory_row(record, order=0, dock_tags=(), *, vocab=None):
    """Normalize a cache record or existing row without inventing unread notes.

    Dock identity is one configured snapshot (``vocab`` when given, else ``dock_tags``): ``()`` keeps
    empty-base semantics, ``None`` loads ``config/nexus_vocab.toml`` and a base sequence is the
    explicit ``--dock-tags`` override. The row's tags are the shared trailing-tag reader's, so the
    column and ``is_dock`` can never disagree.
    """
    name = record.get("name") or ""
    ap = leading_ap(name)
    tags = [f"#{tag}" for tag in nexus_vocab.trailing_tags(name)]
    # Full source names own identity/tags; separate columns remain compatible
    # with callers of the original row interface.
    ap_id = f"[ap:{ap[1].upper()}]" if ap else record.get("ap_id")
    if not tags:
        tags = record.get("tags") or []
    is_dock = nexus_vocab.is_dock_tags(tags, vocab if vocab is not None else _dock_vocabulary(dock_tags))
    note = record.get("note")
    if note is not None and not isinstance(note, str):
        raise ValueError(f"inventory note is not a string: {record.get('id') or record.get('uuid')}")
    identifier = record.get("id") or record["uuid"]
    ordinary = name[ap.end():] if ap else name
    ordinary = re.sub(r"(?:\s+#[\w-]+)+\s*$", "", ordinary).strip()
    return {**record, "id": identifier, "uuid": identifier, "name": name,
            "title": ordinary, "ap_id": ap_id, "tags": tags, "note": note,
            "created_at": unix_time(record.get("created_at", record.get("createdAt"))),
            "modified_at": unix_time(record.get("modified_at", record.get("modifiedAt"))),
            "completed": None if record.get("_root_metadata_missing") else bool(record.get("completed") or record.get("completedAt")),
            "order": record.get("order", order), "is_dock": bool(record.get("is_dock") or is_dock),
            "self_bytes": len(name.encode("utf-8")) + len((note or "").encode("utf-8"))}


# @beacon[
#   id=oc-archive-cut@inventory_from_scry,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Validates an uncapped complete scry body then projects raw root and ordered descendants through the shared row interface; an explicit null note is empty in both transports while missing or invalid notes truncation duplicate IDs and count mismatches remain errors without using preview text. Dock identity comes from ONE configured vocabulary snapshot, never a NEXUS call per node.,
# ]
def inventory_from_scry(reply, dock_tags=None, terrain=None):
    """Pure tab-free scry adapter; incomplete records never reach the planner.

    Root timestamps/completion/priority remain None; descendant fields are
    retained and sibling order comes from children, never preview_tree.
    Both transports carry `note: null` for a node created without a note:
    that is empty, not unread. Missing note fields remain incomplete evidence.
    ``dock_tags=None`` uses the configured snapshot; one vocabulary serves every row.
    """
    vocabulary = _dock_vocabulary(dock_tags)
    original_ids = None
    if isinstance(reply,dict) and reply.get("mode") == "file":
        if not isinstance(terrain,dict):
            raise InventoryIncomplete("inventory_incomplete: missing scry terrain")
        original_ids = terrain.get("original_ids_seen")
        reply = {"root":{"id":terrain.get("export_root_id"),"name":terrain.get("export_root_name"),
                         "note":terrain.get("export_root_note"),"parent_id":None},
                 "children":terrain.get("nodes"),"node_count":reply.get("node_count"),
                 "export_root_children_status":terrain.get("export_root_children_status")}
    issues, records, rows, seen = [], [], [], set()
    if not isinstance(reply, dict) or not isinstance(reply.get("root"), dict):
        raise InventoryIncomplete("inventory_incomplete: missing scry root")
    status = reply.get("export_root_children_status")
    if status != "complete":
        issues.append(f"root children_status={status!r}")
    stack = [(reply["root"], reply.get("children"), None, None, True)]
    while stack:
        raw, children, parent, sibling, is_root = stack.pop()
        if not isinstance(raw, dict):
            issues.append(f"non-record child under {parent}")
            continue
        identifier = raw.get("id")
        if not isinstance(identifier, str) or not identifier:
            issues.append(f"missing identity under {parent}")
            continue
        if identifier in seen:
            issues.append(f"duplicate_id: {identifier}")
            continue
        seen.add(identifier)
        if "note" in raw and raw["note"] is None:
            raw = {**raw, "note": ""}
        if not isinstance(raw.get("note"), str):
            issues.append(f"{identifier}: note_not_read ({type(raw.get('note')).__name__})")
        if not is_root and raw.get("children_status") != "complete":
            issues.append(f"{identifier}: children_status={raw.get('children_status')!r}")
        if not is_root and raw.get("parent_id") != parent:
            issues.append(f"{identifier}: parent mismatch {raw.get('parent_id')!r} != {parent!r}")
        if not isinstance(children, list):
            issues.append(f"{identifier}: children not a list")
            children = []
        record = {k:v for k,v in raw.items() if k != "children"}
        if is_root:
            record.update({"_root_metadata_missing":True,"created_at":None,"modified_at":None,
                           "completed":None,"priority":None})
        records.append(record)
        if isinstance(record.get("note"), str):
            rows.append({**inventory_row(record,len(rows),vocab=vocabulary),"sibling_order":sibling,"in_program":True})
        stack.extend((child,child.get("children") if isinstance(child,dict) else None,identifier,n,False)
                     for n,child in reversed(list(enumerate(children))))
    for field in ("node_count","total_nodes","total_node_count"):
        if field not in reply:
            if field == "node_count":
                issues.append("node_count missing")
            continue
        expected = reply[field]
        if not isinstance(expected,int) or isinstance(expected,bool) or expected != len(seen):
            issues.append(f"{field} mismatch: stated {expected!r}, unique flattened {len(seen)}")
    if original_ids is not None and (not isinstance(original_ids,list) or len(original_ids) != len(set(original_ids)) or set(original_ids) != seen):
        issues.append("original_ids_seen mismatch or duplicates")
    if issues:
        raise InventoryIncomplete("inventory_incomplete: " + "; ".join(issues))
    return {"root":rows[0],"rows":rows,"records":records,"warnings":[],"node_count":len(rows)}


def subtree_ids(identifier, children):
    """Iterative preorder, visiting an identity once even in malformed cycles."""
    seen, stack = set(), [identifier]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        yield current
        stack.extend(reversed(children.get(current, ())))


def parent_cycles(records):
    """Report each parent-pointer cycle once, including disconnected components."""
    parents = {r["id"]: r.get("parent_id") for r in records}
    done, cycles = set(), []
    for identifier in parents:
        path, positions, current = [], {}, identifier
        while current in parents and current not in done:
            if current in positions:
                cycles.append(path[positions[current]:])
                break
            positions[current] = len(path)
            path.append(current)
            current = parents[current]
        done.update(path)
    return cycles


# @beacon[
#   id=oc-archive-cut@inventory_from_snapshot,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Projects complete ordered program rows from an offline snapshot through nexus_adapter's one strict inventory decoder (ids, parents, names, notes, bytes, times; no ConductorState is read); preserves completed and decorated leading-AP identities and reports parent cycles. Dock identity comes from ONE configured vocabulary snapshot, never a NEXUS call per node.,
# ]
def inventory_from_snapshot(snapshot, program, dock_tags=None):
    """Pure snapshot adapter retaining completed rows; one vocabulary serves every row."""
    vocabulary = _dock_vocabulary(dock_tags)
    records = nexus_adapter.parse_inventory_snapshot(snapshot).nodes
    index = {r["id"]: r for r in records}
    if len(index) != len(records):
        raise ValueError("snapshot has duplicate node identities")

    handles = HandleIndex(records)
    root_record = handles.resolve(program)
    if root_record is None:
        raise ValueError(f"snapshot root {program}: unresolved or ambiguous")
    children = defaultdict(list)
    for record in records:
        children[record.get("parent_id")].append(record)
    for siblings in children.values():
        siblings.sort(key=lambda r: r.get("priority") if r.get("priority") is not None else 0)
    edges = {p: [r["id"] for r in rs] for p, rs in children.items()}
    selected = list(subtree_ids(root_record["id"], edges))
    rows = [inventory_row(index[i], n, vocab=vocabulary) for n, i in enumerate(selected)]
    for row in rows:
        row["in_program"] = True
    cycles = parent_cycles(records)
    return {"root": rows[0], "parent": inventory_row(index[root_record["parent_id"]], vocab=vocabulary) if root_record.get("parent_id") in index else None,
            "rows": rows, "warnings": ["parent_pointer_cycle: " + " -> ".join(c) for c in cycles],
            "snapshot_timestamp": snapshot.get("snapshot_timestamp")}
