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

from oc_view import extract_yaml_block


AP_RE = re.compile(r"^\[ap:([a-z0-9]+)\](?:\s|$)", re.I)
TAGS_RE = re.compile(r"(?:^|\s)(#[\w-]+)(?=\s|$)")
REFERENCE_RE = re.compile(r"\[ap:[a-z0-9]+\]|(?<![\w-])[a-f0-9]{8}(?:-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})?(?![\w-])", re.I)


def unix_time(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()


def inventory_row(record, order=0, dock_tags=()):
    """Normalize a cache record or existing row without inventing unread notes."""
    name = record.get("name") or ""
    ap = AP_RE.match(name)
    trailing = re.search(r"(?:\s+#[\w-]+)+\s*$", name)
    tags = trailing.group().split() if trailing else []
    # Old dock.peek rows have a separate identity/tags column. The new interface
    # derives both from full name, while accepting that old transport until U6/2.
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
            "completed": bool(record.get("completed") or record.get("completedAt")),
            "order": record.get("order", order), "is_dock": bool(record.get("is_dock") or is_dock),
            "self_bytes": len(name.encode("utf-8")) + len((note or "").encode("utf-8"))}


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
    block = extract_yaml_block(note or "", "conductor_state")
    state = (block or {}).get("conductor_state")
    return isinstance(state, dict) and any(re.fullmatch(r"keep_writable(?:_\d+)?", str(k)) for k in state)


# @beacon[
#   id=oc-archive-cut@inventory_from_snapshot,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Projects complete ordered program rows and Q3 note-role history from an offline nodes-export snapshot; reports parent cycles and preserves completed identities.,
# ]
def inventory_from_snapshot(snapshot, program, dock_tags):
    """Pure F3′ adapter, retaining completed rows and referenced keep history."""
    records = snapshot["nodes_export"]["nodes"]
    index = {r["id"]: r for r in records}
    if len(index) != len(records):
        raise ValueError("snapshot has duplicate node identities")

    def resolve(handle):
        text = str(handle).lower()
        bracketed = text.startswith("[ap:")
        core = text[4:-1] if bracketed else text
        ap_matches = [r for r in records if (m := AP_RE.match(r.get("name") or "")) and m[1].lower() == core]
        if bracketed or not re.fullmatch(r"[a-f0-9]{8,}(?:-[a-f0-9-]+)?", text):
            matches = ap_matches
        else:
            matches = [r for r in records if r["id"].lower().startswith(text)]
        if len(matches) != 1:
            raise ValueError(f"snapshot handle {handle}: {len(matches)} matches")
        return matches[0]

    root_record = resolve(program)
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
    state = ((extract_yaml_block(state_row["note"], "conductor_state") or {}).get("conductor_state") if state_row else {})
    for handle in dict.fromkeys(history_references(state)):
        try:
            record = resolve(handle)
        except ValueError:
            continue  # decoder reports unresolved actual keep entries, not prose refs
        if record["id"] not in selected and is_keep_history(record.get("note")):
            rows.append({**inventory_row(record, len(rows), dock_tags), "in_program": False})
            selected.append(record["id"])
    cycles = parent_cycles(records)
    return {"root": rows[0], "parent": inventory_row(index[root_record["parent_id"]], dock_tags=dock_tags) if root_record.get("parent_id") in index else None,
            "rows": rows, "warnings": ["parent_pointer_cycle: " + " -> ".join(c) for c in cycles],
            "snapshot_timestamp": snapshot.get("snapshot_timestamp")}
