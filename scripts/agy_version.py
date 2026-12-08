#!/usr/bin/env python3
"""Antigravity's wrapper: status · check · mark-good · rollback (P5 [ap:QI5PMT] §6.4).

Antigravity updates itself, so there is no `update` verb and no script of ours runs `agy` (P2's N10, NP7): every verb
reads bytes. `check` runs the static checks on the installed binary and writes its verdict (`mode: "post-install"`);
`mark-good` keeps an atomic copy of the binary, two at most, as `claude_version.keep_copy` does; `rollback` puts the
newest kept copy back over the binary by temp file and `os.replace`.

    oc.sh agy_version status
    oc.sh agy_version check [--binary PATH] [--state-root PATH]
    oc.sh agy_version mark-good [--binary PATH] [--copies-dir PATH]
    oc.sh agy_version rollback [--binary PATH] [--copies-dir PATH]

Every path comes from flags, then `OC_AGY_BIN`/`XDG_STATE_HOME`, then `$HOME`; the tests run against scratch homes.
Standard library and local repository modules only.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import time

KEEP_COPIES = 2
HOST_HEALTH_DEADLINE_S = 2.0


def default_binary() -> Path:
    return Path(os.environ.get("OC_AGY_BIN") or os.path.expanduser("~/.local/bin/agy"))


def default_copies() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "opencode-companion" / "antigravity-known-good"


def sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def host_version() -> str | None:
    """The version the host last read from agy (`health.lifecycle.neon.login_check.agy_version`), or None.

    A short-deadline read of the live host, exactly as `oc.sh neon_switch check` reads it; a host that is down or
    older than this field simply leaves the version unknown (the check records names, not a version).
    """
    try:
        from claude_headless.client import Client, SOCKET_PATH
        client = Client(Path(os.environ.get("OC_CLAUDE_HOST_SOCKET") or SOCKET_PATH))
        deadline = time.monotonic() + HOST_HEALTH_DEADLINE_S
        health = client.request("health", connect_wait=False, deadline=deadline)
        login_check = ((health.get("lifecycle") or {}).get("neon") or {}).get("login_check") \
            if isinstance(health, dict) else None
        if isinstance(login_check, dict) and isinstance(login_check.get("agy_version"), str):
            return login_check["agy_version"]
    except Exception:  # noqa: BLE001 — no host, no version; never a reason a verb fails
        return None
    return None


def verdict_state(state_root: Path, sha12: str) -> dict | None:
    import native_check
    try:
        return native_check.read_verdict("antigravity", sha12, state_root=state_root)
    except (OSError, ValueError):
        return None


def cmd_status(binary: Path, state_root: Path, out=print) -> int:
    if not binary.is_file():
        out(f"agy: {binary} is missing")
        return 1
    digest = sha256(binary)
    verdict = verdict_state(state_root, digest[:12])
    out(f"agy: {binary}")
    out(f"installed: sha12 {digest[:12]} ({binary.stat().st_size} bytes)")
    out(f"version (host last read): {host_version() or 'unknown'}")
    out(f"last verdict: {verdict.get('state') if verdict else 'none'}"
        + (f" (at {verdict.get('at')}, sha12 {verdict.get('binary', {}).get('sha256', '')[:12]})" if verdict else ""))
    return 0


def cmd_check(binary: Path, state_root: Path, out=print) -> int:
    import native_check
    if not binary.is_file():
        out(f"check: {binary} is missing")
        return 1
    try:
        verdict = native_check.run("antigravity", binary, version=host_version(), mode="post-install",
                                   state_root=state_root)
    except (OSError, ValueError) as error:
        out(f"check: {type(error).__name__}: {error}")
        return 1
    if verdict.get("aborted"):
        out(f"check: {binary} changed while it was read; nothing was written for sha12 {verdict.get('sha12')}")
        return 1
    items = verdict.get("items") or []
    names = sorted({str(item.get("name")) for item in items if item.get("name")})
    out(f"check antigravity {verdict.get('version') or '(version unknown)'}: {verdict.get('state')} — "
        f"{len(items)} item(s)" + (": " + ", ".join(names) if names else ""))
    return 0


def kept_copies(copies: Path) -> list[Path]:
    try:
        return sorted((path for path in copies.iterdir() if path.is_file() and not path.name.startswith(".")),
                      key=lambda path: path.stat().st_mtime_ns, reverse=True)
    except OSError:
        return []


def cmd_mark_good(binary: Path, copies: Path, state_root: Path, out=print) -> int:
    if not binary.is_file():
        out(f"mark-good: {binary} is missing")
        return 1
    digest = sha256(binary)
    sha12 = digest[:12]
    copies.mkdir(parents=True, exist_ok=True)
    dest = copies / sha12
    if not (dest.is_file() and sha256(dest) == digest):
        tmp = dest.with_name(f".{sha12}.tmp-{os.getpid()}")
        # A real copy, never a hard link: agy's updater replaces the binary in place, and a link would be its bytes.
        shutil.copy2(binary, tmp)
        os.replace(tmp, dest)
    for old in kept_copies(copies)[KEEP_COPIES:]:
        old.unlink(missing_ok=True)
    verdict = verdict_state(state_root, sha12)
    out(f"marked good: sha12 {sha12} ({binary.stat().st_size} bytes), kept at {dest}")
    out(f"version (host last read): {host_version() or 'unknown'}; last verdict: "
        f"{verdict.get('state') if verdict else 'none'}")
    return 0


def cmd_rollback(binary: Path, copies: Path, out=print) -> int:
    kept = kept_copies(copies)
    if not kept:
        out(f"rollback: no kept copy exists in {copies}")
        return 1
    source = kept[0]
    tmp = binary.with_name(f".{binary.name}.rollback-{os.getpid()}")
    binary.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, tmp)
    os.chmod(tmp, 0o755)
    os.replace(tmp, binary)
    out(f"restored {binary} from the kept copy {source.name} (sha12 {source.name})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agy_version.sh",
        description="Antigravity (agy) version status, static checks, known-good copies and rollback. "
                    "It starts no agy, and it has no update verb.")
    sub = parser.add_subparsers(dest="command", required=True)

    def paths_args(command: argparse.ArgumentParser) -> None:
        command.add_argument("--binary", help="the agy binary (default: OC_AGY_BIN or ~/.local/bin/agy)")
        command.add_argument("--state-root", help="verdict folder (default: XDG_STATE_HOME/opencode-companion/native-surface)")
        command.add_argument("--copies-dir", help="kept copies (default: XDG_STATE_HOME/opencode-companion/antigravity-known-good)")

    paths_args(sub.add_parser("status", help="installed hash, the version the host last read, the last verdict"))
    paths_args(sub.add_parser("check", help="the static checks on the installed binary; writes its verdict"))
    paths_args(sub.add_parser("mark-good", help="keep an atomic copy of the binary (two at most)"))
    paths_args(sub.add_parser("rollback", help="restore the newest kept copy over the binary"))
    return parser


# @beacon[
#   id=agy-version@main,
#   slice_labels=opc-runtime-compat,
#   kind=ast,
#   comment=Antigravity's wrapper: status, check, mark-good, rollback. It starts no agy and has no update verb,
# ]
def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    import native_check
    binary = Path(args.binary).expanduser() if args.binary else default_binary()
    state_root = Path(args.state_root).expanduser() if args.state_root else native_check.state_dir()
    copies = Path(args.copies_dir).expanduser() if args.copies_dir else default_copies()
    if args.command == "status":
        return cmd_status(binary, state_root)
    if args.command == "check":
        return cmd_check(binary, state_root)
    if args.command == "mark-good":
        return cmd_mark_good(binary, copies, state_root)
    return cmd_rollback(binary, copies)


if __name__ == "__main__":
    raise SystemExit(main())
