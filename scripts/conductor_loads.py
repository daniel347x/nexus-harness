"""Pure source selection and card projection for the U3 version 1 manifest.

Inputs are already read source records and recorded pointers, not a Workflowy
connection. P4 supplies the live adapter and delivery inventory; P1 neither
attaches material to a session nor changes that session's residency. No function
here starts work, writes a store, or decides the next job.
"""
from __future__ import annotations

import ast
from copy import deepcopy
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

from conductor_fork_policy import ACTS, ForkPolicyError, parse_on_return


MANIFEST = Path(__file__).resolve().parents[1] / "config" / "conductor_loads.json"
BINDINGS = {
    "program_root", "policy", "briefs", "purpose", "standing_inputs", "required_clauses",
    "required_guidance", "state", "decisions", "effective_bar", "test_protocol", "hot_list",
    "project_maps", "project_procedures", "target_recipe", "target_guidance", "role_rows",
    "named_clause_rows", "scope_recipe", "spec_recipe",
}
PREDICATES = {
    "target_kind", "command", "job_form", "scope_kind", "outcome", "tests_present",
    "tethers_present", "mapped_boundary", "allocator_present", "has_helpers",
    "new_dispatch_kind", "plan_or_test_change", "toolkit_change", "ledger_items_present",
    "prompt_author_requested",
}
SELECTORS = {"note", "section", "non_table", "table_rows", "python_symbols", "provided"}
AP = re.compile(r"\[ap:[A-Za-z0-9]+\]")
ROLE = re.compile(r"^([A-Z][A-Z0-9_]*)\b")
CLAUSE_HEADERS = (
    "Worker clause", "What it contains", "Status for Manager", "Status for conductor",
    "Status for worker agents", "When it applies", "Last edited", "Conductor guidance", "Human guidance",
)


def _gap(message, field="source"):
    return ForkPolicyError(message, code="missing_source", field=field)


def _items(value):
    return [] if value is None else value if isinstance(value, list) else [value]


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _reference(value):
    if isinstance(value, str):
        handle = AP.search(value)
        return {"handle": handle.group() if handle else value}
    if isinstance(value, dict) and any(key in value for key in ("handle", "file")):
        return deepcopy(value)
    raise _gap("A recorded source pointer is unavailable.")


def _key(source):
    return source.get("handle", source.get("file"))


def _typed_member(value, choices):
    return choices == ["*"] or any(type(value) is type(choice) and value == choice for choice in choices)


def validate_manifest(manifest: dict) -> None:
    """Validate the finite source/selector/rule grammar, not optional work metadata."""
    if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise ForkPolicyError("The load manifest must use schema version 1.")
    ids = set()
    for source in manifest.get("sources", []):
        if source.get("id") in ids or not source.get("id"):
            raise ForkPolicyError("Each manifest source needs a unique id.")
        ids.add(source["id"])
        if sum(key in source for key in ("handle", "file", "bind")) != 1:
            raise ForkPolicyError("A source needs exactly one handle, file or binding.")
        if set(source) - {"id", "handle", "file", "bind", "select", "evidence"}:
            raise ForkPolicyError("The source record contains unsupported grammar fields.")
        if "file" in source and (not isinstance(source["file"], str) or PurePosixPath(source["file"]).is_absolute()
                                 or ".." in PurePosixPath(source["file"]).parts or "\\" in source["file"]
                                 or ":" in source["file"]):
            raise ForkPolicyError("A file source must be repository-relative.")
        if "bind" in source and source["bind"] not in BINDINGS:
            raise ForkPolicyError("The source binding is outside the version 1 vocabulary.")
        kind = source.get("select", {}).get("kind")
        if kind not in SELECTORS or (kind == "provided" and "bind" not in source):
            raise ForkPolicyError("The source selector is outside the version 1 grammar.")
        select = source["select"]
        required = {"section": ("heading",), "table_rows": ("header", "keys"),
                    "python_symbols": ("symbols",)}.get(kind, ())
        if set(select) != {"kind", *required} or not all(select.get(key) for key in required) or not source.get("evidence"):
            raise ForkPolicyError("A source needs its exact selector fields and evidence.")
        for key in ("header", "keys", "symbols"):
            if key in select and (not isinstance(select[key], list) or not all(
                    isinstance(value, str) and value for value in select[key])):
                raise ForkPolicyError("Selector headers keys and symbols must be exact string lists.")
        if "keys" in select and "*" in select["keys"] and select["keys"] != ["*"]:
            raise ForkPolicyError("The table-row wildcard must appear alone.")
    known = ids | set(manifest.get("groups", {})) | set(manifest.get("choices", {})) | {"generated_card"}
    for refs in list(manifest.get("groups", {}).values()) + list(manifest.get("profiles", {}).values()):
        if not isinstance(refs, list) or any(ref not in known for ref in refs):
            raise ForkPolicyError("A load group or profile names an unavailable source.")
    for profile, additions in manifest.get("profile_group_additions", {}).items():
        if profile not in manifest["profiles"] or any(
                name not in manifest["groups"] or any(ref not in known for ref in refs)
                for name, refs in additions.items()):
            raise ForkPolicyError("A profile group addition names unavailable material.")
    rule_ids = set()
    for rule in manifest.get("rules", []):
        if not rule.get("id") or rule["id"] in rule_ids:
            raise ForkPolicyError("Each material rule needs a unique id.")
        rule_ids.add(rule["id"])
        if set(rule) - {"id", "wake", "acts", "seats", "when", "add", "evidence"}:
            raise ForkPolicyError("The material rule contains unsupported grammar fields.")
        for field in ("wake", "acts", "seats"):
            values = rule.get(field)
            if not isinstance(values, list) or not values or not all(isinstance(v, str) for v in values) or (
                    "*" in values and values != ["*"]):
                raise ForkPolicyError("Rule match fields are exact string lists, or one wildcard.")
        when = rule.get("when", {})
        if not isinstance(when, dict) or set(when) - PREDICATES:
            raise ForkPolicyError("A material rule contains an unsupported predicate.")
        for values in when.values():
            if not isinstance(values, list) or not values or any(type(v) not in (str, int, float, bool, type(None))
                                                                 for v in values) or (
                    "*" in values and values != ["*"]):
                raise ForkPolicyError("Rule conditions use exact typed scalar lists.")
        if any(ref not in known for ref in rule.get("add", [])) or not rule.get("evidence"):
            raise ForkPolicyError("A material rule names an unavailable addition or evidence.")


def load_manifest(path: str | Path = MANIFEST) -> dict:
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_manifest(manifest)
    return manifest


def _outside_fences(lines):
    fence = None
    outside = []
    for line in lines:
        match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        if fence:
            outside.append(False)
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
                fence = None
        elif match:
            fence = match[1]
            outside.append(False)
        else:
            outside.append(True)
    return outside


def heading_inventory(text: str) -> list[dict]:
    """Exact ATX headings outside fences, each with its complete nested span."""
    lines = text.splitlines(keepends=True)
    headings = []
    for number, (line, outside) in enumerate(zip(lines, _outside_fences(lines)), 1):
        if not outside:
            continue
        match = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?)|[ \t]*)$", line.rstrip("\r\n"))
        if match:
            heading = re.sub(r"[ \t]+#+[ \t]*$", "", match[2] or "").strip()
            headings.append({"heading": heading, "level": len(match[1]), "start_line": number})
    for index, item in enumerate(headings):
        item["end_line"] = next((later["start_line"] - 1 for later in headings[index + 1:]
                                 if later["level"] <= item["level"]), len(lines))
    return headings


def _cells(line):
    raw = line.rstrip("\r\n").strip()
    if not raw.startswith("|"):
        return None
    cells, cell, escaped, ticks = [], "", False, 0
    index = 1
    while index < len(raw):
        char = raw[index]
        if escaped:
            cell += char
            escaped = False
        elif char == "\\":
            cell += char
            escaped = True
        elif char == "`":
            end = index
            while end < len(raw) and raw[end] == "`":
                end += 1
            count = end - index
            ticks = 0 if ticks == count else count if not ticks else ticks
            cell += raw[index:end]
            index = end
            continue
        elif char == "|" and not ticks:
            cells.append(cell.strip())
            cell = ""
        else:
            cell += char
        index += 1
    if cell.strip() or not raw.endswith("|"):
        cells.append(cell.strip())
    return cells


def _tables(text):
    lines = text.splitlines(keepends=True)
    outside = _outside_fences(lines)
    tables, index = [], 0
    while index + 1 < len(lines):
        header, separator = _cells(lines[index]), _cells(lines[index + 1])
        if outside[index] and outside[index + 1] and header and separator and len(header) == len(separator) and all(
                re.fullmatch(r":?-{3,}:?", value.replace(" ", "")) for value in separator):
            start, index, rows = index + 1, index + 2, []
            while index < len(lines) and outside[index]:
                values = _cells(lines[index])
                if values is None or len(values) != len(header):
                    break
                rows.append({"cells": values, "line": index + 1})
                index += 1
            tables.append({"header": header, "rows": rows, "start_line": start, "end_line": index})
        else:
            index += 1
    return tables


def _table(text, header):
    matches = [table for table in _tables(text) if table["header"] == header]
    if len(matches) != 1:
        raise _gap("The exact ordered table header is missing or ambiguous.")
    return matches[0]


def _row_key(row, header):
    if header[0] == "Role":
        match = ROLE.match(row["cells"][0].strip("` "))
        return match[1] if match else None
    identity = row["cells"][header.index("Clause")] if "Clause" in header else row["cells"][0]
    match = AP.search(identity)
    return match.group() if match else identity


def _span(source, document, start, end, *, selector=None):
    text = document["text"]
    source_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    identity = document.get("identity") or _key(source)
    revision = document.get("revision_or_modified", document.get("revision", document.get("modified")))
    witness = {"source": identity, "source_digest": source_digest,
               "revision_or_modified": revision, "start_line": start, "end_line": end}
    return {**witness, "selector": deepcopy(selector or source["select"]),
            "text": "".join(text.splitlines(keepends=True)[start - 1:end]),
            "witness": json.dumps(witness, sort_keys=True, ensure_ascii=False, separators=(",", ":")),
            "evidence": deepcopy(source.get("evidence", [])),
            **({"commit": document["commit"]} if "commit" in document else {}),
            **({"blob": document["blob"]} if "blob" in document else {})}


# @beacon[
#   id=conductor-loads@resolve_selector,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Resolves exact semantic-note section table non-table supplied-window or top-level Python spans with complete source witnesses; fenced headings and ambiguous names never silently select text and Python excerpts record their consumed commit and blob.,
# ]
def resolve_selector(source: dict, document: dict) -> list[dict]:
    """Return exact UTF-8 spans; a named source gap is not an invented excerpt."""
    select = source["select"]
    if not isinstance(document, dict):
        raise _gap("The source record is unavailable.")
    if select["kind"] == "subtree" and source.get("provided") is True:
        if "nodes" not in document:
            raise _gap("The explicitly provided subtree has no source inventory.")
        return [span for node in document["nodes"] for span in resolve_selector(
            {**source, "handle": node["identity"], "select": {"kind": "note"}}, node)]
    if not isinstance(document.get("text"), str) or document.get("complete", True) is not True:
        raise _gap("The complete semantic source text is unavailable.")
    text, lines = document["text"], document["text"].splitlines(keepends=True)
    kind = select["kind"]
    if kind == "note":
        return [_span(source, document, 1, len(lines))]
    if kind == "window" and source.get("provided") is True:
        start, end = select.get("start_line"), select.get("end_line")
        if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines):
            raise _gap("The recorded source window is unavailable.")
        return [_span(source, document, start, end)]
    if kind == "section":
        matches = [item for item in heading_inventory(text) if item["heading"] == select["heading"]]
        if len(matches) != 1:
            raise _gap("The exact heading is missing or ambiguous.", select["heading"])
        return [_span(source, document, matches[0]["start_line"], matches[0]["end_line"])]
    if kind == "non_table":
        table_lines = {line for table in _tables(text) for line in range(table["start_line"], table["end_line"] + 1)}
        spans, start = [], None
        for number in range(1, len(lines) + 2):
            if number <= len(lines) and number not in table_lines:
                start = number if start is None else start
            elif start is not None:
                spans.append(_span(source, document, start, number - 1))
                start = None
        return spans
    if kind == "table_rows":
        table = _table(text, select["header"])
        rows = table["rows"]
        if select["keys"] != ["*"]:
            selected = []
            for key in select["keys"]:
                matches = [row for row in rows if _row_key(row, table["header"]) == key]
                if len(matches) != 1:
                    raise _gap("The exact table row key is missing or ambiguous.", str(key))
                selected += matches
            rows = sorted(selected, key=lambda row: row["line"])
        return [_span(source, document, row["line"], row["line"]) for row in rows]
    if kind == "python_symbols":
        if not document.get("commit"):
            raise _gap("The consumed Python file commit is unavailable.")
        if "blob" not in document:
            raw = text.encode("utf-8")
            document = {**document, "blob": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()}
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            raise _gap("The consumed Python file could not be parsed.") from exc
        spans = []
        for name in select["symbols"]:
            nodes = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                     and node.name == name]
            if len(nodes) != 1:
                raise _gap("The exact top-level Python symbol is missing or ambiguous.", name)
            node = nodes[0]
            start = min([node.lineno] + [decorator.lineno for decorator in node.decorator_list])
            if start > 1 and lines[start - 2].strip() == "# ]":
                cursor = start - 2
                while cursor >= 0 and lines[cursor].lstrip().startswith("#"):
                    if lines[cursor].strip() == "# @beacon[":
                        start = cursor + 1
                        break
                    cursor -= 1
            spans.append(_span(source, document, start, node.end_lineno))
        return spans
    raise _gap("The supplied selector boundary is unavailable.")


def decision_inventory(context: dict) -> list[dict]:
    """Union recorded pointer sets; the existing frontier owner supplies unabsorbed.

    No history crawl or new frontier algorithm. The adapter supplies DECISION
    identities, including those referenced by live memory and legacy baton fields.
    Locators become whole notes. Absorbed history is not another input.
    """
    inputs = _mapping(context.get("decision_inputs"))
    result, seen = [], set()
    for kind in ("policy", "adoption", "contract_locks", "last_decision", "unabsorbed", "live_sources"):
        for value in _items(inputs.get(kind)):
            ref = _reference(value)
            key = ref.get("identity") or _key(ref)
            if key not in seen:
                seen.add(key)
                result.append({**ref, "select": {"kind": "note"}})
    return result


def _roles(context):
    result = list(_items(context.get("seats")))
    original = _mapping(context.get("original_job"))
    for key in ("role", "stands_for"):
        result += _items(context.get(key, original.get(key)))
    try:
        hint = parse_on_return(context.get("on_return"), job=context.get("job", "main"))
        result += _items(hint.get("seat"))
    except ForkPolicyError:
        pass
    return list(dict.fromkeys(value for value in result if isinstance(value, str)))


def _recorded_rows(context, manifest):
    """Read exact canonical rows only for roles/clauses the authored job names."""
    documents, result = _mapping(context.get("sources")), {"role": [], "clause": []}
    card = manifest["card"]
    requests = [(card["role_source"], card["role_header"], "role", _roles(context))]
    named = _items(context.get("named_clauses"))
    if named:
        for source in card["clause_sources"]:
            header = card["facet_header"] if source == "8e0847bf" else card["clause_header"]
            requests.append((source, header, "clause", named))
        requests.append((card["human_source"], card["human_header"], "clause", named))
    for source, header, kind, keys in requests:
        document = documents.get(source)
        if not keys or not isinstance(document, dict) or not isinstance(document.get("text"), str):
            continue
        try:
            table = _table(document["text"], header)
        except ForkPolicyError:
            continue
        for row in table["rows"]:
            if _row_key(row, header) in keys:
                result[kind].append({"handle": source, "select": {
                    "kind": "table_rows", "header": header, "keys": [_row_key(row, header)]},
                    "fields": dict(zip(header, row["cells"]))})
    return result


def _bindings(context, manifest):
    bindings = deepcopy(_mapping(context.get("bindings")))
    policy = _mapping(context.get("policy"))
    recorded = {**_mapping(context.get("original_job")), **_mapping(context.get("facts")), **context}
    pointers = {
        "program_root": context.get("program_root"), "policy": context.get("policy_source"),
        "briefs": _mapping(context.get("registry_row")).get("briefs"), "purpose": context.get("purpose_sources"),
        "state": context.get("state_source"), "standing_inputs": policy.get("standing_inputs"),
        "target_recipe": recorded.get("target_recipe"), "target_guidance": recorded.get("target_guidance"),
        "project_maps": recorded.get("project_maps"), "project_procedures": recorded.get("project_procedures"),
        "scope_recipe": manifest["binding_recipes"]["scope_recipe"].get(recorded.get("scope_kind")),
        "spec_recipe": manifest["binding_recipes"]["spec_recipe"].get(recorded.get("spec_kind", recorded.get("target_kind"))),
        "decisions": decision_inventory(context),
    }
    clauses = _items(policy.get("required_conductor_worker_clauses"))
    pointers["required_clauses"] = clauses
    pointers["required_guidance"] = [value["guidance"] for value in clauses if isinstance(value, dict) and value.get("guidance")]
    bar = policy.get("audit_bar") or {}
    standing_bar = bar.get("bar") if isinstance(bar, dict) else None
    if standing_bar is None and isinstance(bar, dict) and isinstance(bar.get("criterion"), str):
        explicit = list(dict.fromkeys(AP.findall(bar["criterion"])))
        standing_bar = explicit[0] if len(explicit) == 1 else None
    pointers["effective_bar"] = context.get("pinned_effective_bar", standing_bar)
    tests = policy.get("tests") or {}
    if isinstance(tests, dict):
        pointers["test_protocol"], pointers["hot_list"] = tests.get("protocol"), tests.get("hot_list")
    if _roles(context):
        pointers["role_rows"] = [{"handle": manifest["card"]["role_source"], "select": {
            "kind": "table_rows", "header": manifest["card"]["role_header"], "keys": _roles(context)}}]
    recorded = _recorded_rows(context, manifest)
    # Actual rows may name both a role's and a selected clause's guidance. The
    # closed target_guidance binding carries their ordered whole-note pointers.
    guidance = _items(pointers.get("target_guidance"))
    recipes = _items(pointers.get("target_recipe"))
    for row in recorded["role"] + recorded["clause"]:
        fields = row["fields"]
        guidance += AP.findall(fields.get("conductor_guidance", fields.get("Conductor guidance", "")))
        if row in recorded["role"]:
            recipes += AP.findall(fields.get("recipe", ""))
    if guidance:
        pointers["target_guidance"] = list(dict.fromkeys(_key(_reference(ref)) for ref in guidance))
    if recipes:
        pointers["target_recipe"] = list(dict.fromkeys(_key(_reference(ref)) for ref in recipes))
    pointers["named_clause_rows"] = [
        {key: row[key] for key in ("handle", "select")}
        for row in recorded["clause"]] + _items(context.get("selected_clause_rows"))
    for key, value in pointers.items():
        if key not in bindings and value is not None:
            bindings[key] = _items(value)
    return bindings


def _expand(refs, context, manifest):
    index = {row["id"]: row for row in manifest["sources"]}
    bindings = _bindings(context, manifest)
    result, unavailable, seen = [], [], set()

    def source(row):
        key = (_key(row), json.dumps(row["select"], sort_keys=True), row.get("identity"))
        if key not in seen:
            seen.add(key)
            result.append(row)

    def visit(ref, path=()):
        if ref in path:
            raise ForkPolicyError("The material manifest contains a group cycle.")
        if ref == "generated_card":
            return
        if ref in manifest.get("groups", {}):
            for child in manifest["groups"][ref]:
                visit(child, (*path, ref))
            profile = "running_relay" if context.get("live_relay") is True or context.get(
                "unresolved_stopped_series") is True else "non_relay"
            for child in manifest.get("profile_group_additions", {}).get(profile, {}).get(ref, []):
                visit(child, (*path, ref))
        elif ref in manifest.get("choices", {}):
            choice = manifest["choices"][ref]
            value = context.get(choice["input"])
            options = choice["one_of"]
            selected = [name for name in options if value in (name, _key(index[name]))]
            if len(selected) == 1:
                visit(selected[0], (*path, ref))
            else:
                unavailable.append({"source": ref, "reason": "The existing INIT model-rule selection is unavailable."})
        else:
            row = deepcopy(index[ref])
            if "bind" not in row:
                source(row)
                return
            binding = row.pop("bind")
            if not bindings.get(binding) and binding in ("spec_recipe", "scope_recipe"):
                unavailable.append({"source": binding, "reason": "The declared recipe kind is unavailable; use the focused backstop."})
            for value in _items(bindings.get(binding)):
                try:
                    pointer = _reference(value)
                except ForkPolicyError as exc:
                    unavailable.append({"source": binding, "reason": str(exc)})
                    continue
                provided = row["select"]["kind"] == "provided"
                selector = pointer.get("select", {"kind": "note"}) if provided else row["select"]
                guidance = pointer.pop("guidance", None) if binding == "required_clauses" else None
                source({**row, **pointer, "select": deepcopy(selector), "provided": provided})
                if guidance is not None:
                    paired = deepcopy(index["required_guidance"])
                    paired.pop("bind")
                    source({**paired, **_reference(guidance), "select": {"kind": "note"}})
    for ref in refs:
        visit(ref)
    return result, unavailable


def _witnesses(retained):
    witnesses = []
    for value in retained:
        try:
            witness = json.loads(value)
        except (ValueError, TypeError):
            continue  # An id or card entry is not a residency proof.
        fields = ("source", "source_digest", "revision_or_modified", "start_line", "end_line")
        if isinstance(witness, dict) and all(key in witness for key in fields) and witness["source_digest"] and (
                witness["revision_or_modified"] is not None) and type(witness["start_line"]) is int and type(
                    witness["end_line"]) is int:
            witnesses.append(witness)
    return witnesses


def _same_version(left, right):
    return all(left.get(key) == right.get(key) for key in ("source", "source_digest", "revision_or_modified")) and (
        left.get("revision_or_modified") is not None)


def _delivery(requirements, documents, retained, manifest):
    held = _witnesses(retained)
    groups = {}
    for requirement in requirements:
        for span in requirement.get("spans", []):
            key = (span["source"], span["source_digest"], span["revision_or_modified"])
            groups.setdefault(key, []).append((span, requirement))
    result = []
    for entries in groups.values():
        pending = []
        for span, requirement in entries:
            covered = [value for value in held if _same_version(span, value)]
            ranges = [(span["start_line"], span["end_line"])]
            whole = requirement["select"]["kind"] == "note"
            may_split = requirement.get("handle") in manifest["whole_note_union_pages"]
            if whole and not may_split:
                if any(value["start_line"] <= span["start_line"] and value["end_line"] >= span["end_line"] for value in covered):
                    ranges = []
            else:
                for value in covered:
                    next_ranges = []
                    for start, end in ranges:
                        if value["end_line"] < start or value["start_line"] > end:
                            next_ranges.append((start, end))
                        else:
                            if start < value["start_line"]:
                                next_ranges.append((start, value["start_line"] - 1))
                            if value["end_line"] < end:
                                next_ranges.append((value["end_line"] + 1, end))
                    ranges = next_ranges
            pending += [(start, end, span, requirement) for start, end in ranges]
        # Union overlaps in source order, preserving the first source-group position.
        merged = []
        for start, end, span, requirement in sorted(pending, key=lambda item: (item[0], -item[1])):
            if merged and start <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], end)
                merged[-1][2]["evidence"] = list(dict.fromkeys(merged[-1][2]["evidence"] + span["evidence"]))
            else:
                merged.append([start, end, deepcopy(span), requirement])
        for start, end, span, requirement in merged:
            document = documents.get(_key(requirement))
            if isinstance(document, dict) and "nodes" in document:
                document = next((node for node in document["nodes"] if node.get("identity") == span["source"]), None)
            if document is not None:
                delivered = _span(requirement, document, start, end, selector=span["selector"])
                delivered["evidence"] = span["evidence"]
                for field in ("commit", "blob"):
                    if field in span:
                        delivered[field] = span[field]
                result.append(delivered)
            else:
                result.append(span)
    return result


def _resolve(rows, context, retained, manifest, unavailable):
    documents = _mapping(context.get("sources"))
    requirements = []
    for row in rows:
        requirement = deepcopy(row)
        if documents:
            try:
                requirement["spans"] = resolve_selector(row, documents.get(_key(row)))
                if any(span["revision_or_modified"] is None for span in requirement["spans"]):
                    unavailable.append({"source": _key(row), "reason": "The source revision or modified witness is unavailable."})
            except ForkPolicyError as exc:
                unavailable.append({"source": _key(row), "selector": row["select"], "reason": str(exc)})
        requirements.append(requirement)
    return requirements, _delivery(requirements, documents, retained, manifest)


def _material_facts(context):
    """Project only structured policy/job/current-owner facts, never prose."""
    facts = deepcopy(_mapping(context.get("facts")))
    policy = context.get("policy")
    if isinstance(policy, dict):
        facts.setdefault("tests_present", policy.get("tests") is not None)
        if isinstance(policy.get("tethers", []), list):
            facts.setdefault("tethers_present", bool(policy.get("tethers")))
    state = context.get("semantic_state")
    if isinstance(state, dict):
        facts.setdefault("allocator_present", state.get("allocator") is not None)
    job = context.get("original_job")
    if isinstance(job, dict):
        for key in ("command", "job_form", "scope_kind", "target_kind"):
            if key in job:
                facts.setdefault(key, job[key])
        if "helpers" in job:
            facts.setdefault("has_helpers", job["helpers"] is not None)
        if "prompt_for" in job:
            facts.setdefault("prompt_author_requested", job["prompt_for"] is not None)
    current = context.get("current")
    if isinstance(current, dict) and "outcome" in current:
        facts.setdefault("outcome", current["outcome"])
    if type(context.get("failed_preflight_check")) is int:
        facts.setdefault("outcome", "preflight_failed")
    facts.update({key: context[key] for key in PREDICATES if key in context})
    facts.setdefault("new_dispatch_kind", True)
    return facts


# @beacon[
#   id=conductor-loads@select_chunk,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Matches all ordered additive rules from structured policy job and outcome facts; null optional metadata remains a visible backstop while exact bindings and file witnesses survive source-version residency subtraction without choosing work.,
# ]
def select_chunk(context: dict, manifest: dict, retained: list[str]) -> dict:
    """Return ordered selectors, rule ids, logical requirements and source gaps.

    With ``sources`` supplied, also resolve exact spans and a deduplicated delivery.
    Without it this is a projection interface, not a claim that reads succeeded.
    """
    validate_manifest(manifest)
    unavailable = []
    try:
        hint = parse_on_return(context.get("on_return"), job=context.get("job", "main"))
    except ForkPolicyError as exc:
        hint = {}
        unavailable.append({"source": "on_return", "reason": str(exc)})
    act = context.get("act", hint.get("act", "unknown"))
    act = act if act in ACTS else "unknown"
    acts, wake, seats = [act], context.get("wake"), _roles(context)
    matched, refs = [], []
    facts = _material_facts(context)
    for rule in manifest["rules"]:
        if not _typed_member(wake, rule["wake"]) or not any(_typed_member(value, rule["acts"]) for value in acts):
            continue
        if rule["seats"] != ["*"] and not any(_typed_member(value, rule["seats"]) for value in seats):
            continue
        conditions = rule.get("when", {})
        if all(_typed_member(facts.get(key), values) for key, values in conditions.items()):
            matched.append(rule["id"])
            refs += rule["add"]
        elif any(key not in facts for key in conditions) and all(
                key not in facts or _typed_member(facts[key], values) for key, values in conditions.items()):
            unavailable.append({"rule": rule["id"], "reason": "An optional reading condition is unavailable.",
                                "fields": [key for key in conditions if key not in facts]})
    rows, gaps = _expand(refs, context, manifest)
    unavailable += gaps
    requirements, delivery = _resolve(rows, context, retained, manifest, unavailable)
    return {"selectors": rows, "matched_rules": matched, "unavailable": unavailable,
            "requirements": requirements, "delivery": delivery, "missing_specialization": act == "unknown",
            "focused_backstop": deepcopy(manifest["focused_backstop"]),
            "resolution": "supplied_sources" if context.get("sources") else "selectors_only"}


# @beacon[
#   id=conductor-loads@profile_selectors,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Projects exact startup profiles from recorded fixtures and INIT's existing model rule with required clause-guidance pairs in policy order; the standing bar remains separate from an audit's act-time pinned bar and the later resident-set addition.,
# ]
def profile_selectors(context: dict, manifest: dict) -> dict:
    validate_manifest(manifest)
    profile = "running_relay" if context.get("live_relay") is True or context.get("unresolved_stopped_series") is True else "non_relay"
    standing_context = {key: value for key, value in context.items() if key != "pinned_effective_bar"}
    rows, unavailable = _expand(manifest["profiles"][profile], standing_context, manifest)
    return {"profile": profile, "selectors": rows, "unavailable": unavailable,
            "generated_card": True, "peeks": deepcopy(manifest["profile_peeks"])}


# @beacon[
#   id=conductor-loads@resident_set,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Projects the PMDZD7 resident-set addition beside unchanged profiles; fixed pages remain separate from instance bodies and only matching current whole-copy witnesses omit packet carriage while absent metadata stays unavailable.,
# ]
def resident_set(context: dict, manifest: dict) -> dict:
    rule = manifest["resident_sets"]["decision_pmdzd7"]
    rows, unavailable = _expand(rule["fixed_pages"].get(context.get("return_family"), []), context, manifest)
    instances, packet_required = [], []
    established = _mapping(context.get("resident_instances"))
    for kind in rule["instance_bodies"]:
        witnesses = _witnesses(_items(established.get(kind)))
        current = _mapping(context.get("instance_sources")).get(kind)
        spans = []
        if current is not None:
            try:
                ref = {**_reference(current), "select": {"kind": "note"}}
                spans = resolve_selector(ref, _mapping(context.get("sources")).get(_key(ref)))
            except ForkPolicyError as exc:
                unavailable.append({"source": kind, "reason": str(exc)})
        if spans and all(any(_same_version(span, witness) and witness["start_line"] <= span["start_line"]
                             and witness["end_line"] >= span["end_line"] for witness in witnesses) for span in spans):
            instances.append({"kind": kind, "witnesses": witnesses})
        else:
            packet_required.append(kind)
    return {"name": "decision_pmdzd7", "selectors": rows, "instances": instances,
            "packet_required": packet_required, "unavailable": unavailable, "evidence": rule["evidence"]}


def _card_entry(kind, key, fields, source, document, selector, start, end):
    span = _span({"handle": source, "select": selector}, document, start, end)
    return {"kind": kind, "key": key, "fields": fields,
            **{name: span[name] for name in ("source", "selector", "source_digest", "revision_or_modified",
                                           "start_line", "end_line")},
            "field_selectors": {name: {**selector, "field": name} for name in fields}}


def _condition_alias(identity):
    # A row's printed name, not a generated interpretation of its condition.
    name = AP.split(identity)[0].strip(" `—·")
    name = re.sub(r"^[^A-Za-z0-9]+", "", name)
    return name.split(",")[0].strip(" —")


# @beacon[
#   id=conductor-loads@summary_card,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Projects current canonical role clause INDEX rules and mechanical headings with exact field witnesses and referenced REQUIRED conditions; preserves source gaps and fences while manual bodies and unrelated optional human clauses remain unloaded.,
# ]
def summary_card(sources: dict, manifest: dict) -> dict:
    """Project current tables, never a second authored summary of their doctrine."""
    validate_manifest(manifest)
    card, entries, unavailable = manifest["card"], [], []

    def rows(source, header, kind, fields=None, keys=None):
        document = sources.get(source)
        if not isinstance(document, dict) or not isinstance(document.get("text"), str) or document.get("complete", True) is not True:
            unavailable.append({"source": source, "reason": "The canonical projection source is unavailable."})
            return []
        try:
            table = _table(document["text"], header)
        except ForkPolicyError as exc:
            unavailable.append({"source": source, "reason": str(exc)})
            return []
        result = []
        for row in table["rows"]:
            key = _row_key(row, header)
            if keys is not None and key not in keys:
                continue
            original = dict(zip(header, row["cells"]))
            projected = {}
            for field in fields or header:
                actual = field if field in original else card["field_equivalences"].get(field, field)
                if actual in original:
                    projected[field] = original[actual]
            selector = {"kind": "table_rows", "header": header, "keys": [key]}
            entry = _card_entry(kind, key, projected, source, document, selector, row["line"], row["line"])
            result.append(entry)
        entries.extend(result)
        return result

    def rules(source):
        document = sources.get(source)
        if not isinstance(document, dict) or not isinstance(document.get("text"), str) or document.get("complete", True) is not True:
            return
        for span in resolve_selector({"handle": source, "select": {"kind": "non_table"}}, document):
            if span["text"].strip():
                entries.append(_card_entry("rules", f"{source}:{span['start_line']}", {"text": span["text"]},
                                           source, document, {"kind": "non_table"}, span["start_line"], span["end_line"]))

    rows(card["role_source"], card["role_header"], "role", card["role_fields"])
    rules(card["role_source"])
    # Follow only the canonical parent's Subshelves table, never an outline crawl.
    shelf_order = [card["clause_sources"][0]]
    parent = sources.get(shelf_order[0], {})
    if isinstance(parent, dict) and isinstance(parent.get("text"), str):
        parent_rows = rows(shelf_order[0], card["subshelves_header"], "subshelf")
        for entry in parent_rows:
            identity = entry["fields"]["Subshelf"]
            match = re.search(r"`([0-9a-f]{8}(?:-[0-9a-f-]+)?)`", identity)
            if match:
                shelf_order.append(match[1])
            else:
                match = AP.search(identity.split(": ", 1)[0])
                if match:
                    shelf_order.append(match.group())
    # The version 1 named shelves stay present even when an incomplete supplied
    # parent record cannot establish their canonical rows; the gap stays visible.
    shelf_order += [source for source in card["clause_sources"] if source not in shelf_order]
    clauses = []
    for source in dict.fromkeys(shelf_order):
        header = card["facet_header"] if source == "8e0847bf" else card["clause_header"]
        clauses += rows(source, header, "clause", card["clause_fields"])
        rules(source)
        if source == "2570856e":
            rows(source, card["seats_header"], "seat_option")
    named_human = _items(sources.get("named_human_clauses"))
    if named_human:
        clauses += rows(card["human_source"], card["human_header"], "clause", card["clause_fields"], named_human)
        rules(card["human_source"])
    for outside in sources.get("named_outside_clauses", []):
        entries.append({"kind": "outside_clause", "key": outside["handle"], "source": outside["handle"],
                        "fields": {key: outside[key] for key in ("title", "handle", "condition")},
                        "selector": {"kind": "note"}, "source_digest": outside.get("source_digest"),
                        "revision_or_modified": outside.get("revision_or_modified"), "start_line": None, "end_line": None})
    aliases = {}
    for entry in clauses:
        aliases.setdefault(_condition_alias(entry["fields"]["Worker clause"]), []).append(entry)
    for entry in clauses:
        condition = entry["fields"].get("When it applies", "")
        match = re.search(r"\bas ([^,.;:]+)", condition)
        entry["condition_references"] = []
        if match:
            matches = aliases.get(match[1].strip(), [])
            local = [other for other in matches if other["source"] == entry["source"]]
            matches = local if local else matches
            if len(matches) == 1:
                other = matches[0]
                entry["condition_references"].append({"key": other["key"], "source": other["source"],
                    "selector": other["selector"], "condition": other["fields"].get("When it applies", ""),
                    "source_digest": other["source_digest"], "revision_or_modified": other["revision_or_modified"]})
            else:
                unavailable.append({"source": entry["source"], "key": entry["key"],
                                    "reason": "The named condition-reference row is missing or ambiguous."})
    rows(card["index_source"], card["index_header"], "recipe")
    rules(card["index_source"])
    mechanical = list(dict.fromkeys(row["handle"] for row in manifest["sources"] if "handle" in row and
                                   any(row["id"] in refs for name, refs in manifest["groups"].items()
                                       if name not in ("core", "program_fixtures"))))
    for source in mechanical:
        document = sources.get(source)
        if not isinstance(document, dict):
            unavailable.append({"source": source, "reason": "The mechanical heading inventory is unavailable."})
            continue
        headings = document.get("headings")
        if headings is None and isinstance(document.get("text"), str):
            headings = heading_inventory(document["text"])
        for heading in headings or []:
            digest = document.get("source_digest")
            if isinstance(document.get("text"), str):
                digest = hashlib.sha256(document["text"].encode("utf-8")).hexdigest()
            entries.append({"kind": "heading", "key": heading["heading"], "fields": {"heading": heading["heading"]},
                            "source": document.get("identity") or source,
                            "selector": {"kind": "section", "heading": heading["heading"]},
                            "source_digest": digest, "revision_or_modified": document.get("revision_or_modified"),
                            "start_line": heading["start_line"], "end_line": heading["end_line"]})
    inventory, seen = [], set()
    for entry in entries:
        key = (entry["source"], entry["source_digest"], entry["revision_or_modified"])
        if key not in seen:
            inventory.append({field: entry[field] for field in ("source", "source_digest", "revision_or_modified")})
            seen.add(key)
    text = "\n\n".join(f"### {entry['kind']} · {entry['key']}\n" + "\n".join(
        f"{key}: {value}" for key, value in entry["fields"].items()) for entry in entries)
    return {"text": text, "entries": entries, "sources": inventory, "unavailable": unavailable,
            "source_digest": hashlib.sha256(json.dumps(entries, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()}
