#!/usr/bin/env python3
"""Refresh a map from its successful mark through main (P4 [ap:4DPUFC] rev 2.6, C11.1).

    oc.sh map_refresh "<FOLDER-or-FILE node uuid | [ap:X]>" --mode folder|file
        [--repo-path PATH] [--no-probe] [--expect-symbol NAME] [--timeout 600] [--poll 15] [--dry-run]

Repository-root FOLDER calls plan the range from refreshed_through to main at launch.
Up to three changed mapped files use sequential FILE jobs and one trailing grace.
A first call, a structural change, a missing FILE node or a larger range uses one
FOLDER job. A later file's cooldown switches the remaining work to one FOLDER job.
Cooldown refusals wait retry_after and re-read the mark before planning again.
The root's atomic status JSON lives in the XDG state directory under
opencode-companion/map-refresh/<root uuid>.json; only success advances its mark.
Explicit FILE and subfolder calls retain their targeted behavior and do not
claim that the whole repository was refreshed.

The existing launch, probe and observation rules still apply to every job:
  0. Reads the target node. The repository's root FOLDER node says `Root: <repo path>` (or --repo-path); a subfolder
     says `Path: <its name>`, and its disk folder is the root plus each ancestor's `Path:` segment.
  1. FOLDER mode (default): rewrites the PROBE FILE inside the TARGET folder (the repo root only when the target is the
     root; a probe outside the refreshed folder would never be mapped) — `zz_oc_map_refresh_probe.py`, one function
     `oc_map_refresh_probe_<8hex>()` under a fresh name every run — BEFORE launching. That name is the sentinel: a symbol
     that did not exist before cannot resolve by name until BOTH the refresh job has reconciled the file into Workflowy
     AND the trailing /nodes-export cache refresh has landed. That is exactly the readiness the conductor needs, and it
     works whether or not the unit added symbols. The probe is never deleted, so its FILE node never goes missing and
     beacon.check never reports it; the script lists it in the checkout's .git/info/exclude (local, never committed).
     When no job gets launched (a refusal), the probe is put back exactly as it was, so a running job is not disturbed.
     --no-probe disables this and falls back to --expect-symbol / the blind grace. FILE mode never probes.
  2. One logical beacon(verb='map.refresh', {node_handle, mode}) launch. Prints and keeps its invocation key and job_id. A refusal
     (cooldown_active with retry_after · overlap_conflict · coherence_barrier_active · map_target_invalid ·
      governance_cleanup_required · anything else) exits non-zero, except the cooldown wait above. Transport recovery asks
      for that same receipt; typed not-sent retries are safe. An unknown launch never refires. NEVER `force`.
  3. Polls system(verb='job.status', {job_id, view: 'summary'}) every --poll seconds until terminal
     (one logged fallback to the old default if an older daemon rejects `view`):
     completed / completed_with_warnings → continue (warnings printed) · failed / cancelled → exit non-zero.
  4. Waits for the trailing cache refresh: polls beacon(verb='resolve', {source_handle: <sentinel>}) every 30 s until
     match_count >= 1 (bounded by --timeout; on the cap exit 0 with a WARNING that the completed refresh's cache is pending).
     With no sentinel available (FILE mode without --expect-symbol, or --no-probe without one): 45 s blind grace + WARNING.
  5. Exit 0 with ONE summary line: job ids · status · elapsed · files_refreshed · sentinel resolved yes/no/blind —
     the line the Conductor pastes into ConductorState.
   6. --timeout bounds added observer recovery, not in-flight calls or the one launch's same-key recovery.
      On expiry, retain the job_id and "still running detached — poll system.job.status, do not re-fire".
      Internal and Conductor callers retain exit 5; a proven Manager's confirmed-active notification exits 0.
      Unknown launch, readiness and transport observations remain non-zero. The refresh itself is unchanged.

Runs on Windows (repo root as cwd) or from WSL via scripts/oc_map_refresh.sh, which sets the daemon plumbing.
Reuses oc_common.py (the boom's Workflowy client) and oc_archive's nodes-cache reader.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from html import unescape
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import Workflowy, note_json  # noqa: E402
from workflowy_invocation import (ObservationBudget, ObservationBudgetExpired, OutcomeUnknown,
                                  check_observation_budget, forbidden_parameters, mint_invocation_id,
                                  observer_recovery_budget)  # noqa: E402

TERMINAL_OK = {"completed", "completed_with_warnings"}
TERMINAL_BAD = {"failed", "cancelled"}
SENTINEL_POLL_S = 30
BLIND_GRACE_S = 45
EXIT_USAGE, EXIT_REFUSED, EXIT_FAILED, EXIT_TIMEOUT = 2, 3, 4, 5
ROOT_RE = re.compile(r"^\s*Root:\s*(.+?)\s*$", re.M)
PATH_RE = re.compile(r"^\s*Path:\s*(.+?)\s*$", re.M)
UUID_RE = re.compile(r"`([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})`")
PROBE_NAME = "zz_oc_map_refresh_probe.py"  # one persistent probe per refreshed folder: rewritten every run, never deleted


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def _contains(repo: Path, through: str | None, commit: str) -> bool:
    if not through:
        return False
    return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, through],
                          capture_output=True).returncode == 0


def _cache_records() -> list[dict]:
    """Use the same manifest, epoch check and snapshot parse as oc_wfsize; no daemon call."""
    import oc_archive
    cache = oc_archive.measure_cache(oc_archive.runtime_path(), include_nodes=True)
    if "node_records" not in cache:
        raise ValueError(f"Nodes cache {cache['status']}: {cache.get('detail')}")
    return cache["node_records"]


def _root_uuid(nodes: list[dict], handle: str) -> str:
    matches = [row["id"] for row in nodes if row["id"].startswith(handle)
               or unescape(re.sub(r"<[^>]*>", "", row.get("name", ""))).startswith(handle + " ")]
    if len(matches) == 1:
        return matches[0]
    if re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", handle):
        return handle
    raise ValueError(f"Cannot identify map root {handle!r} in the nodes snapshot")


def _node_note(row: dict) -> str:
    note = row.get("note", row.get("no", "")) or ""
    note = re.sub(r"<(?:br\s*/?|/(?:p|div|li))>", "\n", note, flags=re.I)
    return unescape(re.sub(r"<[^>]*>", "", note))


def _mark_path(root: str) -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return state / "opencode-companion" / "map-refresh" / (root + ".json")


def _read_mark(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _write_mark(path: Path, repo: Path, through: str | None, mode: str, *, error: str | None = None) -> None:
    """Publish one status record atomically; a failure never advances the successful mark."""
    current = _read_mark(path)
    previous = current.get("refreshed_through")
    if error is not None or (through and _contains(repo, previous, through)):
        through = previous
    record = {"at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
              "ok": error is None, "refreshed_through": through, "mode": mode, "error": error}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        temporary.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _excluded(path: str, patterns: list[str]) -> bool:
    """Match .nexusignore paths and component globs, including excluded parent folders."""
    parts = path.split("/")
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    for pattern in patterns:
        pattern = pattern.strip("/")
        candidates = prefixes if "/" in pattern else parts
        if any(fnmatchcase(candidate, pattern) for candidate in candidates):
            return True
    return False


# @beacon[
#   id=oc-map-refresh@plan_range,
#   kind=ast,
#   comment=Plan the successful mark to pinned main from the daemon's disk snapshot. Join every Path segment under the root; up to three modified FILE nodes use file jobs, while structural changes or missing nodes use one folder job.,
# ]
def plan_range(repo: Path, root: str, refreshed_through: str | None, *, through: str = "main",
               nodes: list[dict] | None = None) -> dict:
    """Plan C11.1 without a daemon request, a probe write or a mark write."""
    repo = Path(repo)
    through = _git(repo, "rev-parse", through + "^{commit}")
    result = {"from": refreshed_through, "through": through, "mode": "folder",
              "targets": [{"node_handle": root, "mode": "folder"}], "reason": "First call without a mark"}
    if not refreshed_through:
        return result
    if _contains(repo, refreshed_through, through):
        return {**result, "mode": "none", "targets": [], "reason": "Already covered"}
    try:
        changes = _git(repo, "diff", "--name-status", "-z", "--find-renames",
                       refreshed_through, through, "--").split("\0")
    except subprocess.CalledProcessError:
        return {**result, "reason": "The marked commit is no longer available"}
    try:
        ignored = _git(repo, "show", through + ":.nexusignore").splitlines()
    except subprocess.CalledProcessError:
        ignored = []
    patterns = [line.strip() for line in ignored if line.strip() and not line.lstrip().startswith("#")]
    changed, i = [], 0
    while i < len(changes) and changes[i]:
        kind, path = changes[i], changes[i + 1]
        i += 2
        paths = [path]
        if kind.startswith(("R", "C")):
            paths.append(changes[i])
            i += 1
        if ".nexusignore" in paths:
            return {**result, "reason": "The mapping rules in .nexusignore changed"}
        mapped = [path for path in paths if not _excluded(path, patterns)]
        if not mapped:
            continue
        if kind != "M":
            return {**result, "reason": f"Structural change: {kind} {' → '.join(mapped)}"}
        changed.append(path)
    if not changed:
        return {**result, "mode": "none", "targets": [], "reason": "No mapped files changed"}
    if len(changed) > 3:
        return {**result, "reason": f"{len(changed)} changed mapped files"}
    children = defaultdict(list)
    for row in nodes if nodes is not None else _cache_records():
        children[row.get("parent_id")].append(row)
    indexed, stack, seen = {}, [(root, "")], set()
    while stack:
        parent, prefix = stack.pop()
        if parent in seen:
            continue
        seen.add(parent)
        for row in children[parent]:
            segment = PATH_RE.search(_node_note(row))
            if not segment:
                continue
            path = "/".join(part for part in (prefix, segment[1].replace("\\", "/").strip("/")) if part)
            indexed[path] = row["id"]
            stack.append((row["id"], path))
    targets = []
    for path in sorted(changed):
        try:
            is_file = _git(repo, "cat-file", "-t", through + ":" + path) == "blob"
        except subprocess.CalledProcessError:
            is_file = False
        if path not in indexed or not is_file:
            return {**result, "reason": f"No FILE node for {path}"}
        targets.append({"node_handle": indexed[path], "mode": "file", "path": path})
    return {**result, "mode": "file", "targets": targets, "reason": f"{len(targets)} modified mapped files"}


def _restore_probe(probe_restore: tuple[Path, bytes | None] | None) -> None:
    if probe_restore is None:
        return
    path, before = probe_restore
    try:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(before)
        print(f"probe put back as it was: {path.name} (no job was launched)")
    except OSError as error:
        print(f"WARNING: could not put the probe {path} back: {error} — the next refresh rewrites it anyway", file=sys.stderr)


def _j(txt: str) -> dict:
    """The daemon replies with text that carries JSON; parse it or wrap the text so callers can still read it."""
    j = note_json(txt) if txt else None
    if isinstance(j, dict):
        return j
    try:
        j = json.loads(txt)
        return j if isinstance(j, dict) else {"raw": txt}
    except Exception:  # noqa: BLE001
        return {"raw": (txt or "")[:400]}


def _err_text(j: dict) -> str:
    e = j.get("error")
    if isinstance(e, dict):
        ra = e.get("retry_after")
        if ra is None and isinstance(e.get("detail"), dict):
            ra = e["detail"].get("retry_after")
        return f"{e.get('code', '')}: {e.get('message', '')}" + (f" (retry_after={ra}s)" if ra else "")
    return json.dumps(e)[:300] if e else (j.get("raw") or "")[:300] or "unknown refusal"


def _elapsed(t0: float) -> str:
    s = int(time.monotonic() - t0)
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def _find_job_id(obj) -> str | None:
    """Any `job_id` (or a carto-refresh-* id) anywhere in a reply, however the daemon nests it."""
    if isinstance(obj, dict):
        v = obj.get("job_id")
        if isinstance(v, str) and v:
            return v
        v = obj.get("id")
        if isinstance(v, str) and v.startswith("carto-refresh-"):
            return v
        for x in obj.values():
            r = _find_job_id(x)
            if r:
                return r
    elif isinstance(obj, list):
        for x in obj:
            r = _find_job_id(x)
            if r:
                return r
    elif isinstance(obj, str):
        m = re.search(r"carto-refresh-[a-z]+-[0-9a-f]{8}", obj)
        if m:
            return m.group(0)
    return None


async def _adopt_running_job(wf: "Workflowy", root: str, launched_after: float) -> str | None:
    """A parser can be wrong; the job list cannot. If a CARTO_REFRESH on this root is active and was created after we
    launched, that is our job — adopt it rather than call the launch a refusal. Budget expiry must escape:
    a sent launch without an observed job is UNKNOWN, not a refusal and never permission to launch again."""
    try:
        check_observation_budget()
        lst = _j(await wf.call("system", "job.status", {"kind": "CARTO_REFRESH", "status": "active", "limit": 10}))
    except ObservationBudgetExpired:
        raise
    except Exception:  # noqa: BLE001
        return None
    for row in (lst.get("detached_jobs") or []) + (lst.get("in_memory_jobs") or []):
        ru = str(row.get("root_uuid") or "")
        if root and not (ru.startswith(root) or root.startswith(ru[: len(root)])):
            continue
        try:
            from datetime import datetime, timezone
            created = datetime.fromisoformat(str(row.get("created_at")).replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created.timestamp() < launched_after - 5:
                continue
        except Exception:  # noqa: BLE001
            pass
        jid = row.get("job_id")
        if jid:
            return str(jid)
    return None


async def _target_folder(wf: "Workflowy", node: str, note_txt: str, repo_path: str | None) -> tuple[Path | None, Path | None]:
    """(repo root, disk folder of the target). The root node carries `Root:`; each folder below it carries
    `Path: <name>`, so the folder is the root joined with the `Path:` segments from the root down to the target."""
    m = ROOT_RE.search(note_txt or "")
    if m:
        root = _host_path(repo_path) if repo_path else _host_path(m.group(1))
        return root, root
    own = PATH_RE.search(note_txt or "")
    if not own:
        return (_host_path(repo_path), _host_path(repo_path)) if repo_path else (None, None)
    parts = [own.group(1)]
    chain = list(dict.fromkeys(UUID_RE.findall(await wf.call("node", "ancestors", {"node_handle": node, "uuids": "every-level"}))))
    for uuid in reversed(chain[:-1]):  # nearest ancestor first; the last entry is the target itself
        txt = await wf.read_note_text(uuid)
        r, pth = ROOT_RE.search(txt or ""), PATH_RE.search(txt or "")
        if r:
            root = _host_path(repo_path) if repo_path else _host_path(r.group(1))
            return root, root.joinpath(*parts)
        if not pth:
            break
        parts.insert(0, pth.group(1))
    return (_host_path(repo_path), _host_path(repo_path).joinpath(*parts)) if repo_path else (None, None)


def _host_path(p: str) -> Path:
    """A path as the daemon wrote it (Windows `E:\\…`) or as the caller gave it, made usable on THIS host."""
    p = p.strip().strip('"').strip("'")
    if os.name != "nt":
        m = re.match(r"^([A-Za-z]):[\\/](.*)$", p)
        if m:
            return Path(f"/mnt/{m.group(1).lower()}/{m.group(2).replace(chr(92), '/')}")
    else:
        m = re.match(r"^/mnt/([a-z])/(.*)$", p)
        if m:
            return Path(f"{m.group(1).upper()}:\\{m.group(2).replace('/', chr(92))}")
    return Path(p)


def _probe_text(fn: str) -> str:
    return (
        f'"""oc_map_refresh probe — the readiness sentinel of opencode-companion/scripts/oc_map_refresh.py.\n\n'
        f"Every folder refresh rewrites this file with a fresh function name below; that name becomes resolvable only once\n"
        f"the map AND the nodes-export cache are current after the refresh. The file stays between refreshes, so its mapped\n"
        f"FILE node never goes missing; git ignores it through .git/info/exclude. Leave it in place; never import, never commit.\n"
        f'"""\n\n\n'
        f"def {fn}() -> str:\n"
        f'    """Sentinel: resolvable by name only after the refresh job and the trailing cache refresh have both landed."""\n'
        f'    return "{fn}"\n'
    )


def _git_info_dir(start: Path) -> Path | None:
    """The `info/` directory git reads `exclude` from for the checkout holding `start`: `.git/info`, or, when `.git` is a
    file (a linked worktree, a submodule), the info of its gitdir's common dir, which every worktree shares."""
    for d in (start, *start.parents):
        dot = d / ".git"
        if dot.is_dir():
            return dot / "info"
        if dot.is_file():
            m = re.search(r"^gitdir:\s*(.+?)\s*$", dot.read_text(encoding="utf-8"), re.M)
            if not m:
                return None
            gitdir = _host_path(m.group(1))
            gitdir = gitdir if gitdir.is_absolute() else d / gitdir
            common = gitdir / "commondir"
            if common.is_file():
                c = _host_path(common.read_text(encoding="utf-8"))
                gitdir = c if c.is_absolute() else gitdir / c
            return gitdir.resolve() / "info"
    return None


def _exclude_probe_from_git(probe_dir: Path) -> str:
    """Keep the persistent probe out of `git status` without committing anything: its name goes into the checkout's local
    `info/exclude` (a tracked `.gitignore` line would reach colleagues). Returns the line to print, empty when already there."""
    try:
        info = _git_info_dir(probe_dir)
        if info is None:
            return ""
        exclude = info / "exclude"
        text = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if PROBE_NAME in (ln.strip() for ln in text.splitlines()):
            return ""
        info.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8", newline="\n") as f:
            f.write(("" if not text or text.endswith("\n") else "\n")
                    + "# oc_map_refresh.py's persistent readiness probe: local to this machine, never committed\n"
                    + PROBE_NAME + "\n")
        return f"probe kept out of git: {PROBE_NAME} added to {exclude}"
    except OSError as e:
        return f"WARNING: could not add {PROBE_NAME} to git's info/exclude ({e}); keep it out of commits by hand"


# @beacon[
#   id=auto-beacon@main-psgb,
#   role=main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Refresh a repository from its successful mark through main with sequential file jobs or one folder job. Cooldown waits re-read the mark; only complete success advances it. Preserve keyed launch recovery and probe readiness, with exit 5 for internal observer expiry and no refire after an unknown launch.,
# ]
async def main(a: argparse.Namespace) -> int:
    """Own the range, sequential governed jobs and one trailing readiness observation."""
    t0 = time.monotonic()
    budget = ObservationBudget(t0 + a.timeout, clock=time.monotonic)
    job_id, invocation_id, status, files = None, None, "", None
    launch_sent = False
    active_observed, observing_status = False, False
    probe_restore: tuple[Path, bytes | None] | None = None
    sentinel_symbol: str | None = a.expect_symbol
    sentinel = "no" if sentinel_symbol else "blind"
    mark_path, repo_root, plan, nodes = None, None, None, None
    error_text, refreshed = None, False
    jobs, completed_files, folder_refreshes = [], 0, 0
    actual_mode = a.mode
    # Keep the context around initialization and all observations, but explicitly
    # suspend it around the semantic launch and its same-key answer recovery.
    scope = observer_recovery_budget(budget)
    scope.__enter__()
    try:
        # Root planning is disk-only. In particular, an empty range opens no MCP connection.
        cached_note = None
        if a.mode == "folder":
            try:
                nodes = _cache_records()
                root_uuid = _root_uuid(nodes, a.node)
                row = next((row for row in nodes if row["id"] == root_uuid), None)
                if row and ROOT_RE.search(_node_note(row)):
                    cached_note = _node_note(row)
            except (OSError, ValueError):
                nodes = None  # Explicit subfolder calls still use their existing target lookup.
            if cached_note is not None:
                repo_root = _host_path(a.repo_path or ROOT_RE.search(cached_note)[1])
                mark_path = _mark_path(root_uuid)
                marked = _read_mark(mark_path).get("refreshed_through")
                plan = plan_range(repo_root, root_uuid, marked, nodes=nodes)
                actual_mode = plan["mode"]
                print(f"range {marked or '(no mark)'}..{plan['through']} · mode {plan['mode']} · {plan['reason']}")
                if not plan["targets"]:
                    if a.dry_run:
                        print("DRY RUN — no mapped files need a refresh. Nothing launched, nothing written.")
                    else:
                        _write_mark(mark_path, repo_root, plan["through"], actual_mode)
                        refreshed = True
                        print(f"(no job) · already covered · {_elapsed(t0)} · files_refreshed=0 "
                              f"· sentinel resolved not needed · mode=none · folder_refreshes=0 "
                              f"· refreshed_through={plan['through']}")
                    return 0
        async with Workflowy() as wf:
            # -- 0 · retain the old target check and target-folder lookup
            try:
                budget.check()
                note_txt = cached_note if cached_note is not None else await wf.read_note_text(a.node)
            except ObservationBudgetExpired:
                raise
            except Exception as e:  # noqa: BLE001
                print(f"cannot reach the daemon or read {a.node!r}: {str(e)[:200]}", file=sys.stderr)
                return EXIT_REFUSED
            j = note_json(note_txt) if note_txt else None
            if isinstance(j, dict) and j.get("success") is False:
                print(f"target {a.node!r} did not resolve: {_err_text(j)}", file=sys.stderr)
                return EXIT_REFUSED
            repo_root, probe_dir = (await _target_folder(wf, a.node, note_txt, a.repo_path)) if a.mode == "folder" else (
                (_host_path(a.repo_path), None) if a.repo_path else (None, None))
            print(f"target {a.node} · mode {a.mode} · root {repo_root if repo_root else '(none read)'}"
                  + (f" · folder {probe_dir}" if probe_dir and probe_dir != repo_root else ""))

            targets = [{"node_handle": a.node, "mode": a.mode}]
            if plan is None and a.mode == "folder" and ROOT_RE.search(note_txt or ""):
                nodes = _cache_records()
                root_uuid = _root_uuid(nodes, a.node)
                mark_path = _mark_path(root_uuid)
                marked = _read_mark(mark_path).get("refreshed_through")
                plan = plan_range(repo_root, root_uuid, marked, nodes=nodes)
                print(f"range {marked or '(no mark)'}..{plan['through']} · mode {plan['mode']} · {plan['reason']}")
            if plan:
                targets, actual_mode = plan["targets"], plan["mode"]
            if a.dry_run:
                for target in targets:
                    print(f"DRY RUN — would call beacon.map.refresh(node_handle={target['node_handle']!r}, mode={target['mode']!r})")
                print(f"DRY RUN — poll system.job.status every {a.poll} s to terminal, then one trailing cache wait; "
                      f"total cap {a.timeout} s. Nothing launched, nothing written.")
                return 0
            if not targets:
                status, sentinel, files = "already covered", "not needed", 0
                if plan:
                    _write_mark(mark_path, repo_root, plan["through"], actual_mode)
                refreshed = True

            while targets:
                target = targets[0]
                mode, node = target["mode"], target["node_handle"]
                actual_mode = mode
                job_id, status, launch_sent, active_observed = None, "", False, False
                sentinel_symbol = a.expect_symbol
                # -- 1 · write a probe only when the actual job is a folder refresh
                if mode == "folder" and not a.no_probe:
                    if probe_dir is None or not probe_dir.is_dir():
                        error_text = f"Cannot place the probe in {probe_dir!r}"
                        print(f"{error_text} — pass --repo-path, or --no-probe with --expect-symbol", file=sys.stderr)
                        return EXIT_USAGE
                    sentinel_symbol = f"oc_map_refresh_probe_{secrets.token_hex(4)}"
                    probe_path = probe_dir / PROBE_NAME
                    probe_restore = (probe_path, probe_path.read_bytes() if probe_path.is_file() else None)
                    probe_path.write_text(_probe_text(sentinel_symbol), encoding="utf-8")
                    excluded = _exclude_probe_from_git(probe_dir)
                    if excluded:
                        print(excluded)
                    print(f"probe written: {probe_path.name} · sentinel {sentinel_symbol}")
                elif a.expect_symbol:
                    print(f"sentinel (caller-supplied): {a.expect_symbol}")

                # -- 2 · one keyed launch per target; only a definite cooldown may be retried
                budget.check()
                launched_at = time.time()
                invocation_id = mint_invocation_id()
                print(f"launch invocation {invocation_id}", flush=True)
                try:
                    launch_sent = True
                    with observer_recovery_budget(None):
                        launch_txt = await wf.call("beacon", "map.refresh", {"node_handle": node, "mode": mode},
                                                   invocation_id=invocation_id)
                except OutcomeUnknown as error:
                    probe_restore = None
                    error_text = f"Unknown launch {invocation_id}: {error}"
                    print(f"OUTCOME UNKNOWN — invocation {invocation_id}: {error}. Check system.job.status; do NOT re-fire.",
                          file=sys.stderr)
                    return EXIT_FAILED
                launch = _j(launch_txt)
                error = launch.get("error") or {}
                if isinstance(error, dict) and error.get("outcome") == "unknown":
                    probe_restore = None
                    error_text = f"Unknown launch {invocation_id}: {launch_txt}"
                    print(f"OUTCOME UNKNOWN — invocation {invocation_id}: {launch_txt}. Check system.job.status; do NOT re-fire.",
                          file=sys.stderr)
                    return EXIT_FAILED
                job_id = _find_job_id(launch) if launch.get("success") is not False else None
                if not job_id and launch.get("success") is not False:
                    # The active-job list is authority for an unparsed successful reply, not for another caller's refusal.
                    budget.check()
                    job_id = await _adopt_running_job(wf, node.split("-")[0].strip("[]"), launched_at)
                    if job_id:
                        print(f"launch reply not parsed as a job record; ADOPTED the active job {job_id} on this root (reply head: "
                              f"{(launch_txt or '')[:160]!r})")
                if not job_id:
                    launch_sent = False  # a definite refusal, not an unknown write
                    _restore_probe(probe_restore)
                    probe_restore = None
                    retry_after = error.get("retry_after") if isinstance(error, dict) else None
                    if retry_after is None and isinstance(error, dict) and isinstance(error.get("detail"), dict):
                        retry_after = error["detail"].get("retry_after")
                    if plan and isinstance(error, dict) and error.get("code") == "cooldown_active" and retry_after is not None:
                        print(f"REFUSED — {_err_text(launch)}; waiting {retry_after} s before re-reading the mark.", flush=True)
                        await budget.sleep(float(retry_after), sleep=asyncio.sleep)
                        if plan:
                            marked = _read_mark(mark_path).get("refreshed_through")
                            plan = plan_range(repo_root, root_uuid, marked, through=plan["through"], nodes=nodes)
                            if jobs and plan["targets"]:
                                plan = {**plan, "mode": "folder", "targets": [{"node_handle": root_uuid, "mode": "folder"}],
                                        "reason": "Cooldown on a later file"}
                            targets, actual_mode = plan["targets"], plan["mode"]
                            print(f"range {marked or '(no mark)'}..{plan['through']} · mode {actual_mode} · {plan['reason']}")
                            if not targets:
                                status, sentinel, files, refreshed = "already covered", "not needed", completed_files, True
                                _write_mark(mark_path, repo_root, plan["through"], actual_mode)
                        continue
                    error_text = _err_text(launch)
                    print(f"REFUSED — {error_text}", file=sys.stderr)
                    print(f"  raw reply: {(launch_txt or '')[:400]!r}", file=sys.stderr)
                    print("Not retrying. cooldown_active → wait retry_after, then launch once by hand. "
                          "overlap_conflict → another job holds the region; wait for it "
                          "(system.job.status kind=CARTO_REFRESH). coherence_barrier_active → a human's call.", file=sys.stderr)
                    return EXIT_REFUSED
                probe_restore = None
                jobs.append(job_id)
                folder_refreshes += int(mode == "folder")
                active_observed = launch.get("status") in ("running", "queued", "pending")
                print(f"launched {job_id} · invocation {invocation_id} · status {launch.get('status', '?')}", flush=True)

                # -- 3 · finish this governed job before launching another
                rec, summary_view = {}, True
                while True:
                    await budget.sleep(a.poll, sleep=asyncio.sleep)
                    params = {"job_id": job_id, **({"view": "summary"} if summary_view else {})}
                    observing_status = True
                    rec = _j(await wf.call("system", "job.status", params))
                    if summary_view and "view" in forbidden_parameters(rec):
                        print("Older daemon rejects view; polling its default job status for the rest of this run.")
                        summary_view = False
                        budget.check()
                        rec = _j(await wf.call("system", "job.status", {"job_id": job_id}))
                    observing_status = False
                    status = str(rec.get("status") or "").lower()
                    active_observed = status in ("running", "queued", "pending")
                    prog = rec.get("progress") or {}
                    done, total, phase = prog.get("completed_files"), prog.get("total_files"), prog.get("current_phase") or ""
                    print(f"  {_elapsed(t0):>7} · {status or '?'}" + (f" · {done}/{total} files" if total else "")
                          + (f" · {phase}" if phase else ""))
                    if status in TERMINAL_OK or status in TERMINAL_BAD:
                        break
                summary = rec.get("result_summary") or {}
                files = summary.get("files_refreshed")
                warnings = rec.get("warnings") or []
                if status in TERMINAL_BAD:
                    error_text = f"{job_id} ended {status}: {_err_text(rec)}"
                    print(f"FAILED — {error_text}", file=sys.stderr)
                    for w in warnings[:10]:
                        print(f"  warning: {w}", file=sys.stderr)
                    return EXIT_FAILED
                for w in warnings[:10]:
                    print(f"  warning: {w}")
                if files is not None:
                    completed_files += files
                targets.pop(0)
                if not targets:
                    refreshed = True
                    if plan:
                        _write_mark(mark_path, repo_root, plan["through"], actual_mode)
                    files = completed_files if plan else files

            # -- 4 · one trailing cache observation after the last file or the folder fallback
            if status == "already covered":
                pass
            elif not sentinel_symbol:
                await budget.sleep(BLIND_GRACE_S, sleep=asyncio.sleep)
                print(f"WARNING: blind wait (no sentinel) — {BLIND_GRACE_S}s grace after terminal; the slice view may lag a few seconds")
                sentinel = "blind"
            else:
                sentinel = "no"
                while True:
                    budget.check()
                    r = _j(await wf.call("beacon", "resolve", {"source_handle": sentinel_symbol}))
                    if int(r.get("match_count") or 0) >= 1:
                        sentinel = "yes"
                        break
                    print(f"  {_elapsed(t0):>7} · waiting for cache — {sentinel_symbol} not yet resolvable")
                    await budget.sleep(SENTINEL_POLL_S, sleep=asyncio.sleep)

    except ObservationBudgetExpired:
        if refreshed:
            print(f"WARNING: {'sentinel ' + repr(sentinel_symbol) if sentinel_symbol else 'blind cache grace'} did not "
                  f"finish within {a.timeout} s; the refresh completed and its cache observation is still pending. "
                  "Continue, and check the cache later.")
        elif job_id:
            error_text = f"Observer timeout following job {job_id}; last status {status or '?'}"
            print(f"TIMEOUT after {_elapsed(t0)} — job {job_id} is still running detached (last status {status or '?'}). "
                  f"Poll system(verb='job.status', params={{'job_id': '{job_id}'}}); do NOT re-fire.", file=sys.stderr)
            if active_observed and not observing_status:
                from oc_doorbell import Outcome
                return Outcome(EXIT_TIMEOUT, f"⏳ refresh still running: job {job_id}; "
                               "poll system.job.status, never re-fire.", normal=True)
            return EXIT_TIMEOUT
        elif launch_sent:
            probe_restore = None
            error_text = f"Unknown launch {invocation_id}: no job observed before the cap"
            print(f"OUTCOME UNKNOWN — invocation {invocation_id}: a launch was sent; its job was not observed before "
                  "the cap; poll system.job.status; do NOT re-fire.", file=sys.stderr)
            return EXIT_TIMEOUT
        else:
            error_text = "Observer timeout before a refresh launch"
            print(f"TIMEOUT after {_elapsed(t0)} before launch — no launch occurred.", file=sys.stderr)
            return EXIT_TIMEOUT
    except Exception as error:  # The same root status must expose transport and planning failures, too.
        error_text = str(error)
        print(f"FAILED — {error_text}", file=sys.stderr)
        return EXIT_FAILED
    finally:
        scope.__exit__(None, None, None)
        _restore_probe(probe_restore)
        if mark_path is not None and error_text is not None and not refreshed and not a.dry_run:
            try:
                _write_mark(mark_path, repo_root, None, actual_mode, error=error_text)
            except (OSError, ValueError) as error:
                print(f"Could not record the refresh failure: {error}", file=sys.stderr)

    # -- 5 · the one line (also after a successful job's cache-observation expiry)
    print(f"{','.join(jobs) if jobs else '(no job)'} · invocation {invocation_id} · {status} · {_elapsed(t0)} "
          f"· files_refreshed={files if files is not None else '?'} · sentinel resolved {sentinel}"
          + (f" ({sentinel_symbol})" if sentinel == "yes" else "")
          + (f" · mode={actual_mode} · folder_refreshes={folder_refreshes} · refreshed_through={plan['through']}" if plan else ""))
    return 0


def parse() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="refresh the map from its successful mark to main; never force or overlap jobs")
    ap.add_argument("node", help="the FOLDER (or FILE) node: UUID, unique prefix, or [ap:X]")
    ap.add_argument("--mode", required=True, choices=["folder", "file"],
                    help="root folder: plan mark to main; explicit file or subfolder: refresh that target only")
    ap.add_argument("--repo-path", help="repository root on this host; default: parsed from the FOLDER node's `Root:` line")
    ap.add_argument("--no-probe", action="store_true", help="folder mode: do not write the probe file; use --expect-symbol or a blind wait")
    ap.add_argument("--expect-symbol", help="file mode (or --no-probe): a symbol the unit ADDED, used as the sentinel")
    ap.add_argument("--timeout", type=int, default=600, help="total wait in seconds (default 600)")
    ap.add_argument("--poll", type=int, default=15, help="job.status poll interval in seconds (default 15)")
    ap.add_argument("--dry-run", action="store_true", help="read the target and print the plan; launch nothing, write nothing")
    return ap.parse_args()


async def cli(a: argparse.Namespace) -> int:
    """The shared Manager notification boundary; main() remains the Conductor's unchanged numeric interface."""
    from oc_doorbell import identify_caller, manager_notice_async
    caller, note = identify_caller("Manager refresh")
    if note:
        print(note)
    return await manager_notice_async(lambda: main(a), manager=caller is not None, target=f"refresh on {a.node}",
                                      normal_codes=())


if __name__ == "__main__":
    sys.exit(asyncio.run(cli(parse())))
