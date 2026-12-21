#!/usr/bin/env python3
"""Claude Code version control for the native WSL install: status, known-good, rollback, freeze.

Dan stays on Claude Code's automatic updates by default. When an update breaks the headless host or
the pane, ONE command goes back to the last version marked good and freezes it there:

    wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_version.sh rollback"

How the native install works (Claude Code 2.1.300, read from the binary and the official setup
documentation, https://code.claude.com/docs/en/setup):

- ``~/.local/bin/claude`` is a symlink into ``~/.local/share/claude/versions/<version>``. Every
  launch (the host's included: ``claude_headless.launch.CLI``) follows it, so repointing it is the
  switch. A symlink that still points into ``versions/`` stays installer-managed.
- The background updater runs in the INTERACTIVE ``claude`` UI at startup and periodically; it is
  governed by ``DISABLE_AUTOUPDATER`` (process environment or the ``env`` block of
  ``~/.claude/settings.json``), ``DISABLE_UPDATES`` and ``CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC``.
  ``autoUpdates: false`` in ``~/.claude.json`` is IGNORED on a native install while
  ``autoUpdatesProtectedForNative`` is true: the native installer writes that pair itself, to turn
  off the legacy npm updater.
- After an install the installer keeps the launcher's version, every version a running process
  holds a lock on, and the two newest others; it deletes the rest. ``claude install <version>``
  re-downloads any published version (``DISABLE_AUTOUPDATER`` does not block it).

Freeze = ``env.DISABLE_AUTOUPDATER = "1"`` in ``~/.claude/settings.json`` (the documented key; the
file is backed up, only that key changes). Unfreeze removes it. The known-good record lives in
``~/.local/state/opencode-companion/claude-code-known-good.json``; ``mark-good`` also keeps a hard
link of the binary beside it, so a known-good version survives the installer's pruning.

Every path derives from ``$HOME``, so the tests run the real commands against a scratch HOME.
Standard-library Python only, apart from the repository's own shared prose-flag funnel (oc_common).
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))


def _add_note_flag(parser: argparse.ArgumentParser, *, help_text: str) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--note", default=None, help=help_text)
    group.add_argument("--note-file", default=None, help="read --note from a UTF-8 file (or '-' for stdin)")


def _resolve_note(args: argparse.Namespace) -> str | None:
    note_file = getattr(args, "note_file", None)
    if note_file is not None:
        if note_file == "-":
            return sys.stdin.read()
        return Path(note_file).read_text(encoding="utf-8")
    return getattr(args, "note", None)

SCRIPT = "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_version.sh"
RESTART = "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_restart.sh"
KEEP_COPIES = 2
"""Known-good binaries kept beside the record (the newest good versions); older copies are dropped."""

FREEZE_KEY = "DISABLE_AUTOUPDATER"
FALSY = {"", "0", "false", "no", "off"}
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


@dataclass(frozen=True)
class Paths:
    home: Path

    @property
    def launcher(self) -> Path:
        return self.home / ".local/bin/claude"

    @property
    def versions(self) -> Path:
        return self.home / ".local/share/claude/versions"

    @property
    def settings(self) -> Path:
        return self.home / ".claude/settings.json"

    @property
    def global_config(self) -> Path:
        return self.home / ".claude.json"

    @property
    def state(self) -> Path:
        return self.home / ".local/state/opencode-companion"

    @property
    def record(self) -> Path:
        return self.state / "claude-code-known-good.json"

    @property
    def copies(self) -> Path:
        return self.state / "claude-code-known-good"


class Refused(Exception):
    """A command that cannot proceed safely; nothing has been changed."""


def vkey(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def truthy(value) -> bool:
    return value is not None and str(value).strip().lower() not in FALSY


def versions_on_disk(paths: Paths) -> list[str]:
    """Installed version files, oldest first (temp files and empty placeholders skipped)."""
    try:
        names = os.listdir(paths.versions)
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        file = paths.versions / name
        if VERSION_RE.match(name) and file.is_file() and file.stat().st_size > 0:
            found.append(name)
    return sorted(found, key=vkey)


def current_version(paths: Paths) -> str | None:
    """The version the launcher symlink points to (None when it is missing or not ours)."""
    if not paths.launcher.is_symlink():
        return None
    target = Path(os.readlink(paths.launcher))
    name = target.name
    return name if VERSION_RE.match(name) else None


def running_versions(
    paths: Paths,
    *,
    room: Any = None,
    proc_root: Path = Path("/proc"),
    boot_id_path: Path = Path("/proc/sys/kernel/random/boot_id"),
) -> dict[str, Any]:
    """Read running Claude Code versions from Room.running_sessions(engine='claude') + I-9 + /proc/<pid>/exe.

    Display only; never reads ~/.local/state/claude/locks or os.kill(pid, 0). Unreadable /proc or
    witness entries are reported visibly as 'not known'.
    """
    from engine.room import Room
    from engine.state.process import read_process
    from engine.store import Store

    own_store = None
    active_room = room
    if active_room is None:
        own_store = Store.open()
        active_room = Room(own_store)
    try:
        answer = active_room.running_sessions(engine="claude", live=False)
    finally:
        if own_store is not None:
            own_store.close()
    if not answer.get("ok"):
        raise Refused(f"Room.running_sessions failed: {answer.get('error')}")
    rows = answer.get("items") or []

    by_version: dict[str, list[int]] = {}
    unknown: list[dict[str, Any]] = []
    for row in rows:
        sid = row.get("id")
        pid = row.get("pid")
        pid_start = row.get("pid_start")
        boot_id = row.get("boot_id")
        proc_state = read_process(
            pid,
            pid_start,
            boot_id,
            proc=proc_root,
            boot_id_path=boot_id_path,
        )
        if proc_state == "gone":
            continue
        if proc_state != "alive" or not isinstance(pid, int):
            unknown.append({"session_id": sid, "pid": pid, "version": "not known", "reason": "process_not_known"})
            continue
        try:
            exe_target = os.readlink(proc_root / str(pid) / "exe")
        except OSError as exc:
            unknown.append(
                {
                    "session_id": sid,
                    "pid": pid,
                    "version": "not known",
                    "reason": f"exe_unreadable:{type(exc).__name__}",
                }
            )
            continue
        name = Path(exe_target).name
        if VERSION_RE.match(name):
            by_version.setdefault(name, []).append(pid)
        else:
            unknown.append(
                {
                    "session_id": sid,
                    "pid": pid,
                    "version": "not known",
                    "reason": f"unrecognized_exe:{name}",
                }
            )
    return {"by_version": by_version, "unknown": unknown}


def read_json(path: Path, default=None):
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise Refused(f"{path} is not valid JSON ({exc}); fix it by hand, nothing was changed")


def write_json_atomic(path: Path, data, *, trailing_newline=True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=False) + ("\n" if trailing_newline else "")
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    if path.exists():
        os.chmod(tmp, path.stat().st_mode & 0o777)
    os.replace(tmp, path)


def load_record(paths: Paths) -> dict:
    record = read_json(paths.record, default=None) or {}
    record.setdefault("schema", 1)
    record.setdefault("good", [])
    return record


def good_versions(record: dict) -> list[str]:
    return sorted({entry["version"] for entry in record.get("good", [])}, key=vkey)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# ---------------------------------------------------------------------------------------------
# Update state
# ---------------------------------------------------------------------------------------------

def update_state(paths: Paths, environ=None) -> dict:
    """Who decides whether the background updater runs, mirroring Claude Code's own check."""
    environ = os.environ if environ is None else environ
    settings = read_json(paths.settings, default={}) or {}
    env_block = settings.get("env") or {}
    config = read_json(paths.global_config, default={}) or {}
    reasons = []
    for name in ("DISABLE_UPDATES", "DISABLE_AUTOUPDATER", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"):
        if truthy(env_block.get(name)):
            reasons.append(f"settings.json env {name}={env_block.get(name)}")
        if truthy(environ.get(name)):
            reasons.append(f"this shell's environment {name} (affects only processes started from it)")
    legacy_off = config.get("autoUpdates") is False
    protected = config.get("installMethod") == "native" and config.get("autoUpdatesProtectedForNative") is True
    if legacy_off and not protected:
        reasons.append("~/.claude.json autoUpdates=false")
    return {
        "frozen_by_us": truthy(env_block.get(FREEZE_KEY)),
        "settings_reasons": [r for r in reasons if not r.startswith("this shell")],
        "reasons": reasons,
        "channel": settings.get("autoUpdatesChannel", "latest (default)"),
        "minimum_version": settings.get("minimumVersion"),
        "legacy_autoupdates_false_ignored": legacy_off and protected,
    }


# ---------------------------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------------------------

# @beacon[
#   id=opc@claude_version.cmd_status,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Show the launcher target, disk versions and running Claude versions from Room.running_sessions plus witnessed process executables; retain visible unknowns, the known-good record, rollback choice and update state.,
# ]
def cmd_status(
    paths: Paths,
    out=print,
    *,
    room: Any = None,
    proc_root: Path = Path("/proc"),
    boot_id_path: Path = Path("/proc/sys/kernel/random/boot_id"),
) -> int:
    current = current_version(paths)
    record = load_record(paths)
    good = good_versions(record)
    on_disk = versions_on_disk(paths)
    running_info = running_versions(paths, room=room, proc_root=proc_root, boot_id_path=boot_id_path)
    running = running_info["by_version"]
    running_unknown = running_info["unknown"]
    copies = {entry["version"] for entry in record["good"]
              if entry.get("kept_copy") and Path(entry["kept_copy"]).is_file()}
    target = os.readlink(paths.launcher) if paths.launcher.is_symlink() else None
    out(f"Claude Code now:   {current or 'UNKNOWN'}")
    if target is None:
        out(f"launcher:          {paths.launcher} is {'missing' if not paths.launcher.exists() else 'NOT a symlink (custom launcher)'}")
    else:
        out(f"launcher:          {paths.launcher} -> {target}")
    out("versions on disk:  " + (", ".join(on_disk) or "(none)"))
    for version in reversed(on_disk):
        tags = []
        if version == current:
            tags.append("current")
        if version in good:
            tags.append("known-good")
        if version in running:
            pids_text = ", ".join(str(p) for p in running[version])
            tags.append(f"running (pid {pids_text})")
        stamp = dt.datetime.fromtimestamp((paths.versions / version).stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        out(f"  {version:<10} installed {stamp}  {' · '.join(tags)}")
    for item in running_unknown:
        out(f"  running version:   not known (session={item['session_id']} pid={item['pid']} reason={item['reason']})")
    if good:
        out("known-good:        " + ", ".join(good) + f"   (record: {paths.record})")
        missing = [v for v in good if v not in on_disk]
        for version in missing:
            how = "kept copy present" if version in copies else "no kept copy"
            out(f"  {version} is no longer in versions/: {how}")
    else:
        out("known-good:        none recorded yet (mark one: claude_version.sh mark-good)")
    state = update_state(paths)
    if state["frozen_by_us"]:
        out(f"auto-update:       FROZEN (settings.json env {FREEZE_KEY}=1); undo with: claude_version.sh unfreeze")
    elif state["settings_reasons"]:
        out("auto-update:       OFF (" + "; ".join(state["settings_reasons"]) + ")")
    else:
        out("auto-update:       ON (the interactive claude UI updates in the background)")
    for reason in state["reasons"]:
        if reason.startswith("this shell"):
            out(f"  note: {reason}")
    out(f"channel:           {state['channel']}" +
        (f"   minimumVersion: {state['minimum_version']}" if state["minimum_version"] else ""))
    if state["legacy_autoupdates_false_ignored"]:
        out("  note: ~/.claude.json autoUpdates=false is the installer's own npm-updater switch; "
            "ignored on this native install (autoUpdatesProtectedForNative=true)")
    try:
        default = choose_target(paths, None)
    except Refused as exc:
        out(f"rollback default:  none ({exc})")
    else:
        if default != current:
            out(f"rollback default:  {default}")
    return 0


def keep_copy(paths: Paths, version: str, *, dry_run: bool) -> Path:
    source = paths.versions / version
    dest = paths.copies / version
    if dest.is_file() and dest.stat().st_size == source.stat().st_size:
        return dest
    if dry_run:
        return dest
    paths.copies.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{version}.tmp-{os.getpid()}")
    try:
        os.link(source, tmp)          # same filesystem: no extra space while versions/ keeps it
    except OSError:
        shutil.copy2(source, tmp)
    os.replace(tmp, dest)
    return dest


def last_verdict(paths: Paths, version: str, *, state_root: str | None = None) -> str | None:
    """The state of the newest advisory verdict for this binary's sha12, or None only when absent."""
    binary = paths.versions / version
    if not binary.is_file():
        return None
    import native_check

    root = Path(state_root) if state_root else native_check.state_dir()
    verdict_path = root / f"check-claude-{sha256(binary)[:12]}.json"
    try:
        raw = verdict_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise Refused(f"corrupt_verdict: {verdict_path} is not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise Refused(f"corrupt_verdict: {verdict_path} must be a JSON object")
    return data.get("state")


def run_author_note_33_live(binary: Path) -> dict[str, Any]:
    """Run Author note 33 checks (route variables, reply four fields, effort sources) live on `binary`."""
    import oc_upgrade_checks

    return oc_upgrade_checks.check_claude_author_note_33(binary)


def run_stdio_probe_live(binary: Path) -> dict[str, Any]:
    """Run `stdio_probe`'s FIFO stdio check live on `binary`."""
    from claude_headless import stdio_probe

    return asyncio.run(stdio_probe.probe(str(binary)))


def run_sealed_writer_wire_check_live(binary: Path) -> dict[str, Any]:
    """Run the zero-network loopback sealed_writer wire-capture guard live on `binary`."""
    import oc_upgrade_checks

    return oc_upgrade_checks.check_claude_sealed_writer_wire(binary)


def _require_live_mark_good_checks(
    binary: Path,
    *,
    author_note_33_checker: Any = None,
    stdio_checker: Any = None,
    wire_checker: Any = None,
) -> dict[str, Any]:
    an33_fn = run_author_note_33_live if author_note_33_checker is None else author_note_33_checker
    stdio_fn = run_stdio_probe_live if stdio_checker is None else stdio_checker
    wire_fn = run_sealed_writer_wire_check_live if wire_checker is None else wire_checker
    try:
        an33 = an33_fn(binary)
    except Exception as exc:
        raise Refused(f"author_note_33_check_failed: {type(exc).__name__}: {exc}") from exc
    if not isinstance(an33, dict) or an33.get("ok") is not True:
        reason = an33.get("reason") if isinstance(an33, dict) else f"unreadable result {an33!r}"
        raise Refused(f"author_note_33_check_failed: {reason or 'unknown result'}")
    try:
        stdio = stdio_fn(binary)
    except Exception as exc:
        raise Refused(f"stdio_probe_failed: {type(exc).__name__}: {exc}") from exc
    if not isinstance(stdio, dict) or stdio.get("ok") is not True:
        reason = stdio.get("reason") if isinstance(stdio, dict) else f"unreadable result {stdio!r}"
        raise Refused(f"stdio_probe_failed: {reason or 'unknown result'}")
    try:
        wire = wire_fn(binary)
    except Exception as exc:
        raise Refused(f"sealed_writer_wire_check_failed: {type(exc).__name__}: {exc}") from exc
    if not isinstance(wire, dict) or wire.get("ok") is not True:
        reason = wire.get("reason") if isinstance(wire, dict) else f"unreadable result {wire!r}"
        raise Refused(f"sealed_writer_wire_check_failed: {reason or 'unknown result'}")
    return {"author_note_33": an33, "stdio_probe": stdio, "sealed_writer_wire": wire}


# @beacon[
#   id=opc@claude_version.cmd_mark_good,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Runs Author note 33 checks, stdio_probe FIFO stdio check, and sealed_writer loopback wire-capture guard live before recording a version as known-good (refusing visibly on failure or unknown result), keeps up to 2 atomic binary copies, and writes claude-code-known-good.json.,
# ]
def cmd_mark_good(
    paths: Paths,
    version: str | None,
    note: str | None,
    *,
    dry_run=False,
    out=print,
    state_root: str | None = None,
    author_note_33_checker: Any = None,
    stdio_checker: Any = None,
    wire_checker: Any = None,
) -> int:
    version = version or current_version(paths)
    if not version:
        raise Refused("no version given and the launcher's current version is unknown")
    if not VERSION_RE.match(version):
        raise Refused(f"{version!r} is not a version number like 2.1.300")
    binary = paths.versions / version
    if not binary.is_file():
        raise Refused(f"{version} is not on disk ({binary}); mark-good needs its binary to keep")
    _require_live_mark_good_checks(
        binary,
        author_note_33_checker=author_note_33_checker,
        stdio_checker=stdio_checker,
        wire_checker=wire_checker,
    )
    record = load_record(paths)
    record["good"] = [entry for entry in record["good"] if entry["version"] != version]
    entry = {"version": version, "marked_at": now_iso(), "note": note or "",
             "sha256": None if dry_run else sha256(binary), "kept_copy": None}
    record["good"].append(entry)
    record["good"].sort(key=lambda e: vkey(e["version"]))
    keep = set(good_versions(record)[-KEEP_COPIES:])
    for item in record["good"]:
        if item["version"] in keep:
            item["kept_copy"] = str(keep_copy(paths, item["version"], dry_run=dry_run)) \
                if (paths.versions / item["version"]).is_file() else item.get("kept_copy")
        elif item.get("kept_copy"):
            if not dry_run:
                Path(item["kept_copy"]).unlink(missing_ok=True)
            out(f"dropped the kept copy of {item['version']} (only the newest {KEEP_COPIES} good versions keep one)")
            item["kept_copy"] = None
    if dry_run:
        out(f"DRY RUN: would mark {version} good in {paths.record} and keep its binary in {paths.copies}")
        return 0
    write_json_atomic(paths.record, record)
    out(f"marked {version} good · verdict: {last_verdict(paths, version, state_root=state_root) or 'none'} "
        f"({paths.record}); binary kept at {entry['kept_copy']}")
    return 0


def cmd_unmark(paths: Paths, version: str, *, dry_run=False, out=print) -> int:
    record = load_record(paths)
    entries = [entry for entry in record["good"] if entry["version"] == version]
    if not entries:
        raise Refused(f"{version} is not marked good")
    if dry_run:
        out(f"DRY RUN: would remove {version} from {paths.record}")
        return 0
    for entry in entries:
        if entry.get("kept_copy"):
            Path(entry["kept_copy"]).unlink(missing_ok=True)
    record["good"] = [entry for entry in record["good"] if entry["version"] != version]
    write_json_atomic(paths.record, record)
    out(f"{version} is no longer marked good")
    return 0


def choose_target(paths: Paths, requested: str | None) -> str:
    """Return explicit requested version, else strictly the newest recorded known-good version (never unmarked on-disk binaries)."""
    if requested:
        if not VERSION_RE.match(requested):
            raise Refused(f"{requested!r} is not a version number like 2.1.299")
        return requested
    current = current_version(paths)
    good = [v for v in good_versions(load_record(paths)) if v != current]
    if good:
        older = [v for v in good if current is None or vkey(v) < vkey(current)]
        return (older or good)[-1]
    raise Refused(
        "no known-good version is recorded (unmarked on-disk binaries are never selected automatically); "
        "name one explicitly: claude_version.sh rollback 2.1.299"
    )


def set_freeze(paths: Paths, frozen: bool, *, dry_run=False, out=print) -> bool:
    """Set or clear env.DISABLE_AUTOUPDATER in ~/.claude/settings.json; returns True if it changed."""
    exists = paths.settings.exists()
    raw = paths.settings.read_text(encoding="utf-8") if exists else ""
    settings = read_json(paths.settings, default={}) if exists else {}
    if not isinstance(settings, dict):
        raise Refused(f"{paths.settings} is not a JSON object; nothing was changed")
    env_block = settings.get("env")
    if env_block is not None and not isinstance(env_block, dict):
        raise Refused(f"{paths.settings} has a non-object env; nothing was changed")
    current = (env_block or {}).get(FREEZE_KEY)
    if frozen and current == "1":
        out(f"already frozen ({paths.settings} env {FREEZE_KEY}=1)")
        return False
    if not frozen and current is None:
        out(f"not frozen by {paths.settings} (no env {FREEZE_KEY}); nothing to change")
        return False
    if frozen:
        settings.setdefault("env", {})[FREEZE_KEY] = "1"
        action = f"set env {FREEZE_KEY}=\"1\""
    else:
        del settings["env"][FREEZE_KEY]
        if not settings["env"]:
            del settings["env"]
        action = f"removed env {FREEZE_KEY}"
    if dry_run:
        out(f"DRY RUN: would back up {paths.settings} and {action} (no other key changes)")
        return True
    if exists:
        backup = paths.settings.with_name(
            f"settings.json.bak-claude-version-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(paths.settings, backup)
        out(f"backed up {paths.settings} -> {backup.name}")
    write_json_atomic(paths.settings, settings, trailing_newline=raw.endswith("\n") or not exists)
    out(f"{action} in {paths.settings}")
    return True


# @beacon[
#   id=opc@claude_version.cmd_freeze,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=freeze/unfreeze: the one reversible key (settings.json env DISABLE_AUTOUPDATER) that stops or restarts Claude Code's background updates; backs the file up first.,
# ]
def cmd_freeze(paths: Paths, frozen: bool, *, dry_run=False, out=print) -> int:
    set_freeze(paths, frozen, dry_run=dry_run, out=out)
    if not frozen and not dry_run:
        out("Automatic updates are back on: the next interactive `claude` start updates to the newest "
            "release on your channel. Mark it good once it has run real work: claude_version.sh mark-good")
    return 0


# ---------------------------------------------------------------------------------------------
# Static checks (V3): `check` and `update`
# ---------------------------------------------------------------------------------------------

def installer_binary(paths: Paths) -> str | None:
    """`claude install` runs through the launcher's binary when present, else the newest binary on disk."""
    if paths.launcher.is_file():
        try:
            return str(Path(os.path.realpath(paths.launcher)))
        except OSError:
            return str(paths.launcher)
    on_disk = versions_on_disk(paths)
    return str(paths.versions / on_disk[-1]) if on_disk else None


def verdict_line(verdict: dict) -> str:
    """One concise NP8-clean line: state, item count and names (at most 20; never a value)."""
    items = verdict.get("items") or []
    names = sorted({str(item.get("name")) for item in items if item.get("name")})
    shown = ", ".join(names[:20]) + (f", +{len(names) - 20} more" if len(names) > 20 else "")
    return (f"check {verdict.get('runtime')} {verdict.get('version') or '(version unknown)'}: "
            f"{verdict.get('state')} — {len(items)} item(s)" + (": " + shown if names else ""))


def run_check(path, *, version, mode="static", state_root, out=print) -> dict | None:
    """Run the static checks on exactly `path`, print the summary; → the verdict, or None when no verdict was written."""
    import native_check
    try:
        verdict = native_check.run("claude", path, version=version, mode=mode, state_root=state_root)
    except (OSError, ValueError) as error:
        out(f"check: {type(error).__name__}: {error}")
        return None
    if verdict.get("aborted"):
        out(f"check: {path} changed while it was read; nothing was written for sha12 {verdict.get('sha12')}")
        return None
    out(verdict_line(verdict))
    return verdict


def stage_candidate(paths: Paths, version: str, *, out=print) -> tuple[Path | None, Path | None]:
    """Install `version` under a scratch HOME; → (the staged binary inside it, the scratch dir) or (None, scratch)."""
    installer = installer_binary(paths)
    if not installer:
        out("check: no installer binary is available (no launcher, no version on disk)")
        return None, None
    scratch = Path(tempfile.mkdtemp(prefix="claude-check-"))
    staged = scratch / ".local/share/claude/versions" / version
    # The staged installer must read and write only the scratch HOME: the real Claude binary honours
    # XDG_DATA_HOME (versions), XDG_STATE_HOME (locks), XDG_CACHE_HOME (staging) and CLAUDE_CONFIG_DIR, and every
    # headless session exports CLAUDE_CONFIG_DIR at the live account. HOME alone does not isolate it.
    stage_env = {name: value for name, value in os.environ.items()
                 if name not in ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
                                 "CLAUDE_CONFIG_DIR")}
    stage_env["HOME"] = str(scratch)
    try:
        done = subprocess.run([installer, "install", version], stdin=subprocess.DEVNULL,
                              env=stage_env, cwd=str(scratch))
    except OSError as error:
        out(f"check: staging {version} under a scratch HOME failed: {error}")
        return None, scratch
    if done.returncode != 0:
        out(f"check: `claude install {version}` under a scratch HOME exited {done.returncode}; nothing checked")
        return None, scratch
    if not staged.is_file() or staged.stat().st_size == 0:
        out(f"check: staging produced no binary at {staged}")
        return None, scratch
    resolved = staged.resolve()
    inside = scratch.resolve()
    if resolved != inside and inside not in resolved.parents:
        out(f"check: the staged binary resolves outside the scratch HOME ({resolved}); not reading it")
        return None, scratch
    return resolved, scratch


def cmd_check(
    paths: Paths,
    target: str | None,
    *,
    state_root: str | None = None,
    out=print,
    author_note_33_checker: Any = None,
    stdio_checker: Any = None,
    wire_checker: Any = None,
) -> int:
    """`check [TARGET]`: runs native_check, Author note 33, stdio_probe, and sealed-writer wire capture (advisory display)."""
    import native_check

    real_state_root = Path(state_root) if state_root else native_check.state_dir()

    def _run_all(binary: Path, version: str) -> int:
        verdict = run_check(binary, version=version, state_root=real_state_root, out=out)
        if not verdict:
            return 1
        an33_fn = run_author_note_33_live if author_note_33_checker is None else author_note_33_checker
        stdio_fn = run_stdio_probe_live if stdio_checker is None else stdio_checker
        wire_fn = run_sealed_writer_wire_check_live if wire_checker is None else wire_checker
        an33 = an33_fn(binary)
        stdio = stdio_fn(binary)
        wire = wire_fn(binary)
        out(f"author-note-33:    {'ok' if isinstance(an33, dict) and an33.get('ok') else 'fail'} ({an33})")
        out(f"stdio-probe:       {'ok' if isinstance(stdio, dict) and stdio.get('ok') else 'fail'} ({stdio})")
        out(f"sealed-writer-wire:{'ok' if isinstance(wire, dict) and wire.get('ok') else 'fail'} ({wire})")
        return 0 if (
            isinstance(an33, dict) and an33.get("ok")
            and isinstance(stdio, dict) and stdio.get("ok")
            and isinstance(wire, dict) and wire.get("ok")
        ) else 1

    if target is not None and Path(target).is_file():
        name = Path(target).name
        version = name if VERSION_RE.match(name) else "unknown"
        return _run_all(Path(target).resolve(), version)
    if target is None:
        if not paths.launcher.is_file():
            out(f"check: no launcher at {paths.launcher}")
            return 1
        resolved = Path(os.path.realpath(paths.launcher))
        if not resolved.is_file():
            out(f"check: the launcher target {resolved} does not exist")
            return 1
        return _run_all(resolved, current_version(paths) or "unknown")
    if VERSION_RE.match(target) and (paths.versions / target).is_file():
        return _run_all(paths.versions / target, target)
    if not VERSION_RE.match(target):
        out(f"check: {target!r} is neither an existing file nor a version number like 2.1.300")
        return 1
    staged, scratch = stage_candidate(paths, target, out=out)
    try:
        if staged is None:
            return 1
        return _run_all(staged, target)
    finally:
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)


def install_now(installer: str, version: str | None, *, out=print) -> int:
    """Run `[installer, install, VERSION?]` under the real HOME; → the installer's exact exit code."""
    command = [installer, "install"] + ([version] if version else [])
    out(f"installing{' ' + version if version else ' the newest release'} under the real HOME ({installer})")
    done = subprocess.run(command, stdin=subprocess.DEVNULL)
    return done.returncode


def cmd_update(paths: Paths, target: str | None, *, state_root: str | None = None, out=print) -> int:
    """`update [VERSION]`: check the candidate first, then install; the install's exit code is the command's.

    A red or inconclusive verdict is printed and never changes what happens: nothing is refused.
    """
    import native_check
    real_state_root = Path(state_root) if state_root else native_check.state_dir()
    installer = installer_binary(paths)
    if not installer:
        out("update: no installer binary is available (no launcher, no version on disk)")
        return 1
    if target is not None:
        verdict = None
        if VERSION_RE.match(target) and (paths.versions / target).is_file():
            verdict = run_check(paths.versions / target, version=target, state_root=real_state_root, out=out)
        elif VERSION_RE.match(target):
            staged, scratch = stage_candidate(paths, target, out=out)
            try:
                if staged is not None:
                    verdict = run_check(staged, version=target, state_root=real_state_root, out=out)
            finally:
                if scratch is not None:
                    shutil.rmtree(scratch, ignore_errors=True)
        else:
            out(f"update: {target!r} is not a version number like 2.1.300")
            return 1
        code = install_now(installer, target, out=out)
        if verdict is not None:
            if code != 0:
                out(f"the install exited {code}; the candidate verdict above stands: {verdict.get('state')}")
            else:
                out(f"candidate verdict: {verdict.get('state')}")
        return code
    code = install_now(installer, None, out=out)
    if paths.launcher.is_file():
        resolved = Path(os.path.realpath(paths.launcher))
        if resolved.is_file():
            run_check(resolved, version=current_version(paths) or "unknown", mode="post-install",
                      state_root=real_state_root, out=out)
        else:
            out(f"post-install: the launcher target {resolved} does not exist; no check ran")
    else:
        out("post-install: no launcher exists; no check ran")
    return code


def restore_binary(paths: Paths, version: str, *, dry_run: bool, out) -> str:
    """Ensure versions/<version> exists from on-disk binary or SHA-256-verified kept copy (zero fallthrough)."""
    dest = paths.versions / version
    if dest.is_file() and dest.stat().st_size > 0:
        return "on-disk"
    record = load_record(paths)
    for entry in record["good"]:
        if entry["version"] != version:
            continue
        copy = Path(entry["kept_copy"]) if entry.get("kept_copy") else None
        if copy and copy.is_file():
            if entry.get("sha256") and sha256(copy) != entry["sha256"]:
                raise Refused(
                    f"corrupt_kept_copy: kept copy of {version} at {copy} fails its sha256 check"
                )
            if dry_run:
                out(f"DRY RUN: would restore {version} from the kept copy {copy}")
                return "kept-copy"
            tmp = dest.with_name(f"{version}.tmp.{os.getpid()}.0")
            try:
                os.link(copy, tmp)
            except OSError:
                shutil.copy2(copy, tmp)
            os.chmod(tmp, 0o755)
            os.replace(tmp, dest)
            out(f"restored {version} into {paths.versions} from the kept copy")
            return "kept-copy"
    raise Refused(
        f"no_kept_copy: {version} is not on disk ({dest}) and has no valid kept copy in {paths.record}"
    )


def repoint(paths: Paths, version: str) -> None:
    tmp = paths.launcher.with_name(f".claude.tmp-{os.getpid()}")
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    os.symlink(str(paths.versions / version), tmp)
    os.replace(tmp, paths.launcher)


def launcher_reports(paths: Paths) -> str | None:
    result = subprocess.run(
        [str(paths.launcher), "--version"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise Refused(
            f"launcher_version_failed: {paths.launcher} --version exited {result.returncode}: "
            f"{(result.stderr or result.stdout).strip()}"
        )
    return result.stdout.strip() or None


# @beacon[
#   id=opc@claude_version.cmd_rollback,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=rollback: freeze, then point ~/.local/bin/claude strictly at the chosen known-good (or explicit) version from on-disk or SHA-256-verified kept copy (refusing corrupt_kept_copy visibly with no fallthrough).,
# ]
def cmd_rollback(paths: Paths, requested: str | None, *, freeze=True, dry_run=False, out=print) -> int:
    if paths.launcher.exists() and not paths.launcher.is_symlink():
        raise Refused(f"{paths.launcher} is not a symlink (a custom launcher); switch versions by hand")
    before = current_version(paths)
    target = choose_target(paths, requested)
    out(f"current {before or 'UNKNOWN'} -> target {target}" + ("  (DRY RUN: nothing will change)" if dry_run else ""))
    if freeze:
        set_freeze(paths, True, dry_run=dry_run, out=out)   # first: no interactive start can update meanwhile
    if target == before:
        out(f"already on {target}; nothing to switch")
    else:
        how = restore_binary(paths, target, dry_run=dry_run, out=out)
        if dry_run:
            out(f"DRY RUN: would repoint {paths.launcher} -> {paths.versions / target}")
            return 0
        if current_version(paths) != target:
            repoint(paths, target)
        out(f"{paths.launcher} -> {os.readlink(paths.launcher)}  ({how})")
    if dry_run:
        return 0
    reported = launcher_reports(paths)
    out(f"`claude --version` now reports: {reported or 'NOTHING (check the binary)'}")
    if not reported or not reported.startswith(target):
        out("WARNING: the launcher does not report the target version")
        return 1
    out("")
    out("Next: restart the Claude host so new generations run this version:")
    out(f'  wsl bash -lc "bash {RESTART}"')
    out("then reload the pane (http://127.0.0.1:9911). Updates stay frozen until:")
    out(f'  wsl bash -lc "bash {SCRIPT} unfreeze"')
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="claude_version.sh",
        description="Claude Code (native WSL install) version status, static checks, update, known-good record, "
                    "rollback and update freeze.",
        epilog=f'From PowerShell: wsl bash -lc "bash {SCRIPT} rollback"')
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="current version, versions on disk, known-good, update state")
    check = sub.add_parser("check", help="static checks on a version or a binary file; writes its verdict")
    check.add_argument("target", nargs="?", help="a version (staged under a scratch HOME when absent), or a file path")
    check.add_argument("--state-root", help="where verdicts and names files live (default: ~/.local/state/opencode-companion/native-surface)")
    upd = sub.add_parser("update", help="check the candidate, then install it (a check never refuses an install)")
    upd.add_argument("version", nargs="?", help="the version to install (default: the newest release)")
    upd.add_argument("--state-root", help="where verdicts and names files live (default: ~/.local/state/opencode-companion/native-surface)")
    mark = sub.add_parser("mark-good", help="record a version (default: current) as known-good")
    mark.add_argument("version", nargs="?")
    mark.add_argument("--state-root", help="where to read the last verdict (default: ~/.local/state/opencode-companion/native-surface)")
    _add_note_flag(mark, help_text="why it is good (stored in the record)")
    mark.add_argument("--dry-run", action="store_true")
    unmark = sub.add_parser("unmark", help="remove a version from the known-good record")
    unmark.add_argument("version")
    unmark.add_argument("--dry-run", action="store_true")
    roll = sub.add_parser("rollback", help="switch to the known-good (or named) version and freeze updates")
    roll.add_argument("version", nargs="?")
    roll.add_argument("--no-freeze", action="store_true", help="switch without freezing updates")
    roll.add_argument("--dry-run", action="store_true")
    for name, text in (("freeze", "stop automatic updates"), ("unfreeze", "allow automatic updates again")):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("--dry-run", action="store_true")
    return parser


# @beacon[
#   id=opc@claude_version.main,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Entry point of scripts/claude_version.sh (status · check · update · mark-good · unmark · rollback · freeze · unfreeze); every path from $HOME. check binds the static checks to one artifact (a version not on disk is staged under a scratch HOME); update checks the candidate and then installs, and no check ever refuses it.,
# ]
def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    paths = Paths(Path(os.environ.get("HOME") or Path.home()))
    try:
        if args.command == "status":
            return cmd_status(paths)
        if args.command == "check":
            return cmd_check(paths, args.target, state_root=args.state_root)
        if args.command == "update":
            return cmd_update(paths, args.version, state_root=args.state_root)
        if args.command == "mark-good":
            return cmd_mark_good(paths, args.version, _resolve_note(args), dry_run=args.dry_run,
                                 state_root=args.state_root)
        if args.command == "unmark":
            return cmd_unmark(paths, args.version, dry_run=args.dry_run)
        if args.command == "rollback":
            return cmd_rollback(paths, args.version, freeze=not args.no_freeze, dry_run=args.dry_run)
        return cmd_freeze(paths, args.command == "freeze", dry_run=args.dry_run)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
