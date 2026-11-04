"""Cleanup of the exact roots on a program's 🧹 Development artifacts list.

Rows are ``absolute path · what needs it · when it can go``. A missing release
means at seal; a named later event stays kept until the list says it is released.
This module never discovers candidates outside the listed roots.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

from oc_seal_status import unescape

LIST_NAME = "🧹 Development artifacts"


def listed_roots(note: str) -> list[dict]:
    """Read plain or bulleted rows, retaining malformed rows as reportable failures."""
    rows = []
    for line in unescape(note).splitlines():
        text = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?", "", line).strip()
        if not text or text.startswith(("#", "```")) or text.lower().rstrip(".") in (
                "none", "none created", "none kept"):
            continue
        fields = [part.strip().strip("`").strip() for part in text.split(" · ", 2)]
        rows.append({"path": fields[0], "need": fields[1] if len(fields) > 1 else "",
                     "release": fields[2] if len(fields) > 2 else "at seal"})
    return rows


def release_status(row: dict) -> tuple[str, str]:
    """A handoff is not a release; dates and explicit release/at-seal wording are."""
    release = row["release"].strip().lower().rstrip(".")
    if re.search(r"\bhanded[ -]on\b", row["need"] + " " + release, flags=re.I):
        return "handed_on", row["need"] + " · " + row["release"]
    if release in ("", "seal", "at seal", "at program seal", "when sealed", "when the program is sealed",
                   "when this program is sealed", "now", "released"):
        return "due", row["release"]
    if re.fullmatch(r"(?:at|on|after|upon|once|when|until|keep until)\s+(?:(?:this|the|owning)\s+)*"
                    r"(?:program(?:'s)?\s+)?(?:is\s+)?seal(?:ed|ing)?", release):
        return "due", row["release"]
    match = re.fullmatch(r"(?:on |after )?(\d{4}-\d{2}-\d{2})", release)
    if match:
        try:
            if date.fromisoformat(match.group(1)) <= date.today():
                return "due", row["release"]
        except ValueError:
            pass
    return "kept", "release not yet established: " + row["release"]


def local_path(text: str) -> Path:
    """Translate a Windows drive path for WSL, never a glob or a shell expression."""
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", text)
    if match:
        text = f"/mnt/{match.group(1).lower()}/" + match.group(2).replace("\\", "/")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise ValueError("not an absolute path")
    # Inspect the spelling before normalization too: /alias/../leaf must not
    # traverse a symlink and turn the named root into somebody else's folder.
    for parent in path.parents:
        if parent.is_symlink():
            raise ValueError(f"symlink ancestor: {parent}")
    path = Path(os.path.normpath(path))
    protected = [Path("/"), Path("/home"), Path("/root"), Path.home(), Path("/mnt/c/Users"),
                 Path("/tmp"), Path("/tmp/opencode"), Path("/var/tmp"), Path("/var/cache"),
                 Path("/mnt/c/tmp"), Path("/mnt/c/temp"), Path("/mnt/c/Windows/Temp"),
                 Path.home() / ".cache", Path.home() / ".cache/wnmt-tests"]
    # __repos and home directories, including their Windows spellings, are
    # protected wherever that exact path occurs, not just on one user's drive.
    spelling = str(path).lower() if re.match(r"/mnt/[a-z]/", str(path)) else str(path)
    if (path.name.lower() == "__repos" or ".git" in path.parts or os.path.ismount(path)
            or re.fullmatch(r"/mnt/[a-z]", str(path))
            or re.fullmatch(r"/home/[^/]+|/mnt/[a-z]/Users/[^/]+", str(path), flags=re.I)
            or spelling in ("/mnt/c/tmp", "/mnt/c/temp", "/mnt/c/windows/temp")
            or re.fullmatch(r"/mnt/[a-z]/users/[^/]+/appdata/local/temp", spelling)
            or any(path == p or path in p.parents for p in protected)):
        raise ValueError("protected root (home, filesystem, repository container or top-level temp/cache)")
    return path


def git(path: Path, *args: str) -> str:
    # A status preflight, especially --dry-run, must not refresh the index.
    result = subprocess.run(["git", "--no-optional-locks", "-C", str(path), *args], capture_output=True,
                            text=True, timeout=120)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def worktrees_in(path: Path) -> list[tuple[Path, Path]]:
    """Preflight nested repositories too: rmtree must never bypass git's checks."""
    worktrees = []
    def walk_error(error):
        raise error

    for current, dirs, files in os.walk(path, followlinks=False, onerror=walk_error):
        here = Path(current)
        if ".git" not in dirs and ".git" not in files:
            continue
        common = Path(git(here, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        entries = git(here, "worktree", "list", "--porcelain", "-z").split("\0")
        primary = next((Path(e.removeprefix("worktree ")) for e in entries if e.startswith("worktree ")), None)
        if primary is None or here == primary or common == here / ".git":
            raise ValueError(f"protected primary checkout: {here}")
        head = git(here, "rev-parse", "HEAD")
        primary_head = git(primary, "rev-parse", "HEAD")
        if git(here, "status", "--porcelain", "--untracked-files=all"):
            raise ValueError(f"dirty worktree kept: {here}")
        try:
            git(here, "merge-base", "--is-ancestor", head, primary_head)
        except ValueError as error:
            raise ValueError(f"unmerged worktree kept: {here} ({error})") from error
        worktrees.append((here, primary))
        # git worktree remove owns everything below this checkout, including
        # submodules (which git itself may refuse), not recursive file deletion.
        dirs[:] = []
    return worktrees


def remove_root(text: str, *, dry_run: bool = False) -> tuple[str, str]:
    """Remove one explicit root; symlinks are unlinked, never traversed."""
    try:
        path = local_path(text)
        if not os.path.lexists(path):
            return "already_gone", "path is absent"
        worktrees = [] if path.is_symlink() or not path.is_dir() else worktrees_in(path)
        if dry_run:
            return "would_remove", "git worktree remove (no --force)" if worktrees else "exact listed root"
        for worktree, primary in sorted(worktrees, key=lambda pair: len(pair[0].parts), reverse=True):
            git(primary, "worktree", "remove", str(worktree))
        if os.path.lexists(path):
            if path.is_symlink() or not path.is_dir():
                path.unlink()
            else:
                shutil.rmtree(path)  # shutil does not follow directory symlinks
        return "removed", "git worktree remove (no --force)" if worktrees else "exact listed root"
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return "failed", str(error).replace("\n", " ")


def account_text(report: dict) -> str:
    lines = ["### 🧹 Development artifacts", "", f"List: {report['list']} (only its listed roots were assessed).", ""]
    for row in report["paths"]:
        lines.append(f"- `{row['path']}` · {row['status'].replace('_', ' ')} · {row['detail']}")
    if not report["paths"]:
        lines.append("No development roots listed.")
    return "\n".join(lines)


# @beacon[
#   id=oc_dev_artifacts@cleanup_program,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=Seal cleanup from the program's own Development artifacts child: exact released roots only; handoffs and later events stay; primary and shared roots never go; clean merged worktrees use git without force. Report every outcome and append the seal account; dry runs write nothing and repeat seals retry failures.,
# ]
async def cleanup_program(wf, core, handle, reply, *, dry_run, read_node, root_children, edit_note, quiescence):
    """One hook after seal writes, shared by first, finish, repeat and dry-run paths.

    The seal's existing read/write and quiescence owners are passed in, not rebuilt.
    Cleanup failure is an account, never a state transition or an unseal.
    """
    report = {"status": "unaccounted", "list": None, "paths": [], "dry_run": dry_run}
    reply.data["development_artifacts"] = report
    try:
        children = await root_children(wf, core)
        lists = []
        for child in children:
            title = re.sub(r"^(?:\[name: not editable\]\s*)?(?:\[ap:[A-Z0-9]+\]\s*)?", "",
                           unescape(child.get("name") or ""))
            title = re.sub(r"\s+#[\w-]+(?:\s+#[\w-]+)*\s*$", "", title)
            if title == LIST_NAME:
                lists.append(child)
        if not lists:
            reply.note("Development artifacts: unaccounted — no 🧹 Development artifacts list; nothing guessed.")
            return
        if len(lists) != 1:
            raise ValueError("more than one 🧹 Development artifacts list; no roots guessed")
        child = lists[0]
        report["list"] = child.get("id") or child.get("uuid")
        node = await read_node(wf, report["list"])
        if node["error"]:
            raise ValueError(f"development list could not be read: {node['detail']}")
        rows = listed_roots(node["note"])
        retained = []
        for row in rows:
            if release_status(row)[0] in ("handed_on", "kept"):
                try:
                    retained.append(local_path(row["path"]))
                except ValueError:
                    pass  # an alias cannot make a deletion follow its target
        clear, _notes, blockers = quiescence()
        for row in rows:
            status, detail = release_status(row)
            if status == "due":
                try:
                    path = local_path(row["path"])
                    held = next((p for p in retained if p == path or path in p.parents), None)
                    if held is not None:
                        status, detail = "kept", f"contains retained root: {held}"
                    else:
                        status, detail = (remove_root(row["path"], dry_run=dry_run) if clear else
                                          ("failed", "cleanup kept: quiescence not established; " + "; ".join(blockers)))
                except (OSError, ValueError) as error:
                    status, detail = "failed", str(error)
            report["paths"].append({**row, "status": status, "detail": detail})
            reply.note(f"Development artifacts: {row['path']} · {status.replace('_', ' ')} · {detail}")
        report["status"] = "failed" if any(r["status"] == "failed" for r in report["paths"]) else "accounted"
        if not dry_run and handle:
            node = await read_node(wf, handle)
            if node["error"]:
                raise ValueError(f"cleanup account could not be read: {node['detail']}")
            account = account_text(report)
            # Preserve all preceding accounts across retries and reopen cycles.
            seam = "## Lifecycle history"
            if seam in node["note"]:
                # The app's pre-cleanup account must not claim that listed
                # worktrees were never assessed after we have just assessed them.
                old = "Worktrees were not assessed by this press."
                if old in node["note"]:
                    seam = node["note"][node["note"].index(old):node["note"].index(seam) + len(seam)]
                replacement = seam.replace(old, "Unlisted worktrees were not assessed by this press.")
                replacement = replacement.replace("## Lifecycle history", account + "\n\n## Lifecycle history", 1)
                error = await edit_note(wf, handle, seam, replacement)
            else:
                error = await edit_note(wf, handle, node["note"], node["note"] + "\n\n" + account)
            if error:
                raise ValueError(f"cleanup account write failed: {error}")
            reply.wrote("development_artifacts_account")
        if report["status"] == "failed":
            reply.warn("Development artifact cleanup has failures; the seal stands. Seal again to retry.")
    except Exception as error:  # noqa: BLE001 — nothing here reopens a sealed program
        report["status"] = "failed"
        reply.warn(f"Development artifacts: {str(error).replace(chr(10), ' ')}; the seal stands. Seal again to retry.")
