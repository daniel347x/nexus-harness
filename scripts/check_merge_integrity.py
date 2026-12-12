#!/usr/bin/env python3
"""Mechanical merge-integrity gate for a join/release branch (design [ap:CVFVMI] §4).

Four deterministic checks over the production files a branch changes:

1. symmetric three-way merge checks on every merge commit M(P1, P2) in MB(base, head)..head:
   1A a symbol one side added and the merge dropped, still missing at HEAD;
   1B a whole-file or single-function side drop, and a conflict resolved byte-identical to
      one parent while the other side's substantive lines vanish;
   1C a merge hunk that restored the pre-merge lines and lost the side's new ones;
2. branch-vs-base symbol and ``add_parser("<verb>")`` CLI-verb deletion;
3. non-merge hunk inversion and tuning-literal revert against a DAG-checked ancestor window
   anchored to the base commit's own timestamp;
4. AST duplicate definitions and dead residue after ``return`` / ``raise`` at HEAD.

Read-only toward the repository: it never writes the working tree, the index, refs or hooks.
Git I/O is batched: one rev-list for the DAG, one diff-tree --stdin stream for every
(old, new) pair, one persistent cat-file --batch for blob text, Python difflib for lines.

Run: python3 scripts/check_merge_integrity.py --base origin/main --head HEAD [--json]
Exit: 0 clean or fully waived, 1 unwaived findings, 2 invocation / git / waiver error.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import time
import tomllib
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import NamedTuple

SCOPE_PREFIXES = ("scripts/", "transcription-pane/", "proxy/", "plugins/", "config/")
TEST_COMPONENTS = frozenset({"tests", "fixtures"})
TEST_SUFFIXES = ("_test.py", ".test.js", ".test.ts", ".spec.js", ".spec.ts")
PY_SUFFIX = ".py"
JS_SUFFIXES = frozenset({".js", ".ts", ".mjs", ".cjs"})
FULL_SHA_RE = re.compile(r"[0-9a-f]{40}")
UPPER_CONST_RE = re.compile(r"[A-Z][A-Z0-9_]{1,}")
TUNING_RE = re.compile(
    r"\b(page_size|limit|timeout|DRAIN_PAGE|MAX_[A-Z0-9_]+|DEFAULT_[A-Z0-9_]+)\s*=\s*([^\s,)\]#]+)")
JS_SYMBOL_PATTERNS = (
    re.compile(r"^export\s+(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)", re.MULTILINE),
    re.compile(r"^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)", re.MULTILINE),
    re.compile(r"^(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)", re.MULTILINE),
    re.compile(r"^export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)", re.MULTILINE),
)
GUARDS_SUFFIXES = ("_RETIRED_SYMBOLS", "_RETIRED_APP_TEXT")
GUARDS_PREFIXES = ("RETIRED_",)
PUBLIC_KEYS = ("check", "code", "path", "line", "commit", "symbol", "detail", "allow_token")


class GateError(Exception):
    """An invocation, git or waiver-file problem: always exit code 2."""


class Commit(NamedTuple):
    sha: str
    parents: tuple
    time: int


class Record(NamedTuple):
    symbols: frozenset
    bodies: dict


EMPTY_RECORD = Record(frozenset(), {})


# ---------------------------------------------------------------- paths and lines

def is_scoped_prod_path(path: str) -> bool:
    """A production file inside the gate's scope prefixes, never a test or fixture."""
    if not path.startswith(SCOPE_PREFIXES):
        return False
    parts = path.split("/")
    if any(part in TEST_COMPONENTS for part in parts):
        return False
    name = parts[-1]
    if name.startswith("test_") or name.endswith(TEST_SUFFIXES):
        return False
    return True


def is_python_path(path: str) -> bool:
    return path.endswith(PY_SUFFIX)


def is_script_path(path: str) -> bool:
    return Path(path).suffix in JS_SUFFIXES


def substantive(line: str) -> bool:
    """A line that carries behaviour: not blank, not a ``#`` or ``//`` comment."""
    text = line.strip()
    return bool(text) and not text.startswith("#") and not text.startswith("//")


def substantive_lines(lines) -> list:
    return [line.strip() for line in lines if substantive(line)]


DEFINITION_LINE_RE = re.compile(r"^(?:async\s+def|def|class)\s+[A-Za-z_]")
CONSTANT_LINE_RE = re.compile(r"^[A-Z][A-Z0-9_]*\s*(?::|=)")
JS_DEFINITION_LINE_RE = re.compile(
    r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|class)\s+[A-Za-z_$]")
JS_BINDING_LINE_RE = re.compile(r"^export\s+(?:const|let|var)\s+[A-Za-z_$]")


def could_define(lines, path: str | None = None) -> bool:
    """Could these changed lines introduce or remove an extracted symbol?

    Symbols the gate extracts (def / async def / class / Class.method / UPPER_CASE constant,
    and the JS/TS function, class and export binding forms) can only appear or vanish
    through a line of one of those shapes, so a file whose changed lines carry none of
    them needs no parse at all. ``path`` picks the grammar; with no path both are tested,
    which is safe because this is only a prefilter.
    """
    python_shapes = path is None or is_python_path(path)
    script_shapes = path is None or is_script_path(path)
    for line in lines:
        if python_shapes and (DEFINITION_LINE_RE.match(line) or CONSTANT_LINE_RE.match(line)
                              or "add_parser(" in line):
            return True
        if script_shapes and (JS_DEFINITION_LINE_RE.match(line) or JS_BINDING_LINE_RE.match(line)):
            return True
    return False


def line_diff(old: str, new: str):
    """(added, deleted, replace_hunks) over substantive stripped lines."""
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    added, deleted, replaces = [], [], []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "replace":
            old_part = substantive_lines(old_lines[i1:i2])
            new_part = substantive_lines(new_lines[j1:j2])
            deleted.extend(old_part)
            added.extend(new_part)
            if old_part and new_part:
                replaces.append((old_part, new_part))
        elif tag == "delete":
            deleted.extend(substantive_lines(old_lines[i1:i2]))
        elif tag == "insert":
            added.extend(substantive_lines(new_lines[j1:j2]))
    return added, deleted, replaces


def stripped_line_set(text: str) -> set:
    return {line.strip() for line in text.splitlines() if line.strip()}


def tuning_values(lines) -> dict:
    """key -> set of literal values, for EVERY tracked tuning assignment in these lines.

    ``finditer`` rather than ``search``: one call can carry several tracked parameters
    (``r.get(timeout=5, limit=20)``), and dropping all but the first blinds check 3.
    """
    found = {}
    for line in lines:
        for match in TUNING_RE.finditer(line):
            found.setdefault(match.group(1), set()).add(match.group(2))
    return found


# ---------------------------------------------------------------- symbol extraction

def _body_text(lines, node) -> str:
    block = list(lines[node.lineno - 1:node.end_lineno])
    while block and not block[0].strip():
        block.pop(0)
    while block and not block[-1].strip():
        block.pop()
    return "\n".join(block)


def extract_python_symbols(source: str, with_verbs: bool = False):
    """(symbols, bodies): top-level def/class, Class.method, UPPER_CASE constants.

    ``with_verbs`` adds the ``cli:<verb>`` of every ``add_parser("<verb>")`` call; it costs a
    full AST walk, so only the branch-vs-base deletion check asks for it.
    """
    tree = ast.parse(source)
    lines = source.splitlines()
    symbols, bodies = set(), {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.add(node.name)
            bodies[node.name] = _body_text(lines, node)
        elif isinstance(node, ast.ClassDef):
            symbols.add(node.name)
            for inner in node.body:
                if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qualname = f"{node.name}.{inner.name}"
                    symbols.add(qualname)
                    bodies[qualname] = _body_text(lines, inner)
        else:
            targets = []
            if isinstance(node, ast.Assign):
                targets = [target for target in node.targets if isinstance(target, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                targets = [node.target]
            for target in targets:
                if UPPER_CONST_RE.fullmatch(target.id):
                    symbols.add(target.id)
    if with_verbs and "add_parser" in source:
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add_parser" and node.args):
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value:
                    symbols.add(f"cli:{first.value}")
    return frozenset(symbols), bodies


def extract_js_symbols(source: str) -> frozenset:
    names = set()
    for pattern in JS_SYMBOL_PATTERNS:
        names.update(match.group(1) for match in pattern.finditer(source))
    return frozenset(names)


class BlobReader:
    """One persistent ``git cat-file --batch`` for every blob the gate reads."""

    def __init__(self, repo: Path):
        self._proc = subprocess.Popen(
            ["git", "-C", str(repo), "cat-file", "--batch"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._cache = {}

    def get(self, sha):
        if not sha:
            return None
        if sha in self._cache:
            return self._cache[sha]
        if set(sha) == {"0"}:
            self._cache[sha] = None
            return None
        self._proc.stdin.write(sha.encode("ascii") + b"\n")
        self._proc.stdin.flush()
        self._read_one(sha)
        return self._cache[sha]

    def _read_one(self, sha):
        header = self._proc.stdout.readline().decode("utf-8", "replace").strip()
        parts = header.split()
        if len(parts) < 3 or parts[1] == "missing":
            self._cache[sha] = None
            return
        data = self._proc.stdout.read(int(parts[2]))
        self._proc.stdout.read(1)
        self._cache[sha] = data.decode("utf-8", "replace")

    def close(self):
        try:
            if self._proc.stdin and not self._proc.stdin.closed:
                self._proc.stdin.close()
            if self._proc.stdout:
                self._proc.stdout.close()
            self._proc.wait(timeout=10)
        except Exception:
            self._proc.kill()


class SymbolIndex:
    """Per-blob memoized symbol extraction: identical blobs are parsed at most once."""

    def __init__(self, reader: BlobReader):
        self._reader = reader
        self._cache = {}

    def get(self, path: str, sha, with_verbs: bool = False) -> Record:
        if not sha:
            return EMPTY_RECORD
        key = (sha, Path(path).suffix, with_verbs)
        if key in self._cache:
            return self._cache[key]
        text = self._reader.get(sha)
        if text is None:
            record = EMPTY_RECORD
        elif is_python_path(path):
            try:
                symbols, bodies = extract_python_symbols(text, with_verbs)
            except SyntaxError:
                symbols, bodies = frozenset(), {}
            record = Record(symbols, bodies)
        elif is_script_path(path):
            record = Record(extract_js_symbols(text), {})
        else:
            record = EMPTY_RECORD
        self._cache[key] = record
        return record


# ---------------------------------------------------------------- check 4 (pure function)

def _decorator_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _decorator_name(node.func)
    return None


def _accessor_kind(node) -> str | None:
    kinds = set()
    for decorator in node.decorator_list:
        name = _decorator_name(decorator)
        if name in ("property", "cached_property"):
            kinds.add("property")
        elif name in ("setter", "deleter", "getter"):
            kinds.add(name)
        elif name == "overload":
            kinds.add("overload")
    if "overload" in kinds:
        return "overload"
    if len(kinds) == 1:
        return next(iter(kinds))
    return None


def _whitelisted_group(defs) -> bool:
    """@overload stubs, and @property with its @x.setter / @x.deleter / @x.getter pairs."""
    kinds = [_accessor_kind(node) for node in defs]
    if "overload" in kinds:
        return True
    if None in kinds:
        return False
    if len(set(kinds)) != len(kinds):
        return False
    return "property" in kinds or {"setter", "deleter"} <= set(kinds)


def _scan_tree(tree):
    """(scopes, dead statements) in ONE walk: module and class bodies, and every block."""
    scopes = [(None, tree.body)]
    dead = []
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            scopes.append((node.name, node.body))
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if not isinstance(block, list) or id(block) in seen:
                continue
            seen.add(id(block))
            for previous, following in zip(block, block[1:]):
                if isinstance(previous, (ast.Return, ast.Raise)):
                    dead.append(following)
    return scopes, dead


# @beacon[
#   id=check-merge-integrity@check_python_ast,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Check 4 over one Python source: duplicate def/class names per scope (property/overload whitelisted) and dead statements after an unconditional return/raise.,
# ]
def check_python_ast(path: str, source: str) -> list:
    """Check 4 findings for one Python file, as finding records without a commit."""
    findings = []
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        return [{
            "check": "4", "code": "syntax_error", "path": path, "line": exc.lineno,
            "commit": None, "symbol": None,
            "detail": f"cannot parse at HEAD: {exc.msg}",
            "allow_token": f"{path}:syntax_error",
        }]
    scopes, dead = _scan_tree(tree)
    for scope_name, body in scopes:
        groups = {}
        for statement in body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                groups.setdefault(statement.name, []).append(statement)
        for name, defs in groups.items():
            if len(defs) < 2 or _whitelisted_group(defs):
                continue
            qualname = f"{scope_name}.{name}" if scope_name else name
            for duplicate in defs[1:]:
                findings.append({
                    "check": "4", "code": "duplicate_definition", "path": path,
                    "line": duplicate.lineno, "commit": None, "symbol": qualname,
                    "detail": f"{qualname} is defined {len(defs)} times in the same scope",
                    "allow_token": f"{path}:{qualname}",
                })
    for statement in dead:
        findings.append({
            "check": "4", "code": "dead_post_return_raise", "path": path,
            "line": statement.lineno, "commit": None, "symbol": f"L{statement.lineno}",
            "detail": f"line {statement.lineno} is unreachable after an unconditional return/raise",
            "allow_token": f"{path}:L{statement.lineno}",
        })
    return findings


# ---------------------------------------------------------------- waivers

def _patterns_match(name: str) -> bool:
    return name.endswith(GUARDS_SUFFIXES) or name.startswith(GUARDS_PREFIXES)


def _literal_names(value):
    """A dict of rel-path -> symbols, or a flat str collection; never executes the file."""
    try:
        return ast.literal_eval(value)
    except (ValueError, TypeError):
        pass
    # frozenset({...}) is not literal_eval-able; unfold the call safely.
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in ("set", "frozenset"):
        if len(value.args) == 1:
            return _literal_names(value.args[0])
        return []
    if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
        return [_literal_names(item) for item in value.elts]
    if isinstance(value, ast.Dict):
        return {_literal_names(key): _literal_names(val) for key, val in zip(value.keys, value.values)}
    raise ValueError("unsupported guard constant")


def load_guard_retirements(path: Path):
    """(by_path, flat) retired symbols from the guards file, parsed strictly, never executed."""
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GateError(f"cannot read guards file {path}: {exc}") from None
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        raise GateError(f"cannot parse guards file {path}: {exc}") from None
    by_path, flat = {}, set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = [target.id for target in node.targets if isinstance(target, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        else:
            continue
        for name in names:
            if not _patterns_match(name):
                continue
            try:
                value = _literal_names(node.value)
            except (ValueError, SyntaxError):
                raise GateError(f"guards constant {name} in {path} is not a literal collection") from None
            if isinstance(value, dict):
                for rel, symbols in value.items():
                    if not isinstance(rel, str):
                        continue
                    if isinstance(symbols, str):
                        symbols = [symbols]
                    by_path.setdefault(rel, set()).update(str(symbol) for symbol in symbols)
            elif isinstance(value, (list, tuple, set, frozenset)):
                flat.update(str(symbol) for symbol in value)
            elif isinstance(value, str):
                flat.add(value)
            else:
                raise GateError(f"guards constant {name} in {path} has an unsupported shape")
    return by_path, flat


def load_allow_file(path: Path) -> list:
    """Validated ``[[allow]]`` entries: non-empty strings path, symbol_or_commit, why."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise GateError(f"cannot read --allow-file {path}: {exc}") from None
    except tomllib.TOMLDecodeError as exc:
        raise GateError(f"cannot parse --allow-file {path}: {exc}") from None
    entries = data.get("allow")
    if not isinstance(entries, list):
        raise GateError(f"--allow-file {path} must hold one or more [[allow]] entries")
    checked = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise GateError(f"--allow-file {path}: [[allow]] #{index + 1} is not a table")
        for key in ("path", "symbol_or_commit", "why"):
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                raise GateError(f"--allow-file {path}: [[allow]] #{index + 1} needs a non-empty {key!r}")
        checked.append(entry)
    return checked


class Waivers:
    def __init__(self, by_path, flat, allow, entries):
        self.by_path = by_path
        self.flat = flat
        self.allow = list(allow)
        self.entries = entries

    @classmethod
    def from_options(cls, repo: Path, options) -> "Waivers":
        by_path, flat = {}, set()
        if options.retired_from_guards is not None:
            guards = Path(options.retired_from_guards)
            if not guards.is_absolute():
                guards = repo / guards
            if not guards.is_file():
                raise GateError(f"guards file not found: {guards}")
            by_path, flat = load_guard_retirements(guards)
        entries = load_allow_file(Path(options.allow_file)) if options.allow_file else []
        return cls(by_path, flat, options.allow, entries)

    def _path_symbol_match(self, path, name) -> bool:
        return any(name in symbols and (path == rel or path.endswith("/" + rel))
                   for rel, symbols in self.by_path.items())

    def _guard_hit(self, finding) -> bool:
        """A retirement declared in the guards file waives only a deletion/drop finding.

        Guard constants name deleted code (Check 1A drops and Check 2 deletions); they must
        never forgive a Check 3 revert or a Check 4 duplicate/dead definition that merely
        reuses a retired name. A qualified ``Class.method`` also matches its owning class
        (every method of a retired class) and its bare non-dunder method name (a retired
        named method), since the guards list those either qualified or bare.
        """
        if finding.get("check") not in ("1A", "2"):
            return False
        symbol = finding.get("symbol")
        if not symbol:
            return False
        path = finding["path"]
        names = {symbol}
        if "." in symbol:
            owner = symbol.split(".", 1)[0]
            member = symbol.rsplit(".", 1)[-1]
            names.add(owner)
            if not (member.startswith("__") and member.endswith("__")):
                names.add(member)
        for name in names:
            if name in self.flat or self._path_symbol_match(path, name):
                return True
        return False

    @staticmethod
    def _token_hit(finding, token: str) -> bool:
        if token == finding.get("allow_token"):
            return True
        if finding.get("symbol") and token == f"{finding['path']}:{finding['symbol']}":
            return True
        prefix = f"{finding['path']}:"
        if token.startswith(prefix):
            rest = token[len(prefix):]
            if len(rest) >= 7:
                for sha in (finding.get("commit"), finding.get("_ancestor")):
                    if sha and sha.startswith(rest):
                        return True
        return False

    def _entry_hit(self, finding, entry) -> bool:
        if entry["path"] != finding["path"]:
            return False
        value = entry["symbol_or_commit"]
        if finding.get("symbol") == value:
            return True
        if finding.get("allow_token") == f"{finding['path']}:{value}":
            return True
        if len(value) >= 7:
            for sha in (finding.get("commit"), finding.get("_ancestor")):
                if sha and sha.startswith(value):
                    return True
        return False

    def waiver_for(self, finding):
        if self._guard_hit(finding):
            return "guards"
        if any(self._token_hit(finding, token) for token in self.allow):
            return "--allow"
        if any(self._entry_hit(finding, entry) for entry in self.entries):
            return "--allow-file"
        return None


# ---------------------------------------------------------------- git access

class Git:
    def __init__(self, repo: Path):
        self.repo = repo

    def run(self, *args, input_text: str | None = None) -> str:
        try:
            proc = subprocess.run(
                ["git", "-C", str(self.repo), *args], input=input_text,
                capture_output=True, text=True, encoding="utf-8", errors="replace")
        except OSError as exc:
            raise GateError(f"cannot run git: {exc}") from None
        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout).strip()
            raise GateError(f"git {args[0]} failed ({proc.returncode}): {message}")
        return proc.stdout

    def rev_parse(self, ref: str) -> str:
        try:
            return self.run("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()
        except GateError as exc:
            raise GateError(f"cannot resolve {ref!r}: {exc}") from None

    def merge_base(self, first: str, second: str) -> str:
        try:
            return self.run("merge-base", first, second).strip()
        except GateError as exc:
            raise GateError(f"no merge base for {first[:9]} and {second[:9]}: {exc}") from None

    def commits_between(self, base: str, head: str) -> list:
        output = self.run("rev-list", "--parents", "--format=%H %P|%ct", f"{base}..{head}")
        commits = []
        for line in output.splitlines():
            if "|" not in line:
                continue
            left, stamp = line.split("|", 1)
            parts = left.split()
            commits.append(Commit(parts[0], tuple(parts[1:]), int(stamp)))
        return commits

    def base_timestamp(self, base: str) -> int:
        try:
            return int(self.run("log", "-1", "--format=%ct", base).strip())
        except (GateError, ValueError) as exc:
            raise GateError(f"cannot read the commit time of {base[:9]}: {exc}") from None

    def ancestor_commits(self, base: str, paths, window_days: int) -> list:
        """(sha, first parent, stamp) for the base-reachable non-merge commits touching paths.

        No ``--first-parent``: commits on merged feature/train branches are ancestors too,
        and hiding them blinded check 3 to every revert of a merged change. The cutoff is
        anchored to ``base``'s own commit timestamp, never wall-clock now, so a historical
        or reproduced run over the same refs returns the same ancestors.
        """
        cutoff = self.base_timestamp(base) - int(window_days) * 86400
        output = self.run("log", "--no-merges", "--format=%H %P|%ct", base, "--", *sorted(paths))
        ancestors = []
        for line in output.splitlines():
            if "|" not in line:
                continue
            left, stamp = line.split("|", 1)
            parts = left.split()
            if not parts:
                continue
            stamp_value = int(stamp)
            if stamp_value < cutoff:
                continue
            ancestors.append((parts[0], parts[1] if len(parts) > 1 else None, stamp_value))
        return ancestors

    def graph(self, first: str, second: str) -> list:
        """``(sha, parents)`` lines, parents always before children, for both tips' history."""
        output = self.run(
            "rev-list", "--parents", "--topo-order", "--reverse", first, second)
        return output.splitlines()


class CommitDag:
    """True ancestry over every commit reachable from the base and head tips.

    One bitmask per commit (bit *i* = the *i*-th commit of the parents-first order), so an
    ancestry question is a bit test. Never a timestamp comparison: clock skew and rebased
    commits with older stamps on sibling branches cannot be misclassified as ancestors.
    """

    def __init__(self, lines):
        order, parents = [], {}
        for line in lines:
            parts = line.split()
            if not parts:
                continue
            order.append(parts[0])
            parents[parts[0]] = tuple(parts[1:])
        self.parents = parents
        self._index = {sha: position for position, sha in enumerate(order)}
        self._masks = {}
        for sha in order:
            mask = 1 << self._index[sha]
            for parent in parents[sha]:
                mask |= self._masks.get(parent, 0)
            self._masks[sha] = mask

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        if ancestor == descendant:
            return True
        position = self._index.get(ancestor)
        mask = self._masks.get(descendant)
        if position is None or mask is None:
            return False
        return bool(mask >> position & 1)


def load_tree(git: Git, commit: str) -> dict:
    """Scoped production path -> blob sha for one commit state."""
    output = git.run("ls-tree", "-r", commit, "--", *SCOPE_PREFIXES)
    files = {}
    for line in output.splitlines():
        meta, tab, path = line.partition("\t")
        if not tab:
            continue
        parts = meta.split()
        if len(parts) >= 3 and is_scoped_prod_path(path):
            files[path] = parts[2]
    return files


def resolve_repo(path: str) -> Path:
    try:
        proc = subprocess.run(
            ["git", "-C", path, "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        raise GateError(f"cannot run git: {exc}") from None
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout).strip()
        raise GateError(f"not a git repository: {path} ({message})")
    return Path(proc.stdout.strip())


# ---------------------------------------------------------------- the gate

class Gate:
    def __init__(self, git: Git, options, waivers: Waivers):
        self.git = git
        self.options = options
        self.waivers = waivers
        self.reader = BlobReader(git.repo)
        self.index = SymbolIndex(self.reader)
        self.trees = {}
        self.diffs = {}
        self._line_cache = {}
        self._line_set_cache = {}
        self._line_count_cache = {}
        self._dag = None
        self._transitions = {}
        self.findings = []
        self._seen = set()
        self.base = self.head = self.merge_base_sha = ""
        self.commits = []
        self.merges = []
        self.merge_context = []
        self.check3_pairs = set()

    # -- bookkeeping ---------------------------------------------------------
    def tree(self, commit: str) -> dict:
        if commit not in self.trees:
            self.trees[commit] = load_tree(self.git, commit)
        return self.trees[commit]

    def diff(self, old: str, new: str) -> dict:
        return self.diffs.get((old, new), {})

    def lines(self, old_sha, new_sha):
        """(added, deleted, replace hunks) for one blob pair, computed once."""
        key = (old_sha, new_sha)
        if key not in self._line_cache:
            self._line_cache[key] = line_diff(
                self.reader.get(old_sha) or "", self.reader.get(new_sha) or "")
        return self._line_cache[key]

    def line_set(self, sha) -> set:
        if sha not in self._line_set_cache:
            self._line_set_cache[sha] = stripped_line_set(self.reader.get(sha) or "")
        return self._line_set_cache[sha]

    def line_counts(self, sha) -> Counter:
        """Multiset of substantive stripped lines in one blob: counts, not just presence."""
        if sha not in self._line_count_cache:
            text = self.reader.get(sha) or ""
            self._line_count_cache[sha] = Counter(substantive_lines(text.splitlines()))
        return self._line_count_cache[sha]

    def unaccounted_additions(self, base_sha, side_sha, merge_sha, head_sha) -> list:
        """Substantive lines ``side`` added above ``base`` that neither merge nor HEAD kept.

        A line already present in ``base`` (``return None``, ``else:``, ``continue``) is
        accounted only up to its base count plus what ``side`` added, so one boilerplate
        copy elsewhere in the file can never excuse a dropped patch. ``HEAD`` counts as a
        fix-forward restoration.
        """
        base = self.line_counts(base_sha)
        extra = self.line_counts(side_sha) - base
        if not extra:
            return []
        merge = self.line_counts(merge_sha)
        head = self.line_counts(head_sha)
        return [line for line, count in extra.items()
                if max(merge.get(line, 0), head.get(line, 0)) < base.get(line, 0) + count]

    def net_new_lines(self, old_sha, new_sha, lines) -> list:
        """The lines among ``lines`` whose count in ``new`` genuinely exceeds ``old``'s."""
        old_counts = self.line_counts(old_sha)
        new_counts = self.line_counts(new_sha)
        return [line for line in lines if new_counts.get(line, 0) > old_counts.get(line, 0)]

    def commit_dag(self) -> "CommitDag":
        if self._dag is None:
            self._dag = CommitDag(self.git.graph(self.base, self.head))
        return self._dag

    def add_finding(self, check, code, path, detail, *, line=None, commit=None,
                    symbol=None, allow_token=None, ancestor=None):
        key = (check, code, path, line, commit, symbol, allow_token)
        if key in self._seen:
            return
        self._seen.add(key)
        finding = {
            "check": check, "code": code, "path": path, "line": line,
            "commit": commit, "symbol": symbol, "detail": detail,
            "allow_token": allow_token or f"{path}:{line}",
        }
        if ancestor:
            finding["_ancestor"] = ancestor
        self.findings.append(finding)

    # -- batched git I/O -----------------------------------------------------
    def load_diffs(self, pairs, paths=None):
        ordered = sorted({(old, new) for old, new in pairs})
        if not ordered:
            return
        # git diff-tree --stdin reads "<commit> <parent>": the diff runs parent -> commit, i.e.
        # right -> left, and --always prints the commit id line once per pair even when the diff
        # is empty. Send each pair as "<new> <old>" so the stream diffs old -> new, and align the
        # groups with the request order (pairs may share a side).
        request = "".join(f"{new} {old}\n" for old, new in ordered)
        command = ["diff-tree", "--stdin", "--always", "-r", "--raw", "--no-renames"]
        if paths:
            command.extend(["--", *sorted(paths)])
        output = self.git.run(*command, input_text=request)
        current = None
        index = -1
        for line in output.splitlines():
            if line.startswith(":"):
                if current is None:
                    raise GateError(f"diff-tree output without a pair header: {line!r}")
                meta, tab, path = line.partition("\t")
                if not tab:
                    raise GateError(f"diff-tree entry without a path: {line!r}")
                fields = meta[1:].split()
                if len(fields) < 5:
                    raise GateError(f"malformed diff-tree entry: {line!r}")
                old_mode, new_mode, old_sha, new_sha, status = fields[:5]
                current[path] = (status[:1], None if set(old_sha) == {"0"} else old_sha,
                                 None if set(new_sha) == {"0"} else new_sha)
            elif FULL_SHA_RE.fullmatch(line):
                index += 1
                if index >= len(ordered):
                    raise GateError("diff-tree returned more pairs than were requested")
                current = self.diffs.setdefault(ordered[index], {})
            elif line.strip():
                raise GateError(f"unexpected diff-tree output: {line!r}")
        if index + 1 != len(ordered):
            raise GateError(
                f"diff-tree returned {index + 1} pair headers for {len(ordered)} requested pairs")

    # -- check 1 ------------------------------------------------------------
    def check_merge_sides(self):
        for merge, first, second, merge_base_sha in self.merge_context:
            merge_tree = self.tree(merge)
            head_tree = self.tree(self.head)
            for side, other in ((first, second), (second, first)):
                for path, entry in self.diff(merge_base_sha, side).items():
                    if not is_scoped_prod_path(path):
                        continue
                    status, old_sha, new_sha = entry
                    if status == "D" or new_sha is None:
                        continue
                    self._check_1a(merge, merge_base_sha, side, path, old_sha, new_sha,
                                   merge_tree, head_tree)
                    self._check_1b_file(merge, side, other, merge_base_sha, path,
                                        old_sha, new_sha)
            both_sides = set(self.diff(merge_base_sha, first)) & set(self.diff(merge_base_sha, second))
            self._check_1b_onesided(merge, first, second, merge_base_sha)
            for path in sorted(both_sides):
                if not is_scoped_prod_path(path) or not is_python_path(path):
                    continue
                self._check_1b_functions(merge, first, second, merge_base_sha, path)
            for side in (first, second):
                self._check_1c(merge, merge_base_sha, side)

    def _check_1a(self, merge, merge_base_sha, side, path, old_sha, new_sha, merge_tree, head_tree):
        added_lines, _deleted, _replaces = self.lines(old_sha, new_sha)
        if not could_define(added_lines, path):
            return
        added = self.index.get(path, new_sha).symbols - self.index.get(path, old_sha).symbols
        if not added:
            return
        at_merge = self.index.get(path, merge_tree.get(path)).symbols
        at_head = self.index.get(path, head_tree.get(path)).symbols
        for symbol in sorted(added):
            if symbol in at_merge or symbol in at_head:
                continue
            self.add_finding(
                "1A", "dropped_added_symbol", path,
                f"{side[:9]} added {symbol} and merge {merge[:9]} dropped it (still gone at HEAD)",
                commit=merge, symbol=symbol, allow_token=f"{path}:{symbol}")

    def _check_1b_file(self, merge, side, other, merge_base_sha, path, old_sha, new_sha):
        if new_sha == old_sha:
            return
        if self.tree(other).get(path) != old_sha:
            return
        merge_sha = self.tree(merge).get(path)
        if merge_sha == new_sha:
            return
        head_sha = self.tree(self.head).get(path)
        detail_side = None
        if merge_sha == old_sha:
            additions = self.line_counts(new_sha) - self.line_counts(old_sha)
            restored = head_sha == new_sha or (
                bool(additions)
                and not self.unaccounted_additions(old_sha, new_sha, old_sha, head_sha))
            if restored:
                return
            detail_side = f"merge {merge[:9]} reverted {path} to the merge base"
        else:
            unaccounted = self.unaccounted_additions(old_sha, new_sha, merge_sha, head_sha)
            if not unaccounted:
                return
            detail_side = (f"merge {merge[:9]} lost {len(unaccounted)} substantive line(s) "
                           f"{side[:9]} added to {path}")
        self.add_finding(
            "1B", "evil_merge_side_drop", path, detail_side,
            commit=merge, allow_token=f"{path}:{merge[:9]}")

    def _check_1b_onesided(self, merge, first, second, merge_base_sha):
        merge_tree = self.tree(merge)
        head_tree = self.tree(self.head)
        base_tree = self.tree(merge_base_sha)
        for path in sorted(set(self.diff(merge_base_sha, first)) & set(self.diff(merge_base_sha, second))):
            if not is_scoped_prod_path(path):
                continue
            base_sha = base_tree.get(path)
            first_sha = self.tree(first).get(path)
            second_sha = self.tree(second).get(path)
            merge_sha = merge_tree.get(path)
            if first_sha == base_sha or second_sha == base_sha or first_sha == second_sha:
                continue
            if merge_sha != first_sha and merge_sha != second_sha:
                continue
            if merge_sha == second_sha:
                dropped, kept = first, second
            else:
                dropped, kept = second, first
            dropped_sha = first_sha if dropped == first else second_sha
            unaccounted = self.unaccounted_additions(
                base_sha, dropped_sha, merge_sha, head_tree.get(path))
            if not unaccounted:
                continue
            self.add_finding(
                "1B", "onesided_conflict_resolution", path,
                f"merge {merge[:9]} took {kept[:9]}'s file whole and lost "
                f"{len(unaccounted)} substantive line(s) {dropped[:9]} added",
                commit=merge, allow_token=f"{path}:{merge[:9]}")

    def _check_1b_functions(self, merge, first, second, merge_base_sha, path):
        for side, other in ((first, second), (second, first)):
            base_record = self.index.get(path, self.tree(merge_base_sha).get(path))
            side_record = self.index.get(path, self.tree(side).get(path))
            other_record = self.index.get(path, self.tree(other).get(path))
            merge_record = self.index.get(path, self.tree(merge).get(path))
            head_record = self.index.get(path, self.tree(self.head).get(path))
            for name, body in side_record.bodies.items():
                if body == base_record.bodies.get(name):
                    continue
                if other_record.bodies.get(name) != base_record.bodies.get(name):
                    continue
                if merge_record.bodies.get(name) != base_record.bodies.get(name):
                    continue
                if head_record.bodies.get(name) != base_record.bodies.get(name):
                    continue
                if name not in merge_record.bodies or name not in head_record.bodies:
                    continue
                self.add_finding(
                    "1B", "evil_merge_side_drop", path,
                    f"{side[:9]} changed {name} and merge {merge[:9]} reverted it to the merge base",
                    commit=merge, symbol=name, allow_token=f"{path}:{name}")

    def _check_1c(self, merge, merge_base_sha, side):
        head_tree = self.tree(self.head)
        for path, entry in self.diff(merge_base_sha, side).items():
            if not is_scoped_prod_path(path):
                continue
            status, old_sha, new_sha = entry
            if status == "D" or new_sha is None:
                continue
            _added, _deleted, replaces = self.lines(old_sha, new_sha)
            if not replaces:
                continue
            merge_sha = self.tree(merge).get(path)
            head_sha = head_tree.get(path)
            merge_lines = self.line_set(merge_sha)
            head_lines = self.line_set(head_sha)
            old_counts = self.line_counts(old_sha)
            merge_counts = self.line_counts(merge_sha)
            head_counts = self.line_counts(head_sha)
            for old_hunk, new_hunk in replaces:
                # A boilerplate line that already existed in base proves nothing was kept, and presence alone cannot
                # tell a base copy elsewhere from the copy this hunk added. Test the lines the side genuinely
                # introduced: by presence while any is brand new, by multiset count when every one already existed.
                brand_new = [line for line in new_hunk if old_counts.get(line, 0) == 0]
                if brand_new:
                    gone = all(line not in merge_lines and line not in head_lines for line in brand_new)
                else:
                    net_new = self.net_new_lines(old_sha, new_sha, new_hunk)
                    if net_new:
                        gone = all(max(merge_counts.get(line, 0), head_counts.get(line, 0))
                                   <= old_counts.get(line, 0) for line in net_new)
                    else:
                        gone = all(line not in merge_lines and line not in head_lines for line in new_hunk)
                if not gone:
                    continue
                if not all(line in merge_lines and line in head_lines for line in old_hunk):
                    continue
                self.add_finding(
                    "1C", "reverted_merge_hunk", path,
                    f"merge {merge[:9]} restored pre-merge lines that {side[:9]} replaced",
                    commit=merge, allow_token=f"{path}:{merge[:9]}")

    # -- check 2 ------------------------------------------------------------
    def check_branch_vs_base(self):
        for path, (status, old_sha, new_sha) in sorted(self.diff(self.base, self.head).items()):
            if not is_scoped_prod_path(path):
                continue
            if status != "D":
                _added, deleted_lines, _replaces = self.lines(old_sha, new_sha)
                if not could_define(deleted_lines, path):
                    continue
            before = self.index.get(path, old_sha, with_verbs=True).symbols
            after = self.index.get(path, new_sha, with_verbs=True).symbols
            for symbol in sorted(before - after):
                code = "deleted_cli_verb" if symbol.startswith("cli:") else "deleted_symbol"
                self.add_finding(
                    "2", code, path, f"{symbol} is present in base and gone at HEAD",
                    symbol=symbol, allow_token=f"{path}:{symbol}")

    # -- check 3 ------------------------------------------------------------
    def collect_check3_pairs(self, pairs):
        non_merge = [commit for commit in self.commits if len(commit.parents) == 1]
        if not non_merge:
            return
        for commit in non_merge:
            pairs.add((commit.parents[0], commit.sha))

    def check_non_merge_reverts(self):
        non_merge = [commit for commit in self.commits if len(commit.parents) == 1]
        if not non_merge:
            return
        touched = set()
        for commit in non_merge:
            for path in self.diff(commit.parents[0], commit.sha):
                if is_scoped_prod_path(path):
                    touched.add(path)
        if not touched:
            return
        ancestors = self.git.ancestor_commits(self.base, touched, self.options.window_days)
        for sha, parent, _stamp in ancestors:
            if parent:
                self.check3_pairs.add((parent, sha))
        self.load_diffs(self.check3_pairs, paths=touched)
        dag = self.commit_dag()
        ancestors_for, branch_for = {}, {}
        for sha, parent, _stamp in ancestors:
            if not parent:
                continue
            for path in self.diff(parent, sha):
                if path in touched:
                    ancestors_for.setdefault(path, []).append((sha, parent))
        for commit in non_merge:
            for path in self.diff(commit.parents[0], commit.sha):
                if path in touched:
                    branch_for.setdefault(path, []).append((commit.sha, commit.parents[0]))
        self._transitions = {}
        for sha, parent, _stamp in ancestors:
            if parent:
                for path, entry in self.diff(parent, sha).items():
                    if path in touched:
                        self._record_transitions(sha, path, entry)
        for commit in non_merge:
            for path, entry in self.diff(commit.parents[0], commit.sha).items():
                if path in touched:
                    self._record_transitions(commit.sha, path, entry)
        head_lines_by_path = {}
        for commit in non_merge:
            for path, entry in self.diff(commit.parents[0], commit.sha).items():
                if path not in touched or not is_scoped_prod_path(path):
                    continue
                _status, old_sha, new_sha = entry
                c_added, c_deleted, _replaces = self.lines(old_sha, new_sha)
                c_added_set, c_deleted_set = set(c_added), set(c_deleted)
                if not c_added_set and not c_deleted_set:
                    continue
                c_added_values = tuning_values(c_added)
                c_deleted_values = tuning_values(c_deleted)
                if path not in head_lines_by_path:
                    head_lines_by_path[path] = self.line_set(self.tree(self.head).get(path))
                head_lines = head_lines_by_path[path]
                # Ancestry is a DAG walk over self.commits plus the base-reachable history:
                # an older stamp on a sibling branch is never an ancestor.
                candidates = [
                    (sha, parent) for sha, parent in ancestors_for.get(path, [])
                    if sha != commit.sha and dag.is_ancestor(sha, commit.sha)]
                candidates += [
                    (sha, parent) for sha, parent in branch_for.get(path, [])
                    if sha != commit.sha and dag.is_ancestor(sha, commit.sha)]
                for ancestor, ancestor_parent in candidates:
                    self._check_one_ancestor(commit, path, ancestor, ancestor_parent,
                                             c_added_set, c_deleted_set, c_added,
                                             c_added_values, c_deleted_values,
                                             head_lines)

    def _check_one_ancestor(self, commit, path, ancestor, ancestor_parent,
                            c_added, c_deleted, c_added_lines, c_added_values,
                            c_deleted_values, head_lines):
        entry = self.diff(ancestor_parent, ancestor).get(path)
        if not entry:
            return
        _status, h_old, h_new = entry
        added, deleted, replaces = self.lines(h_old, h_new)
        for old_hunk, new_hunk in replaces:
            if not set(new_hunk) <= c_deleted or not set(old_hunk) <= c_added:
                continue
            if any(line in head_lines for line in new_hunk):
                continue
            if not all(line in head_lines for line in old_hunk):
                continue
            self.add_finding(
                "3", "non_merge_hunk_inversion", path,
                f"{commit.sha[:9]} re-added lines {ancestor[:9]} had deleted and deleted what "
                f"{ancestor[:9]} added",
                commit=commit.sha, allow_token=f"{path}:{ancestor[:9]}", ancestor=ancestor)
        if not added or not deleted:
            return
        added_values = tuning_values(added)
        deleted_values = tuning_values(deleted)
        for key in sorted(deleted_values.keys() & added_values.keys()):
            for old_value in sorted(deleted_values[key]):
                for new_value in sorted(added_values[key]):
                    if old_value == new_value:
                        continue
                    if new_value not in c_deleted_values.get(key, set()):
                        continue
                    if old_value not in c_added_values.get(key, set()):
                        continue
                    reverted_lines = [line for line in c_added_lines
                                      if old_value in tuning_values([line]).get(key, set())]
                    if not reverted_lines:
                        continue
                    if not self._tuning_revert_persists(
                            commit, path, reverted_lines, head_lines, key, new_value):
                        continue
                    if self._tuning_revert_of_a_revert(
                            ancestor, path, key, old_value, new_value):
                        continue
                    self.add_finding(
                        "3", "tuning_literal_revert", path,
                        f"{commit.sha[:9]} reverted {ancestor[:9]}'s {key}={new_value} back to "
                        f"{key}={old_value}",
                        commit=commit.sha, symbol=key, allow_token=f"{path}:{key}",
                        ancestor=ancestor)

    def _record_transitions(self, sha, path, entry):
        """Remember every tuning value move one commit made, for the revert-of-a-revert guard."""
        _status, old_sha, new_sha = entry
        added, deleted, _replaces = self.lines(old_sha, new_sha)
        if not added or not deleted:
            return
        added_values = tuning_values(added)
        deleted_values = tuning_values(deleted)
        for key in deleted_values.keys() & added_values.keys():
            for old_value in deleted_values[key]:
                for new_value in added_values[key]:
                    if old_value != new_value:
                        self._transitions.setdefault((path, key), []).append(
                            (sha, old_value, new_value))

    def _tuning_revert_of_a_revert(self, ancestor, path, key, old_value, new_value) -> bool:
        """``ancestor`` merely undid an older inverse move: it is a fix, not a protected gain.

        A commit that restores a value an earlier commit had moved away from is itself a
        revert; protecting its state would flag the very fix-forward that undoes a bad
        revert (``20 -> DRAIN -> 20 -> DRAIN`` must settle clean).
        """
        dag = self.commit_dag()
        for other, other_old, other_new in self._transitions.get((path, key), []):
            if other == ancestor:
                continue
            if other_old == new_value and other_new == old_value and dag.is_ancestor(other, ancestor):
                return True
        return False

    def _tuning_revert_persists(self, commit, path, reverted_lines, head_lines,
                                key, new_value) -> bool:
        """The reverted site holds at HEAD: the line is still there, or nothing re-applied it.

        The whole-file ``new_value in head_values`` test is deliberately gone: another call
        site keeping ``new_value`` says nothing about the site this commit reverted.
        """
        if any(line in head_lines for line in reverted_lines):
            return True
        return not self._tuning_restored_later(commit, path, reverted_lines, key, new_value)

    def _tuning_restored_later(self, commit, path, reverted_lines, key, new_value) -> bool:
        """A later branch commit put ``key=new_value`` back over a line this commit reverted."""
        reverted = set(reverted_lines)
        dag = self.commit_dag()
        for other in self.commits:
            if other.sha == commit.sha or len(other.parents) != 1:
                continue
            if not dag.is_ancestor(commit.sha, other.sha):
                continue
            entry = self.diff(other.parents[0], other.sha).get(path)
            if not entry:
                continue
            _status, old_sha, new_sha = entry
            added, deleted, _replaces = self.lines(old_sha, new_sha)
            if not reverted & set(deleted):
                continue
            if new_value in tuning_values(added).get(key, set()):
                return True
        return False

    # -- check 4 ------------------------------------------------------------
    def check_ast_at_head(self):
        for path, (status, _old_sha, new_sha) in sorted(self.diff(self.base, self.head).items()):
            if not is_scoped_prod_path(path) or not is_python_path(path) or status == "D":
                continue
            text = self.reader.get(new_sha)
            if text is None:
                continue
            for finding in check_python_ast(path, text):
                self.add_finding(**finding)

    # -- the run ------------------------------------------------------------
    def run(self) -> dict:
        started = time.monotonic()
        self.base = self.git.rev_parse(self.options.base)
        self.head = self.git.rev_parse(self.options.head)
        self.merge_base_sha = self.git.merge_base(self.base, self.head)
        self.commits = self.git.commits_between(self.merge_base_sha, self.head)
        self.merges = [commit for commit in self.commits if len(commit.parents) >= 2]
        pairs = {(self.base, self.head)}
        for merge in self.merges:
            first, second = merge.parents[0], merge.parents[1]
            merge_base_sha = self.git.merge_base(first, second)
            self.merge_context.append((merge.sha, first, second, merge_base_sha))
            pairs.update({
                (merge_base_sha, first), (merge_base_sha, second), (merge_base_sha, merge.sha),
                (first, merge.sha), (second, merge.sha)})
        try:
            self.collect_check3_pairs(pairs)
            self.load_diffs(pairs)
            self.check_merge_sides()
            self.check_branch_vs_base()
            self.check_non_merge_reverts()
            self.check_ast_at_head()
        finally:
            self.reader.close()
        return self.report(round(time.monotonic() - started, 3))

    def report(self, elapsed: float) -> dict:
        unwaived, waived = [], []
        for finding in self.findings:
            waiver = self.waivers.waiver_for(finding)
            if waiver:
                finding["waived_by"] = waiver
                waived.append(finding)
            else:
                unwaived.append(finding)
        unwaived.sort(key=lambda item: (item["check"], item["path"], item["line"] or 0))
        waived.sort(key=lambda item: (item["check"], item["path"], item["line"] or 0))
        by_check = {}
        for finding in self.findings:
            bucket = by_check.setdefault(finding["check"], {"unwaived": 0, "waived": 0})
            bucket["waived" if "waived_by" in finding else "unwaived"] += 1
        return {
            "ok": not unwaived,
            "base": self.base,
            "head": self.head,
            "merge_base": self.merge_base_sha,
            "checked_commits": len(self.commits),
            "checked_merges": len(self.merges),
            "findings": [public(finding) for finding in unwaived],
            "waived": [public(finding) for finding in waived],
            "counts": {"unwaived": len(unwaived), "waived": len(waived), "by_check": by_check},
            "elapsed_s": elapsed,
        }


def public(finding: dict) -> dict:
    record = {key: finding.get(key) for key in PUBLIC_KEYS}
    if "waived_by" in finding:
        record["waived_by"] = finding["waived_by"]
    return record


# @beacon[
#   id=check-merge-integrity@run_checks,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Runs the four deterministic merge-integrity checks over base..head through batched git I/O and returns the JSON payload (findings waived/unwaived, counts, elapsed).,
# ]
def run_checks(git: Git, options) -> dict:
    """Resolve the refs, load the waiver files and run every check; GateError means exit 2."""
    waivers = Waivers.from_options(git.repo, options)
    return Gate(git, options, waivers).run()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="check_merge_integrity.py",
        description="Deterministic merge-integrity gate for a join/release branch.")
    parser.add_argument("--base", default="origin/main", help="base ref (default origin/main)")
    parser.add_argument("--head", default="HEAD", help="head ref (default HEAD)")
    parser.add_argument("--repo", default=".", help="repository path (default .)")
    parser.add_argument(
        "--retired-from-guards", nargs="?", const="scripts/test_engine_guards.py", default=None,
        metavar="PATH",
        help="waive symbols declared retired in the engine guards (default scripts/test_engine_guards.py)")
    parser.add_argument("--allow", action="append", default=[], metavar="TOKEN",
                        help="waive one finding by its allow token, path:symbol or path:<commit>")
    parser.add_argument("--allow-file", default=None, metavar="PATH",
                        help="TOML file of [[allow]] entries: path, symbol_or_commit, why")
    parser.add_argument("--window-days", type=int, default=60, metavar="N",
                        help="ancestor window for check 3 (default 60)")
    parser.add_argument("--json", action="store_true", help="print the JSON payload")
    return parser.parse_args(argv)


def format_text(payload: dict) -> str:
    findings = payload["findings"]
    if payload["ok"]:
        waived = payload["counts"]["waived"]
        return ("merge-integrity: PASS (0 unwaived findings, "
                f"{waived} waived, {payload['checked_commits']} commits/"
                f"{payload['checked_merges']} merges checked in {payload['elapsed_s']:.2f}s)")
    lines = ["CHECK | CODE | COMMIT | PATH:LINE | DETAIL | --allow TOKEN"]
    for finding in findings:
        line = finding["line"] if finding["line"] is not None else "-"
        commit = (finding["commit"] or "-")[:9]
        lines.append(
            f"{finding['check']} | {finding['code']} | {commit} | "
            f"{finding['path']}:{line} | {finding['detail']} | {finding['allow_token']}")
    lines.append(
        f"merge-integrity: FAIL ({payload['counts']['unwaived']} unwaived findings, "
        f"{payload['counts']['waived']} waived)")
    return "\n".join(lines)


# @beacon[
#   id=check-merge-integrity@main,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=CLI entry point: parses the flags, runs the gate, prints the PASS/FAIL table or --json payload and exits 0 (clean/waived), 1 (unwaived) or 2 (error).,
# ]
def main(argv=None) -> int:
    options = parse_args(argv)
    try:
        repo = resolve_repo(options.repo)
        payload = run_checks(Git(repo), options)
    except GateError as exc:
        print(f"merge-integrity: error: {exc}", file=sys.stderr)
        return 2
    if options.json:
        print(json.dumps(payload, indent=2))
    else:
        print(format_text(payload))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
