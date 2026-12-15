#!/usr/bin/env python3
"""Antigravity's wrapper: status · check · mark-good · rollback (Unit 3 U3-P18).

Antigravity updates itself, so there is no `update` verb and no script of ours runs `agy`: every
verb reads bytes directly. `check` runs static checks on the installed binary; `mark-good` keeps up to two atomic copies indexed in `index.json` (newest first, no mtime scanning);
`rollback` restores an operator-named `--copy SHA` or the index's newest known-good copy after
verifying its recorded SHA-256. Fixed default paths under `$HOME` with explicit CLI flags only
(no env overrides, no host socket read, no silent swallows).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid

KEEP_COPIES = 2
INDEX_NAME = "index.json"


class AgyVersionError(RuntimeError):
    """Raised visibly when an operator version/rollback act fails or finds corrupt state."""


def default_binary() -> Path:
    return Path.home() / ".local/bin/agy"


def default_copies() -> Path:
    return Path.home() / ".local/state/opencode-companion/antigravity-known-good"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


def _atomic_copy_file(source: Path, dest: Path, *, mode: int | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open(source, "rb") as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, length=1 << 20)
            dst.flush()
            os.fsync(dst.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        else:
            shutil.copystat(source, tmp)
        os.replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


def load_index(copies: Path) -> dict:
    """Load the explicit known-good index; returns empty schema only when index.json is absent."""
    index_path = copies / INDEX_NAME
    try:
        raw = index_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"schema": 1, "copies": []}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AgyVersionError(f"corrupt_index: {index_path} is not valid JSON ({exc})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("copies"), list):
        raise AgyVersionError(f"corrupt_index: {index_path} must hold a 'copies' list")
    entries: list[dict] = []
    for item in data["copies"]:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("sha256"), str)
            or len(item["sha256"]) != 64
            or not isinstance(item.get("filename"), str)
            or not item["filename"]
        ):
            raise AgyVersionError(f"corrupt_index: malformed entry in {index_path}")
        entries.append(item)
    return {"schema": 1, "copies": entries}


def verdict_state(state_root: Path, sha12: str) -> dict | None:
    """Read advisory verdict for sha12; returns None only when no verdict file exists."""
    import native_check

    verdict_path = state_root / f"check-antigravity-{sha12}.json"
    if not verdict_path.exists():
        return None
    return native_check.read_verdict("antigravity", sha12, state_root=state_root)


def cmd_status(binary: Path, state_root: Path, copies: Path, out=print) -> int:
    if not binary.is_file():
        out(f"agy: {binary} is missing")
        return 1
    digest = sha256(binary)
    verdict = verdict_state(state_root, digest[:12])
    index = load_index(copies)
    kept = [entry["sha256"][:12] for entry in index["copies"]]
    out(f"agy: {binary}")
    out(f"installed: sha256 {digest} ({binary.stat().st_size} bytes)")
    out(f"kept copies ({len(kept)}): " + (", ".join(kept) if kept else "none"))
    out(
        f"last verdict: {verdict.get('state') if verdict else 'none'}"
        + (
            f" (at {verdict.get('at')}, sha12 {verdict.get('binary', {}).get('sha256', '')[:12]})"
            if verdict
            else ""
        )
    )
    return 0


def cmd_check(binary: Path, state_root: Path, out=print) -> int:
    import native_check

    if not binary.is_file():
        out(f"check: {binary} is missing")
        return 1
    verdict = native_check.run(
        "antigravity",
        binary,
        version=None,
        mode="post-install",
        state_root=state_root,
    )
    if verdict.get("aborted"):
        out(f"check: {binary} changed while it was read; nothing was written for sha12 {verdict.get('sha12')}")
        return 1
    items = verdict.get("items") or []
    names = sorted({str(item.get("name")) for item in items if item.get("name")})
    out(
        f"check antigravity: {verdict.get('state')} — "
        f"{len(items)} item(s)" + (": " + ", ".join(names) if names else "")
    )
    return 0


def cmd_mark_good(binary: Path, copies: Path, state_root: Path, out=print) -> int:
    if not binary.is_file():
        out(f"mark-good: {binary} is missing")
        return 1
    digest = sha256(binary)
    sha12 = digest[:12]
    size = binary.stat().st_size
    copies.mkdir(parents=True, exist_ok=True)
    dest = copies / sha12
    if not (dest.is_file() and sha256(dest) == digest):
        _atomic_copy_file(binary, dest)

    index = load_index(copies)
    remaining = [entry for entry in index["copies"] if entry["sha256"] != digest]
    new_entry = {
        "sha256": digest,
        "sha12": sha12,
        "filename": sha12,
        "size": size,
        "marked_at": _now_iso(),
    }
    ordered = [new_entry, *remaining]
    kept = ordered[:KEEP_COPIES]
    pruned = ordered[KEEP_COPIES:]
    _atomic_write_json(copies / INDEX_NAME, {"schema": 1, "copies": kept})
    kept_files = {entry["filename"] for entry in kept}
    for old in pruned:
        if old["filename"] not in kept_files:
            (copies / old["filename"]).unlink(missing_ok=True)

    verdict = verdict_state(state_root, sha12)
    out(f"marked good: sha12 {sha12} ({size} bytes), kept at {dest}")
    out(f"last verdict: {verdict.get('state') if verdict else 'none'}")
    return 0


def cmd_rollback(
    binary: Path,
    copies: Path,
    *,
    copy_sha: str | None = None,
    out=print,
) -> int:
    index = load_index(copies)
    entries = index["copies"]
    if not entries:
        raise AgyVersionError(f"no_kept_copy: no indexed known-good copy exists in {copies}")
    if copy_sha is not None:
        matches = [
            entry
            for entry in entries
            if entry["sha256"] == copy_sha or entry["sha256"].startswith(copy_sha)
        ]
        if not matches:
            raise AgyVersionError(f"copy_not_found: no indexed known-good copy matches {copy_sha!r}")
        if len(matches) > 1:
            raise AgyVersionError(f"copy_ambiguous: multiple indexed copies match {copy_sha!r}")
        chosen = matches[0]
    else:
        chosen = entries[0]

    source = copies / chosen["filename"]
    if not source.is_file():
        raise AgyVersionError(f"missing_kept_copy: indexed copy {source} is absent on disk")
    actual = sha256(source)
    if actual != chosen["sha256"]:
        raise AgyVersionError(
            f"corrupt_kept_copy: {source} sha256={actual} does not match indexed {chosen['sha256']}"
        )
    _atomic_copy_file(source, binary, mode=0o755)
    out(f"restored {binary} from indexed known-good copy {chosen['filename']} (sha256 {actual[:12]})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agy_version.sh",
        description="Antigravity (agy) version status, static checks, indexed known-good copies and rollback. "
                    "It starts no agy and has no update verb.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def paths_args(command: argparse.ArgumentParser) -> None:
        command.add_argument("--binary", help="the agy binary (default: ~/.local/bin/agy)")
        command.add_argument("--state-root", help="verdict folder (default: ~/.local/state/opencode-companion/native-surface)")
        command.add_argument("--copies-dir", help="indexed kept copies dir (default: ~/.local/state/opencode-companion/antigravity-known-good)")

    paths_args(sub.add_parser("status", help="installed SHA-256, indexed copies, and last advisory verdict"))
    paths_args(sub.add_parser("check", help="static checks on the installed binary; writes advisory verdict"))
    paths_args(sub.add_parser("mark-good", help="keep an atomic copy (at most two) in index.json"))
    rb = sub.add_parser("rollback", help="restore an indexed known-good copy over the binary")
    paths_args(rb)
    rb.add_argument("--copy", dest="copy_sha", default=None, help="exact SHA-256 or unique prefix from index.json")
    return parser


# @beacon[
#   id=agy-version@main,
#   slice_labels=opc-runtime-compat,
#   kind=ast,
#   comment=Antigravity operator version acts (status, check, mark-good, rollback) using fixed default paths or explicit flags, explicit index.json ordering with SHA-256 verification on rollback, and zero env overrides, host-socket reads, or silent swallows.,
# ]
def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    import native_check

    binary = Path(args.binary).expanduser() if args.binary else default_binary()
    state_root = Path(args.state_root).expanduser() if args.state_root else native_check.state_dir()
    copies = Path(args.copies_dir).expanduser() if args.copies_dir else default_copies()
    if args.command == "status":
        return cmd_status(binary, state_root, copies)
    if args.command == "check":
        return cmd_check(binary, state_root)
    if args.command == "mark-good":
        return cmd_mark_good(binary, copies, state_root)
    return cmd_rollback(binary, copies, copy_sha=args.copy_sha)


if __name__ == "__main__":
    raise SystemExit(main())
