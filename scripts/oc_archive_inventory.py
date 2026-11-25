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

from oc_view import extract_yaml_block


AP_RE = re.compile(r"\[ap:([a-z0-9]{3,})\]", re.I)
EMOJI_VS16_BASES = frozenset({0x203C, 0x2049, 0x2139, *range(0x2194, 0x219A), 0x2934, 0x2935, 0x3030, 0x303D})
TAGS_RE = re.compile(r"(?:^|\s)(#[\w-]+)(?=\s|$)")
REFERENCE_RE = re.compile(r"\[ap:[a-z0-9]+\]|(?<![\w-])[a-f0-9]{8}(?:-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})?(?![\w-])", re.I)
HANDLE_RE = re.compile(r"\[ap:[a-z0-9]+\]|\[[a-z0-9]{3,}\]|ap:[a-z0-9]{3,}|(?<![\w-])[a-f0-9]{8,}(?:-[a-f0-9]+)*(?![\w-])", re.I)
TARGET_FIELDS = {"socket", "target", "targets", "target_handle", "target_handles", "region", "regions",
                 "write_region", "write_regions", "declared_write_region", "declared_write_regions"}
DOCK_TAGS = ("#wfy-ns", "#mealplan-docks")
WORKING = "📁 Working notes"


class InventoryIncomplete(ValueError):
    """Observed incomplete source evidence; no plan may consume this inventory."""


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
#   comment=Tokenizes handle-valued fields with diagnostic continuations; tokens that resolve to nothing never select a scope primary; the shared scope helper uses pre-widening admission only to preserve old terminal keeps.,
# ]
def handle_tokens(value, known_cores=(), *, include_diagnostics=True):
    """Tokens in a handle-valued field, never a whole state's arbitrary prose.

    Bare entry-leading atoms use the shared >=3-base36 grammar (case-insensitive).
    Subsequent bracket/UUID references and exact known AP cores in any case or
    position are accepted too. Unknown mixed-alphanumeric or uppercase mnemonic
    continuations are returned for diagnostics, not silently dropped. A compact
    uppercase handle list also admits short cores; ordinary description words
    after a handle are not mined into new targets. Wrappers use this same grammar.
    Tokens that resolve to nothing never select the primary: scope_entry_handles
    owns that decision. include_diagnostics=False reproduces ccdbc59 admission
    solely to identify newly recognized primaries, not to drop their warnings.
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


STRUCTURED_SCOPE_KEYS = ("primary", "supports", "subtree")


def structured_scope(value, known_cores=()):
    """A structured `active_scopes` entry, written in the string grammar.

    Conductors may list an open unit as `{primary: …, supports: […], subtree: […],
    label: …, note: …}`. It reads as its primary, then its supports, then
    `subtree(<handle>)` for each subtree handle; label and note are prose and never
    mined. Any other value is returned unchanged. Only the scope readers call this:
    `handle_tokens` stays as it was for every other field (close evidence included).
    """
    if not isinstance(value, dict) or not any(k in value for k in STRUCTURED_SCOPE_KEYS):
        return value
    parts = handle_tokens(value.get("primary"), known_cores) + handle_tokens(value.get("supports"), known_cores)
    parts += [f"subtree({t})" for t in handle_tokens(value.get("subtree"), known_cores)]
    parts += handle_tokens({k: v for k, v in value.items() if k not in STRUCTURED_SCOPE_KEYS}, known_cores)
    return ", ".join(parts)


# @beacon[
#   id=oc-archive-cut@scope_entry_handles,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The planner and recheck's one scope-role owner: first real match is primary; unresolved diagnostics never select or demote; newly recognized primaries are terminal keeps and never inner anchors that soften an old terminal. A structured {primary, supports, subtree} entry reads through structured_scope; its primary is newly recognized, so it is a terminal subtree keep.,
# ]
def scope_entry_handles(value, index):
    """Resolve scope roles monotonically, separate from lexical diagnostics.

    The first token naming any real candidate is primary (ambiguity retains every
    candidate, never picks a collision). ccdbc59's first-token admission identifies
    its old primary; any newly recognized primary is a forced terminal subtree
    keep and cannot make another primary enclosing. Both readers consume these
    same terminal/anchor obligations. With no real match all role sets are empty.
    A structured entry is read as `structured_scope` writes it; the old reader saw
    no handle in it, so its primary is newly recognized and terminal.
    """
    text = structured_scope(value, index.ap)
    tokens = list(dict.fromkeys(handle_tokens(text, index.ap)))
    matches = [index.candidates(token) for token in tokens]
    primary = next((ids for ids in matches if ids), [])
    legacy_tokens = handle_tokens(value, index.ap, include_diagnostics=False)
    legacy_primary = index.candidates(legacy_tokens[0]) if legacy_tokens else []
    terminal = set(primary) - set(legacy_primary)
    explicit = set()
    if isinstance(text, str):
        for wrapper in re.finditer(r"\bsubtree\(\s*([^()]+?)\s*\)", text):
            for token in handle_tokens(wrapper[1], index.ap):
                explicit.update(index.candidates(token))
    return {"raw": value, "primary_ids": primary,
            "anchor_primary_ids": [i for i in primary if i not in terminal],
            "terminal_primary_ids": sorted(terminal),
            "ids": list(dict.fromkeys(i for ids in matches for i in ids)),
            "explicit_subtree_ids": sorted(explicit), "classifications": []}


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


def keep_history_records(note):
    """Q3 recognizes version/prune-named YAML ConductorState records by NOTE.

    Real MCI preserves ``conductor_state_v933_pruned`` (and later sections), not
    the live key verbatim. No title, quoted comment or prose keep-list is read.
    """
    keys = dict.fromkeys(re.findall(r"^\s*(conductor_state(?:_[a-zA-Z0-9_]+)?)\s*:", note or "", re.M))
    return [(key, state) for key in keys if (state := decode_record(note, key)) is not None
            and any(re.fullmatch(r"keep_writable(?:_\d+)?", str(k)) for k in state)]


# @beacon[
#   id=oc-archive-cut@decode_cut_state,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Decodes live state and source-spelled handles; live keep-list wins otherwise only history-prune locators supply the newest written/version list; unparseable history versions warn and rank as unknown; a written time may carry prose after its leading timestamp; --empty-keep supplies an empty list only when readable state records no list at all.,
# ]
def decode_cut_state(state, rows, state_note=None, finished=False, empty_keep=False):
    """Select locator-only keep history without scopes; unknown versions warn, not raise.

    Written time ranks first. On a written-time tie an unknown version ranks below
    every known integer; the stable origin string breaks remaining ties.
    empty_keep (one explicit run) reads an absent or null list as empty, never a
    recorded-but-malformed one and never unreadable state; scopes still apply.
    """
    warnings, recorded = [], []
    if state_note is not None:
        state = decode_record(state_note, "conductor_state")
    unreadable = not isinstance(state, dict) or not state
    if unreadable:
        warnings.append("conductor_state_missing_or_malformed")
        state = {}
    index = HandleIndex(rows)

    def valid_keep(value, origin):
        if value is not None:
            recorded.append(origin)  # a written list, even a malformed one, is never read as empty
        if not isinstance(value, dict) or not isinstance(value.get("nodes"), list):
            warnings.append(f"keep_writable_malformed: {origin}: expected written and nodes list")
            return None
        try:
            written = written_time(value["written"])
            if written is None:
                raise ValueError("null written")
        except (KeyError, ValueError, TypeError, OverflowError):
            warnings.append(f"keep_writable_malformed: {origin}: invalid written")
            return None
        return value

    keep = valid_keep(state["keep_writable"], "live") if "keep_writable" in state else None
    source = "live" if keep is not None else None
    if keep is None and not finished:
        histories = []
        for handle in history_locator_references(state):
            record = index.resolve(handle)
            if not record:
                continue
            for record_key, historical in keep_history_records(record.get("note")):
                for key, value in historical.items():
                    if not re.fullmatch(r"keep_writable(?:_\d+)?", str(key)):
                        continue
                    origin = f"{record.get('id') or record['uuid']}:{record_key}:{key}"
                    candidate = valid_keep(value, origin)
                    if candidate is not None:
                        try:
                            suffix = int(key.rsplit("_", 1)[1]) if re.search(r"_\d+$", key) else int(historical.get("version") or 0)
                        except (ValueError, TypeError, OverflowError):
                            suffix = None
                            warnings.append(f"keep_writable_malformed: {origin}: unknown version {historical.get('version')!r}")
                        histories.append((written_time(candidate["written"]), suffix is not None, suffix or 0, origin, candidate))
        if histories:
            _, _, _, source, keep = max(histories, key=lambda r: r[:4])
        else:
            warnings.append("keep_writable_missing: no valid live or referenced ConductorState history list")
    if keep is None and finished:
        keep = {"written": datetime.now(timezone.utc).isoformat(), "closed": "the whole program (--finished)", "nodes": []}
        source = "--finished"
    if keep is None and empty_keep:
        if unreadable or recorded:
            why = "ConductorState unreadable" if unreadable else "a recorded list is malformed: " + ", ".join(recorded)
            warnings.append(f"empty_keep_refused: {why}; the whole program stays")
        else:
            keep = {"written": datetime.now(timezone.utc).isoformat(), "closed": "no recorded list (--empty-keep, this run only)", "nodes": []}
            source = "--empty-keep"
    return {"state": state, "keep": keep, "keep_source": source, "warnings": warnings}


def unix_time(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()


WRITTEN_LEAD = re.compile(r"\s*(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?)\s*(Z|UTC|[+-]\d{2}:?\d{2})?(?![\d:])")


def written_time(value):
    """A keep list's written time; Conductors may annotate it ('2026-11-19 10:03Z, C192, at …'):
    the leading timestamp is the time, the prose after it is commentary."""
    try:
        return unix_time(value)
    except (ValueError, TypeError):
        lead = WRITTEN_LEAD.match(str(value)) if isinstance(value, str) else None
        if not lead:
            raise
        zone = lead.group(2) or "Z"
        return unix_time(lead.group(1) + ("Z" if zone == "UTC" else zone))


def inventory_row(record, order=0, dock_tags=()):
    """Normalize a cache record or existing row without inventing unread notes."""
    name = record.get("name") or ""
    ap = leading_ap(name)
    trailing = re.search(r"(?:\s+#[\w-]+)+\s*$", name)
    tags = trailing.group().split() if trailing else []
    # Full source names own identity/tags; separate columns remain compatible
    # with callers of the original row interface.
    ap_id = f"[ap:{ap[1].upper()}]" if ap else record.get("ap_id")
    if not tags:
        tags = record.get("tags") or []
    bases = {str(t).lstrip("#") for t in dock_tags}
    is_dock = any(t.lstrip("#") in bases or any(t.lstrip("#") == f"{b}--{p}" for b in bases for p in ("local", "fav")) for t in tags)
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
#   comment=Validates an uncapped complete scry body then projects raw root and ordered descendants through the shared row interface; rejects truncation missing notes duplicate IDs and count mismatches without using preview text. In a file terrain (a complete export) a null note is a node that never had a note and reads as empty; the in-band route keeps null as unread.,
# ]
def inventory_from_scry(reply, dock_tags=DOCK_TAGS, terrain=None):
    """Pure tab-free scry adapter; incomplete records never reach the planner.

    Root timestamps/completion/priority remain None; descendant fields are
    retained and sibling order comes from children, never preview_tree.
    A file terrain is the daemon's complete export, where a node created
    without a note carries `note: null`: that is an empty note, not an unread one.
    """
    original_ids, null_note_is_empty = None, False
    if isinstance(reply,dict) and reply.get("mode") == "file":
        null_note_is_empty = True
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
        if null_note_is_empty and raw.get("note") is None:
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
            rows.append({**inventory_row(record,len(rows),dock_tags),"sibling_order":sibling,"in_program":True})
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


def history_locator_references(state):
    """The one history/prune locator set for live, frozen and recheck readers.

    Unrelated dispatch/role citations never select a historical keep-list, even
    when their records happen to be cheap to read inside the inventory.
    """
    if isinstance(state,dict):
        found = []
        for key,value in state.items():
            locator = bool(re.search(r"history|prun",str(key),re.I))
            locator |= bool(isinstance(value,str) and (re.match(r"v\d+|session_",str(key)) or key == "authority")
                            and re.search(r"history|prun|archived?",value,re.I))
            if locator:
                found.extend(history_references(value))
            elif isinstance(value,(dict,list)):
                found.extend(history_locator_references(value))
        return list(dict.fromkeys(found))
    if isinstance(state,list):
        return list(dict.fromkeys(h for value in state for h in history_locator_references(value)))
    return []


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


def history_references(state):
    """Locate cited record candidates, not keep targets; Q3 tests their NOTE role.

    History references can sit in pruned/version/carry prose. Inspect live state
    values (never comments), but no such prose becomes a keep-list itself.
    """
    if isinstance(state, dict):
        return [h for v in state.values() for h in history_references(v)]
    if isinstance(state, list):
        return [h for v in state for h in history_references(v)]
    return REFERENCE_RE.findall(state) if isinstance(state, str) else []


def is_keep_history(note):
    return bool(keep_history_records(note))


# @beacon[
#   id=oc-archive-cut@inventory_from_snapshot,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Projects complete ordered program rows and locator-only Q3 note-role history from an offline snapshot; preserves completed and decorated leading-AP identities and reports parent cycles.,
# ]
def inventory_from_snapshot(snapshot, program, dock_tags):
    """Pure snapshot adapter retaining completed rows and locator-only keep history."""
    records = snapshot["nodes_export"]["nodes"]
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
    rows = [inventory_row(index[i], n, dock_tags) for n, i in enumerate(selected)]
    for row in rows:
        row["in_program"] = True
    state_row = next((r for r in rows if r.get("parent_id") == root_record["id"] and extract_yaml_block(r["note"] or "", "conductor_state")), None)
    state = decode_record(state_row["note"], "conductor_state") if state_row else {}
    for handle in history_locator_references(state):
        record = handles.resolve(handle)
        if record is None:
            continue  # decoder reports unresolved actual keep entries, not prose refs
        if record["id"] not in selected and is_keep_history(record.get("note")):
            rows.append({**inventory_row(record, len(rows), dock_tags), "in_program": False})
            selected.append(record["id"])
    cycles = parent_cycles(records)
    return {"root": rows[0], "parent": inventory_row(index[root_record["parent_id"]], dock_tags=dock_tags) if root_record.get("parent_id") in index else None,
            "rows": rows, "warnings": ["parent_pointer_cycle: " + " -> ".join(c) for c in cycles],
            "snapshot_timestamp": snapshot.get("snapshot_timestamp")}
