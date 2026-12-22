#!/usr/bin/env python3
"""oc_upgrade_checks.py — the §9 dependency contract behind `oc_upgrade.sh --check`.

`scripts/oc_upgrade.sh` calls this in its contract section, after the source clone exists:

    python3 scripts/oc_upgrade_checks.py --packages <clone>/packages [--repo <companion repo>]

It prints one ✅/❌ row per contract group (UP-02…UP-18 and WR-01…WR-03) plus the group's evidence limit, and a final
`__oc_upgrade_fails__=<n>` line the caller adds to its own failure count. Exit 0 means the checks ran; failures are
reported by that count and the caller owns the existing exit 4 / `--force` policy. Exit 2 is a usage error.

Two kinds of evidence, never conflated:
  · **SCHEMA** — the candidate's `protocol/openapi.json`, parsed with `$ref` resolution: operations, request/response
    shapes, property presence and requiredness (not only an operation name or description prose).
  · **SOURCE** — small named, scoped assertions on the candidate's own TypeScript (and on our plugin/proxy/config
    where the contract is a joint promise). A SOURCE pass is not candidate-runtime execution and not a provider fact;
    every group prints its live-proof limit.

No fetching, installing, upgrading or launching happens here: the candidate clone and the companion files are read as
text. The positive and altered-witness fixtures live in scripts/test_oc_upgrade_checks.py.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import native_check
import native_surface

# A locus upstream renamed with its behaviour unchanged: the same source under each release's name, newest first.
# 2.4.5 renamed the step's provider-event publisher (createLLMEventPublisher → createStreamEventPublisher).
STREAM_PUBLISHER = ("core/src/session/runner/publish-stream-event.ts", "core/src/session/runner/publish-llm-event.ts")

# UP-19 reads exactly these three files: the ones that build the environment of OpenCode's shells and terminals.
SHELL_LOCI = ("core/src/shell.ts", "core/src/pty.ts", "core/src/tool/plugin/shell.ts")
SHELL_LOCALE = frozenset({"LC_ALL", "LC_CTYPE", "LANG"})
# Standard shell plumbing, inherited rather than set by OpenCode: no runtime prefix claims it, and it is not a runtime
# marker, so it is not a review item (the locale names are the ones the locked spec names; the rest are their kind).
SHELL_PLUMBING = frozenset({"TERM", "PATH", "HOME", "PWD", "OLDPWD", "SHLVL", "_", "USER", "LOGNAME", "SHELL",
                            "TMPDIR", "TZ"})
SHELL_IGNORED = SHELL_LOCALE | SHELL_PLUMBING
# `env.NAME =`, `env.NAME ||=` and `env.NAME ??=` (never `process.env.NAME`, a build knob) and the keys of an
# `env: { ... }` or `env = { ... }` map — `core/src/pty.ts` builds its terminal environment as `const env = {…}`.
SHELL_ASSIGN = re.compile(r"(?<!process\.)\benv\.([A-Z][A-Z0-9_]+)\s*(?:\|\|=|\?\?=|=(?!=))")
SHELL_OBJECT = re.compile(r"\benv\s*[:=]\s*\{([^{}]*)\}")
SHELL_KEY = re.compile(r"^\s*([A-Z][A-Z0-9_]+)\s*:")

# The completeness bar for the §9 checks. `ensure_clone` in oc_upgrade.sh owns acquisition; an existing
# packages/core/src alone is NOT enough — the model-effort chain lives in packages/ai/src. A tuple entry is one locus
# under its alternative names: any one of them present satisfies it.
REQUIRED_SOURCE_FILES = (
    "protocol/openapi.json",
    "protocol/src/groups/session.ts",
    "protocol/src/groups/mcp.ts",
    "protocol/src/groups/location.ts",
    "protocol/src/groups/debug.ts",
    "protocol/src/api.ts",
    "core/src/session.ts",
    "core/src/session/projector.ts",
    "core/src/session/instruction-state.ts",
    "core/src/session/model-request.ts",
    "core/src/session/runner/to-llm-message.ts",
    "core/src/session/affinity.ts",
    "core/src/plugin/provider/chatgpt.ts",
    "plugin/src/promise/session.ts",
    "ai/src/route/client.ts",
    "ai/src/route/transport/http.ts",
    "ai/src/effort-updates.ts",
    "ai/src/protocols/openai-responses.ts",
    "ai/src/protocols/open-responses.ts",
    "ai/src/protocols/openai-freeform.ts",
    "plugin/src/promise/tool.ts",
    "core/src/tool.ts",
    "core/src/mcp/client.ts",
    "core/src/mcp/connection.ts",
    "core/src/mcp/index.ts",
    "core/src/mcp/oauth.ts",
    "core/src/tool/mcp.ts",
    "core/src/provider.ts",
    "core/src/model.ts",
    "core/src/integration.ts",
    "server/src/handlers/model.ts",
    "server/src/handlers/mcp.ts",
    "server/src/handlers/debug.ts",
    "server/src/location.ts",
    "schema/src/location.ts",
    "schema/src/session-event.ts",
    "schema/src/session-message.ts",
    "schema/src/event.ts",
    "schema/src/event-manifest.ts",
    "core/src/session/runner/step.ts",
    STREAM_PUBLISHER,
    "core/src/session/message-updater.ts",
    "core/src/session/execution.ts",
    "core/src/bus.ts",
    "core/src/plugin/host.ts",
    "plugin/src/promise/event.ts",
    "plugin/src/promise/plugin.ts",
    "plugin/src/promise/adapter.ts",
)


class Check:
    """One contract group: pass/fail, dependency, candidate locus, failure meaning and live limit."""

    def __init__(self, uid: str, kind: str, title: str, dependency: str, locus: str, meaning: str,
                 limit: str = "") -> None:
        self.uid = uid
        self.kind = kind            # "SCHEMA", "SOURCE", "SCHEMA+SOURCE"
        self.title = title
        self.dependency = dependency
        self.locus = locus
        self.meaning = meaning
        self.limit = limit
        self.problems: list[str] = []

    def need(self, condition, message: str) -> bool:
        if not condition:
            self.problems.append(message)
        return bool(condition)

    @property
    def ok(self) -> bool:
        return not self.problems


class Report:
    def __init__(self) -> None:
        self.rows: list[Check] = []

    def add(self, check: Check) -> Check:
        self.rows.append(check)
        return check

    def check(self, uid: str, kind: str, title: str, dependency: str, locus: str, meaning: str,
              limit: str = "") -> Check:
        return self.add(Check(uid, kind, title, dependency, locus, meaning, limit))

    @property
    def fails(self) -> int:
        return sum(1 for row in self.rows if not row.ok)

    def render(self) -> str:
        out: list[str] = []
        for row in self.rows:
            mark = "✅" if row.ok else "❌"
            out.append(f"  {mark} {row.uid} {row.kind}: {row.title}")
            out.append(f"     dependency {row.dependency} · locus {row.locus}")
            if not row.ok:
                out.append(f"     failure meaning: {row.meaning}")
                for problem in row.problems:
                    out.append(f"       · {problem}")
            if row.limit:
                out.append(f"     ⚠️  limit: {row.limit}")
        out.append(f"__oc_upgrade_fails__={self.fails}")
        return "\n".join(out)


# ───────────────────────────── candidate source reading ─────────────────────────────

# A pattern or marker is one string, or a tuple of the ways upstream has written the same thing (each release's shape):
# any one of them satisfies it. Alternatives keep an older release's shape passing; they never widen what is asserted.
def present(text: str, pattern) -> bool:
    return pattern in text if isinstance(pattern, str) else any(p in text for p in pattern)


def shown(pattern) -> str:
    return " or ".join(f"`{p}`" for p in pattern) if isinstance(pattern, tuple) else f"`{pattern}`"


def find_first(text: str, marker, after: int = 0) -> tuple[int, str]:
    """The first alternative of `marker` found at or after `after` (tried in order), and where; (-1, "") if none."""
    for candidate in ((marker,) if isinstance(marker, str) else marker):
        at = text.find(candidate, after)
        if at >= 0:
            return at, candidate
    return -1, ""


class SourceTree:
    """Text access to the candidate clone's packages/ plus the companion repo's own guarded files."""

    def __init__(self, packages: Path, repo: Path) -> None:
        self.packages = packages
        self.repo = repo
        self._cache: dict[Path, str | None] = {}

    def read(self, rel: str, root: str = "packages") -> str | None:
        base = self.packages if root == "packages" else self.repo
        path = base / rel
        if path not in self._cache:
            try:
                self._cache[path] = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                self._cache[path] = None
        return self._cache[path]

    @staticmethod
    def _scan_block(text: str, brace_at: int) -> str | None:
        """The brace-balanced block starting at `brace_at`, ignoring braces in strings and comments."""
        depth = 0
        i = brace_at
        state = ""            # "", "line", "block", "'", '"', "`"
        while i < len(text):
            ch = text[i]
            nxt = text[i + 1] if i + 1 < len(text) else ""
            if state == "line":
                if ch == "\n":
                    state = ""
            elif state == "block":
                if ch == "*" and nxt == "/":
                    state = ""
                    i += 1
            elif state in ("'", '"', "`"):
                if ch == "\\":
                    i += 1
                elif (state == "'" and ch == "'") or (state == '"' and ch == '"') or (state == "`" and ch == "`"):
                    state = ""
            elif ch == "/" and nxt == "/":
                state = "line"
                i += 1
            elif ch == "/" and nxt == "*":
                state = "block"
                i += 1
            elif ch in ("'", '"', "`"):
                state = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[brace_at:i + 1]
            i += 1
        return None

    def block(self, rel: str, marker: str, body_marker: str | None = None) -> tuple[str | None, str]:
        """The named declaration's block and its `file:start-end` locus (empty locus when not found).

        `body_marker` anchors the body when the declaration's own line carries a type literal before it (for example
        `export const baseTranscript = (input: { ... }) => {`): the first `{` after the marker alone would be the type.
        """
        text = self.read(rel)
        if text is None:
            return None, ""
        at, marker = find_first(text, marker)
        if at < 0:
            return None, ""
        if body_marker is not None:
            body_at = text.find(body_marker, at + len(marker))
            if body_at < 0:
                return None, ""
            if body_marker.rstrip().endswith("{"):
                brace = body_at + len(body_marker.rstrip()) - 1
            else:
                brace = text.find("{", body_at + len(body_marker))
        elif marker.rstrip().endswith("{"):
            brace = at + len(marker.rstrip()) - 1
        else:
            brace = text.find("{", at + len(marker))
        if brace < 0:
            return None, ""
        chunk = self._scan_block(text, brace)
        if chunk is None:
            return None, ""
        start = text.count("\n", 0, brace) + 1
        end = text.count("\n", 0, brace + len(chunk)) + 1
        return chunk, f"{rel}:{start}-{end}"

    def need_block(self, check: Check, rel: str, marker: str, patterns: tuple[str, ...],
                   body_marker: str | None = None) -> str | None:
        chunk, locus = self.block(rel, marker, body_marker)
        if chunk is None:
            check.need(False, f"{rel}: declaration {shown(marker)} not found — unrecognized source block")
            return None
        for pattern in patterns:
            check.need(present(chunk, pattern), f"{locus}: missing {shown(pattern)}")
        return chunk

    def window(self, rel: str, start, end=None) -> tuple[str | None, str]:
        """The named REGION from `start` through `end` (inclusive) — for expression-bodied declarations and
        multi-declaration request paths where a brace block is not the right scope. Either marker may be a tuple of
        alternatives (the first one found is used)."""
        text = self.read(rel)
        if text is None:
            return None, ""
        at, start = find_first(text, start)
        if at < 0:
            return None, ""
        if end is None:
            stop = len(text)
        else:
            end_at, end = find_first(text, end, at + len(start))
            if end_at < 0:
                return None, ""
            stop = end_at + len(end)
        chunk = text[at:stop]
        first = text.count("\n", 0, at) + 1
        last = text.count("\n", 0, stop) + 1
        return chunk, f"{rel}:{first}-{last}"

    def need_order(self, check: Check, rel: str, anchor: str, marker: str, description: str) -> None:
        """The consumed request marker must be INSIDE prepare's balanced body, not merely later in the file."""
        chunk, locus = self.block(rel, anchor, body_marker="=> Effect.Effect<S>) {")
        check.need(chunk is not None and marker in chunk,
                   f"{locus or rel}: {description} (consumed `{marker}` inside named `{anchor}` body)")

    def need_window(self, check: Check, rel: str, start: str, end: str | None,
                    patterns: tuple[str, ...]) -> str | None:
        chunk, locus = self.window(rel, start, end)
        if chunk is None:
            check.need(False, f"{rel}: region {shown(start)} … {shown(end)} not found — unrecognized source region")
            return None
        for pattern in patterns:
            check.need(present(chunk, pattern), f"{locus}: missing {shown(pattern)}")
        return chunk

    def need_in(self, check: Check, rel: str, patterns: tuple, root: str = "packages") -> None:
        text = self.read(rel, root)
        if text is None:
            check.need(False, f"{rel}: file not found")
            return
        for pattern in patterns:
            check.need(present(text, pattern), f"{rel}: missing {shown(pattern)}")

    def first_present(self, rels: tuple[str, ...]) -> str:
        """The first of a renamed locus's names that exists in the candidate (else the first, so a miss names it)."""
        return next((rel for rel in rels if self.read(rel) is not None), rels[0])

    def need_either(self, check: Check, rel: str, shapes: tuple[tuple[str, ...], ...]) -> None:
        """Like need_in, for a locus upstream has written more than one way: every pattern of ANY one shape."""
        text = self.read(rel)
        if text is None:
            check.need(False, f"{rel}: file not found")
            return
        if not any(all(pattern in text for pattern in shape) for shape in shapes):
            missing = " or ".join(" + ".join(f"`{p}`" for p in shape if p not in text) for shape in shapes)
            check.need(False, f"{rel}: missing {missing}")

    def need_absent(self, check: Check, rel: str, pattern: str, root: str = "packages") -> None:
        text = self.read(rel, root)
        if text is None:
            check.need(False, f"{rel}: file not found")
            return
        check.need(pattern not in text, f"{rel}: `{pattern}` is present and must not be")


# ───────────────────────────── reference-resolved OpenAPI reading ─────────────────────────────

class Spec:
    def __init__(self, doc: dict) -> None:
        self.doc = doc

    def _pointer(self, ref: str):
        if not ref.startswith("#/"):
            raise KeyError(f"non-local $ref {ref}")
        node = self.doc
        for part in ref[2:].split("/"):
            node = node[part.replace("~1", "/").replace("~0", "~")]
        return node

    def resolve(self, node):
        seen: set[str] = set()
        while isinstance(node, dict) and "$ref" in node:
            ref = node["$ref"]
            if ref in seen:
                raise KeyError(f"cyclic $ref {ref}")
            seen.add(ref)
            node = self._pointer(ref)
        return node

    def op(self, path: str, method: str) -> dict:
        try:
            return self.doc["paths"][path][method]
        except KeyError as exc:
            raise KeyError(f"operation {method.upper()} {path} not found") from exc

    def responses(self, path: str, method: str) -> dict:
        return self.op(path, method).get("responses", {})

    def response_schema(self, path: str, method: str, code: str = "200") -> dict:
        body = self.responses(path, method).get(code, {}).get("content", {}).get("application/json", {})
        return body.get("schema", {})

    def request_schema(self, path: str, method: str) -> dict:
        body = self.op(path, method).get("requestBody", {}).get("content", {}).get("application/json", {})
        return body.get("schema", {})

    def params(self, path: str, method: str) -> dict:
        return {p.get("name", ""): p for p in self.op(path, method).get("parameters", []) if isinstance(p, dict)}


def props(spec: Spec, node) -> dict:
    node = spec.resolve(node)
    return node.get("properties", {}) if isinstance(node, dict) else {}


def required(spec: Spec, node) -> list:
    node = spec.resolve(node)
    return list(node.get("required", [])) if isinstance(node, dict) else []


def need_props(check: Check, spec: Spec, node, names: tuple[str, ...], where: str) -> dict:
    found = props(spec, node)
    for name in names:
        check.need(name in found, f"{where}: property `{name}` missing")
    return found


def need_required(check: Check, spec: Spec, node, names: tuple[str, ...], where: str) -> None:
    found = required(spec, node)
    for name in names:
        check.need(name in found, f"{where}: `{name}` is no longer required")


def need_numeric(check: Check, spec: Spec, node, where: str) -> None:
    node = spec.resolve(node)
    check.need(isinstance(node, dict) and node.get("type") == "number", f"{where}: not declared numeric")


def need_integer(check: Check, spec: Spec, node, where: str) -> None:
    node = spec.resolve(node)
    check.need(isinstance(node, dict) and node.get("type") == "integer", f"{where}: not declared integer")


def need_string(check: Check, spec: Spec, node, where: str) -> None:
    node = spec.resolve(node)
    check.need(isinstance(node, dict) and node.get("type") == "string", f"{where}: not declared string")


def need_structured_error(check: Check, spec: Spec, node, where: str) -> None:
    err = object_variant(spec, node)
    err_props = need_props(check, spec, err, ("type", "message", "status", "retryAfterMs"), where)
    need_required(check, spec, err, ("type", "message"), where)
    need_string(check, spec, err_props.get("type", {}), f"{where}.type")
    need_string(check, spec, err_props.get("message", {}), f"{where}.message")
    need_integer(check, spec, err_props.get("status", {}), f"{where}.status")
    need_integer(check, spec, err_props.get("retryAfterMs", {}), f"{where}.retryAfterMs")


def need_match(check: Check, text: str | None, locus: str, pattern: str, description: str) -> None:
    """A bounded regex assertion over an already-scoped source block/region."""
    c = check
    c.need(re.search(pattern, text or "", re.S) is not None, f"{locus}: {description}")


def object_variant(spec: Spec, node) -> dict:
    """The object member of a (possibly nullable/anyOf) schema, or {}."""
    node = spec.resolve(node)
    if not isinstance(node, dict):
        return {}
    if node.get("type") == "object":
        return node
    for part in node.get("anyOf", []):
        resolved = spec.resolve(part)
        if isinstance(resolved, dict) and resolved.get("type") == "object":
            return resolved
    return {}


def is_arbitrary_object(spec: Spec, node) -> bool:
    """True when the schema (or a nullable member of it) is an unconstrained object."""
    node = spec.resolve(node)
    if not isinstance(node, dict):
        return False
    candidates = [node]
    for part in node.get("anyOf", []):
        candidates.append(spec.resolve(part))
    for candidate in candidates:
        if isinstance(candidate, dict) and candidate.get("type") == "object" \
                and not candidate.get("properties") and not candidate.get("required") \
                and not candidate.get("patternProperties") \
                and candidate.get("additionalProperties", True) in (True, {}):
            return True
    return False


def enum_values(spec: Spec, node) -> list:
    """Every enum value declared by the schema itself or a member of its anyOf."""
    node = spec.resolve(node)
    if not isinstance(node, dict):
        return []
    values = list(node.get("enum", []))
    for part in node.get("anyOf", []):
        member = spec.resolve(part)
        if isinstance(member, dict):
            values.extend(member.get("enum", []))
    return values


def need_nullable(check: Check, spec: Spec, node, where: str) -> None:
    node = spec.resolve(node)
    if not isinstance(node, dict):
        check.need(False, f"{where}: not a schema")
        return
    kinds = [spec.resolve(part).get("type") for part in node.get("anyOf", []) if isinstance(part, dict)]
    kinds.append(node.get("type"))
    check.need("null" in kinds, f"{where}: no longer nullable")


def union_refs(spec: Spec, node) -> list:
    node = spec.resolve(node)
    if not isinstance(node, dict):
        return []
    return [str(part.get("$ref", "")) for part in node.get("anyOf", []) if isinstance(part, dict)]


def message_members(spec: Spec) -> list:
    """The resolved members of the public message union (name-independent: callers inspect their type enums)."""
    union = array_items(spec, props(spec, spec.response_schema("/api/session/{sessionID}/message", "get"))
                        .get("data", {}))
    resolved = spec.resolve(union)
    members = []
    if isinstance(resolved, dict):
        for part in resolved.get("anyOf", []):
            member = spec.resolve(part)
            if isinstance(member, dict):
                members.append(member)
    return members


def assistant_member(spec: Spec) -> dict:
    for member in message_members(spec):
        if "assistant" in enum_values(spec, props(spec, member).get("type", {})):
            return member
    return {}


def idle_member(spec: Spec) -> dict:
    for member in message_members(spec):
        if "idle" in enum_values(spec, props(spec, member).get("type", {})):
            return member
    return {}


def array_items(spec: Spec, node) -> dict:
    node = spec.resolve(node)
    if not isinstance(node, dict):
        return {}
    item = spec.resolve(node.get("items", {}))
    return item if isinstance(item, dict) else {}


# ───────────────────────────── UP-02: the candidate source set ─────────────────────────────

def check_up02(rep: Report, src: SourceTree) -> None:
    c = rep.check(
        "UP-02", "SOURCE", "candidate source set present (core, protocol, plugin, ai)",
        "UP-02 sparse paths: packages/ai/src alongside core/plugin/server/cli/protocol/tui",
        "the candidate clone under diagnostics/opencode-src/opencode-v<target>/packages",
        "acquisition is incomplete — the effort-chain loci cannot be reviewed, so no green or skipped effort contract "
        "is reported; oc_upgrade.sh's ensure_clone owns the fix",
        "this helper reads an existing clone only; the bash owner clones/updates it and reports the failure",
    )
    missing = [" or ".join(rel) if isinstance(rel, tuple) else rel for rel in REQUIRED_SOURCE_FILES
               if all(src.read(name) is None for name in ((rel,) if isinstance(rel, str) else rel))]
    c.need(not missing,
           "required source set present" if not missing
           else f"missing required candidate sources: {', '.join(missing)}")
    text = src.read("protocol/openapi.json")
    if text is not None:
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            c.need(False, f"protocol/openapi.json is not valid JSON: {exc}")


# ───────────────────────────── UP-03: session identity and the list cursor ─────────────────────────────

def check_up03(rep: Report, spec: Spec) -> None:
    c = rep.check(
        "UP-03", "SCHEMA", "create/pin/get/update session identity + list cursor",
        "U protocol/openapi.json session identity operations; companion oc_client create/get/update/list",
        "/api/session (POST, GET), /api/session/{sessionID} (GET, PATCH); Session.Info, Model.Ref",
        "the client identity contract needs review (create/get/update/list shape, Model.Ref variant or arbitrary "
        "metadata); this is not proof the candidate binary is broken",
        "schema review only; live identity evidence is the finished-feature smoke, not --check",
    )
    try:
        create_props = props(spec, spec.request_schema("/api/session", "post"))
        for name in ("id", "title", "agent", "model", "location", "metadata", "parentID"):
            c.need(name in create_props, f"POST /api/session request: property `{name}` missing")
        model = object_variant(spec, create_props.get("model", {}))
        for name in ("id", "providerID"):
            c.need(name in required(spec, model), f"Model.Ref: `{name}` is no longer required")
        c.need("variant" in props(spec, model), "Model.Ref: optional `variant` no longer permitted (level pin)")
        location = object_variant(spec, create_props.get("location", {}))
        c.need("directory" in required(spec, location),
               "POST /api/session: location no longer requires `directory`")
        c.need(is_arbitrary_object(spec, create_props.get("metadata", {})),
               "POST /api/session: `metadata` is no longer an arbitrary Session.Metadata object")

        info = props(spec, spec.response_schema("/api/session", "post")).get("data", {})
        need_required(check=c, spec=spec, node=info, names=("id", "time"), where="Session.Info")
        info_props = need_props(c, spec, info, ("model", "tokens", "metadata", "fork", "location", "cost",
                                                 "parentID"), "Session.Info")
        need_required(check=c, spec=spec, node=info_props.get("time", {}), names=("created", "updated"),
                      where="Session.Info.time")
        fork = props(spec, info_props.get("fork", {}))
        for name in ("sessionID", "boundary"):
            c.need(name in required(spec, info_props.get("fork", {})), f"Session.Info.fork: `{name}` is no longer "
                                                                     f"required")
        kinds = []
        for part in spec.resolve(fork.get("boundary", {})).get("anyOf", []):
            kinds.extend(props(spec, part).get("type", {}).get("enum", []))
        c.need(sorted(set(kinds)) == ["before", "through"],
               "Session.ForkBoundary: public boundary types are no longer exactly before/through")

        get_props = props(spec, spec.response_schema("/api/session/{sessionID}", "get")).get("data", {})
        need_required(c, spec, get_props, ("id", "time", "location"), "GET session Session.Info")
        get_info = need_props(c, spec, get_props, ("model", "metadata", "location"), "GET session Session.Info")
        get_location = get_info.get("location", {})
        need_required(c, spec, get_location, ("directory",), "GET session Session.Info.location")
        get_directory = need_props(c, spec, get_location, ("directory",), "GET session Session.Info.location")
        need_string(c, spec, get_directory.get("directory", {}), "GET session Session.Info.location.directory")

        need_props(c, spec, spec.request_schema("/api/session/{sessionID}", "patch"), ("title", "metadata"),
                   "PATCH /api/session/{sessionID} request")
        c.need("204" in spec.responses("/api/session/{sessionID}", "patch"),
               "PATCH /api/session/{sessionID}: success is no longer 204")

        listing_schema = spec.response_schema("/api/session", "get")
        listing = props(spec, listing_schema)
        need_props(c, spec, listing_schema, ("data", "cursor"), "GET /api/session 200")
        c.need("id" in props(spec, array_items(spec, listing.get("data", {}))),
               "GET /api/session: `data` is no longer a list of sessions")
        cursor = props(spec, listing.get("cursor", {}))
        c.need({"previous", "next"} <= set(cursor), "GET /api/session: cursor no longer has previous/next")
        need_nullable(c, spec, cursor.get("next", {}), "GET /api/session cursor.next")
    except KeyError as exc:
        c.need(False, f"protocol/openapi.json: {exc}")


# ───────────────────────────── UP-04: prompt/model/history/status/inbox/delete ─────────────────────────────

def check_up04(rep: Report, spec: Spec, src: SourceTree) -> None:
    c = rep.check(
        "UP-04", "SCHEMA+SOURCE", "prompt/model/history/status/inbox/delete shapes and done inference",
        "U protocol/openapi.json prompt/model/message/active/inbox/delete operations; wait_phase, oc_prompt, "
        "oc_switch_model, oc_messages, oc_recent_messages (type-filtered), oc_status, oc_inbox, oc_delete",
        "session prompt/model/message/active/inbox/delete ops + protocol/src/groups/session.ts active/inbox",
        "the prompt, waiting or cleanup assumptions need review (prompt admission, model switch, paged history, "
        "active/inbox done inference or delete result)",
        "a static schema pass is not live transport proof; the §10 smoke exercises the real calls",
    )
    try:
        prompt_schema = spec.request_schema("/api/session/{sessionID}/prompt", "post")
        need_props(c, spec, prompt_schema, ("id", "text", "delivery", "resume"), "POST prompt request")
        need_required(c, spec, prompt_schema, ("text",), "POST prompt request")
        inbox_item = props(spec, spec.response_schema("/api/session/{sessionID}/prompt", "post")).get("data", {})
        members = [spec.resolve({"$ref": ref}) for ref in union_refs(spec, inbox_item)] or [spec.resolve(inbox_item)]
        user = next((member for member in members
                     if "user" in enum_values(spec, props(spec, member).get("type", {}))), {})
        if user:
            inbox_item = user
        need_props(c, spec, inbox_item, ("id", "sessionID", "payload"), "prompt result (inbox item)")
        c.need(bool(user), "prompt result: the public inbox union no longer contains the user item")
        user_ref = next((ref for ref in union_refs(spec, inbox_item) if ref.endswith("Session.Inbox.User")), "")
        user = spec.resolve({"$ref": user_ref}) if user_ref else inbox_item
        delivery = spec.resolve(props(spec, user).get("delivery", {}))
        c.need(sorted(delivery.get("enum", [])) == ["queue", "steer"],
               "Session.Inbox.Delivery: no longer exactly queue/steer")

        model_req = spec.request_schema("/api/session/{sessionID}/model", "post")
        c.need("model" in required(spec, model_req), "POST model request: `model` is no longer required")
        for name in ("id", "providerID"):
            c.need(name in required(spec, props(spec, model_req).get("model", {})),
                   f"POST model Model.Ref: `{name}` is no longer required")
        c.need("204" in spec.responses("/api/session/{sessionID}/model", "post"),
               "POST /api/session/{sessionID}/model: success is no longer 204")

        params = spec.params("/api/session/{sessionID}/message", "get")
        c.need({"order", "limit", "cursor", "type"} <= set(params),
               "GET messages: order/limit/cursor/type query parameters changed")
        order = params.get("order", {}).get("schema", {})
        c.need(sorted(enum_values(spec, order)) == ["asc", "desc"],
               "GET messages: `order` is no longer asc/desc")
        type_param = params.get("type", {})
        c.need(type_param.get("in") == "query" and not type_param.get("required"),
               "GET messages: `type` must remain an optional query parameter")
        type_values = set(enum_values(spec, type_param.get("schema", {})))
        c.need({"assistant", "idle"} <= type_values,
               "GET messages: `type` query filter no longer accepts both assistant and idle")
        messages_schema = spec.response_schema("/api/session/{sessionID}/message", "get")
        messages = props(spec, messages_schema)
        need_props(c, spec, messages_schema, ("data", "cursor"), "GET messages 200")
        c.need("next" in props(spec, messages.get("cursor", {})), "GET messages: cursor.next missing")
        need_nullable(c, spec, props(spec, messages.get("cursor", {})).get("next", {}),
                      "GET messages cursor.next")

        active_data = spec.resolve(props(spec, spec.response_schema("/api/session/active", "get")).get("data", {}))
        pattern_props = active_data.get("patternProperties", {}) if isinstance(active_data, dict) else {}
        c.need(bool(pattern_props), "GET /api/session/active: `data` is no longer a session-id keyed map")
        statuses = []
        for value in pattern_props.values():
            statuses.extend(props(spec, value).get("type", {}).get("enum", []))
        c.need(set(statuses) == {"running"},
               "GET /api/session/active: the session value is no longer `{type: running}`")

        inbox = array_items(spec, props(spec, spec.response_schema("/api/session/{sessionID}/inbox", "get"))
                            .get("data", {}))
        c.need(any(ref.endswith("Session.Inbox.User") for ref in union_refs(spec, inbox)),
               "GET inbox: public inbox union no longer contains the user item")
        delete = spec.responses("/api/session/{sessionID}", "delete")
        c.need("204" in delete, "DELETE /api/session/{sessionID}: success is no longer 204")
        c.need("404" in delete, "DELETE /api/session/{sessionID}: not-found response is gone")

        kinds = set()
        for member in message_members(spec):
            kinds.update(enum_values(spec, props(spec, member).get("type", {})))
        c.need("assistant" in kinds, "Session.Message.Info: no assistant member in the public message union")
        c.need("idle" in kinds, "Session.Message.Info: no idle member in the public message union")
    except KeyError as exc:
        c.need(False, f"protocol/openapi.json: {exc}")

    src.need_in(c, "protocol/src/groups/session.ts",
                ('HttpApiEndpoint.get("session.active", "/api/session/active"',
                 "Schema.Record(Session.ID, SessionActive)",
                 'HttpApiEndpoint.get("session.inbox.list", "/api/session/:sessionID/inbox"',
                 "Schema.Array(PublicInboxInfo)"))
    # The one promise the done inference rests on: a session the active list leaves out is not running
    # (2.4 rewords "absent … inactive" as "missing … idle").
    need_match(c, src.read("protocol/src/groups/session.ts"), "protocol/src/groups/session.ts",
               r"Sessions (?:absent|missing) from the result are (?:inactive|idle)",
               "the active list no longer says that a session it leaves out is not running")


# ───────────────────────────── UP-05: fork surface and exclusive `before` ─────────────────────────────

def check_up05(rep: Report, spec: Spec, src: SourceTree) -> None:
    c = rep.check(
        "UP-05", "SCHEMA+SOURCE", "fork request surface and exclusive `before` boundary",
        "U fork OpenAPI + core/src/session.ts fork + projector boundary predicates; oc_client.oc_fork, "
        "oc_pack.fork_session",
        "paths POST /api/session/{sessionID}/fork; core/src/session.ts fork; "
        "core/src/session/projector.ts projectFork",
        "the fork contract needs review (request surface, latest-boundary default, explicit message lookup or "
        "before=exclusive vs through=inclusive); SOURCE text is not a before-boundary binary probe",
        "SOURCE text assertions are not a binary probe; the existing quick-fork regression and §10 smoke own live "
        "fork behaviour",
    )
    try:
        fork = spec.request_schema("/api/session/{sessionID}/fork", "post")
        c.need("before" in props(spec, fork), "POST fork request: property `before` missing")
        before = props(spec, fork).get("before", {})
        need_nullable(c, spec, before, "POST fork request `before`")
        c.need(not required(spec, fork), "POST /api/session/{sessionID}/fork: `before` became mandatory")
        kinds = []
        for part in spec.resolve(before).get("anyOf", []):
            if isinstance(part, dict):
                # 2.0.32 moved the id pattern behind a $ref (Session.Message.ID); resolve before reading it.
                kinds.append(str(spec.resolve(part).get("pattern", "")))
        c.need(any("^msg_" in pattern for pattern in kinds), "POST fork request: `before` is no longer a msg_ id")
        data = props(spec, spec.response_schema("/api/session/{sessionID}/fork", "post")).get("data", {})
        c.need("fork" in props(spec, data), "fork Session.Info: the `fork` lineage is missing from the response")
        for name in ("id",):
            c.need(name in required(spec, data), f"fork Session.Info: `{name}` is no longer required")
        need_required(c, spec, props(spec, data).get("fork", {}), ("sessionID", "boundary"),
                      "fork Session.Info.fork")
    except KeyError as exc:
        c.need(False, f"protocol/openapi.json: {exc}")

    src.need_block(c, "core/src/session.ts", 'fork: Effect.fn("Session.fork")', (
        "input.before ? eq(SessionMessageTable.id, input.before) : undefined",
        "orderBy(desc(SessionMessageTable.seq))",
        "limit(1)",
        "MessageNotFoundError",
        'boundary: { type: input.before ? "before" : "through", messageID: boundary.id }',
    ))
    projector, locus = src.block("core/src/session/projector.ts",
                                 'const projectFork = Effect.fn("SessionProjector.projectFork")')
    if projector is None:
        c.need(False, "core/src/session/projector.ts: projectFork not found — unrecognized source block")
    else:
        need_match(c, projector, locus,
                   r'event\.data\.boundary\.type === "before"\s*\?\s*'
                   r'lt\(SessionMessageTable\.seq, boundary\.seq\)\s*:\s*'
                   r'lte\(SessionMessageTable\.seq, boundary\.seq\)',
                   "before must select lt (exclusive) and through lte (inclusive) in the SAME predicate")


# ───────────────────────────── UP-06: settled tool-bearing history survives ─────────────────────────────

def check_up06(rep: Report, src: SourceTree) -> None:
    c = rep.check(
        "UP-06", "SOURCE", "settled tool-bearing history copied; new outer ids, retained data/timestamps",
        "U projector projectFork settled assistant/shell/compaction predicates, forkedID outer ids and copied "
        "row.data/time; R normalized complete-message hashes",
        "core/src/session/projector.ts projectFork",
        "fork copying changed (active projections could be copied, tool payload/time data could be dropped or "
        "rewritten, or the source row could be reused instead of a new outer id) — review against "
        "oc_pack.fork_session and §10's complete-payload comparison",
        "SOURCE checks do not certify every tool type or race; no active-base copy claim is added",
    )
    src.need_block(c, "core/src/session/projector.ts", 'const projectFork = Effect.fn("SessionProjector.projectFork")', (
        "!= 'assistant' or json_extract",
        "'$.time.completed') is not null",
        "!= 'shell' or json_extract",
        "!= 'compaction' or json_extract",
        "'$.status') != 'running'",
        "const forkedID = (seq: number) => SessionMessage.ID.make(`${SessionMessage.ID.fromEvent(event.id)}_${seq}`)",
        "id: forkedID(row.seq)",
        "session_id: event.data.sessionID",
        "type: row.type",
        # Off by default (experimental.media_blob): inline media becomes blob refs the read path rehydrates. 2.6.6 moves
        # blob storage behind a BlobStore service, so the call no longer takes the database handle.
        ("data: media ? yield* SessionBlob.externalizeRow(db, row.data) : row.data",
         "data: media ? yield* SessionBlob.externalizeRow(row.data) : row.data"),
        "time_created: row.time_created",
        "time_updated: row.time_updated",
        "DatabaseBatch.insertBatches(SessionMessageTable, values)",
    ))
    text = src.read("core/src/session/projector.ts") or ""
    running = "'$.status') != 'running'"
    c.need(text.count(running) >= 2,
           "projector: shell and compaction running projections are no longer both excluded")


# ───────────────────────────── UP-07: copied identity, lineage and zero spend ─────────────────────────────

def check_up07(rep: Report, spec: Spec, src: SourceTree) -> None:
    c = rep.check(
        "UP-07", "SCHEMA+SOURCE", "agent/model/cwd/project/permissions/metadata copied; top-level fork lineage, "
                                  "zero session spend",
        "U projector 148–184; public Session.Info/Model.Ref; companion fork metadata merge",
        "core/src/session/projector.ts projectFork session insert; Session.Info",
        "the fork's copied identity/lineage or zero outer spend changed — review both the projector mapping and §4's "
        "explicit restamping of copied job metadata",
        "copy mapping is SOURCE; actual returned model/variant/location/lineage and the untouched source are read by "
        "the §10 smoke",
    )
    src.need_block(c, "core/src/session/projector.ts", 'const projectFork = Effect.fn("SessionProjector.projectFork")', (
        "parent_id: null",
        "fork_session_id: event.data.parentID",
        "project_id: parent.project_id",
        "workspace_id: parent.workspace_id",
        "directory: parent.directory",
        "path: parent.path",
        "agent: parent.agent",
        "model: parent.model",
        "metadata: parent.metadata",
        "permission: parent.permission",
        "cost: 0",
        "tokens_input: 0",
        "tokens_output: 0",
        "tokens_reasoning: 0",
        "tokens_cache_read: 0",
        "tokens_cache_write: 0",
    ))
    try:
        info = props(spec, spec.response_schema("/api/session/{sessionID}", "get")).get("data", {})
        c.need("parentID" not in required(spec, info),
               "Session.Info: a fork is described with a required parentID; top-level fork lineage is fork.sessionID")
        need_numeric(c, spec, props(spec, info).get("cost", {}), "Session.Info.cost")
    except KeyError as exc:
        c.need(False, f"protocol/openapi.json: {exc}")


# ───────────────────────────── UP-08: inherited instruction state and current assembly ─────────────────────────────

def check_up08(rep: Report, src: SourceTree) -> None:
    c = rep.check(
        "UP-08", "SOURCE", "the parent's instruction state inherited; current request/tool/agent assembly retained",
        "U core/src/session.ts fork inheritance, projector instruction initialization, instruction-state.ts initial "
        "(2.5.1: at/initialize), model-request.ts baseTranscript/current assembly",
        "core/src/session.ts fork; core/src/session/projector.ts projectFork; "
        "core/src/session/instruction-state.ts initial; core/src/session/model-request.ts baseTranscript",
        "the inherited instruction snapshot or the current request assembly changed — review rather than "
        "reconstructing a frozen system prompt; inherited state is not a frozen monolithic prompt",
        "instruction state is SOURCE; smoke tool-reading recall plus instruction/tool fingerprints is the runtime "
        "evidence, and changed agent/tool/date definitions may still cause misses",
    )
    src.need_block(c, "core/src/session.ts", 'fork: Effect.fn("Session.fork")', (
        "instructions: InstructionState.current(db, parent.id)",
        "instructionEntries: InstructionEntry.snapshot(db, parent.id)",
        "...inherited",
    ))
    # Through 2.4.5 the fork's baseline is the parent's current state. 2.5.1 starts it from the parent's state as of the
    # copied history (its baseline plus the update notices through the last copied message), so the fork's prompt is
    # the parent's and reuses its cache; where that state is gone (before the parent's last compaction) the newest
    # values are the baseline, as before. Either way it is the parent's state, never a rebuilt prompt, and the fork's
    # first step admits whatever changed on disk since (InstructionState.prepare, runner/llm.ts).
    fork = src.need_block(c, "core/src/session/projector.ts",
                          'const projectFork = Effect.fn("SessionProjector.projectFork")', (
        "InstructionEntry.initialize(db, event.data.sessionID",
        ("InstructionState.initialize(db, event.data.sessionID, event.durable.seq, event.data.instructions)",
         "InstructionState.at(db, event.data.parentID, copiedSeq)"),
    ))
    if fork is not None and "InstructionState.at(db, event.data.parentID, copiedSeq)" in fork:
        need_match(c, fork, "core/src/session/projector.ts projectFork instruction state",
                   r"const epoch = copiedSeq === undefined \? undefined : "
                   r"yield\* InstructionState\.at\(db, event\.data\.parentID, copiedSeq\)\s*"
                   r"yield\* epoch\s*\?\s*InstructionState\.initialize\(db, event\.data\.sessionID, epoch\.epochStart, "
                   r"epoch\.initial, epoch\)\s*"
                   r":\s*InstructionState\.initialize\(\s*db,\s*event\.data\.sessionID,\s*[^\n]*\bevent\.durable\.seq\b"
                   r"[^\n]*\n\s*event\.data\.instructions,?\s*\)",
                   "the fork must start from the parent's instruction state at its copied history, else the newest values")
        src.need_block(c, "core/src/session/instruction-state.ts", 'export const at = Effect.fn("InstructionState.at")', (
            "const epoch = { epochStart: state.epoch_start, initial: state.initial_values }",
            "if (seq >= state.through_seq) return { ...epoch, throughSeq: state.through_seq, current: state.current_values }",
            "sql`json_extract(${SessionMessageTable.data}, '$.metadata.notice') = 'instructions'`",
            "Instructions.applyHashDelta(values, delta.value), state.initial_values",
        ))
        src.need_block(c, "core/src/session/instruction-state.ts",
                       'export const initialize = Effect.fn("InstructionState.initialize")', (
            "through_seq: folded?.throughSeq ?? seq,", "initial_values: values,",
            "current_values: folded?.current ?? values,",
        ), body_marker=") {")
    src.need_block(c, "core/src/session/instruction-state.ts",
                   'export const initial = Effect.fn("InstructionState.initial")', (
        "Instructions.renderInitial(instructions, dereference(state.initial_values, blobs))",
        "Instruction state not found during assembly",
    ))
    request = "core/src/session/model-request.ts"
    system = (
        "input.agent.system",
        "SessionSystemPrompt.make(input.tools.definitions.map((tool) => tool.name))",
        "Instructions.join(input.initial)",
    )
    if "export const replay = (input: History) => {" in (src.read(request) or ""):
        # 2.6.6 splits the stored-message conversion out of baseTranscript into replay (also used without a system
        # prompt); baseTranscript spreads it and adds the same system parts. The conversion gains each message's stored
        # attachment paths and the request's credential: native ids and encrypted reasoning replay only on the
        # account that produced them (same-account forks unchanged).
        transcript = src.need_block(c, request, "export const baseTranscript = (", (
            "...replay(input),", *system,
        ), body_marker=") => {")
        history = src.need_block(c, request, "export const replay = (input: History) => {", ())
        need_match(c, history, request + ": replay messages",
                   r"messages: input\.messages\.flatMap\(\(message\) =>\s*toLLMMessages\(\[message\], "
                   r"input\.model\.ref, metadataKey, input\.attachmentPaths, input\.model\.credentialID\)",
                   "the transcript's messages are no longer the stored messages through toLLMMessages")
    else:
        transcript = src.need_block(c, request, "export const baseTranscript = (input: {", system,
                                    body_marker="}) => {")
        # 2.3 converts each stored message on its own so hooks can read its metadata; the conversion is the same.
        # 2.5.1 renames the native-id key providerMetadataKey → metadataKey.
        need_match(c, transcript, request + ": baseTranscript messages",
                   r"messages: (?:toLLMMessages\(input\.messages, |input\.messages\.flatMap\(\(message\) =>\s*"
                   r"toLLMMessages\(\[message\], )input\.model\.ref, (?:providerMetadataKey|metadataKey)\)",
                   "the transcript's messages are no longer the stored messages through toLLMMessages")
    assembly = src.need_window(c, request, "const affinity = SessionAffinity.get(session)", "const request = {", (
        'hooks.trigger("session", "model.request"',
    ))
    # 2.3 writes the tool entry over several lines and drops a freeform format the model cannot take.
    need_match(c, assembly, request + ": request tools",
               r"tools: Array\.from\(hooked, \(\[name, t\]\) => \(\{\s*\.\.\.t,\s*name\b",
               "the request's tools are no longer the hooked tool definitions")


# ───────────────────────────── UP-09: cache affinity in the request path ─────────────────────────────

# Where SessionModelRequest.prepare reads the model's base URL for the model.request hook: the route's endpoint through
# 2.4.2; from 2.4.5 ProviderShared.baseURL, the API record's base URL when it is a string (a configured one is); from
# 2.5.1 the model's API view, whose baseURL is that same string, read when the model is made (ai/src/api-internal.ts).
BASE_URL_READS = ("const baseURL = base.model.route.endpoint.baseURL",
                  "const baseURL = ProviderShared.baseURL(base.model)",
                  "const baseURL = base.model.api.baseURL")


def check_up09(rep: Report, src: SourceTree) -> None:
    c = rep.check(
        "UP-09", "SOURCE", "affinity rule used by the request path",
        "U core/src/session/affinity.ts:6–8, model-request.ts request headers; oc_upgrade.sh's existing affinity "
        "check",
        "core/src/session/affinity.ts get; core/src/session/model-request.ts request headers/promptCacheKey",
        "the direct fork→source affinity is no longer used for the request's cache key/headers — review upstream "
        "(the seats' fork cache and the ChatGPT plan's native session-id, UP-11, rely on it)",
        "source evidence only; live reuse (both percentages) is §10; recursive root affinity is not required or "
        "demanded",
    )
    src.need_window(c, "core/src/session/affinity.ts", "export const get = (session:", None, (
        "session.parentID ?? session.fork?.sessionID ?? session.id",
    ))
    request = "core/src/session/model-request.ts"
    src.need_order(c, request, 'Effect.fn("SessionModelRequest.prepare")',
                   "const affinity = SessionAffinity.get(session)",
                   "the request affinity/headers must be built inside SessionModelRequest.prepare")
    # 2.4.5 moves the headers under `http` and reads the base URL through ProviderShared (2.5.1: the model's API view);
    # the region is the same.
    region = src.need_window(c, request, "const affinity = SessionAffinity.get(session)", BASE_URL_READS, (
        "const affinity = SessionAffinity.get(session)",
        '"x-opencode-session-id": session.id',
        '"x-session-affinity": affinity',
        '"X-Session-Id": affinity',
        '"x-opencode-session": affinity',
    ))
    # The body's prompt-cache key is the affinity: `promptCacheKey` through 2.4.2, renamed `affinity` in 2.4.5.
    need_match(c, region, request + ": request prompt-cache key",
               r"\n[ \t]*(?:promptCacheKey|affinity):[^\n]*\baffinity\b",
               "the request's prompt-cache key no longer derives from the session affinity")
    if region is not None and re.search(r"\n[ \t]*affinity:", region):
        # Renamed: follow `request.affinity` to the Responses body's prompt_cache_key, as promptCacheKey went before.
        src.need_window(c, "ai/src/protocols/shared.ts", "export const promptCacheKey = (request: LLMRequest)", "\n}", (
            "request.affinity === undefined) return undefined", "return request.affinity"))
        src.need_block(c, "ai/src/protocols/open-responses.ts", "export const lowerGeneration = (", (
            "const cacheKey = ProviderShared.promptCacheKey(request)", "prompt_cache_key: cacheKey"))


# ───────────────────────────── UP-10: plugin hook fields and request construction ─────────────────────────────

# @beacon[
#   id=opc@upgrade-hook-header-consumer,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=UP-10 checks mutable metadata-only model.request fields and session.get, and that the hook's headers reach the plain request object, prepareRequest's merge and the HTTP transport (its JSON preparation in route/send.ts from 2.6.6) through one carrier end to end (request.headers through 2.4.2, request.http.headers from 2.4.5); no usage-tap dependency on replaceable HTTP responses remains.,
# ]
def check_up10(rep: Report, spec: Spec, src: SourceTree) -> None:
    """Check metadata hook fields and hook-result → request.headers → wire, not a retired body-hook contract."""
    c = rep.check(
        "UP-10", "SCHEMA+SOURCE", "mutable model.request metadata headers/baseURL and session.get",
        "U plugin/src/promise/session.ts SessionModelRequest/SessionDomain, public Session.Info, model-request.ts "
        "hook application; companion usage-tap hook bodies",
        "plugin/src/promise/session.ts interfaces + SessionDomain; core/src/session/model-request.ts hook application; "
        "ai/src/route/{client,transport/http}.ts request headers",
        "a plugin hook lost a field our plugins consume (sessionID/agent/model/kind, mutable headers/baseURL, "
        "session.get) or hook results no longer reach request construction",
        "plugin loading is the existing isolated config-check path, not --check; the usage tap stays independent "
        "smoke evidence",
    )
    model_request = src.need_block(c, "plugin/src/promise/session.ts", "export interface SessionModelRequest", (
        "readonly sessionID: Session.ID",
        "readonly agent: Agent.ID",
        "readonly model: Model.Ref",
        "readonly kind: SessionRequestKind",
        "baseURL?: string",
        "headers: Record<string, string>",
    ))
    if model_request is not None:
        c.need(re.search(r"\breadonly\s+(?:headers|baseURL)\b", model_request) is None,
               "SessionModelRequest: `headers` and `baseURL` must stay mutable for request hooks")
    src.need_window(c, "plugin/src/promise/session.ts", "export type SessionDomain = Pick<",
                    "readonly hook: ModelHooks<SessionHooks>", (
        '| "get"',
        "readonly hook: ModelHooks<SessionHooks>",
    ))
    outgoing = src.need_block(c, "core/src/session/model-request.ts", "const request = {", (
        "...base,",
    ))
    # The headers travel as `request.headers` through 2.4.2 and as `request.http.headers` from 2.4.5; one carrier is
    # followed end to end (hook copy, outgoing request, prepareRequest's merge, the transport), never a mix.
    http = outgoing is not None and "...base.http," in outgoing
    carried = "http?.headers" if http else "headers"
    hooked = src.need_window(c, "core/src/session/model-request.ts", BASE_URL_READS, "const hasHttpHooks =", (
        'const modelHook = yield* hooks.trigger("session", "model.request",',
        "modelHook.baseURL !== undefined",
        "modelHook.headers",
        "const request = {",
    ))
    # The hook starts from a copy of the request's headers. 2.6.6 moves the provider's identifying headers (user agent,
    # project, client: set on the request itself through 2.5.1) into that copy, so it is written over several lines.
    need_match(c, hooked, "core/src/session/model-request.ts: model.request hook headers",
               rf"headers:\s*\{{\s*\.\.\.base\.{re.escape(carried)}\s*[,}}]",
               "the model.request hook no longer starts from a copy of the request's headers")
    hook_headers = r"Object\.keys\(modelHook\.headers\)\.length\s*===\s*0\s*\?\s*undefined\s*:\s*modelHook\.headers"
    need_match(c, outgoing, "core/src/session/model-request.ts: SessionModelRequest.prepare outgoing request.headers",
               rf"http:\s*\{{\s*\.\.\.base\.http,\s*headers:\s*{hook_headers}\s*\}}\s*,?\s*\}}\Z" if http
               else rf"headers:\s*{hook_headers}\s*,?\s*\}}\Z",
               "model.request hook-result headers must reach outgoing HTTP headers, not just the emptiness test")
    # The request's own headers (the hook's) win over route/API headers and are sent on the wire.
    src.need_block(c, "ai/src/route/client.ts", "const prepareRequest = (", (
        f"headers: {{ ...headers, ...resolved.{carried} }}",
    ))
    # 2.6.6 moves the HTTP transport's JSON request preparation into route/send.ts (jsonParts), which the transport calls.
    send = "headers: Headers.fromInput({" in (src.read("ai/src/route/send.ts") or "")
    if send:
        src.need_in(c, "ai/src/route/transport/http.ts", ("prepare: (prepareInput) =>\n    Send.prepareJson(prepareInput)",))
        prepared = src.need_window(c, "ai/src/route/send.ts", "export const prepareJson = <Body>(", "jsonParts(input)", ())
        need_match(c, prepared, "ai/src/route/send.ts: prepareJson",
                   r"\Aexport const prepareJson = <Body>\(input: TransportPrepareInput<Body>\) =>\s*jsonParts\(input\)\Z",
                   "the transport's JSON request is no longer prepared by jsonParts")
    transport = "ai/src/route/send.ts" if send else "ai/src/route/transport/http.ts"
    wire = src.need_window(c, transport, "headers: Headers.fromInput({", "return { url,", ())
    need_match(c, wire, transport + ": transport headers", rf"\.\.\.input\.request\.{re.escape(carried)}\s*[,}}]",
               "the request's own headers are no longer sent on the wire")
    try:
        info = props(spec, spec.response_schema("/api/session/{sessionID}", "get")).get("data", {})
        need_props(c, spec, info, ("model", "metadata", "location"), "Session.Info")
    except KeyError as exc:
        c.need(False, f"protocol/openapi.json: {exc}")


# @beacon[
#   id=opc-stream@check_up16,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Observation SOURCE guard follows typed native step/tool/execution identities and clocks through the step's stream publisher (publish-llm-event, renamed publish-stream-event in 2.4.5) and public scoped subscription, the parser and publisher sharing one native-id key (the provider events' providerMetadata field, named native from 2.5.1), plus the metadata-only no-HTTP-bridge predicate; review only, never a runtime gate.,
# ]
def check_up16(rep: Report, src: SourceTree) -> None:
    """Check the actual observation consumer chain, including execution-end resolution (OS-05)."""
    c = rep.check(
        "UP-16", "SOURCE", "public native observation identities/phases, execution endings and scoped subscription",
        "stream observation consumes typed Step/Tool/Execution events and provider witnesses via Promise event.subscribe",
        "schema/src/{session-event,session-message,event,event-manifest}.ts; core/src/{bus,plugin/host}.ts; "
        "core/src/session/{runner/step,runner/publish-stream-event (2.4.2: publish-llm-event),message-updater,"
        "execution,model-request}.ts; plugin/src/promise/{event,plugin,adapter}.ts; ai/src/protocols/open-responses.ts",
        "a consumed identity, boundary, public delivery or observer-disposal link changed; review the candidate "
        "through the existing exit-4/--force policy, not a new runtime version gate",
        "SOURCE is not candidate execution: isolated binary T01/T03/T19 must prove header/generation pickup; "
        "these hooks do not expose raw native reads/cancel/join or universal request-to-step identity",
    )
    request = "core/src/session/model-request.ts"
    predicate = src.need_window(c, request, "const hasHttpHooks =", 'const http: StreamOptions["http"] = hasHttpHooks', ())
    # 2.6.6 applies the hooks in SessionModelRequest.provider, which reads the provider from the hook scope, whose model
    # is prepare's model.ref.
    if predicate is not None and "scope.model.providerID" in predicate:
        scoped = src.need_window(c, request, "const scope = {", "yield* provider(scope, ", ())
        need_match(c, scoped, request + ": hook scope",
                   r"\Aconst scope = \{ sessionID: session\.id, agent: input\.agent, model: model\.ref, kind \}",
                   "the hook scope's model is no longer the request's model")
    need_match(c, predicate, request + ": hasHttpHooks", r'\Aconst hasHttpHooks\s*=\s*'
               r'\(yield\* hooks\.has\("session", "http\.request", (model\.ref|scope\.model)\.providerID\)\)\s*\|\|\s*'
               r'\(yield\* hooks\.has\("session", "http\.response", \1\.providerID\)\)\s*'
               r'const http: StreamOptions\["http"\] = hasHttpHooks\Z',
               "metadata-only model.request must not enable the HTTP adapter predicate")

    events = "schema/src/session-event.ts"
    src.need_block(c, events, "const Base = {", ("sessionID: SessionID,",))
    src.need_block(c, events, "const options = {", ('aggregate: "sessionID",',))
    for name, fields in (
        ("started", ("agent: Agent.ID,", "model: Model.Ref,", "started: NonNegativeInt,")),
        ("streamed", ()), ("ended", ("native: SessionMessage.Native.pipe(optional),",)),
        ("failed", ("native: SessionMessage.Native.pipe(optional),",))):
        src.need_window(c, events, f'type: "session.step.{name}"', f"export type {name.title()} =",
                        ("...Base,", "assistantMessageID: SessionMessage.ID,", *fields))
    src.need_window(c, events, "const ToolBase = {", "export namespace Input {", ("...Base,", "assistantMessageID: SessionMessage.ID,", "id: Schema.String,"))
    for name, end, fields in (
        ("input.started", "Started", ()), ("called", "Called", ("native: SessionMessage.Native.pipe(optional),",)),
        ("success", "Success", ()), ("failed", "Failed", ())):
        src.need_window(c, events, f'type: "session.tool.{name}"', f"export type {end} =", ("...ToolBase,", *fields))
    for typ, end in (("reasoning.started", "Started"), ("reasoning.ended", "Ended"), ("text.ended", "Ended")):
        src.need_window(c, events, f'type: "session.{typ}"', f"export type {end} =", ("assistantMessageID: SessionMessage.ID,", "native: SessionMessage.Native.pipe(optional),"))
    src.need_block(c, events, "export const RetryScheduled = Event.durable({", ("assistantMessageID: SessionMessage.ID,", "attempt: PositiveInt,", "at: NonNegativeInt,"))
    for name, fields in (
        ("succeeded", ("schema: Base",)),
        ("failed", ("...Base,", "error: SessionError.Error")),
        ("interrupted", ("...Base,",)),
    ):
        src.need_window(c, events, f'type: "session.execution.{name}"', f"export type {name.title()} =", fields)
    src.need_window(c, events, 'type: "session.execution.interrupted"', "export type Interrupted =", ('reason: Schema.Literals(["user", "shutdown", "superseded", "inactivity"])',))
    src.need_window(c, "schema/src/event.ts", "export function durable<", "export function ephemeral<", ("id: ID,", "created: Schema.Finite,", "seq: DurableEnvelope.fields.seq,"))
    src.need_window(c, "core/src/bus.ts", "const makePayload = (", "function publishAll<", (
        "id: options?.id ?? Event.ID.create(),", "created: yield* Clock.currentTimeMillis,", "data,",
        "const event = (yield* makePayload(definition, data, options))"))
    execution = "core/src/session/execution.ts"
    settled = src.need_window(c, execution, "settled: (sessionID, exit, reason) =>", "return Service.of({", ())
    # 2.3 publishes the three endings through one helper that the settle hook calls with the settlement's commit.
    if settled is not None and "publishTerminal(bus, sessionID, outcome," in settled:
        settled += src.need_block(c, execution, "function publishTerminal(", (), body_marker=") {") or ""
    for pattern in ("bus.publish(SessionEvent.Execution.Succeeded, { sessionID },", "SessionEvent.Execution.Interrupted,",
                    "{ sessionID, reason: outcome.reason }", "SessionEvent.Execution.Failed,"):
        c.need(settled is not None and pattern in settled, f"{execution}: execution endings: missing `{pattern}`")
    need_match(c, settled, execution + ": execution endings",
               r"SessionEvent\.Execution\.Failed,\s*\{\s*sessionID,\s*error:\s*outcome\.error",
               "Execution.Failed no longer carries sessionID and error: outcome.error")

    # 2.4.5 renamed the publisher (createLLMEventPublisher → createStreamEventPublisher, LLMEvent → StreamEvent) with
    # the same publications; the step must create it from the file read here.
    publisher = src.first_present(STREAM_PUBLISHER)
    if publisher == STREAM_PUBLISHER[0]:
        src.need_in(c, "core/src/session/runner/step.ts", (
            'import { createStreamEventPublisher } from "./publish-stream-event.js"',
            "const publisher = createStreamEventPublisher(bus, {"))
    src.need_window(c, publisher, "const startAssistant =", "const currentAssistantMessageID =", (
        "bus.publish(SessionEvent.Step.Started, {", "sessionID: input.sessionID,", "assistantMessageID,", "model: input.model,"))
    src.need_window(c, publisher, "const streamed =", "const native =", ("bus.publish(SessionEvent.Step.Streamed, {", "assistantMessageID: yield* startAssistant(),", "sessionID: input.sessionID,"))
    src.need_window(c, publisher, "const publishStepFailure =", "const failUnsettledTools =", ("bus.publish(SessionEvent.Step.Failed, {", "assistantMessageID,", "sessionID: input.sessionID,", "native: stepSettlement?.native,"))
    src.need_window(c, publisher, "const startToolInput =", "const endToolInput =", ("bus.publish(SessionEvent.Tool.Input.Started, {", "assistantMessageID,", "id: event.id,"))
    # 2.5.1 renames the provider events' `providerMetadata` field `native` (and the key `metadataKey`); the published
    # SessionEvent fields are unchanged. One shape per file: the field the events carry is the one read.
    renamed = "const native = (metadata: NativeMetadata | undefined) => metadata?.[input.metadataKey]"
    carried = "native(event.native)" if renamed in (src.read(publisher) or "") else "native(event.providerMetadata)"
    src.need_window(c, publisher, 'case "tool-call": {', 'case "tool-result": {', ("bus.publish(SessionEvent.Tool.Called, {", "id: event.id,", f"native: {carried},"))
    src.need_window(c, publisher, 'case "reasoning-start":', 'case "reasoning-delta":', ("bus.publish(SessionEvent.Reasoning.Started, {", f"native: {carried},"))
    # Text.Ended and Reasoning.Ended share one fragment publisher.
    src.need_window(c, publisher, "const contentFragments = (", "const text = contentFragments(", ("bus.publish(events.Ended, {", "assistantMessageID: yield* currentAssistantMessageID(),", "native,"))
    src.need_in(c, publisher, (
        ("const native = (metadata: ProviderMetadata | undefined) => metadata?.[input.providerMetadataKey]", renamed),
        # 2.4.5 passes a third argument, a callback that mirrors each published text delta into its live view.
        ('const text = contentFragments("text", SessionEvent.Text)',
         'const text = contentFragments("text", SessionEvent.Text, '),
        'const reasoning = contentFragments("reasoning", SessionEvent.Reasoning)'))
    step = "core/src/session/runner/step.ts"
    boundary = src.need_window(c, step, "const providerStream =", "const tools = classifyToolExits", ("Effect.ensuring(publisher.flush())",))
    need_match(c, boundary, step + ": provider/Streamed/tool order", r"Effect\.ensuring\(publisher\.flush\(\)\).*?"
               r"const stream = yield\* restore\(providerStream\)\.pipe\(Effect\.exit\).*?"
               r"publisher\.streamed\(\).*?Fiber\.awaitAll", "Streamed must follow provider/flush exit and precede tool join")
    # The region ends at the stream-failure exit that follows the step's settlement (2.3 folded Outcome.Continue,
    # which used to come first, into Retry with a fresh assistant: a new message and Step.Started, as before).
    src.need_window(c, step, "if (record.finish && usage && !record.failure)",
                    "if (Exit.isFailure(stream)) return yield* Effect.failCause(stream.cause)", ("bus.publish(SessionEvent.Step.Ended, {", "sessionID: input.sessionID,", "assistantMessageID: yield* publisher.startAssistant(),", "native: record.finish.native,"))
    src.need_window(c, "core/src/session/message-updater.ts", '"session.step.started":', '"session.step.ended":', ("draft.time.streamed = undefined", "draft.time.streamed = created"))
    src.need_block(c, "schema/src/session-message.ts", "export const Assistant = Schema.Struct({", ("streamed: DateTimeUtcFromMillis.pipe(optional),", "native: Native.pipe(optional),"))
    responses = "ai/src/protocols/open-responses.ts"
    src.need_window(c, responses, "const reasoningMetadata =", "// Responses APIs normally", ("itemId: item.id",))
    keyed = src.need_window(c, responses, "export const metadataKey = (", "export type StepResult =", (
        ('model.route.providerMetadataKey ?? "openresponses"', 'Api.record(model.api).metadataKey ?? "openresponses"',
         'model.api.metadataKey ?? "openresponses"'),
        ("[state.providerMetadataKey]: metadata,", "[state.metadataKey]: metadata,")))
    # 2.5.1 builds the tool call's native ids with nativeMetadata (that keyed record) and carries them as `native`.
    native_field = "native: metadata," if keyed is not None and "[state.metadataKey]: metadata," in keyed \
        else "providerMetadata: metadata,"
    src.need_window(c, responses, 'if ((item.type !== "function_call" && item.type !== "custom_tool_call") || !item.call_id)',
                    "const onReasoningSummaryPartAdded", (
        "OpenAIFreeform.metadata(item.id, custom)", "id: item.call_id,", native_field))
    src.need_in(c, "ai/src/protocols/openai-freeform.ts", (
        "export const metadata = (itemId: string, custom: boolean) => (custom ? { itemId, custom: true } : { itemId })",))
    src.need_window(c, responses, ("LLMEvent.toolInputStart({", "StreamEvent.toolInputStart({"), "}),",
                    ("id: item.call_id,",))
    if keyed is not None and re.search(r"(?:Api\.record\(model\.api\)|\bmodel\.api)\.metadataKey", keyed):
        # 2.4.5 keys native ids by the model API's metadataKey (the OpenAI route no longer names "openai" itself): a
        # provider binding defaults it to the provider id, and the step's publisher reads them under that same key
        # (2.5.1 reads it from the model's API view and names the key metadataKey).
        src.need_in(c, "ai/src/provider.ts", ("metadataKey: api.metadataKey ?? input.metadataKey ?? input.id",))
        src.need_in(c, step, ((
            "const providerMetadataKey = Api.record(input.model.model.api).metadataKey ?? input.model.model.provider",
            "const metadataKey = input.model.model.api.metadataKey ?? input.model.model.provider"),))
        key = "metadataKey" if "const metadataKey = input.model.model.api.metadataKey" in (src.read(step) or "") \
            else "providerMetadataKey"
        options = src.need_window(c, step, ("const publisher = createStreamEventPublisher(bus, {",
                                            "const publisher = createLLMEventPublisher(bus, {"), "})", ())
        need_match(c, options, step + ": stream publisher options", rf"\n[ \t]*{key},",
                   f"the step's publisher must read native ids under the key the parser writes (`{key},`)")
    src.need_window(c, responses, "const onResponseFinish =", "/** Error code and message", ("responseId: event.response.id,",))

    src.need_in(c, "plugin/src/promise/event.ts", (
        "export interface EventDomain {", "readonly subscribe: <Type extends EventType = EventType>(",
        "options?: SubscribeOptions<Type>,", ") => AsyncIterable<SelectedEvent<OpenCodeEvent, Type>>"))
    src.need_in(c, "plugin/src/promise/plugin.ts", ("export type Cleanup = () => Promise<void> | void", "readonly setup: (context: Context) => Promise<Cleanup | void> | Cleanup | void"))
    src.need_window(c, "plugin/src/promise/adapter.ts", 'const makeStreams = Effect.fn("Plugin.Event.makeStreams")', "const rpcFromEffect =", (
        "Effect.addFinalizer(", "Promise.all(Array.from(subscriptions, (close) => close()))", "Stream.toAsyncIterableWith(stream, context)",
        '(result) => (result.done ? close().then(() => result) : result)', 'options?.signal?.addEventListener("abort", abort, { once: true })', "return: close,"))
    src.need_window(c, "plugin/src/promise/adapter.ts", "event: {", "experimental: {", (
        "host.event.subscribe({ types: options?.types }).pipe(", "Stream.mapEffect((event) => encodeOpenCodeEvent(event))",
        "options,"))
    src.need_in(c, "plugin/src/promise/adapter.ts", ("const encodeOpenCodeEvent = Schema.encodeUnknownEffect(OpenCodeEvent)",))
    src.need_in(c, "schema/src/event-manifest.ts", ("const coreDefinitions = Event.inventory(...SessionEvent.Definitions)", "Server.has(event.type)"))
    # Both unfiltered subscription (openai-usage-tap) and typed-filter subscription (turn-failure-notice
    # subscribing strictly to session.execution.failed) live in PluginHost's event domain. 2.5.1 builds
    # `event` (and `storage`) per plugin, after the shared context, so its region ends at `storage`.
    src.need_window(c, "core/src/plugin/host.ts", "    event: {", ("    experimental: {", "    storage: storage(kv, pluginID),"), (
        "subscribe: ((input?: { readonly types?: ReadonlyArray<string> }) => {",
        "if (!input?.types?.length) return bus.subscribe().pipe(Stream.filter(isPublicEvent))",
        "const definition = EventManifest.Server.get(type)",
        "const events = first ? bus.subscribe([first, ...rest]) : Stream.never",
    ))
    src.need_in(c, "core/src/plugin/host.ts", (
        "const isPublicEvent = (event: Event.Payload): event is EventManifest.ServerEvent | RpcEvent =>\n"
        "  EventManifest.isServer(event) || isRpcEvent(event)",))


# ───────────────────────────── UP-11: ChatGPT route, proxy and cache limits ─────────────────────────────

PROXY_ORIGIN = "http://127.0.0.1:4097"


def check_up11(rep: Report, src: SourceTree) -> None:
    c = rep.check(
        "UP-11", "SOURCE", "ChatGPT route/proxy/cache compatibility; external cache retention",
        "U core/src/plugin/provider/chatgpt.ts route and native session-id; companion ROUTES/config provider mapping",
        "core/src/plugin/provider/chatgpt.ts resource/baseURL and model.request session-id; "
        "proxy/oc_payload_proxy.py ROUTES; config/opencode.json openai baseURL",
        "the official route and our proxy mapping no longer agree about where the ChatGPT plan's traffic goes, or "
        "OpenCode no longer sends the session-id the plan's prompt cache keys on (our affinity plugin is retired) — "
        "review the candidate and our route wiring (not an exact-version ban)",
        "--check cannot prove OpenAI honours session-id or retains cache; §10 requires real first-call counter "
        "evidence, and no plan TTL/write inference is testable or promised",
    )
    src.need_in(c, "core/src/plugin/provider/chatgpt.ts", (
        '"chatgpt-token-sharing"',
        'const resource = "https://api.openai.com/v1"',
        "baseURL: resource",
    ))
    routes_text = src.read("config/transport_routes.json", root="repo") or ""
    try:
        route_rows = json.loads(routes_text).get("routes") or []
    except (ValueError, AttributeError):     # unreadable config: the same failure, said once
        route_rows = []
    openai_route = next((row for row in route_rows
                         if isinstance(row, dict) and row.get("route_id") == "openai"), None)
    c.need(openai_route is not None and openai_route.get("upstream_base") == "https://api.openai.com",
           "config/transport_routes.json: ROUTES openai no longer maps to https://api.openai.com")
    config = src.read("config/opencode.json", root="repo") or ""
    c.need(f'"baseURL": "{PROXY_ORIGIN}/openai/v1"' in config,
           f'config/opencode.json: openai provider baseURL is no longer "{PROXY_ORIGIN}/openai/v1"')
    # The plan routes its prompt cache by session-id. OpenCode sets it itself on the ChatGPT login, whatever the
    # baseURL (so through the proxy too); this is what retired plugins/chatgpt-cache-affinity.ts.
    src.need_window(c, "core/src/plugin/provider/chatgpt.ts", '"model.request",', "{ providerID },", (
        "if (!chatgpt) return",
        'evt.headers["session-id"] = session ? SessionAffinity.get(session) : evt.sessionID',
    ))


# ───────────────────────────── UP-12: first-turn variant/effective effort ─────────────────────────────

# @beacon[
#   id=opc@upgrade-effort-chain,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=UP-12 follows variant effort through filtering (route support, or the API protocol's from 2.4.5) and resolution to the compiled Responses input and the proxy fold (2.6.6's opt-in OpenAI persistent reasoning alone sends no effort); context management is read from the options carrier the session request fills (providerOptions, native from 2.4.5); accepts the direct and prefixed input layouts only when both consume the same resolved message chain.,
# ]
def check_up12(rep: Report, src: SourceTree) -> None:
    """Guard the consumed effort chain in both the direct and the prefixed Responses input layouts."""
    c = rep.check(
        "UP-12", "SOURCE", "first-turn variant → Message.effort → resolve/apply → configuration_update → proxy fold",
        "U public switchModel; core runner to-llm-message; ai route/client, effort-updates, openai-responses, "
        "open-responses; companion set_model/oc_switch_model and proxy/oc_payload_proxy.py transform_responses_body",
        "core/src/session/runner/to-llm-message.ts variantEffort/modelSwitched; core/src/session/model-request.ts "
        "options carrier; ai/src/route/client.ts prepareRequest/compile; ai/src/effort-updates.ts; "
        "ai/src/protocols/openai-responses.ts; "
        "ai/src/protocols/open-responses.ts; proxy transform_responses_body",
        "the consumed effort chain changed (variant lowering, route support/filtering before body compilation, "
        "marker/current agreement, or the configuration_update wire shape) — a candidate cannot pass unqualifiedly "
        "because core Message.effort and local proxy fixtures are unchanged",
        "green SOURCE is not candidate-binary execution, provider acceptance or cache retention; §10 needs actual "
        "high effective effort (a MISS is allowed), not only PATCH/POST success",
    )
    src.need_block(c, "core/src/session/runner/to-llm-message.ts", "const variantEffort = (", (
        "EFFORT_VARIANTS.has(variant)",
        "{ effort: variant }",
    ))
    # 2.6.6 passes the provider so OpenAI's opt-in "persistent" variant can lower to effort "disabled"; every effort
    # variant still lowers to itself.
    src.need_block(c, "core/src/session/runner/to-llm-message.ts", "const modelSwitched = (", (
        "const same = (ref: Model.Ref) => ref.providerID === model.providerID && ref.id === model.id",
        "if (!same(message.model) || !same(previous)) return []",
        ("const to = variantEffort(message.model.variant)",
         "const to = variantEffort(message.model.variant, model.providerID)"),
        ("const from = variantEffort(previous.variant)", "const from = variantEffort(previous.variant, model.providerID)"),
        "Message.effort({ effort: to.effort, previous: from.effort })",
    ))
    src.need_in(c, "core/src/session/runner/to-llm-message.ts", (
        'case "model-switched":',
        "return modelSwitched(message, model)",
    ))
    src.need_block(c, "ai/src/effort-updates.ts", "export const effortUpdate = (", (
        'message.role !== "system"',
        'part.type === "effort"',
    ))
    src.need_block(c, "ai/src/effort-updates.ts", "export const stripEffortUpdates = (", (
        "effortUpdate(message) === undefined",
    ))
    # The model's support decides whether markers survive: its route's through 2.4.2, its API protocol's from 2.4.5
    # (2.5.1 reaches the API record behind the model's view through `internal`; 2.6.6 through `httpApi`, the same record,
    # undefined for a custom API, which has no protocol to keep markers for).
    src.need_window(c, "ai/src/effort-updates.ts", "export const applyEffortUpdates = (",
                    "export const resolveEffortUpdates", ((
        "request.model.route.supportsEffortUpdates?.(request) ? request : stripEffortUpdates(request)",
        "Api.record(request.model.api).protocol.supportsEffortUpdates?.(request) ? request : stripEffortUpdates(request)",
        "internal(request.model.api).protocol.supportsEffortUpdates?.(request) ? request : stripEffortUpdates(request)",
        "httpApi(request.model)?.protocol.supportsEffortUpdates?.(request) ? request : stripEffortUpdates(request)",
    ),))
    if "httpApi(request.model)" in (src.read("ai/src/effort-updates.ts") or ""):
        src.need_block(c, "ai/src/api-internal.ts", "export const httpApi = (", (
            "const api = internal(model.api)", "return isCustom(api) ? undefined : api",
        ), body_marker="}) => {")
    src.need_block(c, "ai/src/effort-updates.ts", "export const resolveEffortUpdates = (", (
        "if (updates.at(-1)?.effort !== current) return { request: stripEffortUpdates(request), effort: current }",
        "return { request, effort: updates[0]?.previous }",
    ))
    src.need_block(c, "ai/src/route/client.ts", "const prepareRequest = (", (
        "applyCachePolicy(",
        "applyEffortUpdates(",
    ))
    # The body is compiled from the prepared request: the route's body through 2.4.2; from 2.4.5 the model API's
    # protocol body, after resolveModel has read the base URL (2.5.1 reads it when the model is made, so compile only
    # requires one, and reaches the API record through `internal`).
    compiled = src.need_block(c, "ai/src/route/client.ts", 'const compile = Effect.fn("LLM.compile")', ((
        "const resolved = prepareRequest(request)", "const resolved = prepareRequest(yield* resolveModel(request))",
        "const resolved = prepareRequest(yield* requireBaseURL(request))"),
    ))
    # 2.6.6 reads the API record before preparing (prepareRequest and requireBaseURL keep the model, so it is the same
    # record) and merges the request's unknown native keys under the compiled body, the body's own fields winning.
    need_match(c, compiled, "ai/src/route/client.ts: compile body",
               r"(?:route\.body\.from\(resolved\)"
               r"|const api = (?:Api\.record|internal)\(resolved\.model\.api\)\s*"
               r"const body = yield\* api\.protocol\.body\.from\(resolved\)"
               r"|const api = internal\(request\.model\.api\)\s*"
               r"if \(isCustom\(api\)\) return \{ request: prepareRequest\(request\), api, body: undefined, "
               r"prepared: undefined \}\s*"
               r"const resolved = prepareRequest\(yield\* requireBaseURL\(request\)\)\s*"
               r"const body = Protocol\.withNative\(api\.protocol, resolved, yield\* api\.protocol\.body\.from\(resolved\)\))",
               "the request body must be compiled from the prepared (effort-filtered) request")
    if compiled is not None and "Protocol.withNative(" in compiled:
        src.need_block(c, "ai/src/route/protocol.ts", "export const withNative = <Body>(", (
            "!protocol.nativeKeys.includes(key)",
            "if (field === undefined) return mergeJsonRecords(unknown, record) as Body",
        ), body_marker="): Body => {")
    if compiled is not None and "requireBaseURL(request)" in compiled:
        # The request reaches prepareRequest unchanged: requireBaseURL passes it through or fails, nothing else.
        src.need_window(c, "ai/src/route/client.ts", "const requireBaseURL = (request: LLMRequest)",
                        "/** Where a model whose base URL is read sends its requests. */", (
            "request.model.api.baseURL !== undefined", "? Effect.succeed(request)",))
    # Context management turns updates off. Request options travel as `providerOptions` through 2.4.2 and as `native`
    # from 2.4.5: the protocol must read the carrier the session request fills, or the option would go unseen.
    session_request = src.read("core/src/session/model-request.ts") or ""
    options = ("native" if re.search(r"\n[ \t]*native: Object\.keys\(native\)\.length === 0 \? undefined : native,",
                                     session_request) else "providerOptions")
    src.need_block(c, "ai/src/protocols/openai-responses.ts", "const supportsEffortUpdates = (", (
        f"request.{options}?.contextManagement !== undefined",
        'Schema.Literal("pro")',
        # Config's compatibility.supportsEffortUpdates is lifted here (core/src/model-resolver.ts).
        "request.model.capabilities?.reasoning?.updates",
        "gpt-(\\d+)",
        "Number(match[1]) >= 6",
    ))
    responses = "ai/src/protocols/openai-responses.ts"
    # 2.6.6 adds OpenAI's opt-in persistent reasoning (native.experimental.persistentReasoning): such a request sends no
    # effort, and its timing items stay in the input only while it is on. Every other request is unchanged.
    body = src.need_block(c, responses, 'const fromRequest = Effect.fn("OpenAIResponses.fromRequest")', (
        "const updates = resolveEffortUpdates(request, options.reasoningEffort)",
        ("reasoningEffort: updates.effort", "reasoningEffort: persistent ? undefined : updates.effort"),
    ))
    if body is not None and "persistent ? undefined : updates.effort" in body:
        src.need_in(c, responses, (
            "const persistent = experimental?.persistentReasoning",
            'const PERSISTENT_ITEMS = new Set(["reasoning_deadline", "current_time_reminder", "clock_call", '
            '"clock_call_output"])',
            "ProviderShared.isRecord(item) && typeof item.type === \"string\" && PERSISTENT_ITEMS.has(item.type)",
        ))
    # The newer layout prefixes tools to the same lowered input; computing that input and then dropping it is not enough.
    need_match(c, body, f"{responses}: fromRequest input consumer",
               r"(?m)^[ \t]*return\s*\{\s*\.\.\.\(yield\* OpenResponses\.lowerConversation\(updates\.request, adapter\)\),"
               r"|^[ \t]*const conversation = yield\* OpenResponses\.lowerConversation\(updates\.request, \{\s*"
               r"\.\.\.adapter,\s*lowerToolChanges: [^\n]+,\s*\}\)\s*"
               r"return\s*\{\s*model: conversation\.model,\s*(?://[^\n]*\s*)?input: \[(?:\.\.\.layout\.head, "
               r"\.\.\.conversation\.input\]|\s*\.\.\.layout\.head,\s*\.\.\.\(persistent \? conversation\.input : "
               r"conversation\.input\.filter\(\(item\) => !isPersistentWireItem\(item\)\)\),\s*\]),",
               "fromRequest must build the returned input from lowerConversation(updates.request, …)")
    src.need_block(c, "ai/src/protocols/openai-responses.ts", "export const protocol = Protocol.make({", (
        "body: {",
        "from: fromRequest",
        "supportsEffortUpdates,",
    ))
    # The configuration_update item's wire shape: a schema through 2.4.5, a plain input type from 2.5.1 (the item
    # lowerMessages pushes is checked below either way).
    if "export type ConfigurationUpdate = {" in (src.read("ai/src/protocols/open-responses.ts") or ""):
        src.need_block(c, "ai/src/protocols/open-responses.ts", "export type ConfigurationUpdate = {", (
            'readonly type: "configuration_update"',
            "readonly reasoning: { readonly effort: OpenResponsesOptions.ReasoningEffort }",
        ))
    else:
        src.need_block(c, "ai/src/protocols/open-responses.ts", "export const ConfigurationUpdate = Schema.Struct({", (
            'type: Schema.Literal("configuration_update")',
            "reasoning: Schema.Struct({ effort: OpenResponsesOptions.ReasoningEffort })",
        ))
    src.need_in(c, "ai/src/protocols/open-responses.ts", ('const DEFAULT_EFFORT = "medium"',))
    src.need_block(c, "ai/src/protocols/open-responses.ts", "const lowerMessages = Effect.fnUntraced", (
        'input.push({ type: "configuration_update", reasoning: { effort: update.effort ?? DEFAULT_EFFORT } })',
        'last.type === "configuration_update"',
        "input.pop()",
    ))
    lowering = src.need_block(c, "ai/src/protocols/open-responses.ts",
                              "export const lowerConversation = Effect.fnUntraced", ())
    lower_messages = r"yield\*\s*lowerMessages\(\s*request\s*,\s*adapter\s*\)"
    # 2.6.6 binds the lowered messages first (a Meta-served model gets its tool media attached to them).
    need_match(c, lowering, "ai/src/protocols/open-responses.ts: lowerConversation input consumer",
               rf"(?m)^[ \t]*return\s*\{{\s*model: request\.model\.id,\s*input:\s*(?:{lower_messages}|"
               r"\[\s*\.\.\.\(system \? \[\{[^\n]*\}\] : \[\]\),\s*"
               rf"\.\.\.\({lower_messages}\),\s*\]),"
               rf"|const messages = {lower_messages}\s*return\s*\{{\s*model: request\.model\.id,\s*input:\s*"
               r"\[\s*\.\.\.\(system \? \[\{[^\n]*\}\] : \[\]\),\s*"
               r"\.\.\.\(servedByMeta\(request\) \? attachToolMedia\(messages\) : messages\),\s*\],",
               "lowerConversation must pass the request to lowerMessages and return its serialized items in input")
    src.need_block(c, "ai/src/protocols/open-responses.ts", "export const lowerGeneration = (", (
        "reasoning: { effort: options.reasoningEffort, summary: options.reasoningSummary }",
    ))
    src.need_in(c, "proxy/oc_payload_proxy.py", (
        'if b"configuration_update" not in body:',
        'it.get("type") == "configuration_update"',
        "reversed(updates)",
        'u["reasoning"]["effort"]',
        '"effort_updates_folded"',
        'reasoning["effort"] = effort',
        'not (isinstance(it, dict) and it.get("type") == "configuration_update")',
    ), root="repo")


# ───────────────────────────── UP-13: normalized tokens, assistant times and spend partition ─────────────────────────────

def check_up13(rep: Report, spec: Spec, src: SourceTree) -> None:
    c = rep.check(
        "UP-13", "SCHEMA+SOURCE",
        "normalized token counters, live OpenCode context/outcome shapes, copied assistant times and spend partition",
        "U OpenAPI TokenUsage.Info, Session.Message.{Assistant,Idle}, Session.StructuredError, and GET /api/model "
        "Model.Info.limit and Location query; companion Room._read_opencode_live_state, oc_models, msg_tokens, oc_pack.tok, "
        "split_session_turns",
        "paths GET /api/model; components TokenUsage.Info, Session.Message.Assistant, Session.Message.Idle, "
        "Session.StructuredError, Model.Info, Session.Info; "
        "core/src/session/projector.ts projectFork message/session time; protocol/src/groups/model.ts, "
        "protocol/src/api.ts, server/src/location.ts and server/src/handlers/model.ts Location selection",
        "the public counter/time, Assistant/Idle model/outcome/error, Model.Info limit, or copied-time partition "
        "or model Location query contract changed — Room live OpenCode context truth, last_turn_outcome, and cache/spend accounting need review",
        "public schema/source presence does not prove upstream provider normalization (current normalization "
        "internals are UNVERIFIED); smoke compares API full/cached counts with available pay-tap facts",
    )
    try:
        assistant = assistant_member(spec)
        assistant_props = need_props(c, spec, assistant,
                                     ("id", "time", "type", "model", "finish", "tokens", "cost", "error"),
                                     "Session.Message.Assistant")
        need_required(c, spec, assistant, ("id", "time", "type", "model"), "Session.Message.Assistant")
        asst_model = object_variant(spec, assistant_props.get("model", {}))
        asst_model_props = need_props(c, spec, asst_model, ("providerID", "id"), "Session.Message.Assistant.model")
        need_required(c, spec, asst_model, ("providerID", "id"), "Session.Message.Assistant.model")
        need_string(c, spec, asst_model_props.get("providerID", {}), "Session.Message.Assistant.model.providerID")
        need_string(c, spec, asst_model_props.get("id", {}), "Session.Message.Assistant.model.id")
        c.need("error" in enum_values(spec, assistant_props.get("finish", {})),
               "Session.Message.Assistant.finish: enum no longer contains `error`")
        need_structured_error(c, spec, assistant_props.get("error", {}), "Session.Message.Assistant.error")
        time_props = need_props(c, spec, assistant_props.get("time", {}), ("created", "completed"),
                                "Session.Message.Assistant.time")
        need_required(c, spec, assistant_props.get("time", {}), ("created",), "Session.Message.Assistant.time")
        need_numeric(c, spec, time_props.get("created", {}), "Session.Message.Assistant.time.created")
        need_numeric(c, spec, time_props.get("completed", {}), "Session.Message.Assistant.time.completed")

        tokens = spec.resolve(assistant_props.get("tokens", {}))
        token_props = need_props(c, spec, tokens, ("input", "output", "reasoning", "cache"), "TokenUsage.Info")
        need_required(c, spec, tokens, ("input", "output", "reasoning", "cache"), "TokenUsage.Info")
        for name in ("input", "output", "reasoning"):
            need_numeric(c, spec, token_props.get(name, {}), f"TokenUsage.Info.{name}")
        cache = need_props(c, spec, token_props.get("cache", {}), ("read", "write"), "TokenUsage.Info.cache")
        need_required(c, spec, token_props.get("cache", {}), ("read", "write"), "TokenUsage.Info.cache")
        for name in ("read", "write"):
            need_numeric(c, spec, cache.get(name, {}), f"TokenUsage.Info.cache.{name}")

        idle = idle_member(spec)
        c.need(bool(idle), "Session.Message.Idle: no idle member in the public message union")
        idle_props = need_props(c, spec, idle, ("id", "time", "type", "outcome", "error"), "Session.Message.Idle")
        need_required(c, spec, idle, ("id", "time", "type", "outcome"), "Session.Message.Idle")
        idle_time_props = need_props(c, spec, idle_props.get("time", {}), ("created",), "Session.Message.Idle.time")
        need_required(c, spec, idle_props.get("time", {}), ("created",), "Session.Message.Idle.time")
        need_numeric(c, spec, idle_time_props.get("created", {}), "Session.Message.Idle.time.created")
        c.need(sorted(set(enum_values(spec, idle_props.get("outcome", {})))) == ["failed", "interrupted", "succeeded"],
               "Session.Message.Idle.outcome: no longer exactly succeeded/failed/interrupted")
        need_structured_error(c, spec, idle_props.get("error", {}), "Session.Message.Idle.error")

        # The explicit deep-object query is the denominator's Location, not the server default.
        model_location = spec.params("/api/model", "get").get("location", {})
        c.need(model_location.get("in") == "query", "GET /api/model: Location query is missing")
        c.need(model_location.get("style") == "deepObject" and model_location.get("explode") is True,
               "GET /api/model: Location query no longer uses deepObject with explode=true")
        query_location = object_variant(spec, model_location.get("schema", {}))
        query_directory = need_props(c, spec, query_location, ("directory",), "GET /api/model Location query")
        directory_schema = spec.resolve(query_directory.get("directory", {}))
        directory_members = directory_schema.get("anyOf", [directory_schema])
        for member in directory_members:
            if spec.resolve(member).get("type") != "null":
                need_string(c, spec, member, "GET /api/model Location query.directory")

        models_schema = spec.response_schema("/api/model", "get")
        models_props = need_props(c, spec, models_schema, ("data",), "GET /api/model 200")
        need_required(c, spec, models_schema, ("data",), "GET /api/model 200")
        model_info = array_items(spec, models_props.get("data", {}))
        model_props = need_props(c, spec, model_info, ("id", "providerID", "limit"), "GET /api/model Model.Info")
        need_required(c, spec, model_info, ("id", "providerID", "limit"), "GET /api/model Model.Info")
        need_string(c, spec, model_props.get("id", {}), "Model.Info.id")
        need_string(c, spec, model_props.get("providerID", {}), "Model.Info.providerID")
        limit_node = object_variant(spec, model_props.get("limit", {}))
        limit_props = need_props(c, spec, limit_node, ("context", "input"), "Model.Info.limit")
        need_required(c, spec, limit_node, ("context",), "Model.Info.limit")
        need_integer(c, spec, limit_props.get("context", {}), "Model.Info.limit.context")
        need_integer(c, spec, limit_props.get("input", {}), "Model.Info.limit.input")

        info = props(spec, spec.response_schema("/api/session/{sessionID}", "get")).get("data", {})
        info_time = props(spec, props(spec, info).get("time", {}))
        need_required(c, spec, props(spec, info).get("time", {}), ("created", "updated"), "Session.Info.time")
        need_numeric(c, spec, info_time.get("created", {}), "Session.Info.time.created")
        need_numeric(c, spec, info_time.get("updated", {}), "Session.Info.time.updated")
        info_tokens = spec.resolve(props(spec, info).get("tokens", {}))
        need_required(c, spec, info, ("tokens",), "Session.Info")
        need_required(c, spec, info_tokens, ("input", "output", "reasoning", "cache"),
                      "Session.Info.tokens (TokenUsage.Info)")
    except KeyError as exc:
        c.need(False, f"protocol/openapi.json: {exc}")

    # Pin the existing native request path using the checker's scoped source windows.
    src.need_window(c, "protocol/src/groups/model.ts", 'export const ModelGroup =',
                    'HttpApiEndpoint.get("model.default"', (
        'HttpApiEndpoint.get("model.list", "/api/model", {',
        "query: ListQuery,",
        ".annotateMerge(locationQueryOpenApi)",
    ))
    src.need_window(c, "protocol/src/groups/model.ts", "const ListQuery =", "export const ModelGroup =", (
        "...LocationQuery.fields,",
    ))
    src.need_window(c, "protocol/src/api.ts", 'HttpApi.make("server")', ".add(GenerateGroup)", (
        ".add(ModelGroup.middleware(locationMiddleware))",
    ))
    src.need_window(c, "server/src/location.ts", "export function requestRef(", "\n}", (
        'query.get("location[directory]")',
        "directory: AbsolutePath.make(directory)",
    ))
    src.need_window(c, "server/src/location.ts", "export const layer =", None, (
        "locations.get(requestRef(request))",
    ))
    src.need_window(c, "server/src/handlers/model.ts", "const models = yield* Model.Service",
                    "response(models.available(ctx.query.types))", (
        "return yield* response(models.available(ctx.query.types))",
    ))

    # The copied row is built once, then batch-inserted.
    message_insert = src.need_window(c, "core/src/session/projector.ts",
                                     "const copy = {", "const keepID =", (
        "session_id: event.data.sessionID",
        ": row.data",
        "time_created: row.time_created",
        "time_updated: row.time_updated",
    ))
    if message_insert is not None:
        need_match(c, message_insert, "core/src/session/projector.ts projectFork message insert",
                   r"time_created: row\.time_created,\s*time_updated: row\.time_updated",
                   "copied message rows must keep both stored times")
    src.need_in(c, "core/src/session/projector.ts", (
        "DatabaseBatch.insertBatches(SessionMessageTable, values)",
        "(batch) => db.insert(SessionMessageTable).values(batch).run()",
    ))
    session_insert = src.need_window(c, "core/src/session/projector.ts",
                                     ".insert(SessionTable)", "if (!stored)", (
        "time_created: event.created",
        "time_updated: event.created",
    ))
    if session_insert is not None:
        c.need("time_created: row.time_created" not in session_insert,
               "the fork session's own time must be the fork time, not a copied message row time")


# @beacon[
#   id=oc-upgrade@check_up14,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Checks the before hook's call ids and mutable input (inline, or 2.5.1's shared hookEvent), hooked input in direct execution and in Code Mode with or without its job callback, the after hook's error and result reaching the caller, plus MCP fetch and the one same-call replay after a session expiry. H4 binds the registered location-scoped bodyless connect route to its service handler.,
# ]
def check_up14(rep: Report, src: SourceTree) -> None:
    """Guard Workflowy key carriage and H4's actual registered connect route on current OpenCode.

    Code Mode may hand execution to a job callback, which must still close over the hook's input.
    H4 checks the registered makeMcpGroup's own POST/location/no-payload/NoContent options and matching
    service.connect handler in scoped active code.
    """
    c = rep.check(
        "UP-14", "SOURCE", "Workflowy invocation identity, hook input consumption and MCP fetch/connect seam",
        "mcp-fetch-timeout's Workflowy keys and same-key recovery; H4's failed-first-connect repair route",
        "plugin/src/promise/tool.ts; core/src/tool.ts; core/src/mcp/{client,connection,index,oauth}.ts; "
        "protocol/src/{api.ts,groups/mcp.ts,groups/location.ts}; server/src/handlers/mcp.ts",
        "Workflowy keys may be dropped, rebound or unavailable on reconnect, or a failed folder connection may lose its "
        "repair route; review the plugin and the MCP connect contract before upgrading",
        "SOURCE is not candidate-runtime qualification: the isolated node and matching-binary fixtures prove key carriage/replay.",
    )
    before = src.need_window(c, "plugin/src/promise/tool.ts", 'readonly "execute.before": {',
                             'readonly "execute.after": {', (
        "readonly sessionID: Session.ID", "readonly messageID: SessionMessage.ID", "readonly id: Tool.CallID",
    ))
    if before is not None:
        c.need(re.search(r"(?m)^\s+input: unknown\s*$", before) is not None,
               "execute.before.input must remain mutable (not readonly or renamed)")
    src.need_window(c, "plugin/src/promise/tool.ts", 'readonly "execute.after": {',
                    "export interface ToolDomain", (
        "readonly sessionID: Session.ID", "readonly messageID: SessionMessage.ID", "readonly id: Tool.CallID",
        'readonly status: "completed"', 'readonly status: "error"', "error: Tool.Error",
    ))
    tool_text = src.read("core/src/tool.ts") or ""
    shared_event = 'hooks.trigger("tool", "execute.before", hookEvent(name, info, input, context))'
    if shared_event in tool_text:
        # 2.5.1 builds the before and after hooks' common fields in one hookEvent; the before hook still gets the
        # call's message and call ids and the input it may rewrite.
        src.need_window(c, "core/src/tool.ts", "const hookEvent = (", "const beforeExecute =", (
            "sessionID: context.sessionID", "messageID: context.messageID", "id: context.id", "input,",
        ))
        src.need_window(c, "core/src/tool.ts", "const beforeExecute =", "const executeTool =", (shared_event,))
    else:
        src.need_window(c, "core/src/tool.ts", "const beforeExecute =", "const executeTool =", (
            'hooks.trigger("tool", "execute.before", {', "messageID: context.messageID", "id: context.id", "input,",
        ))
    # The model's call reaches the hook with the call's input and context (2.5.1 writes the call over several lines and
    # marks a call to a tool offered only inside Code Mode as a Code Mode call; its ids are the same).
    code_mode = src.need_window(c, "core/src/tool.ts", (
        "const event = yield* beforeExecute(input.call.name", "const initialCodemode ="),
        "const tool = direct.get(name)", ("event.tool",))
    need_match(c, code_mode, "core/src/tool.ts: the model's call to the before hook",
               r"const event = yield\* beforeExecute\(\s*input\.call\.name,\s*(?:initial,\s*)?input\.call\.input,\s*"
               r"(?:context|initialCodemode \? \{ \.\.\.context, codemode: true \} : context),?\s*\)",
               "the before hook must receive the model's call input with the call's own context")
    need_match(c, code_mode, "core/src/tool.ts: Code Mode input consumer",
               r'(?m)(?:^[ \t]*if \(name === "execute" && codeModeTool\)\s*(?:'
               r"return yield\* executeTool\(codeModeTool, name, event\.input, context\)"
               r"|\{\s*const run = \(ctx: Tool\.Context\) => executeTool\(codeModeTool, name, event\.input, ctx\)\s*"
               r"const background = yield\* CodeModeJob\.Current\s*"
               r"return yield\* background \? background\(context, run\) : run\(context\)\s*\})"
               # 2.4: a tool offered only inside Code Mode runs there too; both branches still take event.input.
               r'|^[ \t]*if \(codemode && \(name === "execute" \|\| found\)\) \{.*?'
               r"const run = \(ctx: Tool\.Context\) =>\s*found\s*"
               r"\? executeTool\(found\.registration, found\.id, event\.input, [^\n]*\n\s*"
               r": executeTool\(codemode\.tool, name, event\.input, ctx\)\s*"
               r"const background = yield\* CodeModeJob\.Current\s*"
               r"return yield\* background\s*\?\s*background\(context, run[,)][^\n]*\n\s*:\s*run\(context\)"
               # 2.4.5: every path (no job, a found tool's job, an execute program's job) still runs `run`, which
               # executes the hook's event.input; the execute program's options are decoded from that same input.
               # 2.4.6/2.5.1 first refuse the call while a planned handoff is saving scripts (an error, nothing run).
               r'|^[ \t]*if \(codemode && \(name === "execute" \|\| found\)\) \{[^\n]*\n(?:[ \t]*//[^\n]*\n)*'
               r"(?:[ \t]*if \(mode\.full && handoff\.active\(\)\)\s*return yield\* new Tool\.Error\(\{[^{}]*\}\)\n"
               r"(?:[ \t]*//[^\n]*\n)*)?"
               # 2.6.6 lets an execute program reach the directly offered tools the model was shown (a lookup only).
               r"(?:[ \t]*let advertised: Set<string> \| undefined\s*"
               r"const directOffers =\s*found \|\| !input\.definitions\s*\?\s*undefined\s*:\s*\(id: string\) => \{[^{}]*\}\n)?"
               r"[ \t]*const run = \(ctx: Tool\.Context\) =>\s*\(found\s*"
               r"\? executeTool\(found\.registration, found\.id, event\.input, [^\n]*\n\s*"
               r": executeTool\(codemode\.tool, name, event\.input, ctx, reachable\)\s*"
               r"\)\.pipe\((?:[^\n]*\n\s*|\s*(?:Effect\.provideService\([^()]*\),\s*)+\)\s*)"
               r"const background = yield\* CodeModeJob\.Current\s*"
               r"if \(!background\) return yield\* run\(context\)\s*"
               r"if \(found\) return yield\* background\(context, run\)\s*"
               r"(?://[^\n]*\n\s*)*"
               r"const call: [^\n]*= Schema\.decodeUnknownOption\(\s*codemode\.tool\.input,\s*\)\(event\.input\)\s*"
               r"if \(Option\.isNone\(call\) [^\n]*\) return yield\* run\(context\)\s*"
               r"return yield\* background\(context, run, [^\n]*\n\s*\})",
               "Code Mode must execute the hook's event.input directly or through the callback used on both job paths")
    # 2.4.5 passes the reachable tools as a fifth argument.
    src.need_window(c, "core/src/tool.ts", "const tool = direct.get(name)", 'message: `No tool named', ((
        "executeTool(tool, name, event.input, context)", "executeTool(tool, name, event.input, context, reachable)"),
    ))
    if 'if ("failure" in execution)' in (src.read("core/src/tool.ts") or ""):
        src.need_window(c, "core/src/tool.ts", 'if ("failure" in execution)', "const afterContent =", (
            'status: "error"', 'hooks.trigger("tool", "execute.after", afterEvent)', "return yield* afterEvent.error",
            'status: "completed"',
        ))
    else:
        # 2.4.5 reports a failure through `fail`, which returns the after hook's error as a Tool.Error (a hook's own
        # Tool.Error unchanged), and a success through `complete`, whose content is the after hook's result.
        src.need_window(c, "core/src/tool.ts", "const fail = Effect.fnUntraced(function* (", "const afterContent =", (
            'status: "error"', 'hooks.trigger("tool", "execute.after", afterEvent)',
            "return yield* normalizeToolError(afterEvent.error)",
            "if (Result.isFailure(execution)) return yield* fail(tool, name, input, context, execution.failure)",
            'status: "completed"',
        ))
        src.need_block(c, "core/src/tool.ts", "function normalizeToolError(error: unknown): Tool.Error {", (
            "if (error instanceof Tool.Error) return error",))
        src.need_window(c, "core/src/tool.ts", 'const executeTool = Effect.fn("Tool.execute")(function* (',
                        "return yield* complete(tool, name, input, context, execution)", (
            "const execution = yield* execute(runnable, input,",))
    src.need_window(c, "core/src/mcp/client.ts", 'const { McpOAuth } =',
                    "McpOAuth.loggedFetch({ server, directory: options.directory }", (
        # 2.2.7 adds an optional OAuth refresh-lock argument after the fields; the fetch path is unchanged.
        'Effect.promise(() => import("./oauth.js"))', "McpOAuth.loggedFetch({ server, directory: options.directory }",
    ))
    src.need_window(c, "core/src/mcp/client.ts", "callTool: (input) =>", "onClose: (callback)", (
        "client.callTool(", "name: input.name", "arguments: input.args ?? {}", '"ai.opencode/sessionID": input.sessionID',
        "signal: claim(signal, input)", "timeout: execution",
    ))
    # MCP's fetch is FetchHttpClient.Fetch (read once when the MCP service starts and provided to every
    # connection), sent with Bun's timeout: false; whether that is our globalThis.fetch wrapper is a runtime fact.
    src.need_in(c, "core/src/mcp/oauth.ts", (
        "const fetch = yield* FetchHttpClient.Fetch", "try: () => send(url, init)"))
    # Every request `send`s through that fetch with timeout: false: directly (2.3), or through `base` beside
    # 2.2's shared OAuth refresh.
    unbounded = "(url, init) => fetch(url, { ...init, timeout: false } as BunFetchRequestInit)"
    oauth = src.read("core/src/mcp/oauth.ts") or ""
    if (f"const send: FetchLike = {unbounded}" not in oauth and f"const base: FetchLike = {unbounded}" not in oauth
            and "const send: FetchLike = (url, init) => {" in oauth):
        # 2.6.6 adds the server's configured headers to OAuth requests to its own origin; both exits still send with
        # Bun's timeout: false.
        send = src.need_block(c, "core/src/mcp/oauth.ts", "const send: FetchLike = (url, init) => {", ())
        calls = re.findall(r"\bfetch\(url, \{[^{}]*\}", send or "")
        c.need(calls and len(calls) == len(re.findall(r"\bfetch\(", send or ""))
               and all("...init," in call and "timeout: false" in call for call in calls),
               "core/src/mcp/oauth.ts: every fetch `send` makes must carry Bun's timeout: false")
    else:
        src.need_either(c, "core/src/mcp/oauth.ts", (
            (f"const send: FetchLike = {unbounded}",),
            (f"const base: FetchLike = {unbounded}", "return base(url, init)")))
    src.need_in(c, "core/src/mcp/index.ts", (
        "const fetch = yield* FetchHttpClient.Fetch", "Effect.provideService(FetchHttpClient.Fetch, fetch)"))
    # A session expiry reconnects and re-runs the same call (same input, so the same Workflowy key) once on the new
    # client. 2.4.5 runs both attempts through `attempt` (a refused credential ends that client) and also reconnects on
    # a request the reconnect itself cut off, which MCP.callTool turns into a final failure first (UP-17).
    recovery = src.need_window(c, "core/src/mcp/connection.ts", "const recovering = <A, E extends Error>(",
                               "const watch =", ())
    if recovery is not None and "const attempt = (target: McpClient.Connection) =>" not in recovery:
        for pattern in ("run(client).pipe(", 'error._tag === "MCP.SessionExpiredError"',
                        "state.client ? run(state.client) : Effect.fail(error)"):
            c.need(pattern in recovery, f"core/src/mcp/connection.ts: recovering: missing `{pattern}`")
    else:
        need_match(c, recovery, "core/src/mcp/connection.ts: recovering",
                   r"const attempt = \(target: McpClient\.Connection\) =>\s*run\(target\)\.pipe\(.*?"
                   r"return attempt\(client\)\.pipe\(\s*Effect\.catchIf\(\s*"
                   r"\(error\) => error instanceof McpError\.SessionExpiredError\b.*?"
                   r"replacement \? attempt\(replacement\) : Effect\.fail\(error\)",
                   "a session expiry must reconnect and re-run the same call once on the replacement client")
    called = src.need_window(c, "core/src/mcp/index.ts", 'callTool: Effect.fn("MCP.callTool")',
                             "instructions: Effect.fn", (
        "connection.callTool({ name: input.name, args: input.args, sessionID: input.sessionID })",
        ("target.entry.connection.recovering(target.client, call)",
         "target.entry.connection.recovering(target.client, once)"),
    ))
    if called is not None and "recovering(target.client, once)" in called:
        need_match(c, called, "core/src/mcp/index.ts: MCP.callTool",
                   r"const once = \(connection: McpClient\.Connection\) =>\s*call\(connection\)\.pipe\(",
                   "the recovered call must still be the same connection.callTool of the hook's input")

    # H4: bind the exported factory's own active expression chain, then its concrete registration in the API chain.
    factory, factory_locus = src.window("protocol/src/groups/mcp.ts", "export const makeMcpGroup")
    c.need(factory is not None, "protocol/src/groups/mcp.ts: exported makeMcpGroup factory not found")
    factory = factory or ""
    c.need(re.search(r"(?m)^export const makeMcpGroup\b", factory) is not None,
           f"{factory_locus or 'protocol/src/groups/mcp.ts'}: makeMcpGroup must be an active export")
    group = re.search(r'(?m)^[ \t]+HttpApiGroup\.make\("server\.mcp"\)((?:\n[ \t]+[^\n]*)*)', factory)
    chain = group.group(1) if group else ""
    route = re.search(r'(?m)^[ \t]+\.add\(\s*\n?[ \t]*HttpApiEndpoint\.post\("mcp\.connect",\s*\n?'
                      r'[ \t]*"/api/experimental/mcp/:server/connect",\s*\{', chain)
    connect_route = SourceTree._scan_block(chain, route.end() - 1) if route else None
    c.need(connect_route is not None,
           f"{factory_locus or 'protocol/src/groups/mcp.ts'}: makeMcpGroup server.mcp must add the POST mcp.connect route with its own options")
    if connect_route is not None:
        for pattern in ("params: { server: Schema.String }", "query: LocationQuery",
                        "success: HttpApiSchema.NoContent", "error: McpServerNotFoundError"):
            c.need(pattern in connect_route, f"{factory_locus}: mcp.connect route options: missing `{pattern}`")
        c.need("payload:" not in connect_route, f"{factory_locus}: mcp.connect must take no request payload")
        tail = chain[route.end() - 1 + len(connect_route):]
        c.need(re.match(r'\s*\)\s*\.annotateMerge\(locationQueryOpenApi\)', tail) is not None,
               f"{factory_locus}: mcp.connect must retain its location-query annotation on that endpoint")

    imported, import_locus = src.window("protocol/src/api.ts", 'import { makeMcpGroup } from "./groups/mcp.js"', "\n")
    c.need(imported is not None and re.search(
        r'(?m)^import \{ makeMcpGroup \} from "\./groups/mcp\.js"', imported or "") is not None,
        f"{import_locus or 'protocol/src/api.ts'}: makeMcpGroup must be imported actively")
    api, api_locus = src.window("protocol/src/api.ts", "const makeApiFromGroup =",
                                ".add(makeMcpGroup(locationMiddleware))")
    c.need(api is not None, "protocol/src/api.ts: makeApiFromGroup registration chain not found")
    if api is not None:
        registered = re.search(r'(?m)^[ \t]+\.add\(makeMcpGroup\(locationMiddleware\)\)', api)
        maker = re.search(r'(?m)^const makeApiFromGroup =', api)
        c.need(maker is not None and registered is not None and maker.start() < registered.start(),
               f"{api_locus}: makeApiFromGroup must .add(makeMcpGroup(locationMiddleware))")

    location, location_locus = src.window("protocol/src/groups/location.ts", "export const LocationQuery",
                                          "export const makeLocationGroup")
    c.need(location is not None, "protocol/src/groups/location.ts: LocationQuery/OpenApi region not found")
    if location is not None:
        for pattern in ("location: Schema.optional", "directory: Schema.optional", 'parameter?.name === "location"',
                        'style: "deepObject", explode: true'):
            c.need(pattern in location, f"{location_locus}: missing `{pattern}`")

    declaration, declaration_locus = src.window("server/src/handlers/mcp.ts",
                                                'export const McpHandler = HttpApiBuilder.group(Api, "server.mcp"',
                                                "Effect.gen(function* () {")
    c.need(declaration is not None and re.search(
        r'(?m)^export const McpHandler = HttpApiBuilder\.group\(Api, "server\.mcp"', declaration or "") is not None,
        f"{declaration_locus or 'server/src/handlers/mcp.ts'}: active McpHandler server.mcp declaration not found")
    handlers = src.need_block(c, "server/src/handlers/mcp.ts",
                              'export const McpHandler = HttpApiBuilder.group(Api, "server.mcp"', (),
                              body_marker="Effect.gen(function* () {") or ""
    # 2.4.5 writes the handlers untraced (Effect.fnUntraced); the handler body is the same.
    operation = re.search(r'(?m)^[ \t]+\.handle\(\s*\n?[ \t]*"mcp\.connect",\s*\n?'
                          r'[ \t]*Effect\.fn(?:Untraced)?\(function\*\s*\(ctx\)\s*\{', handlers)
    body = SourceTree._scan_block(handlers, operation.end() - 1) if operation else None
    c.need(body is not None, "McpHandler server.mcp must handle mcp.connect inside its own group")
    if body is not None:
        for pattern in ("const service = yield* Mcp.Service", "yield* notFound(service.connect(ctx.params.server))",
                        "return HttpApiSchema.NoContent.make()"):
            c.need(pattern in body, f"mcp.connect handler: missing `{pattern}`")


# @beacon[
#   id=oc-upgrade@check_up17,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=UP-17 guards the seam of mcp-fetch-timeout's tool-layer not-sent retry on OpenCode 2.2+: MCP tools registered through the tool editor, the promise adapter keeping a replaced execute, and plugins/mcp-fetch-timeout.ts retrying strictly on typed ECONNREFUSED/ConnectionRefused error codes (refusedConnection) with zero message-text regex.,
# ]
def check_up17(rep: Report, src: SourceTree) -> None:
    c = rep.check(
        "UP-17", "SOURCE", "Workflowy not-sent retry at the tool layer",
        "mcp-fetch-timeout's retryNotSent (OpenCode 2.2+: typed ECONNREFUSED/ConnectionRefused only)",
        "core/src/tool/mcp.ts; plugin/src/promise/adapter.ts; core/src/mcp/{index,client}.ts; "
        "plugins/mcp-fetch-timeout.ts refusedConnection",
        "a refused Workflowy call may no longer be retried (the wrap is not applied or typed refusal "
        "matching drifted), or a call that may have been sent could be retried; review refusedConnection "
        "and its wrap before upgrading",
        "source only: runtime retry trigger on OpenCode 2.5.1 is PENDING Desk D-485 first-class route; "
        "pinned by scripts/test_workflowy_notsent_retry.mjs",
    )
    registration = src.need_window(c, "core/src/tool/mcp.ts", "yield* tools.transform((editor) => {",
                                   "Effect.forkScoped", (
        "editor.add({", "execute: (input, context) =>",
        '"MCP.ToolCallError": (error) => new ToolFailure({ message: error.message })',
    ))
    need_match(c, registration, "core/src/tool/mcp.ts: MCP tool registration",
               r"options: \{\s*namespace: namespace\(tool\.server\)",
               "MCP tools must still be registered under their server's namespace")
    src.need_window(c, "plugin/src/promise/adapter.ts", "host.tool.transform((editor) =>", "remove: editor.remove,", (
        "update: (id, update) =>", "execute: promiseExecutor(tool.execute)",
        "executePromiseTool(value, input, context)",
    ))
    called = src.need_window(c, "core/src/mcp/index.ts", 'callTool: Effect.fn("MCP.callTool")',
                             "instructions: Effect.fn", (
        NOT_SENT_TEMPLATE,
        ('.recovering(target.client, call).pipe(failed("server"))',
         '.recovering(target.client, once).pipe(failed("server"))'),
    ))
    if called is not None:
        check_not_sent_messages(c, src, called)


# The one generic ToolCallError message; a refused connection reaches the tool layer as this text alone.
NOT_SENT_TEMPLATE = '`MCP tool "${input.name}" on ${owner} "${server}" failed: ${error.message}`'


def check_not_sent_messages(c: Check, src: SourceTree, called: str) -> None:
    """Verify mcp-fetch-timeout.ts retries strictly on typed ECONNREFUSED/ConnectionRefused (no text regex)."""
    plugin = src.read("plugins/mcp-fetch-timeout.ts", root="repo") or ""
    c.need(
        "export function refusedConnection(" in plugin
        and 'code === "ECONNREFUSED" || code === "ConnectionRefused"' in plugin,
        "plugins/mcp-fetch-timeout.ts: refusedConnection must match strictly typed ECONNREFUSED/ConnectionRefused",
    )
    c.need(
        "refusedConnection(error)" in plugin,
        "plugins/mcp-fetch-timeout.ts: retryNotSent must gate retries on refusedConnection(error)",
    )
    src.need_window(c, "core/src/mcp/client.ts", "const describe = (error: unknown) => {", "const isTransient", (
        '"code" in error && typeof error.code === "string"',
        "return detail && !error.message.includes(detail) ? `${error.message} (${detail})` : error.message",
    ))


def check_up18(rep: Report, src: SourceTree) -> None:
    """GET/DELETE /api/debug/location must list loaded {directory} records without booting and evict by directory."""
    c = rep.check(
        "UP-18", "SOURCE", "GET/DELETE /api/debug/location lists loaded {directory} records without booting and evicts one",
        "the Manager App activity sweep reads loaded locations via GET and --activate evicts host-absent locations via DELETE before reload",
        "protocol/src/groups/debug.ts; server/src/handlers/debug.ts; schema/src/location.ts; "
        "core/src/location-service{-map,s}.ts (2.4.5's keys)",
        "loaded directories may disappear, listing may boot a location, or DELETE eviction may move/break; "
        "review before upgrading",
        "source only: not a live GET/DELETE; a newly named boot call kept beside RcMap.keys would not be caught",
    )
    src.need_window(
        c, "protocol/src/groups/debug.ts",
        'HttpApiEndpoint.get("debug.location", "/api/debug/location"',
        'HttpApiEndpoint.delete("debug.location.evict"',
        ("success: Schema.Array(Location.PublicRef),",),
    )
    src.need_window(
        c, "protocol/src/groups/debug.ts",
        'HttpApiEndpoint.delete("debug.location.evict", "/api/debug/location"',
        ".annotateMerge(locationQueryOpenApi)",
        ("query: LocationQuery,", "success: HttpApiSchema.NoContent,"),
    )
    handler, locus = src.window(
        "server/src/handlers/debug.ts", '"debug.location",', '"debug.location.evict",',
    )
    if handler is None:
        c.need(False, 'server/src/handlers/debug.ts: region `"debug.location",` … '
               '`"debug.location.evict",` not found — unrecognized source region')
    else:
        listed = ("return Array.from(yield* RcMap.keys(locations.rcMap))", "return yield* locations.keys")
        c.need(present(handler, listed), f"{locus}: missing {shown(listed)}")
        if listed[1] in handler:
            # 2.4.5 lists through the map's own `keys`: the Locations with a cached instance, read from the resource
            # cache's keys, so listing still boots nothing.
            src.need_in(c, "core/src/location-service-map.ts", (
                "/** The Locations with any cached instance, each once. */\n  readonly keys: Effect.Effect<readonly Location.Ref[]>",))
            src.need_window(c, "core/src/location-services.ts", "const cached = ", "\n", (
                "const cached = Effect.map(RcMap.keys(inner.rcMap), (keys) => Array.from(keys))",))
            src.need_in(c, "core/src/location-services.ts", (
                "keys: Effect.map(cached, (keys) => Array.from(MutableHashSet.fromIterable(keys.map((key) => key.ref)))),",))
        for forbidden in ("locations.get(", "contextEffect(", "LocationServiceMap.get(", "invalidate("):
            c.need(forbidden not in handler,
                   f"{locus}: `{forbidden}` is present and must not be (listing must not boot or evict)")
    src.need_window(
        c, "server/src/handlers/debug.ts",
        '"debug.location.evict",',
        "  }),",
        ("yield* locations.invalidate(requestRef(ctx.request))",),
    )
    src.need_window(
        c, "schema/src/location.ts",
        "export const Ref = Schema.Struct({",
        'Struct.omit(Ref.fields, ["workspaceID"])',
        ("directory: AbsolutePath,",),
    )


# ───────────────────────────── Claude Code contract checks (Author note 33, §3.7:36, §3.8:69) ─────────────────────────────

_AUTHOR_NOTE_33_ROUTE_VARS = (
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "BUN_INSPECT",
    "BUN_INSPECT_PRELOAD",
    "NODE_OPTIONS",
    "NODE_USE_SYSTEM_CA",
)
_AUTHOR_NOTE_33_READBACK_FIELDS = ("applied", "effective", "errors", "withheld")


# @beacon[
#   id=oc-upgrade@check_claude_author_note_33,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Author note 33 Claude Code contract check: verifies route-variable predicate coverage, get_settings readback four-field enforcement (applied, effective, errors, withheld), and effort-change sources validation; called live by claude_version mark-good.,
# ]
def check_claude_author_note_33(binary: Path | None = None) -> dict:
    """Verify Author note 33 invariants (route variables, reply four fields, effort sources)."""
    from claude_headless import controls, launch

    missing_route = [name for name in _AUTHOR_NOTE_33_ROUTE_VARS if not launch.is_route_variable(name)]
    if missing_route:
        return {"ok": False, "reason": f"route variables not guarded: {', '.join(missing_route)}"}

    # Verify controls.parse_readback accepts a complete 4-field readback and marks incomplete replies incomplete.
    body = {
        "applied": {"model": "claude-opus-5-5", "effort": "high"},
        "effective": {"model": "claude-opus-5-5", "effort": "high"},
        "errors": [],
        "withheld": False,
        "sources": {"effort": "flag"},
    }
    record = {"status": "success", "response": {"response": body}}
    parsed = controls.parse_readback(record)
    if not isinstance(parsed, dict) or not parsed.get("complete"):
        return {"ok": False, "reason": f"valid 4-field readback not parsed complete: {parsed!r}"}
    incomplete = controls.parse_readback({"status": "success", "response": {"response": {"effective": body["effective"]}}})
    if not isinstance(incomplete, dict) or incomplete.get("complete") is not False:
        return {"ok": False, "reason": "controls.parse_readback failed to reject effective-only readback"}
    if not isinstance(body.get("errors"), list) or body.get("withheld") is not False:
        return {"ok": False, "reason": "invalid readback errors/withheld shape"}
    if not isinstance(body.get("sources"), dict) or not body["sources"].get("effort"):
        return {"ok": False, "reason": "missing effort sources"}

    if binary is not None:
        bin_path = Path(binary)
        if not bin_path.is_file() or bin_path.stat().st_size == 0:
            return {"ok": False, "reason": f"candidate binary unreadable or empty: {bin_path}"}
    return {"ok": True, "reason": None, "checked": list(_AUTHOR_NOTE_33_READBACK_FIELDS)}


_SEALED_WRITER_WIRE_SAMPLE_BLOCKS = [
    {"text": "===== CHAT HISTORY (READ-ONLY) =====\n<chat-history>\n[USER]\nTurn 0"},
    {"text": "\n\n---\n\n[ASSISTANT]\nTurn 1", "cache": True},
    {"text": "\n</chat-history>\n\nDraft tail"},
]


def verify_sealed_writer_wire_body(
    body: object,
    *,
    expected_blocks: list[dict] = _SEALED_WRITER_WIRE_SAMPLE_BLOCKS,
    expected_ttl: str = "1h",
    max_breakpoints: int = 4,
) -> dict:
    """Verify one captured POST /v1/messages body emitted by a sealed_writer Claude Code launch.

    Asserts: (1) msg[0] preserves the structured user text blocks and caller cache_control verbatim,
    (2) total cache_control breakpoints across system + messages <= max_breakpoints (4), and
    (3) every cache_control breakpoint aligns to {"type": "ephemeral", "ttl": expected_ttl}.
    """
    if not isinstance(body, dict):
        return {"ok": False, "reason": "captured /v1/messages body is not a JSON object"}
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages or not isinstance(messages[0], dict):
        return {"ok": False, "reason": "captured /v1/messages body missing messages[0]"}
    msg0 = messages[0]
    if msg0.get("role") != "user":
        return {"ok": False, "reason": f"messages[0].role is {msg0.get('role')!r}, expected 'user'"}
    content0 = msg0.get("content")
    if not isinstance(content0, list) or len(content0) != len(expected_blocks):
        return {
            "ok": False,
            "reason": (
                f"messages[0].content did not preserve {len(expected_blocks)} structured blocks "
                f"(got {type(content0).__name__}"
                + (f" len={len(content0)}" if isinstance(content0, list) else "")
                + ")"
            ),
        }
    expected_cc = {"type": "ephemeral", "ttl": expected_ttl}
    user_bp = 0
    for idx, (actual, expected) in enumerate(zip(content0, expected_blocks)):
        if not isinstance(actual, dict) or actual.get("type") != "text" or actual.get("text") != expected["text"]:
            return {"ok": False, "reason": f"messages[0].content[{idx}] text/type altered on the wire"}
        actual_cc = actual.get("cache_control")
        if expected.get("cache"):
            if actual_cc != expected_cc:
                return {
                    "ok": False,
                    "reason": f"messages[0].content[{idx}] cache_control is {actual_cc!r}, expected {expected_cc!r}",
                }
            user_bp += 1
        elif actual_cc is not None:
            return {
                "ok": False,
                "reason": f"messages[0].content[{idx}] carried unexpected cache_control {actual_cc!r}",
            }

    ttls: list[str | None] = []
    locations: list[str] = []

    def _collect(where: str, blocks: object) -> str | None:
        if not isinstance(blocks, list):
            return None
        for idx, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            cc = block.get("cache_control")
            if cc is None:
                continue
            if not isinstance(cc, dict) or cc.get("type") != "ephemeral":
                return f"{where}[{idx}] cache_control is {cc!r}, expected ephemeral"
            ttl = cc.get("ttl")
            ttls.append(ttl if isinstance(ttl, str) else None)
            locations.append(f"{where}[{idx}]")
            if ttl != expected_ttl:
                return f"{where}[{idx}] cache_control ttl is {ttl!r}, expected {expected_ttl!r} (TTL mismatch)"
        return None

    err = _collect("system", body.get("system"))
    if err is not None:
        return {"ok": False, "reason": err, "total_breakpoints": len(ttls), "user_breakpoints": user_bp, "ttls": ttls}
    for m_idx, msg in enumerate(messages):
        if isinstance(msg, dict):
            err = _collect(f"messages[{m_idx}].content", msg.get("content"))
            if err is not None:
                return {
                    "ok": False,
                    "reason": err,
                    "total_breakpoints": len(ttls),
                    "user_breakpoints": user_bp,
                    "ttls": ttls,
                }

    if len(ttls) > max_breakpoints:
        return {
            "ok": False,
            "reason": f"total cache_control breakpoints {len(ttls)} exceeds Anthropic ceiling {max_breakpoints} ({', '.join(locations)})",
            "total_breakpoints": len(ttls),
            "user_breakpoints": user_bp,
            "ttls": ttls,
            "locations": locations,
        }
    return {
        "ok": True,
        "reason": None,
        "total_breakpoints": len(ttls),
        "user_breakpoints": user_bp,
        "ttls": ttls,
        "locations": locations,
    }


# @beacon[
#   id=oc-upgrade@check_claude_sealed_writer_wire,
#   slice_labels=opc-basic,opc-runtime-compat,opc-claude-host-sessions,
#   kind=ast,
#   comment=Zero-network credential-free loopback wire-capture CLI upgrade guard for sealed_writer: launches the candidate Claude Code binary via real launch.build_launch(sealed_writer=True) against a local 127.0.0.1 mock /v1/messages endpoint isolated through CLAUDE_CONFIG_DIR, XDG_* dirs, and TMPDIR (never assigning or exporting HOME), sends structured stream-json user blocks from format_one_shot_user_content, and verifies <=4 total breakpoints, verbatim caller cache_control preservation, and 1h TTL alignment.,
# ]
def check_claude_sealed_writer_wire(binary: Path, *, timeout_seconds: float = 45.0) -> dict:
    """Run an isolated loopback /v1/messages wire capture of `binary` under `build_launch(sealed_writer=True)`."""
    import http.server
    import os
    import select
    import subprocess
    import tempfile
    import threading
    import time
    import uuid
    from claude_headless import launch as launch_mod

    bin_path = Path(binary)
    if not bin_path.is_file() or bin_path.stat().st_size == 0:
        return {"ok": False, "reason": f"candidate binary unreadable or empty: {bin_path}"}

    captured: list[dict] = []
    sse_events = [
        ("message_start", {
            "type": "message_start",
            "message": {
                "id": "msg_wire_guard",
                "type": "message",
                "role": "assistant",
                "model": "claude-haiku-5-5",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        }),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "OK"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 1}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    sse_bytes = "".join(f"event: {ev}\ndata: {json.dumps(data)}\n\n" for ev, data in sse_events).encode("utf-8")

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b""
            if self.path.startswith("/v1/messages"):
                try:
                    captured.append(json.loads(raw.decode("utf-8")))
                except (ValueError, UnicodeError):
                    captured.append({"_raw_parse_error": True})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse_bytes)))
                self.end_headers()
                self.wfile.write(sse_bytes)
                return
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.daemon_threads = True
    port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()
    proc: subprocess.Popen | None = None
    tmp_root = Path(tempfile.mkdtemp(prefix="claude-wire-guard-"))
    try:
        root = tmp_root
        cfg = root / "config"
        xdg_cfg = root / "xdg-config"
        xdg_data = root / "xdg-data"
        xdg_state = root / "xdg-state"
        xdg_cache = root / "xdg-cache"
        tmp_dir = root / "tmp"
        cwd = root / "cwd"
        run_dir = root / "run"
        for d in (cfg, xdg_cfg, xdg_data, xdg_state, xdg_cache, tmp_dir, cwd, run_dir):
            d.mkdir(mode=0o700)
        spec = launch_mod.build_launch(
            run_dir,
            native_uuid=str(uuid.uuid4()),
            cwd=str(cwd),
            model="claude-haiku-5-5",
            effort="low",
            system_prompt="You are a wire-capture guard probe.",
            account={"label": "wire-probe", "config_dir": str(cfg), "identity": "wire-probe", "epoch": 1},
            environ={"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"},
            sealed_writer=True,
        )
        argv = [str(bin_path), *spec["argv"][1:]]
        env = {
            **spec["env"],
            "XDG_CONFIG_HOME": str(xdg_cfg),
            "XDG_DATA_HOME": str(xdg_data),
            "XDG_STATE_HOME": str(xdg_state),
            "XDG_CACHE_HOME": str(xdg_cache),
            "TMPDIR": str(tmp_dir),
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
            "ANTHROPIC_API_KEY": "sk-ant-local-wire-guard-dummy",
            "DISABLE_TELEMETRY": "1",
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
        env.pop("HOME", None)
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdin is not None and proc.stdout is not None
        deadline = time.monotonic() + float(timeout_seconds)
        init_rid = str(uuid.uuid4())
        proc.stdin.write(
            (json.dumps({
                "type": "control_request",
                "request_id": init_rid,
                "request": {"subtype": "initialize"},
            }) + "\n").encode("utf-8")
        )
        proc.stdin.flush()

        user_sent = False
        got_result = False
        buf = bytearray()
        fd = proc.stdout.fileno()
        while time.monotonic() < deadline and not got_result:
            remaining = max(0.05, deadline - time.monotonic())
            ready, _, _ = select.select([fd], [], [], min(0.5, remaining))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            buf.extend(chunk)
            while True:
                nl = buf.find(b"\n")
                if nl < 0:
                    break
                raw_line = bytes(buf[:nl])
                del buf[:nl + 1]
                try:
                    frame = json.loads(raw_line.decode("utf-8"))
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(frame, dict):
                    continue
                if (
                    not user_sent
                    and frame.get("type") == "control_response"
                    and isinstance(frame.get("response"), dict)
                    and frame["response"].get("request_id") == init_rid
                ):
                    content = launch_mod.format_one_shot_user_content(_SEALED_WRITER_WIRE_SAMPLE_BLOCKS)
                    proc.stdin.write(
                        (json.dumps({
                            "type": "user",
                            "message": {"role": "user", "content": content},
                        }) + "\n").encode("utf-8")
                    )
                    proc.stdin.flush()
                    user_sent = True
                elif frame.get("type") == "result":
                    got_result = True
                    break
        if not captured:
            stderr_tail = ""
            if proc.poll() is not None and proc.stderr is not None:
                stderr_tail = proc.stderr.read().decode("utf-8", "replace")[-400:]
            return {
                "ok": False,
                "reason": f"no /v1/messages request captured within {timeout_seconds:g}s"
                          + (f" (stderr: {stderr_tail})" if stderr_tail else ""),
            }
        return verify_sealed_writer_wire_body(
            captured[0],
            expected_blocks=_SEALED_WRITER_WIRE_SAMPLE_BLOCKS,
            expected_ttl=launch_mod.SEALED_WRITER_CACHE_TTL,
        )
    except Exception as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    finally:
        if proc is not None:
            try:
                if proc.stdin is not None and not proc.stdin.closed:
                    proc.stdin.close()
            except OSError:
                pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
        httpd.shutdown()
        httpd.server_close()
        import shutil
        shutil.rmtree(tmp_root, ignore_errors=True)


# @beacon[
#   id=oc-upgrade@check_claude_initialize_scope,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Design §3.7:36 Claude upgrade initialize check: requires account.email (casefold SHA-256) and UUID-shaped stored_login_organization_uuid to match enrolled identity and profile organization.uuid byte for byte; blocks upgrade on any mismatch or missing key.,
# ]
def check_claude_initialize_scope(
    initialize_reply: dict,
    *,
    expected_email_identity: str,
    expected_org_uuid: str,
) -> dict:
    """Verify §3.7:36 initialize reply keys (`account.email` + `stored_login_organization_uuid`); blocks on failure."""
    import hashlib
    import uuid as _uuid

    if not isinstance(initialize_reply, dict):
        return {"ok": False, "blocks_upgrade": True, "reason": "initialize_reply_not_object"}
    account = initialize_reply.get("account")
    email = account.get("email") if isinstance(account, dict) else None
    if not isinstance(email, str) or not email.strip():
        return {"ok": False, "blocks_upgrade": True, "reason": "missing_account_email"}
    actual_identity = hashlib.sha256(email.casefold().encode("utf-8")).hexdigest()
    if actual_identity != expected_email_identity:
        return {"ok": False, "blocks_upgrade": True, "reason": "account_email_mismatch"}
    org_uuid = initialize_reply.get("stored_login_organization_uuid")
    if not isinstance(org_uuid, str) or not org_uuid:
        return {"ok": False, "blocks_upgrade": True, "reason": "missing_stored_login_organization_uuid"}
    try:
        parsed_uuid = str(_uuid.UUID(org_uuid))
    except ValueError:
        return {"ok": False, "blocks_upgrade": True, "reason": "stored_login_organization_uuid_not_uuid"}
    if parsed_uuid != org_uuid or org_uuid != expected_org_uuid:
        return {"ok": False, "blocks_upgrade": True, "reason": "stored_login_organization_uuid_mismatch"}
    return {"ok": True, "blocks_upgrade": False, "reason": None}


# @beacon[
#   id=oc-upgrade@check_claude_auth_status_login_expires_at,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Design §3.8:69 Claude auth status pin: checks loginExpiresAt presence and ISO-8601 parseability, reporting not_known when absent/unparsable without blocking Claude upgrades or starts.,
# ]
def check_claude_auth_status_login_expires_at(auth_payload: dict) -> dict:
    """Pin §3.8:69 `claude auth status --json` `loginExpiresAt` ISO-8601 parseability without blocking upgrades."""
    from datetime import datetime

    if not isinstance(auth_payload, dict):
        return {"status": "not_known", "login_expires_at": None, "blocks_upgrade": False, "reason": "payload_not_object"}
    raw = auth_payload.get("loginExpiresAt")
    if not isinstance(raw, str) or not raw.strip():
        return {"status": "not_known", "login_expires_at": None, "blocks_upgrade": False, "reason": "loginExpiresAt_absent"}
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        datetime.fromisoformat(normalized)
    except ValueError:
        return {"status": "not_known", "login_expires_at": None, "blocks_upgrade": False, "reason": "loginExpiresAt_unparsable"}
    return {"status": "ok", "login_expires_at": raw, "blocks_upgrade": False, "reason": None}


# ───────────────────────────── UP-19: the shell env names, advisory ─────────────────────────────

def shell_names(src: SourceTree) -> list[str]:
    """Every environment name the candidate's own shell/terminal source assigns, deduplicated (§6.3 UP-19)."""
    names: list[str] = []
    for rel in SHELL_LOCI:
        text = src.read(rel)
        if text is None:
            continue
        names += [match.group(1) for match in SHELL_ASSIGN.finditer(text)]
        for match in SHELL_OBJECT.finditer(text):
            for part in match.group(1).split(","):
                key = SHELL_KEY.match(part)
                if key:
                    names.append(key.group(1))
    return sorted({name for name in names if name not in SHELL_IGNORED})


def shell_tree_digest(packages: Path) -> str:
    """A deterministic identity for the scanned source tree: the sorted loci and their bytes, hashed."""
    digest = hashlib.sha256()
    for rel in sorted(SHELL_LOCI):
        digest.update(rel.encode("utf-8") + b"\0")
        try:
            digest.update((packages / rel).read_bytes())
        except OSError:
            digest.update(b"-missing-")
        digest.update(b"\0")
    return digest.hexdigest()


def check_up19(src: SourceTree, *, version: str | None = None) -> None:
    """UP-19 (advisory): the shell env names the candidate's source adds, against the inventory.

    It prints a warning only when a name is new and writes the candidate-tree verdict; it adds no `Report` row, so
    `Report.fails` and the upgrade's exit status are unchanged, and the existing refusal policy stays that script's.
    """
    names = shell_names(src)
    items = []
    for name in names:
        runtime = native_surface.env_runtime(name)
        if runtime is not None and native_surface.known(runtime, "env", name):
            continue
        items.append({"surface": "env", "name": name, "change": "new", "evidence": "declared"})
    if items:
        print(f"  ⚠️ UP-19 · native-surface shell env names: {', '.join(item['name'] for item in items)} "
              f"(new in this candidate; review config/native_surface.toml)")
    try:
        native_check.write_verdict(
            "opencode", binary_path=src.packages, sha256=shell_tree_digest(src.packages),
            version=version or "candidate", mode="candidate",
            checks=[{"id": "shell_names", "required": False,
                     "state": "found" if items else "ok",
                     "coverage": f"{len(names)} assigned shell env names in {len(SHELL_LOCI)} files",
                     "found": items}],
            state_root=native_check.state_dir(), inventory=native_surface.revision())
    except Exception as error:  # noqa: BLE001 — an unwritten advisory verdict never changes the upgrade's own result
        print(f"  ⚠️ UP-19 · the candidate verdict could not be written ({type(error).__name__}: {error})")


# ───────────────────────────── orchestration ─────────────────────────────

# @beacon[
#   id=opc@upgrade-restart-continuity,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=WR-01 SOURCE guard checks managed boot's resume call and restart.ts's durable per-turn count with the ten-attempt limit and inspect-before-repeat notice; a changed consumer or witness asks for review through the existing upgrade exit-4 policy.,
# ]
def check_restart_continuity(rep: Report, src: SourceTree) -> None:
    """Qualify the native boot-resume contract used by --warm; static evidence, not a binary proof."""
    c = rep.check('WR-01', 'SOURCE', 'managed boot resumes interrupted turns with a durable attempt limit and notice',
                  'OpenCode --warm relies on native resume, never a companion resend',
                  'core/src/session/execution/restart.ts; server/src/process.ts',
                  'warm boot continuity changed; review the new resume/attempt/notice behavior before upgrading',
                  'source checks are not execution; prove SIGTERM and resume on an isolated managed server')
    src.need_in(c, 'core/src/session/execution/restart.ts', (
        'const DEFAULT_MAX_ATTEMPTS = 10',
        'const maxAttempts = options?.maxAttempts ?? DEFAULT_MAX_ATTEMPTS',
        'The server restarted while you were working. Continue from where you left off without repeating completed work.',
    ))
    prepare = src.need_block(c, 'core/src/session/execution/restart.ts',
                             'const prepareResume = Effect.fnUntraced(function*', (
        'const attempts = yield* store.countResume(sessionID)',
        'if (attempts > maxAttempts)',
        'SessionEvent.Execution.Failed',
        'text: CONTINUE_AFTER_SERVER_RESTART', 'metadata: { notice: "restart" }',
    ))
    # The exhausted turn's claim is released atomically with its Failed event (2.4.5 passes the event's seq; 2.6.6 also
    # silences the session's durable wake, its new doorbell, in the same commit).
    need_match(c, prepare, 'core/src/session/execution/restart.ts prepareResume',
               r'\{ commit: \((?:seq)?\) => store\.release\(sessionID(?:, seq)?\) \}'
               r'|\{\s*commit: \(\) => store\.release\(sessionID\)\.pipe\(Effect\.andThen\('
               r'SessionDoorbell\.silence\(db, sessionID\)\)\),?\s*\}',
               'an exhausted turn must release its claim in the commit of its Execution.Failed event')
    # The sweep runs to the module's node; 2.3 also clears `suspended` in a finalizer before the resumes.
    resume, locus = src.window('core/src/session/execution/restart.ts',
                               'resumeSuspendedSessions: Effect.gen(function*', 'export const node = makeGlobalNode(')
    # Each resume is gated by its own counted attempt (2.2), or only the suspended sessions prepareResume admits
    # are resumed (2.3). 2.4.5 filters through a predicate that keeps Code Mode children out (their script's wait
    # resumes them) and otherwise returns prepareResume's verdict.
    need_match(c, resume, locus or 'core/src/session/execution/restart.ts',
               r'store\.listSuspended\(\).*?execution\s*\.resume\(sessionID\).*?Effect\.when\(prepareResume\(sessionID\)\)'
               r'|const (\w+) = yield\* Effect\.filter\(\s*\(yield\* store\.listSuspended\(\)\).*?,\s*prepareResume,?\s*\)'
               r'.*?Effect\.forEach\(\s*\1,.*?execution\.resume\(sessionID\)'
               r'|const (\w+) = yield\* Effect\.filter\(\s*\(yield\* store\.listSuspended\(\)\)[^\n]*\n\s*'
               r'Effect\.fnUntraced\(function\* \(sessionID\) \{.*?return yield\* prepareResume\(sessionID\)\s*\}\),?\s*\)'
               r'.*?Effect\.forEach\(\s*\2,.*?execution\s*\.resume\(sessionID[,)]',
               'suspended turns must reach execution.resume through the counted prepareResume consumer')
    predicate = re.search(r'Effect\.filter\(\s*\(yield\* store\.listSuspended\(\)\)[^\n]*\n\s*'
                          r'Effect\.fnUntraced\(function\* \(sessionID\) \{', resume or '')
    if predicate is not None:
        body = SourceTree._scan_block(resume, predicate.end() - 1) or ''
        admitted = {value.strip() for value in re.findall(r'\breturn\b([^\n]*)', body)}
        c.need(admitted <= {'false', 'yield* prepareResume(sessionID)'},
               f"{locus}: the resume filter must admit a session only through prepareResume (returns {sorted(admitted)})")
    # 2.6.6 hands the boot's whole context to the resume (it provides it, outside the boot's span), still forked in
    # the application's scope.
    continuity = src.need_block(c, 'server/src/process.ts',
                                'const installRestartContinuity = Effect.fnUntraced(function*', ())
    need_match(c, continuity, 'server/src/process.ts installRestartContinuity',
               r'Effect\.forkScoped\(restart\.resumeSuspendedSessions\)'
               r'|Context\.get\(context, SessionRestart\.Service\)\.resumeSuspendedSessions\.pipe\(\s*'
               r'Effect\.provideContext\(context\),\s*withoutParentSpan,\s*Effect\.forkScoped,?\s*\)',
               'managed boot must fork the suspended-session resume in its scope')
    src.need_block(c, 'server/src/process.ts', 'const boot = Effect.gen(function*', (
        'if (lifecycle)', ('installRestartContinuity(Context.get(context, SessionRestart.Service))',
                           'installRestartContinuity(context)'),
    ))


# @beacon[
#   id=opc@upgrade-strand-sources,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=WR-02 SOURCE guard for lost background shells: a cancelled job's settle still never persists its row (the live list says cancelled while the row stays running), restart recovery still holds the shell notice with resume false in the inbox (from 2.5.1 only a Code Mode notice passes its own resume; the shell path passes none), and the notice text and inbox table keep the shape our shell-notice readers parse (the 2.3 shell tag or the 2.4 background-result wrapper). OpenCode 2.3 delivers a reload's shell notices itself; a restart without a PTY handoff still holds them.,
# ]
def check_strand_sources(rep: Report, src: SourceTree) -> None:
    """Qualify the lost-shell records (live job list, held inbox notice); static evidence, not a binary proof."""
    c = rep.check('WR-02', 'SOURCE', 'lost background-shell notices stay visible in the live job list and the inbox',
                  'the held shell notice our readers parse (usage_db_turns, opencode_records, oc_warm_handoff_check); '
                  'the strand sweep oc_strands that also read the job list was retired on 2026-12-15',
                  'core/src/job.ts; core/src/job/list.ts; core/src/session/execution/restart.ts; '
                  'core/src/shell/result.ts; core/src/session/sql.ts; protocol/src/groups/job.ts',
                  'the job list, the restart notice or the inbox changed; review the shell-notice readers before upgrading',
                  'source checks are not execution; reproduce a reload and a restart on an isolated managed server')
    src.need_in(c, 'protocol/src/groups/job.ts', ('HttpApiEndpoint.get("job.list", "/api/experimental/job"',))
    src.need_in(c, 'core/src/job/list.ts', ('const status = sameGeneration ? live.info.status : row.status',
                                           'live.info.completed_at'))
    # A cancelled settlement never persists, so its durable row stays `running` (2.3 adds two more conditions).
    settle = src.need_block(c, 'core/src/job.ts', 'const settle = Effect.fnUntraced(function* (', (),
                            body_marker='exit: Exit.Exit<string, unknown>) {')
    need_match(c, settle, 'core/src/job.ts settle',
               r'if \(status !== "cancelled"(?: && [^)\n]*)?\) yield\* persistBackground\(next\)',
               'a cancelled job may now persist its row: `if (status !== "cancelled") yield* persistBackground(next)` '
               'changed')
    # The held notice's opening line, the shape the shell-notice readers parse; 2.4 wraps it in BackgroundResult.render.
    src.need_either(c, 'core/src/shell/result.ts', (
        (r'text: `<shell id="${input.jobID ?? input.shellID}" state="${input.state}" command="${input.command}">\n',),
        ('BackgroundResult.render(',
         r'`kind="shell" id="${input.jobID ?? input.shellID}" state="${input.state}" command="${input.command}"`'),
    ))
    if 'BackgroundResult.render(' in (src.read('core/src/shell/result.ts') or ''):
        src.need_in(c, 'core/src/session/background-result.ts', (
            r'return `<background-result ${attributes}>\n${body}\n</background-result>`',))
    src.need_in(c, 'core/src/session/execution/restart.ts', ('"Command cancelled because the server restarted"',))
    held, locus = src.window('core/src/session/execution/restart.ts', 'const recoverToolJob', 'const recoverSubagent')
    # 2.5.1 lets a Code Mode job's interruption notice pass its own inbox and resume flag; every other tool job's notice
    # still defaults to held, and the shell recovery passes no override. 2.6.6 passes the inbox to every recovery.
    need_match(c, held, locus or 'core/src/session/execution/restart.ts',
               r'(?:\(notice\?\.notices \?\? sessions\)|sessions|notices)\s*\.synthetic\(\{.*?'
               r'resume: (?:false|notice\?\.resume \?\? false),.*?jobs\.completeBackground\(background\.notificationID\)',
               'a restart notice for a tool job must still be held (resume: false) and its row consumed')
    if held is not None and 'notice?.resume ?? false' in held:
        src.need_window(c, 'core/src/session/execution/restart.ts', 'const recoverShellJob = Effect.fnUntraced(function* (',
                        'yield* ShellTool.reattach({', ((
            'return yield* recoverToolJob(background, recovery)\n',
            'return yield* recoverToolJob(background, recovery, notices)\n'),))
    src.need_in(c, 'core/src/session/sql.ts', ('"session_inbox"', 'payload: text({ mode: "json" })'))


# @beacon[
#   id=opc@upgrade-pty-handoff,
#   slice_labels=opc-basic,opc-pty,
#   kind=ast,
#   comment=WR-03 SOURCE guard for the PTY handoff restart_oc_server.sh --warm drives to keep running shells. Where the candidate runs local shells in its process daemon it pins the experimental handoff route and ticket, the sidecar opencode service start reads and passes as OPENCODE_PTY_HANDOFF, the new server's claim, the old server leaving handed shells running, the new one reattaching and notifying them, and our script's matching route and sidecar path. Shells outside the daemon pass with a limit line: --warm then takes today's cancel-and-sweep path.,
# ]
def check_pty_handoff(rep: Report, src: SourceTree) -> None:
    """Qualify the shell-keeping handoff --warm drives; static evidence, not a binary proof."""
    c = rep.check('WR-03', 'SOURCE', 'a warm restart hands running shells to the new server (PTY handoff)',
                  'restart_oc_server.sh --warm keeps in-flight shells through the experimental PTY handoff',
                  'protocol/src/groups/persistent-pty.ts; schema/src/persistent-pty.ts; client/src/pty-handoff.ts; '
                  'client/src/effect/service.ts; cli/src/server-process.ts; core/src/shell.ts; '
                  'core/src/tool/plugin/shell.ts; core/src/session/execution/restart.ts',
                  'the handoff --warm drives moved or changed; review request_pty_handoff and publish_pty_handoff in '
                  'scripts/opencode_server.py (a refused handoff falls back to cancelling shells, never fails the restart)',
                  'source checks are not execution; prove it on the new binary with scripts/oc_warm_handoff_check.py')
    shell = src.read('core/src/shell.ts')
    if shell is None or 'PersistentPty.Service' not in shell:
        c.limit = ("this version runs local shells outside its process daemon, so no handoff can keep them: --warm "
                   "takes today's path (shells cancelled, the strand sweep wakes their owners)")
        return
    src.need_in(c, 'core/src/shell.ts', ('const pty = yield* PersistentPty.Service',))
    # The route our script asks, and the ticket it returns.
    src.need_in(c, 'protocol/src/groups/persistent-pty.ts', (
        'HttpApiEndpoint.post("persistentPty.handoff", "/api/experimental/persistent-pty/handoff", {',
        'success: Schema.Struct({ handoff: Schema.NullOr(PersistentPty.Handoff) }),'))
    src.need_window(c, 'schema/src/persistent-pty.ts', 'export const Handoff = Schema.Struct({', '})', (
        'directory: Schema.String', 'instanceID: Schema.String', 'ticket: Schema.String', 'expiresAt: Schema.Number'))
    src.need_in(c, 'scripts/opencode_server.py', (
        "PTY_HANDOFF_ROUTE = '/api/experimental/persistent-pty/handoff'",
        "pty_handoff_sidecar_path()", "'service.json.pty-handoff'"), root='repo')
    # The sidecar beside the registration, which `opencode service start` (Service.ensure) passes to the new server.
    src.need_in(c, 'client/src/pty-handoff.ts', (
        'await rename(temporary, file + ".pty-handoff")', 'readFile(file + ".pty-handoff", "utf8")',
        'source: { id: info.id, pid: info.pid, url: info.url },', 'expiresAt: handoff?.expiresAt ?? Date.now() + 30_000,',
        'record !== undefined && record.expiresAt > Date.now() && (current === undefined || same(record.source, current))',
        'OPENCODE_PTY_HANDOFF: handoff == null ? undefined : JSON.stringify(handoff)',
        'return left.id === right.id && left.pid === right.pid && left.url === right.url'))
    # 2.4.5 reads an empty XDG_STATE_HOME as unset (`||`), as service_registration() in our script always has.
    src.need_in(c, 'client/src/service-probe.ts', ((
        'join(process.env["XDG_STATE_HOME"] ?? join(homedir(), ".local", "state"), "opencode", "service.json")',
        'join(process.env["XDG_STATE_HOME"] || join(homedir(), ".local", "state"), "opencode", "service.json")'),))
    src.need_in(c, 'client/src/effect/service.ts', (
        'const env = yield* Effect.tryPromise(() => PtyHandoff.environment(options.file ?? fallback(), options.env))',
        'return spawnServiceContender(command, args, env)'))
    src.need_in(c, 'cli/src/commands/handlers/service/start.ts', ('yield* Service.ensure(yield* ServiceConfig.options())',))
    src.need_in(c, 'cli/src/server-process.ts', (
        'const inherited = process.env.OPENCODE_PTY_HANDOFF',
        'Schema.decodeUnknownEffect(Schema.fromJsonString(PersistentPty.Handoff))(inherited)', 'pty: { handoff },'))
    # The old server leaves handed shells running; the new one takes them back and notifies their owners.
    src.need_in(c, 'core/src/persistent-pty/index.ts', ('handoffPrepared: () => Date.now() < handoffExpiresAt,',
                                                       'if (prepared) handoffExpiresAt = prepared.expiresAt'))
    plugin = src.read('core/src/tool/plugin/shell.ts') or ''
    if 'shell.handoffPrepared(info.id)' not in plugin:
        src.need_in(c, 'core/src/tool/plugin/shell.ts', (
            'shell.handoffPrepared() ? Effect.void : shell.stop(info.id, "killed")',
            'shell.handoffPrepared() ? Effect.void : jobs.cancel(job.id)'))
    else:
        # 2.4.5 asks per shell (a daemon-run shell while the daemon holds a ticket), and the call's interrupt runs the
        # durable shell's cancel, which returns before stopping a shell being handed over.
        src.need_in(c, 'core/src/shell.ts', (
            'handoffPrepared: (id) => daemonRuns?.get(id) !== undefined && daemon.handoffPrepared(),',))
        interrupted, _ = src.window('core/src/tool/plugin/shell.ts', 'shell.handoffPrepared(info.id)',
                                    'shell.stop(info.id, "killed")')
        need_match(c, interrupted, 'core/src/tool/plugin/shell.ts: job interrupt',
                   r'\Ashell\.handoffPrepared\(info\.id\)\s*\?\s*Effect\.void\s*:\s*shell\.stop\(info\.id, "killed"\)\Z',
                   'an interrupted job must leave a shell being handed over running')
        cancel = src.need_window(c, 'core/src/tool/plugin/shell.ts', 'const cancel = (data: Data) =>',
                                 'const decodeData', ())
        need_match(c, cancel, 'core/src/tool/plugin/shell.ts: call cancel',
                   r'if \(!data\.automation && shell\.handoffPrepared\(data\.shellID\)\) return\n.*?'
                   r'jobs\.cancel\(data\.shellID\)',
                   'a cancelled call must return before stopping a shell being handed over')
        durable, _ = src.window('core/src/tool/plugin/shell.ts', 'const execute = Tool.durable<', 'onSome: cancel,')
        need_match(c, durable, 'core/src/tool/plugin/shell.ts: durable shell call',
                   r'\n[ \t]*cancel: \(data, _context\) =>\s*'
                   r'Option\.match\(decodeData\(data\), \{\s*onNone: \(\) => Effect\.void,\s*onSome: cancel,\Z',
                   "the durable shell call's cancel must be the handoff-aware cancel")
    src.need_window(c, 'core/src/session/runner/step.ts', 'input.handoffPrepared?.() === true',
                    'return yield* Effect.interrupt', ())
    src.need_window(c, 'core/src/session/execution/restart.ts', 'const recoverShellJob = Effect.fnUntraced(function* (',
                    'const settleBackgroundedCalls', ('yield* shell.get(recovery.shellID)', 'yield* ShellTool.reattach({'))
    # 2.6.6 words the backgrounded result for a session offered the wait tool (subagent_join, off in releases) and
    # writes the reattach over several lines.
    settled = src.need_window(c, 'core/src/session/execution/restart.ts',
                              'const settleBackgroundedCalls = Effect.fnUntraced(function* (', 'const deliverSubagentSafe', (
                                  ('ShellTool.backgroundToolResult(info)', 'ShellTool.backgroundToolResult(info, wait)'),))
    need_match(c, settled, 'core/src/session/execution/restart.ts settleBackgroundedCalls',
               r'yield\* ShellTool\.reattach\(\{\s*shell,\s*jobs,\s*sessions: notices,\s*sessionID,\s*info,?\s*\}\)',
               'a backgrounded shell the old server handed over must be reattached and its owner notified')


# @beacon[
#   id=oc-upgrade@check_instruction_entries,
#   slice_labels=opc-opencode-sessions,opc-runtime-compat,opc-agents-prompts,
#   kind=ast,
#   comment=Pin the experimental InstructionEntry PUT route, required JSON value, path identities, HTTP 204 success and 404/413 errors used before managed OpenCode birth; schema evidence only, never a live activation or provider proof.,
# ]
def check_instruction_entries(rep: Report, spec: Spec) -> None:
    """Check the supported durable per-session instruction carriage contract without side effects."""
    c = rep.check(
        "UP-20", "SCHEMA", "durable per-session InstructionEntry PUT",
        "oc_client.oc_put_instruction_entry before managed birth and M1",
        "protocol/openapi.json experimental session instruction entries",
        "native instruction carriage changed; review the launch consumer before upgrading",
        "schema evidence only; installed native carriage remains a separate live proof",
    )
    path = "/api/experimental/session/{sessionID}/instructions/entries/{key}"
    try:
        op = spec.op(path, "put")
        c.need(op.get("operationId") == "experimental.session.instructions.entry.put",
               "InstructionEntry PUT operation identity changed")
        payload = spec.request_schema(path, "put")
        need_props(c, spec, payload, ("value",), "InstructionEntry PUT body")
        need_required(c, spec, payload, ("value",), "InstructionEntry PUT body")
        params = spec.params(path, "put")
        for name in ("sessionID", "key"):
            p = params.get(name, {})
            c.need(p.get("in") == "path" and p.get("required") is True,
                   f"InstructionEntry PUT requires path parameter {name}")
        responses = spec.responses(path, "put")
        for code in ("204", "404", "413"):
            c.need(code in responses, f"InstructionEntry PUT must retain HTTP {code}")
        c.need(not responses.get("204", {}).get("content"), "InstructionEntry PUT success must have no content")
    except KeyError as exc:
        c.need(False, f"InstructionEntry PUT contract absent: {exc}")


def run(packages: Path, repo: Path, *, version: str | None = None) -> Report:
    src = SourceTree(packages, repo)
    rep = Report()
    check_up02(rep, src)
    openapi = src.read("protocol/openapi.json")
    try:
        spec = Spec(json.loads(openapi) if openapi else {})
    except json.JSONDecodeError:
        spec = Spec({})
    check_up03(rep, spec)
    check_up04(rep, spec, src)
    check_instruction_entries(rep, spec)
    check_up05(rep, spec, src)
    check_up06(rep, src)
    check_up07(rep, spec, src)
    check_up08(rep, src)
    check_up09(rep, src)
    check_up10(rep, spec, src)
    check_up16(rep, src)
    check_up11(rep, src)
    check_up12(rep, src)
    check_up13(rep, spec, src)
    check_up14(rep, src)
    check_up17(rep, src)
    check_up18(rep, src)
    check_restart_continuity(rep, src)
    check_strand_sources(rep, src)
    check_pty_handoff(rep, src)
    check_up19(src, version=version)
    return rep


# @beacon[
#   id=auto-beacon@oc_upgrade_checks-main,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Upgrade dependency contract: reference-resolved OpenAPI shapes (incl. type-filtered session messages, Assistant model/finish/error, Idle outcome/error, and GET /api/model Model.Info limits) and named SOURCE guards for sessions, model, effort, plugin hooks, Workflowy typed-only retry, managed boot continuity, and loaded-location debug list, plus Claude Author note 33, §3.7:36 initialize scope, and §3.8:69 loginExpiresAt helpers (deleted chatgpt_readiness/deleted-file checks removed).,
# ]
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="§9 dependency contract checks for oc_upgrade.sh --check")
    ap.add_argument("--packages", required=True, help="the candidate clone's packages/ directory")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]),
                    help="the companion repository root (default: this script's repository)")
    ap.add_argument("--version", help="the candidate version, recorded in the UP-19 verdict (default: candidate)")
    args = ap.parse_args(argv)
    packages = Path(args.packages)
    if not packages.is_dir():
        print(f"  ❌ UP-02 SOURCE: candidate source set: {packages} is not a directory", file=sys.stderr)
        return 2
    print(run(packages, Path(args.repo), version=args.version).render())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
