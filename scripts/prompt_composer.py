"""Declarative, read-only prompt composition for OpenCode, Claude and Antigravity.

``config/prompt_slots.toml`` owns documents, slot actions and byte-exact assembly.
Prose is never an adaptation anchor. The fence-agnostic parser has at most two
frames: a declared block container and one leaf. Strict checks raise typed slot
faults; live composition uses the contract's non-blocking, text-preserving recovery.

Only the standard library is imported, including under ``python3 -I``. The
native context prose comes from declared overlay documents in the manifest.
Assignment parts read literal string assignments without importing a native host.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
from types import MappingProxyType
import tomllib
from typing import Any, Mapping, TypedDict


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "config" / "prompt_slots.toml"
_DEFAULT_RAW = DEFAULT_PATH
_DEFAULT_RESOLVED = DEFAULT_PATH.resolve()
_cache: tuple[tuple[Any, ...], SlotManifest] | None = None

TOKEN_RE = re.compile(r'<!--[ \t]*@(slot|end):(?P<id>[a-z][a-z0-9_]*)[ \t]*-->')
BLOCK_OPEN_RE = re.compile(r'^[ \t]*<!--[ \t]*@slot:(?P<id>[a-z][a-z0-9_]*)[ \t]*-->[ \t]*$')
BLOCK_CLOSE_RE = re.compile(r'^[ \t]*<!--[ \t]*@end:(?P<id>[a-z][a-z0-9_]*)[ \t]*-->[ \t]*$')
MALFORMED_HEAD_RE = re.compile(r'<!--[ \t]*@(?:slot|end):')
_LINES_RE = re.compile(r'([^\r\n]*)(\r\n|\n|$)')
_ID_RE = re.compile(r'[a-z][a-z0-9_]*')
# The one leak test for a rendered prompt or agent body: slot/end tokens, the legacy opencode-only
# override, and worker-only (the colon is optional, so the old trailing-colon form and a bare word
# both match). agent_catalog imports this owner rather than keeping a second copy.
LEAK_RE = re.compile(r'<!--\s*(?:@(?:slot|end):|/?opencode-only|worker-only):?', re.I)

# These inspect adapted doctrine, not intentional native runtime descriptions of
# absent tools. No legacy composer or native host module is imported.
RESIDUAL_OPENCODE_MARKERS = (
    re.compile(r"OpenCode['’]s own", re.I),
    re.compile(r"shell tool['’]s `workdir`"),
    re.compile(r"the `grep` and `glob` tools"),
    re.compile(r"`read` (?:tool|returns)"),
    re.compile(r"`outputPath`"),
    re.compile(r"plugin-provided", re.I),
)
CONDUCTOR_RESIDUAL_MARKERS = RESIDUAL_OPENCODE_MARKERS + (
    re.compile(r'`subagent`|\bsubagent tool\b', re.I),
    re.compile(r'\bthe context_status tool\b'),
)


class PromptCompositionError(ValueError):
    """A prompt source or declarative manifest cannot be composed."""


class PromptSlotError(PromptCompositionError):
    """Strict slot validation failed; exact faults remain machine-readable."""

    def __init__(self, message: str, *, faults: tuple[str, ...], doc_id: str):
        self.faults = tuple(faults)
        self.doc_id = doc_id
        super().__init__(message)


@dataclass(frozen=True)
class SlotManifest:
    """One validated, immutable, stat-keyed manifest snapshot."""

    path: Path
    documents: Mapping[str, Any]
    profiles: Mapping[str, Any]


class ComposedPrompt(TypedDict):
    text: str
    kind: str
    profile: str
    runtime: str
    agent: str | None
    doctrine_source: str
    sources: list[dict[str, str]]
    slots_applied: list[str]
    overrides: list[str]
    prompt_sha256: str
    bytes: int
    warnings: list[str]
    drifted: list[str]
    drift: list[str]


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PromptCompositionError(f"{where} must be a table")
    return value


def _string(value: Any, where: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value):
        raise PromptCompositionError(f"{where} must be a string" + ("" if empty else " and not empty"))
    return value


def _action(value: Any) -> Mapping[str, Any]:
    return {"action": value} if isinstance(value, str) else value


def _validate(data: dict[str, Any], path: Path) -> SlotManifest:
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise PromptCompositionError(f"{path}: schema_version must be 1")
    docs = _mapping(data.get("documents"), "documents")
    profiles = _mapping(data.get("profiles"), "profiles")
    if not docs or not profiles:
        raise PromptCompositionError(f"{path}: documents and profiles must not be empty")
    for doc_id, doc in docs.items():
        _mapping(doc, f"documents.{doc_id}")
        _string(doc.get("path"), f"documents.{doc_id}.path")
        slots = _mapping(doc.get("slots"), f"documents.{doc_id}.slots")
        for slot_id, spec in slots.items():
            where = f"documents.{doc_id}.slots.{slot_id}"
            if not _ID_RE.fullmatch(slot_id):
                raise PromptCompositionError(f"{where}: invalid slot ID")
            _mapping(spec, where)
            if spec.get("form") not in ("block", "inline"):
                raise PromptCompositionError(f"{where}: form must be block or inline")
            for flag in ("allow_inner_slots", "required"):
                if type(spec.get(flag, False)) is not bool:
                    raise PromptCompositionError(f"{where}.{flag} must be a boolean")
            if spec.get("allow_inner_slots", False) and spec["form"] != "block":
                raise PromptCompositionError(f"{where}: allow_inner_slots requires block form")
    routes: set[tuple[str, str, str]] = set()
    for profile_id, profile in profiles.items():
        where = f"profiles.{profile_id}"
        _mapping(profile, where)
        runtime = _string(profile.get("runtime"), f"{where}.runtime")
        role = _string(profile.get("role"), f"{where}.role")
        _string(profile.get("kind"), f"{where}.kind")
        _string(profile.get("ending", ""), f"{where}.ending", empty=True)
        parts = profile.get("parts")
        if not isinstance(parts, list) or not parts:
            raise PromptCompositionError(f"{where}.parts must be a non-empty array")
        used_docs = set()
        for part in parts:
            _mapping(part, f"{where}.parts")
            if ("doc" in part) == ("path" in part):
                raise PromptCompositionError(f"{where}: each part needs exactly one doc or path")
            if "doc" in part:
                if part["doc"] not in docs:
                    raise PromptCompositionError(f"{where}: unknown document {part['doc']!r}")
                used_docs.add(part["doc"])
                if "assignment" in part:
                    raise PromptCompositionError(f"{where}: assignment parts must name a path")
            else:
                _string(part["path"], f"{where}.parts.path")
                if "assignment" in part:
                    _string(part["assignment"], f"{where}.parts.assignment")
            if part.get("trim", "none") not in ("none", "strip", "rstrip", "rstrip_newlines"):
                raise PromptCompositionError(f"{where}: unknown part trim")
            _string(part.get("before", ""), f"{where}.parts.before", empty=True)
        slot_maps = _mapping(profile.get("slots"), f"{where}.slots")
        if set(slot_maps) != used_docs:
            raise PromptCompositionError(f"{where}: slot maps must name exactly the documents in parts")
        if profile.get("doctrine") not in used_docs:
            raise PromptCompositionError(f"{where}: doctrine must name a document in parts")
        for doc_id, actions in slot_maps.items():
            actions = _mapping(actions, f"{where}.slots.{doc_id}")
            if set(actions) != set(docs[doc_id]["slots"]):
                raise PromptCompositionError(f"{where}.slots.{doc_id}: unknown or missing slot action")
            route = (runtime, role, doc_id)
            if route in routes:
                raise PromptCompositionError(f"{where}: ambiguous runtime, role and document")
            routes.add(route)
            for slot_id, value in actions.items():
                action = _action(value)
                _mapping(action, f"{where}.slots.{doc_id}.{slot_id}")
                if action.get("action") not in ("keep_default", "omit", "replace"):
                    raise PromptCompositionError(f"{where}: unknown slot action for {slot_id}")
                if docs[doc_id]["slots"][slot_id].get("allow_inner_slots", False) and action["action"] == "replace":
                    raise PromptCompositionError(f"{where}: container slot {slot_id} cannot use replace")
                if action["action"] == "replace":
                    if ("text" in action) == ("fragment" in action):
                        raise PromptCompositionError(f"{where}: replace needs exactly one text or fragment")
                    key = "text" if "text" in action else "fragment"
                    _string(action[key], f"{where}.{slot_id}.{key}", empty=(key == "text"))
                _string(action.get("suffix", ""), f"{where}.{slot_id}.suffix", empty=True)
    return SlotManifest(path, _freeze(docs), _freeze(profiles))


def load_manifest(*, path: Path | None = None) -> SlotManifest:
    """Load TOML fail-closed, using one stat and no default-path resolve per call."""
    global _cache
    raw = _DEFAULT_RAW if path is None else Path(path)
    resolved = _DEFAULT_RESOLVED if raw == _DEFAULT_RAW else raw.absolute()
    try:
        stat = os.stat(resolved)
        key = (resolved, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if _cache is not None and _cache[0] == key:
            return _cache[1]
        data = tomllib.loads(resolved.read_bytes().decode("utf-8"))
        manifest = _validate(data, resolved)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise PromptCompositionError(f"{resolved}: cannot load prompt slot manifest: {error}") from error
    _cache = (key, manifest)
    return manifest


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise PromptCompositionError(f"{path}: cannot read prompt source: {error}") from error


def _decode(raw: bytes, path: Path) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeError as error:
        raise PromptCompositionError(f"{path}: prompt source is not UTF-8") from error


def _expand(text: str) -> str:
    if "{{OC_" not in text:
        return text
    import published_source
    for token, relative in (
        ("{{OC_SEAT}}", "scripts/oc_seat.sh"),
        ("{{OC_SH}}", "scripts/oc.sh"),
    ):
        if token in text:
            text = text.replace(token, str(published_source.stable_entry(relative, origin=__file__)))
    return text


def _replacement(action: Mapping[str, Any], form: str, eol: str) -> str:
    if "fragment" in action:
        path = ROOT / action["fragment"]
        text = _decode(_read(path), path)
        if form == "inline":
            if text.endswith("\r\n"):
                text = text[:-2]
            elif text.endswith("\n"):
                text = text[:-1]
    else:
        text = action["text"]
    text = _expand(text)
    if form == "block":
        eol = eol or "\n"
        text = text.replace("\r\n", "\n").replace("\n", eol)
        if text and not text.endswith(("\n", "\r")):
            text += eol
        suffix = action.get("suffix", "").replace("\r\n", "\n").replace("\n", eol)
    else:
        suffix = action.get("suffix", "")
    return text + _expand(suffix)


@dataclass
class _Frame:
    slot_id: str
    form: str
    open_line: int
    open_eol: str
    action: Mapping[str, Any]
    allow_inner: bool
    buf: list[str] = field(default_factory=list)
    tainted: bool = False


# @beacon[
#   id=prompt-composer@resolve_slots,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Resolves declared block and inline slots with a bounded two-frame stack; validates suppressed inner slots and implements all nine strict faults and non-blocking live recovery without guessing prose boundaries.,
# ]
def resolve_slots(text: str, *, doc_id: str, runtime: str, role: str, strict: bool = True,
                  manifest: SlotManifest | None = None, path: Path | None = None
                  ) -> tuple[str, list[str], list[str], list[str]]:
    """Return rendered text, applied IDs, exact faults and loud drift warnings.

    Only an intact, untainted closed frame executes its action. Faulted frames
    keep their buffered prose; an intact omitted outer still discards a faulted
    inner. EOF and illegal nesting unwind deterministically, never past depth 2.
    """
    manifest = load_manifest() if manifest is None else manifest
    if doc_id not in manifest.documents:
        raise PromptCompositionError(f"Unknown prompt document {doc_id!r}")
    doc = manifest.documents[doc_id]
    candidates = [p for p in manifest.profiles.values()
                  if p["runtime"] == runtime and p["role"] == role and doc_id in p["slots"]]
    if len(candidates) != 1:
        raise PromptCompositionError(f"No unambiguous prompt route for {runtime}, {role}, {doc_id}")
    actions, declarations = candidates[0]["slots"][doc_id], doc["slots"]
    source = Path(path) if path is not None else ROOT / doc["path"]
    stack: list[_Frame] = []
    out: list[str] = []
    seen_ids: set[str] = set()
    applied: list[str] = []
    faults: list[str] = []
    warnings: list[str] = []

    def emit(chunk: str) -> None:
        (stack[-1].buf if stack else out).append(chunk)

    def fault(code: str, line: int) -> None:
        faults.append(code)
        warnings.append(f"PROMPT SLOT DRIFT: {source}: line {line}: {code}")

    def unwind() -> _Frame:
        frame = stack.pop()
        emit("".join(frame.buf))
        return frame

    def open_slot(slot_id: str, form: str, line: int, eol: str) -> None:
        spec = declarations.get(slot_id, {})
        allow_inner = spec.get("allow_inner_slots", False)
        if len(stack) == 2:
            if allow_inner:
                fault(f"slot_unclosed:{stack[-1].slot_id}", line)
                unwind()
                fault(f"slot_nested:{stack[-1].slot_id}:{slot_id}", line)
                unwind()
            else:
                fault(f"slot_nested:{stack[-1].slot_id}:{slot_id}", line)
                unwind()
        elif stack and (not stack[0].allow_inner or allow_inner):
            fault(f"slot_nested:{stack[0].slot_id}:{slot_id}", line)
            unwind()
        stack.append(_Frame(slot_id, form, line, eol,
                            _action(actions.get(slot_id, "keep_default")), allow_inner))

    def close_slot(slot_id: str, form: str, line: int) -> None:
        if not stack:
            fault(f"slot_stray_end:{slot_id}@L{line}", line)
            return
        if len(stack) == 2 and slot_id == stack[0].slot_id:
            fault(f"slot_unclosed:{stack[-1].slot_id}", line)
            unwind()
        frame = stack[-1]
        if frame.slot_id != slot_id:
            fault(f"slot_id_mismatch:{frame.slot_id}:{slot_id}", line)
            unwind()
            return
        stack.pop()
        spec = declarations.get(slot_id)
        valid = not frame.tainted
        if form != frame.form or (spec is not None and spec["form"] != frame.form):
            fault(f"slot_form_mismatch:{slot_id}", line)
            valid = False
        if slot_id in seen_ids:
            fault(f"slot_duplicate:{slot_id}", line)
            valid = False
        if spec is None:
            fault(f"slot_undeclared:{slot_id}", line)
            valid = False
        interior = "".join(frame.buf)
        if valid:
            seen_ids.add(slot_id)
            suppressed = stack and stack[0].action["action"] == "omit"
            if not suppressed:
                action = frame.action["action"]
                if action == "omit":
                    interior = ""
                elif action == "replace":
                    interior = _replacement(frame.action, frame.form, frame.open_eol)
                applied.append(slot_id)
        emit(interior)

    last_line = 1
    for lineno, match in enumerate(_LINES_RE.finditer(text), 1):
        content, eol = match.groups()
        if not content and not eol:
            break
        last_line = lineno
        if block := BLOCK_OPEN_RE.fullmatch(content):
            open_slot(block["id"], "block", lineno, eol)
            continue
        if block := BLOCK_CLOSE_RE.fullmatch(content):
            close_slot(block["id"], "block", lineno)
            continue
        tokens = list(TOKEN_RE.finditer(content))
        token_starts = {token.start() for token in tokens}
        events = [(token.start(), token) for token in tokens]
        events.extend((head.start(), None) for head in MALFORMED_HEAD_RE.finditer(content)
                      if head.start() not in token_starts)
        cursor = 0
        for start, token in sorted(events, key=lambda event: event[0]):
            emit(content[cursor:start])
            if token is None:
                fault(f"slot_malformed@L{lineno}", lineno)
                if stack:
                    stack[-1].tainted = True
                cursor = start  # The malformed fragment stays verbatim in TEXT.
            else:
                if token[1] == "slot":
                    open_slot(token["id"], "inline", lineno, eol)
                else:
                    close_slot(token["id"], "inline", lineno)
                cursor = token.end()
        emit(content[cursor:])
        emit(eol)
    while stack:
        fault(f"slot_unclosed:{stack[-1].slot_id}", last_line)
        unwind()
    for slot_id, spec in declarations.items():
        if spec.get("required", False) and slot_id not in seen_ids:
            fault(f"slot_missing:{slot_id}", last_line)
    if strict and faults:
        raise PromptSlotError("\n".join(warnings), faults=tuple(faults), doc_id=doc_id)
    return "".join(out), applied, faults, warnings


def _assignment(text: str, name: str, path: Path) -> str:
    """Read an owned string assignment and its literal dependencies, without imports."""
    try:
        tree = ast.parse(text, filename=str(path))
        assignments = {target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
                       for target in node.targets if isinstance(target, ast.Name)}
        visiting: set[str] = set()

        def evaluate(node: ast.AST) -> str:
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Name):
                if node.id in visiting:
                    raise ValueError("cyclic string assignment")
                visiting.add(node.id)
                result = evaluate(assignments[node.id])
                visiting.remove(node.id)
                return result
            if isinstance(node, ast.JoinedStr):
                return "".join(evaluate(item) for item in node.values)
            if isinstance(node, ast.FormattedValue) and node.format_spec is None and node.conversion in (-1, 115):
                return evaluate(node.value)
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                return evaluate(node.left) + evaluate(node.right)
            raise ValueError("assignment must be a literal string expression")

        return evaluate(ast.Name(id=name))
    except (SyntaxError, KeyError, ValueError) as error:
        raise PromptCompositionError(f"{path}: cannot read string assignment {name}: {error}") from error


def _trim(text: str, mode: str) -> str:
    if mode == "strip":
        return text.strip()
    if mode == "rstrip":
        return text.rstrip()
    if mode == "rstrip_newlines":
        return text.rstrip("\n")
    return text


def _residuals(text: str, role: str, source: str) -> list[str]:
    patterns = CONDUCTOR_RESIDUAL_MARKERS if role == "conductor" else RESIDUAL_OPENCODE_MARKERS
    return [f"Residual OpenCode-only text in {source}: {match.group(0)!r}"
            for pattern in patterns for match in pattern.finditer(text)]


def _compose(profile_id: str, *, agent: str | None, strict: bool,
             source_overrides: dict[str, Path] | None, manifest: SlotManifest
             ) -> ComposedPrompt:
    if profile_id not in manifest.profiles:
        raise PromptCompositionError(f"Unknown prompt profile {profile_id!r}")
    profile = manifest.profiles[profile_id]
    overrides = source_overrides or {}
    pieces: list[str] = []
    sources: list[dict[str, str]] = []
    applied: list[str] = []
    drifted: list[str] = []
    drift: list[str] = []
    residuals: list[str] = []
    doctrine_source = ""
    for part in profile["parts"]:
        doc_id = part.get("doc")
        relative = manifest.documents[doc_id]["path"] if doc_id else part["path"]
        path = Path(overrides.get(doc_id or relative, overrides.get(relative, ROOT / relative)))
        raw = _read(path)
        text = _decode(raw, path)
        sources.append({"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()})
        if doc_id:
            if doc_id == profile["doctrine"]:
                doctrine_source = str(path)
            text, ids, faults, warnings = resolve_slots(
                text, doc_id=doc_id, runtime=profile["runtime"], role=profile["role"],
                strict=strict, manifest=manifest, path=path)
            applied.extend(ids)
            drifted.extend(faults)
            drift.extend(warnings)
        elif "assignment" in part:
            text = _assignment(text, part["assignment"], path)
        if profile.get("check_residuals", False) and (doc_id or part.get("check_residuals", False)):
            residuals.extend(_residuals(text, profile["role"], relative))
        text = _expand(text)
        pieces.append(part.get("before", "") + _trim(text, part.get("trim", "none")))
    warnings = drift + residuals
    if strict and residuals:
        raise PromptCompositionError("\n".join(residuals))
    text = "".join(pieces) + profile.get("ending", "")
    encoded = text.encode("utf-8")
    return {
        "text": text, "kind": profile["kind"], "profile": profile_id, "runtime": profile["runtime"],
        "agent": agent if agent is not None else profile.get("agent"),
        "doctrine_source": doctrine_source, "sources": sources,
        "slots_applied": applied, "overrides": list(applied),
        "prompt_sha256": hashlib.sha256(encoded).hexdigest(), "bytes": len(encoded),
        "warnings": warnings, "drifted": drifted, "drift": drift,
    }


# @beacon[
#   id=prompt-composer@compose,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Assembles one manifest profile from shared slot-marked doctrine and declared overlays with exact joiners, stable launcher expansion, source hashes and strict or non-blocking drift metadata; never imports a runtime host or activates a prompt.,
# ]
def compose(profile_id: str, *, agent: str | None = None, strict: bool = False,
            source_overrides: dict[str, Path] | None = None,
            manifest_path: Path | None = None) -> dict[str, Any]:
    """Compose a profile read-only; source overrides are keyed by document ID or path."""
    return _compose(profile_id, agent=agent, strict=strict, source_overrides=source_overrides,
                    manifest=load_manifest(path=manifest_path))


# @beacon[
#   id=prompt-composer@check_all_profiles,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Strictly composes every declared profile in config/prompt_slots.toml (19 profiles across OpenCode, Claude Code, and Antigravity, including role-matched Desk/Grill and native cast profiles), raising typed slot faults and reporting leaked slot or legacy markers through the one LEAK_RE and residual OpenCode mechanics in adapted doctrine.,
# ]
def check_all_profiles(*, manifest_path: Path | None = None) -> list[str]:
    """Validate every profile strictly; return non-slot diagnostics, or an empty list.

    The marker test is LEAK_RE, the one owner agent_catalog also uses.
    """
    manifest = load_manifest(path=manifest_path)
    warnings = []
    for profile_id in manifest.profiles:
        result = _compose(profile_id, agent=None, strict=True, source_overrides=None, manifest=manifest)
        warnings.extend(result["warnings"])
        if LEAK_RE.search(result["text"]):
            warnings.append(f"{profile_id}: leaked slot or legacy prompt marker")
    return warnings
