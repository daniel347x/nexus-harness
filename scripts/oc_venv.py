#!/usr/bin/env python3
"""Build and publish opencode-companion's versioned ext4 runtime venv (P4 [ap:4DPUFC] §11e S12).

Runs on system python3 (stdlib only; listed on oc.sh's fast path) so it works with no venv present:

    bash scripts/oc.sh venv build
    bash scripts/oc.sh venv status [--json]

Each build lives at its final immutable path:
    ~/.local/share/opencode-companion/venvs/<sha256-prefix-of-requirements-runtime.txt>/

Under an exclusive build lock (flock), build() creates the venv directly at that final path (never
renamed afterwards so embedded paths stay right), writes its `complete` mark LAST, atomically
replaces the `~/.local/share/opencode-companion/venv` symlink, keeps the current and one previous
versioned folder, and removes older folders only when no live process's /proc/<pid>/cmdline names
them. An unmarked folder is an interrupted build: the next build deletes it and starts again, and
the symlink never names an unmarked folder.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from typing import Any

DEFAULT_BASE_ENV = "OC_VENV_BASE"
DEFAULT_REQUIREMENTS = Path(__file__).resolve().with_name("requirements-runtime.txt")
COMPLETE_MARK = "complete"
LOCK_NAME = ".build.lock"
HASH_PREFIX_LEN = 16


def default_base() -> Path:
    override = os.environ.get(DEFAULT_BASE_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local" / "share" / "opencode-companion"


def requirements_hash(requirements: Path) -> tuple[str, str]:
    raw = requirements.read_bytes()
    full = hashlib.sha256(raw).hexdigest()
    return full[:HASH_PREFIX_LEN], full


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_publish_link(link: Path, target: Path) -> bool:
    """Atomically point `link` at `target.resolve()`. Returns True if the link changed."""
    resolved_target = target.resolve()
    if link.exists() and not link.is_symlink():
        raise RuntimeError(f"refusing to replace non-symlink path: {link}")
    if link.is_symlink():
        try:
            if link.resolve(strict=True) == resolved_target:
                return False
        except OSError:
            pass
    tmp_link = link.parent / f".{link.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    try:
        os.symlink(str(resolved_target), tmp_link)
        os.replace(tmp_link, link)
    except BaseException:
        try:
            tmp_link.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return True


def _current_link_target(link: Path) -> Path | None:
    if not link.is_symlink():
        return None
    try:
        resolved = link.resolve(strict=True)
    except OSError:
        return None
    return resolved if resolved.is_dir() else None


def _is_complete(folder: Path) -> bool:
    py = folder / "bin" / "python"
    return folder.is_dir() and (folder / COMPLETE_MARK).is_file() and py.is_file() and os.access(py, os.X_OK)


def _read_complete_meta(folder: Path) -> dict[str, Any]:
    mark = folder / COMPLETE_MARK
    if not mark.is_file():
        return {}
    try:
        data = json.loads(mark.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _order_key(folder: Path) -> tuple[int, int, str]:
    meta = _read_complete_meta(folder)
    seq = meta.get("seq")
    seq_int = seq if isinstance(seq, int) else 0
    try:
        mtime_ns = (folder / COMPLETE_MARK).stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return (seq_int, mtime_ns, folder.name)


def _next_seq(venvs_dir: Path) -> int:
    highest = 0
    if venvs_dir.is_dir():
        for entry in venvs_dir.iterdir():
            if not entry.is_dir():
                continue
            meta = _read_complete_meta(entry)
            seq = meta.get("seq")
            if isinstance(seq, int) and seq > highest:
                highest = seq
    return highest + 1


def _pids_naming_folder(folder: Path, proc_root: Path = Path("/proc"), *, self_pid: int | None = None) -> list[int]:
    """Return sorted live PIDs whose /proc/<pid>/cmdline names `folder`."""
    if not proc_root.is_dir():
        return []
    skip_pid = os.getpid() if self_pid is None else self_pid
    needles = {str(folder.resolve()), str(folder)}
    prefixes = tuple(n.rstrip("/") + "/" for n in needles)
    found: list[int] = []
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return []
    for entry in entries:
        name = entry.name
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == skip_pid:
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if not raw:
            continue
        parts = [chunk.decode("utf-8", "surrogateescape") for chunk in raw.split(b"\x00") if chunk]
        if any(
            part in needles
            or part.startswith(prefixes)
            or any(pref in part for pref in prefixes)
            for part in parts
        ):
            found.append(pid)
    return sorted(found)


def _prune_old_venvs(
    venvs_dir: Path,
    *,
    current: Path,
    previous_hint: Path | None,
    proc_root: Path,
) -> dict[str, list[str]]:
    """Keep `current` and one previous complete folder; remove older or dead unmarked folders when unused."""
    current_res = current.resolve()
    complete_others: list[Path] = []
    incomplete_others: list[Path] = []
    for entry in sorted(venvs_dir.iterdir(), key=lambda p: p.name):
        if entry.name == LOCK_NAME or not entry.is_dir() or entry.is_symlink():
            continue
        if entry.resolve() == current_res:
            continue
        if _is_complete(entry):
            complete_others.append(entry)
        else:
            incomplete_others.append(entry)

    keep_previous: Path | None = None
    if previous_hint is not None:
        hint_res = previous_hint.resolve()
        for entry in complete_others:
            if entry.resolve() == hint_res:
                keep_previous = entry
                break
    if keep_previous is None:
        recorded_prev = _read_complete_meta(current_res).get("previous")
        if isinstance(recorded_prev, str) and recorded_prev:
            rec_res = Path(recorded_prev).resolve()
            for entry in complete_others:
                if entry.resolve() == rec_res:
                    keep_previous = entry
                    break
    if keep_previous is None and complete_others:
        keep_previous = max(complete_others, key=_order_key)

    removed: list[str] = []
    kept_in_use: list[str] = []
    removed_incomplete: list[str] = []

    for entry in complete_others:
        if keep_previous is not None and entry.resolve() == keep_previous.resolve():
            continue
        if _pids_naming_folder(entry, proc_root):
            kept_in_use.append(str(entry.resolve()))
            continue
        shutil.rmtree(entry)
        removed.append(str(entry.resolve()))

    for entry in incomplete_others:
        if _pids_naming_folder(entry, proc_root):
            kept_in_use.append(str(entry.resolve()))
            continue
        shutil.rmtree(entry)
        removed_incomplete.append(str(entry.resolve()))

    kept = [str(current_res)]
    if keep_previous is not None:
        kept.append(str(keep_previous.resolve()))
    return {
        "kept": kept,
        "kept_in_use": kept_in_use,
        "removed": removed,
        "removed_incomplete": removed_incomplete,
    }


def _clean_build_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in ("PYTHONPATH", "AGY_SCRIPTS", "PYTHONHOME"):
        env.pop(var, None)
    return env


# @beacon[
#   id=oc-venv@build,
#   slice_labels=opc-runtime-code,
#   kind=ast,
#   comment=Builds one immutable versioned ext4 companion venv under a build lock, writes its complete mark last, atomically publishes the venv symlink, and prunes older unused folders.,
# ]
def build(
    *,
    base_dir: Path | None = None,
    requirements: Path | None = None,
    python_exe: str | None = None,
    proc_root: Path = Path("/proc"),
) -> dict[str, Any]:
    """Build (or verify) the pinned versioned ext4 venv and atomically publish `<base_dir>/venv`."""
    base = (base_dir or default_base()).expanduser().resolve()
    req_path = (requirements or DEFAULT_REQUIREMENTS).expanduser().resolve()
    if not req_path.is_file():
        raise FileNotFoundError(f"requirements file not found: {req_path}")

    req_prefix, req_sha256 = requirements_hash(req_path)
    venvs_dir = base / "venvs"
    venvs_dir.mkdir(parents=True, exist_ok=True)
    link_path = base / "venv"
    target = venvs_dir / req_prefix
    lock_path = venvs_dir / LOCK_NAME

    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        prev_target = _current_link_target(link_path)
        prev_hint = prev_target if (prev_target is not None and prev_target != target.resolve()) else None

        built = False
        rebuilt_incomplete = False

        if _is_complete(target):
            link_changed = _atomic_publish_link(link_path, target)
        else:
            if target.exists() or target.is_symlink():
                # Never touch a symlink pointing elsewhere; an unmarked target is an interrupted build.
                if prev_target is not None and prev_target == target.resolve():
                    raise RuntimeError(f"refusing to delete active venv link target without complete mark: {target}")
                if target.is_symlink() or target.is_file():
                    target.unlink()
                else:
                    shutil.rmtree(target)
                rebuilt_incomplete = True

            creator = python_exe or sys.executable
            env = _clean_build_env()
            subprocess.run([creator, "-m", "venv", str(target)], check=True, env=env)
            venv_py = target / "bin" / "python"
            subprocess.run(
                [str(venv_py), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(req_path)],
                check=True,
                env=env,
            )
            seq = _next_seq(venvs_dir)
            meta = {
                "requirements_sha256": req_sha256,
                "requirements_prefix": req_prefix,
                "requirements_file": str(req_path),
                "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                "creator_python": creator,
                "seq": seq,
                "previous": str(prev_hint.resolve()) if prev_hint is not None else None,
            }
            _atomic_write_text(target / COMPLETE_MARK, json.dumps(meta, indent=2) + "\n")
            built = True
            link_changed = _atomic_publish_link(link_path, target)

        retention = _prune_old_venvs(
            venvs_dir,
            current=target,
            previous_hint=prev_hint,
            proc_root=proc_root,
        )

    changed = built or link_changed or bool(retention["removed"]) or bool(retention["removed_incomplete"])
    return {
        "status": "built" if built else ("updated" if changed else "unchanged"),
        "built": built,
        "rebuilt_incomplete": rebuilt_incomplete,
        "link_changed": link_changed,
        "changed": changed,
        "hash": req_prefix,
        "requirements_sha256": req_sha256,
        "link": str(link_path),
        "target": str(target.resolve()),
        "python": str(target.resolve() / "bin" / "python"),
        "complete": (target / COMPLETE_MARK).is_file(),
        **retention,
    }


def status(
    *,
    base_dir: Path | None = None,
    requirements: Path | None = None,
) -> dict[str, Any]:
    base = (base_dir or default_base()).expanduser().resolve()
    req_path = (requirements or DEFAULT_REQUIREMENTS).expanduser().resolve()
    req_prefix, req_sha256 = requirements_hash(req_path) if req_path.is_file() else (None, None)
    link_path = base / "venv"
    venvs_dir = base / "venvs"
    current = _current_link_target(link_path)
    folders = []
    if venvs_dir.is_dir():
        for entry in sorted(venvs_dir.iterdir(), key=lambda p: p.name):
            if entry.name == LOCK_NAME or not entry.is_dir():
                continue
            folders.append({
                "name": entry.name,
                "path": str(entry.resolve()),
                "complete": _is_complete(entry),
                "current": current is not None and entry.resolve() == current,
            })
    return {
        "base": str(base),
        "link": str(link_path),
        "link_exists": link_path.is_symlink(),
        "target": str(current) if current is not None else None,
        "python": str(current / "bin" / "python") if current is not None else None,
        "expected_hash": req_prefix,
        "requirements_sha256": req_sha256,
        "matches_requirements": bool(current is not None and req_prefix and current.name == req_prefix and _is_complete(current)),
        "folders": folders,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="oc.sh venv",
        description="Build or inspect opencode-companion's versioned ext4 runtime venv.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="Build and publish the pinned ext4 runtime venv.")
    p_build.add_argument("--base", type=Path, default=None, help="Override base dir (default ~/.local/share/opencode-companion).")
    p_build.add_argument("--requirements", type=Path, default=None, help="Override requirements-runtime.txt path.")
    p_build.add_argument("--python", default=None, help="Creator Python executable (default sys.executable).")
    p_build.add_argument("--json", action="store_true", help="Print JSON summary.")

    p_status = sub.add_parser("status", help="Show the published companion venv and retained builds.")
    p_status.add_argument("--base", type=Path, default=None, help="Override base dir.")
    p_status.add_argument("--requirements", type=Path, default=None, help="Override requirements-runtime.txt path.")
    p_status.add_argument("--json", action="store_true", help="Print JSON summary.")

    args = ap.parse_args(argv)
    if args.cmd == "build":
        info = build(base_dir=args.base, requirements=args.requirements, python_exe=args.python)
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            extra = []
            if info["rebuilt_incomplete"]:
                extra.append("rebuilt incomplete")
            if info["removed"]:
                extra.append(f"removed {len(info['removed'])} old")
            if info["kept_in_use"]:
                extra.append(f"kept {len(info['kept_in_use'])} in-use")
            tail = f" ({', '.join(extra)})" if extra else ""
            print(f"venv {info['status']}: {info['link']} -> {info['target']}{tail}")
        return 0

    info = status(base_dir=args.base, requirements=args.requirements)
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        if info["target"]:
            match = "current" if info["matches_requirements"] else f"stale (expected {info['expected_hash']})"
            print(f"venv: {info['link']} -> {info['target']} [{match}]")
        else:
            print(f"venv: missing ({info['link']}); run: oc.sh venv build")
        for f in info["folders"]:
            mark = "complete" if f["complete"] else "incomplete"
            cur = " *current*" if f["current"] else ""
            print(f"  {f['name']}  {mark}{cur}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
