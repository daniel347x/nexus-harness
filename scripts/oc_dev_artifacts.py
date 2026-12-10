"""Cleanup of the exact roots on a program's 🧹 Development artifacts list.

Rows are ``absolute path · what needs it · release``. The release field is exactly
``at seal``, ``keep``, a calendar date ``YYYY-MM-DD``, or ``handed on to [ap:CORE]``.
Missing, empty and unreadable releases stay kept with a reason.
This module never discovers candidates outside the listed roots.
Standalone clones are disposable only with exclusive program use, a non-primary
location, a clean tree, no stash and every local/ref-log commit on remote refs.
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
REPOS_ROOT = Path("/mnt/e/__daniel347x/__Dan_Root/__repos")


def listed_roots(note: str) -> list[dict]:
    """Read plain or bulleted rows without inventing a missing release."""
    rows = []
    for line in unescape(note).splitlines():
        text = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?", "", line).strip()
        if not text or text.startswith(("#", "```")):
            continue
        fields = [part.strip().strip("`").strip() for part in text.split(" · ", 2)]
        rows.append({"path": fields[0], "need": fields[1] if len(fields) > 1 else "",
                     "release": fields[2] if len(fields) > 2 else ""})
    return rows


# @beacon[
#   id=oc_dev_artifacts@release_status,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=Reads only the fixed release field: at seal, keep, a canonical calendar date or handed on to an AP-ID; missing and unreadable values stay kept with a reason, and need prose never decides release.,
# ]
def release_status(row: dict) -> tuple[str, str]:
    """Parse the exact release field; never infer deletion or handoff from prose."""
    release = row.get("release", "")
    if release == "at seal":
        return "due", release
    if release == "keep":
        return "kept", release
    prefix = "handed on to [ap:"
    if release.startswith(prefix) and release.endswith("]"):
        core = release[len(prefix):-1]
        if core and all(char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" for char in core):
            return "handed_on", row.get("need", "") + " · " + release
    try:
        day = date.fromisoformat(release)
        if day.isoformat() == release:
            if day <= date.today():
                return "due", release
            return "kept", "release date not reached: " + release
    except ValueError:
        pass
    return "kept", "release not readable: " + release


def disk_path(text: str) -> Path:
    """Translate an absolute disk spelling without applying deletion policy."""
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", text)
    if match:
        text = f"/mnt/{match.group(1).lower()}/" + match.group(2).replace("\\", "/")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise ValueError("not an absolute path")
    return path


def path_key(text: str | Path) -> Path:
    """Compare claims and CWD aliases physically; Windows drive spellings ignore case."""
    path = str(disk_path(str(text)).resolve())
    return Path(path.lower() if re.match(r"/mnt/[a-z]/", path, re.I) else path)


def local_path(text: str) -> Path:
    """Validate one deletion spelling; a symlink itself is unlinked, never followed."""
    path = disk_path(text)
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


def repositories_in(path: Path) -> list[Path]:
    """Find Git checkouts only inside the named root, never through symlinks or .git."""
    repositories = []
    def walk_error(error):
        raise error

    for current, dirs, files in os.walk(path, followlinks=False, onerror=walk_error):
        here = Path(current)
        if ".git" not in dirs and ".git" not in files:
            continue
        repositories.append(here)
        dirs[:] = [d for d in dirs if d != ".git"]
    return repositories


def development_list(name: str) -> bool:
    title = re.sub(r"^(?:\[name: not editable\]\s*)?(?:\[ap:[A-Z0-9]+\]\s*)?", "", unescape(name))
    return re.sub(r"\s+#[\w-]+(?:\s+#[\w-]+)*\s*$", "", title) == LIST_NAME


def live_directories() -> list[tuple[Path, str]]:
    """Current OpenCode runners and live/busy Claude owners, through their existing readers. The Claude half asks v1
    `list live` (every record v1 calls live, a kept tombstone included: Conductor ruling 39), never every record, and
    keeps the ones rules.is_kept keeps."""
    from oc_client import oc_sessions, oc_status
    import oc_claude
    from claude_headless.catalog.rules import is_kept
    from claude_headless.client import list_all
    from oc_claude_view import observer_call

    sessions = {s["id"]: s for s in oc_sessions()}
    ok, active = oc_status()
    if not ok:
        raise ValueError("OpenCode active-session inventory unavailable")
    directories = []
    for sid, state in active.items():
        if state and state != "idle":
            directories.append((path_key(sessions.get(sid, {}).get("directory") or ""), sid))
    host = oc_claude.connect(require_seats=False, wait=False)
    records = list_all(observer_call(host), live=True, summary=True)
    for record in records:
        if is_kept(record):
            directories.append((path_key(record.get("cwd") or ""), record["execution_id"]))
    return directories


# @beacon[
#   id=oc_dev_artifacts@clone_evidence,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=Read program-only clone evidence on demand: all program Docks plus Room-known archived roots; other unsealed Development artifacts claims; both runtimes' live CWDs; exact checkout paths named beneath the configured Project Maps. Missing evidence keeps clones without blocking the seal.,
# ]
async def clone_evidence(wf, core, roots, clones, *, read_node, root_children) -> dict:
    """Prove the external parts of clone eligibility; Git preflight remains in worktrees_in."""
    from oc_common import ap_core, note_json
    import oc_seal_status

    def checked(text):
        value = note_json(text)
        if not isinstance(value, dict) or value.get("error") or value.get("success") is False:
            raise ValueError(f"clone evidence unreadable: {str(text)[:200]}")
        return value

    async def note(handle):
        value = await read_node(wf, handle)
        if value["error"]:
            raise ValueError(f"{handle}: {value['detail']}")
        return value["name"], value["note"]

    evidence = {"roots": roots, "shared": [], "live": [], "mapped": set(), "checked": set()}
    try:
        inventory = checked(await wf.call("anchor", "dock.list", {
            "detail": "full", "favorites_only": False, "include_local": True, "include_archives": True}))
        docks = inventory.get("docks", inventory.get("sessions"))
        if not isinstance(docks, list):
            raise ValueError("program Dock inventory unavailable")
        programs = {ap_core(d.get("name") or ""): d.get("description") or "" for d in docks
                    if oc_seal_status.parse_root(d.get("description"))["program"]}
        for other in (await oc_seal_status.program_cores()) - set(oc_seal_status.oc_seal_ledger.read()):
            if other != core and other not in programs:
                _, programs[other] = await note(f"[ap:{other}]")
        for other, description in programs.items():
            if other == core:
                continue
            if not other:
                raise ValueError("program Dock has no program handle")
            state, why = await oc_seal_status.sealed_now(other, description, note)
            if state == "unknown":
                raise ValueError(why)
            if state == "sealed":
                continue
            for child in await root_children(wf, other, include_completed=True):
                if development_list(child.get("name") or ""):
                    _, text = await note(child.get("id") or child.get("uuid"))
                    for row in listed_roots(text):
                        evidence["shared"].append((path_key(row["path"]), f"[ap:{other}]"))
        evidence["live"] = live_directories()
        config = checked(await wf.call("system", "config.get", {}))
        location = config.get("project_maps_location")
        if location:
            for clone in clones:
                path = str(path_key(clone))
                forms = [re.escape(path)]
                windows = re.fullmatch(r"/mnt/([a-z])/(.*)", path)
                if windows:
                    forms.append(r"[\\/]".join(re.escape(p) for p in [windows[1] + ":", *windows[2].split("/")]))
                query = r"(?<![\w/\\])(?:" + "|".join(forms) + r")(?:[/\\])?(?![\w\-/\\]|\.\w)"
                text = await wf.call("node", "search", {"root_handle": location, "query": query,
                                     "is_regex": True, "case_sensitive": not bool(windows),
                                     "context_lines": 0, "max_matches": 1, "include_completed": True})
                result = note_json(text)
                if result is not None:
                    count = checked(text).get("returned_matches")
                else:
                    match = re.search(r"\breturned_matches=(\d+)", text)
                    count = int(match[1]) if match else None
                if count is None:
                    raise ValueError("Project Map path search unavailable")
                if int(count):
                    evidence["mapped"].add(path_key(clone))
        evidence["checked"] = {path_key(clone) for clone in clones}
    except Exception as error:  # noqa: BLE001 — unknown is not proof of exclusive ownership
        evidence["error"] = str(error).replace("\n", " ")
    return evidence


def check_clone(path: Path, entries: list[Path], evidence: dict | None) -> None:
    """The three clone conditions: exclusive program use, non-primary location, no lost work."""
    local_path(str(path))  # protected roots remain protected even when nested
    key = path_key(path)
    if key.parent == path_key(REPOS_ROOT):
        raise ValueError("protected primary checkout directly under __repos")
    if len(entries) > 1:
        raise ValueError("protected primary checkout has registered worktrees")
    if evidence is None or evidence.get("error"):
        raise ValueError("program-only clone ownership not established: " +
                         ((evidence or {}).get("error") or "no program list evidence"))
    if not any(key == root or root in key.parents for root in evidence["roots"]):
        raise ValueError("clone is outside this program's listed roots")
    if key not in evidence["checked"]:
        raise ValueError("clone appeared after its program/Project Map evidence was read")
    for shared, owner in evidence["shared"]:
        if key == shared or shared in key.parents:
            raise ValueError(f"shared with unsealed program {owner}: {shared}")
    for cwd, sid in evidence["live"]:
        if cwd == key or key in cwd.parents:
            raise ValueError(f"live session {sid} has working directory {cwd}")
    if key in evidence["mapped"]:
        raise ValueError("protected primary checkout named by a Project Map")
    if git(path, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
        raise ValueError("dirty clone (modified, staged or untracked files)")
    if git(path, "stash", "list"):
        raise ValueError("clone has a stash")
    # --all includes every local ref and detached HEAD; --reflog also protects
    # commits left behind by reset/deleted branches. Remote-tracking ancestry is
    # the same evidence as branch -r --contains, without fetching or writing refs.
    if git(path, "rev-list", "--all", "--reflog", "--not", "--remotes"):
        raise ValueError("local commits are not on any remote-tracking branch")


def worktrees_in(path: Path, *, evidence=None, clones=None) -> list[tuple[Path, Path]]:
    """Preflight every checkout before deletion; only proved disposable clones may bypass worktree remove."""
    worktrees, errors = [], []
    for here in repositories_in(path):
        clone = {"path": str(here), "status": "kept", "detail": ""} if (here / ".git").is_dir() else None
        if clone is not None and clones is not None:
            clones.append(clone)
        try:
            common = Path(git(here, "rev-parse", "--path-format=absolute", "--git-common-dir"))
            entries = [Path(e.removeprefix("worktree ")) for e in
                       git(here, "worktree", "list", "--porcelain", "-z").split("\0") if e.startswith("worktree ")]
            primary = entries[0] if entries else None
            if clone is not None and not (here / ".git").is_symlink() and common == here / ".git":
                check_clone(here, entries, evidence)
                clone["detail"] = "program-only disposable clone; clean, no stash, all commits on remotes"
                continue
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
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            detail = str(error).replace("\n", " ")
            errors.append(f"{here}: {detail}")
            if clone is not None:
                clone["detail"] = detail
    if errors:
        raise ValueError("; ".join(errors))
    return worktrees


def remove_root(text: str, *, dry_run: bool = False, evidence=None, clones=None) -> tuple[str, str]:
    """Remove one explicit root after all Git checks; expose each nested clone's outcome too."""
    assessed = []
    status, detail = "failed", ""
    try:
        path = local_path(text)
        if not os.path.lexists(path):
            return "already_gone", "path is absent"
        worktrees = [] if path.is_symlink() or not path.is_dir() else worktrees_in(path, evidence=evidence, clones=assessed)
        detail = "git worktree remove (no --force)" if worktrees else "exact listed root"
        if dry_run:
            status = "would_remove"
            return status, detail
        for worktree, primary in sorted(worktrees, key=lambda pair: len(pair[0].parts), reverse=True):
            git(primary, "worktree", "remove", str(worktree))
        if os.path.lexists(path):
            if path.is_symlink() or not path.is_dir():
                path.unlink()
            else:
                shutil.rmtree(path)  # shutil does not follow directory symlinks
        status = "removed"
        return status, detail
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        detail = str(error).replace("\n", " ")
        return "failed", detail
    finally:
        for clone in assessed:
            if not os.path.lexists(clone["path"]):
                clone["status"] = "removed"
            elif status == "would_remove":
                clone["status"] = status
            elif status == "failed":
                clone["detail"] += "; enclosing root kept: " + detail
        if clones is not None:
            clones.extend(assessed)


def account_text(report: dict) -> str:
    lines = ["### 🧹 Development artifacts", "", f"List: {report['list']} (only its listed roots were assessed).", ""]
    for row in report["paths"]:
        lines.append(f"- `{row['path']}` · {row['status'].replace('_', ' ')} · {row['detail']}")
        for clone in row.get("clones", []):
            lines.append(f"  - Clone `{clone['path']}` · {clone['status'].replace('_', ' ')} · {clone['detail']}")
    if not report["paths"]:
        lines.append("No development roots listed.")
    return "\n".join(lines)


# @beacon[
#   id=oc_dev_artifacts@cleanup_program,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=Seal cleanup from the program's own Development artifacts child: only fixed release fields can make roots due; missing or unreadable releases and handoffs stay and are reported. Clean merged worktrees use git without force; standalone clones need exclusive program ownership, a non-primary location and no unpushed work or stash. Account for every root and clone; dry runs write nothing and repeat seals retry failures.,
# ]
async def cleanup_program(wf, core, handle, reply, *, dry_run, read_node, root_children, edit_note, quiescence):
    """One hook after seal writes, shared by first, finish, repeat and dry-run paths.

    The seal's existing read/write and quiescence owners are passed in, not rebuilt.
    Cleanup failure is an account, never a state transition or an unseal.
    """
    report = {"status": "unaccounted", "list": None, "paths": [], "dry_run": dry_run}
    reply.data["development_artifacts"] = report
    try:
        children = await root_children(wf, core, include_completed=True)
        lists = [child for child in children if development_list(child.get("name") or "")]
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
            clones = []
            status, detail = release_status(row)
            if status == "due":
                try:
                    path = local_path(row["path"])
                    held = next((p for p in retained if p == path or path in p.parents), None)
                    if held is not None:
                        status, detail = "kept", f"contains retained root: {held}"
                    else:
                        repositories = repositories_in(path) if path.is_dir() and not path.is_symlink() else []
                        candidates = [p for p in repositories if (p / ".git").is_dir()]
                        evidence = (await clone_evidence(wf, core, [path_key(path)], candidates,
                                    read_node=read_node, root_children=root_children) if candidates and clear else None)
                        if clear:
                            # Re-scan after the external reads: a newly arrived checkout
                            # must not ride an older inventory into rmtree.
                            status, detail = remove_root(row["path"], dry_run=dry_run, evidence=evidence, clones=clones)
                        else:
                            status, detail = "failed", "cleanup kept: quiescence not established; " + "; ".join(blockers)
                            clones = [{"path": str(p), "status": "kept", "detail": detail} for p in candidates]
                except (OSError, ValueError) as error:
                    status, detail = "failed", str(error)
            if status in ("kept", "handed_on"):
                try:
                    path = local_path(row["path"])
                    if path.is_dir() and not path.is_symlink():
                        clones = [{"path": str(p), "status": "kept", "detail": detail}
                                  for p in repositories_in(path) if (p / ".git").is_dir()]
                except (OSError, ValueError):
                    pass  # a retained protected/aliased root is not traversed
            report["paths"].append({**row, "status": status, "detail": detail, **({"clones": clones} if clones else {})})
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
