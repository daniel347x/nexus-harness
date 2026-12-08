#!/usr/bin/env python3
"""P4 rev 2.8 §11c Leg S10.5: crash-safe nexus-data relocation to Linux ext4 and read-only E: publication.

All relocation state transitions obey the strict lock order:
    relocate.lock -> (E: run.lock, E: I_old) -> (Linux run.lock, Linux I_linux)
and release in reverse order (Linux locks first, then E: locks, then relocate.lock).

Atomic Git commit-fence ordering (local .git/config only):
    fence ON  : gpg.program = /bin/false FIRST, commit.gpgsign = true SECOND
    fence OFF : commit.gpgsign = false FIRST, --unset-all gpg.program SECOND
    fenced iff local commit.gpgsign == true.

Read-only E: publication (publish_view) runs strictly via `git fetch --no-tags` of the exact named commit
followed by `git merge --ff-only <sha>` taking no lock on the Linux copy, NEVER running reset --hard,
checkout/restore, or unlinking working-tree files on E:.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
from typing import Any, Callable

import oc_export_layout as L
from oc_export_git import (
    Busy,
    GIT_ENV,
    GitError,
    IDENTITY,
    REF_LOCK_TIMEOUT_MS,
    Repo,
    _flock_blocking,
    _read_retired,
    proc_start_time,
)

HERE = Path(__file__).resolve().parent
FENCE_GPG_PROGRAM = "/bin/false"
DEFAULT_HOLDER_WAIT_S = 10.0
HOLDER_POLL_S = 0.1
SERVICE_INACTIVE_WAIT_S = 60.0
VIEW_ITEM_SUBJECT = "nexus:view"
VIEW_ITEM_GENERATION = "s10.5"
VIEW_ITEM_REASON = "view_blocked"
VIEW_ITEM_KEY = [VIEW_ITEM_SUBJECT, VIEW_ITEM_GENERATION, VIEW_ITEM_REASON]
VIEW_ITEM_OWNER = "[ap:2250HK]"

ARTIFACT_STATUS_PATHSPECS = (
    ":(glob)programs/*/*/*/artifacts/**",
    ":(glob)programs/*/*/quick/*/artifacts/**",
    ":(glob)docks/*/artifacts/**",
    "reports",
)
ARTIFACT_IDENT = re.compile(r"[A-Z0-9]{6}|[0-9a-f]{8}")
SYSTEM_ROOT_PYTHON_PREFIXES = (
    "/usr/share/",
    "/usr/lib/",
    "/usr/sbin/",
    "/usr/libexec/",
    "/usr/local/lib/oc-tripwire/",
)
COMPANION_OR_GIT_RE = re.compile(
    r"(?:^|/)(?:git(?:-[a-z0-9-]+)?|oc\.sh|"
    r"oc_export(?:_[a-z0-9]+)?\.py|oc_desk\.py|oc_html\.py|oc_mem\.py|"
    r"phone_links_server\.py|gitwriter\.py)(?:\b|$)|opencode-companion|nexus-data",
    re.I,
)


class RelocateError(RuntimeError):
    """Refusal or classification error during relocation (touching neither repository on Class 4/pre-check)."""


class RelocateAborted(RelocateError):
    """Step 4 clean abort after unverified I_old/I_race holders remained (E: restored, zero Linux commits)."""

    def __init__(self, message: str, *, holders: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.holders = holders or []


# ============================================================================= systemd seam

@dataclass
class SystemdOps:
    """Systemd control seam; tests inject a fake so no test touches live host services or timers."""

    unit: str = "oc-export"
    phone_links_unit: str = "oc-phone-links.service"

    def timer_status(self) -> tuple[bool, bool]:
        active = subprocess.run(
            ["systemctl", "is-active", f"{self.unit}.timer"],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip() == "active"
        enabled = subprocess.run(
            ["systemctl", "is-enabled", f"{self.unit}.timer"],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip() == "enabled"
        return active, enabled

    def stop_timer(self) -> None:
        done = subprocess.run(
            ["sudo", "-n", "systemctl", "stop", f"{self.unit}.timer"],
            capture_output=True, text=True, timeout=60,
        )
        if done.returncode != 0:
            raise RelocateError(
                f"sudo systemctl stop {self.unit}.timer failed: {(done.stderr or done.stdout).strip()[:300]}"
            )

    def start_timer(self) -> None:
        done = subprocess.run(
            ["sudo", "-n", "systemctl", "start", f"{self.unit}.timer"],
            capture_output=True, text=True, timeout=60,
        )
        if done.returncode != 0:
            raise RelocateError(
                f"sudo systemctl start {self.unit}.timer failed: {(done.stderr or done.stdout).strip()[:300]}"
            )

    def service_active(self) -> bool:
        done = subprocess.run(
            ["systemctl", "is-active", f"{self.unit}.service"],
            capture_output=True, text=True, timeout=30,
        )
        state = (done.stdout or "").strip()
        if state in ("active", "activating", "deactivating", "reloading"):
            return True
        return done.returncode == 0

    def restart_phone_links(self) -> tuple[bool, str]:
        done = subprocess.run(
            ["systemctl", "--user", "restart", self.phone_links_unit],
            capture_output=True, text=True, timeout=60,
        )
        if done.returncode == 0:
            return True, f"restarted {self.phone_links_unit}"
        msg = (done.stderr or done.stdout or "").strip()[:300]
        return False, f"could not restart {self.phone_links_unit}: {msg}"


def _wait_service_inactive(systemd: SystemdOps, *, timeout_s: float = SERVICE_INACTIVE_WAIT_S) -> None:
    deadline = time.monotonic() + timeout_s
    while systemd.service_active():
        if time.monotonic() >= deadline:
            raise RelocateError(f"{systemd.unit}.service is still active after {timeout_s:g} s")
        time.sleep(0.25)


# ============================================================================= git & fence primitives

def _git(path: Path, *args: str, check: bool = True, timeout: int = 600) -> tuple[int, str, str]:
    env = {**os.environ, **GIT_ENV}
    done = subprocess.run(
        ["git", "-C", str(path), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=timeout,
    )
    if check and done.returncode != 0:
        raise GitError(f"git {' '.join(args[:4])}: {(done.stderr or done.stdout).strip()[:400]}")
    return done.returncode, done.stdout, done.stderr


def read_head(repo_path: Path) -> str | None:
    """Return 40-hex commit SHA iff repo_path/.git has a valid readable HEAD commit, else None."""
    if not (repo_path / ".git").is_dir():
        return None
    code, out, _ = _git(repo_path, "rev-parse", "--verify", "-q", "HEAD^{commit}", check=False)
    sha = out.strip()
    return sha if code == 0 and len(sha) >= 40 else None


def commit_time(repo_path: Path, sha: str) -> float | None:
    code, out, _ = _git(repo_path, "show", "-s", "--format=%ct", sha, check=False)
    text = out.strip()
    if code == 0 and text.isdigit():
        return float(int(text))
    return None


def is_ancestor(repo_path: Path, ancestor_sha: str, descendant_sha: str) -> bool:
    """True iff `git -C repo_path merge-base --is-ancestor ancestor_sha descendant_sha` exits 0."""
    if not ancestor_sha or not descendant_sha or not (repo_path / ".git").is_dir():
        return False
    code, _, _ = _git(repo_path, "merge-base", "--is-ancestor", ancestor_sha, descendant_sha, check=False)
    return code == 0


def is_fenced(repo_path: Path) -> bool:
    """A repository is fenced iff local .git/config has commit.gpgsign == true (P4 §11c line 623)."""
    if not (repo_path / ".git").is_dir():
        return False
    code, out, _ = _git(repo_path, "config", "--local", "--bool", "--get", "commit.gpgsign", check=False)
    return code == 0 and out.strip().lower() == "true"


def local_gpg_program(repo_path: Path) -> str | None:
    if not (repo_path / ".git").is_dir():
        return None
    code, out, _ = _git(repo_path, "config", "--local", "--get", "gpg.program", check=False)
    return out.strip() if code == 0 and out.strip() else None


def set_commit_fence(repo_path: Path, *, before_gpgsign_hook: Callable[[], None] | None = None) -> None:
    """Atomic Git commit fence ON: gpg.program=/bin/false FIRST, commit.gpgsign=true SECOND."""
    _git(repo_path, "config", "--local", "gpg.program", FENCE_GPG_PROGRAM)
    if before_gpgsign_hook is not None:
        before_gpgsign_hook()
    _git(repo_path, "config", "--local", "commit.gpgsign", "true")


def clear_commit_fence(repo_path: Path) -> None:
    """Atomic Git commit fence OFF: commit.gpgsign=false FIRST, --unset-all gpg.program SECOND."""
    _git(repo_path, "config", "--local", "commit.gpgsign", "false")
    _git(repo_path, "config", "--local", "--unset-all", "gpg.program", check=False)


def unset_stray_gpg_program(repo_path: Path) -> None:
    """Remove stray local gpg.program when repository is not fenced (e.g. crash between fence writes)."""
    if not is_fenced(repo_path) and local_gpg_program(repo_path) is not None:
        _git(repo_path, "config", "--local", "--unset-all", "gpg.program", check=False)


def _is_regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _configure_clone_origin(e_path: Path, l_path: Path) -> None:
    code, _, _ = _git(e_path, "remote", "get-url", "origin", check=False)
    if code == 0:
        _git(e_path, "remote", "set-url", "origin", str(l_path))
    else:
        _git(e_path, "remote", "add", "origin", str(l_path))


def _origin_matches(view_path: Path, linux_path: Path) -> bool:
    if not (view_path / ".git").is_dir():
        return False
    code, out, _ = _git(view_path, "config", "--local", "--get", "remote.origin.url", check=False)
    if code != 0 or not out.strip():
        return False
    try:
        return Path(out.strip()).expanduser().resolve() == linux_path.expanduser().resolve()
    except OSError:
        return False


# ============================================================================= scoped dirty / artifact / intent checks

def find_git_intents(e_path: Path, memory_state_dir: Path | None = None) -> list[Path]:
    """Return any standing pre-S10 git-intent.json path(s)."""
    found: list[Path] = []
    candidates: list[Path] = []
    if memory_state_dir is not None:
        candidates.append(Path(memory_state_dir) / "git-intent.json")
    candidates.append(e_path / ".git" / "nexus-export" / "git-intent.json")
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in seen:
            continue
        seen.add(resolved)
        if path.exists():
            found.append(path)
    return found


def _parse_porcelain_z(raw: str) -> list[str]:
    paths: list[str] = []
    tokens = raw.split("\0")
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:
            continue
        xy = entry[:2]
        path = entry[3:]
        if path:
            paths.append(path)
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            i += 1  # skip original path following NUL
    return paths


def scan_dirty_artifacts(repo_path: Path, *, check_empty_unlanded: bool = False) -> list[str]:
    """Scoped check over artifact folders and reports/ (never walking full program markdown trees).

    When check_empty_unlanded=True (relocate pre-move gate), also detects any existing report/artifact
    folder matching oc_export_layout.artifact_globs('*') with no committed files in HEAD (e.g. a
    pre-move `oc.sh html open` folder whose writer has not yet written or landed index.html).
    """
    if not (repo_path / ".git").is_dir():
        return []
    code, out, _ = _git(
        repo_path,
        "status", "--porcelain=v1", "-z", "--untracked-files=all", "--",
        *ARTIFACT_STATUS_PATHSPECS,
        check=False,
    )
    dirty = set(_parse_porcelain_z(out)) if code == 0 and out else set()
    if check_empty_unlanded:
        for pattern in L.artifact_globs("*"):
            for candidate in repo_path.glob(pattern):
                if not candidate.is_dir() or not ARTIFACT_IDENT.fullmatch(candidate.name):
                    continue
                rel = candidate.relative_to(repo_path).as_posix()
                ls_code, ls_out, _ = _git(repo_path, "ls-tree", "-r", "--name-only", "HEAD", "--", rel, check=False)
                if ls_code != 0 or not ls_out.strip():
                    # Folder has no committed files at HEAD -> unlanded pre-move report/artifact folder.
                    if not any(p == rel or p.startswith(rel + "/") for p in dirty):
                        dirty.add(rel + "/")
    return sorted(dirty)


def _parse_merge_blocked_files(stderr: str) -> list[str]:
    """Extract exact blocking file paths from `git merge --ff-only` stderr."""
    files: list[str] = []
    collecting = False
    for line in (stderr or "").splitlines():
        if "would be overwritten by merge:" in line or "would be overwritten by checkout:" in line:
            collecting = True
            continue
        if collecting:
            if line.startswith("\t") or line.startswith("    "):
                path = line.strip()
                if path:
                    files.append(path)
            else:
                collecting = False
    return list(dict.fromkeys(files))


# ============================================================================= standing intake (nexus:view)

def _default_standing_intake(verb: str, payload: list) -> bool:
    """Invoke `oc.sh standing item raise|clear --json -`, failing soft if intake is unavailable."""
    from published_source import stable_entry
    try:
        done = subprocess.run(
            ["/bin/bash", str(stable_entry("scripts/oc.sh", origin=__file__)), "standing", "item", verb, "--json", "-"],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, text=True, timeout=60,
        )
        if done.returncode != 0:
            err = (done.stderr or done.stdout or "").strip()[:300]
            print(f"oc_export_relocate: standing item {verb} failed: {err}", file=sys.stderr)
            return False
        return True
    except (OSError, subprocess.SubprocessError) as error:
        print(f"oc_export_relocate: standing item {verb} unavailable: {error}", file=sys.stderr)
        return False


def _view_state_path(linux_repo: Repo, override: Path | None = None) -> Path:
    if override is not None:
        return Path(override)
    return linux_repo.state_dir() / "view-state.json"


def _read_view_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_view_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    side = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    side.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(side, path)


def sync_view_item(
    linux_repo: Repo,
    *,
    view_path: Path,
    blocked: dict[str, Any] | None,
    now: float,
    intake: Callable[[str, list], bool] | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Raise one `nexus:view` standing item on first blocked publication; clear when publication resumes."""
    vpath = _view_state_path(linux_repo, state_path)
    state = _read_view_state(vpath)
    raised = bool(state.get("raised"))
    call_intake = intake or _default_standing_intake
    if blocked is not None:
        if not raised:
            detail = {
                "owner": VIEW_ITEM_OWNER,
                "view_repository": str(view_path),
                "reason": blocked.get("reason"),
                "files": list(blocked.get("files") or []),
                "paused": bool(blocked.get("paused", False)),
                "error": blocked.get("error"),
            }
            if blocked.get("blocking_pids"):
                detail["blocking_pids"] = list(blocked["blocking_pids"])
            item = {
                "key": list(VIEW_ITEM_KEY),
                "reason": VIEW_ITEM_REASON,
                "raised_at": float(now),
                "detail": detail,
                "disposed": None,
            }
            if call_intake("raise", [item]):
                state = {
                    "raised": True,
                    "key": list(VIEW_ITEM_KEY),
                    "raised_at": float(now),
                    "reason": blocked.get("reason"),
                    "files": list(blocked.get("files") or []),
                }
                _write_view_state(vpath, state)
    elif raised:
        if call_intake("clear", [list(VIEW_ITEM_KEY)]):
            state = {"raised": False, "cleared_at": float(now)}
            _write_view_state(vpath, state)
    return state


# ============================================================================= E: read-only publication (publish_view)

def _compute_view_behind_s(linux_path: Path, view_path: Path, linux_head: str | None, view_head: str | None,
                           now: float) -> float | None:
    if not linux_head or not view_head:
        return None
    if linux_head == view_head:
        return 0.0
    if is_ancestor(linux_path, view_head, linux_head):
        code, out, _ = _git(linux_path, "log", "--reverse", "--format=%ct", f"{view_head}..{linux_head}", check=False)
        if code == 0 and out.strip():
            first = out.strip().splitlines()[0].strip()
            if first.isdigit():
                return round(max(0.0, now - float(int(first))), 3)
    ct = commit_time(linux_path, linux_head)
    return round(max(0.0, now - ct), 3) if ct is not None else None


# @beacon[
#   id=oc-export-relocate@publish_view,
#   slice_labels=opc-export,opc-stores,
#   kind=ast,
#   comment=Fast-forwards the read-only E: clone from the Linux authoritative repo via exact-commit git fetch + git merge --ff-only taking no lock on Linux; never resets, unlinks or restores E: files; stops on dirty/untracked E: artifacts or merge collisions, records view_head/view_behind_s/view_blocked/late_e_artifacts and raises/clears one nexus:view standing item.,
# ]
def publish_view(
    linux_repo: Repo,
    view_path: Path | None,
    *,
    paused: bool = False,
    paused_reason: str | None = None,
    blocking_pids: list[int] | None = None,
    now: float | None = None,
    intake: Callable[[str, list], bool] | None = None,
    state_path: Path | None = None,
) -> dict[str, Any] | None:
    """Publish Linux authoritative commits to the read-only E: clone without locking Linux or modifying dirty E: files.

    Returns None when E: is not configured as a separate view repository.
    """
    if view_path is None:
        return None
    view_path = Path(view_path).expanduser()
    linux_path = linux_repo.path.expanduser()
    try:
        if view_path.resolve() == linux_path.resolve():
            return None
    except OSError:
        pass

    now_ts = time.time() if now is None else float(now)
    linux_head = read_head(linux_path)

    # Publication runs only once E: is configured as a clone of Linux.
    if not _origin_matches(view_path, linux_path):
        view_head = read_head(view_path)
        blocked = {
            "reason": "view_not_clone",
            "files": [],
            "paused": bool(paused),
            "error": f"{view_path} is not configured as a clone with origin={linux_path}",
        }
        sync_view_item(linux_repo, view_path=view_path, blocked=blocked, now=now_ts, intake=intake,
                       state_path=state_path)
        return {
            "view_head": view_head,
            "view_behind_s": _compute_view_behind_s(linux_path, view_path, linux_head, view_head, now_ts),
            "view_blocked": blocked,
            "late_e_artifacts": [],
            "view_paused": bool(paused),
            "view_repository": str(view_path),
        }

    late_artifacts = scan_dirty_artifacts(view_path, check_empty_unlanded=False)

    if paused:
        view_head = read_head(view_path)
        blocked: dict[str, Any] = {
            "reason": "paused",
            "files": late_artifacts,
            "paused": True,
            "error": paused_reason or "E: view publication is paused (--pause-view); unpause once pre-move writers finish",
        }
        if blocking_pids:
            blocked["blocking_pids"] = list(blocking_pids)
        sync_view_item(linux_repo, view_path=view_path, blocked=blocked, now=now_ts, intake=intake,
                       state_path=state_path)
        return {
            "view_head": view_head,
            "view_behind_s": _compute_view_behind_s(linux_path, view_path, linux_head, view_head, now_ts),
            "view_blocked": blocked,
            "late_e_artifacts": late_artifacts,
            "view_paused": True,
            "view_repository": str(view_path),
        }

    # Scoped artifact check FIRST: a late write to an E: artifact file is never overwritten, unlinked or restored.
    if late_artifacts:
        view_head = read_head(view_path)
        blocked = {
            "reason": "late_e_artifacts",
            "files": late_artifacts,
            "paused": False,
            "error": f"dirty or untracked artifact file(s) on read-only E: view: {', '.join(late_artifacts)}",
        }
        sync_view_item(linux_repo, view_path=view_path, blocked=blocked, now=now_ts, intake=intake,
                       state_path=state_path)
        return {
            "view_head": view_head,
            "view_behind_s": _compute_view_behind_s(linux_path, view_path, linux_head, view_head, now_ts),
            "view_blocked": blocked,
            "late_e_artifacts": late_artifacts,
            "view_paused": False,
            "view_repository": str(view_path),
        }

    view_head = read_head(view_path)
    if linux_head and view_head != linux_head:
        f_code, f_out, f_err = _git(view_path, "fetch", "--no-tags", "origin", linux_head, check=False)
        if f_code != 0:
            view_head = read_head(view_path)
            blocked = {
                "reason": "fetch_failed",
                "files": [],
                "paused": False,
                "error": (f_err or f_out).strip()[:400],
            }
            sync_view_item(linux_repo, view_path=view_path, blocked=blocked, now=now_ts, intake=intake,
                           state_path=state_path)
            return {
                "view_head": view_head,
                "view_behind_s": _compute_view_behind_s(linux_path, view_path, linux_head, view_head, now_ts),
                "view_blocked": blocked,
                "late_e_artifacts": [],
                "view_paused": False,
                "view_repository": str(view_path),
            }
        m_code, m_out, m_err = _git(view_path, "merge", "--ff-only", linux_head, check=False)
        if m_code != 0:
            blocking_files = _parse_merge_blocked_files(m_err or m_out)
            view_head = read_head(view_path)
            blocked = {
                "reason": "merge_blocked",
                "files": blocking_files,
                "paused": False,
                "error": (m_err or m_out).strip()[:400],
            }
            sync_view_item(linux_repo, view_path=view_path, blocked=blocked, now=now_ts, intake=intake,
                           state_path=state_path)
            return {
                "view_head": view_head,
                "view_behind_s": _compute_view_behind_s(linux_path, view_path, linux_head, view_head, now_ts),
                "view_blocked": blocked,
                "late_e_artifacts": [],
                "view_paused": False,
                "view_repository": str(view_path),
            }

    # Always read view_head back from E: itself.
    view_head = read_head(view_path)
    sync_view_item(linux_repo, view_path=view_path, blocked=None, now=now_ts, intake=intake, state_path=state_path)
    return {
        "view_head": view_head,
        "view_behind_s": _compute_view_behind_s(linux_path, view_path, linux_head, view_head, now_ts),
        "view_blocked": None,
        "late_e_artifacts": [],
        "view_paused": False,
        "view_repository": str(view_path),
    }


# ============================================================================= locking & /proc holder scan

def relocate_lock_path() -> Path:
    """~/.local/state/opencode-companion/export/relocate.lock, or isolated beside OC_EXPORT_SETTINGS."""
    if os.environ.get("OC_EXPORT_RELOCATE_LOCK"):
        return Path(os.environ["OC_EXPORT_RELOCATE_LOCK"])
    if os.environ.get("OC_EXPORT_STATUS"):
        return Path(os.environ["OC_EXPORT_STATUS"]).parent / "relocate.lock"
    if os.environ.get("OC_EXPORT_SETTINGS"):
        return Path(os.environ["OC_EXPORT_SETTINGS"]).parent / "relocate.lock"
    return Path.home() / ".local/state/opencode-companion/export/relocate.lock"


@contextlib.contextmanager
def acquire_relocate_lock(path: Path | None = None):
    """Exclusive non-blocking flock on export/relocate.lock; fails immediately with Busy if held."""
    lock_file = Path(path) if path is not None else relocate_lock_path()
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_file, "a")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy(f"another relocation holds {lock_file}") from None
        yield handle
    finally:
        with contextlib.suppress(OSError):
            handle.close()


def _open_flock(path: Path, *, blocking: bool = True, timeout: float | None = 60.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a")
    try:
        if blocking:
            _flock_blocking(handle, timeout, label=str(path))
        else:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Busy(f"lock held: {path}") from None
    except BaseException as exc:
        if not getattr(exc, "_handle_abandoned", False):
            with contextlib.suppress(OSError):
                handle.close()
        raise
    return handle


def _inode_of(handle) -> tuple[int, int]:
    st = os.fstat(handle.fileno())
    return (st.st_dev, st.st_ino)


def _close_quiet(handles: list) -> None:
    for fh in handles:
        if fh is not None:
            with contextlib.suppress(OSError):
                fh.close()
    handles.clear()


def _read_verified_waiters(waiting_dirs: list[Path]) -> set[tuple[int, str]]:
    """Return {(pid, start_time)} entries from S10.2+ .git/nexus-export.retired/waiting/ (and race dirs)."""
    verified: set[tuple[int, str]] = set()
    for wdir in waiting_dirs:
        try:
            entries = list(wdir.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            pid_s, sep, start_s = entry.name.partition("-")
            if sep and pid_s.isdigit() and start_s:
                verified.add((int(pid_s), start_s))
    return verified


def _proc_state_in(proc_root: Path, pid: int) -> str | None:
    """Return single-character Linux process state from /proc/<pid>/stat ('R','S','Z','X',...), or None."""
    if pid <= 0:
        return None
    try:
        raw = (proc_root / str(pid) / "stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    rparen = raw.rfind(")")
    if rparen < 0:
        return None
    fields = raw[rparen + 2:].split()
    return fields[0] if fields else None


def _is_known_root_system_python(argv: list[str], combined: str) -> bool:
    """True iff argv is a root OS/tripwire Python daemon under a system prefix with no companion/git/nexus-data ref."""
    if not argv or COMPANION_OR_GIT_RE.search(combined):
        return False
    exe = os.path.basename(argv[0])
    if not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", exe, re.I):
        return False
    # Find the first script path argument (skipping interpreter flags like -I, -u, -O, -B, -E, -s, -S, -W ...).
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok in ("-W", "-X", "-m", "-c"):
            return False  # -c/-m inline code is never exempted
        if tok.startswith("-"):
            i += 1
            continue
        return tok.startswith(SYSTEM_ROOT_PYTHON_PREFIXES)
    return False


def _proc_identity(proc_root: Path, pid: int, *, my_uid: int | None = None) -> tuple[bool, str]:
    """Return (is_sensitive_or_unreadable, description) for a process whose /proc/<pid>/fd raised PermissionError."""
    # Dead/zombie processes ('Z', 'X', 'x') have already closed every fd in exit_files(); /proc/<pid>/fd returns EACCES.
    state = _proc_state_in(proc_root, pid)
    if state in ("Z", "X", "x"):
        return False, ""
    argv: list[str] = []
    comm_text = ""
    unreadable_count = 0
    gone_count = 0
    for name in ("cmdline", "comm"):
        p = proc_root / str(pid) / name
        try:
            raw = p.read_bytes()
            if name == "cmdline":
                argv = [tok.decode("utf-8", errors="replace") for tok in raw.split(b"\x00") if tok]
            else:
                comm_text = raw.decode("utf-8", errors="replace").strip()
        except (FileNotFoundError, ProcessLookupError):
            gone_count += 1
        except (PermissionError, OSError):
            unreadable_count += 1
    if gone_count == 2:
        return False, ""
    if unreadable_count == 2:
        return True, f"pid {pid} (unreadable /proc/{pid}/fd and identity)"
    cmdline_text = " ".join(argv).strip()
    combined = f"{comm_text} {cmdline_text}".strip()
    if not combined:
        return False, ""
    is_python = bool(re.search(r"(?:^|/)python(?:\d+(?:\.\d+)*)?(?:\b|$)", combined, re.I))
    is_comp_or_git = bool(COMPANION_OR_GIT_RE.search(combined))
    if not (is_python or is_comp_or_git):
        return False, ""
    uid_self = os.geteuid() if my_uid is None else my_uid
    pid_uid: int | None = None
    with contextlib.suppress(OSError):
        pid_uid = os.stat(proc_root / str(pid)).st_uid
    if pid_uid == 0 and uid_self != 0 and _is_known_root_system_python(argv, combined):
        return False, ""
    return True, f"pid {pid} ({combined[:120]}: unreadable /proc/{pid}/fd)"


def _proc_start_time_in(proc_root: Path, pid: int) -> str | None:
    if proc_root == Path("/proc"):
        return proc_start_time(pid)
    if pid <= 0:
        return None
    try:
        raw = (proc_root / str(pid) / "stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    rparen = raw.rfind(")")
    if rparen < 0:
        return None
    fields = raw[rparen + 2:].split()
    return fields[19] if len(fields) > 19 else None


def scan_unverified_holders(
    target_inodes: set[tuple[int, int]],
    waiting_dirs: list[Path],
    *,
    proc_root: Path = Path("/proc"),
    self_pid: int | None = None,
) -> list[dict[str, Any]]:
    """Scan /proc/[0-9]*/fd/* for any other PID holding an fd to target_inodes without a verified waiting/ mark.

    Fails closed if any companion, Python, or Git process has an unreadable /proc/<pid>/fd.
    """
    if not target_inodes:
        return []
    my_pid = os.getpid() if self_pid is None else self_pid
    verified = _read_verified_waiters(waiting_dirs)
    holders: list[dict[str, Any]] = []
    seen_pids: set[int] = set()

    try:
        proc_entries = os.listdir(proc_root)
    except OSError as error:
        return [{"pid": -1, "reason": f"cannot list {proc_root}: {error}"}]

    for name in proc_entries:
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == my_pid:
            continue
        fd_dir = proc_root / name / "fd"
        try:
            fd_names = os.listdir(fd_dir)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            sensitive, desc = _proc_identity(proc_root, pid)
            if sensitive and pid not in seen_pids:
                seen_pids.add(pid)
                holders.append({"pid": pid, "reason": desc})
            continue
        except OSError:
            continue

        for fd_name in fd_names:
            fd_path = fd_dir / fd_name
            try:
                st = os.stat(fd_path)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except PermissionError:
                sensitive, desc = _proc_identity(proc_root, pid)
                if sensitive and pid not in seen_pids:
                    seen_pids.add(pid)
                    holders.append({"pid": pid, "reason": desc})
                break
            except OSError:
                continue
            if (st.st_dev, st.st_ino) in target_inodes:
                start_t = _proc_start_time_in(proc_root, pid)
                if start_t is not None and (pid, start_t) in verified:
                    break
                if pid not in seen_pids:
                    seen_pids.add(pid)
                    _, desc = _proc_identity(proc_root, pid)
                    holders.append({
                        "pid": pid,
                        "fd": fd_name,
                        "reason": desc or f"pid {pid} holds open fd {fd_name} to retired writer.lock without S10.2 waiting/ mark",
                    })
                break
    return holders


def wait_for_no_unverified_holders(
    target_inodes: set[tuple[int, int]],
    waiting_dirs: list[Path],
    *,
    wait_s: float = DEFAULT_HOLDER_WAIT_S,
    poll_s: float = HOLDER_POLL_S,
    proc_root: Path = Path("/proc"),
) -> list[dict[str, Any]]:
    """Poll /proc up to wait_s seconds while holding locks; returns remaining unverified holders (empty = clear)."""
    deadline = time.monotonic() + max(0.0, float(wait_s))
    while True:
        holders = scan_unverified_holders(target_inodes, waiting_dirs, proc_root=proc_root)
        if not holders:
            return []
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return holders
        time.sleep(min(poll_s, remaining))


# ============================================================================= retire / restore helpers

def _write_retired_file_atomic(repo_path: Path, target_repo: Path) -> Path:
    tmp = repo_path / ".git" / f".nexus-export.retired-file.{os.getpid()}.tmp"
    data = (str(target_repo) + "\n").encode("utf-8")
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o644)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    return tmp


def _rename_dir_retry_eacces(src: Path, dst: Path, *, wait_s: float = 2.0, poll_s: float = 0.05) -> None:
    """os.rename(src, dst) with bounded retry on transient drvfs EACCES (e.g. brief waiting/ write)."""
    deadline = time.monotonic() + max(0.0, float(wait_s))
    while True:
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if dst.exists():
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(poll_s, remaining))


def _retire_nexus_export(
    repo_path: Path,
    target_repo: Path,
    *,
    race_prefix: str = "nexus-export.race",
    before_rename_hook: Callable[[], None] | None = None,
    before_replace_hook: Callable[[int], None] | None = None,
    rename_wait_s: float = 2.0,
) -> tuple[Path, list, set[tuple[int, int]], list[Path]]:
    """Rename <repo>/.git/nexus-export/ -> .retired/ and atomically write RETIRED regular file -> target_repo.

    Drvfs-safe: never holds an open fd inside a directory being renamed. Handles IsADirectoryError races without
    EVER clearing the repository's commit fence: moves the race dir aside FIRST, then locks any racing
    writer.lock (capturing its inode I_race for step 4's /proc scan), and retries os.replace.
    """
    nx = repo_path / ".git" / "nexus-export"
    retired_dir = repo_path / ".git" / "nexus-export.retired"
    race_handles: list = []
    race_inodes: set[tuple[int, int]] = set()
    waiting_dirs: list[Path] = []

    if before_rename_hook is not None:
        before_rename_hook()

    if nx.is_dir() and not _is_regular_file(nx):
        if retired_dir.exists():
            archived_prev = repo_path / ".git" / f"nexus-export.retired.prev.{os.getpid()}.{int(time.time())}"
            _rename_dir_retry_eacces(retired_dir, archived_prev, wait_s=rename_wait_s)
            waiting_dirs.append(archived_prev / "waiting")
        _rename_dir_retry_eacces(nx, retired_dir, wait_s=rename_wait_s)
    if retired_dir.is_dir():
        waiting_dirs.append(retired_dir / "waiting")

    for attempt in range(64):
        tmp = _write_retired_file_atomic(repo_path, target_repo)
        if before_replace_hook is not None:
            before_replace_hook(attempt)
        try:
            os.replace(tmp, nx)
            return retired_dir, race_handles, race_inodes, waiting_dirs
        except OSError as error:
            with contextlib.suppress(OSError):
                tmp.unlink()
            if error.errno not in (errno.EISDIR, errno.EEXIST, errno.ENOTEMPTY, errno.EACCES) and not nx.is_dir():
                raise
            if not nx.is_dir():
                raise
            # Racing process recreated .git/nexus-export/ in the rename gap. Never clear commit fence!
            # Move the race dir aside FIRST (zero open fds inside nx for drvfs safety), then lock any writer.lock.
            race_dir = repo_path / ".git" / f"{race_prefix}.{os.getpid()}.{attempt}"
            _rename_dir_retry_eacces(nx, race_dir, wait_s=min(rename_wait_s, 1.0))
            waiting_dirs.append(race_dir / "waiting")
            race_wlock = race_dir / "writer.lock"
            if race_wlock.exists():
                fh = open(race_wlock, "a")
                with contextlib.suppress(BlockingIOError, OSError):
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                race_handles.append(fh)
                race_inodes.add(_inode_of(fh))
    raise RelocateError(f"exceeded race retries writing RETIRED at {nx}")


def _restore_e_directory(
    e_path: Path,
    *,
    holder_wait_s: float = DEFAULT_HOLDER_WAIT_S,
    proc_root: Path = Path("/proc"),
    before_rename_hook: Callable[[int], None] | None = None,
) -> tuple[list, list[dict[str, Any]]]:
    """Step 4b directory restoration on E: while E:'s commit fence is STILL ON.

    Unlinks E: RETIRED regular file and renames .retired/ back to .git/nexus-export/.
    Drvfs-safe: moves any racing .git/nexus-export/ aside FIRST before opening its writer.lock, retries
    rename, and verifies via /proc that no unverified holder remains on the race inode.
    Returns (race_handles_to_close_at_4c, remaining_race_holders).
    """
    nx = e_path / ".git" / "nexus-export"
    retired_dir = e_path / ".git" / "nexus-export.retired"
    race_handles: list = []
    race_inodes: set[tuple[int, int]] = set()
    race_waiting_dirs: list[Path] = []

    if _is_regular_file(nx):
        nx.unlink()

    if retired_dir.is_dir():
        for attempt in range(64):
            if before_rename_hook is not None:
                before_rename_hook(attempt)
            try:
                _rename_dir_retry_eacces(retired_dir, nx, wait_s=min(holder_wait_s, 2.0))
                break
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY, errno.EISDIR, errno.EACCES) and not nx.is_dir():
                    raise
                if not nx.is_dir():
                    raise
                race_dir = e_path / ".git" / f"nexus-export.restore-race.{os.getpid()}.{attempt}"
                _rename_dir_retry_eacces(nx, race_dir, wait_s=min(holder_wait_s, 1.0))
                race_waiting_dirs.append(race_dir / "waiting")
                race_wlock = race_dir / "writer.lock"
                if race_wlock.exists():
                    fh = open(race_wlock, "a")
                    with contextlib.suppress(BlockingIOError, OSError):
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    race_handles.append(fh)
                    race_inodes.add(_inode_of(fh))
        else:
            raise RelocateError(f"exceeded race retries restoring {nx}")
    else:
        nx.mkdir(parents=True, exist_ok=True)

    remaining: list[dict[str, Any]] = []
    if race_inodes:
        remaining = wait_for_no_unverified_holders(
            race_inodes, race_waiting_dirs, wait_s=holder_wait_s, proc_root=proc_root,
        )
    return race_handles, remaining


# ============================================================================= durable classification (Classes 1-4)

@dataclass
class RelocateState:
    e_path: Path
    l_path: Path
    cfg_target: str                   # "E:", "Linux", or "other"
    e_retired: bool
    l_retired: bool
    e_retired_dir: bool
    l_retired_dir: bool
    e_fenced: bool
    l_fenced: bool
    l_abort: bool
    l_exists: bool
    l_git_exists: bool
    head_e: str | None
    head_linux: str | None
    e_is_ancestor_of_l: bool | None
    l_is_ancestor_of_e: bool | None
    relocate_class: int               # 1, 2, 3, or 4
    reason: str
    temp_folders: list[Path] = field(default_factory=list)

    def flags_summary(self) -> dict[str, Any]:
        return {
            "class": self.relocate_class,
            "reason": self.reason,
            "e_path": str(self.e_path),
            "l_path": str(self.l_path),
            "cfg_target": self.cfg_target,
            "head_e": self.head_e,
            "head_linux": self.head_linux,
            "e_is_ancestor_of_l": self.e_is_ancestor_of_l,
            "l_is_ancestor_of_e": self.l_is_ancestor_of_e,
            "e_retired": self.e_retired,
            "l_retired": self.l_retired,
            "e_retired_dir": self.e_retired_dir,
            "l_retired_dir": self.l_retired_dir,
            "e_fenced": self.e_fenced,
            "l_fenced": self.l_fenced,
            "l_abort": self.l_abort,
            "l_exists": self.l_exists,
            "l_git_exists": self.l_git_exists,
        }


def find_crash_temp_folders(l_path: Path) -> list[Path]:
    """List leftover ~/nexus-data.staging.* and ~/nexus-data.stale.* crash temp folders."""
    parent = l_path.parent
    if not parent.is_dir():
        return []
    prefixes = (f"{l_path.name}.staging.", f"{l_path.name}.stale.")
    return sorted(p for p in parent.iterdir() if any(p.name.startswith(pref) for pref in prefixes))


def classify_state(e_path: Path, l_path: Path, configured_repo: Path) -> RelocateState:
    """Classify durable on-disk relocation state into mutually exclusive Classes 1-4 + universal guard."""
    e_res = e_path.expanduser().resolve()
    l_res = l_path.expanduser().resolve()
    cfg_res = configured_repo.expanduser().resolve()

    if cfg_res == l_res:
        cfg_target = "Linux"
    elif cfg_res == e_res:
        cfg_target = "E:"
    else:
        cfg_target = "other"

    l_exists = l_path.exists()
    l_git_exists = (l_path / ".git").is_dir()
    e_retired = _is_regular_file(e_path / ".git" / "nexus-export")
    l_retired = _is_regular_file(l_path / ".git" / "nexus-export") if l_git_exists else False
    e_retired_dir = (e_path / ".git" / "nexus-export.retired").is_dir()
    l_retired_dir = (l_path / ".git" / "nexus-export.retired").is_dir() if l_git_exists else False
    e_fenced = is_fenced(e_path)
    l_fenced = is_fenced(l_path) if l_git_exists else False
    l_abort = bool(l_fenced or l_retired or l_retired_dir)

    head_e = read_head(e_path)
    head_linux = read_head(l_path) if l_git_exists else None
    e_anc_l: bool | None = None
    l_anc_e: bool | None = None
    if head_e and head_linux:
        e_anc_l = is_ancestor(l_path, head_e, head_linux)
        l_anc_e = is_ancestor(e_path, head_linux, head_e)

    temp_folders = find_crash_temp_folders(l_path)

    def make(cls: int, reason: str) -> RelocateState:
        return RelocateState(
            e_path=e_path, l_path=l_path, cfg_target=cfg_target,
            e_retired=e_retired, l_retired=l_retired,
            e_retired_dir=e_retired_dir, l_retired_dir=l_retired_dir,
            e_fenced=e_fenced, l_fenced=l_fenced, l_abort=l_abort,
            l_exists=l_exists, l_git_exists=l_git_exists,
            head_e=head_e, head_linux=head_linux,
            e_is_ancestor_of_l=e_anc_l, l_is_ancestor_of_e=l_anc_e,
            relocate_class=cls, reason=reason, temp_folders=temp_folders,
        )

    if cfg_target == "other":
        return make(4, f"export.json repository ({configured_repo}) matches neither E: ({e_path}) nor Linux ({l_path})")
    if head_e is None:
        return make(4, f"source repository {e_path} has no valid readable HEAD")
    if l_exists and not l_git_exists:
        return make(4, f"destination {l_path} exists without a .git directory")
    if l_git_exists and head_linux is None:
        return make(4, f"destination {l_path}/.git exists with no readable valid HEAD")

    # Mutually exclusive flag partition (P4 §11c lines 632-636).
    is_c1 = (e_retired or cfg_target == "Linux") and not l_abort
    is_c2 = (cfg_target == "E:") and l_abort and (e_retired or e_retired_dir or e_fenced)
    is_c3 = (cfg_target == "E:") and (not e_retired) and ((not l_abort) or ((not e_fenced) and (not e_retired_dir)))

    # Universal commit-preservation guard (line 632).
    if l_git_exists:
        if not e_anc_l and not l_anc_e:
            return make(4, f"HEAD_E ({head_e[:12]}) and HEAD_linux ({head_linux[:12]}) have diverged")
        if e_anc_l and not l_anc_e and not is_c1:
            return make(4, f"HEAD_linux ({head_linux[:12]}) is strictly ahead of HEAD_E ({head_e[:12]}) outside Class 1")

    if is_c1:
        if not l_git_exists:
            return make(4, f"Class 1 forward-committed flags set but {l_path}/.git is missing")
        if not e_anc_l:
            return make(4, f"Class 1 ancestry check failed: HEAD_E ({head_e[:12]}) is not ancestor of HEAD_linux ({head_linux[:12]})")
        return make(1, "forward-committed (complete step 5 idempotently; ~/nexus-data is authoritative)")
    if is_c2:
        if not l_git_exists:
            return make(4, f"Class 2 interrupted-abort flags set but {l_path}/.git is missing")
        if not l_anc_e:
            return make(4, f"Class 2 ancestry check failed: HEAD_linux ({head_linux[:12]}) is not ancestor of HEAD_E ({head_e[:12]})")
        return make(2, "interrupted abort (complete 4a -> 4b -> 4c and restore E:)")
    if is_c3:
        if l_git_exists and not l_anc_e:
            return make(4, f"Class 3 ancestry check failed: HEAD_linux ({head_linux[:12]}) is not ancestor of HEAD_E ({head_e[:12]})")
        return make(3, "pre-forward or completed abort (clean forward move from step 1)")
    return make(4, "inconsistent durable flags (e.g. cfg_target == Linux with l_abort)")


# ============================================================================= clone & state carry

def _clone_to_staging(e_path: Path, staging: Path, expected_head: str) -> None:
    if staging.exists():
        shutil.rmtree(staging)
    staging.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, **GIT_ENV}
    done = subprocess.run(
        ["git", "clone", "--no-hardlinks", "--quiet", str(e_path), str(staging)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=1800,
    )
    if done.returncode != 0:
        raise RelocateError(f"git clone {e_path} -> {staging} failed: {(done.stderr or done.stdout).strip()[:400]}")

    # Linux is authoritative (no origin remote); configure exact Repo settings and clean commit.gpgsign=false.
    _git(staging, "remote", "remove", "origin", check=False)
    for key, value in (
        ("core.autocrlf", "false"),
        ("core.safecrlf", "false"),
        ("core.quotepath", "false"),
        ("user.name", IDENTITY[0]),
        ("user.email", IDENTITY[1]),
        ("gc.auto", "0"),
        ("commit.gpgsign", "false"),
        ("core.untrackedCache", "false"),
        ("core.filesRefLockTimeout", REF_LOCK_TIMEOUT_MS),
        ("core.packedRefsTimeout", REF_LOCK_TIMEOUT_MS),
    ):
        _git(staging, "config", "--local", key, value)
    _git(staging, "config", "--local", "--unset-all", "gpg.program", check=False)

    cloned_head = read_head(staging)
    if cloned_head != expected_head:
        raise RelocateError(f"staging clone HEAD {cloned_head} != E: HEAD {expected_head}")
    if is_fenced(staging):
        raise RelocateError(f"staging clone {staging} unexpectedly fenced")
    code, status_out, _ = _git(staging, "status", "--porcelain", check=False)
    if code != 0 or status_out.strip():
        raise RelocateError(f"staging clone {staging} working tree is not clean: {status_out.strip()[:200]}")

    # Carry .git/nexus-export/state.json (and S10.6 metric logs) into staging.
    dst_state = staging / ".git" / "nexus-export"
    dst_state.mkdir(parents=True, exist_ok=True)
    src_state = e_path / ".git" / "nexus-export"
    for fname in ("state.json", "apply-times.jsonl", "foreground-waits.jsonl"):
        src_file = src_state / fname
        if src_file.is_file():
            shutil.copy2(src_file, dst_state / fname)


# ============================================================================= main relocation engine

# @beacon[
#   id=oc-export-relocate@relocate,
#   slice_labels=opc-export,opc-stores,
#   kind=ast,
#   comment=Crash-safe, drvfs-safe S10.5 relocation of nexus-data from E: to Linux ext4 under exclusive export/relocate.lock: locks dedicated .git/nexus-export-locks/{run,writer}.lock outside .git/nexus-export/ (with live legacy-lock drain) so NTFS directory renames never hit EACCES; classifies durable state (Classes 1-4 + universal is_ancestor commit-preservation guard); refuses standing git-intent.json or dirty/untracked E: artifacts unless --allow-dirty-view pauses publication; runs the 5-step atomic clone/fence/RETIRED//proc-fd-proof handoff, ordered 4a-4c clean abort with zero Linux commits, and pre-RETIRED error-path unwind (clearing E: fence, restoring E: dir, removing fresh zero-commit clone, and restarting oc-export.timer).,
# ]
def relocate(
    *,
    to_path: Path,
    from_path: Path | None = None,
    apply: bool = False,
    allow_dirty_view: bool = False,
    pause_view: bool = False,
    unpause_view: bool = False,
    settings_file: Path | None = None,
    status_file: Path | None = None,
    relocate_lock: Path | None = None,
    memory_state_dir: Path | None = None,
    systemd: SystemdOps | None = None,
    intake: Callable[[str, list], bool] | None = None,
    holder_wait_s: float = DEFAULT_HOLDER_WAIT_S,
    proc_root: Path = Path("/proc"),
    hooks: dict[str, Callable[..., Any]] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Execute S10.5 relocation (dry run by default; --apply acts)."""
    import oc_export as E

    hooks = hooks or {}
    systemd = systemd or SystemdOps()
    l_path = Path(to_path).expanduser()
    now_ts = time.time() if now is None else float(now)

    with acquire_relocate_lock(relocate_lock):
        settings = E.load_settings(settings_file)
        if not settings.configured:
            raise E.NotSetUp(f"the export is not set up ({settings_file or E.settings_path()} does not exist)")

        if from_path is not None:
            e_path = Path(from_path).expanduser()
        elif settings.repository.resolve() == l_path.resolve():
            if settings.view_repository is None:
                raise RelocateError(
                    f"repository is already {l_path} and no view_repository is set; pass --from <E: path>"
                )
            e_path = settings.view_repository.expanduser()
        else:
            e_path = settings.repository.expanduser()

        if e_path.resolve() == l_path.resolve():
            raise RelocateError(f"source ({e_path}) and destination ({l_path}) are the same path")

        # Cleanup leftover crash temp folders first (only on --apply; dry-run touches nothing).
        if apply:
            for stale in find_crash_temp_folders(l_path):
                shutil.rmtree(stale, ignore_errors=True)

        state = classify_state(e_path, l_path, settings.repository)
        mem_state = memory_state_dir if memory_state_dir is not None else E._memory_state_for_repo(Repo(e_path))

        # Class 4: refuse loudly without touching either repository.
        if state.relocate_class == 4:
            raise RelocateError(
                f"Class 4 (diverged / inconsistent): {state.reason}\n"
                f"  observed flags: {json.dumps(state.flags_summary(), sort_keys=True)}"
            )

        # Pre-move checks for Class 3 (fresh move).
        intents = find_git_intents(e_path, mem_state) if state.relocate_class == 3 else []
        dirty_artifacts = scan_dirty_artifacts(e_path, check_empty_unlanded=True) if state.relocate_class == 3 else []
        effective_pause = bool(pause_view)
        if unpause_view and not pause_view:
            effective_pause = False

        if state.relocate_class == 3:
            if intents:
                raise RelocateError(
                    f"refusing relocation while git-intent.json stands: {', '.join(str(p) for p in intents)}"
                )
            if dirty_artifacts:
                if not allow_dirty_view:
                    raise RelocateError(
                        "refusing relocation while dirty/untracked artifact file(s) or unlanded report(s) stand on E: "
                        f"({', '.join(dirty_artifacts)}); let writers land first or pass --allow-dirty-view "
                        "(which pauses E: publication via --pause-view)"
                    )
                effective_pause = True

        # Dry run: report exact classification & plan without mutating anything.
        if not apply:
            return {
                "dry_run": True,
                "applied": False,
                "action": {1: "complete_forward", 2: "complete_abort", 3: "relocate"}[state.relocate_class],
                "pause_view": effective_pause,
                "dirty_artifacts": dirty_artifacts,
                "intents": [str(p) for p in intents],
                "temp_folders": [str(p) for p in state.temp_folders],
                **state.flags_summary(),
            }

        # Dispatch to exact class handler.
        if state.relocate_class == 1:
            return _apply_class1(
                state=state, settings=settings, settings_file=settings_file, status_file=status_file,
                pause_view=pause_view, unpause_view=unpause_view, systemd=systemd, intake=intake,
                holder_wait_s=holder_wait_s, proc_root=proc_root, hooks=hooks, now=now_ts,
            )
        if state.relocate_class == 2:
            return _apply_class2(
                state=state, systemd=systemd, holder_wait_s=holder_wait_s, proc_root=proc_root, hooks=hooks,
            )
        return _apply_class3(
            state=state, settings=settings, settings_file=settings_file, status_file=status_file,
            mem_state=mem_state, allow_dirty_view=allow_dirty_view, pause_view=effective_pause,
            systemd=systemd, intake=intake, holder_wait_s=holder_wait_s, proc_root=proc_root,
            hooks=hooks, now=now_ts,
        )


def _apply_class1(
    *,
    state: RelocateState,
    settings,
    settings_file: Path | None,
    status_file: Path | None,
    pause_view: bool,
    unpause_view: bool,
    systemd: SystemdOps,
    intake: Callable[[str, list], bool] | None,
    holder_wait_s: float,
    proc_root: Path,
    hooks: dict[str, Callable[..., Any]],
    now: float,
) -> dict[str, Any]:
    """Class 1 · Forward-committed: ~/nexus-data is irreversible authority; finish step 5 idempotently."""
    import oc_export as E

    e_path, l_path = state.e_path, state.l_path
    timer_active, timer_enabled = systemd.timer_status()
    if timer_active:
        systemd.stop_timer()
    _wait_service_inactive(systemd)

    e_handles: list = []
    l_handles: list = []
    target_inodes: set[tuple[int, int]] = set()
    waiting_dirs: list[Path] = []
    ancestry_failed = False
    try:
        # Strict lock order: E: locks -> Linux locks, both in dedicated .git/nexus-export-locks/
        # (never opening files inside .git/nexus-export/ or .retired/ before _retire_nexus_export).
        e_locks = e_path / ".git" / "nexus-export-locks"
        e_rlock = e_locks / "run.lock"
        if e_rlock.exists():
            fh = open(e_rlock, "a")
            with contextlib.suppress(BlockingIOError, OSError):
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            e_handles.append(fh)
        e_wlock = e_locks / "writer.lock"
        if e_wlock.exists():
            fh = open(e_wlock, "a")
            with contextlib.suppress(BlockingIOError, OSError):
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            e_handles.append(fh)
            target_inodes.add(_inode_of(fh))

        l_locks = l_path / ".git" / "nexus-export-locks"
        l_locks.mkdir(parents=True, exist_ok=True)
        l_run = _open_flock(l_locks / "run.lock", blocking=True, timeout=60.0)
        l_handles.append(l_run)
        l_writer = _open_flock(l_locks / "writer.lock", blocking=True, timeout=60.0)
        l_handles.append(l_writer)

        # Re-verify ancestry under locks.
        head_e = read_head(e_path)
        head_l = read_head(l_path)
        if not head_e or not head_l or not is_ancestor(l_path, head_e, head_l):
            ancestry_failed = True
            raise RelocateError(
                f"Class 1 ancestry check failed under locks: HEAD_E={head_e} is not ancestor of HEAD_linux={head_l}"
            )

        # Ensure E:'s commit fence and RETIRED regular file are ON.
        set_commit_fence(e_path)
        if not _is_regular_file(e_path / ".git" / "nexus-export"):
            _, r_handles, r_inodes, r_wdirs = _retire_nexus_export(
                e_path, l_path, rename_wait_s=min(holder_wait_s, 2.0),
            )
            e_handles.extend(r_handles)
            target_inodes.update(r_inodes)
            waiting_dirs.extend(r_wdirs)

        # Now that no further E: directory renames occur, collect waiting/ marks and any legacy writer.lock inodes.
        e_ret_dir = e_path / ".git" / "nexus-export.retired"
        if e_ret_dir.is_dir():
            waiting_dirs.append(e_ret_dir / "waiting")
            legacy_wlock = e_ret_dir / "writer.lock"
            if legacy_wlock.exists():
                fh = open(legacy_wlock, "a")
                with contextlib.suppress(BlockingIOError, OSError):
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                e_handles.append(fh)
                target_inodes.add(_inode_of(fh))
        for rdir in sorted((e_path / ".git").glob("nexus-export.race.*")):
            if rdir.is_dir():
                waiting_dirs.append(rdir / "waiting")
                rw = rdir / "writer.lock"
                if rw.exists():
                    fh = open(rw, "a")
                    with contextlib.suppress(BlockingIOError, OSError):
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    e_handles.append(fh)
                    target_inodes.add(_inode_of(fh))

        # Ensure Linux has no stray gpg.program (e.g. crash right after 4a gpg.program=/bin/false before gpgsign=true).
        unset_stray_gpg_program(l_path)
        _git(l_path, "config", "--local", "commit.gpgsign", "false")
        Repo(l_path).ensure_ref_lock_timeouts()

        # Check /proc for any remaining unverified I_old holders (up to holder_wait_s).
        remaining_holders = wait_for_no_unverified_holders(
            target_inodes, waiting_dirs, wait_s=holder_wait_s, proc_root=proc_root,
        )
        effective_pause = bool(pause_view or (settings.view_paused and not unpause_view))
        if remaining_holders:
            effective_pause = True

        # Finish step 5 idempotently.
        _configure_clone_origin(e_path, l_path)
        updated = E.Settings(
            repository=l_path,
            cap=settings.cap,
            quiet=settings.quiet,
            wait=settings.wait,
            configured=True,
            view_repository=e_path,
            view_paused=effective_pause,
        )
        E.save_settings(updated, settings_file)
    except BaseException as exc:
        _close_quiet(l_handles)
        _close_quiet(e_handles)
        if isinstance(exc, (Exception, KeyboardInterrupt)) and timer_active and not ancestry_failed:
            with contextlib.suppress(Exception):
                systemd.start_timer()
        raise
    else:
        # Release Linux locks FIRST, then E: locks.
        _close_quiet(l_handles)
        _close_quiet(e_handles)

    extra_err = None
    blocking_pids = [h["pid"] for h in remaining_holders] if remaining_holders else None
    if remaining_holders:
        pids = ", ".join(str(h["pid"]) for h in remaining_holders)
        extra_err = f"Class 1 completed with E: publication paused due to remaining I_old holder PID(s): {pids}"
    view_status = publish_view(
        Repo(l_path), e_path, paused=effective_pause, paused_reason=extra_err,
        blocking_pids=blocking_pids, now=now, intake=intake,
    )
    E.write_status(Repo(l_path), ok=True, run_s=0.0, status_path=status_file, now=now, view_status=view_status)

    pl_ok, pl_msg = systemd.restart_phone_links()
    if timer_active or timer_enabled:
        systemd.start_timer()

    return {
        "dry_run": False,
        "applied": True,
        "action": "completed_class1",
        "class": 1,
        "repository": str(l_path),
        "view_repository": str(e_path),
        "view_paused": effective_pause,
        "head_linux": read_head(l_path),
        "head_e": read_head(e_path),
        "remaining_holders": remaining_holders,
        "phone_links": {"ok": pl_ok, "detail": pl_msg},
        "view_status": view_status,
    }


def _apply_class2(
    *,
    state: RelocateState,
    systemd: SystemdOps,
    holder_wait_s: float,
    proc_root: Path,
    hooks: dict[str, Callable[..., Any]],
) -> dict[str, Any]:
    """Class 2 · Interrupted abort: idempotently finish 4a -> 4b -> 4c and restore E: (no new forward move)."""
    e_path, l_path = state.e_path, state.l_path
    timer_active, timer_enabled = systemd.timer_status()
    if timer_active:
        systemd.stop_timer()
    _wait_service_inactive(systemd)

    e_handles: list = []
    l_handles: list = []
    try:
        # Strict lock order: E: locks -> Linux locks, both in dedicated .git/nexus-export-locks/
        # (never holding open fds inside .git/nexus-export/ or .retired/ across 4a retire / 4b restore).
        e_locks = e_path / ".git" / "nexus-export-locks"
        e_locks.mkdir(parents=True, exist_ok=True)
        for name in ("run.lock", "writer.lock"):
            fh = open(e_locks / name, "a")
            with contextlib.suppress(BlockingIOError, OSError):
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            e_handles.append(fh)
        l_locks = l_path / ".git" / "nexus-export-locks"
        l_locks.mkdir(parents=True, exist_ok=True)
        for name in ("run.lock", "writer.lock"):
            fh = _open_flock(l_locks / name, blocking=True, timeout=60.0)
            l_handles.append(fh)

        head_e = read_head(e_path)
        head_l = read_head(l_path)
        if not head_e or not head_l or not is_ancestor(e_path, head_l, head_e):
            raise RelocateError(
                f"Class 2 ancestry check failed under locks: HEAD_linux={head_l} is not ancestor of HEAD_E={head_e}"
            )

        # 4a idempotent: ensure Linux commit fence ON and reverse RETIRED -> E:.
        set_commit_fence(l_path)
        if not _is_regular_file(l_path / ".git" / "nexus-export"):
            _, lr_handles, _, _ = _retire_nexus_export(
                l_path, e_path, rename_wait_s=min(holder_wait_s, 2.0),
            )
            l_handles.extend(lr_handles)

        # 4b idempotent: restore E: .git/nexus-export/ and verify any restore-race inode before clearing E: fence.
        restore_handles, restore_holders = _restore_e_directory(
            e_path, holder_wait_s=holder_wait_s, proc_root=proc_root,
        )
        e_handles.extend(restore_handles)
        if restore_holders:
            # Leave E:'s commit fence ON!
            pids = ", ".join(str(h["pid"]) for h in restore_holders)
            raise RelocateAborted(
                f"Class 2 restore race still held by unverified PID(s) {pids}; E: commit fence left ON",
                holders=restore_holders,
            )
        clear_commit_fence(e_path)
    finally:
        # 4c: release Linux locks FIRST, then E: locks.
        _close_quiet(l_handles)
        _close_quiet(e_handles)

    if timer_active or timer_enabled:
        systemd.start_timer()

    return {
        "dry_run": False,
        "applied": True,
        "action": "completed_interrupted_abort",
        "class": 2,
        "restored_e": str(e_path),
        "head_e": read_head(e_path),
        "head_linux": read_head(l_path),
        "e_fenced": is_fenced(e_path),
        "l_fenced": is_fenced(l_path),
        "message": "interrupted abort completed; E: is restored and writable (no new forward move started)",
    }


def _apply_class3(
    *,
    state: RelocateState,
    settings,
    settings_file: Path | None,
    status_file: Path | None,
    mem_state: Path | None,
    allow_dirty_view: bool,
    pause_view: bool,
    systemd: SystemdOps,
    intake: Callable[[str, list], bool] | None,
    holder_wait_s: float,
    proc_root: Path,
    hooks: dict[str, Callable[..., Any]],
    now: float,
) -> dict[str, Any]:
    """Class 3 · Pre-forward or completed abort: full 5-step atomic forward relocation with 4a-4c clean abort."""
    import oc_export as E

    e_path, l_path = state.e_path, state.l_path
    timer_active, timer_enabled = systemd.timer_status()
    if timer_active:
        systemd.stop_timer()

    e_handles: list = []
    legacy_e_handles: list = []
    l_handles: list = []
    restore_timer_on_error = timer_active
    e_fenced_by_us = False
    retired_written = False
    l_cloned_by_us = False
    head_e: str | None = None
    staging: Path | None = None
    aborted = False
    try:
        # Step 1: confirm oc-export.service inactive, acquire E: locks in dedicated .git/nexus-export-locks/
        # (outside .git/nexus-export/ so step 3's rename never holds open fds inside the renamed dir on drvfs),
        # and restore any mid-step-3 .retired/ if present.
        _wait_service_inactive(systemd)

        e_locks = e_path / ".git" / "nexus-export-locks"
        e_locks.mkdir(parents=True, exist_ok=True)
        e_run = _open_flock(e_locks / "run.lock", blocking=True, timeout=60.0)
        e_handles.append(e_run)
        i_old = _open_flock(e_locks / "writer.lock", blocking=True, timeout=60.0)
        e_handles.append(i_old)
        i_old_inode = _inode_of(i_old)

        if state.e_retired_dir and not state.e_retired:
            r_handles, r_holders = _restore_e_directory(
                e_path, holder_wait_s=holder_wait_s, proc_root=proc_root,
            )
            e_handles.extend(r_handles)
            if r_holders:
                restore_timer_on_error = False
                pids = ", ".join(str(h["pid"]) for h in r_holders)
                raise RelocateAborted(
                    f"step-3 recovery race still held by unverified PID(s) {pids}; E: commit fence left ON",
                    holders=r_holders,
                )

        # Live compatibility with any pre-fix lock files still inside E:/.git/nexus-export/:
        # drain any in-flight legacy writer now, record legacy writer.lock's inode for /proc scans,
        # and close our legacy fds AFTER E:'s commit fence is ON and BEFORE step 3 renames the dir.
        e_nx = e_path / ".git" / "nexus-export"
        e_nx.mkdir(parents=True, exist_ok=True)
        legacy_inodes: set[tuple[int, int]] = set()
        legacy_run_path = e_nx / "run.lock"
        if legacy_run_path.is_file():
            legacy_e_handles.append(_open_flock(legacy_run_path, blocking=True, timeout=60.0))
        legacy_wlock_path = e_nx / "writer.lock"
        if legacy_wlock_path.is_file():
            legacy_wlock_fh = _open_flock(legacy_wlock_path, blocking=True, timeout=60.0)
            legacy_e_handles.append(legacy_wlock_fh)
            legacy_inodes.add(_inode_of(legacy_wlock_fh))

        # Recheck pre-move gates under E: locks.
        intents = find_git_intents(e_path, mem_state)
        if intents:
            raise RelocateError(
                f"refusing relocation while git-intent.json stands: {', '.join(str(p) for p in intents)}"
            )
        dirty_artifacts = scan_dirty_artifacts(e_path, check_empty_unlanded=True)
        if dirty_artifacts:
            if not allow_dirty_view:
                raise RelocateError(
                    "refusing relocation while dirty/untracked artifact file(s) or unlanded report(s) stand on E: "
                    f"({', '.join(dirty_artifacts)}); pass --allow-dirty-view to pause E: publication"
                )
            pause_view = True

        # Under E: locks: if stale ~/nexus-data exists from pre-forward crash or completed abort, prove zero
        # Linux-only commits (is_ancestor HEAD_linux HEAD_E) before moving it aside and removing it.
        head_e = read_head(e_path)
        if not head_e:
            raise RelocateError(f"source {e_path} has no readable HEAD")
        if (l_path / ".git").is_dir():
            head_l = read_head(l_path)
            if not head_l or not is_ancestor(e_path, head_l, head_e):
                raise RelocateError(
                    f"refusing to remove {l_path}: HEAD_linux ({head_l}) is not an ancestor of HEAD_E ({head_e})"
                )
            stale_target = l_path.parent / f"{l_path.name}.stale.{os.getpid()}"
            if stale_target.exists():
                shutil.rmtree(stale_target)
            os.rename(l_path, stale_target)
            shutil.rmtree(stale_target, ignore_errors=True)

        # Clear any temporary E: commit fence or stray gpg.program from a prior step-2 crash.
        clear_commit_fence(e_path)

        # Step 2: clone E: -> staging, verify HEAD + clean tree, carry state.json, atomic rename -> ~/nexus-data,
        # acquire Linux run.lock + I_linux in .git/nexus-export-locks/, and set E:'s Git commit fence ON.
        staging = l_path.parent / f"{l_path.name}.staging.{os.getpid()}"
        _clone_to_staging(e_path, staging, expected_head=head_e)
        os.rename(staging, l_path)
        staging = None
        l_cloned_by_us = True

        l_locks = l_path / ".git" / "nexus-export-locks"
        l_locks.mkdir(parents=True, exist_ok=True)
        l_run = _open_flock(l_locks / "run.lock", blocking=True, timeout=60.0)
        l_handles.append(l_run)
        i_linux = _open_flock(l_locks / "writer.lock", blocking=True, timeout=60.0)
        l_handles.append(i_linux)

        # Keep restore_timer_on_error active until RETIRED is durably written and verified in step 3!
        e_fenced_by_us = True
        set_commit_fence(e_path)

        if "after_step2" in hooks:
            hooks["after_step2"](e_path=e_path, l_path=l_path)

        # Release legacy lock fds inside E:/.git/nexus-export/ AFTER E:'s commit fence is ON and BEFORE
        # step 3 renames E:/.git/nexus-export/ (zero open fds inside nx for drvfs safety; e_locks stay held!).
        _close_quiet(legacy_e_handles)

        # Step 3: retire E:/.git/nexus-export/ -> .retired/ and atomically write RETIRED regular file -> Linux.
        try:
            e_retired_dir, race_handles, race_inodes, waiting_dirs = _retire_nexus_export(
                e_path, l_path,
                before_rename_hook=hooks.get("step3_before_rename"),
                before_replace_hook=hooks.get("step3_before_replace"),
                rename_wait_s=min(holder_wait_s, 2.0),
            )
        except PermissionError:
            if legacy_inodes:
                legacy_holders = scan_unverified_holders(
                    legacy_inodes, [e_nx / "waiting"], proc_root=proc_root,
                )
                if legacy_holders:
                    pids = ", ".join(str(h["pid"]) for h in legacy_holders)
                    details = "; ".join(h.get("reason") or f"pid {h['pid']}" for h in legacy_holders)
                    raise RelocateAborted(
                        f"relocation aborted before RETIRED (drvfs rename EACCES; E: restored): "
                        f"unverified legacy holder PID(s) {pids}: {details}",
                        holders=legacy_holders,
                    ) from None
            raise
        if not _is_regular_file(e_path / ".git" / "nexus-export"):
            raise RelocateError(f"step 3 did not verify RETIRED regular file at {e_path / '.git' / 'nexus-export'}")
        retired_written = True
        restore_timer_on_error = False
        e_handles.extend(race_handles)
        target_inodes = {i_old_inode, *legacy_inodes, *race_inodes}

        if "after_step3" in hooks:
            hooks["after_step3"](e_path=e_path, l_path=l_path)

        # Step 4: prove zero unverified/pre-S10 open descriptors to I_old (and any legacy/race inodes)
        # while holding BOTH locks.
        remaining_holders = wait_for_no_unverified_holders(
            target_inodes, waiting_dirs, wait_s=holder_wait_s, proc_root=proc_root,
        )
        if remaining_holders:
            aborted = True
            # Ordered clean abort while STILL holding BOTH I_old and I_linux!
            # 4a: fence Linux FIRST (gpg.program=/bin/false, then commit.gpgsign=true), then reverse RETIRED -> E:.
            set_commit_fence(l_path, before_gpgsign_hook=hooks.get("abort_4a_before_gpgsign"))
            if "after_4a_fence" in hooks:
                hooks["after_4a_fence"](e_path=e_path, l_path=l_path)
            _, lr_handles, _, _ = _retire_nexus_export(
                l_path, e_path,
                before_replace_hook=hooks.get("abort_4a_before_replace"),
                rename_wait_s=min(holder_wait_s, 2.0),
            )
            l_handles.extend(lr_handles)
            if "after_4a_retired" in hooks:
                hooks["after_4a_retired"](e_path=e_path, l_path=l_path)

            # 4b: restore E: ONLY AFTER Linux is fenced and reverse-RETIRED.
            restore_handles, restore_holders = _restore_e_directory(
                e_path, holder_wait_s=holder_wait_s, proc_root=proc_root,
                before_rename_hook=hooks.get("abort_4b_before_rename"),
            )
            e_handles.extend(restore_handles)
            if restore_holders:
                pids = ", ".join(str(h["pid"]) for h in restore_holders)
                raise RelocateAborted(
                    f"abort 4b restore-race still held by unverified PID(s) {pids}; E: commit fence left ON",
                    holders=restore_holders,
                )
            if "after_4b_restore_dir" in hooks:
                hooks["after_4b_restore_dir"](e_path=e_path, l_path=l_path)
            clear_commit_fence(e_path)

            # 4c: release Linux locks FIRST, then E: locks, restore timer if previously active, exit non-zero.
            _close_quiet(l_handles)
            _close_quiet(legacy_e_handles)
            _close_quiet(e_handles)
            if timer_active or timer_enabled:
                systemd.start_timer()
            restore_timer_on_error = False
            pids = ", ".join(str(h["pid"]) for h in remaining_holders)
            details = "; ".join(h.get("reason") or f"pid {h['pid']}" for h in remaining_holders)
            raise RelocateAborted(
                f"relocation aborted cleanly (zero Linux commits; E: restored): unverified I_old holder PID(s) {pids}: "
                f"{details}",
                holders=remaining_holders,
            )

        # Step 5: zero unverified holders proved! Complete handoff.
        _configure_clone_origin(e_path, l_path)
        updated = E.Settings(
            repository=l_path,
            cap=settings.cap,
            quiet=settings.quiet,
            wait=settings.wait,
            configured=True,
            view_repository=e_path,
            view_paused=pause_view,
        )
        E.save_settings(updated, settings_file)
        restore_timer_on_error = False
    except BaseException as exc:
        is_unwindable = isinstance(exc, (Exception, KeyboardInterrupt))
        if is_unwindable and not retired_written and not aborted:
            # Pre-RETIRED unwind: clean staging/zero-commit clone, restore E: dir if step 3 renamed it,
            # clear E:'s commit fence, release locks, and restart oc-export.timer when previously active.
            if staging is not None and staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            _close_quiet(l_handles)
            if l_cloned_by_us and (l_path / ".git").is_dir() and head_e and read_head(l_path) == head_e:
                stale_target = l_path.parent / f"{l_path.name}.stale.{os.getpid()}"
                with contextlib.suppress(OSError):
                    if stale_target.exists():
                        shutil.rmtree(stale_target, ignore_errors=True)
                    os.rename(l_path, stale_target)
                    shutil.rmtree(stale_target, ignore_errors=True)
            _close_quiet(legacy_e_handles)
            can_clear_fence = e_fenced_by_us
            if (e_path / ".git" / "nexus-export.retired").is_dir() and not _is_regular_file(
                e_path / ".git" / "nexus-export"
            ):
                try:
                    r_handles, r_holders = _restore_e_directory(
                        e_path, holder_wait_s=min(holder_wait_s, 2.0), proc_root=proc_root,
                    )
                    e_handles.extend(r_handles)
                    if r_holders:
                        can_clear_fence = False
                        restore_timer_on_error = False
                except Exception:  # noqa: BLE001
                    can_clear_fence = False
                    restore_timer_on_error = False
            if can_clear_fence:
                with contextlib.suppress(Exception):
                    clear_commit_fence(e_path)
            _close_quiet(e_handles)
            if restore_timer_on_error:
                with contextlib.suppress(Exception):
                    systemd.start_timer()
            raise
        # SimulatedCrash or post-RETIRED failure: release Linux locks FIRST, then E: locks.
        _close_quiet(l_handles)
        _close_quiet(legacy_e_handles)
        _close_quiet(e_handles)
        if is_unwindable and restore_timer_on_error and not aborted:
            with contextlib.suppress(Exception):
                systemd.start_timer()
        raise
    else:
        # Release Linux locks FIRST (enabling Linux commits), then E: locks.
        _close_quiet(l_handles)
        _close_quiet(legacy_e_handles)
        _close_quiet(e_handles)

    # Record initial view status (and raise nexus:view immediately if paused due to --allow-dirty-view).
    view_status = publish_view(Repo(l_path), e_path, paused=pause_view, now=now, intake=intake)
    E.write_status(Repo(l_path), ok=True, run_s=0.0, status_path=status_file, now=now, view_status=view_status)

    pl_ok, pl_msg = systemd.restart_phone_links()
    if timer_active or timer_enabled:
        systemd.start_timer()

    return {
        "dry_run": False,
        "applied": True,
        "action": "relocated",
        "class": 3,
        "repository": str(l_path),
        "view_repository": str(e_path),
        "view_paused": pause_view,
        "head_linux": read_head(l_path),
        "head_e": read_head(e_path),
        "dirty_artifacts": dirty_artifacts,
        "phone_links": {"ok": pl_ok, "detail": pl_msg},
        "view_status": view_status,
    }


def set_view_paused(
    paused: bool,
    *,
    settings_file: Path | None = None,
    status_file: Path | None = None,
    relocate_lock: Path | None = None,
    intake: Callable[[str, list], bool] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Pause or unpause E: view publication in export.json under relocate.lock."""
    import oc_export as E

    now_ts = time.time() if now is None else float(now)
    with acquire_relocate_lock(relocate_lock):
        settings = E.load_settings(settings_file)
        if not settings.configured:
            raise E.NotSetUp(f"the export is not set up ({settings_file or E.settings_path()} does not exist)")
        if settings.view_repository is None:
            raise RelocateError("no view_repository is configured yet; relocate first")
        updated = E.Settings(
            repository=settings.repository,
            cap=settings.cap,
            quiet=settings.quiet,
            wait=settings.wait,
            configured=True,
            view_repository=settings.view_repository,
            view_paused=bool(paused),
        )
        E.save_settings(updated, settings_file)
        view_status = publish_view(
            Repo(updated.repository), updated.view_repository, paused=bool(paused), now=now_ts, intake=intake,
        )
        E.write_status(
            Repo(updated.repository), ok=True, run_s=0.0, status_path=status_file, now=now_ts,
            view_status=view_status,
        )
        return {
            "action": "pause_view" if paused else "unpause_view",
            "repository": str(updated.repository),
            "view_repository": str(updated.view_repository),
            "view_paused": bool(paused),
            "view_status": view_status,
        }


# ============================================================================= CLI entrypoint

def cmd_relocate(args) -> int:
    """CLI handler for `oc.sh export relocate` (dry run by default; --apply acts)."""
    if getattr(args, "unpause_view", False) and not getattr(args, "to", None):
        result = set_view_paused(False)
    elif getattr(args, "pause_view", False) and not getattr(args, "to", None) and not getattr(args, "apply", False):
        result = set_view_paused(True)
    else:
        target = Path(args.to).expanduser() if getattr(args, "to", None) else Path.home() / "nexus-data"
        source = Path(args.from_path).expanduser() if getattr(args, "from_path", None) else None
        result = relocate(
            to_path=target,
            from_path=source,
            apply=bool(getattr(args, "apply", False)),
            allow_dirty_view=bool(getattr(args, "allow_dirty_view", False)),
            pause_view=bool(getattr(args, "pause_view", False)),
            unpause_view=bool(getattr(args, "unpause_view", False)),
        )
    if getattr(args, "json", False):
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    if result.get("dry_run"):
        print(f"relocate dry-run · Class {result['class']} ({result['action']}) · {result['reason']}")
        print(f"  E: {result['e_path']} (HEAD {str(result['head_e'] or '')[:12]}) -> "
              f"Linux: {result['l_path']} (HEAD {str(result['head_linux'] or 'none')[:12]})")
        if result.get("dirty_artifacts"):
            print(f"  dirty E: artifacts (allowed with --pause-view): {', '.join(result['dirty_artifacts'])}")
        print("  re-run with --apply to execute")
        return 0
    action = result.get("action")
    if action in ("pause_view", "unpause_view"):
        print(f"view publication {'paused' if result['view_paused'] else 'resumed'} · "
              f"view {result['view_repository']}")
        return 0
    if action == "completed_interrupted_abort":
        print(f"relocate Class 2 · {result['message']}")
        print(f"  E: {result['restored_e']} HEAD {str(result['head_e'] or '')[:12]} (fenced={result['e_fenced']})")
        return 0
    print(f"relocate Class {result['class']} ({action}) · repository={result['repository']} · "
          f"view={result['view_repository']} · view_paused={result['view_paused']}")
    print(f"  HEAD linux={str(result['head_linux'] or '')[:12]} · HEAD E:={str(result['head_e'] or '')[:12]}")
    if result.get("remaining_holders"):
        pids = ", ".join(str(h["pid"]) for h in result["remaining_holders"])
        print(f"  ⚠️  remaining I_old holder PID(s) ({pids}); E: publication paused via --pause-view")
    pl = result.get("phone_links") or {}
    if pl.get("detail"):
        print(f"  phone-links: {pl['detail']}")
    return 0
