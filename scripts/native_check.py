#!/usr/bin/env python3
"""Static checks of one runtime's artifact and the advisory verdict written by atomic replace.

A check reads bytes and a file: it starts no session, no model, and no runtime, and never refuses anything.
Every run is bound to one resolved path: that file is hashed, only that path is read (never `claude` from PATH),
and its `(st_dev, st_ino, st_size)` + SHA-256 identity is verified again before writing. When the bytes changed
meanwhile nothing is written for the old hash — neither the verdict nor the names file.

Each verdict is one file per artifact, `check-<runtime>-<sha12>.json`, written by atomic replace (`os.replace`)
beside `names-<runtime>-<sha12>.txt`. Kept verdicts are named by binary sha256 and removed only by explicit
operator action (zero mtime scans or automatic unlink sweeps, zero private flock files).

Standard library and local repository modules only; the Antigravity login check imports
`claude_headless.antigravity` lazily inside that one check, and nothing here is imported by `scripts/claude_headless/`.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

SCHEMA = 1
DEFAULT_STATE_ROOT = Path.home() / ".local" / "state" / "opencode-companion" / "native-surface"

# The session names whose co-occurrence proves an embedded list is a session-list literal.
ANCHORS = (
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_PID",
    "CLAUDE_CODE_CHILD_NOTES_DIR",
    "CLAUDE_CODE_ENTRYPOINT",
)
ANCHOR_COUNT = 2
CONTROLS = {"claude": ("CLAUDE_CODE_SESSION_ID",),
            "antigravity": ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_CONVERSATION_ID")}

CHECKS = {
    "claude": ("session_lists", "namespace_literals", "cli_flags"),
    "antigravity": ("namespace_literals", "cli_flags", "login_shape", "delivery_literals"),
}
REQUIRED = {
    "session_lists": True,
    "namespace_literals": True,
    "cli_flags": True,
    "login_shape": True,
    "delivery_literals": True,
}

NAME_BYTES = re.compile(rb'"([A-Z][A-Z0-9_]+)"')
BARE_NAME_BYTES = re.compile(rb"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]{2,})(?![A-Za-z0-9_])")
QUOTED_GAP = re.compile(rb"\s*,\s*")


def state_dir(state_root=None) -> Path:
    """Explicit `state_root` (for tests/CLI), else the fixed `~/.local/state/opencode-companion/native-surface`."""
    if state_root is not None:
        return Path(state_root)
    return Path(DEFAULT_STATE_ROOT)


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _file_identity(path: Path) -> tuple[int, int, int]:
    """Stat identity `(st_dev, st_ino, st_size)` without mtime; paired with SHA-256 verification."""
    status = path.stat()
    return (status.st_dev, status.st_ino, status.st_size)


def _default_inventory():
    """The reviewed inventory this run judges by; imported here so a broken file fails the run, not the module."""
    import native_surface
    return native_surface


def _companion_commit() -> str | None:
    """The published snapshot's commit when running bound, else this checkout's HEAD, else None."""
    try:
        import published_source
    except ImportError:
        published_source = None
    if published_source is not None:
        try:
            identity = published_source.identity_from_file(__file__)
        except (OSError, ValueError, published_source.SourceError):
            identity = None
        if isinstance(identity, dict) and isinstance(identity.get("commit"), str):
            return identity["commit"]
    try:
        done = subprocess.run(["git", "-C", str(Path(__file__).resolve().parent.parent), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None


# ───────────────────────────────────── extractors ─────────────────────────────────────

def quoted_arrays(data: bytes) -> list[list[str]]:
    """Every embedded array literal made only of quoted env-name strings: `["NAME", "NAME", ...]`."""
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
    """Every name of the anchored string-literal lists that the inventory lacks."""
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


def _prior_names_file(
    state_root: Path,
    runtime: str,
    sha12: str,
    *,
    previous_sha12: str | None = None,
) -> Path | None:
    """Select the prior artifact's names file by explicit sha12 or newest verdict recorded `at` (zero mtime scans)."""
    if previous_sha12 is not None:
        return state_root / f"names-{runtime}-{previous_sha12[:12]}.txt"
    if not state_root.is_dir():
        return None
    verdict_backed: list[tuple[str, str, Path]] = []
    for verdict_path in sorted(state_root.glob(f"check-{runtime}-*.json")):
        other_sha12 = verdict_path.stem.rsplit("-", 1)[-1]
        if other_sha12 == sha12:
            continue
        names_path = state_root / f"names-{runtime}-{other_sha12}.txt"
        if not names_path.is_file():
            continue
        data = _read_verdict_json(verdict_path)
        if data is None:
            continue
        recorded_at = data.get("at")
        if isinstance(recorded_at, str) and recorded_at.strip():
            verdict_backed.append((recorded_at.strip(), other_sha12, names_path))
    if verdict_backed:
        return max(verdict_backed, key=lambda item: (item[0], item[1]))[2]
    bare = sorted(
        path for path in state_root.glob(f"names-{runtime}-*.txt")
        if path.stem != f"names-{runtime}-{sha12}"
    )
    return bare[-1] if bare else None


def _embedded_names(data: bytes, runtime: str, inventory) -> list[str]:
    """Every env-name literal in the artifact whose declared runtime is this one."""
    pattern = NAME_BYTES if runtime == "claude" else BARE_NAME_BYTES
    names = set()
    for match in pattern.finditer(data):
        name = match.group(1).decode("ascii")
        if inventory.env_runtime(name) == runtime:
            names.add(name)
    return sorted(names)


def namespace_literals(runtime: str, data: bytes, inventory, state_root: Path, sha12: str,
                       session_names=(), *, previous_sha12: str | None = None) -> dict:
    """Compare this artifact's env names against the previous artifact's names file."""
    controls = CONTROLS[runtime]
    names = _embedded_names(data, runtime, inventory)
    if not any(name in set(names) for name in controls):
        return {"state": "unavailable", "found": [],
                "coverage": f"none of the control names ({', '.join(controls)}) was extracted: "
                            "the scan did not read the artifact's text"}
    previous = _prior_names_file(state_root, runtime, sha12, previous_sha12=previous_sha12)
    if previous is None:
        return {"state": "ok", "found": [], "_names": names,
                "coverage": f"first artifact, {len(names)} names recorded"}
    try:
        prior = set(previous.read_text(encoding="utf-8").split())
    except OSError as error:
        return {"state": "unavailable", "found": [],
                "coverage": f"{previous.name} could not be read: {error}"}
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
    """Verify every declared launch flag statically."""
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
    """`antigravity.check_login_structure` bound to this artifact; never spawns `agy`."""
    try:
        from claude_headless import antigravity
        result = antigravity.check_login_structure(binary_path=str(path))
    except (ImportError, OSError, ValueError, RuntimeError) as error:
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

def _read_verdict_json(path: Path) -> dict | None:
    """Return parsed verdict dict, None ONLY when the file does not exist; raise on unreadable or invalid JSON."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: verdict is not a JSON object")
    return data


def _items_and_state(checks: list[dict]) -> tuple[list[dict], str]:
    """Deduplicated items (first check wins) and the verdict's state precedence."""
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
    """Merge these checks into the artifact's verdict and atomically replace it (zero flock, zero mtime retention)."""
    root = state_dir(state_root)
    root.mkdir(parents=True, exist_ok=True)
    sha12 = sha256[:12]
    path = root / f"check-{runtime}-{sha12}.json"
    at = _now_iso()
    existing = _read_verdict_json(path)
    merged: dict[str, dict] = {}
    if existing and existing.get("runtime") == runtime and isinstance(existing.get("checks"), list):
        for entry in existing["checks"]:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                merged[entry["id"]] = entry
    for entry in checks:
        merged[entry["id"]] = {**entry, "at": at, "mode": mode, "companion_commit": companion_commit}
    ordered = _ordered(runtime, merged)
    items, state = _items_and_state(ordered)
    verdict = {
        "schema": SCHEMA,
        "runtime": runtime,
        "version": version,
        "binary": {"path": str(binary_path), "sha256": sha256},
        "at": at,
        "companion_commit": companion_commit,
        "inventory": inventory,
        "mode": mode,
        "checks": ordered,
        "items": items,
        "state": state,
    }
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(verdict, indent=2, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    return verdict


def read_verdict(runtime: str, sha12: str, *, state_root=None) -> dict | None:
    """The verdict for those artifact bytes, or None when absent; corrupt or unreadable files raise visibly."""
    return _read_verdict_json(state_dir(state_root) / f"check-{runtime}-{sha12}.json")


# @beacon[
#   id=native-check@run,
#   slice_labels=opc-runtime-compat,
#   kind=ast,
#   comment=Runs one runtime's static checks on one artifact verified by (st_dev, st_ino, st_size) + SHA-256 and writes its advisory verdict and names file by atomic replace (zero mtime scans, zero file locks, zero automatic retention sweep, fixed state root); unavailable is never ok; nothing is refused.,
# ]
def run(runtime: str, path, *, version=None, mode="static", checks=None, state_root=None, inventory=None,
        companion_commit=None, before_finish=None, session_list_extractor=None,
        previous_sha12: str | None = None) -> dict:
    """Run `checks` (default: all of the runtime's) on exactly `path` and write its advisory verdict."""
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

    before_id = _file_identity(resolved)
    data = resolved.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    sha12 = digest[:12]
    try:
        if _file_identity(resolved) != before_id or _sha256(resolved) != digest:
            return {"aborted": "changed", "sha12": sha12}
    except OSError:
        return {"aborted": "changed", "sha12": sha12}

    session_names: set[str] = set()
    if runtime == "claude":
        session_names = {item["name"] for item in session_lists(data, surface, session_list_extractor)["found"]}

    results: list[dict] = []
    for ident in wanted:
        if ident == "session_lists":
            result = session_lists(data, surface, session_list_extractor)
        elif ident == "namespace_literals":
            result = namespace_literals(runtime, data, surface, root, sha12, session_names,
                                        previous_sha12=previous_sha12)
        elif ident == "cli_flags":
            result = cli_flags(runtime, data, surface, binary_path=resolved)
        elif ident == "delivery_literals":
            result = delivery_literals(data, surface)
        else:
            result = check_login_shape(resolved)
        results.append({"id": ident, "required": REQUIRED[ident], **result})

    if before_finish is not None:
        before_finish()
    try:
        if _file_identity(resolved) != before_id or _sha256(resolved) != digest:
            return {"aborted": "changed", "sha12": sha12}
    except OSError:
        return {"aborted": "changed", "sha12": sha12}

    names = None
    for entry in results:
        if "_names" in entry:
            names = entry.pop("_names")
    verdict = write_verdict(runtime, binary_path=resolved, sha256=digest, version=version, mode=mode,
                            checks=results, state_root=root, companion_commit=commit,
                            inventory=surface.revision())
    if names is not None:
        target = root / f"names-{runtime}-{sha12}.txt"
        temporary = root / f".{target.name}.tmp-{os.getpid()}"
        temporary.write_text("".join(f"{name}\n" for name in sorted(names)), encoding="utf-8")
        os.replace(temporary, target)
    return verdict
