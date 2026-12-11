"""Pure source selection and card projection for the U3 version 1 manifest.

Inputs are already read source records and recorded pointers, not a Workflowy
connection. P4 adds the material it assembles from them: ``startup_material``
(contract [ap:1AJIEE] §6.7's fresh-base profile, generated card, INIT substitution
and the base inventory of exact witnesses) and ``packet_material`` (a fork's
standing-source deltas, the whole-current-baton rule and §6.8's act chunk against
that inventory), plus the read-only live adapter (``program_pointers`` and
``read_documents``) the fork lane and ``oc.sh conductor_loads`` use. No function
here starts work, writes a store, or decides the next job; the named resident-set
addition (``resident_set``) is never called by startup, packet or warmth.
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


# ---------------------------------------------------------------- P4: the fresh base's startup and a fork's packet

CARD = "generated_card"


def _witness_line(span) -> str:
    """One delivered span's exact witness line (source, selector, lines, digest, revision), without its newline."""
    selector = span.get("selector") or {}
    boundary = selector.get("heading") or ",".join(selector.get("keys") or selector.get("symbols") or []) or ""
    return (f"### {span['source']} · {selector.get('kind', 'note')}{' · ' + boundary if boundary else ''} · "
            f"lines {span['start_line']}–{span['end_line']} · sha256 {span['source_digest']} · "
            f"revision {span['revision_or_modified']}")


def _render(spans) -> str:
    """Delivered spans as text, each under its exact witness line (source, selector, lines, digest, revision)."""
    return "\n".join(f"{_witness_line(span)}\n{span.get('text', '')}" for span in spans)


def _lines(text: str, owner=None) -> list[tuple]:
    return [(line, owner) for line in text.splitlines(keepends=True)]


def _card_witness(card) -> str:
    lines = card["text"].count("\n") + 1 if card["text"] else 0
    return json.dumps({"source": CARD, "source_digest": card["source_digest"], "revision_or_modified":
                       card["source_digest"], "start_line": 1, "end_line": lines},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _entry_key(source, selector) -> str:
    return json.dumps([source, selector], sort_keys=True, ensure_ascii=False)


# @beacon[
#   id=conductor-loads@startup_material,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=An adopted fresh minimal base's startup (contract 1AJIEE §6.7): the selected non_relay or running_relay profile resolved from recorded pointers to ordered deduplicated whole bodies and exact sections, the full baton, the whole-note decision set and the generated card, under INIT's substitution with its two titles-only peeks; returns the text, its line segments (each source line owned by its exact version, so startup_parts can cut it into parts that each arrive whole) and the base inventory of exact witnesses. Never the resident-set addition; gaps stay named, the two decision inputs the adapter does not read (the accepted-frontier chronology, memory-cited DECISIONs) included.,
# ]
def startup_material(context: dict, manifest: dict) -> dict:
    """§6.7's profile as delivered material plus the inventory a base that holds it can prove.

    ``context`` carries the recorded pointers ``profile_selectors`` reads and ``sources`` (documents by handle,
    including the card's canonical tables and heading sources). ``inventory`` lists each standing entry's exact
    witness by source and selector, the baton's and the card's; nothing here decides what the base read.
    ``segments`` is the text line by line, each source line owned by ``((source, digest, revision), line)``: what
    ``startup_parts`` cuts into parts and ``printed_inventory`` reads back."""
    selection = profile_selectors(context, manifest)
    unavailable = list(selection["unavailable"])
    rows = selection["selectors"]
    requirements, delivery = _resolve(rows, context, [], manifest, unavailable)
    card = summary_card(_mapping(context.get("sources")), manifest)
    unavailable += [{**gap, "card": True} for gap in card["unavailable"]]
    inputs = context.get("decision_inputs")
    for key, what in (("unabsorbed", "the accepted-frontier chronology (the DECISION roots not yet absorbed by an "
                                     "accepted PREFIX or FINAL)"),
                      ("live_sources", "the DECISIONs cited as sources by live memory (threads, rules, owed items, "
                                       "last_human_ruling, next_step, handoff)")):
        if isinstance(inputs, dict) and key not in inputs:
            unavailable.append({"source": "decisions", "reason": f"{what} was not read by this command; read those "
                                                                 "DECISIONs whole as INIT's loading batches say."})
    state_handles = {_key(_reference(value)) for value in _items(context.get("state_source"))
                     if isinstance(value, (str, dict))}
    entries, baton = [], None
    for requirement in requirements:
        for span in requirement.get("spans", []):
            entry = {"source": span["source"], "handle": _key(requirement), "selector": requirement["select"],
                     "witness": span["witness"], "source_digest": span["source_digest"],
                     "revision_or_modified": span["revision_or_modified"],
                     "start_line": span["start_line"], "end_line": span["end_line"]}
            if requirement.get("id") == "state" and _key(requirement) in state_handles:
                baton = entry
            entries.append(entry)
    card_witness = _card_witness(card)
    header = [f"# Fresh minimal base · profile {selection['profile']} · contract [ap:1AJIEE] §6.7",
              manifest["profile_selection"]["fresh_startup"],
              "Act bodies come only from §6.8's chunk (`oc.sh conductor_loads chunk`), including an act due during "
              "startup; the card supplies the row inventory and does not waive a required body's applicable read.",
              "INIT's titles-only peeks, unchanged: " + "; ".join(
                  f"{peek['handle']} (recursive, child Dock descent stopped)" for peek in selection["peeks"]), ""]
    # the text, line by line: "\n".join(header) + _render(delivery) + the card + the named gaps, each source line owned
    segments = _lines("\n".join(header))
    for number, span in enumerate(delivery):
        segments += ([("\n", None)] if number else []) + [(_witness_line(span) + "\n", None)]
        version = (span["source"], span["source_digest"], span["revision_or_modified"])
        segments += [(line, (version, span["start_line"] + offset))
                     for offset, line in enumerate(span.get("text", "").splitlines(keepends=True))]
    segments += _lines("\n\n## Generated mechanical card\n")
    card_version = (CARD, card["source_digest"], card["source_digest"])
    segments += [(line, (card_version, offset + 1)) for offset, line in enumerate(card["text"].splitlines(keepends=True))]
    segments.append(("\n", None))
    if unavailable:
        segments += _lines("\n## Not obtained (named gaps; read these before relying on them)\n" + "\n".join(
            f"- {gap.get('source', gap.get('rule'))}: {gap.get('reason')}" for gap in unavailable) + "\n")
    text = "".join(piece for piece, _ in segments)
    witnesses = [entry["witness"] for entry in entries] + [card_witness]
    return {"profile": selection["profile"], "text": text, "segments": segments, "delivery": delivery,
            "requirements": requirements,
            "peeks": selection["peeks"], "card": {"source_digest": card["source_digest"], "witness": card_witness,
                                                  "text": card["text"], "sources": card["sources"]},
            "inventory": {"profile": selection["profile"], "entries": entries, "baton": baton,
                          "card": {"source_digest": card["source_digest"], "witness": card_witness},
                          "witnesses": witnesses},
            "decisions": [row.get("handle") for row in rows if row.get("id") == "decisions"],
            "unavailable": unavailable, "resolution": "supplied_sources" if context.get("sources") else "selectors_only"}


PART_UNITS = 30_000
"""Claude Code shows a Bash result inline up to 30,000 characters (counted here in UTF-16 units, as it counts them)."""
PART_BYTES = 51_200
"""The OpenCode tool-output guard stubs a result over 51,200 bytes ([ap:8U33GB])."""
PART_RESERVE = 2_000
"""Room in every part, under both limits, for its own header line, its next-part line and the record line."""


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _pieces(text: str, units: int, octets: int) -> list[str]:
    """``text`` whole when it fits a part's body, else cut in order into pieces that each fit (a line longer than a
    part is the only thing ever cut inside a line; nothing is dropped)."""
    if _units(text) <= units and len(text.encode("utf-8")) <= octets:
        return [text]
    out, start, used_u, used_b = [], 0, 0, 0
    for index, char in enumerate(text):
        cu, cb = _units(char), len(char.encode("utf-8"))
        if index > start and (used_u + cu > units or used_b + cb > octets):
            out.append(text[start:index])
            start, used_u, used_b = index, 0, 0
        used_u, used_b = used_u + cu, used_b + cb
    out.append(text[start:])
    return out


# @beacon[
#   id=conductor-loads@startup_parts,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=U3F-W2 (WorkOrder LPP1YU, contract 1AJIEE §6.7): cuts a fresh base's startup material, in order and whole, into parts that each arrive whole in one tool result its runtime shows inline (Claude Code's 30,000 characters and the OpenCode guard's 51,200 bytes, less room for each part's own lines), at line boundaries; only a line longer than a part is cut inside itself. A delivery shape, not a limit: the total is never capped, the parts concatenate to the exact text, and each records which source lines it carries so printed_inventory names only spans printed whole.,
# ]
def startup_parts(material: dict, *, units: int = PART_UNITS, octets: int = PART_BYTES) -> dict:
    """``startup_material``'s text as ordered parts → ``{material_sha256, count, parts: [{number, header, body}]}``
    (plus the private ``_coverage``: each owned source line → the parts that carry it). The bodies concatenate to the
    material's exact text; each part's header names its place, the material's digest and the span it continues."""
    body_u, body_b = units - PART_RESERVE, octets - PART_RESERVE
    cut: list[list[tuple]] = [[]]
    used_u = used_b = 0
    for text, owner in material["segments"]:
        for piece in _pieces(text, body_u, body_b):
            pu, pb = _units(piece), len(piece.encode("utf-8"))
            if cut[-1] and (used_u + pu > body_u or used_b + pb > body_b):
                cut.append([])
                used_u = used_b = 0
            cut[-1].append((piece, owner))
            used_u, used_b = used_u + pu, used_b + pb
    digest = hashlib.sha256(material["text"].encode("utf-8")).hexdigest()
    coverage: dict = {}
    parts = []
    for number, pieces in enumerate(cut, 1):
        for _, owner in pieces:
            if owner is not None:
                coverage.setdefault(owner, set()).add(number)
        header = f"## Startup material · part {number} of {len(cut)} · material sha256 {digest[:16]}"
        first = pieces[0][1] if pieces else None
        before = cut[number - 2][-1][1] if number > 1 and cut[number - 2] else None
        if first is not None and before is not None and first[0] == before[0]:
            where = "within" if first == before else "at"
            name = "the generated card" if first[0][0] == CARD else first[0][0]
            header += f" · continues {name} {where} its line {first[1]}"
        parts.append({"number": number, "header": header, "body": "".join(piece for piece, _ in pieces)})
    return {"material_sha256": digest, "count": len(cut), "parts": parts, "_coverage": coverage}


# @beacon[
#   id=conductor-loads@printed_inventory,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=U3F-W2: the startup inventory a base holds after the given parts of startup_parts were printed into it: only standing spans every line of which a printed part carried, the baton only when its span is among them, the card only when all its lines were printed, with the parts named (material digest, count, printed). What summary --record records, so a fork's packet subtracts only what reached its base.,
# ]
def printed_inventory(material: dict, layout: dict, printed) -> dict:
    """``material``'s inventory narrowed to what the printed parts carried whole (see ``startup_parts``)."""
    printed = {int(p) for p in printed if 1 <= int(p) <= layout["count"]}
    coverage = layout["_coverage"]
    inventory = material["inventory"]

    def whole(version, start, end) -> bool:
        return all(coverage.get((version, line), {0}) <= printed for line in range(start, end + 1))
    entries = [deepcopy(e) for e in inventory["entries"]
               if whole((e["source"], e["source_digest"], e["revision_or_modified"]), e["start_line"], e["end_line"])]
    card_version = (CARD, inventory["card"]["source_digest"], inventory["card"]["source_digest"])
    card_lines = [parts for (version, _), parts in coverage.items() if version == card_version]
    card = bool(card_lines) and all(parts <= printed for parts in card_lines)
    baton = inventory.get("baton")
    held = {"profile": inventory["profile"], "entries": entries,
            "baton": deepcopy(baton) if baton and any(e["witness"] == baton["witness"] for e in entries) else None,
            "witnesses": [e["witness"] for e in entries] + ([inventory["card"]["witness"]] if card else []),
            "parts": {"material_sha256": layout["material_sha256"], "of": layout["count"], "printed": sorted(printed)}}
    if card:
        held["card"] = deepcopy(inventory["card"])
    return held


def chunk_text(chunk: dict, manifest: dict, retained: list[str]) -> str:
    """One act chunk as text — the fork packet's §6.8 section and the lane-2 command's output alike: matched rules,
    the missing-specialization fact, the retained-span inventory a union page discharges with, what is resident,
    the delivered bodies, named gaps and the focused backstop."""
    held = _witnesses(retained)
    lines = [f"Matched rules: {', '.join(chunk['matched_rules']) or 'none'}."]
    if chunk["missing_specialization"]:
        lines.append("Missing specialization: the act is unknown; the generic page form, decision mechanics, "
                     "inherited core and card, and the typed wake and seat dependencies apply.")
    for requirement in chunk["requirements"]:
        if requirement.get("handle") not in manifest["whole_note_union_pages"] or requirement["select"]["kind"] != "note":
            continue
        spans = [w for w in held if any(_same_version(w, s) for s in requirement.get("spans", []))]
        if spans:
            lines.append(f"{requirement['handle']}: the whole-page read is the exact current-version union of your "
                         "retained spans " + ", ".join(f"lines {w['start_line']}–{w['end_line']}" for w in spans)
                         + " and the remaining body below.")
    resident = [r for r in chunk["requirements"] if r.get("spans") and not any(
        d["source"] == s["source"] for s in r["spans"] for d in chunk["delivery"])]
    if resident:
        lines.append("Resident at the identical version (identified, not re-sent): " + ", ".join(
            f"{_key(r)}{' · ' + r['select']['heading'] if r['select'].get('heading') else ''}" for r in resident) + ".")
    lines.append(_render(chunk["delivery"]) if chunk["delivery"] else "(no act body beyond what you hold)")
    if chunk["unavailable"]:
        lines.append("Not obtained (named gaps):\n" + "\n".join(
            f"- {gap.get('source', gap.get('rule'))}: {gap.get('reason')}" for gap in chunk["unavailable"]))
    lines.append("Focused backstop: " + " ".join(chunk["focused_backstop"]))
    return "\n".join(lines)


def _standing_deltas(held: dict | None, current: dict) -> dict:
    """Compare the base's recorded standing entries with the current profile's, by source and selector boundary."""
    now = {_entry_key(e["source"], e["selector"]): e for e in current["entries"]}
    if not isinstance(held, dict) or not isinstance(held.get("entries"), list):
        return {"known": False, "unchanged": [], "changed": [], "new": [], "withdrawn": []}
    before = {_entry_key(e.get("source"), e.get("selector")): e for e in held["entries"] if isinstance(e, dict)}
    out = {"known": True, "unchanged": [], "changed": [], "new": [], "withdrawn": []}
    for key, entry in now.items():
        prior = before.get(key)
        if prior is None:
            out["new"].append({"current": entry, "prior": None})
        elif prior.get("witness") == entry["witness"]:
            out["unchanged"].append(entry)
        else:
            out["changed"].append({"current": entry, "prior": prior})
    out["withdrawn"] = [entry for key, entry in before.items() if key not in now]
    return out


# @beacon[
#   id=conductor-loads@packet_material,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=A fork packet's material against its base's recorded inventory (contract 1AJIEE §§6.4 items 3/4/6, 6.7, 6.8): the baton identified by its inherited whole-copy witness or sent whole with prior and current witnesses; unchanged standing bodies and card absent, each changed, new or withdrawn standing source an identified complete replacement; then §6.8's one act chunk with resident and in-packet spans subtracted. An unrecorded inventory presumes nothing resident and re-sends no standing body.,
# ]
def packet_material(context: dict, manifest: dict, *, base_inventory: dict | None) -> dict:
    """The packet's baton, standing-source and act-chunk sections, with their witnesses and gaps.

    ``base_inventory`` is what the base is recorded to hold (``startup_material``'s inventory, carried from its
    startup or its last real wake); a fork's reads never update it. None is an unrecorded inventory: the baton
    travels whole, standing sources travel as references with their current witnesses, and the chunk subtracts
    nothing."""
    current = startup_material(context, manifest)
    held = base_inventory if isinstance(base_inventory, dict) and base_inventory.get("entries") is not None else None
    deltas = _standing_deltas(held, current["inventory"])
    documents = _mapping(context.get("sources"))
    baton_now = current["inventory"]["baton"]
    baton_before = (held or {}).get("baton") if held else None
    sections, sent_witnesses = [], []

    def body_of(entry):
        document = documents.get(entry["handle"])
        if isinstance(document, dict) and "nodes" in document:
            document = next((n for n in document["nodes"] if n.get("identity") == entry["source"]), None)
        if not isinstance(document, dict) or not isinstance(document.get("text"), str):
            return None
        return _span({"handle": entry["handle"], "select": entry["selector"]}, document,
                     entry["start_line"], entry["end_line"])

    # §6.4 item 3: the whole current baton, identified when unchanged, otherwise one complete replacement
    baton = {"current": baton_now, "prior": baton_before}
    if baton_now is None:
        baton["state"] = "unavailable"
        text = "(the current baton could not be read: a named gap; fetch it before writing)"
    elif baton_before is not None and baton_before.get("witness") == baton_now["witness"]:
        baton["state"] = "inherited"
        text = (f"Unchanged since your inherited whole copy ({baton_now['source']} · sha256 "
                f"{baton_now['source_digest']} · revision {baton_now['revision_or_modified']}); not re-sent.")
    else:
        baton["state"] = "replaced"
        span = body_of(baton_now)
        prior = (f"sha256 {baton_before['source_digest']} · revision {baton_before['revision_or_modified']}"
                 if baton_before else "no inherited copy is recorded")
        text = (f"One complete current replacement. Inherited: {prior}. Current: sha256 "
                f"{baton_now['source_digest']} · revision {baton_now['revision_or_modified']}.\n"
                + (_render([span]) if span else "(its body could not be read: a named gap)"))
        if span:
            sent_witnesses.append(span["witness"])
    sections.append(("The current baton (whole)", text))

    # §6.7 residency: unchanged standing bodies stay inherited; changes travel as identified complete replacements
    lines = []
    standing = [e for e in deltas["changed"] + deltas["new"] if e["current"] is not baton_now
                and e["current"].get("witness") != (baton_now or {}).get("witness")]
    if not deltas["known"]:
        lines.append("This base's standing inventory is not recorded: nothing is presumed resident and no standing "
                     "body is re-sent. Current standing witnesses (references; read any whose inherited copy differs):")
        lines += [f"- {e['handle']} · {e['selector'].get('kind')}{' · ' + e['selector']['heading'] if e['selector'].get('heading') else ''}"
                  f" · sha256 {e['source_digest']} · revision {e['revision_or_modified']}"
                  for e in current["inventory"]["entries"] if e is not baton_now]
    else:
        lines.append(f"Inherited unchanged: {len([e for e in deltas['unchanged'] if e is not baton_now])} standing "
                     "source spans at their recorded versions (not re-sent).")
        for item in standing:
            entry, prior = item["current"], item["prior"]
            span = body_of(entry)
            kind = "changed" if prior else "new"
            head = (f"{kind}: {entry['handle']} · prior "
                    + (f"sha256 {prior['source_digest']} · revision {prior['revision_or_modified']}"
                       if prior else "none (a new standing source)")
                    + f" · current sha256 {entry['source_digest']} · revision {entry['revision_or_modified']}")
            lines.append(head + "\n" + (_render([span]) if span else "(its body could not be read: a named gap)"))
            if span:
                sent_witnesses.append(span["witness"])
        lines += [f"withdrawn: {e.get('handle')} · {(e.get('selector') or {}).get('kind')} (no longer a standing "
                  "source; its inherited copy is history)" for e in deltas["withdrawn"]
                  if not baton_before or e.get("witness") != baton_before.get("witness")]
    card_before = ((held or {}).get("card") or {}).get("source_digest") if held else None
    card_now = current["card"]
    if held and card_before == card_now["source_digest"]:
        lines.append(f"The generated card is inherited unchanged (sha256 {card_now['source_digest']}).")
        card_state = "inherited"
    elif held:
        prior = f"prior sha256 {card_before}" if card_before else "prior none (your base's recorded inventory holds no card)"
        lines.append(f"{'changed' if card_before else 'new'}: the generated card · {prior} · current sha256 "
                     f"{card_now['source_digest']} (a standing-source delta, whole)\n{card_now['text']}")
        card_state = "replaced"
    else:
        lines.append(f"The generated card's current sha256 is {card_now['source_digest']} (not presumed "
                     "inherited; `oc.sh conductor_loads summary` prints it).")
        card_state = "unrecorded"
    sections.append(("Standing sources since your base's recorded inventory", "\n".join(lines)))

    # §6.8: the one act chunk, against the base's resident witnesses and this packet's own replacements
    retained = list((held or {}).get("witnesses") or []) + sent_witnesses
    chunk = select_chunk(context, manifest, retained)
    sections.append(("The act's mechanical material (§6.8)", chunk_text(chunk, manifest, retained)))
    text = "\n\n".join(f"## {title}\n{body}" for title, body in sections) + "\n"
    witness = {"base_inventory": "recorded" if held else "unrecorded", "baton": baton["state"],
               "card": card_state, "standing": {key: [e["current"]["witness"] if "current" in e else e["witness"]
                                                      for e in deltas[key]] for key in ("changed", "new")},
               "withdrawn": [e.get("witness") for e in deltas["withdrawn"]],
               "chunk": [s["witness"] for s in chunk["delivery"]], "matched_rules": chunk["matched_rules"]}
    return {"text": text, "sections": dict(sections), "baton": baton, "standing": deltas, "card": card_state,
            "chunk": chunk, "witness": witness, "unavailable": current["unavailable"] + chunk["unavailable"]}


# ---------------------------------------------------------------- the read-only live adapter (Workflowy; no writes)

_MODIFIED = re.compile(r"\bmodified (\d+)\b")


def point_document(text: str, handle: str) -> dict | None:
    """One ``anchor point.read`` (whole note, no line numbers) as a source record: the note body after its header,
    with the header's ``modified`` time as the revision witness (None when the header does not name one)."""
    raw = str(text or "")
    if raw.lstrip().startswith("{"):
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and (data.get("success") is False or data.get("error")):
                return None
        except ValueError:
            pass
    lines = raw.split("\n")
    end = next((i for i, line in enumerate(lines) if not line.strip()), len(lines))
    found = _MODIFIED.search("\n".join(lines[1:end]))
    return {"identity": handle, "text": "\n".join(lines[end + 1:]),
            "revision_or_modified": int(found[1]) if found else None}


async def read_documents(handles, wf) -> dict:
    """Read each handle's whole live note once (``point.read``); an unreadable source is simply absent (a gap)."""
    out = {}
    for handle in dict.fromkeys(h for h in handles if isinstance(h, str) and h):
        try:
            text = await wf.call("anchor", "point.read", {"node_handle": handle, "max_lines": 0,
                                                          "with_line_numbers": False})
        except Exception:  # noqa: BLE001 — absent: the selection names the gap
            continue
        document = point_document(text, handle)
        if document is not None:
            out[handle] = document
    return out


def material_handles(context: dict, manifest: dict) -> list[str]:
    """Every handle a startup or packet selection may read: the profile, the act chunk and the card's sources."""
    found = [_key(r) for r in profile_selectors(context, manifest)["selectors"]]
    found += [_key(r) for r in select_chunk({k: v for k, v in context.items() if k != "sources"}, manifest,
                                            [])["selectors"]]
    card = manifest["card"]
    found += [card["role_source"], *card["clause_sources"], card["index_source"]]
    if _items(context.get("named_clauses")):
        found.append(card["human_source"])
    found += [row["handle"] for row in manifest["sources"] if "handle" in row and any(
        row["id"] in refs for name, refs in manifest["groups"].items() if name not in ("core", "program_fixtures"))]
    return [h for h in dict.fromkeys(found) if isinstance(h, str) and not h.startswith("scripts/")]


def read_files(context: dict, manifest: dict, root: str | Path) -> dict:
    """The act chunk's repository file sources (``python_symbols``), read at the checkout's consumed commit."""
    import subprocess
    rows = select_chunk({k: v for k, v in context.items() if k != "sources"}, manifest, [])["selectors"]
    files = [row["file"] for row in rows if "file" in row]
    if not files:
        return {}
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True, text=True,
                                timeout=20).stdout.strip() or None
    except Exception:  # noqa: BLE001 — no commit: the selector names its gap
        commit = None
    out = {}
    for name in dict.fromkeys(files):
        try:
            text = (Path(root) / name).read_text(encoding="utf-8")
        except OSError:
            continue
        out[name] = {"identity": name, "text": text, "revision_or_modified": commit, "commit": commit}
    return out


def _tenure_session_ids(row: dict) -> tuple[str, ...]:
    """Every session id one registry/tenure row binds, whichever backend wrote it (``ses_``, ``cc-``, ``agy-``)."""
    exec_id = (row.get("execution") or {}).get("id") if isinstance(row.get("execution"), dict) else None
    return tuple(
        value for value in (
            row.get("session"), row.get("opencode_session_id"),
            row.get("claude_session_id"), row.get("antigravity_session_id"), exec_id,
        )
        if isinstance(value, str) and value
    )


def _tenure_priority(row: dict) -> tuple[int, int, str]:
    """Sort key for "this program's current tenure": open first, then the highest ``(number, sub_ordinal)``."""
    state = str(row.get("tenure_state") or row.get("state") or "").strip().lower()
    is_open = 1 if state == "open" else 0
    try:
        number = int(row["number"]) if row.get("number") is not None else -1
    except (TypeError, ValueError):
        number = -1
    return (is_open, number, str(row.get("sub_ordinal") or ""))


async def program_pointers(program: str, wf, *, base: str | None = None) -> dict:
    """The recorded pointers ``startup_material`` reads, through U1's own O(1) light context: root, policy (its
    StageConfiguration note or the root's policy), the live state handle, the current Conductor row's Briefs and
    the decisions the state names. Zero history-Dock children are read. The accepted-frontier chronology and
    Brief-named purpose are not crawled here: they stay named gaps unless the policy records them."""
    from conductor_bookkeeping import BookkeepingRuntime, _light_context
    runtime = BookkeepingRuntime(wf)
    runtime.engine_authority = True   # the O(1) SQLite read; the retired inventory seam cannot serve production
    found = await _light_context(program, runtime)
    state = found.get("state") or {}
    value = state.get("value") if isinstance(state.get("value"), dict) else {}
    policy = found.get("policy") if isinstance(found.get("policy"), dict) else {}
    rows = [r for r in found.get("registry") or [] if isinstance(r, dict)]
    matched = [r for r in rows if base and base in _tenure_session_ids(r)]
    row = max(matched, key=_tenure_priority) if matched else (max(rows, key=_tenure_priority) if rows else {})
    decisions = {"last_decision": [h for h in _items(value.get("last_decision")) if isinstance(h, str)],
                 "policy": [h for h in _items(policy.get("decision") or policy.get("accepted_by")) if isinstance(h, str)]}
    return {"program": program, "program_root": program,
            "policy_source": value.get("stage_configuration") or program,
            "state_source": state.get("handle") or program, "policy": policy, "semantic_state": value,
            "registry_row": {"briefs": [b for b in _items(row.get("briefs")) if isinstance(b, str)]},
            "purpose_sources": [h for h in _items(policy.get("purpose") or policy.get("skyview")) if isinstance(h, str)],
            "decision_inputs": decisions}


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
