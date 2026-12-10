#!/usr/bin/env python3
"""The static checks of one runtime's artifact, and the verdict a wrapper writes (P5 [ap:QI5PMT] §6.2–§6.3).

A check reads bytes and a file: it starts no session, no model and no runtime, and it never refuses anything.
Every run is bound to one resolved path: that file is hashed, only that path is read (never `claude` from PATH),
and it is stat'ed again at the end. When the bytes changed meanwhile nothing is written for the old hash — neither
the verdict nor the names file.

The verdict is one file per artifact, `check-<runtime>-<sha12>.json`, written by a lock-protected merge writer that
replaces only the checks a run ran (by `id`), beside `names-<runtime>-<sha12>.txt`, the artifact's namespace
literals for the next artifact's comparison (written by rename). A runtime keeps its newest 20 verdicts and their
names files.

Standard library and local repository modules only; the Antigravity login check imports
`claude_headless.antigravity` lazily inside that one check, and nothing here is imported by `scripts/claude_headless/`.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCHEMA = 1
KEEP_VERDICTS = 20

# The session names whose co-occurrence proves an embedded list is a session-list literal (§6.3).
ANCHORS = (
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_PID",
    "CLAUDE_CODE_CHILD_NOTES_DIR",
    "CLAUDE_CODE_ENTRYPOINT",
)
ANCHOR_COUNT = 2
# The names whose presence proves the namespace scan actually read the artifact's text (§6.3). Any one of a
# runtime's controls is proof: Antigravity's Go binary glues `ANTIGRAVITY_AGENT` into a concatenated string table, so
# a cleanly tokenized session name beside it proves the same read.
CONTROLS = {"claude": ("CLAUDE_CODE_SESSION_ID",),
            "antigravity": ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_CONVERSATION_ID")}

CHECKS = {
    "claude": ("session_lists", "namespace_literals", "cli_flags"),
    "antigravity": ("namespace_literals", "cli_flags", "login_shape", "delivery_literals"),
}
REQUIRED = {
    "session_lists": True,
    "namespace_literals": True,
    "cli_flags": True,    # P5 §6.3: required from V4, when the inventory carries each launch flag.
    "login_shape": True,
    "delivery_literals": True,
}

NAME_BYTES = re.compile(rb'"([A-Z][A-Z0-9_]+)"')
# A name that stands as a token: nothing name-shaped on either side. Antigravity's binary keeps no quotes around its
# names (Go concatenates its string table), so a quoted-only scan would read nothing there; a name that exists ONLY
# inside a glued table run cannot be recovered exactly and is left to the review packet's byte context.
BARE_NAME_BYTES = re.compile(rb"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]{2,})(?![A-Za-z0-9_])")
QUOTED_GAP = re.compile(rb"\s*,\s*")


def state_dir(state_root=None) -> Path:
    """`<state_root>`, else `$XDG_STATE_HOME/opencode-companion/native-surface` (default `~/.local/state/...`)."""
    if state_root is not None:
        return Path(state_root)
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "opencode-companion" / "native-surface"


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _fingerprint(path: Path) -> tuple[int, int, int]:
    status = path.stat()
    return (status.st_size, status.st_mtime_ns, status.st_ino)


def _default_inventory():
    """The reviewed inventory this run judges by; imported here so a broken file fails the run, not the module."""
    import native_surface
    return native_surface


def _companion_commit() -> str | None:
    """The published snapshot's commit when running bound, else this checkout's HEAD, else None."""
    try:
        import published_source
        identity = published_source.identity_from_file(__file__)
        if isinstance(identity, dict) and isinstance(identity.get("commit"), str):
            return identity["commit"]
    except Exception:  # noqa: BLE001 — an identity read is a nicety, never a reason a check cannot run
        pass
    try:
        done = subprocess.run(["git", "-C", str(Path(__file__).resolve().parent.parent), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None


# ───────────────────────────────────── extractors ─────────────────────────────────────

def quoted_arrays(data: bytes) -> list[list[str]]:
    """Every embedded array literal made only of quoted env-name strings: `["NAME", "NAME", ...]`.

    A list that also carries a spread or a computed element (`["A", zLt, "B"]`) is not a string-literal list and is
    skipped: its names are read elsewhere (the long env-name tables are reviewed as a whole).
    """
    arrays: list[list[str]] = []
    current: list[str] = []
    previous_end: int | None = None
    for match in NAME_BYTES.finditer(data):
        name = match.group(1).decode("ascii")
        gap = match.start() - previous_end if previous_end is not None else -1
        if current and 0 <= gap <= 8 and QUOTED_GAP.fullmatch(data[previous_end:match.start()]):
            current.append(name)
        else:
            if len(current) >= ANCHOR_COUNT:
                arrays.append(current)
            current = [name] if match.start() > 0 and data[match.start() - 1:match.start()] == b"[" else []
        previous_end = match.end()
    if len(current) >= ANCHOR_COUNT:
        arrays.append(current)
    return arrays


def session_lists(data: bytes, inventory, extractor=None) -> dict:
    """§6.3 `session_lists`: every name of the anchored string-literal lists that the inventory lacks.

    Anchored means the list holds at least two of the five session names. No anchored list at all is
    `unavailable` — the lists moved — never `ok`.
    """
    arrays = (extractor or quoted_arrays)(data)
    anchored = [names for names in arrays if sum(1 for name in set(names) if name in ANCHORS) >= ANCHOR_COUNT]
    if not anchored:
        return {"state": "unavailable", "found": [],
                "coverage": "no embedded session-list literal anchored by two known session names"}
    union = sorted({name for names in anchored for name in names})
    found = [{"surface": "env", "name": name, "change": "new", "evidence": "embedded"}
             for name in union if not inventory.known("claude", "env", name)]
    return {"state": "found" if found else "ok", "found": found,
            "coverage": f"{len(anchored)} anchored list(s), {len(union)} names"}


def _previous_names(state_root: Path, runtime: str, sha12: str) -> Path | None:
    """The newest names file for this runtime that belongs to a different artifact, or None."""
    candidates = []
    for path in state_root.glob(f"names-{runtime}-*.txt"):
        if path.stem == f"names-{runtime}-{sha12}":
            continue
        try:
            candidates.append((path.stat().st_mtime_ns, path.name, path))
        except OSError:
            continue
    return max(candidates)[2] if candidates else None


def _embedded_names(data: bytes, runtime: str, inventory) -> list[str]:
    """Every env-name literal in the artifact whose declared runtime is this one (§6.3).

    Claude's bundle keeps its names quoted; Antigravity's Go binary keeps none, so there a name must stand as a token
    (non-name bytes on both sides) — the stable subset a later artifact is compared against.
    """
    pattern = NAME_BYTES if runtime == "claude" else BARE_NAME_BYTES
    names = set()
    for match in pattern.finditer(data):
        name = match.group(1).decode("ascii")
        if inventory.env_runtime(name) == runtime:
            names.add(name)
    return sorted(names)


def namespace_literals(runtime: str, data: bytes, inventory, state_root: Path, sha12: str,
                       session_names=()) -> dict:
    """§6.3 `namespace_literals`: this artifact's env names against the previous artifact's names file.

    A control name must be extracted by the same scan that lists the names — a raw-byte match is not proof that the
    extractor read the text — and the previous artifact's names file must carry one too, or the comparison is not a
    comparison and is `unavailable`. The first artifact for a runtime records its names and is `ok` — it has nothing
    to compare against, and calling that `unavailable` would make every first verdict inconclusive. For Claude a new
    name the inventory lacks is a review entry and an item only where `session_lists` also found it; for Antigravity
    every new `AGY_`/`ANTIGRAVITY_` name is an item.
    """
    controls = CONTROLS[runtime]
    names = _embedded_names(data, runtime, inventory)
    if not any(name in set(names) for name in controls):
        return {"state": "unavailable", "found": [],
                "coverage": f"none of the control names ({', '.join(controls)}) was extracted: "
                            "the scan did not read the artifact's text"}
    previous = _previous_names(state_root, runtime, sha12)
    if previous is None:
        return {"state": "ok", "found": [], "_names": names,
                "coverage": f"first artifact, {len(names)} names recorded"}
    try:
        prior = set(previous.read_text(encoding="utf-8").split())
    except OSError:
        prior = set()
        previous = None
    if previous is None:
        return {"state": "ok", "found": [], "_names": names,
                "coverage": f"first artifact, {len(names)} names recorded"}
    if not any(name in prior for name in controls):
        return {"state": "unavailable", "found": [],
                "coverage": f"{previous.name} carries none of the control names "
                            f"({', '.join(controls)}): the previous scan is unverified, so no comparison is made"}
    new = [name for name in names if name not in prior]
    unknown = [name for name in new if not inventory.known(runtime, "env", name)]
    coverage = f"{len(names)} names, {len(new)} new, compared with {previous.name}"
    if runtime == "claude":
        review = [{"surface": "env", "name": name, "change": "new", "evidence": "embedded"} for name in unknown]
        found = [entry for entry in review if entry["name"] in set(session_names)]
        result = {"state": "found" if found else "ok", "found": found, "_names": names, "coverage": coverage}
        if review:
            result["review"] = review
        return result
    found = [{"surface": "env", "name": name, "change": "new", "evidence": "embedded"} for name in unknown]
    return {"state": "found" if found else "ok", "found": found, "_names": names, "coverage": coverage}


def cli_flags(runtime: str, data: bytes, inventory, *, binary_path: Path | None = None, help_runner=None) -> dict:
    """§6.3 `cli_flags`: every declared launch flag is still there, statically.

    Claude is checked against the EXACT installed binary's own `--help` (never PATH), run through `help_runner`
    when one is given; a hidden flag (one the binary keeps out of its help text) is also accepted as a byte
    literal. A help that cannot be read is `unavailable`, never `ok`. Antigravity is checked against the
    binary's bytes only — no script ever starts `agy` (NP7) — and a Go string table may glue a flag without
    its leading `--`, so the bare name is accepted there too and reported in `coverage`.
    """
    flags = sorted(inventory.names(runtime, "cli_flag"))
    if runtime == "claude":
        if binary_path is None:
            return {"state": "unavailable", "found": [], "coverage": "claude binary path unavailable"}
        try:
            if help_runner is not None:
                completed = help_runner([str(binary_path), "--help"])
            else:
                completed = subprocess.run([str(binary_path), "--help"], capture_output=True, text=True,
                                           timeout=15, check=False)
        except (OSError, subprocess.SubprocessError):
            return {"state": "unavailable", "found": [],
                    "coverage": "claude --help could not be read for this binary"}
        help_text = getattr(completed, "stdout", "") or ""
        if getattr(completed, "returncode", 1) != 0 or not help_text.strip():
            return {"state": "unavailable", "found": [],
                    "coverage": "claude --help failed or printed nothing for this binary"}
        found = []
        for flag in flags:
            meta = (inventory.entry("claude", "cli_flag", flag)
                    if hasattr(inventory, "entry") else None) or {}
            if meta.get("hidden"):
                if flag in help_text or flag.encode("utf-8") in data:
                    continue
                found.append({"surface": "cli_flag", "name": flag, "change": "missing", "evidence": "embedded"})
            elif flag not in help_text:
                found.append({"surface": "cli_flag", "name": flag, "change": "missing", "evidence": "declared"})
        return {"state": "found" if found else "ok", "found": found,
                "coverage": f"{len(flags)} flag(s) checked against the installed binary's --help"}
    found, bare = [], 0
    for flag in flags:
        encoded = flag.encode("utf-8")
        if encoded in data:
            continue
        if flag.startswith("--") and flag[2:].encode("utf-8") in data:
            bare += 1
            continue
        found.append({"surface": "cli_flag", "name": flag, "change": "missing", "evidence": "embedded"})
    return {"state": "found" if found else "ok", "found": found,
            "coverage": f"{len(flags)} flag(s) checked as byte literals; {bare} matched by bare name only"}


# @beacon[
#   id=native-check@delivery_literals,
#   slice_labels=opc-runtime-compat,
#   kind=ast,
#   comment=Check the six Antigravity delivery literals in already-read binary bytes; each absent literal becomes a named missing verdict item without launching agy or gating work.,
# ]
def delivery_literals(data: bytes, inventory) -> dict:
    """Check the declared delivery literals, not native behavior; never executes the artifact."""
    literals = sorted(inventory.names("antigravity", "delivery_literal", "consumed"))
    found = [{"surface": "delivery_literal", "name": literal, "change": "missing", "evidence": "embedded"}
             for literal in literals if literal.encode("utf-8") not in data]
    return {"state": "found" if found else "ok", "found": found,
            "coverage": f"{len(literals)} delivery literal(s) checked as byte literals"}


def check_login_shape(path: Path) -> dict:
    """§6.3 `login_shape`: `antigravity.check_login_structure` bound to this artifact; never spawns `agy`."""
    try:
        from claude_headless import antigravity
        result = antigravity.check_login_structure(binary_path=str(path))
    except Exception as error:  # noqa: BLE001 — an unreadable check is unavailable, never ok
        return {"state": "unavailable", "found": [],
                "coverage": f"{type(error).__name__}: {error}"[:400]}
    if not isinstance(result, dict):
        return {"state": "unavailable", "found": [], "coverage": "login check returned no structure"}
    if result.get("ok"):
        return {"state": "ok", "found": [], "coverage": "login structure intact; binary program name agy"}
    reason = str(result.get("reason") or "login structure mismatch")
    return {"state": "found", "coverage": reason[:400],
            "found": [{"surface": "login", "name": "login_shape", "change": "new", "check": "login_shape"}]}


# ───────────────────────────────────── the verdict ─────────────────────────────────────

def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _items_and_state(checks: list[dict]) -> tuple[list[dict], str]:
    """Deduplicated items (first check wins) and the verdict's state precedence (§6.2)."""
    items: list[dict] = []
    seen: set[tuple] = set()
    for entry in checks:
        for found in entry.get("found") or []:
            if not isinstance(found, dict):
                continue
            key = (found.get("surface"), found.get("name"), found.get("change"))
            if key in seen:
                continue
            seen.add(key)
            items.append({"surface": key[0], "name": key[1], "change": key[2],
                          "check": found.get("check") or entry.get("id")})
    if any(entry.get("required") and entry.get("state") == "unavailable" for entry in checks):
        return items, "inconclusive"
    return items, ("items" if items else "clean")


def _ordered(runtime: str, checks: dict[str, dict]) -> list[dict]:
    order = list(CHECKS.get(runtime, ())) + sorted(set(checks) - set(CHECKS.get(runtime, ())))
    return [checks[ident] for ident in order if ident in checks]


def write_verdict(runtime: str, *, binary_path, sha256: str, version: str | None, mode: str,
                  checks: list[dict], state_root=None, companion_commit: str | None = None,
                  inventory: str | None = None) -> dict:
    """Merge these checks into the artifact's verdict and rename it into place; keep that runtime's newest 20.

    Under `<verdict>.lock`: read the verdict that is there, replace only the checks this run ran (by `id`), keep
    every other check with its own `at`, `mode` and `companion_commit`, recompute `items` and `state`, and write by
    rename. Two runs on the same bytes cannot erase each other's checks.
    """
    root = state_dir(state_root)
    root.mkdir(parents=True, exist_ok=True)
    sha12 = sha256[:12]
    path = root / f"check-{runtime}-{sha12}.json"
    at = _now_iso()
    with open(path.with_name(path.name + ".lock"), "a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            existing = _read_json(path)
            merged: dict[str, dict] = {}
            if existing and existing.get("runtime") == runtime and isinstance(existing.get("checks"), list):
                for entry in existing["checks"]:
                    if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                        merged[entry["id"]] = entry
            for entry in checks:
                merged[entry["id"]] = {**entry, "at": at, "mode": mode,
                                       "companion_commit": companion_commit}
            ordered = _ordered(runtime, merged)
            items, state = _items_and_state(ordered)
            verdict = {
                "schema": SCHEMA, "runtime": runtime, "version": version,
                "binary": {"path": str(binary_path), "sha256": sha256},
                "at": at, "companion_commit": companion_commit, "inventory": inventory,
                "mode": mode, "checks": ordered, "items": items, "state": state,
            }
            tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
            tmp.write_text(json.dumps(verdict, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, path)
            _retain(root, runtime)
            return verdict
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def read_verdict(runtime: str, sha12: str, *, state_root=None) -> dict | None:
    """The verdict for those artifact bytes, or None when there is none (or it does not parse)."""
    return _read_json(state_dir(state_root) / f"check-{runtime}-{sha12}.json")


def _retain(root: Path, runtime: str) -> None:
    """Keep the newest 20 verdicts of this runtime, sorted by `(at, mtime_ns)`, and their paired names files."""
    entries = []
    for path in root.glob(f"check-{runtime}-*.json"):
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            continue
        data = _read_json(path) or {}
        entries.append((str(data.get("at") or ""), mtime, path))
    entries.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    for _, _, path in entries[KEEP_VERDICTS:]:
        sha12 = path.stem.rsplit("-", 1)[-1]
        path.unlink(missing_ok=True)
        (root / f"names-{runtime}-{sha12}.txt").unlink(missing_ok=True)


# @beacon[
#   id=native-check@run,
#   slice_labels=opc-runtime-compat,
#   kind=ast,
#   comment=Runs one runtime's checks on one artifact, including Antigravity's six delivery literals from the same binary bytes, and writes its verdict and names file by rename; unavailable is never ok; nothing is refused.,
# ]
def run(runtime: str, path, *, version=None, mode="static", checks=None, state_root=None, inventory=None,
        companion_commit=None, before_finish=None, session_list_extractor=None) -> dict:
    """Run `checks` (default: all of the runtime's) on exactly `path` and write its verdict.

    Antigravity's delivery check reuses the binary bytes and the inventory's consumed literal names.
    → the verdict dict; or `{"aborted": "changed", "sha12": ...}` when the artifact changed while it was read, in
    which case nothing at all was written for the old hash. An unknown runtime or check id raises ValueError before
    the artifact is read.
    """
    if runtime not in CHECKS:
        raise ValueError(f"unknown runtime: {runtime!r}")
    wanted = tuple(CHECKS[runtime]) if checks is None else tuple(checks)
    unknown = [ident for ident in wanted if ident not in CHECKS[runtime]]
    if unknown:
        raise ValueError(f"unknown check(s) for {runtime}: {', '.join(unknown)}")

    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(str(resolved))
    surface = inventory if inventory is not None else _default_inventory()
    commit = companion_commit if companion_commit is not None else _companion_commit()
    root = state_dir(state_root)

    before = _fingerprint(resolved)
    digest = _sha256(resolved)
    sha12 = digest[:12]
    if _fingerprint(resolved) != before:
        return {"aborted": "changed", "sha12": sha12}
    data = resolved.read_bytes()

    session_names: set[str] = set()
    if runtime == "claude":
        session_names = {item["name"] for item in session_lists(data, surface, session_list_extractor)["found"]}

    results: list[dict] = []
    for ident in wanted:
        if ident == "session_lists":
            result = session_lists(data, surface, session_list_extractor)
        elif ident == "namespace_literals":
            result = namespace_literals(runtime, data, surface, root, sha12, session_names)
        elif ident == "cli_flags":
            result = cli_flags(runtime, data, surface, binary_path=resolved)
        elif ident == "delivery_literals":
            result = delivery_literals(data, surface)
        else:
            result = check_login_shape(resolved)
        results.append({"id": ident, "required": REQUIRED[ident], **result})

    if before_finish is not None:
        before_finish()
    if _fingerprint(resolved) != before:
        return {"aborted": "changed", "sha12": sha12}

    names = None
    for entry in results:
        if "_names" in entry:
            names = entry.pop("_names")
    verdict = write_verdict(runtime, binary_path=resolved, sha256=digest, version=version, mode=mode,
                            checks=results, state_root=root, companion_commit=commit,
                            inventory=surface.revision())
    if names is not None:
        # Written by rename: a reader (or `_previous_names`' glob) never sees a half-written names file, and a
        # dot-prefixed temp name is not matched by `names-<runtime>-*.txt`.
        target = root / f"names-{runtime}-{sha12}.txt"
        temporary = root / f".{target.name}.tmp-{os.getpid()}"
        temporary.write_text("".join(f"{name}\n" for name in sorted(names)), encoding="utf-8")
        os.replace(temporary, target)
    return verdict
